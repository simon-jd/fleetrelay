#!/usr/bin/env python3
"""Check the P5-6 evidence (G1 against generational ZGC, Serial as context) and recompute every published figure.

  python3 -B check.py              every check; recompute and compare with results.json and the rendered blocks
  python3 -B check.py --write      recompute and write results.json and README.md (only when every check passes)
  python3 -B check.py --render     --write, and also the result blocks of docs/java-port/phase5/P5-6.md
  python3 -B check.py --root DIR   the repository whose parsers to load (default: the directory above this file's
                                   docs/evidence/<dir>/; P56_ROOT does the same)

Layout of this directory: design.json and prereg.json; calibration/<label>/ and runs/<label>/ (published attempts,
`lab-run publish`), superseded/<label>/ (attempts of an earlier preregistration or fingerprint); window/ holding
cal-steps.jsonl (the calibration ledger: one row per attempt in the order run, plus the two-CPU decision row),
events.jsonl (design, prereg, marker and segment events), manifest.jsonl (the quiet window's manifest: label and
project per attempt), hostyield-<segment>.jsonl and quiet-<segment>.jsonl (neutral summaries), records/<label>.json
(an attempt refused before its directory existed); derived/<label>/<service>.jfr.json.gz (`jfr print --json` of the
attempt's JFR record with the build JDK, bound to the record by its SHA-256).

Invariants (contract P5-6): I1 counted runs match prereg.json; I2 every attempt, calibration included, is here;
I3 latencies from the CO-corrected interval logs, pauses from the GC logs and cross-checked with JFR (Serial and
the recording span as amendment AM3 reads them), every record complete; I4 the arms differ only in the collector
selection; I5 exclusive window and host-marker rules. The parsers are the repository's own
(java/loadgen/check/checker.py, java/perf/jvmrec.py, java/perf/quiet.py, java/scripts/lab_signatures.py), so a number
here is the number those tools give on the committed raw files.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import math
import os
import pathlib
import re
import statistics
import sys
from datetime import datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
PACKAGE_PREFIX = "p5-6-"
GROUP = ("control-api", "gateway-a", "gateway-b")
APP = ("control-api", "dispatcher", "gateway-a", "gateway-b")
GATEWAYS = ("gateway-a", "gateway-b")
ARMS_1C = ("serial", "g1", "zgc")
ARMS_2C = ("g1", "zgc")
SELECTOR_FLAGS = {"serial": "UseSerialGC", "g1": "UseG1GC", "zgc": "UseZGC"}
COLLECTOR_OF_ARM = {"serial": "serial", "g1": "g1", "zgc": "zgc"}
CAP_FLAGS = ("MaxHeapSize", "InitialHeapSize", "MinHeapSize", "MaxRAM", "ThreadStackSize", "MaxDirectMemorySize",
             "MaxMetaspaceSize", "ReservedCodeCacheSize")
MEMORY_STEP, CEILING, HALVINGS, LAB_MIB = 64, 1024, 4, 256
COUNTED_LABEL = re.compile(r"^(p5-6-[a-z0-9]+-)(?:t(\d+)-)?p(\d+)-([ab])$")
CAL_LABEL = re.compile(r"^p5-6-cal-(1c|2c)-(serial|g1|zgc)-s(\d+)-t(\d+)$")
STALL = re.compile(r"Allocation Stall \((?P<thread>.*)\) (?P<ms>\d+(?:\.\d+)?)ms$")
OTHER_COMPRESSION = {b"\xfd7zXZ": "xz", b"BZh": "bzip2", b"\x28\xb5\x2f\xfd": "zstd", b"PK\x03\x04": "zip",
                     b"\x04\x22\x4d\x18": "lz4"}
DURATION_TOLERANCE_MS = (0.05, 0.01)   # absolute ms, relative
MIB = 1024 * 1024
SPAN_SLACK_NS = 5_000_000   # the GC log's utctime has millisecond resolution; a pause logged in the millisecond the
                            # span's first pause or heartbeat starts is inside the span
SPAN_START_TYPES = ("jdk.GCPhasePause", "jdk.JavaThreadStatistics")   # P5-6 AM3 (b): not jdk.GarbageCollection


def find_root():
    env = os.environ.get("P56_ROOT")
    if "--root" in sys.argv:
        env = sys.argv[sys.argv.index("--root") + 1]
    if env:
        return pathlib.Path(env).resolve()
    for candidate in HERE.parents:
        if (candidate / "java" / "perf" / "perfkit.py").is_file():
            return candidate
    raise SystemExit("cannot find the repository: give --root or P56_ROOT")


ROOT = find_root()


def _load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.dont_write_bytecode = True
checker = _load("p56_checker", "java/loadgen/check/checker.py")
jvmrec = _load("p56_jvmrec", "java/perf/jvmrec.py")
quiet = _load("p56_quiet", "java/perf/quiet.py")
signatures = _load("p56_lab_signatures", "java/scripts/lab_signatures.py")


class Problems(list):
    def need(self, ok, text):
        if not ok:
            self.append(text)
        return bool(ok)


# --- reading -------------------------------------------------------------------------------------------------------

def read_json(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def read_jsonl(path):
    path = pathlib.Path(path)
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def sha256_file(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def gunzip_one(path):
    data = pathlib.Path(path).read_bytes()
    if data[:2] != b"\x1f\x8b":
        raise ValueError(f"{path} is not gzip")
    inner = gzip.decompress(data)
    if inner[:2] == b"\x1f\x8b":
        raise ValueError(f"{path} is gzip in gzip")
    return inner


def parse_utc(text):
    text = str(text).replace("Z", "+00:00")
    if re.search(r"[+-]\d{4}$", text):
        text = text[:-2] + ":" + text[-2:]
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def to_ns(moment):
    delta = moment - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta // timedelta(microseconds=1)) * 1000


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


# --- attempt records -----------------------------------------------------------------------------------------------

def cgroup_rows(directory):
    lines = gzip.decompress((directory / "samplers" / "cgroup.csv.gz").read_bytes()).decode("utf-8").splitlines()
    header = lines[0].split(",")
    rows = {}

    def num(value):
        return int(value) if value not in (None, "") else None

    for line in lines[1:]:
        row = dict(zip(header, line.split(",")))
        rows.setdefault(row["service"], []).append({
            "mono_ns": int(row["mono_ns"]), "utc": row["utc"], "usage_usec": int(row["usage_usec"]),
            "nr_throttled": num(row.get("nr_throttled")), "throttled_usec": num(row.get("throttled_usec")),
            "memory_current": int(row["memory_current"]), "memory_peak": num(row.get("memory_peak")),
            "rss_kib": num(row.get("rss_kib")), "file": num(row.get("file")),
        })
    for series in rows.values():
        series.sort(key=lambda r: r["mono_ns"])
    return rows


def wall_minus_mono(directory):
    lines = gzip.decompress((directory / "samplers" / "cgroup.csv.gz").read_bytes()).decode("utf-8").splitlines()
    row = dict(zip(lines[0].split(","), lines[1].split(",")))
    return to_ns(parse_utc(row["utc"])) - int(row["mono_ns"])


def value_at(series, t_ns, field):
    """``field`` linearly interpolated at t_ns between the samples around it (a counter: usage_usec, ...)."""
    before = [r for r in series if r["mono_ns"] <= t_ns and r[field] is not None]
    after = [r for r in series if r["mono_ns"] >= t_ns and r[field] is not None]
    if not before or not after:
        raise ValueError(f"no {field} sample on both sides of {t_ns}")
    left, right = before[-1], after[0]
    if right["mono_ns"] == left["mono_ns"]:
        return float(left[field])
    share = (t_ns - left["mono_ns"]) / (right["mono_ns"] - left["mono_ns"])
    return left[field] + share * (right[field] - left[field])


def rows_between(series, start_ns, end_ns):
    return [r for r in series if start_ns <= r["mono_ns"] <= end_ns]


def steady_bounds(directory):
    summary = read_json(directory / "loadgen" / "summary.json")
    cpu = summary["process_cpu"]
    return int(cpu["steady_from_ns"]), int(cpu["steady_until_ns"])


def service_events(directory):
    return read_jsonl(directory / "services" / "events.jsonl")


def service_state(directory):
    path = directory / "services" / "state.json"
    return read_json(path) if path.is_file() else {}


def memory_killed(directory):
    killed = set()
    for event in service_events(directory):
        if event.get("action") == "oom" or (event.get("action") == "die" and event.get("exit_code") in (137, 3)):
            killed.add(event.get("service"))
    for service, row in service_state(directory).items():
        if isinstance(row, dict) and row.get("oom_killed"):
            killed.add(service)
    return killed


def loadgen_summary(directory):
    path = directory / "loadgen" / "summary.json"
    return read_json(path) if path.is_file() else None


def gc_text(directory, run, service):
    entry = ((run.get("jvm_records") or {}).get(service) or {}).get("gc")
    if not entry:
        raise ValueError(f"{service} has no GC record")
    return gunzip_one(directory / run.get("jvm_records_dir", "jvm") / entry["file"]).decode("utf-8", "replace")


def integrity_problems(directory, run, services=GROUP):
    """Each published JVM record file still has the SHA-256 and size run.json gives (an edited file, not a failed
    run)."""
    out = []
    base = directory / run.get("jvm_records_dir", "jvm")
    for service in services:
        for kind in ("gc", "jfr"):
            item = ((run.get("jvm_records") or {}).get(service) or {}).get(kind)
            path = base / item["file"] if item else None
            if not item or not path.is_file():
                continue
            if sha256_file(path) != item.get("gzip_sha256"):
                out.append(f"{service} {kind} record gzip SHA-256 differs from run.json")
                continue
            try:
                raw = gunzip_one(path)
            except ValueError as exc:
                out.append(str(exc))
                continue
            if hashlib.sha256(raw).hexdigest() != item.get("sha256") or len(raw) != item.get("bytes"):
                out.append(f"{service} {kind} record SHA-256 or size differs from run.json")
    return out


def record_problems(directory, run, services=GROUP):
    """Every JVM record of the group services present, complete, bound by SHA-256, the GC log not rotated."""
    out = []
    records = run.get("jvm_records") or {}
    base = directory / run.get("jvm_records_dir", "jvm")
    for service in services:
        entry = records.get(service) or {}
        for kind in ("gc", "jfr"):
            item = entry.get(kind)
            if not item:
                out.append(f"{service} has no {kind} record")
                continue
            path = base / item["file"]
            if not path.is_file():
                out.append(f"{service} {kind} record {item['file']} is missing")
                continue
            if sha256_file(path) != item.get("gzip_sha256"):
                out.append(f"{service} {kind} record gzip SHA-256 differs")
                continue
            try:
                raw = gunzip_one(path)
            except ValueError as exc:
                out.append(str(exc))
                continue
            if hashlib.sha256(raw).hexdigest() != item.get("sha256") or len(raw) != item.get("bytes"):
                out.append(f"{service} {kind} record SHA-256 or size differs")
        gc = entry.get("gc") or {}
        if len(gc.get("files") or []) != 1:
            out.append(f"{service} GC log rotated ({len(gc.get('files') or [])} files)")
    return out


# --- classification (shared with the calibration driver) -----------------------------------------------------------

def attempt_problems(directory, run, sessions, counted=False):
    """Why an attempt does not hold (calibration) or failed (counted), in words; [] when it held. In a counted run
    timeouts, receipt-less failures and errors are results, not a failure (design.json repeat.failed)."""
    out = []
    if run.get("verdict") != "passed" or run.get("exit_code") != 0:
        failure = run.get("failure") or {}
        out.append(f"runner verdict {run.get('verdict')} exit {run.get('exit_code')}: "
                   f"{failure.get('step', '')} {failure.get('error', '')}".strip())
    if run.get("instrument_verdict") != "within":
        out.append(f"instrument_verdict {run.get('instrument_verdict')}")
    summary = loadgen_summary(directory)
    if summary is None:
        out.append("no loadgen summary")
    else:
        if summary.get("void") or summary.get("failure"):
            out.append(f"loadgen summary void or failed: {summary.get('void_reason') or summary.get('failure')}")
        counts = {} if counted else (summary.get("counts") or {})
        if int(counts.get("timeouts") or 0):
            out.append(f"{counts.get('timeouts')} timeouts")
        if int(counts.get("receipt_less_failures") or 0):
            out.append(f"{counts.get('receipt_less_failures')} receipt-less failures")
        if counts.get("errors"):
            out.append(f"errors {sorted(counts['errors'])}")
        if int((summary.get("start_checks") or {}).get("sessions") or 0) != sessions:
            out.append(f"sessions {((summary.get('start_checks') or {}).get('sessions'))} not {sessions}")
    killed = memory_killed(directory)
    if killed:
        out.append(", ".join(f"{s} killed at or exited on its memory limit" for s in sorted(killed)))
    other = sorted({f"{e.get('service')} {e.get('action')}" for e in service_events(directory)
                    if e.get("service") not in killed})
    if other:
        out.append("service events: " + ", ".join(other))
    restarted = sorted(s for s, row in service_state(directory).items()
                       if isinstance(row, dict) and int(row.get("restart_count") or 0) > 0 and s not in killed)
    if restarted:
        out.append("restarted: " + ", ".join(restarted))
    out += record_problems(directory, run)
    return out


UNHEALTHY = re.compile(r"container frj-(?P<label>[a-z0-9-]+)-(?P<service>control-api|dispatcher|gateway-a|gateway-b)-1 "
                       r"is unhealthy")


def start_failures(directory, run):
    """Application services compose reported unhealthy when the attempt failed in its setup step (design.json
    calibration.start_failure): the service did not start within its limit."""
    failure = run.get("failure") or {}
    path = directory / "compose-up.log"
    if failure.get("step") != "setup" or not path.is_file():
        return []
    found = set()
    for match in UNHEALTHY.finditer(path.read_text(errors="replace")):
        if match.group("label") == run.get("label"):
            found.add(match.group("service"))
    return sorted(found)


# P5-15 AM2.1 (field names as fixed in P5-15.md): when compose up exits non-zero or the /readyz wait times out
# (both fail the attempt at step setup), run.json holds setup_state.<service> = {status, health, oom_killed,
# exit_code, restart_count, oom_lines} per application service, read before cleanup. oom_lines is the number of
# lines naming OutOfMemoryError in the last 400 log lines; when the log could not be read it is null and the row
# carries log_error. A service without a container has the row {"error": "no container"}; a failed inspect leaves
# setup_state empty and sets the top-level setup_state_error. Absent on runs of a stack without the record.
SETUP_STATE_KEYS = ("status", "health", "oom_killed", "exit_code", "restart_count", "oom_lines")
SETUP_STATE_NOTES = ("error", "log_error")
MEMORY_EXIT_CODES = (137, 3)  # killed by the kernel or Docker at the limit; -XX:+ExitOnOutOfMemoryError


def setup_state(run):
    """{application service: {key: value}} of run.json's setup_state (P5-6 AM1.4 (a)); {} when not recorded. A row's
    error and log_error are kept when present."""
    state = run.get("setup_state")
    if not isinstance(state, dict):
        return {}
    out = {}
    for service, row in sorted(state.items()):
        if service not in APP or not isinstance(row, dict):
            continue
        item = {key: row.get(key) for key in SETUP_STATE_KEYS}
        item.update({key: row[key] for key in SETUP_STATE_NOTES if row.get(key) is not None})
        out[service] = item
    return out


def setup_state_memory(run):
    """Application services whose recorded state on a failed start shows the memory limit: an OOM kill, an exit
    code of a memory kill or of ExitOnOutOfMemoryError, or OutOfMemoryError lines in the log tail. A row without a
    container shows nothing; a log that could not be read (oom_lines null) is judged on the other fields."""
    found = []
    for service, row in setup_state(run).items():
        if row.get("error"):
            continue
        try:
            exit_code = int(row.get("exit_code")) if row.get("exit_code") is not None else None
        except (TypeError, ValueError):
            exit_code = None
        try:
            oom_lines = int(row.get("oom_lines")) if row.get("oom_lines") is not None else 0
        except (TypeError, ValueError):
            oom_lines = 0
        if row.get("oom_killed") is True or exit_code in MEMORY_EXIT_CODES or oom_lines > 0:
            found.append(service)
    return found


def setup_state_text(run):
    parts = ["%s: %s" % (service, ", ".join(f"{k} {row[k]}" for k in SETUP_STATE_KEYS + SETUP_STATE_NOTES
                                            if row.get(k) is not None))
             for service, row in setup_state(run).items()]
    if run.get("setup_state_error"):
        parts.append(f"setup_state_error {run['setup_state_error']}")
    return "; ".join(parts)


def rotated_services(run, services=GROUP):
    return sorted(s for s in services
                  if len((((run.get("jvm_records") or {}).get(s) or {}).get("gc") or {}).get("files") or []) > 1)


# P5-15 AM2.2: a record-step error names its service first ("<service>: gc log: ..."). jvmrec's GC log reader fails
# with this message when the log's first line (the collector) was rotated away, so no jvm_records are written and
# rotated_services cannot see the rotation; the service named in the error is the one whose log rotated.
GC_HEAD_LOST = re.compile(r"^(?P<service>[a-z0-9-]+): gc log: no 'Using <collector>' line")


def head_lost_services(run, services=GROUP):
    """Services whose GC log lost its start, from the record step's failure (P5-15 AM2.2); [] otherwise."""
    failure = run.get("failure") or {}
    if failure.get("step") != "jvm-records":
        return []
    m = GC_HEAD_LOST.match(str(failure.get("error") or ""))
    return [m.group("service")] if m and m.group("service") in services else []


