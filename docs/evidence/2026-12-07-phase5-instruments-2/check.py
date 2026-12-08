#!/usr/bin/env python3
"""Check the P5-15 self-test evidence and recompute its figures from the raw files.

Usage (from anywhere; paths are taken relative to this file):
  python3 -B check.py            recompute and compare with results.json; exit 1 on any problem
  python3 -B check.py --write    recompute and write results.json (only when every check passes)
  python3 -B check.py --selftest negative controls: each check fails on one changed raw value

The directory holds commands.jsonl and logs/ (selftest.py), prereg.json and images/ (the image set and the void
control's images-wrong.json), the published attempts under runs/<label>/ (and superseded/<label>/ for attempts on
earlier code), and derived/<label>/<service>.jfr.json.gz (the `jfr print --json` output of each JFR recording, made
with the build JDK, with the tool's version). The parsers and checks are the repository's own (java/perf/jvmrec.py,
java/perf/variants.py, java/perf/perfkit.py), so a number here is the number those tools give on the committed raw
files.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PREFIX = "p5-15-st-r3-"
STEPS = ("pids", "prereg", "grp-aa", "grp", "grp-map", "su-aa", "su-sigterm", "su-silent", "su-first", "failover",
         "headerload",
         "native", "native-unsafe", "oh-nmt", "checks", "checks-void", "pull-java21", "pin-25-20ms", "pin-25-1ms",
         "pin-21-20ms", "pin-21-1ms", "neg-pids-low", "neg-pids-high", "neg-grp-mixed", "neg-grp-unknown",
         "neg-grp-repeat", "su-void", "neg-native", "neg-map-outside", "neg-set-sha", "neg-set-ignored",
         "neg-set-outside", "neg-pin-off", "neg-pin-off-25", "cgns-host", "cgns-private", "grp3-2cpu", "img-aa",
         "sweep-b", "neg-sweep-bare", "classload")
NATIVE_JFC = "java/perf/jvmrec-native.jfc"
MAP_A = {"gateway-a": "-Dfrj.st.a=1", "gateway-b": "-Dfrj.st.b=1"}
MAP_B = "-Dfrj.st=0"
PIN_CELLS = {"pin-25-20ms": (25, "20ms"), "pin-25-1ms": (25, "1ms"), "pin-21-20ms": (21, "20ms"),
             "pin-21-1ms": (21, "1ms")}
PIN_CASES = ("monitor-park", "class-init", "monitor-entry", "monitor-entry-p2")
# Cases (i) and (ii) are the positive control: their expectation must hold. Case (iii), in both settings, is reported
# with its carrier counts and probe delay (AM1.2/AM1.3: an outcome other than expected is reported, never adjusted).
PIN_REQUIRED = ("monitor-park", "class-init")
PIN_ENTRY = ("monitor-entry", "monitor-entry-p2")
GROUP3 = "java_opts_append[control-api,gateway-a,gateway-b]"
GROUP3_VALUE = "-Dfrj.st.g3=1"
TWO_CPU = {"gateway-a": "4-5,14", "gateway-b": "6-7,15"}
SWEEP_LEVELS = (100, 200)
ONE_THREAD, POOL = "Finalizer", "grpc-pt-"
APP = ("control-api", "dispatcher", "gateway-a", "gateway-b")
DEVICES = ("device-1", "device-2", "device-3", "device-4")
GROUP = "java_opts_append[gateway-a,gateway-b]"
NAMED, UNNAMED = ("gateway-a", "gateway-b"), "control-api"
PIDS = 1200
MIB = 1024 ** 2
NATIVE_SERVICES = ("gateway-a", "control-api")
# NMT categories the memory experiment's budget names (P5-11), by the label the JVM reports.
BUDGET = ("Java Heap", "Class", "Metaspace", "Thread", "Thread Stack", "Code", "GC", "Internal", "Other", "Symbol",
          "Arena Chunk")
# run.json fields the two halves of an A/A pair hold equal (the variant's own value included).
AA_COMPARED = ("overrides", "cpusets", "limits", "image_ids", "parameters", "cpuset_plan", "device_side", "side",
               "prereg_sha256", "prereg_cell", "kind")


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


sys.path.insert(0, str(ROOT / "java" / "scripts"))
jvmrec = _load("p515_jvmrec", "java/perf/jvmrec.py")
variants = _load("p515_variants", "java/perf/variants.py")
perfkit = _load("p515_perfkit", "java/perf/perfkit.py")
failover = _load("p515_failover", "java/perf/failover.py")
classload = _load("p515_classload", "java/perf/classload.py")
CLASSLOAD_SERVICES = ("gateway-a", "control-api")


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
        self.prereg = read_json(self.dir / "prereg.json")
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
        return sorted(label for label, entry in self.runs.items() if label.startswith(start))

    def log(self, step):
        path = self.dir / "logs" / f"{step}.log"
        return path.read_text(errors="replace") if path.is_file() else ""


def exit_code(record):
    for key in ("exit_code", "code"):
        if isinstance(record.get(key), int):
            return record[key]
    return None


def last_line(text):
    lines = [line for line in text.strip().splitlines() if line.strip()]
    return lines[-1] if lines else ""


def counted(evidence, label, problems, code=0):
    run = evidence.run(label)
    if problems.need(run is not None, f"{label}: no counted attempt"):
        problems.need(exit_code(run["record"]) == code, f"{label}: exit {exit_code(run['record'])}, expected {code}")
    return run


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


def check_pids(evidence, problems):
    """pids_limit 1200 on every application container: HostConfig.PidsLimit and the cgroup's pids.max; the device
    simulators keep the lab's 128 and are not read for pids.max."""
    label = f"{PREFIX}pids"
    run = counted(evidence, label, problems)
    if run is None:
        return {}
    record = run["record"]
    problems.need((record.get("overrides") or {}).get("pids_limit") == PIDS, f"{label}: override {record.get('overrides')}")
    stack = record.get("verified_stack") or {}
    seen = {}
    for service in APP + DEVICES:
        row = stack.get(service) or {}
        host, cgroup = row.get("HostConfig") or {}, row.get("cgroup") or {}
        want = PIDS if service in APP else 128
        problems.need(host.get("PidsLimit") == want, f"{label}: {service} PidsLimit {host.get('PidsLimit')}")
        if service in APP:
            problems.need(cgroup.get("pids.max") == str(PIDS), f"{label}: {service} pids.max {cgroup.get('pids.max')}")
        else:
            problems.need("pids.max" not in cgroup, f"{label}: {service} pids.max read without the override")
        # A single run records no limits block (cells do); its limits are the containers' values read above.
        if "limits" in record:
            problems.need(((record.get("limits") or {}).get(service) or {}).get("pids_limit") == want,
                          f"{label}: {service} limits.pids_limit")
        seen[service] = {"PidsLimit": host.get("PidsLimit"), "pids.max": cgroup.get("pids.max")}
    return seen


def flags_file(run, service, kind):
    """The final flags of one service of a run (flags-<kind>-<service>.txt, or flags-<kind>.txt with one service)."""
    for name in (f"flags-{kind}-{service}.txt", f"flags-{kind}.txt"):
        path = run["dir"] / name
        if path.is_file():
            return path.read_text()
    return None


