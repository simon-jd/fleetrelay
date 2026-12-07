#!/usr/bin/env python3
"""Check the P5-1 self-test evidence and recompute its figures from the raw files.

Usage (from anywhere; paths are taken relative to this file):
  python3 -B check.py            recompute and compare with results.json; exit 1 on any problem
  python3 -B check.py --write    recompute and write results.json (only when every check passes)
  python3 -B check.py --selftest negative controls: each check fails on one changed raw value

The directory holds commands.jsonl and logs/ (selftest.py), prereg.json and sweep.json, the published attempts under
runs/<label>/ (and superseded/<label>/ for attempts on earlier code), and derived/<label>/<service>.jfr.json.gz (the
`jfr print --json` output of each JFR record, made with the build JDK, with the tool's version and the SHA-256 of
the record it was made from, which must be the stored record's). The parsers are the
repository's own (java/perf/jvmrec.py, java/perf/variants.py, java/loadgen/selftest/sweep.py), so a number here is
the number those tools give on the committed raw files.
"""
from __future__ import annotations

import copy
import gzip
import hashlib
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
# Labels of the published self-test run. Labels are unique in the attempt ledger; the attempts of the earlier runs
# (p5-1-st-<step>, p5-1-st-r2-, p5-1-st-r3-) recorded earlier code fingerprints and are published under superseded/.
PREFIX = "p5-1-st-r4-"
STEPS = ("gc-g1", "gc-zgc", "overrides", "prereg", "aa-pair", "sweep", "sigterm", "silent-pg", "silent-pg-api",
         "failover-go", "failover-java", "headerload-10", "headerload-100", "lab-run", "neg-missing-record",
         "neg-build-arg", "neg-two-keys", "neg-no-manifest", "neg-measuring-st", "overhead-none", "overhead-gc",
         "overhead-jfr", "overhead-nmt")
GC_COLLECTOR = {"g1": "g1", "zgc": "zgc"}
OVERHEAD = ("none", "gc", "jfr", "nmt")
DEVICES = ("device-1", "device-2", "device-3", "device-4")
MIB = 1024 ** 2
# The A/A pair's variant key (selftest.py's prereg cell "aa").
AA_KEY = "java_opts_append.gateway-a"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


jvmrec = _load("p51_jvmrec", "java/perf/jvmrec.py")
variants = _load("p51_variants", "java/perf/variants.py")
sweep = _load("p51_sweep", "java/loadgen/selftest/sweep.py")
failover = _load("p51_failover", "java/perf/failover.py")


class Problems(list):
    def need(self, ok, text):
        if not ok:
            self.append(text)
        return bool(ok)


# --- reading ------------------------------------------------------------------------------------------------------