MISSING_RECORD = re.compile(r"^\S+ (has no (gc|jfr) record|GC log rotated \(0 files\))$")


def classify(directory, run, sessions, counted=False):
    """(kind, killed, cause): kind is held, memory, rate, host or unclassified. A GC log that rotated is heap
    pressure (design.json calibration.gc_log_rotation): when it is the only problem besides the record step's own
    failure, the services whose logs rotated count as memory-limited."""
    problems = attempt_problems(directory, run, sessions, counted)
    if not problems:
        return "held", [], None
    killed = sorted(memory_killed(directory) & set(APP))
    cause = "; ".join(problems)
    if (run.get("failure") or {}).get("step") == "setup" and setup_state_text(run):
        cause += f"; setup state: {setup_state_text(run)}"
    if killed:
        return "memory", killed, cause
    unhealthy = start_failures(directory, run)
    from_state = setup_state_memory(run) if (run.get("failure") or {}).get("step") == "setup" else []
    if (unhealthy or from_state) and not signatures.find_signature(directory):
        return "memory", sorted(set(unhealthy) | set(from_state)), cause
    rotated = rotated_services(run)
    if rotated and all("GC log rotated" in p or p.startswith("runner verdict failed exit 1: jvm-records")
                       for p in problems):
        return "memory", rotated, cause
    # The log rotated far enough that its start is gone: the record step failed and no record was written.
    lost = head_lost_services(run)
    if lost and all(p.startswith("runner verdict failed exit 1: jvm-records") or MISSING_RECORD.match(p)
                    for p in problems):
        return "memory", lost, cause
    summary = loadgen_summary(directory) or {}
    if int((summary.get("counts") or {}).get("timeouts") or 0) or run.get("instrument_verdict") == "beyond":
        return "rate", [], cause
    if signatures.find_signature(directory):
        return "host", [], cause
    return "unclassified", [], cause


# --- calibration procedure -----------------------------------------------------------------------------------------

def cal_arms(cal_cell):
    return ARMS_1C if cal_cell == "1c" else ARMS_2C


def cal_start(design, rows, cal_cell):
    start = design["calibration"]["start"]
    if cal_cell == "1c":
        return {"rate": start["rate"], "gateway_mem_limit_mib": start["gateway_mem_limit_mib"],
                "control_api_mem_limit_mib": start["control_api_mem_limit_mib"], "dispatcher_mem_limit_mib": LAB_MIB,
                "gateway_cpus": 1}
    one = held_step(rows, "1c")
    return {"rate": one["rate"], "gateway_mem_limit_mib": one["gateway_mem_limit_mib"],
            "control_api_mem_limit_mib": one["control_api_mem_limit_mib"],
            "dispatcher_mem_limit_mib": one["dispatcher_mem_limit_mib"], "gateway_cpus": 2}


PARAM_KEYS = ("rate", "gateway_mem_limit_mib", "control_api_mem_limit_mib", "dispatcher_mem_limit_mib",
              "gateway_cpus")