# Final flags that differ between two runs of one image: the CDS archive's base address is randomised per start.
RUN_VARYING_FLAGS = ("SharedBaseAddress",)


def final_flags(run, service):
    """The service's generated final flags as {flag: value}, without RUN_VARYING_FLAGS; None without the file."""
    text = flags_file(run, service, "generated")
    if text is None:
        return None
    parsed = perfkit.parse_flags_final(text)
    return {flag: (entry[0] if isinstance(entry, tuple) else entry) for flag, entry in parsed.items()
            if flag not in RUN_VARYING_FLAGS}


def flags_equal(run_a, run_b, service):
    """Whether two runs' final flags of one service are equal apart from RUN_VARYING_FLAGS (the whole-text SHA-256
    differs between any two runs of one image)."""
    a, b = final_flags(run_a, service), final_flags(run_b, service)
    return a is not None and b is not None and bool(a) and a == b


def final(run, service, flag):
    text = flags_file(run, service, "generated")
    if text is None:
        return None
    entry = perfkit.parse_flags_final(text).get(flag)
    # parse_flags_final maps a flag to (value, origin).
    return entry[0] if isinstance(entry, tuple) else entry


def check_group(evidence, problems):
    """The option-group pairs: the A/A pair is equal in everything; the differing pair carries -XX:+UseSerialGC
    against -XX:+UseG1GC on both named gateways (their final flags differ), the unnamed control-api equal, nothing
    else different (perfkit.check_pair and variants.check_runs on the recorded runs); each service's echo equals its
    generated JAVA_TOOL_OPTIONS."""
    out = {}
    for cell in ("grp-aa", "grp"):
        labels = [f"{PREFIX}{cell}-p0-a", f"{PREFIX}{cell}-p0-b"]
        runs = [counted(evidence, label, problems) for label in labels]
        if not all(runs):
            continue
        a, b = (run["record"] for run in runs)
        view = perfkit.cell_view(evidence.prereg, cell)
        try:
            perfkit.check_pair(a, b, view)
            pair_ok = True
        except (perfkit.CheckFailed, perfkit.SetupError) as exc:
            pair_ok = problems.need(False, f"{cell}: perfkit check_pair refuses the recorded pair ({exc})")
        figures = {"kind": a.get("kind"), "check_pair": pair_ok, "services": {}}
        for service in NAMED + (UNNAMED,):
            per = {}
            for letter, run, record in (("A", runs[0], a), ("B", runs[1], b)):
                row = (record.get("java_tool_options") or {}).get(service) or {}
                per[letter] = {"appended": row.get("appended"), "echo_matches": row.get("echo") == row.get("generated")
                               and row.get("echo") is not None,
                               "UseSerialGC": final(run, service, "UseSerialGC"),
                               "UseG1GC": final(run, service, "UseG1GC"),
                               "generated_sha256": ((record.get("flags") or {}).get("services") or {})
                               .get(service, {}).get("generated_sha256")}
                problems.need(per[letter]["echo_matches"], f"{cell} {letter} {service}: echo differs from generated")
            same = flags_equal(runs[0], runs[1], service)
            if cell == "grp" and service in NAMED:
                problems.need(per["A"]["UseSerialGC"] is True and per["B"]["UseSerialGC"] is False
                              and per["B"]["UseG1GC"] is True, f"{cell} {service}: final GC flags {per}")
                problems.need(not same, f"{cell} {service}: final flags equal on both halves")
            else:
                problems.need(bool(same), f"{cell} {service}: final flags differ between the halves")
            figures["services"][service] = dict(per, final_flags_equal=bool(same))
        if cell == "grp":
            try:
                keyed = variants.check_runs(a, b, GROUP, ignore=IGNORED, values=view.get("variants"))
                figures["variants_keyed_paths"] = len(keyed)
            except variants.VariantError as exc:
                problems.need(False, f"{cell}: variants.check_pair refuses the recorded pair ({exc})")
        else:
            differs = [key for key in AA_COMPARED if a.get(key) != b.get(key)]
            problems.need(not differs, f"{cell}: A/A halves differ in {differs}")
        out[cell] = figures
    return out


def check_group_map(evidence, problems):
    """Item 2a: variant A's mapping gives each named gateway its own value, B the string on both; each named service's
    echo shows only its own value; perfkit and variants (with the preregistered values) accept the recorded pair."""
    labels = [f"{PREFIX}grp-map-p0-a", f"{PREFIX}grp-map-p0-b"]
    runs = [counted(evidence, label, problems) for label in labels]
    if not all(runs):
        return {}
    a, b = (run["record"] for run in runs)
    view = perfkit.cell_view(evidence.prereg, "grp-map")
    problems.need(view.get("variants") == {"A": MAP_A, "B": MAP_B}, "grp-map: preregistered variants")
    try:
        perfkit.check_pair(a, b, view)
        variants.check_runs(a, b, GROUP, ignore=IGNORED, values=view.get("variants"))
        pair_ok = True
    except (perfkit.CheckFailed, perfkit.SetupError, variants.VariantError) as exc:
        pair_ok = problems.need(False, f"grp-map: the recorded pair is refused ({exc})")
    out = {"check_pair": pair_ok, "echo": {}}
    for letter, record in (("A", a), ("B", b)):
        for service in NAMED:
            row = (record.get("java_tool_options") or {}).get(service) or {}
            own = MAP_A[service] if letter == "A" else MAP_B
            other = [value for name, value in MAP_A.items() if name != service] + ([MAP_B] if letter == "A" else [])
            echo = row.get("echo") or ""
            problems.need(row.get("appended") == own and echo == row.get("generated") and own in echo
                          and not any(value in echo.split() for value in other),
                          f"grp-map {letter} {service}: echo {echo!r} does not show only {own!r}")
            out["echo"][f"{letter} {service}"] = echo
    return out


def check_checks(evidence, problems):
    """Item 1a: the expectations that hold (cgroup root 0::/ on gateway-a and control-api, one finalizer thread) and
    the void attempt (cgroup root that cannot hold). AM6.1: the after-measurement reading of every Java service has
    netty_native, a list of paths or null with netty_native_error; its value is reported, not judged."""
    out = {}
    label = f"{PREFIX}checks"
    run = counted(evidence, label, problems)
    if run is not None:
        checks = run["record"].get("jvm_checks") or {}
        services = checks.get("services") or {}
        problems.need(sorted(services) == sorted(APP), f"{label}: record of {sorted(services)}")
        problems.need(checks.get("unmet") == [], f"{label}: unmet {checks.get('unmet')}")
        for service in APP:
            row = services.get(service) or {}
            problems.need(row.get("cgroup_inside") == "0::/" and row.get("private_cgroup_namespace") is True
                          and row.get("comm") == "java", f"{label}: {service} {row}")
        out["checks"] = {service: {key: (services.get(service) or {}).get(key)
                                   for key in ("cgroupns_mode", "cgroup_inside", "private_cgroup_namespace",
                                               "private_by", "threads", "threads_total", "cgroup_ns_error")}
                         for service in APP}
        after = (run["record"].get("jvm_checks_after") or {}).get("services") or {}
        problems.need(sorted(after) == sorted(APP), f"{label}: jvm_checks_after of {sorted(after)}")
        native = {}
        for service in APP:
            row = after.get(service) or {}
            value, error = row.get("netty_native", "missing"), row.get("netty_native_error")
            listed = isinstance(value, list) and all(isinstance(path, str) for path in value) and error is None
            unread = value is None and isinstance(error, str) and error != ""
            problems.need(listed or unread, f"{label}: {service} netty_native {value!r} (error {error!r})")
            native[service] = {"netty_native": value, "netty_native_error": error}
        out["checks_netty_native"] = native
    label = f"{PREFIX}checks-void"
    run = counted(evidence, label, problems, code=1)
    if run is not None:
        record = run["record"]
        unmet = (record.get("jvm_checks") or {}).get("unmet") or []
        problems.need(record.get("void") is True and [u.get("key") for u in unmet] == ["cgroup_root.gateway-a"]
                      and (record.get("failure") or {}).get("step") == "jvm-checks", f"{label}: not void as expected")
        out["checks-void"] = {"void_reason": record.get("void_reason"), "unmet": unmet}
    return out