def read_json(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def gunzip_one(path):
    """The bytes of a one-level gzip file. Any other compression, or gzip in gzip, is refused."""
    data = pathlib.Path(path).read_bytes()
    if data[:2] != b"\x1f\x8b":
        raise ValueError(f"{path} is not gzip")
    inner = gzip.decompress(data)
    if inner[:2] == b"\x1f\x8b":
        raise ValueError(f"{path} is gzip in gzip")
    return inner


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class Evidence:
    def __init__(self, directory):
        self.dir = pathlib.Path(directory)
        self.commands = [json.loads(line) for line in (self.dir / "commands.jsonl").read_text().splitlines()
                         if line.strip()]
        self.runs = {}
        for base in ("runs", "superseded"):
            for child in sorted((self.dir / base).glob("*")) if (self.dir / base).is_dir() else ():
                if (child / "run.json").is_file():
                    self.runs[child.name] = {"dir": child, "record": read_json(child / "run.json"),
                                             "counted": base == "runs"}

    def step(self, name):
        rows = [row for row in self.commands if row.get("step") == name]
        return rows[-1] if rows else None

    def run(self, label):
        entry = self.runs.get(label)
        return entry if entry and entry["counted"] else None

    def labels(self, start):
        return sorted(label for label, entry in self.runs.items() if entry["counted"] and label.startswith(start))


def exit_code(record):
    for key in ("exit_code", "code"):
        if isinstance(record.get(key), int):
            return record[key]
    return None


# --- JVM records --------------------------------------------------------------------------------------------------

def record_file(run, entry, problems, label, what):
    """Bytes of one stored JVM record after its SHA-256 and sizes are checked against run.json."""
    path = run["dir"] / (run["record"].get("jvm_records_dir") or "jvm") / str(entry.get("file"))
    if not problems.need(path.is_file(), f"{label} {what}: {path.name} missing"):
        return None
    packed = path.read_bytes()
    data = gunzip_one(path)
    problems.need(sha256(packed) == entry.get("gzip_sha256") and len(packed) == entry.get("gzip_bytes"),
                  f"{label} {what}: stored file differs from run.json")
    problems.need(sha256(data) == entry.get("sha256") and len(data) == entry.get("bytes"),
                  f"{label} {what}: record differs from run.json")
    return data


def jfr_document(evidence, label, service, problems, entry=None):
    """The derived print and the tool version; the print must name the stored record it was made from (the SHA-256
    of the record and of its gzip file, as run.json's jvm_records entry holds them)."""
    path = evidence.dir / "derived" / label / f"{service}.jfr.json.gz"
    if not problems.need(path.is_file(), f"{label} {service}: derived JFR print missing"):
        return None, None
    document = json.loads(gunzip_one(path))
    source = document.get("source") or {}
    if entry is not None:
        problems.need(source.get("sha256") == entry.get("sha256") and source.get("gzip_sha256") == entry.get("gzip_sha256")
                      and source.get("file") == entry.get("file"),
                      f"{label} {service}: derived JFR print was not made from the stored record")
    return document.get("print"), document.get("jfr_tool_version")


def _parsed(parse, value, problems, what):
    """parse(value), or None with a problem when the parser refuses the record (a changed or truncated file)."""
    try:
        return parse(value)
    except (ValueError, KeyError, TypeError) as exc:
        problems.need(False, f"{what}: unparseable ({exc})")
        return None


def jvm_figures(evidence, label, problems, want):
    """{service: figures} of one attempt's JVM records; want = {service: [kinds]} (the planned records)."""
    run = evidence.run(label)
    if not problems.need(run is not None, f"{label}: no counted attempt"):
        return {}
    record = run["record"]
    problems.need(record.get("jvm_record_plan") == want, f"{label}: jvm_record_plan {record.get('jvm_record_plan')}")
    records = record.get("jvm_records") or {}
    out = {}
    for service, kinds in want.items():
        entry = records.get(service)
        if not problems.need(isinstance(entry, dict), f"{label} {service}: no jvm_records entry"):
            continue
        figures = {"tmpfs_used_bytes": entry.get("tmpfs_used_bytes")}
        if "gc" in kinds:
            data = record_file(run, entry["gc"], problems, label, f"{service} gc")
            if data is not None:
                text = data.decode("utf-8", "replace")
                gc = _parsed(jvmrec.parse_gc_log, text, problems, f"{label} {service} gc")
            if data is not None and gc is not None:
                figures["gc"] = {"collector": gc.get("collector"), "pause_ms": gc.get("summary_ms"),
                                 "collections": gc.get("collections"),
                                 "unmatched_pause_lines": gc.get("unmatched_pause_lines"),
                                 "safepoints": len(jvmrec.parse_safepoints(text).get("operations") or []),
                                 "bytes": len(data)}
        if "jfr" in kinds:
            data = record_file(run, entry["jfr"], problems, label, f"{service} jfr")
            document, version = jfr_document(evidence, label, service, problems, entry["jfr"])
            if data is not None:
                problems.need(data[:4] == jvmrec.CHUNK_MAGIC, f"{label} {service}: JFR record is not a chunk")
            parsed = _parsed(jvmrec.parse_jfr, document, problems, f"{label} {service} jfr") \
                if document is not None else None
            if parsed is not None:
                figures["jfr"] = {"tool": version, "bytes": len(data) if data else None,
                                  "gc_phase_pauses": (parsed.get("gc_phase_pause_ms") or {}).get("count"),
                                  "garbage_collections": (parsed.get("garbage_collections") or {}).get("count"),
                                  "pinned": ((parsed.get("virtual_thread_pinned") or {}).get("duration_ms") or {})
                                  .get("count"),
                                  "threads_started": (parsed.get("threads") or {}).get("started")}
        if "nmt" in kinds:
            data = record_file(run, entry["nmt"], problems, label, f"{service} nmt")
            summary = _parsed(jvmrec.parse_nmt, data.decode("utf-8", "replace"), problems, f"{label} {service} nmt") \
                if data is not None else None
            if summary is not None:
                problems.need(summary == entry["nmt"].get("summary"), f"{label} {service}: NMT summary differs")
                problems.need(entry["nmt"].get("exit_code") in (0, 143),
                              f"{label} {service}: NMT stop exit code {entry['nmt'].get('exit_code')}")
                # The device simulators (the gateways' gRPC clients) are stopped before the NMT stop and exit 0 on
                # SIGTERM; a gateway stopped under open Connect streams does not exit within the grace period.
                clients = entry["nmt"].get("clients_stopped_first")
                problems.need(isinstance(clients, list)
                              and [c.get("service") for c in clients] == list(DEVICES)
                              and all(c.get("exit_code") == 0 for c in clients),
                              f"{label} {service}: clients stopped before the NMT stop {clients}")
                # NMT's own tracking memory is one of the categories it prints (its recording cost).
                tracking = (summary.get("categories") or {}).get("Native Memory Tracking") or {}
                problems.need(isinstance(tracking.get("committed"), int),
                              f"{label} {service}: NMT summary without its own tracking category")
                figures["nmt"] = {"total_reserved": summary.get("total", {}).get("reserved"),
                                  "total_committed": summary.get("total", {}).get("committed"),
                                  "tracking_committed": tracking.get("committed"),
                                  "stop_seconds": entry["nmt"].get("stop_seconds"),
                                  "clients_stopped_first": [{key: c.get(key) for key in
                                                             ("service", "exit_code", "stop_seconds")}
                                                            for c in clients or []]}
        out[service] = figures
    return out


# --- the checks ---------------------------------------------------------------------------------------------------

def check_commands(evidence, problems):
    names = [row.get("step") for row in evidence.commands]
    for name in STEPS:
        row = evidence.step(name)
        if problems.need(row is not None, f"step {name} missing from commands.jsonl"):
            code, expected = row.get("exit_code"), row.get("expected")
            ok = (isinstance(code, int) and code != 0) if expected == "nonzero" else code == expected
            problems.need(ok and row.get("as_expected") is True, f"step {name}: exit {code}, expected {expected}")
            problems.need(not row.get("host_marker_appeared"), f"step {name}: host marker appeared during the step")
    return {"steps": len(names), "distinct": len(set(names))}


def check_gc(evidence, problems):
    out = {}
    for name, collector in GC_COLLECTOR.items():
        label = f"{PREFIX}gc-{name}"
        figures = jvm_figures(evidence, label, problems, {"control-api": ["gc", "jfr", "nmt"],
                                                          "gateway-a": ["gc", "jfr"]})
        for service in ("gateway-a", "control-api"):
            gc = (figures.get(service) or {}).get("gc") or {}
            problems.need(gc.get("collector") == collector, f"{label} {service}: collector {gc.get('collector')}")
            problems.need(gc.get("unmatched_pause_lines") == 0, f"{label} {service}: unmatched pause lines")
        out[name] = figures
    return out


def check_overrides(evidence, problems):
    label = f"{PREFIX}ov"
    run = evidence.run(label)
    if not problems.need(run is not None, f"{label}: no counted attempt"):
        return {}
    record = run["record"]
    problems.need(record.get("overrides", {}).get("dispatcher_mem_limit_mib") == 384, f"{label}: dispatcher override")
    problems.need(record.get("overrides", {}).get("gateway_cpus") == 2, f"{label}: gateway_cpus override")
    stack = record.get("verified_stack") or {}
    seen = {}
    disp = stack.get("dispatcher") or {}
    problems.need((disp.get("HostConfig") or {}).get("Memory") == 384 * MIB, f"{label}: dispatcher Memory")
    problems.need((disp.get("cgroup") or {}).get("memory.max") == str(384 * MIB), f"{label}: dispatcher memory.max")
    seen["dispatcher"] = {"Memory": (disp.get("HostConfig") or {}).get("Memory"),
                          "memory.max": (disp.get("cgroup") or {}).get("memory.max")}
    for service, cpuset in (("gateway-a", "4-5,14"), ("gateway-b", "6-7,15")):
        row = stack.get(service) or {}
        host, cgroup = row.get("HostConfig") or {}, row.get("cgroup") or {}
        problems.need(host.get("NanoCpus") == 2_000_000_000, f"{label}: {service} NanoCpus")
        problems.need(host.get("CpusetCpus") == cpuset, f"{label}: {service} CpusetCpus")
        problems.need(cgroup.get("cpu.max") == "200000 100000", f"{label}: {service} cpu.max")
        problems.need(cgroup.get("cpuset.cpus.effective") == cpuset, f"{label}: {service} cpuset.cpus.effective")
        seen[service] = {"NanoCpus": host.get("NanoCpus"), "CpusetCpus": host.get("CpusetCpus"),
                         "cpu.max": cgroup.get("cpu.max"), "cpuset.cpus.effective": cgroup.get("cpuset.cpus.effective")}
    return seen


def check_aa(evidence, problems):
    labels = [f"{PREFIX}aa-p0-a", f"{PREFIX}aa-p0-b"]
    runs = [evidence.run(label) for label in labels]
    if not all(problems.need(run is not None, f"{label}: no counted attempt") for label, run in zip(labels, runs)):
        return {}
    a, b = (run["record"] for run in runs)
    for record, label in ((a, labels[0]), (b, labels[1])):
        problems.need(record.get("kind") == "java-aa", f"{label}: kind {record.get('kind')}")
    # An A/A pair differs in nothing a variant could explain: only in what every attempt has of its own
    # (variants.PER_RUN). The same helpers then accept a B that differs from the real A in its variant key only, and
    # refuse one that also differs in a second key (I3 on real run records).
    try:
        variants.check_aa(a, b)
    except variants.VariantError as exc:
        problems.append(f"A/A pair: {exc}")
    shaped = all(isinstance(r.get(key), dict) and isinstance(r[key].get("gateway-a"), dict)
                 for r in (a, b) for key in ("java_tool_options",)) \
        and all(isinstance(r.get("limits"), dict) and isinstance(r["limits"].get("control-api"), dict) for r in (a, b))
    if not problems.need(shaped, "A/A pair: run.json java_tool_options or limits not in the runner's shape"):
        return {"labels": labels, "kind": a.get("kind")}
    one_key = copy.deepcopy(b)
    other = "-XX:+UseParallelGC"
    one_key["variant"] = "B"
    one_key.setdefault("overrides", {}).setdefault("java_opts_append", {})["gateway-a"] = other
    one_key.setdefault("java_tool_options", {}).setdefault("gateway-a", {})["appended"] = other
    one_key["override_sha256"] = "0" * 64
    try:
        keyed = variants.check_runs(a, one_key, AA_KEY)
    except variants.VariantError as exc:
        keyed = None
        problems.append(f"A/A pair: a one-key B is refused: {exc}")
    two_keys = copy.deepcopy(one_key)
    limits = two_keys.get("limits", {}).get("control-api") or {}
    limits["memory"] = (limits.get("memory") or 0) + 64 * MIB
    try:
        variants.check_runs(a, two_keys, AA_KEY)
        refused = None
        problems.append("A/A pair: a B that also differs in control-api's memory limit is accepted")
    except variants.VariantError as exc:
        refused = str(exc)
    return {"labels": labels, "kind": a.get("kind"), "per_run_ignored": list(variants.PER_RUN),
            "one_key_b_keyed_paths": keyed, "two_keys_b_refused": refused}


def check_sweep(evidence, problems):
    path = evidence.dir / "sweep.json"
    if not problems.need(path.is_file(), "sweep.json missing"):
        return {}
    published = read_json(path)
    rows = []

    def run_level(index, sessions, label):
        run = evidence.run(label)
        if run is None:
            problems.append(f"{label}: no counted attempt")
            return 1, None
        summary_path = run["dir"] / "loadgen" / "summary.json"
        summary = read_json(summary_path) if summary_path.is_file() else None
        return exit_code(run["record"]), summary

    again = sweep.run_sweep(published["schedule"], published["threshold_us"], run_level, published["label_prefix"],
                            published["metric"])
    for key in ("levels", "held_sessions", "stopped", "stop_reason", "lower_bound"):
        problems.need(again[key] == published[key], f"sweep.json {key} differs from the recomputed sweep")
    problems.need(published["schedule"] == [100, 200], f"sweep schedule {published['schedule']}")
    return {key: again[key] for key in ("held_sessions", "stop_reason", "lower_bound")} | {
        "levels": [{k: row[k] for k in ("sessions", "holds", "p99_us", "count")} for row in again["levels"]]}


def check_negative(evidence, problems):
    out = {}
    label = f"{PREFIX}neg-missing"
    run = evidence.run(label)
    if problems.need(run is not None, f"{label}: no attempt"):
        record = run["record"]
        problems.need(exit_code(record) == 1, f"{label}: exit {exit_code(record)}")
        failed = json.dumps(record.get("failed_step") or record.get("steps") or record.get("cause") or "")
        problems.need("jvm-records" in failed, f"{label}: not failed in step jvm-records")
        out["missing_record"] = {"exit_code": exit_code(record), "cause": record.get("cause")}
    for step, start in (("neg-build-arg", f"{PREFIX}neg-ba"), ("neg-two-keys", f"{PREFIX}neg-2k-"),
                        ("neg-no-manifest", "p5-1-"), ("neg-measuring-st", "p5-6-st-neg")):
        row = evidence.step(step) or {}
        log = (evidence.dir / "logs" / f"{step}.log")
        text = log.read_text(errors="replace") if log.is_file() else ""
        out[step] = {"exit_code": row.get("exit_code"), "message": text.strip().splitlines()[-1] if text.strip() else ""}
    problems.need(not evidence.labels(f"{PREFIX}neg-ba"), "neg-build-arg left an attempt")
    problems.need(not evidence.labels(f"{PREFIX}neg-2k-"), "neg-two-keys left an attempt")
    problems.need(not evidence.labels("p5-6-st-neg"), "neg-measuring-st left an attempt")
    # Each refusal must be the one the control is about (a missing prereg.json, for example, is not).
    for step, wanted in (("neg-build-arg", "is not in the allow-list"),
                         ("neg-two-keys", "pairs refused: image_set differs"),
                         ("neg-no-manifest", "run refused: FRJ_PERF_MANIFEST is unset"),
                         ("neg-measuring-st", "p5-6-st-neg-fo is a counted label")):
        problems.need(wanted in out[step]["message"], f"{step}: refusal {out[step]['message']!r}")
    return out


def check_pinned_fixture(problems):
    """The pinned-event parser on the committed JFR fixture (no forced pin in the self-test)."""
    path = ROOT / "java/perf/tests/data/jvmrec/live-chunk.print.json.gz"
    parsed = jvmrec.parse_jfr(json.loads(gunzip_one(path)))
    pinned = parsed.get("virtual_thread_pinned") or {}
    count = (pinned.get("duration_ms") or {}).get("count") or 0
    problems.need(count >= 1, "fixture: no pinned event parsed")
    problems.need(bool(pinned.get("reasons")), "fixture: no pinned reason parsed")
    return {"fixture": "java/perf/tests/data/jvmrec/live-chunk.print.json.gz", "pinned": count,
            "duration_ms": pinned.get("duration_ms"), "reasons": pinned.get("reasons"),
            "top_frames": pinned.get("top_frames")}


def read_csv_gz(path):
    import csv
    import io
    return list(csv.DictReader(io.StringIO(gunzip_one(path).decode("utf-8"))))


def container_figures(run, services):
    """Per service, from the run's own cgroup sampler (samplers/cgroup.csv.gz): the peak of memory.peak, the largest
    memory.current, and the CPU time used between the first and the last sample."""
    rows = read_csv_gz(run["dir"] / "samplers" / "cgroup.csv.gz")
    out = {}
    for service in services:
        mine = [row for row in rows if row.get("service") == service]
        if not mine:
            out[service] = None
            continue
        usage = [int(row["usage_usec"]) for row in mine if row.get("usage_usec")]
        out[service] = {"samples": len(mine),
                        "memory_peak_mib": round(max(int(r["memory_peak"]) for r in mine if r.get("memory_peak")) / MIB, 1),
                        "memory_current_max_mib": round(max(int(r["memory_current"]) for r in mine
                                                            if r.get("memory_current")) / MIB, 1),
                        "cpu_seconds": round((usage[-1] - usage[0]) / 1e6, 3) if len(usage) > 1 else None}
    return out


def steady(run, metric="receipt"):
    path = run["dir"] / "loadgen" / "summary.json"
    if not path.is_file():
        return None
    summary = read_json(path)
    window = ((summary.get("windows") or {}).get("steady") or {})
    figures = window.get(metric) or {}
    counts = window.get("counts") or {}
    return {"count": figures.get("count"), "p50_us": figures.get("p50"), "p99_us": figures.get("p99"),
            "max_us": figures.get("max"), "timeouts": counts.get("timeouts"),
            "receipt_less_failures": counts.get("receipt_less_failures"), "void": summary.get("void"),
            "failure": summary.get("failure")}


def check_startup(evidence, problems):
    out = {}
    for mode, label, key in (("sigterm", f"{PREFIX}sigterm", "sigterm"), ("silent-pg", f"{PREFIX}silentpg", "silent-pg"),
                             ("silent-pg", f"{PREFIX}silentpg-api", "silent-pg-api")):
        run = evidence.run(label)
        if not problems.need(run is not None, f"{label}: no counted attempt"):
            continue
        record = run["record"]
        problems.need(exit_code(record) == 0, f"{label}: exit {exit_code(record)}")
        problems.need((record.get("parameters") or {}).get("mode", mode) == mode, f"{label}: mode")
        path = run["dir"] / str(record.get("startup") or "startup.json")
        if not problems.need(path.is_file(), f"{label}: startup.json missing"):
            continue
        rows = read_json(path)
        # Two repetitions per side in AB/BA order (go, java, java, go); each row holds its mode's figures under
        # "sigterm" or "silent_pg".
        sides = [r.get("side") for r in rows]
        problems.need(sides == ["go", "java", "java", "go"], f"{label}: sides {sides}")
        problems.need([r.get("repetition") for r in rows] == list(range(len(rows))), f"{label}: repetitions")
        reps = []
        for row in rows:
            problems.need(row.get("mode") == mode, f"{label}: row mode {row.get('mode')}")
            if mode == "sigterm":
                fig = row.get("sigterm") or {}
                ok = isinstance(fig.get("stop_to_die_ms"), (int, float)) and fig["stop_to_die_ms"] >= 0 \
                    and fig.get("exit_code") == 0 and fig.get("inspect_exit_code") == 0 \
                    and fig.get("killed_after_grace") is False
                problems.need(ok, f"{label} {row.get('side')}: stop_to_die_ms {fig.get('stop_to_die_ms')} "
                                  f"exit {fig.get('exit_code')}/{fig.get('inspect_exit_code')} "
                                  f"killed {fig.get('killed_after_grace')}")
                reps.append({"side": row.get("side"), "repetition": row.get("repetition"),
                             "stop_to_die_ms": round(fig.get("stop_to_die_ms") or 0, 1),
                             "exit_code": fig.get("exit_code"), "killed_after_grace": fig.get("killed_after_grace")})
            else:
                fig = row.get("silent_pg") or {}
                if fig.get("exited"):
                    ok = isinstance(fig.get("start_to_exit_ms"), (int, float)) and fig["start_to_exit_ms"] >= 0 \
                        and fig.get("exit_code") is not None
                else:
                    ok = fig.get("exited") is False and fig.get("start_to_exit_ms") is None \
                        and fig.get("readyz_at_timeout") is not None
                problems.need(ok, f"{label} {row.get('side')}: silent-pg row incomplete")
                reps.append({"side": row.get("side"), "repetition": row.get("repetition"),
                             "exited": fig.get("exited"), "exit_timeout_s": fig.get("exit_timeout_s"),
                             "start_to_exit_ms": None if fig.get("start_to_exit_ms") is None
                             else round(fig["start_to_exit_ms"], 1),
                             "exit_code": fig.get("exit_code"), "restarted": fig.get("restarted"),
                             "readyz_at_timeout": fig.get("readyz_at_timeout")})
        if key == "silent-pg-api":
            # control-api against a silent PostgreSQL exits (D-30): the exit path runs on real containers.
            problems.need(all(rep["exited"] for rep in reps) and len(reps) == 4,
                          f"{label}: control-api did not exit in every repetition")
        out[key] = reps
    return out


def check_failover(evidence, problems):
    out = {}
    for side in ("go", "java"):
        label = f"{PREFIX}fo-{side}"
        run = evidence.run(label)
        if not problems.need(run is not None, f"{label}: no counted attempt"):
            continue
        record = run["record"]
        problems.need(exit_code(record) == 0, f"{label}: exit {exit_code(record)}")
        # Run through the frozen entry (java/perf/failover.py run): its parameters are in run.json.
        problems.need(record.get("parameters") == {"mode": "failover", "side": side, "gateway": "gateway-a",
                                                   "warmup_s": 20.0, "settle_s": 30.0},
                      f"{label}: parameters {record.get('parameters')}")
        summary = record.get("failover") or {}
        path = run["dir"] / str(summary.get("file") or "failover.json")
        if not problems.need(path.is_file(), f"{label}: failover.json missing"):
            continue
        document = read_json(path)
        devices = document.get("devices") or []
        affected = devices
        problems.need(summary.get("complete") is True and document.get("complete") is True, f"{label}: not complete")
        problems.need(len(affected) >= 1 and all(d.get("complete") for d in affected), f"{label}: incomplete devices")
        problems.need(not document.get("load_errors"), f"{label}: load errors {document.get('load_errors')}")
        # Recompute every per-device time from the committed session and acknowledgement rows.
        again = failover.failover_times(document.get("kill_us"), document.get("killed_gateway"),
                                        document.get("sessions") or [], document.get("acks") or [])
        strip = lambda rows: [{k: v for k, v in row.items() if k != "client_ack_ms"} for row in rows]
        for key in ("affected", "incomplete", "complete", "reconnect_ms", "ack_ms"):
            problems.need(again[key] == document.get(key), f"{label}: {key} differs from the recomputed failover")
        problems.need(strip(again["devices"]) == strip(devices), f"{label}: devices differ from the recomputed failover")
        problems.need(summary.get("killed_gateway") == "gateway-a", f"{label}: killed {summary.get('killed_gateway')}")
        state = summary.get("killed_state") or document.get("killed_state") or {}
        problems.need(state.get("ExitCode") == 137, f"{label}: killed container exit code {state.get('ExitCode')}")
        out[side] = {"affected": len(affected), "reconnect_ms": document.get("reconnect_ms"),
                     "ack_ms": document.get("ack_ms"), "client_ack_ms": document.get("client_ack_ms"),
                     "killed_exit_code": state.get("ExitCode"), "commands": document.get("commands")}
    return out


def check_headerload(evidence, problems):
    out = {}
    for n in (10, 100):
        label = f"{PREFIX}hl-{n}"
        run = evidence.run(label)
        if not problems.need(run is not None, f"{label}: no counted attempt"):
            continue
        record = run["record"]
        problems.need(exit_code(record) == 0, f"{label}: exit {exit_code(record)}")
        # Run through the frozen entry (java/perf/headerload.py perf): its parameters are in run.json.
        problems.need(record.get("parameters") == {"mode": "headerload", "side": "java", "service": "gateway-a",
                                                   "connections": n, "head_bytes": 8192, "head_mode": "partial",
                                                   "hold_s": 20.0, "path": "/healthz", "pace_s": 0.0,
                                                   "connect_timeout_s": 5.0},
                      f"{label}: parameters {record.get('parameters')}")
        path = run["dir"] / "headerload.json"
        if not problems.need(path.is_file(), f"{label}: headerload.json missing"):
            continue
        document = read_json(path)
        rows = document.get("records") or []
        held = sum(1 for r in rows if r.get("opened") and not r.get("closed_by_server"))
        answered = sum(1 for r in rows if r.get("status"))
        sent = {r.get("sent") for r in rows}
        problems.need(len(rows) == n and held == n and answered == 0, f"{label}: {held} of {n} held, {answered} answered")
        problems.need(sent == {document.get("head_bytes")} and document.get("head_bytes") == 8192,
                      f"{label}: head sizes {sorted(sent, key=str)}")
        summary = record.get("headerload") or {}
        problems.need(summary.get("still_open") == held and summary.get("connections") == n,
                      f"{label}: run.json summary differs from headerload.json")
        out[str(n)] = {"connections": n, "held": held, "head_bytes": document.get("head_bytes"),
                       "hold_s": document.get("hold_s"), "service": summary.get("service"),
                       "container": container_figures(run, [summary.get("service") or "gateway-a"])}
    return out


def check_lab_run(evidence, problems):
    label = f"{PREFIX}lab"
    run = evidence.run(label)
    if not problems.need(run is not None, f"{label}: no counted attempt"):
        return {}
    record = run["record"]
    problems.need(exit_code(record) == 0, f"{label}: exit {exit_code(record)}")
    problems.need(record.get("build_args") == {"MAVEN_ARGS": "-Dfrj.selftest.unused=true"},
                  f"{label}: build_args {record.get('build_args')}")
    variant = [b for b in record.get("image_builds") or [] if b.get("build_args")]
    rebuilt = record.get("default_rebuilds") or []
    problems.need(bool(variant), f"{label}: no variant build recorded")
    problems.need({b.get("image") for b in variant} <= {b.get("image") for b in rebuilt},
                  f"{label}: a variant image was not rebuilt with the defaults")
    problems.need(all(b.get("id") for b in rebuilt), f"{label}: a default rebuild has no id")
    reliability = run["dir"] / "raw" / "reliability.json"
    scenarios = None
    if problems.need(reliability.is_file(), f"{label}: raw/reliability.json missing"):
        doc = read_json(reliability)
        items = doc.get("scenarios") if isinstance(doc, dict) else doc
        scenarios = len(items or [])
        problems.need(scenarios == 8, f"{label}: {scenarios} scenarios")
    return {"build_args": record.get("build_args"), "variant_builds": sorted(b.get("image") for b in variant),
            "default_rebuilds": sorted(b.get("image") for b in rebuilt), "scenarios": scenarios}


def check_overhead(evidence, problems):
    out = {}
    for kind in OVERHEAD:
        label = f"{PREFIX}oh-{kind}"
        run = evidence.run(label)
        if not problems.need(run is not None, f"{label}: no counted attempt"):
            continue
        record = run["record"]
        problems.need(exit_code(record) == 0, f"{label}: exit {exit_code(record)}")
        want = {} if kind == "none" else {"control-api": [kind], "gateway-a": [kind]}
        problems.need((record.get("jvm_record_plan") or {}) == want, f"{label}: jvm_record_plan")
        figures = steady(run)
        problems.need(figures is not None and not figures["void"] and not figures["failure"], f"{label}: void or failed")
        tmpfs = {}
        if kind != "none":
            # Every stored record of the cell is checked like the GC cells' (hashes, parse, NMT stop and clients).
            jvm = jvm_figures(evidence, label, problems, want)
            for service, entry in (record.get("jvm_records") or {}).items():
                tmpfs[service] = {"tmpfs_used_bytes": entry.get("tmpfs_used_bytes"),
                                  "bytes": (entry.get(kind) or {}).get("bytes"),
                                  "gzip_bytes": (entry.get(kind) or {}).get("gzip_bytes"),
                                  "figures": jvm.get(service)}
        out[kind] = {"steady_receipt": figures, "containers": container_figures(run, ["gateway-a", "control-api"]),
                     "records": tmpfs}
    return out

# The second sample of the overhead cells quoted in P5-1.md: the superseded run on the code before the startup fix
# (the fix does not touch the open-loop path these cells use).
SECOND_SAMPLE = "p5-1-st-r3-"


def check_overhead_second_sample(evidence, problems):
    out = {}
    for kind in OVERHEAD:
        label = f"{SECOND_SAMPLE}oh-{kind}"
        entry = evidence.runs.get(label)
        if not problems.need(entry is not None and not entry["counted"], f"{label}: not in superseded/"):
            continue
        problems.need(exit_code(entry["record"]) == 0, f"{label}: exit {exit_code(entry['record'])}")
        out[kind] = {"steady_receipt": steady(entry), "containers": container_figures(entry, ["gateway-a", "control-api"])}
    return out


def check_all(directory):
    evidence = Evidence(directory)
    problems = Problems()
    results = {
        "commands": check_commands(evidence, problems),
        "gc": check_gc(evidence, problems),
        "overrides": check_overrides(evidence, problems),
        "aa": check_aa(evidence, problems),
        "sweep": check_sweep(evidence, problems),
        "negative": check_negative(evidence, problems),
        "pinned_fixture": check_pinned_fixture(problems),
        "startup": check_startup(evidence, problems),
        "failover": check_failover(evidence, problems),
        "headerload": check_headerload(evidence, problems),
        "lab_run": check_lab_run(evidence, problems),
        "overhead": check_overhead(evidence, problems),
        "overhead_second_sample": check_overhead_second_sample(evidence, problems),
    }
    return results, problems


def verify(directory):
    """(results, problems), with results.json compared to the recomputed figures."""
    results, problems = check_all(directory)
    path = pathlib.Path(directory) / "results.json"
    text = json.dumps(results, indent=2, sort_keys=True) + "\n"
    if not problems and (not path.is_file() or path.read_text(encoding="utf-8") != text):
        problems.append("results.json differs from the recomputed figures")
    return results, problems, text


# --- negative controls (--selftest): each changes one raw value of a copy and must make the check fail ------------

def _one(directory, pattern):
    found = sorted(pathlib.Path(directory).glob(pattern))
    if len(found) != 1:
        raise LookupError(f"{pattern}: {len(found)} files")
    return found[0]


def _edit_json(pattern, change):
    def apply(directory):
        path = _one(directory, pattern)
        body = read_json(path)
        change(body)
        path.write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return apply


def _edit_gzip(pattern, change):
    def apply(directory):
        path = _one(directory, pattern)
        path.write_bytes(gzip.compress(change(gzip.decompress(path.read_bytes())), mtime=0))
    return apply


def _edit_lines(pattern, change):
    def apply(directory):
        path = _one(directory, pattern)
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        change(rows)
        path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    return apply


def _remove(pattern):
    return lambda directory: _one(directory, pattern).unlink()


def _set_step(step, **values):
    def change(rows):
        for row in rows:
            if row.get("step") == step:
                row.update(values)
    return change


def _first(key, change):
    def apply(body):
        change(body[key][0])
    return apply


R = "runs/" + PREFIX
NEGATIVE_CONTROLS = [
    ("step exit code", _edit_lines("commands.jsonl", _set_step("gc-g1", exit_code=1))),
    ("negative control passed", _edit_lines("commands.jsonl", _set_step("neg-build-arg", exit_code=0))),
    ("host marker during a step", _edit_lines("commands.jsonl", _set_step("sweep", host_marker_appeared=True))),
    ("GC log byte", _edit_gzip(R + "gc-g1/jvm/gateway-a*gc*", lambda b: b.replace(b"Pause", b"Pausf", 1))),
    ("ZGC collector line", _edit_gzip(R + "gc-zgc/jvm/control-api*gc*", lambda b: b.replace(b"Using The Z", b"Using The Y", 1))),
    ("NMT summary in run.json", _edit_json(R + "gc-g1/run.json", lambda b: b["jvm_records"]["control-api"]["nmt"]
                                           ["summary"].update(total={"reserved": 1, "committed": 1}))),
    ("derived JFR print removed", _remove("derived/" + PREFIX + "gc-g1/gateway-a.jfr.json.gz")),
    ("dispatcher memory.max", _edit_json(R + "ov/run.json", lambda b: b["verified_stack"]["dispatcher"]["cgroup"]
                                         .update({"memory.max": "268435456"}))),
    ("gateway cpu.max", _edit_json(R + "ov/run.json", lambda b: b["verified_stack"]["gateway-b"]["cgroup"]
                                   .update({"cpu.max": "100000 100000"}))),
    ("A/A halves differ", _edit_json(R + "aa-p0-b/run.json", lambda b: b.update(java_tool_options="-XX:+UseG1GC"))),
    ("sweep decision", _edit_json("sweep.json", lambda b: b.update(held_sessions=400))),
    ("sweep level latency", _edit_json(R + "sw-s200/loadgen/summary.json",
                                       lambda b: b["windows"]["steady"]["receipt"].update(p99=10 ** 9))),
    ("missing-record attempt passed", _edit_json(R + "neg-missing/run.json", lambda b: b.update(exit_code=0))),
    ("two-keys left an attempt", lambda d: (pathlib.Path(d) / "runs" / (PREFIX + "neg-2k-p0-a")).mkdir(parents=True)
     or (pathlib.Path(d) / "runs" / (PREFIX + "neg-2k-p0-a") / "run.json").write_text("{}")),
    ("SIGTERM row missing", _edit_json(R + "sigterm/startup.json", lambda b: b.pop())),
    ("silent-pg exit time", _edit_json(R + "silentpg/startup.json",
                                        lambda b: b[0]["silent_pg"].update(start_to_exit_ms=-1.0))),
    ("SIGTERM killed after grace", _edit_json(R + "sigterm/startup.json",
                                              lambda b: b[1]["sigterm"].update(killed_after_grace=True))),
    ("two-keys refused for another reason", lambda d: (pathlib.Path(d) / "logs" / "neg-two-keys.log").write_text(
        "prereg.json is unreadable: [Errno 2] No such file or directory: 'prereg.json'\n")),
    ("failover session time", _edit_json(R + "fo-java/failover.json",
                                         lambda b: [s.update(started_us=s["started_us"] + 1000)
                                                    for s in b["sessions"] if s["started_us"] > b["kill_us"]])),
    ("failover parameters", _edit_json(R + "fo-java/run.json", lambda b: b["parameters"].update(settle_s=5.0))),
    ("failover killed exit", _edit_json(R + "fo-go/run.json", lambda b: b["failover"]["killed_state"]
                                        .update(ExitCode=0))),
    ("header connection closed", _edit_json(R + "hl-100/headerload.json",
                                            _first("records", lambda r: r.update(closed_by_server=True)))),
    ("lab default rebuild missing", _edit_json(R + "lab/run.json", lambda b: b.update(default_rebuilds=[]))),
    ("lab build argument", _edit_json(R + "lab/run.json", lambda b: b.update(build_args={}))),
    ("overhead record plan", _edit_json(R + "oh-jfr/run.json", lambda b: b.update(jvm_record_plan={}))),
    ("NMT without stopping the clients", _edit_json(R + "oh-nmt/run.json", lambda b: b["jvm_records"]["gateway-a"]
                                                    ["nmt"].update(clients_stopped_first=[]))),
    ("NMT client killed", _edit_json(R + "gc-g1/run.json", lambda b: b["jvm_records"]["control-api"]["nmt"]
                                     ["clients_stopped_first"][0].update(exit_code=137))),
    ("published figure", _edit_json("results.json", lambda b: b["overrides"]["dispatcher"].update(Memory=1))),
    ("derived JFR print from another record", _edit_gzip("derived/" + PREFIX + "gc-zgc/control-api.jfr.json.gz",
                                                         lambda raw: json.dumps(dict(json.loads(raw), source=json.loads(
                                                             raw)["source"] | {"sha256": "0" * 64})).encode())),
    ("A/A halves differ in a limit", _edit_json(R + "aa-p0-b/run.json", lambda b: b["limits"]["redis"]
                                                .update(memory=1))),
    ("NMT tracking category removed", _edit_json(R + "oh-nmt/run.json", lambda b: b["jvm_records"]["control-api"]
                                                 ["nmt"]["summary"]["categories"].pop("Native Memory Tracking"))),
    ("second overhead sample changed", _edit_json("superseded/" + SECOND_SAMPLE + "oh-nmt/loadgen/summary.json",
                                                  lambda b: b["windows"]["steady"]["receipt"].update(p99=1))),
    ("control-api silent-pg did not exit", _edit_json(R + "silentpg-api/startup.json",
                                                      lambda b: b[0]["silent_pg"].update(exited=False))),
]


def selftest():
    import shutil
    import tempfile
    _results, problems, _text = verify(HERE)
    if problems:
        print("FAIL the evidence does not pass unchanged:", problems[0])
        return 1
    failed = 0
    for name, apply in NEGATIVE_CONTROLS:
        with tempfile.TemporaryDirectory() as tmp:
            copy_dir = pathlib.Path(tmp) / "evidence"
            shutil.copytree(HERE, copy_dir, ignore=shutil.ignore_patterns("__pycache__"))
            try:
                apply(copy_dir)
            except (LookupError, KeyError, IndexError, TypeError) as exc:
                print(f"FAIL negative control {name}: could not apply ({exc})")
                failed += 1
                continue
            _results, problems, _text = verify(copy_dir)
            print(f"{'ok  ' if problems else 'FAIL'} {name}: {problems[0] if problems else 'check still passes'}")
            failed += 0 if problems else 1
    print(f"negative controls: {len(NEGATIVE_CONTROLS) - failed} of {len(NEGATIVE_CONTROLS)} caught")
    return 1 if failed else 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--selftest" in argv:
        return selftest()
    results, problems, text = verify(HERE)
    if "--write" in argv and problems == ["results.json differs from the recomputed figures"]:
        problems = []
    for problem in problems:
        print("FAIL", problem)
    if problems:
        return 1
    if "--write" in argv:
        (HERE / "results.json").write_text(text, encoding="utf-8")
        print("wrote results.json")
        return 0
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