def next_action(design, rows, cal_cell):
    """The calibration procedure of design.json as a function of the ledger so far.

    Returns {"action": "run", cal_cell, arm, step, try, label, <params>} | {"action": "held", step, ...} |
    {"action": "escalate", "reason": ...}."""
    cal = design["calibration"]
    mine = [r for r in rows if r.get("cal_cell") == cal_cell and r.get("arm")]
    arms = list(cal_arms(cal_cell))

    def run(arm, step, attempt, params):
        return dict(action="run", cal_cell=cal_cell, arm=arm, step=step, attempt=attempt,
                    label=f"p5-6-cal-{cal_cell}-{arm}-s{step}-t{attempt}", **params)

    if not mine:
        return run(arms[0], 0, 1, cal_start(design, rows, cal_cell))
    step = max(r["step"] for r in mine)
    at = [r for r in mine if r["step"] == step]
    params = {k: at[0][k] for k in PARAM_KEYS}
    last = mine[-1]
    if not last["held"]:
        if last["kind"] == "memory":
            new = dict(params)
            killed = set(last["killed"])
            if killed & set(GATEWAYS):
                new["gateway_mem_limit_mib"] += MEMORY_STEP
            if "control-api" in killed:
                new["control_api_mem_limit_mib"] += MEMORY_STEP
            if "dispatcher" in killed:
                new["dispatcher_mem_limit_mib"] += MEMORY_STEP
            if max(new["gateway_mem_limit_mib"], new["control_api_mem_limit_mib"],
                   new["dispatcher_mem_limit_mib"]) > CEILING:
                return {"action": "escalate", "reason": f"{last['label']}: a limit above {CEILING} MiB is needed"}
            return run(last["arm"], step + 1, 1, new)
        if last["kind"] == "rate":
            halvings = len({r["rate"] for r in mine}) - 1
            if halvings >= HALVINGS:
                return {"action": "escalate", "reason": f"{last['label']}: rate halved {halvings} times, still a "
                                                        "rate failure"}
            new = dict(params, rate=params["rate"] / 2)
            return run(last["arm"], step + 1, 1, new)
        if last["kind"] != "host":
            return {"action": "escalate", "reason": f"{last['label']}: {last['kind']}: {last.get('cause')}"}
    order = [at[0]["arm"]] + [a for a in arms if a != at[0]["arm"]]
    for arm in order:
        tries = sorted((r for r in at if r["arm"] == arm), key=lambda r: r["try"])
        if len(tries) >= 2 and tries[-1]["held"] and tries[-2]["held"]:
            continue
        if len(tries) >= cal["max_attempts_per_arm_step"]:
            return {"action": "escalate", "reason": f"{cal_cell} step {step}: {arm} ran "
                                                    f"{len(tries)} attempts without two consecutive holds"}
        return run(arm, step, len(tries) + 1, params)
    return dict(action="held", cal_cell=cal_cell, step=step, **params)


def held_step(rows, cal_cell):
    mine = [r for r in rows if r.get("cal_cell") == cal_cell and r.get("arm")]
    if not mine:
        raise ValueError(f"no calibration rows for {cal_cell}")
    step = max(r["step"] for r in mine)
    at = [r for r in mine if r["step"] == step]
    labels = {}
    for arm in cal_arms(cal_cell):
        tries = sorted((r for r in at if r["arm"] == arm), key=lambda r: r["try"])
        if len(tries) < 2 or not (tries[-1]["held"] and tries[-2]["held"]):
            raise ValueError(f"{cal_cell} step {step}: {arm} has no two consecutive held attempts")
        labels[arm] = [tries[-2]["label"], tries[-1]["label"]]
    return dict({k: at[0][k] for k in PARAM_KEYS}, step=step, labels=labels)


DOCKER_CFS_PERIOD_USEC = 100_000


def cfs_period_usec(run, service):
    """(period in microseconds, source) of a service's CPU limit: the second field of the cgroup's cpu.max as the
    runner verified it (run.json verified_stack), else Docker's default period."""
    text = ((((run.get("verified_stack") or {}).get(service) or {}).get("cgroup") or {}).get("cpu.max") or "")
    parts = text.split()
    if len(parts) == 2 and parts[1].isdigit() and int(parts[1]) > 0:
        return int(parts[1]), "verified cpu.max"
    return DOCKER_CFS_PERIOD_USEC, "Docker default"


def two_cpu_measures(directory, run, threshold):
    """Per service of one held ZGC attempt (P5-6 AM1.6): allocation stalls in the steady window, and the share of
    the steady window's CPU periods in which the cgroup was throttled (nr_throttled over the window divided by the
    window's length in periods of the service's cpu.max); the throttled time's share of the window is context."""
    out = {}
    rows = cgroup_rows(directory)
    start, end = steady_bounds(directory)
    shift = wall_minus_mono(directory)
    for service in GROUP:
        stalls = stall_figures(gc_text(directory, run, service), start + shift, end + shift)
        series = rows.get(service) or []
        window_usec = (end - start) / 1000.0
        period, source = cfs_period_usec(run, service)
        periods = window_usec / period
        throttled_periods = value_at(series, end, "nr_throttled") - value_at(series, start, "nr_throttled")
        throttled_time = value_at(series, end, "throttled_usec") - value_at(series, start, "throttled_usec")
        share = throttled_periods / periods
        out[service] = {"stalls": stalls["count"], "throttled_periods": round(throttled_periods, 3),
                        "window_periods": round(periods, 3), "period_usec": period, "period_source": source,
                        "throttled_share": round(share, 6),
                        "throttled_time_share": round(throttled_time / window_usec, 6),
                        "meets": stalls["count"] > 0 or share >= threshold}
    return out


def two_cpu_decision(design, rows, attempts):
    """The design's two-CPU rule on the held one-CPU step's two ZGC attempts. ``attempts`` maps label -> dir."""
    rule = design["calibration"]["two_cpu"]
    one = held_step(rows, "1c")
    per = {}
    for label in one["labels"]["zgc"]:
        directory = attempts[label]
        per[label] = two_cpu_measures(directory, read_json(directory / "run.json"),
                                      rule["throttled_share_threshold"])
    gateways = any(per[label][g]["meets"] for label in per for g in GATEWAYS)
    control_api = any(per[label]["control-api"]["meets"] for label in per)
    reasons = sorted(f"{label} {service}: stalls {m['stalls']}, throttled share {m['throttled_share']}"
                     for label, services in per.items() for service, m in services.items() if m["meets"])
    return {"kind": "two-cpu-decision", "needed": gateways and not control_api, "gateways": gateways,
            "control_api": control_api, "escalate": gateways and control_api, "reasons": reasons, "measures": per}


# --- per-run figures -----------------------------------------------------------------------------------------------

def gc_line_times(text):
    """[(wall ns, uptime s, tags, msg)] of every decorated line."""
    out = []
    for match in jvmrec.log_lines(text):
        out.append((to_ns(parse_utc(match.group("utc"))), float(match.group("up")), match.group("tags"),
                    match.group("msg").rstrip()))
    return out