def check_pincontrol(evidence, problems):
    """Item 5c: per runtime and threshold the per-case findings (reported, not required to match the expectation),
    with the settings file's SHA-256 and the recording checked; the disabled-event control reports not enabled."""
    out = {}
    for cell, (major, threshold) in sorted(PIN_CELLS.items()) + [("neg-pin-off", (21, "20ms")),
                                                                  ("neg-pin-off-25", (25, "20ms"))]:
        label = f"{PREFIX}{cell}"
        run = counted(evidence, label, problems)
        if run is None:
            continue
        body = run["record"].get("pincontrol") or {}
        settings = body.get("settings") or {}
        path = ROOT / str(settings.get("path"))
        problems.need(path.is_file() and sha256(path.read_bytes()) == settings.get("sha256"),
                      f"{label}: settings file differs from its recorded SHA-256")
        problems.need(body.get("java_major") == major and body.get("threshold") == threshold,
                      f"{label}: runtime {body.get('java_major')} threshold {body.get('threshold')}")
        cases = body.get("cases") or {}
        problems.need(sorted(cases) == sorted(PIN_CASES), f"{label}: cases {sorted(cases)}")
        if cell.startswith("neg-pin-off"):
            problems.need(settings.get("pinned_event_enabled") is False
                          and all((cases.get(c) or {}).get("finding") == "not enabled"
                                  and (cases.get(c) or {}).get("events") == 0 for c in PIN_CASES),
                          f"{label}: a disabled event is not reported as not enabled")
        else:
            for case in PIN_REQUIRED:
                problems.need((cases.get(case) or {}).get("holds") is True,
                              f"{label}: positive-control case {case} does not hold ({cases.get(case)})")
        entry = {}
        for case in PIN_ENTRY:
            row = cases.get(case) or {}
            carriers = row.get("carriers") or {}
            problems.need(all(isinstance(carriers.get(k), int) for k in ("carriers_before", "carriers_peak",
                                                                         "carriers_after", "parallelism",
                                                                         "contenders"))
                          and isinstance(row.get("probe_delay_ms"), (int, float)),
                          f"{label}: {case} lacks its carrier counts or probe delay")
            problems.need(case != "monitor-entry-p2" or carriers.get("parallelism") == 2,
                          f"{label}: {case} parallelism {carriers.get('parallelism')}")
            entry[case] = {"carriers": [carriers.get(k) for k in ("carriers_before", "carriers_peak",
                                                                  "carriers_after")],
                           "parallelism": carriers.get("parallelism"), "contenders": carriers.get("contenders"),
                           "probe_delay_ms": row.get("probe_delay_ms"), "probe_delayed": row.get("probe_delayed"),
                           "holder": row.get("holder"), "hold_ms": row.get("hold_ms"),
                           "jvm_options": row.get("jvm_options")}
        out[cell] = {"image_id": body.get("image_id"), "java_version": body.get("java_version"),
                     "expectations_hold": body.get("expectations_hold"),
                     "cases": {c: {k: (cases.get(c) or {}).get(k) for k in ("events", "finding", "reasons", "holds")}
                               for c in PIN_CASES},
                     "monitor_entry": entry}
    return out


# Per-attempt run.json fields (times, names, ids, host records): they differ between any two attempts.
IGNORED = ("label", "attempt*", "utc*", "start*", "end*", "project", "services", "verified_stack", "out",
           "duration*", "pid", "runner_cpus", "host_state*", "pair", "order", "samplers*", "loadgen*", "steps",
           "lock*", "flags.services.*.image_sha256", "flags.services.*.generated_sha256", "override_sha256",
           "migrate_exit_code", "java_tool_options.*.echo", "exit_code", "verdict", "finished*", "cause",
           "ledger", "fingerprint_files", "manifest*", "stages", "git*", "dirty", "jvm_checks")


APP_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")


def check_ready_state(label, row, services, problems):
    """AM7.1: the row's ready_state has every measured container running with RestartCount exactly 0."""
    state = row.get("ready_state")
    if not problems.need(isinstance(state, dict) and sorted(state) == sorted(services),
                         f"{label} r{row.get('repetition')}: ready_state {state!r}, expected {sorted(services)}"):
        return None
    for service in services:
        one = state.get(service) or {}
        problems.need(one.get("status") == "running" and type(one.get("restart_count")) is int
                      and one.get("restart_count") == 0,
                      f"{label} r{row.get('repetition')}: {service} once ready {one!r}")
    return {service: [state[service].get("status"), state[service].get("restart_count")] for service in services}


def check_startup(evidence, problems):
    """The variant mode's A/A cells (one pair each, AB order: A then B on the same file) and the void control. The
    start-to-/readyz, SIGTERM and first-command cells carry AM7.1's restart check once ready."""
    out = {}
    rows_by = {}
    for cell, mode in (("su-aa", "service"), ("su-sigterm", "sigterm"), ("su-silent", "silent-pg"),
                       ("su-first", "first-command")):
        label = f"{PREFIX}{cell}"
        run = counted(evidence, label, problems)
        if run is None:
            continue
        record = run["record"]
        problems.need(record.get("kind") == "java-aa" and record.get("variant_key") == "image_set",
                      f"{label}: kind {record.get('kind')} key {record.get('variant_key')}")
        problems.need(record.get("order") == [[0, "A"], [0, "B"]], f"{label}: order {record.get('order')}")
        rows = read_json(run["dir"] / "startup.json")
        rows_by[cell] = rows
        problems.need([r.get("variant") for r in rows] == ["A", "B"], f"{label}: variants {[r.get('variant') for r in rows]}")
        if mode == "sigterm":
            recorded = ((record.get("overrides") or {}).get("expect") or {}).get("cgroup_root.gateway-a")
            problems.need(recorded == "0::/", f"{label}: the run's expectation is not recorded ({recorded!r})")
        reps = []
        for row in rows:
            ids = row.get("variant_image_ids") or {}
            problems.need(row.get("void") is False, f"{label} r{row.get('repetition')}: void")
            problems.need(ids == ((record.get("variants") or {}).get(row.get("variant")) or {}).get("image_ids"),
                          f"{label} r{row.get('repetition')}: image ids are not its variant's")
            gateway = [t for t in ids if "stream-gateway" in t and ":java" in t]
            measured = row.get("image_id") or ((row.get("verified_stack") or {}).get("gateway-a") or {}).get("image_id")
            problems.need(len(gateway) == 1 and measured == ids[gateway[0]],
                          f"{label} r{row.get('repetition')}: gateway image {measured}")
            rep = {"variant": row.get("variant"), "repetition": row.get("repetition"), "image_id": measured}
            if mode != "silent-pg":
                rep["ready_state"] = check_ready_state(
                    label, row, APP_SERVICES if mode == "first-command" else ("gateway-a",), problems)
            else:
                problems.need("ready_state" not in row, f"{label}: silent-pg row carries ready_state")
            if mode == "service":
                rep["started_at_to_ready_ms"] = round(row.get("started_at_to_ready_ms") or 0, 1)
                problems.need(isinstance(row.get("started_at_to_ready_ms"), (int, float)), f"{label}: no ready time")
            elif mode == "sigterm":
                fig = row.get("sigterm") or {}
                problems.need(fig.get("exit_code") == 0 and fig.get("killed_after_grace") is False,
                              f"{label}: sigterm exit {fig.get('exit_code')}")
                rep.update(stop_to_die_ms=round(fig.get("stop_to_die_ms") or 0, 1), exit_code=fig.get("exit_code"))
                checks = row.get("jvm_checks") or {}
                gateway = (checks.get("services") or {}).get("gateway-a") or {}
                problems.need(type(gateway.get("pid")) is int and gateway.get("cgroup_inside") == "0::/"
                              and "error" not in gateway,
                              f"{label} r{row.get('repetition')}: gateway-a pid {gateway.get('pid')!r} "
                              f"cgroup {gateway.get('cgroup_inside')!r} error {gateway.get('error')!r}")
                problems.need((checks.get("expect") or {}).get("cgroup_root.gateway-a") == "0::/"
                              and checks.get("unmet") == [],
                              f"{label} r{row.get('repetition')}: item 1a expectation "
                              f"{(checks.get('expect') or {}).get('cgroup_root.gateway-a')!r} "
                              f"unmet {checks.get('unmet')!r}")
            elif mode == "first-command":
                problems.need(isinstance(row.get("submit_to_succeeded_ms"), (int, float))
                              and isinstance(row.get("all_ready_to_succeeded_ms"), (int, float)),
                              f"{label}: first-command times")
                rep.update(submit_to_succeeded_ms=round(row.get("submit_to_succeeded_ms") or 0, 1),
                           all_ready_to_succeeded_ms=round(row.get("all_ready_to_succeeded_ms") or 0, 1))
            else:
                fig = row.get("silent_pg") or {}
                problems.need(fig.get("exit_timeout_s") == 60 and fig.get("exited") in (True, False),
                              f"{label}: silent-pg row")
                rep.update(exited=fig.get("exited"), start_to_exit_ms=fig.get("start_to_exit_ms"),
                           readyz_at_timeout=fig.get("readyz_at_timeout"), exit_code=fig.get("exit_code"))
            reps.append(rep)
        out[cell] = reps
    label = f"{PREFIX}su-void"
    run = counted(evidence, label, problems, code=1)
    if run is not None:
        rows = read_json(run["dir"] / "startup.json")
        problems.need([(r.get("variant"), r.get("void")) for r in rows] == [("A", False), ("B", True)],
                      f"{label}: repetitions {[(r.get('variant'), r.get('void')) for r in rows]}")
        reason = (rows[-1] if rows else {}).get("void_reason") or ""
        problems.need("id differs" in reason, f"{label}: void reason {reason!r}")
        out["su-void"] = {"repetitions": [{k: r.get(k) for k in ("variant", "void", "void_reason")} for r in rows]}
    return out


def check_failover(evidence, problems):
    label = f"{PREFIX}fo"
    run = counted(evidence, label, problems)
    if run is None:
        return {}
    record = run["record"]
    problems.need((record.get("parameters") or {}) == {"mode": "failover", "side": "java", "gateway": "gateway-a",
                                                       "warmup_s": 20, "settle_s": 30},
                  f"{label}: parameters {record.get('parameters')}")
    document = read_json(run["dir"] / "failover.json")
    again = failover.failover_times(document.get("kill_us"), document.get("killed_gateway"),
                                    document.get("sessions") or [], document.get("acks") or [])
    for key in ("affected", "incomplete", "complete", "reconnect_ms", "ack_ms"):
        problems.need(again[key] == document.get(key), f"{label}: {key} differs from the recomputed failover")
    state = (record.get("failover") or {}).get("killed_state") or {}
    problems.need(document.get("complete") is True and state.get("ExitCode") == 137, f"{label}: incomplete or not killed")
    return {"affected": len(document.get("devices") or []), "reconnect_ms": document.get("reconnect_ms"),
            "ack_ms": document.get("ack_ms"), "killed_exit_code": state.get("ExitCode")}


def check_headerload(evidence, problems):
    label = f"{PREFIX}hl"
    run = counted(evidence, label, problems)
    if run is None:
        return {}
    record = run["record"]
    problems.need((record.get("parameters") or {}).get("mode") == "headerload"
                  and (record.get("parameters") or {}).get("connections") == 10, f"{label}: parameters")
    document = read_json(run["dir"] / "headerload.json")
    rows = document.get("records") or []
    held = sum(1 for r in rows if r.get("opened") and not r.get("closed_by_server"))
    answered = sum(1 for r in rows if r.get("status"))
    problems.need(len(rows) == 10 and held == 10 and answered == 0, f"{label}: {held} of 10 held, {answered} answered")
    return {"connections": len(rows), "held": held, "answered": answered, "head_bytes": document.get("head_bytes")}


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


def native_figures(evidence, label, run, service, problems):
    entry = (run["record"].get("jvm_records") or {}).get(service) or {}
    data = record_file(run, entry.get("jfr") or {}, problems, label, f"{service} jfr")
    if data is not None:
        problems.need(data[:4] == jvmrec.CHUNK_MAGIC, f"{label} {service}: JFR record is not a chunk")
    path = evidence.dir / "derived" / label / f"{service}.jfr.json.gz"
    if not problems.need(path.is_file(), f"{label} {service}: derived JFR print missing"):
        return None
    document = json.loads(gunzip_one(path))
    try:
        parsed = jvmrec.parse_native(document.get("print"))
    except (ValueError, KeyError, TypeError) as exc:
        problems.need(False, f"{label} {service}: unparseable native events ({exc})")
        return None
    samples = parsed["samples"]
    problems.need(samples["jdk.NativeMemoryUsageTotal"] >= 30 and samples["jdk.DirectBufferStatistics"] >= 30,
                  f"{label} {service}: native-memory samples {samples}")
    nmt = entry.get("nmt") or {}
    exit_summary = nmt.get("summary") or {}
    summary = parsed["summary"]
    cats = summary["categories"]
    return {"jfr_tool": document.get("jfr_tool_version"), "samples": samples,
            "total_committed": summary["total"]["committed"],
            "categories_committed": {name: (cats.get(name) or {}).get("committed") for name in BUDGET},
            "direct_buffers": summary["direct_buffers"],
            "exit": {"total": exit_summary.get("total"),
                     "categories": {name: (exit_summary.get("categories") or {}).get(name) for name in BUDGET}}}