def pauses_in_window(text, start_wall_ns, end_wall_ns):
    """(collector, [pause dicts with wall_ns]) of the pauses whose log line falls in [start, end)."""
    parsed = jvmrec.parse_gc_log(text)
    lines = gc_line_times(text)
    if not lines:
        raise ValueError("GC log has no decorated line")
    # uptime -> wall: one offset per JVM (the decorations come from one clock read per line)
    offsets = sorted(wall - int(up * 1e9) for wall, up, _t, _m in lines)
    offset = offsets[len(offsets) // 2]
    out = []
    for pause in parsed["pauses"]:
        wall = offset + int(pause["uptime_s"] * 1e9)
        out.append(dict(pause, wall_ns=wall))
    inside = [p for p in out if start_wall_ns <= p["wall_ns"] < end_wall_ns]
    return parsed["collector"], inside, out, parsed["unmatched_pause_lines"]


def pause_figures(pauses):
    values = sorted(p["ms"] for p in pauses)
    return {"count": len(values), "total_ms": round(sum(values), 6), "max_ms": values[-1] if values else 0.0,
            "p99_ms": jvmrec.percentile(values, 99) if values else 0.0}


def stall_figures(text, start_wall_ns, end_wall_ns):
    values = []
    for wall, _up, _tags, msg in gc_line_times(text):
        match = STALL.search(msg)
        if match and start_wall_ns <= wall < end_wall_ns:
            values.append(float(match.group("ms")))
    return {"count": len(values), "total_ms": round(sum(values), 6), "max_ms": max(values) if values else 0.0}


def iso_duration_ms(text):
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", str(text))
    if not match:
        raise ValueError(f"not an ISO-8601 duration: {text!r}")
    h, m, s = (float(g) if g else 0.0 for g in match.groups())
    return (h * 3600 + m * 60 + s) * 1000.0


def derived_jfr(evidence, label, service, run, directory):
    """The derived JFR document of one record; ValueError when it is missing or not bound to the stored record."""
    path = evidence / "derived" / label / f"{service}.jfr.json.gz"
    doc = json.loads(gunzip_one(path))
    item = run["jvm_records"][service]["jfr"]
    bound = doc.get("record") or {}
    if bound.get("sha256") != item["sha256"] or bound.get("gzip_sha256") != item["gzip_sha256"]:
        raise ValueError(f"{path.name}: not made from the stored record")
    if sha256_file(directory / run.get("jvm_records_dir", "jvm") / item["file"]) != item["gzip_sha256"]:
        raise ValueError(f"{path.name}: stored record changed")
    return doc


def safepoint_bounds(text):
    """[(gcId, uptime s, At safepoint ms or None)] of every [gc] pause line that ends a stop-the-world pause (Serial,
    Parallel, G1), in parse_gc_log's order: the At safepoint time of the first [safepoint] line after the pause line
    and before the next pause line; None when there is no such line (P5-6 AM3 (a))."""
    out, open_index = [], None
    for match in sorted(jvmrec.log_lines(text), key=lambda m: float(m.group("up"))):
        tags, msg = match.group("tags"), match.group("msg").rstrip()
        if tags == "gc":
            pause = jvmrec.STW_PAUSE.match(msg)
            if pause:
                out.append((int(pause.group("gc")), float(match.group("up")), None))
                open_index = len(out) - 1
        elif tags == "safepoint" and open_index is not None:
            point = jvmrec.SAFEPOINT.match(msg)
            if point:
                gc_id, up, _none = out[open_index]
                out[open_index] = (gc_id, up, int(point.group("at")) / 1e6)
                open_index = None
    return out


def with_safepoints(text, pauses):
    """The Serial log pauses (pauses_in_window's full list) with "safepoint_ms", the At safepoint time of the
    safepoint that closes each (None when the log has no such line)."""
    bounds = safepoint_bounds(text)
    if [(g, u) for g, u, _at in bounds] != [(p["gc"], p["uptime_s"]) for p in pauses]:
        raise ValueError("the GC log's pause lines and its safepoint lines do not pair up")
    return [dict(p, safepoint_ms=at) for p, (_g, _u, at) in zip(pauses, bounds)]


def span_start_ns(events):
    """The recording's span starts at its earliest jdk.GCPhasePause or jdk.JavaThreadStatistics event (P5-6 AM3 (b)):
    jdk.GarbageCollection is written when a collection ends and carries the collection's start, so a collection
    that began before the recording would move the start to a time when nothing was recorded."""
    starts = [to_ns(parse_utc(e["values"]["startTime"])) for e in events
              if e.get("type") in SPAN_START_TYPES and (e.get("values") or {}).get("startTime")]
    return min(starts) - SPAN_SLACK_NS


def as_ns(ms):
    """Milliseconds as whole nanoseconds: the JFR, GC-log and safepoint times compared without float noise."""
    return round(ms * 1e6)


def serial_problems(gc_id, mine, other):
    """P5-6 AM3 (a): pair one gcId's log pauses (uptime order) with its JFR pauses (start order); each must satisfy
    JFR duration <= log duration <= the At safepoint time of its safepoint. Returns (problems, log - JFR ms)."""
    problems, diffs = [], []
    for p, (_start, b, _name) in zip(sorted(mine, key=lambda q: q["uptime_s"]), sorted(other)):
        a, at = p["ms"], p.get("safepoint_ms")
        if at is None:
            problems.append(f"gcId {gc_id}: log pause {a} ms has no safepoint line")
        elif as_ns(a) < as_ns(b):
            problems.append(f"gcId {gc_id}: log pause {a} ms shorter than JFR {round(b, 6)} ms")
        elif as_ns(a) > as_ns(at):
            problems.append(f"gcId {gc_id}: log pause {a} ms longer than its safepoint ({round(at, 6)} ms at "
                            "safepoint)")
        else:
            diffs.append((as_ns(a) - as_ns(b)) / 1e6)
    return problems, diffs


def zgc_name(pause):
    """A ZGC log pause's name as JFR writes it: the name without the generation prefix, with the cause the log gives
    in parentheses ("Y: Pause Mark Start (Major)" -> "Pause Mark Start (Major)")."""
    return pause["name"] + (f" ({pause['cause']})" if pause.get("cause") else "")


def jfr_cross_check(pauses_all, doc, collector):
    """Match every GC-log pause inside the recording's span with jdk.GCPhasePause by gcId (count and durations).

    G1 and ZGC: durations within DURATION_TOLERANCE_MS; ZGC also by name (design.json: the same name without the
    generation prefix), durations paired within each name; the result adds the largest |log - JFR| in ms. Serial
    (P5-6 AM3 (a)): JFR <= log <= the pause's At safepoint time; pauses_all carries "safepoint_ms"
    (with_safepoints), and the result adds the log - JFR range."""
    events = (doc.get("document") or {}).get("recording", {}).get("events", [])
    beats = [to_ns(parse_utc(e["values"]["startTime"])) for e in events if e.get("type") == "jdk.JavaThreadStatistics"]
    if not beats:
        return {"error": "no jdk.JavaThreadStatistics event: the recording's span is unknown"}
    # the span: from the recording's earliest pause or heartbeat to its last heartbeat (JFR flushes once a second;
    # events after the last flush are lost at read-out, events before the recording started never exist)
    span = (span_start_ns(events), max(beats))
    jfr = {}
    for e in events:
        if e.get("type") != "jdk.GCPhasePause":
            continue
        values = e["values"]
        jfr.setdefault(int(values["gcId"]), []).append((to_ns(parse_utc(values["startTime"])),
                                                        iso_duration_ms(values["duration"]), values.get("name")))
    log = {}
    outside = 0
    for p in pauses_all:
        if span[0] <= p["wall_ns"] <= span[1]:
            log.setdefault(int(p["gc"]), []).append(p)
        else:
            outside += 1
    unmatched, diffs, gaps = [], [], []
    absolute, relative = DURATION_TOLERANCE_MS
    for gc_id, pauses in sorted(log.items()):
        other = jfr.get(gc_id, [])
        if len(other) != len(pauses):
            unmatched.append(f"gcId {gc_id}: {len(pauses)} log pauses, {len(other)} JFR")
            continue
        if collector == "serial":
            problems, more = serial_problems(gc_id, pauses, other)
            unmatched += problems
            diffs += more
            continue
        if collector == "zgc":
            names_log = sorted(zgc_name(p) for p in pauses)
            names_jfr = sorted(str(n) for _s, _d, n in other)
            if names_log != names_jfr:
                unmatched.append(f"gcId {gc_id}: pause names differ (log {names_log}, JFR {names_jfr})")
                continue
            pairs = []
            for name in sorted(set(names_log)):
                pairs += zip(sorted(p["ms"] for p in pauses if zgc_name(p) == name),
                             sorted(d for _s, d, n in other if n == name))
        else:
            pairs = zip(sorted(p["ms"] for p in pauses), sorted(d for _s, d, _n in other))
        for a, b in pairs:
            gaps.append(abs(as_ns(a) - as_ns(b)) / 1e6)
            if abs(a - b) > absolute + relative * max(a, b):
                unmatched.append(f"gcId {gc_id}: {a} ms against {round(b, 6)} ms")
    out = {"in_span": sum(len(v) for v in log.values()), "outside_span": outside, "unmatched": unmatched}
    if collector == "serial":
        diffs.sort()
        out["log_minus_jfr_ms"] = {"count": len(diffs), "min": round(diffs[0], 6) if diffs else None,
                                   "median": round(median(diffs), 6) if diffs else None,
                                   "max": round(diffs[-1], 6) if diffs else None}
    else:
        out["largest_log_jfr_gap_ms"] = round(max(gaps), 6) if gaps else None
    return out


def run_figures(evidence, directory, run, label):
    summary = read_json(directory / "loadgen" / "summary.json")
    warmup = int(run["parameters"]["warmup_seconds"])
    latency = {}
    for name in ("ack", "receipt"):
        intervals = checker.read_hlog(directory / "loadgen" / f"{name}.hlog")
        latency[name] = checker.figures(checker.merge_window(intervals, warmup, steady=True))
    steady_counts = summary["windows"]["steady"]["counts"]
    start, end = steady_bounds(directory)
    shift = wall_minus_mono(directory)
    rows = cgroup_rows(directory)
    acks = latency["ack"]["count"]
    services = {}
    for service in APP:
        series = rows.get(service) or []
        load = rows_between(series, start, end)
        entry = {
            "cpu_s_per_1000": round((value_at(series, end, "usage_usec") - value_at(series, start, "usage_usec"))
                                    / 1e6 / acks * 1000, 6) if acks else None,
            "nr_throttled": round(value_at(series, end, "nr_throttled") - value_at(series, start, "nr_throttled"), 3),
            "throttled_ms": round((value_at(series, end, "throttled_usec")
                                   - value_at(series, start, "throttled_usec")) / 1000.0, 3),
            "memory_current_mean_mib": round(mean(r["memory_current"] for r in load) / MIB, 3) if load else None,
            "memory_current_max_mib": round(max(r["memory_current"] for r in load) / MIB, 3) if load else None,
            "rss_mean_mib": round(mean(r["rss_kib"] for r in load) / 1024, 3) if load else None,
            "memory_peak_end_mib": round([r for r in series if r["mono_ns"] <= end][-1]["memory_peak"] / MIB, 3)
            if series and [r for r in series if r["mono_ns"] <= end][-1]["memory_peak"] is not None else None,
        }
        if service in GROUP:
            text = gc_text(directory, run, service)
            collector, inside, everything, unmatched_lines = pauses_in_window(text, start + shift, end + shift)
            entry.update(collector=collector, pauses=pause_figures(inside),
                         stalls=stall_figures(text, start + shift, end + shift),
                         unmatched_pause_lines=unmatched_lines,
                         tmpfs_used_mib=round(((run.get("jvm_records") or {}).get(service, {})
                                               .get("tmpfs_used_bytes") or 0) / MIB, 3))
            try:
                if collector == "serial":
                    everything = with_safepoints(text, everything)
                entry["jfr"] = jfr_cross_check(everything, derived_jfr(evidence, label, service, run, directory),
                                               collector)
            except (OSError, ValueError, KeyError) as exc:
                entry["jfr"] = {"error": str(exc)}
        services[service] = entry
    return {"latency": latency, "steady_submitted": int(steady_counts["submitted"]),
            "steady_timeouts": int(steady_counts.get("timeouts") or 0),
            "steady_errors": sum(int(v) for v in (steady_counts.get("errors") or {}).values()),
            "services": services}


STATISTICS = [("ack p99", None, lambda f: f["latency"]["ack"]["p99"] / 1000.0),
              ("ack p99.9", None, lambda f: f["latency"]["ack"]["p99.9"] / 1000.0)]
for _service in GROUP:
    STATISTICS += [
        ("pause count", _service, lambda f, s=_service: f["services"][s]["pauses"]["count"]),
        ("pause total ms", _service, lambda f, s=_service: f["services"][s]["pauses"]["total_ms"]),
        ("pause max ms", _service, lambda f, s=_service: f["services"][s]["pauses"]["max_ms"]),
        ("pause p99 ms", _service, lambda f, s=_service: f["services"][s]["pauses"]["p99_ms"]),
        ("CPU s per 1000", _service, lambda f, s=_service: f["services"][s]["cpu_s_per_1000"]),
        ("throttled ms", _service, lambda f, s=_service: f["services"][s]["throttled_ms"]),
        ("memory.current mean MiB", _service, lambda f, s=_service: f["services"][s]["memory_current_mean_mib"]),
        ("memory.current max MiB", _service, lambda f, s=_service: f["services"][s]["memory_current_max_mib"]),
        ("RSS mean MiB", _service, lambda f, s=_service: f["services"][s]["rss_mean_mib"]),
    ]


# --- evidence ------------------------------------------------------------------------------------------------------

def published_dirs(evidence):
    out = {}
    for area in ("calibration", "runs", "superseded"):
        base = evidence / area
        if base.is_dir():
            for d in sorted(p for p in base.iterdir() if p.is_dir()):
                out[d.name] = (area, d)
    return out


def file_problems(evidence):
    out = []
    for path in sorted(evidence.rglob("*")):
        if path.is_symlink():
            out.append(f"symbolic link {path.relative_to(evidence)}")
            continue
        if not path.is_file():
            continue
        head = path.open("rb").read(6)
        for magic, name in OTHER_COMPRESSION.items():
            if head.startswith(magic):
                out.append(f"{path.relative_to(evidence)} is {name}: only gzip is allowed")
        if head[:2] == b"\x1f\x8b":
            try:
                gunzip_one(path)
            except (OSError, ValueError, EOFError) as exc:
                out.append(f"{path.relative_to(evidence)}: {exc}")
        if path.suffix in (".jar", ".class", ".so") or (os.access(path, os.X_OK) and head[:4] == b"\x7fELF"):
            out.append(f"{path.relative_to(evidence)} is a binary")
    return out


GROUP_KEY = re.compile(r"^java_opts_append\[(?P<services>[^\]]*)\]$")


def group_key_problems(key):
    """P5-15 AM5.3: the option-group key must be the canonical spelling (services sorted by name, no spaces) and
    name exactly the group services; another order is refused, naming the canonical form."""
    m = GROUP_KEY.match(str(key))
    if not m:
        return [f"variant key {key!r} is not an option-group key"]
    services = m.group("services").split(",")
    canonical = "java_opts_append[" + ",".join(sorted(set(s.strip() for s in services))) + "]"
    out = []
    if services != sorted(set(services)):
        out.append(f"variant key {key} is not the canonical spelling {canonical}")
    if set(s.strip() for s in services) != set(GROUP):
        out.append(f"variant key {key} does not name the group services {','.join(GROUP)}")
    return out


def group_variant_problems(cell):
    """P5-15 AM5.3/AM6.2: in a compared cell every group service's A and B values differ; in an A/A cell they are
    equal on every service. A mixture is refused either way."""
    values = {}
    for letter in ("A", "B"):
        value = (cell.get("variants") or {}).get(letter)
        values[letter] = {s: (value if isinstance(value, str) else (value or {}).get(s)) for s in GROUP}
    same = [s for s in GROUP if values["A"][s] == values["B"][s]]
    if cell.get("kind") == "java-aa":
        return [] if len(same) == len(GROUP) else [f"A/A cell differs on {', '.join(s for s in GROUP if s not in same)}"]
    return [f"compared cell has equal A and B values on {', '.join(same)}"] if same else []


def expected_overrides(cell, letter):
    """The cell's overrides with the variant's value on every group service (perfkit's _with_variant)."""
    overrides = json.loads(json.dumps(cell["overrides"]))
    value = cell["variants"][letter]
    appended = overrides.setdefault("java_opts_append", {})
    for service in GROUP:
        appended[service] = value if isinstance(value, str) else value[service]
    return overrides


def arm_of_value(value, design):
    found = [arm for arm, selector in design["arms"].items() if str(value).split()[:1] == [selector]]
    return found[0] if len(found) == 1 else None


def flags_problems(directory, arm):
    out = []
    caps = {}
    for service in GROUP:
        path = directory / f"flags-generated-{service}.txt"
        if not path.is_file():
            out.append(f"no PrintFlagsFinal record for {service}")
            continue
        flags = {}
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = re.match(r"\s*\S+\s+(\w+)\s+:?=\s+(\S+)", line)
            if m:
                flags[m.group(1)] = m.group(2)
        chosen = [a for a, flag in SELECTOR_FLAGS.items() if flags.get(flag) == "true"]
        if chosen != [arm]:
            out.append(f"{service}: PrintFlagsFinal selects {chosen}, the arm is {arm}")
        caps[service] = {name: flags.get(name) for name in CAP_FLAGS}
    return out, caps


class Evidence:
    def __init__(self, evidence):
        self.dir = evidence
        self.problems = Problems()
        self.design = read_json(evidence / "design.json")
        self.prereg_path = evidence / "prereg.json"
        self.prereg = read_json(self.prereg_path)
        self.prereg_sha = sha256_file(self.prereg_path)
        self.events = read_jsonl(evidence / "window" / "events.jsonl")
        self.cal_rows = read_jsonl(evidence / "window" / "cal-steps.jsonl")
        self.manifest = read_jsonl(evidence / "window" / "manifest.jsonl")
        self.dirs = published_dirs(evidence)
        self.runs = {}
        for label, (_area, d) in self.dirs.items():
            if (d / "run.json").is_file():
                self.runs[label] = read_json(d / "run.json")

    # I1 ----------------------------------------------------------------------------------------------------------
    def check_prereg(self):
        p, need = self.prereg, self.problems.need
        need(p.get("design") == self.design, "I1: prereg.json's design differs from design.json")
        need(p.get("design_sha256") == sha256_file(self.dir / "design.json"), "I1: design_sha256 differs")
        design_events = [e for e in self.events if e.get("event") == "design"]
        prereg_events = [e for e in self.events if e.get("event") == "prereg"]
        need(len(design_events) == 1 and design_events[0].get("value") == p.get("design_sha256"),
             "I1: the design is not recorded once in window/events.jsonl")
        need(len(prereg_events) == 1 and prereg_events[0].get("value") == self.prereg_sha,
             "I1: prereg.json is not recorded once in window/events.jsonl")
        cal_starts = [r["start_utc"] for r in self.cal_rows if r.get("arm")]
        if design_events and cal_starts:
            need(parse_utc(design_events[0]["utc"]) < parse_utc(min(cal_starts)),
                 "I1: the design was recorded after the first calibration attempt")
        counted = [self.runs[l]["start"] for l in self.runs if COUNTED_LABEL.match(l)]
        if counted:
            need(parse_utc(p["created_utc"]) < parse_utc(min(counted)),
                 "I1: prereg.json was written after the first counted run")
        cal_ends = [r["end_utc"] for r in self.cal_rows if r.get("arm")]
        if cal_ends:
            need(parse_utc(max(cal_ends)) < parse_utc(p["created_utc"]),
                 "I1: a calibration attempt ended after prereg.json was written")
        for problem in group_key_problems(self.design.get("variant_key")):
            need(False, f"I1: design {problem}")
        need(p.get("experiment_parameters") == self.design.get("experiment_parameters"),
             "I1: experiment_parameters differ from the design")
        for name, cell in (p.get("cells") or {}).items():
            spec = self.design["cells"].get(name)
            if not need(spec is not None, f"I1: cell {name} is not in the design"):
                continue
            need(cell.get("variant_key") == self.design["variant_key"], f"I1: {name} variant key differs")
            for problem in group_key_problems(cell.get("variant_key")) + group_variant_problems(cell):
                need(False, f"I1: {name} {problem}")
            need(cell.get("kind") == spec["kind"], f"I1: {name} kind differs")
            for letter in ("A", "B"):
                need(arm_of_value(cell["variants"][letter], self.design) == spec[letter],
                     f"I1: {name} variant {letter} is not arm {spec[letter]}")
            rest = {str(cell["variants"][x]).split(None, 1)[1] if " " in str(cell["variants"][x]) else ""
                    for x in ("A", "B")}
            need(len(rest) == 1 and rest == {self.prereg["recording"]["options"]},
                 f"I4: {name} variants differ beyond the selector, or carry other recording options")
            params = cell["parameters"]
            need(params["rate"] * params["steady_seconds"] >= self.design["durations"]["min_counted_commands"],
                 f"I1: {name} steady window holds fewer than the minimum counted commands")

    def check_counted_run(self, label, run, cell_name, letter):
        need = self.problems.need
        cell = self.prereg["cells"][cell_name]
        need(run.get("prereg_sha256") == self.prereg_sha, f"I1: {label} prereg SHA-256 differs")
        need(run.get("prereg_cell") == cell_name, f"I1: {label} cell {run.get('prereg_cell')} is not {cell_name}")
        need(run.get("fingerprint") == self.prereg["fingerprint"], f"I1: {label} fingerprint differs")
        need(run.get("variant") == letter, f"I1: {label} variant {run.get('variant')} is not {letter}")
        need(run.get("parameters") == cell["parameters"], f"I1: {label} parameters differ from the cell")
        need(run.get("overrides") == expected_overrides(cell, letter), f"I1: {label} overrides differ from the cell")
        need(run.get("limits") == cell["limits"], f"I1: {label} limits differ from the cell")
        need(run.get("cpusets") == cell["cpusets"], f"I1: {label} cpusets differ from the cell")
        for tag, image_id in (run.get("image_ids") or {}).items():
            need(self.prereg["image_ids"].get(tag) == image_id, f"I1: {label} image {tag} differs from prereg")

    # I4 ----------------------------------------------------------------------------------------------------------
    def check_arms(self, label, directory, run, arm):
        need = self.problems.need
        appended = (run.get("overrides") or {}).get("java_opts_append") or {}
        values = {appended.get(s) for s in GROUP}
        need(len(values) == 1, f"I4: {label} the group services carry different options")
        need(arm_of_value(next(iter(values)), self.design) == arm, f"I4: {label} options are not arm {arm}")
        problems, caps = flags_problems(directory, arm)
        for text in problems:
            self.problems.append(f"I4: {label} {text}")
        for service in GROUP:
            try:
                collector, *_rest = pauses_in_window(gc_text(directory, run, service), 0, 0)
            except ValueError as exc:
                self.problems.append(f"I3: {label} {service}: {exc}")
                continue
            need(collector == COLLECTOR_OF_ARM[arm], f"I4: {label} {service} GC log says {collector}, arm {arm}")
        return caps

    # calibration ---------------------------------------------------------------------------------------------------
    def check_calibration(self):
        need = self.problems.need
        rows = []
        decisions = [r for r in self.cal_rows if r.get("kind") == "two-cpu-decision"]
        for row in self.cal_rows:
            if row.get("kind") == "two-cpu-decision":
                continue
            expected = next_action(self.design, rows, row["cal_cell"])
            same = expected.get("action") == "run" and all(
                expected[k] == row[k] for k in ("arm", "step", "label") + PARAM_KEYS) and expected["attempt"] == row["try"]
            need(same, f"calibration: {row['label']} is not the step the procedure gives ({expected})")
            area_dir = self.dirs.get(row["label"])
            if area_dir and area_dir[0] == "calibration" and (area_dir[1] / "run.json").is_file():
                self.check_cal_run(row, read_json(area_dir[1] / "run.json"))
                kind, killed, _cause = classify(area_dir[1], read_json(area_dir[1] / "run.json"), self.design["sessions"])
                need(kind == row["kind"] and killed == row["killed"] and row["held"] == (kind == "held"),
                     f"calibration: {row['label']} recorded {row['kind']} {row['killed']}, the record gives "
                     f"{kind} {killed}")
            elif not (self.dir / "window" / "records" / f"{row['label']}.json").is_file():
                self.problems.append(f"I2: calibration attempt {row['label']} is not published")
            rows.append(row)
        one = next_action(self.design, rows, "1c")
        need(one.get("action") == "held", f"calibration: the one-CPU cell did not end held ({one})")
        if one.get("action") != "held":
            return
        attempts = {label: d for label, (area, d) in self.dirs.items() if area == "calibration"}
        if not need(len(decisions) == 1, "calibration: expected one two-CPU decision row"):
            return
        try:
            decided = two_cpu_decision(self.design, rows, attempts)
        except (KeyError, ValueError, OSError) as exc:
            self.problems.append(f"calibration: two-CPU decision not recomputable: {exc}")
            return
        need({k: decided[k] for k in ("needed", "gateways", "control_api", "escalate")}
             == {k: decisions[0].get(k) for k in ("needed", "gateways", "control_api", "escalate")},
             "calibration: the recorded two-CPU decision differs from the rule's")
        index = self.cal_rows.index(decisions[0])
        before = [r for r in self.cal_rows[:index] if r.get("arm")]
        need(all(r["cal_cell"] == "1c" for r in before) and not any(
            r.get("cal_cell") == "2c" for r in self.cal_rows[:index]),
            "calibration: the two-CPU decision was not taken right after the one-CPU cell held")
        if decided["needed"]:
            two = next_action(self.design, rows, "2c")
            need(two.get("action") == "held", f"calibration: the two-CPU cell did not end held ({two})")
        else:
            need(not any(r.get("cal_cell") == "2c" for r in rows), "calibration: two-CPU attempts without need")
        cells = set(self.prereg.get("cells") or {})
        need(("g1-vs-zgc-2cpu" in cells) == bool(decided["needed"]),
             "I1: prereg.json's two-CPU cells do not follow the decision")
        held1 = held_step(rows, "1c")
        for name in ("aa", "g1-vs-zgc", "serial-vs-g1"):
            cell = (self.prereg.get("cells") or {}).get(name)
            if not need(cell is not None, f"I1: prereg.json has no cell {name}"):
                continue
            need(cell["parameters"]["rate"] == held1["rate"], f"I1: {name} rate is not the calibrated rate")
            ov = cell["overrides"]
            need(ov.get("gateway_mem_limit_mib", LAB_MIB) == held1["gateway_mem_limit_mib"]
                 and ov.get("control_api_mem_limit_mib", LAB_MIB) == held1["control_api_mem_limit_mib"]
                 and ov.get("dispatcher_mem_limit_mib", LAB_MIB) == held1["dispatcher_mem_limit_mib"],
                 f"I1: {name} limits are not the calibrated limits")

    def check_cal_run(self, row, run):
        """The attempt ran at the row's limits and CPUs with the row's arm and the preregistered recording."""
        need = self.problems.need
        ov = run.get("overrides") or {}
        for key in ("gateway_mem_limit_mib", "control_api_mem_limit_mib", "dispatcher_mem_limit_mib"):
            need(ov.get(key, LAB_MIB) == row[key], f"calibration: {row['label']} {key} {ov.get(key, LAB_MIB)} is "
                                                   f"not the row's {row[key]}")
        need(ov.get("gateway_cpus", 1) == row["gateway_cpus"], f"calibration: {row['label']} gateway_cpus differs")
        appended = ov.get("java_opts_append") or {}
        values = {appended.get(s) for s in GROUP}
        need(len(values) == 1 and arm_of_value(next(iter(values)), self.design) == row["arm"],
             f"calibration: {row['label']} options are not arm {row['arm']} on every group service")
        recording = (self.prereg.get("recording") or {}).get("options")
        if len(values) == 1 and recording:
            need(str(next(iter(values))).split(None, 1)[1:] == [recording],
                 f"calibration: {row['label']} recording options differ from the preregistered ones")
        need(run.get("label") == row["label"], f"calibration: {row['label']} run.json names {run.get('label')}")

    # I2 ----------------------------------------------------------------------------------------------------------
    def check_attempts(self):
        need = self.problems.need
        known = {r["label"] for r in self.cal_rows if r.get("label")}
        for label, (area, _d) in self.dirs.items():
            if area == "calibration":
                need(label in known and CAL_LABEL.match(label), f"I2: calibration/{label} has no ledger row")
            elif area == "runs":
                need(COUNTED_LABEL.match(label) is not None, f"I2: runs/{label} is not a counted label")
        records = {p.stem for p in (self.dir / "window" / "records").glob("*.json")} \
            if (self.dir / "window" / "records").is_dir() else set()
        for row in self.manifest:
            label = row.get("label", "")
            if label.startswith(PACKAGE_PREFIX):
                need(label in self.dirs or label in records, f"I2: manifest attempt {label} is not published")
        manifest_labels = {row.get("label") for row in self.manifest}
        for label in self.dirs:
            if self.dirs[label][0] == "runs":
                need(label in manifest_labels, f"I5: counted attempt {label} is not in the window's manifest")

    # I5 ----------------------------------------------------------------------------------------------------------
    def segments(self):
        starts = {e["segment"]: parse_utc(e["utc"]) for e in self.events if e.get("event") == "segment_start"}
        ends = {e["segment"]: parse_utc(e["utc"]) for e in self.events if e.get("event") == "segment_end"}
        return {s: (starts[s], ends.get(s)) for s in starts}

    def check_window(self, groups):
        need = self.problems.need
        segments = self.segments()
        need(bool(segments), "I5: no segment in window/events.jsonl")
        markers = [(parse_utc(e["utc"]), e) for e in self.events if e.get("event") in ("marker", "marker_deleted")]
        for name, (start, end) in sorted(segments.items()):
            if not need(end is not None, f"I5: segment {name} has no end"):
                continue
            state = None
            for moment, e in markers:
                if moment <= start:
                    state = e
            need(state is not None and state["event"] == "marker" and state["value"].get("wp") == "P5-6",
                 f"I5: no host marker written before segment {name}")
            if state is not None and state["event"] == "marker":
                need(parse_utc(state["value"]["until"]) >= end, f"I5: marker until ends before segment {name}")
            need(not any(start <= m <= end and e["event"] == "marker_deleted" for m, e in markers),
                 f"I5: marker deleted inside segment {name}")
            yields = read_jsonl(self.dir / "window" / f"hostyield-{name}.jsonl")
            before = [y for y in yields if parse_utc(y["utc"]) <= start]
            if need(bool(before), f"I5: no host-yield check before segment {name}"):
                last = before[-1]
                ok = all(last.get(k) for k in ("gpu_lock_free", "other_build_lock_free", "other_worker_idle")) \
                    and int(last.get("other_containers") or 0) == 0
                window = self.dir / "window" / "window.json"
                background = read_json(window).get("background_load", {}).get(name) if window.is_file() else None
                need(ok or bool(background), f"I5: host not yielded at the last check before {name} and no "
                                             "background-load statement")
                need((start - parse_utc(last["utc"])).total_seconds() <= 330,
                     f"I5: the last host-yield check is more than 5 min 30 s before segment {name}")
            need((self.dir / "window" / f"quiet-{name}.jsonl").is_file(), f"I5: no quiet summary for {name}")
        if markers:
            need(markers[-1][1]["event"] == "marker_deleted", "I5: the marker was not deleted after the window")
        summary_rows = []
        for name in segments:
            summary_rows += read_jsonl(self.dir / "window" / f"quiet-{name}.jsonl")
        voided = set(quiet.voided_groups(summary_rows, groups))
        for group in groups:
            start, end = parse_utc(group["start"]), parse_utc(group["end"])
            need(any(s <= start and e is not None and end <= e for s, e in segments.values()),
                 f"I5: group {group['name']} is not inside one segment")
        return voided

    # pairs --------------------------------------------------------------------------------------------------------
    def counted(self):
        """{cell: {pair k: {try r: {letter: label}}}} from runs/."""
        prefixes = {v: k for k, v in (self.prereg.get("label_prefixes") or {}).items()}
        out = {}
        for label, (area, _d) in self.dirs.items():
            if area != "runs":
                continue
            m = COUNTED_LABEL.match(label)
            if not m or m.group(1) not in prefixes:
                self.problems.append(f"I1: {label} names no preregistered cell")
                continue
            cell = prefixes[m.group(1)]
            attempt = int(m.group(2) or 1)
            out.setdefault(cell, {}).setdefault(int(m.group(3)), {}).setdefault(attempt, {})[m.group(4).upper()] = label
        return out

    def run(self):
        need = self.problems.need
        self.problems += [f"I3: {t}" for t in file_problems(self.dir)]
        self.check_prereg()
        self.check_calibration()
        self.check_attempts()
        layout = self.counted()
        groups, used, attempts = [], {}, []
        figures = {}
        for cell_name, pairs in sorted(layout.items()):
            cell = self.prereg["cells"][cell_name]
            spec = self.design["cells"][cell_name]
            n = cell["parameters"]["pairs"]
            need(sorted(pairs) == list(range(n)), f"I1: {cell_name} pairs {sorted(pairs)} are not 0..{n - 1}")
            for k, tries in sorted(pairs.items()):
                need(sorted(tries) == list(range(1, len(tries) + 1)), f"I2: {cell_name} pair {k} tries not 1..n")
                need(len(tries) <= 4, f"repeat: {cell_name} pair {k} has more than three repeats")
                for attempt, halves in sorted(tries.items()):
                    if not need(set(halves) == {"A", "B"}, f"I2: {cell_name} pair {k} try {attempt} lacks a half"):
                        continue
                    order = ["A", "B"] if k % 2 == 0 else ["B", "A"]
                    first, second = (self.runs[halves[x]] for x in order)
                    need(parse_utc(first["end"]) <= parse_utc(second["start"]),
                         f"I1: {cell_name} pair {k} try {attempt} ran out of order")
                    name = f"{cell_name}/p{k}/t{attempt}"
                    groups.append({"name": name, "start": first["start"], "end": second["end"]})
        voided = self.check_window(groups)
        for cell_name, pairs in sorted(layout.items()):
            cell = self.prereg["cells"][cell_name]
            spec = self.design["cells"][cell_name]
            for k, tries in sorted(pairs.items()):
                chosen = None
                for attempt, halves in sorted(tries.items()):
                    if set(halves) != {"A", "B"}:
                        continue
                    status, causes, caps = "valid", [], {}
                    for letter, label in sorted(halves.items()):
                        directory = self.dirs[label][1]
                        run = self.runs[label]
                        arm = spec[letter]
                        self.check_counted_run(label, run, cell_name, letter)
                        caps[letter] = self.check_arms(label, directory, run, arm)
                        for text in integrity_problems(directory, run):
                            self.problems.append(f"I3: {label} {text}")
                        problems = attempt_problems(directory, run, self.design["sessions"], counted=True)
                        if problems:
                            status = "failed"
                            causes.append(f"{label}: " + "; ".join(problems))
                    need(caps.get("A") == caps.get("B"), f"I4: {cell_name} pair {k} try {attempt} heap or memory "
                                                         "caps differ between the arms")
                    if f"{cell_name}/p{k}/t{attempt}" in voided:
                        status = "void" if status == "valid" else status
                        causes.append("quiet window")
                    if chosen is not None:
                        need(False, f"repeat: {cell_name} pair {k} try {attempt} ran after a valid try")
                    if status == "valid" and chosen is None:
                        chosen = attempt
                    attempts.append({"cell": cell_name, "pair": k, "try": attempt, "status": status,
                                     "labels": dict(sorted(halves.items())), "causes": causes,
                                     "used": status == "valid" and chosen == attempt})
                last_causes = [a for a in attempts if a["cell"] == cell_name and a["pair"] == k][-1:]
                if not need(chosen is not None, f"repeat: {cell_name} pair {k} has no valid try (escalate); last "
                                                f"try: {'; '.join(last_causes[0]['causes']) if last_causes else '-'}"):
                    continue
                used.setdefault(cell_name, {})[k] = tries[chosen]
                for letter, label in tries[chosen].items():
                    try:
                        figures[label] = run_figures(self.dir, self.dirs[label][1], self.runs[label], label)
                    except (OSError, ValueError, KeyError) as exc:
                        self.problems.append(f"I3: {label}: {exc}")
                        continue
                    f = figures[label]
                    need(f["steady_submitted"] >= self.design["durations"]["min_counted_commands"],
                         f"I1: {label} steady window sent {f['steady_submitted']} commands")
                    for service in GROUP:
                        jfr = f["services"][service].get("jfr") or {}
                        need(not jfr.get("error") and not jfr.get("unmatched"),
                             f"I3: {label} {service} JFR cross-check: {jfr.get('error') or jfr.get('unmatched')}")
                        need(f["services"][service]["unmatched_pause_lines"] == 0,
                             f"I3: {label} {service} has GC pause lines the parser does not read")
        return {"attempts": attempts, "used": used, "figures": figures}


# --- tables --------------------------------------------------------------------------------------------------------

def per_arm_values(used, figures, cell, letter, getter):
    out = []
    for k in sorted(used.get(cell, {})):
        label = used[cell][k][letter]
        out.append(getter(figures[label]) if label in figures else None)
    return out


def noise(used, figures, aa_cell, getter):
    diffs = []
    for k in sorted(used.get(aa_cell, {})):
        a, b = (figures.get(used[aa_cell][k][x]) for x in ("A", "B"))
        if a is None or b is None:
            return None
        va, vb = getter(a), getter(b)
        if va is None or vb is None:
            return None
        diffs.append(abs(va - vb))
    return max(diffs) if diffs else None


def verdict(diff, noise_range):
    """P5-6 AM1.3: a difference (B median minus A median) counts only when its magnitude is strictly greater than
    the noise range (the largest |A - B| over the A/A cell's counted pairs); equal to the range is within noise."""
    if diff is None or noise_range is None:
        return "no verdict"
    return "difference" if abs(diff) > noise_range else "within noise"


def tables(evidence, result):
    design = evidence.design
    used, figures = result["used"], result["figures"]
    out = {}
    for cell in evidence.prereg.get("window_order", []):
        if cell not in used or design["cells"][cell]["kind"] == "java-aa":
            continue
        aa = "aa-2cpu" if cell.endswith("-2cpu") else "aa"
        rows = []
        for stat, service, getter in STATISTICS:
            a = per_arm_values(used, figures, cell, "A", getter)
            b = per_arm_values(used, figures, cell, "B", getter)
            ma, mb, nz = median(a), median(b), noise(used, figures, aa, getter)
            diff = None if ma is None or mb is None else mb - ma
            rows.append({"statistic": stat, "service": service or "-", "A": rnd(ma), "A_range": rnd(spread(a)),
                         "B": rnd(mb), "B_range": rnd(spread(b)), "B_minus_A": rnd(diff), "noise": rnd(nz),
                         "verdict": verdict(diff, nz)})
        counts = [figures[used[cell][k][x]]["latency"]["ack"]["count"] for k in used[cell] for x in ("A", "B")
                  if used[cell][k][x] in figures]
        out[cell] = {"A": design["cells"][cell]["A"], "B": design["cells"][cell]["B"], "rows": rows,
                     "p999_rests_on_min": min(counts) if counts else None}
    return out


def spread(values):
    values = [v for v in values if v is not None]
    return max(values) - min(values) if values else None


def rnd(value):
    if value is None:
        return None
    return float(f"{value:.4g}")


def render_tables(table_doc):
    lines = []
    for cell, doc in table_doc.items():
        lines.append(f"<!-- p5-6:{cell} begin -->")
        lines.append(f"A = {doc['A']}, B = {doc['B']}; medians over the used pairs, range in parentheses; noise = "
                     f"the largest per-pair A/A difference of the same CPU plan, and B − A is a difference only "
                     f"when its magnitude is strictly greater; p99.9 rests on at least {doc['p999_rests_on_min']} "
                     "acknowledged commands per run.")
        lines.append("")
        lines.append("| statistic | service | A median (range) | B median (range) | B − A | noise | verdict |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in doc["rows"]:
            lines.append(f"| {r['statistic']} | {r['service']} | {r['A']} ({r['A_range']}) | {r['B']} "
                         f"({r['B_range']}) | {r['B_minus_A']} | {r['noise']} | {r['verdict']} |")
        lines.append(f"<!-- p5-6:{cell} end -->")
        lines.append("")
    return "\n".join(lines)


def detail_rows(evidence, result):
    """Per cell, arm and group service: ZGC allocation stalls, the JFR cross-check counts, GC-log and JFR bytes in
    /tmp at read-out (medians over the arm's used runs; stalls are 0 for Serial and G1 by construction)."""
    used, figures = result["used"], result["figures"]
    rows = []
    for cell in evidence.prereg.get("window_order", []):
        if cell not in used:
            continue
        for letter in ("A", "B"):
            arm = evidence.design["cells"][cell][letter]
            labels = [used[cell][k][letter] for k in sorted(used[cell]) if used[cell][k][letter] in figures]
            for service in GROUP:
                svc = [figures[label]["services"][service] for label in labels]
                rows.append({
                    "cell": cell, "variant": letter, "arm": arm, "service": service,
                    "stalls": rnd(median([s["stalls"]["count"] for s in svc])),
                    "stall_total_ms": rnd(median([s["stalls"]["total_ms"] for s in svc])),
                    "jfr_matched": sum((s.get("jfr") or {}).get("in_span", 0) for s in svc),
                    "log_outside_jfr_span": sum((s.get("jfr") or {}).get("outside_span", 0) for s in svc),
                    "tmpfs_mib": rnd(median([s["tmpfs_used_mib"] for s in svc])),
                    "timeouts": sum(figures[label]["steady_timeouts"] for label in labels),
                    "log_minus_jfr": serial_gap(svc),
                    "largest_log_jfr_gap_ms": largest_gap(svc),
                })
    return rows


def serial_gap(svc):
    """P5-6 AM3 (a): the GC-log minus JFR pause durations of Serial runs (pauses compared, smallest, median of the
    runs' medians, largest); None for the other collectors."""
    gaps = [(s.get("jfr") or {}).get("log_minus_jfr_ms") for s in svc]
    gaps = [g for g in gaps if g and g.get("count")]
    if not gaps:
        return None
    return {"count": sum(g["count"] for g in gaps), "min": rnd(min(g["min"] for g in gaps)),
            "median": rnd(median([g["median"] for g in gaps])), "max": rnd(max(g["max"] for g in gaps))}


def largest_gap(svc):
    """G1 and ZGC: the largest |GC log - JFR| pause duration in ms over the arm's used runs (None for Serial, whose
    log - JFR range has its own table)."""
    gaps = [(s.get("jfr") or {}).get("largest_log_jfr_gap_ms") for s in svc]
    gaps = [g for g in gaps if g is not None]
    return max(gaps) if gaps else None


def render_detail(rows):
    lines = ["<!-- p5-6:detail begin -->",
             "Medians over the used runs of each arm (stalls, /tmp); sums over them (JFR pauses matched, GC-log pauses "
             "outside the recording's span, steady-window timeouts).", "",
             "| cell | arm | service | ZGC allocation stalls | stall total ms | pauses matched in JFR | largest "
             "log − JFR gap ms | log pauses outside the JFR span | /tmp MiB at read-out | timeouts |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        gap = r.get("largest_log_jfr_gap_ms")
        lines.append(f"| {r['cell']} | {r['variant']} ({r['arm']}) | {r['service']} | {r['stalls']} | "
                     f"{r['stall_total_ms']} | {r['jfr_matched']} | {'-' if gap is None else gap} | "
                     f"{r['log_outside_jfr_span']} | {r['tmpfs_mib']} | {r['timeouts']} |")
    lines += ["", "G1 and ZGC: a log pause matches its JFR pause (same GC id; ZGC also the same name, the log's cause "
              "included, without the generation prefix) when the durations differ by at most 0.05 ms + 1 %; the "
              "largest difference observed is listed. ZGC's pauses are shorter than that tolerance, so for ZGC the "
              "count and the names are what the tolerance leaves to check."]
    serial = [r for r in rows if r.get("log_minus_jfr")]
    if serial:
        lines += ["", "Serial (amendment AM3): the GC log times each pause over a wider scope than JFR's GC Pause "
                  "phase, so a log pause matches its JFR pause when JFR <= log <= the At safepoint time of the "
                  "safepoint that closes it. The pause figures come from the GC log. GC-log minus JFR, in ms, over "
                  "the used runs:", "",
                  "| cell | arm | service | pauses compared | smallest | median of the runs' medians | largest |",
                  "|---|---|---|---|---|---|---|"]
        for r in serial:
            g = r["log_minus_jfr"]
            lines.append(f"| {r['cell']} | {r['variant']} ({r['arm']}) | {r['service']} | {g['count']} | {g['min']} | "
                         f"{g['median']} | {g['max']} |")
    lines.append("<!-- p5-6:detail end -->")
    return "\n".join(lines) + "\n"


# --- supplementary blocks (not preregistered; no verdict) ---------------------------------------------------------

COLLECTOR_ORDER = ("serial", "g1", "zgc")
NR_THROTTLED = {s: (lambda f, s=s: f["services"][s]["nr_throttled"]) for s in GROUP}


def collector_statistics():
    """The preregistered statistics with nr_throttled after each service's throttled time."""
    out = []
    for stat, service, getter in STATISTICS:
        out.append((stat, service, getter))
        if stat == "throttled ms":
            out.append(("nr_throttled", service, NR_THROTTLED[service]))
    return out


def arm_columns(evidence, result):
    """[(collector, cell, labels)] of every arm of every cell, the A/A cell's two halves as one column, in collector
    order (serial, g1, zgc) and then the window's cell order."""
    used, figures = result["used"], result["figures"]
    cols = []
    for cell in evidence.prereg.get("window_order", []):
        if cell not in used:
            continue
        spec = evidence.design["cells"][cell]
        letters = [("A", "B")] if spec["kind"] == "java-aa" else [("A",), ("B",)]
        for group in letters:
            labels = [used[cell][k][x] for k in sorted(used[cell]) for x in group if used[cell][k][x] in figures]
            cols.append((spec[group[0]], cell, labels))
    return sorted(cols, key=lambda c: COLLECTOR_ORDER.index(c[0]) if c[0] in COLLECTOR_ORDER else len(COLLECTOR_ORDER))


def collector_table(evidence, result):
    """Contract scope 4: one table, collector by statistic, per service: the median of each arm's used runs, per cell
    (the G1 arm runs in three cells and is listed once per cell)."""
    figures = result["figures"]
    cols = arm_columns(evidence, result)
    rows = []
    for stat, service, getter in collector_statistics():
        values = []
        for _collector, _cell, labels in cols:
            got = [getter(figures[label]) for label in labels]
            values.append(rnd(median([v for v in got if v is not None])))
        rows.append({"statistic": stat, "service": service or "-", "medians": values})
    return {"columns": [{"collector": c, "cell": cell, "runs": len(labels)} for c, cell, labels in cols],
            "rows": rows}


def render_collectors(doc):
    head = " | ".join(f"{c['collector']} ({c['cell']}, {c['runs']} runs)" for c in doc["columns"])
    lines = ["<!-- p5-6:collectors begin -->",
             "Median of each arm's used runs, per cell; the A/A cell's two halves form one column. Context for the "
             "paired tables, which hold the verdicts. nr_throttled is the count of throttled CPU periods in the steady "
             "window, read at its edges like the CPU time and therefore fractional.", "",
             f"| statistic | service | {head} |", "|---|---|" + "---|" * len(doc["columns"])]
    for r in doc["rows"]:
        lines.append(f"| {r['statistic']} | {r['service']} | " + " | ".join(str(v) for v in r["medians"]) + " |")
    lines.append("<!-- p5-6:collectors end -->")
    return "\n".join(lines) + "\n"


STATE_PROBE = ("dispatcher", "cpu_s_per_1000")
STATE_SERVICE_STATISTICS = [
    ("pause count", lambda svc: svc["pauses"]["count"]), ("pause total ms", lambda svc: svc["pauses"]["total_ms"]),
    ("pause p99 ms", lambda svc: svc["pauses"]["p99_ms"]), ("pause max ms", lambda svc: svc["pauses"]["max_ms"]),
    ("CPU s per 1000", lambda svc: svc["cpu_s_per_1000"]), ("throttled ms", lambda svc: svc["throttled_ms"])]


def state_split(evidence, result):
    """Supplementary, chosen after the window: each used counted run in one of two host states by its dispatcher's CPU
    seconds per 1,000 acknowledged commands (the dispatcher's image, options and limits are equal in every arm), the
    runs' values split at their largest gap; per cell and arm the runs in each state, and per collector and state
    (all cells pooled) the medians of the dispatcher's CPU, ack p99 and each group service's pause and CPU figures."""
    used, figures = result["used"], result["figures"]
    runs = []
    for cell in evidence.prereg.get("window_order", []):
        for k in sorted(used.get(cell, {})):
            for letter in ("A", "B"):
                label = used[cell][k][letter]
                if label in figures:
                    value = figures[label]["services"][STATE_PROBE[0]][STATE_PROBE[1]]
                    runs.append({"cell": cell, "letter": letter, "arm": evidence.design["cells"][cell][letter],
                                 "label": label, "probe": value})
    values = sorted(r["probe"] for r in runs if r["probe"] is not None)
    if len(values) < 2:
        return None
    gap_at = max(range(len(values) - 1), key=lambda i: values[i + 1] - values[i])
    low, high = values[:gap_at + 1], values[gap_at + 1:]
    threshold = (low[-1] + high[0]) / 2.0
    for r in runs:
        r["state"] = None if r["probe"] is None else ("slow" if r["probe"] > threshold else "fast")
    cells = []
    for cell in evidence.prereg.get("window_order", []):
        for letter in ("A", "B"):
            mine = [r for r in runs if r["cell"] == cell and r["letter"] == letter]
            if mine:
                cells.append({"cell": cell, "variant": letter, "arm": mine[0]["arm"],
                              "slow": sorted(r["label"] for r in mine if r["state"] == "slow"),
                              "fast": sorted(r["label"] for r in mine if r["state"] == "fast")})
    arms, services = [], []
    for collector in COLLECTOR_ORDER:
        for state in ("slow", "fast"):
            labels = [r["label"] for r in runs if r["arm"] == collector and r["state"] == state]
            if not labels:
                continue
            f = [figures[label] for label in labels]
            arms.append({"collector": collector, "state": state, "runs": len(labels),
                         "dispatcher_cpu_s_per_1000": rnd(median([x["services"]["dispatcher"]["cpu_s_per_1000"]
                                                                  for x in f])),
                         "ack_p99_ms": rnd(median([x["latency"]["ack"]["p99"] / 1000.0 for x in f]))})
            for service in GROUP:
                services.append({"collector": collector, "state": state, "service": service, "runs": len(labels),
                                 "medians": {name: rnd(median([getter(x["services"][service]) for x in f]))
                                             for name, getter in STATE_SERVICE_STATISTICS}})
    return {"probe": f"{STATE_PROBE[0]} {STATE_PROBE[1]}", "fast_range": [rnd(low[0]), rnd(low[-1])],
            "slow_range": [rnd(high[0]), rnd(high[-1])], "threshold": rnd(threshold),
            "runs": {r["label"]: r["state"] for r in runs}, "cells": cells, "arms": arms, "services": services}


def render_states(doc):
    lines = ["<!-- p5-6:states begin -->"]
    if not doc:
        lines += ["No state split (fewer than two runs).", "<!-- p5-6:states end -->"]
        return "\n".join(lines) + "\n"
    lines += [f"Supplementary, defined after the window: not preregistered, no verdict. Each used counted run is put "
              f"in a host state by its dispatcher's CPU seconds per 1,000 acknowledged commands (the dispatcher's "
              f"image, options and limits are the same in every arm); the runs' values split at their largest gap "
              f"into {doc['fast_range'][0]} to {doc['fast_range'][1]} (fast) and {doc['slow_range'][0]} to "
              f"{doc['slow_range'][1]} (slow).", "",
              "| cell | arm | slow runs | fast runs |", "|---|---|---|---|"]
    for c in doc["cells"]:
        lines.append(f"| {c['cell']} | {c['variant']} ({c['arm']}) | {len(c['slow'])} | {len(c['fast'])} |")
    lines += ["", "Medians per collector and state, every cell's runs of that collector pooled:", "",
              "| collector | state | runs | dispatcher CPU s per 1000 | ack p99 ms |", "|---|---|---|---|---|"]
    for a in doc["arms"]:
        lines.append(f"| {a['collector']} | {a['state']} | {a['runs']} | {a['dispatcher_cpu_s_per_1000']} | "
                     f"{a['ack_p99_ms']} |")
    names = [name for name, _g in STATE_SERVICE_STATISTICS]
    lines += ["", "| collector | state | service | runs | " + " | ".join(names) + " |",
              "|---|---|---|---|" + "---|" * len(names)]
    for s in doc["services"]:
        lines.append(f"| {s['collector']} | {s['state']} | {s['service']} | {s['runs']} | "
                     + " | ".join(str(s["medians"][n]) for n in names) + " |")
    lines.append("<!-- p5-6:states end -->")
    return "\n".join(lines) + "\n"


def render_two_cpu(cal_rows):
    """The two-CPU decision row as text and a table (P5-6 AM1.6), with AM1.2's statement when only control-api met
    the test."""
    rows = [r for r in cal_rows if r.get("kind") == "two-cpu-decision"]
    if not rows:
        return ["No two-CPU decision recorded."]
    d = rows[0]
    lines = [f"Needed: {d.get('needed')} (gateways {d.get('gateways')}, control-api {d.get('control_api')}). A service "
             "meets the test when either held ZGC attempt shows an allocation stall in its steady window or its "
             "cgroup throttled in at least 10 % of the window's CPU periods.", "",
             "| attempt | service | stalls | throttled periods / window periods | share | throttled time share | "
             "meets |", "|---|---|---|---|---|---|---|"]
    for label, services in sorted((d.get("measures") or {}).items()):
        for service, m in sorted(services.items()):
            lines.append(f"| {label} | {service} | {m.get('stalls')} | {m.get('throttled_periods')} / "
                         f"{m.get('window_periods')} | {m.get('throttled_share')} | {m.get('throttled_time_share')} | "
                         f"{m.get('meets')} |")
    if d.get("control_api") and not d.get("gateways"):
        lines += ["", "Only control-api met the test: it ran at one CPU in every cell, its throttled time per run is "
                      "in the result tables, and the conclusion states this limit."]
    return lines


def render_readme(evidence, result, table_doc):
    attempts = result["attempts"]
    lines = ["# P5-6 evidence: G1 against generational ZGC, Serial as context (Java only)", "",
             f"prereg.json SHA-256 `{evidence.prereg_sha}`; `python3 -B check.py` recomputes every figure below.",
             "", "## Attempts", "", "| cell | pair | try | status | used | labels |", "|---|---|---|---|---|---|"]
    for a in attempts:
        lines.append(f"| {a['cell']} | {a['pair']} | {a['try']} | {a['status']} | {'yes' if a['used'] else 'no'} | "
                     f"{', '.join(a['labels'].values())} |")
    lines += ["", "## Calibration", "", "| label | step | rate | gateways MiB | control-api MiB | gateway CPUs | "
              "held | kind |", "|---|---|---|---|---|---|---|---|"]
    for r in evidence.cal_rows:
        if r.get("arm"):
            lines.append(f"| {r['label']} | {r['step']} | {r['rate']} | {r['gateway_mem_limit_mib']} | "
                         f"{r['control_api_mem_limit_mib']} | {r['gateway_cpus']} | {r['held']} | {r['kind']} |")
    lines += ["", "## Two-CPU decision", ""] + render_two_cpu(evidence.cal_rows)
    lines += ["", "## Results", "", render_tables(table_doc), "", "## Stalls, JFR cross-check, recording bytes", "",
              render_detail(detail_rows(evidence, result)), "", "## Collector by statistic", "",
              render_collectors(collector_table(evidence, result)), "", "## Host states (supplementary)", "",
              render_states(state_split(evidence, result))]
    return "\n".join(lines) + "\n"


def replace_blocks(text, rendered):
    out = text
    for match in re.finditer(r"(<!-- p5-6:([a-z0-9-]+) begin -->.*?<!-- p5-6:\2 end -->)", rendered, re.S):
        block, name = match.group(1), match.group(2)
        pattern = re.compile(rf"<!-- p5-6:{re.escape(name)} begin -->.*?<!-- p5-6:{re.escape(name)} end -->", re.S)
        out = pattern.sub(lambda _m: block, out)
    return out


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    evidence = Evidence(HERE)
    result = evidence.run()
    table_doc = tables(evidence, result)
    detail = detail_rows(evidence, result)
    collectors = collector_table(evidence, result)
    states = state_split(evidence, result)
    rendered = (render_tables(table_doc) + "\n" + render_detail(detail) + "\n" + render_collectors(collectors) + "\n"
                + render_states(states))
    results_doc = {"attempts": result["attempts"], "tables": table_doc, "detail": detail,
                   "collectors": collectors, "states": states,
                   "figures": {label: result["figures"][label] for label in sorted(result["figures"])}}
    readme = render_readme(evidence, result, table_doc)
    doc_path = ROOT / "docs" / "java-port" / "phase5" / "P5-6.md"
    if "--write" in argv or "--render" in argv:
        if evidence.problems:
            for p in evidence.problems:
                print(p)
            print(f"{len(evidence.problems)} problem(s): nothing written")
            return 1
        (HERE / "results.json").write_text(json.dumps(results_doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (HERE / "README.md").write_text(readme, encoding="utf-8")
        if "--render" in argv and doc_path.is_file():
            doc_path.write_text(replace_blocks(doc_path.read_text(encoding="utf-8"), rendered), encoding="utf-8")
        print("written")
        return 0
    need = evidence.problems.need
    stored = HERE / "results.json"
    if need(stored.is_file(), "results.json is missing (run --write)"):
        need(read_json(stored) == json.loads(json.dumps(results_doc)), "results.json differs from the recomputation")
    readme_path = HERE / "README.md"
    need(readme_path.is_file() and readme_path.read_text(encoding="utf-8") == readme,
         "README.md differs from the rendering")
    if doc_path.is_file():
        text = doc_path.read_text(encoding="utf-8")
        need(replace_blocks(text, rendered) == text, "P5-6.md result blocks differ from the rendering")
        for name in re.findall(r"<!-- p5-6:([a-z0-9-]+) begin -->", rendered):
            need(f"<!-- p5-6:{name} begin -->" in text, f"P5-6.md has no {name} block")
    for p in evidence.problems:
        print(p)
    print("OK" if not evidence.problems else f"{len(evidence.problems)} problem(s)")
    return 1 if evidence.problems else 0


if __name__ == "__main__":
    sys.exit(main())