def check_native(evidence, problems):
    """Items 5, 5a, 5b: the native cell and its Unsafe diagnostic twin, each with the settings file through
    --jvm-settings (path and SHA-256 in overrides and next to the record) and heap and metaspace after GC."""
    out = {}
    digest = sha256((ROOT / NATIVE_JFC).read_bytes())
    for cell in ("native", "native-unsafe"):
        label = f"{PREFIX}{cell}"
        run = counted(evidence, label, problems)
        if run is None:
            continue
        record = run["record"]
        want = {service: ["nmt", "native"] for service in NATIVE_SERVICES}
        problems.need(record.get("jvm_record_plan") == want, f"{label}: plan {record.get('jvm_record_plan')}")
        entry = {"path": NATIVE_JFC, "sha256": digest}
        problems.need((record.get("overrides") or {}).get("jvm_settings") == {s: entry for s in NATIVE_SERVICES},
                      f"{label}: jvm_settings {(record.get('overrides') or {}).get('jvm_settings')}")
        figures = {}
        for service in NATIVE_SERVICES:
            problems.need(((record.get("jvm_records") or {}).get(service) or {}).get("settings") == entry,
                          f"{label} {service}: settings not next to the record")
            figures[service] = native_figures(evidence, label, run, service, problems)
            if figures[service] is not None:
                figures[service].update(heap_figures(evidence, label, service, problems))
        out[cell] = figures
    return out


def heap_figures(evidence, label, service, problems):
    path = evidence.dir / "derived" / label / f"{service}.jfr.json.gz"
    if not path.is_file():
        return {}
    document = json.loads(gunzip_one(path))
    parsed = jvmrec.parse_jfr(document.get("print"), enabled=document.get("events"))
    for key in ("heap_after_gc", "metaspace"):
        problems.need(isinstance(parsed.get(key), dict), f"{label} {service}: {key} {parsed.get(key)!r}")
    pick = lambda key: (parsed[key]["recording"]["figures"] if isinstance(parsed.get(key), dict) else parsed.get(key))
    return {"heap_after_gc": pick("heap_after_gc"), "metaspace": pick("metaspace"),
            "event_counts": parsed.get("event_counts")}


def steady(run):
    path = run["dir"] / "loadgen" / "summary.json"
    if not path.is_file():
        return None
    summary = read_json(path)
    window = ((summary.get("windows") or {}).get("steady") or {})
    figures = window.get("receipt") or {}
    return {"count": figures.get("count"), "p50_us": figures.get("p50"), "p99_us": figures.get("p99"),
            "void": summary.get("void"), "failure": summary.get("failure")}


def read_csv_gz(path):
    import csv
    import io
    return list(csv.DictReader(io.StringIO(gunzip_one(path).decode("utf-8"))))


def container_figures(run, services):
    rows = read_csv_gz(run["dir"] / "samplers" / "cgroup.csv.gz")
    out = {}
    for service in services:
        mine = [row for row in rows if row.get("service") == service]
        usage = [int(row["usage_usec"]) for row in mine if row.get("usage_usec")]
        out[service] = None if not mine else {
            "memory_peak_mib": round(max(int(r["memory_peak"]) for r in mine if r.get("memory_peak")) / MIB, 1),
            "cpu_seconds": round((usage[-1] - usage[0]) / 1e6, 3) if len(usage) > 1 else None}
    return out


def check_overhead(evidence, problems):
    """The same open-loop cell with the exit summary only (oh-nmt) and with the native-memory events (native)."""
    out = {}
    for cell, kinds in (("oh-nmt", ["nmt"]), ("native", ["nmt", "native"])):  # native: the --jvm-settings cell
        label = f"{PREFIX}{cell}"
        run = counted(evidence, label, problems)
        if run is None:
            continue
        problems.need(run["record"].get("jvm_record_plan") == {s: kinds for s in NATIVE_SERVICES},
                      f"{label}: plan")
        figures = steady(run)
        problems.need(figures is not None and not figures["void"] and not figures["failure"], f"{label}: void or failed")
        out[cell] = {"steady_receipt": figures, "containers": container_figures(run, list(NATIVE_SERVICES)),
                     "tmpfs_used_bytes": {s: ((run["record"].get("jvm_records") or {}).get(s) or {})
                                          .get("tmpfs_used_bytes") for s in NATIVE_SERVICES}}
    return out


def check_probes(evidence, problems):
    """AM1.1: item 1a's reading reports a non-0::/ root with --cgroupns=host and 0::/ with --cgroupns=private, and
    each probe container was removed."""
    out = {}
    for mode in ("host", "private"):
        path = evidence.dir / "probes" / f"cgns-{mode}.json"
        if not problems.need(path.is_file(), f"cgns-{mode}: no probe record"):
            continue
        row = read_json(path)
        inside = row.get("cgroup_inside")
        problems.need(row.get("cgroupns_mode") == mode, f"cgns-{mode}: CgroupnsMode {row.get('cgroupns_mode')}")
        problems.need(isinstance(inside, str) and inside and ((inside == "0::/") == (mode == "private")),
                      f"cgns-{mode}: cgroup root {inside!r}")
        problems.need(row.get("holds") is True, f"cgns-{mode}: holds {row.get('holds')}")
        problems.need(row.get("removed") is True and row.get("residual") is False,
                      f"cgns-{mode}: container not removed")
        problems.need(row.get("name", "").startswith("frj-p5-15-st-"), f"cgns-{mode}: container name")
        out[mode] = {key: row.get(key) for key in ("image", "image_id", "cgroupns_mode", "cgroup_inside", "holds")}
    return out


def two_cpu_plan(record, label, problems):
    """The gateways' two-CPU plan as verify_stack read it (cpuset, NanoCpus, cpu.max); the other services unchanged."""
    stack = record.get("verified_stack") or {}
    seen = {}
    for service in ("gateway-a", "gateway-b", "control-api"):
        row = stack.get(service) or {}
        host, cgroup = row.get("HostConfig") or {}, row.get("cgroup") or {}
        cpus = 2 if service in TWO_CPU else 1
        cpuset = TWO_CPU.get(service, perfkit.PLANS["lab"][service])
        problems.need(host.get("NanoCpus") == cpus * 10 ** 9 and host.get("CpusetCpus") == cpuset,
                      f"{label}: {service} HostConfig {host.get('NanoCpus')} {host.get('CpusetCpus')}")
        problems.need(cgroup.get("cpu.max") == f"{cpus * 100000} 100000"
                      and cgroup.get("cpuset.cpus.effective") == cpuset,
                      f"{label}: {service} cgroup {cgroup.get('cpu.max')} {cgroup.get('cpuset.cpus.effective')}")
        seen[service] = {"cpuset": cgroup.get("cpuset.cpus.effective"), "cpu.max": cgroup.get("cpu.max")}
    return seen


def check_group3(evidence, problems):
    """AM2.3: the three-service option-group A/A pair at gateway_cpus 2: equal halves, perfkit's check_pair accepts it,
    every named service's echo shows the group value, the gateways' cgroups follow the two-CPU plan."""
    labels = [f"{PREFIX}grp3-2cpu-p0-a", f"{PREFIX}grp3-2cpu-p0-b"]
    runs = [counted(evidence, label, problems) for label in labels]
    if not all(runs):
        return {}
    a, b = (run["record"] for run in runs)
    view = perfkit.cell_view(evidence.prereg, "grp3-2cpu")
    problems.need(view.get("variant_key") == GROUP3 and view.get("kind") == "java-aa", "grp3-2cpu: cell")
    try:
        perfkit.check_pair(a, b, view)
        pair_ok = True
    except (perfkit.CheckFailed, perfkit.SetupError) as exc:
        pair_ok = problems.need(False, f"grp3-2cpu: perfkit check_pair refuses the recorded pair ({exc})")
    differs = [key for key in AA_COMPARED if a.get(key) != b.get(key)]
    problems.need(not differs, f"grp3-2cpu: A/A halves differ in {differs}")
    out = {"check_pair": pair_ok, "kind": a.get("kind"), "plan": {}, "echo": {}}
    for letter, label, record in (("A", labels[0], a), ("B", labels[1], b)):
        overrides = record.get("overrides") or {}
        problems.need(overrides.get("gateway_cpus") == 2 and overrides.get("cpuset_plan") == "gateways-2cpu",
                      f"{label}: overrides {overrides}")
        for service in ("control-api", "gateway-a", "gateway-b"):
            row = (record.get("java_tool_options") or {}).get(service) or {}
            echo = row.get("echo") or ""
            problems.need(row.get("appended") == GROUP3_VALUE and echo == row.get("generated")
                          and GROUP3_VALUE in echo.split(), f"{label}: {service} echo {echo!r}")
            out["echo"][f"{letter} {service}"] = echo
        out["plan"][letter] = two_cpu_plan(record, label, problems)
    return out


def image_rows(record, evidence):
    """The images.json rows a run recorded (record["images"], repository-relative or in the evidence directory)."""
    name = str(record.get("images") or "")
    for base in (ROOT, evidence.dir):
        path = base / name
        if name and path.is_file():
            return read_json(path)
    return None


def check_image_aa(evidence, problems):
    """AM3.2: the image_set Java-only A/A pair: kind java-aa, the same images file on both halves, and every
    container's image id equal to its side's images file (Java services from the Java records, devices Go)."""
    labels = [f"{PREFIX}img-aa-p0-a", f"{PREFIX}img-aa-p0-b"]
    runs = [counted(evidence, label, problems) for label in labels]
    if not all(runs):
        return {}
    out = {}
    view = perfkit.cell_view(evidence.prereg, "img-aa")
    try:
        perfkit.check_pair(runs[0]["record"], runs[1]["record"], view)
        out["check_pair"] = True
    except (perfkit.CheckFailed, perfkit.SetupError) as exc:
        out["check_pair"] = problems.need(False, f"img-aa: perfkit check_pair refuses the recorded pair ({exc})")
    for label, run in zip(labels, runs):
        record = run["record"]
        problems.need(record.get("kind") == "java-aa" and record.get("side") == "java", f"{label}: kind/side")
        rows = image_rows(record, evidence)
        if not problems.need(rows is not None, f"{label}: images file {record.get('images')!r} not found"):
            continue
        by_key = {(row["service"], row["side"]): row["image_id"] for row in rows}
        wanted = perfkit.service_image_ids("java", record.get("device_side") or "go", by_key)
        seen = {service: (row or {}).get("image_id") for service, row in (record.get("services") or {}).items()}
        wrong = sorted(service for service, image_id in wanted.items() if seen.get(service) != image_id)
        problems.need(not wrong and set(wanted) <= set(seen), f"{label}: image ids differ for {wrong}")
        out[label] = {"images": record.get("images"), "checked": len(wanted)}
    problems.need(runs[0]["record"].get("images") == runs[1]["record"].get("images"),
                  "img-aa: the two halves name different images files")
    return out


def check_sweep(evidence, problems):
    """AM4.2: each level of the variant-B sweep: the cell's overrides (pids_limit 1200, the B value on both named
    gateways, item 1a's prefixes and expectations) recorded and compared, every expectation met, pids.max 1200, and
    the after-measurement reading (AM4.1) present for every Java service. The bare sweep fails at the prereg
    comparison before compose up."""
    out = {}
    view = perfkit.cell_view(evidence.prereg, "sweep")
    b_value = (view.get("variants") or {}).get("B")
    path = evidence.dir / "sweep-b.json"
    summary = read_json(path) if path.is_file() else {}
    problems.need(summary.get("variant") == "B" and summary.get("prereg_cell") == "sweep", "sweep-b: summary")
    for sessions in SWEEP_LEVELS:
        label = f"{PREFIX}sw-s{sessions}"
        run = counted(evidence, label, problems)
        if run is None:
            continue
        record = run["record"]
        overrides = record.get("overrides") or {}
        problems.need(record.get("variant") == "B" and record.get("prereg_cell") == "sweep", f"{label}: variant/cell")
        problems.need(overrides.get("pids_limit") == PIDS, f"{label}: pids_limit {overrides.get('pids_limit')}")
        problems.need(all((overrides.get("java_opts_append") or {}).get(s) == b_value for s in NAMED),
                      f"{label}: java_opts_append {overrides.get('java_opts_append')}")
        problems.need(overrides.get("expect") == (view.get("overrides") or {}).get("expect"),
                      f"{label}: expectations differ from the cell's")
        checks = record.get("jvm_checks") or {}
        problems.need(checks.get("unmet") == [], f"{label}: unmet {checks.get('unmet')}")
        for service in APP:
            cgroup = ((record.get("verified_stack") or {}).get(service) or {}).get("cgroup") or {}
            problems.need(cgroup.get("pids.max") == str(PIDS), f"{label}: {service} pids.max {cgroup.get('pids.max')}")
        after = (record.get("jvm_checks_after") or {}).get("services") or {}
        problems.need(sorted(after) == sorted(APP), f"{label}: jvm_checks_after of {sorted(after)}")
        for service in APP:
            row = after.get(service) or {}
            problems.need(isinstance((row.get("threads") or {}).get(ONE_THREAD), int)
                          and row.get("cgroup_inside") == "0::/", f"{label}: {service} after reading {row}")
        out[label] = {"before": {s: ((checks.get("services") or {}).get(s) or {}).get("threads") for s in NAMED},
                      "after": {s: (after.get(s) or {}).get("threads") for s in NAMED},
                      "threads_total_after": {s: (after.get(s) or {}).get("threads_total") for s in NAMED}}
    label = f"{PREFIX}neg-sw-s100"
    run = counted(evidence, label, problems, code=1)
    if run is not None:
        failure = json.dumps(run["record"].get("failure") or "")
        # The run without --pids-limit differs from the cell first in limits (perfkit.PREREG_FIELDS compares limits
        # before overrides): refused by the prereg comparison, before compose up (no services recorded).
        problems.need("limits differs" in failure and "services" not in run["record"],
                      f"{label}: not refused by the prereg comparison before compose up ({failure})")
        problems.need(not evidence.labels(f"{PREFIX}neg-sw-s200"), "neg-sweep-bare: ran a second level")
        out[label] = {"failure": run["record"].get("failure")}
    return out


def check_negative(evidence, problems):
    out = {}
    for step, wanted, start in (("neg-pids-low", "pids_limit must be an int from 128 to 65536", f"{PREFIX}neg-pids-low"),
                                ("neg-pids-high", "pids_limit must be from 128 to 65536", f"{PREFIX}neg-pids-high"),
                                ("neg-grp-unknown", "is not an application service", f"{PREFIX}neg-grp-unknown-"),
                                ("neg-grp-repeat", "a service is named twice", f"{PREFIX}neg-grp-repeat-"),
                                ("neg-native", "needs record nmt", f"{PREFIX}neg-native"),
                                ("neg-map-outside", "which is not in the group", f"{PREFIX}neg-map-outside-"),
                                ("neg-set-ignored", "not a file of the repository", f"{PREFIX}neg-set-ignored"),
                                ("neg-set-outside", "leaves the repository", f"{PREFIX}neg-set-outside")):
        message = last_line(evidence.log(step))
        problems.need(wanted in message, f"{step}: refusal {message!r}")
        problems.need(not evidence.labels(start), f"{step} left an attempt")
        out[step] = {"exit_code": (evidence.step(step) or {}).get("exit_code"), "message": message}
    label = f"{PREFIX}neg-grp-mixed"
    run = counted(evidence, label, problems, code=1)
    if run is not None:
        failure = json.dumps(run["record"].get("failure") or run["record"].get("cause") or "")
        problems.need("overrides differs" in failure, f"{label}: not refused by the prereg comparison ({failure})")
        out["neg-grp-mixed"] = {"exit_code": exit_code(run["record"]), "failure": run["record"].get("failure")}
    label = f"{PREFIX}neg-set-sha"
    run = counted(evidence, label, problems, code=1)
    if run is not None:
        failure = json.dumps(run["record"].get("failure") or "")
        problems.need("overrides differ" in failure and not (run["dir"] / "loadgen").exists(),
                      f"{label}: not refused by the prereg comparison before anything ran ({failure})")
        out["neg-set-sha"] = {"exit_code": exit_code(run["record"]), "failure": run["record"].get("failure")}
    return out


def check_classload(evidence, problems):
    """AM5.1: the class-load record on the current image set. The stored log's SHA-256 is run.json's, the summary is
    recomputed from it with the repository's parser, the tag set includes aot (Java 25), no parse error; the images
    file has no application class index, so app is null; the JDK's default archive is mapped, no application
    archive is, and application classes come from the jars."""
    label = f"{PREFIX}classload"
    run = counted(evidence, label, problems)
    if run is None:
        return None
    record = run["record"]
    want = {service: ["classload"] for service in CLASSLOAD_SERVICES}
    problems.need(record.get("jvm_record_plan") == want, f"{label}: plan {record.get('jvm_record_plan')}")
    out = {}
    for service in CLASSLOAD_SERVICES:
        entry = ((record.get("jvm_records") or {}).get(service) or {}).get("classload") or {}
        data = record_file(run, entry, problems, label, f"{service} classload")
        if data is None:
            continue
        summary = classload.summarize(data.decode("utf-8", "replace"), None)
        problems.need(summary == entry.get("summary"), f"{label} {service}: summary differs from the stored log's")
        problems.need(entry.get("tags") == classload.AOT_TAGS, f"{label} {service}: tags {entry.get('tags')}")
        problems.need(entry.get("index") is None and summary.get("app") is None,
                      f"{label} {service}: a class index on the default image set")
        problems.need(not summary.get("errors"), f"{label} {service}: parse errors {summary.get('errors')}")
        archives = summary.get("archives") or []
        problems.need(any(a.get("jdk_default") and a.get("mapped") for a in archives),
                      f"{label} {service}: the JDK's default archive is not mapped")
        problems.need(summary.get("app_archive_mapped") is False, f"{label} {service}: an application archive mapped")
        sources = summary.get("sources") or {}
        problems.need((sources.get("app_jar") or 0) > 0 and (sources.get("archive") or 0) > 0,
                      f"{label} {service}: sources {sources}")
        out[service] = {"classes": summary.get("classes"), "sources": sources,
                        "app_archive_mapped": summary.get("app_archive_mapped"),
                        "aot_linked_classes": summary.get("aot_linked_classes"),
                        "archives": [{k: a.get(k) for k in ("path", "tag", "layer", "jdk_default", "mapped")}
                                     for a in archives]}
    return out


def check_all(directory):
    evidence = Evidence(directory)
    problems = Problems()
    results = {
        "commands": check_commands(evidence, problems),
        "pids": check_pids(evidence, problems),
        "group": check_group(evidence, problems),
        "group_map": check_group_map(evidence, problems),
        "checks": check_checks(evidence, problems),
        "pincontrol": check_pincontrol(evidence, problems),
        "startup": check_startup(evidence, problems),
        "failover": check_failover(evidence, problems),
        "headerload": check_headerload(evidence, problems),
        "native": check_native(evidence, problems),
        "overhead": check_overhead(evidence, problems),
        "negative": check_negative(evidence, problems),
        "probes": check_probes(evidence, problems),
        "group3": check_group3(evidence, problems),
        "image_aa": check_image_aa(evidence, problems),
        "sweep": check_sweep(evidence, problems),
        "classload": check_classload(evidence, problems),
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


def _edit_text(pattern, change):
    def apply(directory):
        path = _one(directory, pattern)
        path.write_text(change(path.read_text()))
    return apply


def _edit_gzip_json(pattern, change):
    def apply(directory):
        path = _one(directory, pattern)
        body = json.loads(gzip.decompress(path.read_bytes()))
        change(body)
        path.write_bytes(gzip.compress(json.dumps(body, sort_keys=True).encode(), compresslevel=9, mtime=0))
    return apply


def _edit_lines(pattern, change):
    def apply(directory):
        path = _one(directory, pattern)
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        change(rows)
        path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    return apply


def _set_step(step, **values):
    def change(rows):
        for row in rows:
            if row.get("step") == step:
                row.update(values)
    return change


def _drop_native(body):
    events = body["print"]["recording"]["events"]
    body["print"]["recording"]["events"] = [e for e in events if e.get("type") != "jdk.NativeMemoryUsageTotal"]


def _new_attempt(name):
    def apply(directory):
        target = pathlib.Path(directory) / "runs" / name
        target.mkdir(parents=True)
        (target / "run.json").write_text("{}")
    return apply


R = "runs/" + PREFIX
NEGATIVE_CONTROLS = [
    ("step exit code", _edit_lines("commands.jsonl", _set_step("pids", exit_code=1))),
    ("negative control passed", _edit_lines("commands.jsonl", _set_step("neg-pids-low", exit_code=0))),
    ("host marker during a step", _edit_lines("commands.jsonl", _set_step("native", host_marker_appeared=True))),
    ("pids.max not the override", _edit_json(R + "pids/run.json", lambda b: b["verified_stack"]["dispatcher"]["cgroup"]
                                             .update({"pids.max": "128"}))),
    ("PidsLimit not the override", _edit_json(R + "pids/run.json", lambda b: b["verified_stack"]["gateway-b"]
                                              ["HostConfig"].update(PidsLimit=128))),
    ("named service with the other value", _edit_json(R + "grp-p0-b/run.json", lambda b: b["overrides"]
                                                      ["java_opts_append"].update({"gateway-b": "-XX:+UseSerialGC"}))),
    ("unnamed service differs", _edit_json(R + "grp-p0-b/run.json", lambda b: b["overrides"]["java_opts_append"]
                                           .update({"control-api": "-Dfrj.selftest.unnamed=false"}))),
    ("named service final flags", _edit_text(R + "grp-p0-b/flags-generated-gateway-a.txt",
                                             lambda t: t.replace("bool UseSerialGC                              = false",
                                                                 "bool UseSerialGC                              = true", 1))),
    ("A/A final flag differs", _edit_text(R + "grp-aa-p0-b/flags-generated-control-api.txt",
                                          lambda t: t.replace("bool UseCompressedOops                        = true",
                                                              "bool UseCompressedOops                        = false",
                                                              1))),
    ("echo differs", _edit_json(R + "grp-aa-p0-a/run.json", lambda b: b["java_tool_options"]["gateway-a"]
                                .update(echo="-XX:+UseG1GC"))),
    ("A/A halves differ", _edit_json(R + "grp-aa-p0-b/run.json", lambda b: b["parameters"].update(rate=51))),
    ("startup variant letter", _edit_json(R + "su-aa/startup.json", lambda b: b[1].update(variant="A"))),
    ("startup image id", _edit_json(R + "su-sigterm/startup.json", lambda b: b[0].update(image_id="sha256:x"))),
    ("void repetition passed", _edit_json(R + "su-void/startup.json", lambda b: b[-1].update(void=False))),
    # AM7.1
    ("restarted once ready but not void", _edit_json(R + "su-aa/startup.json", lambda b: b[0]["ready_state"]
                                                     ["gateway-a"].update(restart_count=1))),
    ("restart count not reported", _edit_json(R + "su-sigterm/startup.json", lambda b: b[1]["ready_state"]
                                              ["gateway-a"].update(restart_count=None))),
    ("sigterm item 1a read after the service exited",
     _edit_json(R + "su-sigterm/startup.json", lambda b: b[0]["jvm_checks"]["services"]["gateway-a"].update(
         {"pid": None, "error": "the container has no running process"}))),
    ("not running once ready", _edit_json(R + "su-first/startup.json", lambda b: b[1]["ready_state"]
                                          ["dispatcher"].update(status="restarting"))),
    ("ready_state missing", _edit_json(R + "su-first/startup.json", lambda b: b[0].pop("ready_state"))),
    ("failover session time", _edit_json(R + "fo/failover.json",
                                         lambda b: [s.update(started_us=s["started_us"] + 1000)
                                                    for s in b["sessions"] if s["started_us"] > b["kill_us"]])),
    ("header connection closed", _edit_json(R + "hl/headerload.json",
                                            lambda b: b["records"][0].update(closed_by_server=True))),
    ("native series removed", _edit_gzip_json("derived/" + PREFIX + "native/gateway-a.jfr.json.gz", _drop_native)),
    ("refused for another reason", _edit_text("logs/neg-grp-unknown.log",
                                              lambda _t: "prereg.json is unreadable: no such file\n")),
    ("refusal left an attempt", _new_attempt(PREFIX + "neg-native")),
    ("mixed group not refused by prereg", _edit_json(R + "neg-grp-mixed/run.json", lambda b: b.update(failure={}))),
    ("published figure", _edit_json("results.json", lambda b: b["pids"]["dispatcher"].update({"pids.max": "1"}))),
    # P5-15 items 2a, 1a, 5a, 5b, 5c.
    ("mapping echo shows the other value", _edit_json(R + "grp-map-p0-a/run.json", lambda b: b["java_tool_options"]
                                                      ["gateway-a"].update(echo="-Dfrj.st.b=1"))),
    ("mapping value swapped", _edit_json(R + "grp-map-p0-a/run.json", lambda b: b["overrides"]["java_opts_append"]
                                         .update({"gateway-a": "-Dfrj.st.b=1", "gateway-b": "-Dfrj.st.a=1"}))),
    ("cgroup root not as read", _edit_json(R + "checks/run.json", lambda b: b["jvm_checks"]["services"]["gateway-a"]
                                           .update(cgroup_inside="0::/system.slice"))),
    ("netty_native missing", _edit_json(R + "checks/run.json", lambda b: b["jvm_checks_after"]["services"]
                                        ["gateway-b"].pop("netty_native"))),
    ("netty_native null without its error", _edit_json(R + "checks/run.json", lambda b: b["jvm_checks_after"]
                                                       ["services"]["control-api"].update(netty_native=None))),
    ("void attempt not void", _edit_json(R + "checks-void/run.json", lambda b: b.update(void=False))),
    ("settings digest not the file's", _edit_json(R + "native/run.json", lambda b: b["overrides"]["jvm_settings"]
                                                  ["gateway-a"].update(sha256="0" * 64))),
    ("heap events removed", _edit_gzip_json("derived/" + PREFIX + "native/control-api.jfr.json.gz",
                                            lambda body: body["print"]["recording"].update(
                                                events=[e for e in body["print"]["recording"]["events"]
                                                        if e.get("type") != "jdk.GCHeapSummary"]))),
    ("disabled pinned event read as no pinning", _edit_json(R + "neg-pin-off/run.json", lambda b: b["pincontrol"]
                                                            ["cases"]["monitor-park"].update(
                                                                finding="no pinned event at this threshold"))),
    ("settings digest refusal not by prereg", _edit_json(R + "neg-set-sha/run.json", lambda b: b.update(failure={}))),
    # AM1.1, AM2.3, AM3.2, AM4.1/AM4.2, 5c r1.
    ("shared namespace read as private", _edit_json("probes/cgns-host.json", lambda b: b.update(cgroup_inside="0::/"))),
    ("probe container left behind", _edit_json("probes/cgns-private.json", lambda b: b.update(residual=True))),
    ("two-CPU plan not applied", _edit_json(R + "grp3-2cpu-p0-b/run.json", lambda b: b["verified_stack"]["gateway-a"]
                                            ["cgroup"].update({"cpu.max": "100000 100000"}))),
    ("group value missing on control-api", _edit_json(R + "grp3-2cpu-p0-a/run.json", lambda b: b["java_tool_options"]
                                                      ["control-api"].update(echo=""))),
    ("container image id not its images file's", _edit_json(R + "img-aa-p0-b/run.json", lambda b: b["services"]
                                                            ["gateway-a"].update(image_id="sha256:" + "1" * 64))),
    ("sweep level without pids_limit", _edit_json(R + "sw-s200/run.json", lambda b: b["overrides"].pop("pids_limit"))),
    ("after reading missing", _edit_json(R + "sw-s100/run.json", lambda b: b.pop("jvm_checks_after"))),
    ("bare sweep refused elsewhere", _edit_json(R + "neg-sw-s100/run.json", lambda b: b.update(failure={}))),
    # AM5.1.
    ("class-load summary not the stored log's", _edit_json(R + "classload/run.json", lambda b: b["jvm_records"]
                                                           ["gateway-a"]["classload"]["summary"].update(classes=1))),
    ("application archive mapped", _edit_json(R + "classload/run.json", lambda b: b["jvm_records"]["control-api"]
                                              ["classload"]["summary"].update(app_archive_mapped=True))),
    ("positive control does not hold", _edit_json(R + "pin-21-20ms/run.json", lambda b: b["pincontrol"]["cases"]
                                                  ["monitor-park"].update(holds=False))),
    ("p2 setting without its parallelism", _edit_json(R + "pin-21-1ms/run.json", lambda b: b["pincontrol"]["cases"]
                                                      ["monitor-entry-p2"]["carriers"].update(parallelism=1))),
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
