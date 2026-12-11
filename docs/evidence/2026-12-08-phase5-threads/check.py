#!/usr/bin/env python3
"""Check the P5-7 evidence (thread model: -Dfleetrelay.threads=virtual against =platform) and recompute every
published figure. The evidence-level run checks I1 (counted runs match the preregistration), I2 (every attempt
stays in the evidence), I3 (held levels, sweep decisions and fit residuals), I4 (the modes, item 1a and
PrintFlagsFinal), the JFR record binding, I5 (the exclusive window) and I6 (the fingerprint). Reading shared
with P5-6 comes from P5-6's check.py, loaded as `common` (common.py next to this file once staged, else
P57_COMMON).

  python3 -B check.py              every check; recompute and compare with results.json and the rendered blocks
  python3 -B check.py --write      recompute and write results.json and README.md (only when every check passes)
  python3 -B check.py --render     --write, and also the result blocks of docs/java-port/phase5/P5-7.md

Layout (as P5-6, plus): calibration/<label>/ for every p5-7-cal- attempt (calibration sweep levels included) and
window/cal-steps.jsonl; runs/<label>/ for the fit runs (<prefix>[t<r>-]p<k>-<a|b>) and the sweep levels
(<prefix>[t<r>-]p<k>-<a|b>-s<sessions>); window/sweeps.jsonl (one row per counted sweep: cell, pair, side, try,
the runner's sweep.json decision).

Invariants (contract P5-7): I1 counted runs match prereg.json; I2 every attempt in the evidence; I3 CO-corrected
latencies and honest fits (residuals published); I4 the modes differ only in -Dfleetrelay.threads and carry the same
pids_limit override, and every counted run's item 1a record meets the preregistered cgroup-root and grpc-pt-
expectations (check over run.json's jvm_checks, overrides.java_opts_append and java_tool_options echo; each pair through
perfkit.check_pair and variants.check_runs with the preregistered values; PrintFlagsFinal equal in both modes); I5
exclusive window and host marker; I6 no code changed.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import math
import os
import pathlib
import re
import statistics
import sys
import types

HERE = pathlib.Path(__file__).resolve().parent
PACKAGE_PREFIX = "p5-7-"
GATEWAYS = ("gateway-a", "gateway-b")
SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
SWEEP_LABEL = re.compile(r"^(p5-7-(?:sw|swaa)-)(?:t(\d+)-)?p(\d+)-([ab])-s(\d+)$")
FIT_LABEL = re.compile(r"^(p5-7-f(\d+)-)(?:t(\d+)-)?p(\d+)-([ab])$")
CAL_LABEL = re.compile(r"^p5-7-cal-(?:(p128)-(virtual|platform)-t(\d+)"
                       r"|(c100)-(virtual|platform)-(?:s(\d+)-)?t(\d+)"
                       r"|(csw)-(virtual|platform)-h(\d+)-t(\d+)-s(\d+)"
                       r"|(fit)-(virtual|platform)-n(\d+)-s(\d+)-t(\d+))$")
FLAG_LINE = re.compile(r"\s*\S+\s+(\w+)\s+:?=\s+(\S+)")
MIB = 1024 * 1024
CAUSE_ORDER = ("memory", "pids", "cpu", "errors", "latency")


def _load_path(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _common_path():
    staged = HERE / "common.py"
    if staged.is_file():
        return staged
    env = os.environ.get("P57_COMMON")
    if env:
        return pathlib.Path(env)
    raise SystemExit("common.py (P5-6's check.py) is missing next to this file; P57_COMMON names it elsewhere")


if os.environ.get("P57_ROOT") and not os.environ.get("P56_ROOT"):
    os.environ["P56_ROOT"] = os.environ["P57_ROOT"]
sys.dont_write_bytecode = True
common = _load_path("p57_common", _common_path())
ROOT = common.ROOT
prereg_tool = _load_path("p57_make_prereg", HERE / "make-prereg.py")
sweep_rule = _load_path("p57_sweep", ROOT / "java" / "loadgen" / "selftest" / "sweep.py")
perfkit = _load_path("p57_perfkit", ROOT / "java" / "perf" / "perfkit.py")
variants = _load_path("p57_variants", ROOT / "java" / "perf" / "variants.py")
DESIGN = prereg_tool.DESIGN


# --- labels -------------------------------------------------------------------------------------------------------

def parse_counted(label):
    """{cell_prefix, try, pair, side, sessions} of a counted label, or None."""
    m = SWEEP_LABEL.match(label)
    if m:
        return {"kind": "sweep", "prefix": m.group(1), "try": int(m.group(2) or 1), "pair": int(m.group(3)),
                "side": m.group(4).upper(), "sessions": int(m.group(5))}
    m = FIT_LABEL.match(label)
    if m:
        return {"kind": "fit", "prefix": m.group(1), "count": int(m.group(2)), "try": int(m.group(3) or 1),
                "pair": int(m.group(4)), "side": m.group(5).upper(), "sessions": int(m.group(2))}
    return None


def sweep_prefix(cell_prefix, pair, side, try_=1):
    return f"{cell_prefix}{'' if try_ == 1 else f't{try_}-'}p{pair}-{side.lower()}-"


def pair_first(pair):
    return "A" if pair % 2 == 0 else "B"


# --- I4: one option apart, the same override, item 1a met ----------------------------------------------------------

def mode_of_value(value):
    """The mode a variant value selects: exactly one -Dfleetrelay.threads token, and it names a known mode."""
    tokens = [t for t in str(value).split() if t.startswith(f"-D{prereg_tool.PROPERTY}=")]
    if len(tokens) != 1:
        return None
    found = [m for m, opt in prereg_tool.MODES.items() if opt == tokens[0]]
    return found[0] if found else None


def strip_mode(value):
    return " ".join(t for t in str(value).split() if not t.startswith(f"-D{prereg_tool.PROPERTY}="))


def cell_key_problems(cell):
    """P5-15 AM5.3/AM6.2 on a cell: the group key is the canonical spelling (the four services sorted by name), and
    the variants differ on every service in a compared cell and on none in an A/A cell (the variant value is one
    string for all four services, so equal strings mean equal on every service)."""
    out = []
    key = str(cell.get("variant_key"))
    canonical = "java_opts_append[" + ",".join(sorted(SERVICES)) + "]"
    if key != canonical:
        inner = key[len("java_opts_append["):-1].split(",") if key.startswith("java_opts_append[") else None
        if inner is not None and sorted(inner) == sorted(SERVICES):
            out.append(f"variant key {key} is not the canonical spelling {canonical}")
        else:
            out.append(f"variant key {key} is not {canonical}")
    values = cell.get("variants") or {}
    same = values.get("A") == values.get("B")
    if cell.get("kind") == "java-aa" and not same:
        out.append("the A/A cell's variants differ")
    if cell.get("kind") == "java-only" and same:
        out.append("the compared cell's variants are equal")
    return out


def mode_problems(run, cell, letter):
    """I4 on one run: every group service appends the variant's value (overrides.java_opts_append), the JVM echoed it
    (java_tool_options.<service>.echo contains it, when recorded), the value selects the variant's mode, the values of
    the two variants differ only in the -D token, and every other override equals the cell's."""
    out = cell_key_problems(cell)
    value = cell["variants"][letter]
    other = cell["variants"]["B" if letter == "A" else "A"]
    if strip_mode(value) != strip_mode(other):
        out.append("the variants differ in more than -Dfleetrelay.threads")
    want_mode = DESIGN[letter] if cell["kind"] == "java-only" else DESIGN["A"]
    if mode_of_value(value) != want_mode:
        out.append(f"variant {letter} selects {mode_of_value(value)}, not {want_mode}")
    overrides = run.get("overrides") or {}
    appended = overrides.get("java_opts_append") or {}
    for service in SERVICES:
        if appended.get(service) != value:
            out.append(f"{service}: java_opts_append is not variant {letter}'s value")
        echo = ((run.get("java_tool_options") or {}).get(service) or {}).get("echo")
        if echo is not None and prereg_tool.MODES[want_mode] not in str(echo).split():
            out.append(f"{service}: the JVM's JAVA_TOOL_OPTIONS echo lacks {prereg_tool.MODES[want_mode]}")
    for key, want in cell["overrides"].items():
        if key == "java_opts_append":
            continue
        if overrides.get(key) != want:
            out.append(f"override {key} differs from prereg.json")
    if overrides.get("pids_limit") != prereg_tool.PIDS_LIMIT:
        out.append(f"pids_limit {overrides.get('pids_limit')} is not {prereg_tool.PIDS_LIMIT}")
    return out


def jvm_check_problems(run, cell, letter):
    """I4's item 1a part: the run recorded the check with the cell's expectations, no expectation is unmet, and the
    observed values meet them (recomputed here, not taken from the runner's verdict). A void run is reported as
    void, not as a check failure; the caller keeps it in the denominator."""
    out = []
    checks = run.get("jvm_checks")
    if not isinstance(checks, dict):
        return ["no item 1a record (jvm_checks)"]
    expect = cell["overrides"].get("expect") or {}
    if checks.get("expect") != expect:
        out.append("item 1a expectations differ from prereg.json")
    services = checks.get("services") or {}
    for key, want in sorted(expect.items()):
        kind, _, rest = key.partition(".")
        if kind == "cgroup_root":
            seen = (services.get(rest) or {}).get("cgroup_inside")
        else:
            service, _, prefix = rest.partition(".")
            want = want.get(letter) if isinstance(want, dict) else want
            seen = ((services.get(service) or {}).get("threads") or {}).get(prefix)
        if seen != want:
            out.append(f"item 1a {key}: expected {want!r}, observed {seen!r}")
    if bool(checks.get("unmet")) != bool(out) and not out:
        out.append("the runner recorded an unmet expectation that the record does not show")
    return out


def flags_of(directory, service):
    path = pathlib.Path(directory) / f"flags-generated-{service}.txt"
    if not path.is_file():
        return None
    flags = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        m = FLAG_LINE.match(line)
        if m:
            flags[m.group(1)] = m.group(2)
    return flags


# The JVM picks this address at random at every start, so it differs between any two JVMs of one mode as well.
FLAGS_IGNORE = ("SharedBaseAddress",)


def flags_problems(dir_a, dir_b):
    """PrintFlagsFinal equal in both modes, per service (-D properties are not flags, P5-3 AM3), FLAGS_IGNORE
    aside."""
    out = []
    for service in SERVICES:
        a, b = flags_of(dir_a, service), flags_of(dir_b, service)
        if a is None or b is None:
            out.append(f"{service}: no PrintFlagsFinal record")
            continue
        differ = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k) and k not in FLAGS_IGNORE)
        if differ:
            out.append(f"{service}: PrintFlagsFinal differs between the modes in {', '.join(differ[:5])}")
    return out


# The load generator's copy of each run's appended options and variant letter: the runner writes them into
# loadgen_parameters, a path variants.allowed_paths does not list for an option group (its parameters.java_opts and
# overrides.java_opts_append are listed). The values are checked through overrides.java_opts_append above. The clock
# readings of the idle time before the load and of the hold, and the directory of the recordings (absent when a level
# broke before they were read), are records of one run, not settings.
PAIR_IGNORE = ("loadgen_parameters.java_opts.*", "loadgen_parameters.variant", "pre_idle.from_ns",
               "pre_idle.until_ns", "hold.hold_from_ns", "hold.hold_until_ns", "jvm_records_dir")


def pair_record_problems(run_a, run_b, cell):
    """I4 on two runs of one pair (a fit pair, or one sweep level of both sides): the frozen helpers accept the pair.
    perfkit.check_pair(run_a, run_b, cell): kind, variant key, each run's value equal to its preregistered variant,
    and for the A/A cell nothing else different. For the compared cells also variants.check_runs(run_a, run_b, key,
    PAIR_IGNORE, values=the cell's variants): nothing outside the variant key's paths differs between the two whole
    run.json records, and every named service carries its own variant's value (a pair whose services swapped values
    is refused; an option group needs the preregistered values)."""
    out = []
    view = {k: cell.get(k) for k in perfkit.CELL_VARIANT_FIELDS}
    try:
        perfkit.check_pair(run_a, run_b, view)
    except (perfkit.CheckFailed, perfkit.SetupError) as exc:
        out.append(f"perfkit check_pair refuses the pair: {exc}")
    if cell.get("kind") != "java-only":
        return out
    try:
        variants.check_runs(run_a, run_b, cell["variant_key"], ignore=PAIR_IGNORE, values=cell["variants"])
    except variants.VariantError as exc:
        out.append(f"variants check_runs refuses the pair: {exc}")
    return out


# --- per-attempt figures ------------------------------------------------------------------------------------------

def throttle_share(directory, run, service):
    """(share, detail) of one service over the steady window (design throttle.rule, P5-6 AM1.6's algorithm)."""
    rows = common.cgroup_rows(directory).get(service) or []
    start, end = common.steady_bounds(directory)
    period, source = common.cfs_period_usec(run, service)
    periods = (end - start) / 1000.0 / period
    throttled = common.value_at(rows, end, "nr_throttled") - common.value_at(rows, start, "nr_throttled")
    share = throttled / periods if periods > 0 else None
    return share, {"throttled_periods": round(throttled, 3), "window_periods": round(periods, 3),
                   "period_usec": period, "period_source": source}


def cpu_per_1000(directory):
    """Both gateways' CPU seconds per 1,000 acknowledged commands of the steady window."""
    summary = common.loadgen_summary(directory) or {}
    acks = (((summary.get("windows") or {}).get("steady") or {}).get("ack") or {}).get("count")
    if not acks:
        return None
    rows = common.cgroup_rows(directory)
    start, end = common.steady_bounds(directory)
    used = sum(common.value_at(rows[g], end, "usage_usec") - common.value_at(rows[g], start, "usage_usec")
               for g in GATEWAYS)
    return round(used / 1e6 / acks * 1000, 6)


def thread_figures(run, source=None):
    """Per service: item 1a's counts per prefix and total from /proc before the measure step (jvm_checks); the same
    reading after the measure step (jvm_checks_after, P5-15 AM4.1: the count under load, or its error); the JFR
    summary's peak, largest active platform thread count and thread starts when the run carries JFR. "under_load"
    is the figure the design's thread-count source names (P5-7 AM1.6): after_total for "after", jfr_peak for
    "jfr"; None (with under_load_error) when that reading is missing."""
    source = source or DESIGN["sweep"]["thread_counts"]["source"]
    out = {}
    after_all = run.get("jvm_checks_after")
    for service in SERVICES:
        jfr_item = ((run.get("jvm_records") or {}).get(service) or {}).get("jfr") or {}
        threads = (jfr_item.get("summary") or {}).get("threads") or {}
        one_a = ((run.get("jvm_checks") or {}).get("services") or {}).get(service) or {}
        row = {"jfr_peak": threads.get("peak"), "jfr_max_active": threads.get("max_active"),
               "jfr_started": threads.get("started"), "proc_total": one_a.get("threads_total"),
               "proc_prefixes": one_a.get("threads"), "after_total": None, "after_prefixes": None,
               "after_error": None}
        if not isinstance(after_all, dict):
            row["after_error"] = "no reading after the measurement (jvm_checks_after)"
        elif after_all.get("error"):
            row["after_error"] = str(after_all["error"])
        else:
            after = (after_all.get("services") or {}).get(service)
            if not isinstance(after, dict):
                row["after_error"] = f"no reading after the measurement for {service}"
            else:
                row["after_total"], row["after_prefixes"] = after.get("threads_total"), after.get("threads")
                if after.get("error"):
                    row["after_error"] = str(after["error"])
                elif row["after_total"] is None:
                    row["after_error"] = "the reading after the measurement has no threads_total"
        if source == "after":
            row["under_load"] = row["after_total"] if row["after_error"] is None else None
            row["under_load_error"] = row["after_error"]
        else:
            row["under_load"] = row["jfr_peak"]
            row["under_load_error"] = (None if row["jfr_peak"] is not None else
                                       jfr_item.get("gap") or "no JFR thread statistics")
        out[service] = row
    return out


def refused_streams(directory):
    """Streams the gateways refused or dropped while sessions connected: reconnects, or a loadgen failure while
    waiting for the devices (the platform mode's RESOURCE_EXHAUSTED rejection shows this way to the load
    generator)."""
    summary = common.loadgen_summary(directory) or {}
    reconnects = int((summary.get("counts") or {}).get("reconnects") or 0)
    failure = str(summary.get("failure") or "")
    return reconnects > 0 or "did not become ONLINE" in failure, {"reconnects": reconnects, "failure": failure or None}


PERMIT_REFUSAL = "RESOURCE_EXHAUSTED: stream thread limit reached"


def stream_refusals(directory):
    """P5-7 AM3.1: streams a gateway refused for want of a session thread (the platform mode's permit refusal, gRPC
    RESOURCE_EXHAUSTED "stream thread limit reached", ConnectService's only RESOURCE_EXHAUSTED), as the load
    generator counted them: the grpc_status_details entries (setup and measured) with exactly that code and
    description (a cause may follow in parentheses); another RESOURCE_EXHAUSTED (another description, e.g. a
    transport's "Bandwidth exhausted") is not a refusal. A phase keeps at most 32 distinct details, the rest under
    "other": when a phase's details were capped, the by-kind count grpc_RESOURCE_EXHAUSTED of counts.errors plus
    setup.grpc_errors (never capped) is taken when larger. Reconnections alone are not a refusal: the load
    generator's own device sessions reconnect when it saturates, in either mode."""
    summary = common.loadgen_summary(pathlib.Path(directory)) or {}
    details = {name: phase for name, phase in (summary.get("grpc_status_details") or {}).items()
               if isinstance(phase, dict)}
    detailed = sum(int(count or 0) for phase in details.values() for status, count in phase.items()
                   if str(status) == PERMIT_REFUSAL or str(status).startswith(PERMIT_REFUSAL + " ("))
    if not any("other" in phase for phase in details.values()):
        return detailed
    by_kind = sum(int((errors or {}).get("grpc_RESOURCE_EXHAUSTED") or 0)
                  for errors in ((summary.get("counts") or {}).get("errors"),
                                 (summary.get("setup") or {}).get("grpc_errors")) if isinstance(errors, dict))
    return max(detailed, by_kind)


def killed_at_limit(directory, run):
    """Services killed at or exited on their memory limit, or that did not start within it (P5-6 AM1.4 (a): compose
    reported them unhealthy without a host-interference signature, or P5-15 AM2.1's setup state shows it)."""
    directory = pathlib.Path(directory)
    killed = set()
    if (directory / "services" / "events.jsonl").is_file() or (directory / "services" / "state.json").is_file():
        killed |= set(common.memory_killed(directory)) if (directory / "services" / "events.jsonl").is_file() else set()
        killed |= {s for s, row in common.service_state(directory).items()
                   if isinstance(row, dict) and row.get("oom_killed")}
    if (run.get("failure") or {}).get("step") == "setup":
        starting = set(common.start_failures(directory, run)) | set(common.setup_state_memory(run))
        if starting and not common.signatures.find_signature(directory):
            killed |= starting
    return sorted(killed)


def level_causes(directory, run, mode, cell, verdict_reasons, sessions):
    """The causes of a level that did not hold, in design order (memory, pids, cpu, errors, latency), each with its
    evidence; the first is the level's primary cause."""
    causes = []
    # P5-7 AM3.1, AM3.4: a memory cause names one of the four Java services (a killed service outside them is
    # AM2.1's Escalate, read_sweep's outside); a pids cause needs a stream refusal, reconnections alone are errors
    killed = [s for s in killed_at_limit(directory, run) if s in SERVICES]
    if killed:
        causes.append(("memory", f"killed at or exited on the memory limit: {', '.join(killed)}"))
    refusals = stream_refusals(directory)
    _refused, detail = refused_streams(directory)
    if refusals:
        _c, permits = prereg_tool.budget((cell.get("overrides") or {}).get("pids_limit"))
        where = "platform permits A = %d per gateway" % permits if mode == "platform" else "virtual mode"
        causes.append(("pids", f"{refusals} streams refused with RESOURCE_EXHAUSTED ({where}): {detail}"))
    try:
        shares = {g: throttle_share(directory, run, g)[0] for g in GATEWAYS}
    except (OSError, ValueError, KeyError):
        shares = {}
    over = {g: round(s, 4) for g, s in shares.items() if s is not None and s > prereg_tool.THROTTLE_SHARE}
    if over:
        causes.append(("cpu", f"throttled share above {prereg_tool.THROTTLE_SHARE}: {over}"))
    errors = [r for r in verdict_reasons if any(w in r for w in ("timeouts", "receipt_less", "errors",
                                                                 "loadgen failure", "exited", "void"))]
    if detail["reconnects"] and not refusals:
        errors.append(f"{detail['reconnects']} device reconnections without a stream refusal")
    if errors:
        causes.append(("errors", "; ".join(errors)))
    if any("p99" in r for r in verdict_reasons):
        causes.append(("latency", "; ".join(r for r in verdict_reasons if "p99" in r)))
    return [{"cause": c, "evidence": e} for c, e in causes]


# --- P5-7 AM3: how a sweep level is read (calibration and counted sweeps, both modes) ---------------------------

WARMUP_BEYOND = re.compile(r"^lag\.hlog: warm-up sender-lag p99\.9 is (\d+) us\b")
JVM_RECORDS_STEP = "jvm-records"


def beyond_reasons(directory):
    """The load generator's beyond-the-instrument reasons (loadgen/check.json); None when the file is missing or
    unreadable."""
    path = pathlib.Path(directory) / "loadgen" / "check.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8")).get("beyond_instrument")
    except (OSError, ValueError, AttributeError):
        return None
    return [str(item) for item in items] if isinstance(items, list) else None


def warmup_only(directory):
    """P5-7 AM3.2: the level's beyond reasons all concern the warm-up window (none concerns the steady window, the
    CPU or GC). A missing or empty reason list is not warm-up only."""
    reasons = beyond_reasons(directory)
    return bool(reasons) and all(WARMUP_BEYOND.match(reason) for reason in reasons)


def warmup_figures(directory):
    """The warm-up window's sender-lag sample count and p99.9 (us), which P5-7.md lists for a warm-up-only beyond."""
    summary = common.loadgen_summary(pathlib.Path(directory)) or {}
    lag = (summary.get("sender_lag") or {}).get("warmup") or {}
    return {"samples": lag.get("count"), "p99_9_us": lag.get("p99.9")}


def services_lost(directory):
    """Services with any container event (oom, die, start) or a restart count: killed or restarted during the
    attempt."""
    directory = pathlib.Path(directory)
    lost = set()
    if (directory / "services" / "events.jsonl").is_file():
        lost |= {event.get("service") for event in common.service_events(directory)}
    lost |= {service for service, row in common.service_state(directory).items()
             if isinstance(row, dict) and int(row.get("restart_count") or 0) > 0}
    return sorted(service for service in lost if service)


def level_reading(directory, run, runner_holds, runner_reasons=()):
    """One sweep level as check.py and cal.py read it (P5-7 AM3.1-AM3.4), the same in calibration and counted
    sweeps and in both modes:
    - holds: the runner's level rule (P5-1) passed and none of the four Java services was killed at or exited on
      its memory limit (killed_at_limit, the test classify_attempt applies at the 100-session step; AM3.4);
    - killed: those Java services; outside: services outside the four (postgres, redis, a device) killed at or
      exiting on the memory limit, which are not a break of the measured system but AM2.1's Escalate (the caller
      escalates: next_action in calibration, sweep_status in counted sweeps);
    - beyond: None (within), "at-break" (the level does not hold and one of the four Java services was killed at its
      memory limit, or a gateway refused streams with RESOURCE_EXHAUSTED, AM3.1; reconnections alone are not a
      refusal),
      "warm-up" (every beyond reason concerns the warm-up window, AM3.2) or "counts" (the load generator beyond its
      limits: AM1.8's Escalate, AM1.10's halving);
    - jvm_records: the runner stopped at its jvm-records step, no service was killed or restarted and the load
      metrics are within the level rule (AM3.3: a failed read, not a thread-model break)."""
    directory = pathlib.Path(directory)
    run = run or {}
    every = killed_at_limit(directory, run) if run else []
    killed = [s for s in every if s in SERVICES]
    outside = [s for s in every if s not in SERVICES]
    summary = common.loadgen_summary(directory) if (directory / "loadgen").is_dir() else None
    refused = stream_refusals(directory) > 0 if summary is not None else False
    holds = bool(runner_holds) and not killed
    reasons = list(runner_reasons or [])
    if killed and runner_holds:
        reasons.append(f"memory kill at a level the runner held: {', '.join(killed)} (P5-7 AM3.4)")
    beyond = None
    if run.get("instrument_verdict") == "beyond":
        if not holds and (killed or refused):
            beyond = "at-break"
        elif warmup_only(directory):
            beyond = "warm-up"
        else:
            beyond = "counts"
    jvm_records = bool(
        not runner_holds and (run.get("failure") or {}).get("step") == JVM_RECORDS_STEP and not every
        and not services_lost(directory) and isinstance(summary, dict)
        and sweep_rule.level_verdict(0, summary, prereg_tool.THRESHOLD_US, prereg_tool.METRIC)[0])
    return {"holds": holds, "killed": killed, "outside": outside, "refused": refused, "beyond": beyond,
            "jvm_records": jvm_records, "reasons": reasons}


def read_sweep(levels):
    """A sweep's outcome under P5-7 AM3 from its levels in run order, each {label, sessions, holds (the runner's),
    reasons, directory, run}. The first level that does not hold (AM3.4: a memory kill at a level the runner held
    included) stops the sweep; the levels the runner ran above it are run after the break and count for nothing.
    Returns levels (with holds, reasons, after_break and notes), stop (that level, or None), held_sessions (the
    highest level below the stop), lower_bound (no stop), beyond (the labels at or below the stop whose beyond
    counts, AM3.1, AM3.2), outside ({label: [service]}: a service outside the four Java services killed at or exiting
    on the memory limit at a level at or below the stop, AM2.1's Escalate), jvm_records (the stop is AM3.3's failed
    read) and noted ({label: [note]}, for P5-7.md)."""
    out, stop, held, beyond, noted, outside = [], None, None, [], {}, {}
    for level in levels:
        row = {k: v for k, v in level.items() if k not in ("directory", "run")}
        if stop is not None:
            row.update(holds=False, after_break=True,
                       notes=["run after the sweep's stopping level; counts for nothing (P5-7 AM3.4)"])
            noted[row["label"]] = row["notes"]
            out.append(row)
            continue
        reading = level_reading(level["directory"], level.get("run") or {}, level.get("holds"), level.get("reasons"))
        notes = []
        if level.get("holds") and reading["killed"]:
            notes.append(f"the runner's level rule held; {', '.join(reading['killed'])} killed at or exited on the "
                         "memory limit, so the level does not hold (P5-7 AM3.4)")
        if reading["beyond"] == "warm-up":
            figures = warmup_figures(level["directory"])
            notes.append(f"load generator beyond in the warm-up only ({figures['samples']} sender-lag samples, "
                         f"p99.9 {figures['p99_9_us']} us); not counted (P5-7 AM3.2)")
        elif reading["beyond"] == "at-break":
            notes.append("load generator beyond at a level that broke on a Java service's memory limit or a stream "
                         "refusal; recorded beside the break (P5-7 AM3.1)")
        if reading["outside"]:
            outside[row["label"]] = reading["outside"]
            notes.append(f"{', '.join(reading['outside'])} (outside the four Java services) killed at or exited on "
                         "the memory limit: not a break of the measured system; Escalate (P5-7 AM3.1, AM2.1)")
        if reading["jvm_records"]:
            peaks = ", ".join(f"{service} {'–' if peak is None else f'{peak:.1f}'}"
                              for service, peak in service_peaks_mib(level["directory"]).items())
            notes.append("the runner could not read a JVM recording (jvm-records step) with the load metrics within "
                         f"the level rule; a failed read, not a break (P5-7 AM3.3); memory.peak MiB: {peaks}")
        if reading["beyond"] == "counts":
            beyond.append(row["label"])
        row.update(holds=reading["holds"], reasons=reading["reasons"], after_break=False, notes=notes,
                   killed=reading["killed"], outside=reading["outside"], beyond=reading["beyond"],
                   jvm_records=reading["jvm_records"])
        if notes:
            noted[row["label"]] = notes
        out.append(row)
        if reading["holds"]:
            held = level["sessions"]
        else:
            stop = row
    return {"levels": out, "stop": stop, "held_sessions": held, "lower_bound": stop is None, "beyond": beyond,
            "jvm_records": bool(stop and stop.get("jvm_records")), "noted": noted, "outside": outside}


def sweep_stop_kind(stop, directory, run, mode, pids_limit):
    """(kind, cause) of a calibration sweep's stopping level (read_sweep's stop): None when the schedule is
    exhausted; void1a; unclassified (no attempt record); jvm-records (P5-7 AM3.3); thread-model (a cause of
    level_causes); host (a host-interference signature); unclassified."""
    if stop is None:
        return None, None
    run = run or {}
    if run.get("void") and "item 1a" in str(run.get("void_reason")):
        return "void1a", run.get("void_reason")
    if not run:
        return "unclassified", "; ".join(stop.get("reasons") or [])
    if stop.get("jvm_records"):
        return "jvm-records", str((run.get("failure") or {}).get("error") or JVM_RECORDS_STEP)
    causes = level_causes(directory, run, mode, {"overrides": {"pids_limit": pids_limit}}, stop.get("reasons") or [],
                          stop["sessions"])
    if causes:
        return "thread-model", causes
    if common.signatures.find_signature(pathlib.Path(directory)):
        return "host", "; ".join(stop.get("reasons") or [])
    return "unclassified", "; ".join(stop.get("reasons") or [])


# --- sweeps -------------------------------------------------------------------------------------------------------

def sweep_from_levels(levels, threshold_us=None, metric=None):
    """Recompute a sweep's decision from its level attempts [(sessions, exit_code, summary)] in schedule order with
    P5-1's own rule; the result has the runner's sweep.json fields."""
    threshold_us = threshold_us or prereg_tool.THRESHOLD_US
    metric = metric or prereg_tool.METRIC
    by_sessions = {s: (code, summary) for s, code, summary in levels}
    ran = []

    def run_level(_index, sessions, _label):
        ran.append(sessions)
        if sessions not in by_sessions:
            raise LookupError(sessions)
        return by_sessions[sessions]

    try:
        result = sweep_rule.run_sweep(prereg_tool.SCHEDULE, threshold_us, run_level, "x-", metric)
    except LookupError as exc:
        raise ValueError(f"the sweep stops after level {exc.args[0]}, which has no attempt") from None
    extra = sorted(set(by_sessions) - set(ran))
    if extra:
        raise ValueError(f"levels {extra} ran after the sweep had stopped")
    return result


def sweep_status(level_rows, voided_labels, beyond_labels, setup_failed_labels, void_1a_labels,
                 jvm_records_labels=frozenset(), outside_labels=frozenset()):
    """(status, reason): valid, void (a level in a quiet-window void group), failed (the stopping level failed for a
    reason other than the thread model) or escalate (a level with the load generator beyond its limits). The rows'
    holds are read_sweep's (P5-7 AM3.4); beyond_labels are the levels whose beyond counts (AM3.1, AM3.2), and only
    levels up to the stopping level count; a stop in jvm_records_labels is AM3.3's failed read; a level up to the stop
    in outside_labels (a service outside the four Java services killed on the memory limit) escalates (AM3.1,
    AM2.1)."""
    labels = [row["label"] for row in level_rows]
    stop = next((row for row in level_rows if not row["holds"]), None)
    upto = labels[:labels.index(stop["label"]) + 1] if stop is not None else labels
    outside = [label for label in upto if label in outside_labels]
    if outside:
        return "escalate", (f"a service outside the four Java services was killed on the memory limit at "
                            f"{outside[0]} (P5-7 AM3.1, AM2.1)")
    beyond = [label for label in upto if label in beyond_labels]
    if beyond:
        return "escalate", f"the load generator is beyond its limits at {beyond[0]}"
    void = [label for label in labels if label in voided_labels]
    if void:
        return "void", f"quiet-window void group at {void[0]}"
    if stop is not None and stop["label"] in void_1a_labels:
        return "failed", f"{stop['label']}: item 1a expectation not met"
    if stop is not None and stop["label"] in setup_failed_labels:
        return "failed", f"{stop['label']}: setup failure or host interference"
    if stop is not None and stop["label"] in jvm_records_labels:
        return "failed", f"{stop['label']}: a JVM recording could not be read (P5-7 AM3.3)"
    return "valid", None


# --- memory fit ---------------------------------------------------------------------------------------------------

def ols(points):
    """Least squares y = intercept + slope x with every residual."""
    n = len(points)
    if n < 2:
        return {"slope": None, "intercept": None, "residuals": []}
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if sxx == 0:
        return {"slope": None, "intercept": None, "residuals": []}
    slope = sum((x - mx) * (y - my) for x, y in points) / sxx
    intercept = my - slope * mx
    return {"slope": slope, "intercept": intercept,
            "residuals": [[x, y - (intercept + slope * x)] for x, y in sorted(points)]}


def idle_point(directory):
    """Memory at the end of the hold: each gateway, their sum and control-api (bytes); a 0-session hold has
    hold/hold.json, a hold with sessions the loadgen summary's connected and closing marks."""
    directory = pathlib.Path(directory)
    hold = directory / "hold" / "hold.json"
    if hold.is_file():
        doc = common.read_json(hold)
        end = int(doc["hold_until_ns"])
    else:
        summary = common.loadgen_summary(directory)
        end = int(summary["sessions_closing_ns"])
    rows = common.cgroup_rows(directory)

    def last(series):
        before = [r for r in series if r["mono_ns"] <= end]
        if not before:
            raise ValueError("no memory sample before the end of the hold")
        return before[-1]["memory_current"]

    point = {g: last(rows.get(g) or []) for g in GATEWAYS}
    point["gateways"] = sum(point[g] for g in GATEWAYS)
    point["control-api"] = last(rows.get("control-api") or [])
    return point


def fit_mode(points_by_count, target):
    """One pair's fit for one mode: points_by_count {sessions: idle_point}; target gateways, gateway-a, gateway-b or
    control-api."""
    return ols([(n, p[target]) for n, p in sorted(points_by_count.items())])


def spread(values):
    values = [v for v in values if v is not None]
    return (max(values) - min(values)) if values else None


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def decide(diff, noise):
    if diff is None or noise is None:
        return "not decided"
    return "difference" if abs(diff) > noise else "within noise"


def fit_table(per_pair, target="gateways"):
    """per_pair {pair: {A: {count: point}, B: {count: point}}} -> slopes/intercepts per mode and the P4-5 rule."""
    out = {"target": target, "per_pair": {}, "A": {}, "B": {}}
    for k, sides in sorted(per_pair.items()):
        out["per_pair"][k] = {side: fit_mode(points, target) for side, points in sides.items()}
    for side in ("A", "B"):
        for key in ("slope", "intercept"):
            values = [fits[side][key] for fits in out["per_pair"].values() if side in fits]
            out[side][key] = {"values": values, "median": median(values), "range": spread(values)}
    for key in ("slope", "intercept"):
        noise = max([r for r in (out["A"][key]["range"], out["B"][key]["range"]) if r is not None], default=None)
        a, b = out["A"][key]["median"], out["B"][key]["median"]
        diff = None if a is None or b is None else b - a
        out[key] = {"B_minus_A": diff, "noise": noise, "verdict": decide(diff, noise)}
    return out


# --- held sessions ------------------------------------------------------------------------------------------------

def held_value(result):
    return {"held": result.get("held_sessions"), "lower_bound": bool(result.get("lower_bound"))}


def held_table(sweeps, aa):
    """sweeps {pair: {A: result, B: result}} of the sweep cell, aa the same for aa-sweep -> medians, noise, verdict
    (design decision_rule.held and lower_bound)."""
    out = {}
    for side in ("A", "B"):
        values = [held_value(sweeps[k][side]) for k in sorted(sweeps)]
        out[side] = {"values": [v["held"] for v in values], "median": median([v["held"] or 0 for v in values]),
                     "lower_bound": all(v["lower_bound"] for v in values) and bool(values)}
    noise_values = [abs((aa[k]["A"].get("held_sessions") or 0) - (aa[k]["B"].get("held_sessions") or 0))
                    for k in sorted(aa)]
    noise = max(noise_values) if noise_values else None
    diff = out["B"]["median"] - out["A"]["median"] if out["A"]["median"] is not None else None
    verdict = decide(diff, noise)
    if out["A"]["lower_bound"] and out["B"]["lower_bound"]:
        verdict = "not decided (both modes exhausted the schedule)"
    elif verdict == "difference" and ((diff < 0 and out["B"]["lower_bound"]) or (diff > 0 and out["A"]["lower_bound"])):
        verdict = "not decided (the larger value is a lower bound of the other mode)"
    out.update(noise=noise, B_minus_A=diff, verdict=verdict)
    return out


def conclusion(held, fit):
    """The preregistered conclusion rule (design conclusion_rule)."""
    platform_more = held["verdict"] == "difference" and held["B_minus_A"] > 0
    slope = fit["slope"]
    slope_larger = slope["verdict"] == "difference" and slope["B_minus_A"] > 0
    if platform_more and not slope_larger:
        return "switch to platform thread pools"
    return "keep virtual threads"


# --- thread counts per level and the conclusion's thread comparison (P5-7 AM1.13; gaps AM1.12) ----------------------

def thread_comparison_level(sweeps):
    """The level the conclusion's thread comparison uses (P5-7 AM1.13, design thread_comparison.level): the highest
    level every counted sweep of both modes held, i.e. the minimum of their held-sessions results; None when a
    counted sweep held no level (then no thread comparison, with that reason). sweeps {pair: {A: result,
    B: result}} with held_sessions, as held_table takes them."""
    values = [sweeps[k][side].get("held_sessions") for k in sorted(sweeps) for side in ("A", "B")
              if side in sweeps[k]]
    if not values or any(not v for v in values):
        return None
    return min(values)



def thread_comparison_rule_problems(prereg):
    """P5-7 AM1.13: the thread-comparison rule is fixed in the design before calibration and prereg.json copies it
    unchanged; any difference is a problem."""
    got = prereg.get("thread_comparison")
    if got is None:
        return ["prereg.json has no thread_comparison (P5-7 AM1.13)"]
    want = DESIGN["thread_comparison"]
    return [f"prereg.json thread_comparison.{key} differs from the design (P5-7 AM1.13)"
            for key in sorted(set(want) | set(got)) if got.get(key) != want.get(key)]

def thread_cells(levels_by_sweep, source=None):
    """{(side, sessions, service): [{pair, label, count, reason}]} over the counted sweeps' levels.
    levels_by_sweep {(pair, side): [level rows with sessions, label and run]} (sweep_side's levels). A missing count
    carries its recorded reason (thread_figures' under_load_error); it is a gap, never a failed level."""
    out = {}
    for (pair, side), levels in sorted(levels_by_sweep.items()):
        for level in levels:
            figures = thread_figures(level.get("run") or {}, source)
            for service in SERVICES:
                row = figures[service]
                out.setdefault((side, level["sessions"], service), []).append(
                    {"pair": pair, "label": level.get("label"), "count": row["under_load"],
                     "reason": None if row["under_load"] is not None else
                     (row["under_load_error"] or "no count")})
    return out


def thread_gaps(cells):
    """Every (side, sessions, service, pair, label, reason) without a count, sorted: the doc lists each one."""
    return [(side, sessions, service, r["pair"], r["label"], r["reason"])
            for (side, sessions, service), rows in sorted(cells.items()) for r in rows if r["count"] is None]


def unheld_sweeps(sweeps):
    """[(side, pair)] of the counted sweeps that held no level: the reason the conclusion states when there is no
    thread comparison (P5-7 AM1.13)."""
    return [(side, k) for k in sorted(sweeps) for side in ("A", "B")
            if side in sweeps[k] and not sweeps[k][side].get("held_sessions")]


def thread_comparison(cells, level, pairs, unheld=()):
    """The conclusion's thread comparison at `level` (thread_comparison_level): per service each mode's median over
    its counted sweeps, or, when any counted sweep has no count there (a gap, or no attempt at the level), no
    comparison for that service and the reasons; never a neighbouring level (P5-7 AM1.13, AM1.12 at that level)."""
    out = {"level": level, "services": {}, "unheld": list(unheld)}
    if level is None:
        return out
    for service in SERVICES:
        row = {"gaps": []}
        for side in ("A", "B"):
            rows = {r["pair"]: r for r in cells.get((side, level, service), [])}
            values = []
            for pair in pairs:
                found = rows.get(pair)
                if found is None:
                    row["gaps"].append((side, pair, None, "no attempt at this level"))
                elif found["count"] is None:
                    row["gaps"].append((side, pair, found["label"], found["reason"]))
                else:
                    values.append(found["count"])
            row[side] = median(values) if len(values) == len(pairs) and values else None
        if row["gaps"]:
            row["A"] = row["B"] = None
        out["services"][service] = row
    return out


def render_threads(cells):
    """The threads block: per mode, level and service the median count under load over the counted sweeps (– when
    a sweep has no count there), then every gap with its reason (P5-7 AM1.12)."""
    source = DESIGN["sweep"]["thread_counts"]["source"]
    lines = ["<!-- p5-7:threads begin -->",
             "Thread count under load per service and level (" +
             ("the /proc reading after each level's measurement" if source == "after" else "JFR peak") +
             "), median over the counted sweeps of each mode; – where a sweep has no count at that level (listed "
             "below).", "", "| mode | sessions | " + " | ".join(SERVICES) + " |",
             "|---|---|" + "---|" * len(SERVICES)]
    keys = sorted({(side, sessions) for side, sessions, _service in cells})
    for side, sessions in keys:
        values = []
        for service in SERVICES:
            rows = cells.get((side, sessions, service), [])
            counts = [r["count"] for r in rows]
            values.append(rnd(median(counts)) if rows and all(c is not None for c in counts) else "–")
        lines.append(f"| {DESIGN[side]} | {sessions} | " + " | ".join(values) + " |")
    gaps = thread_gaps(cells)
    lines += ["", "Levels without a thread count (the level stands; not repeated):" if gaps else
              "Every counted level has a thread count for every service."]
    for side, sessions, service, pair, label, reason in gaps:
        lines.append(f"- {DESIGN[side]}, pair {pair}, {sessions} sessions, {service} ({label}): {reason}")
    lines.append("<!-- p5-7:threads end -->")
    return "\n".join(lines)


def render_conclusion(held, fit, comparison):
    """The conclusion block: the preregistered decision, then the thread comparison at its level; a service with a
    gap at that level is stated as such, with the reasons, and no other level is used for it (P5-7 AM1.13; gaps
    AM1.12). Without a level (a counted sweep held none) no thread comparison is made and the reason is stated."""
    lines = ["<!-- p5-7:conclusion begin -->", f"Decision: {conclusion(held, fit)} (held sessions: "
             f"{held['verdict']}; gateway memory slope: {fit['slope']['verdict']})."]
    level = comparison.get("level")
    if level is None:
        who = ", ".join(f"{DESIGN[side]} pair {pair}" for side, pair in comparison.get("unheld") or [])
        lines.append("Thread comparison: not stated, a counted sweep held no level" + (f" ({who})." if who else "."))
    else:
        lines.append(f"Thread comparison at {level} sessions, the largest level every counted sweep of both modes "
                     "held:")
        for service, row in comparison["services"].items():
            if row["gaps"]:
                why = "; ".join(f"{DESIGN[side]} pair {pair}: {reason}" for side, pair, _label, reason in row["gaps"])
                lines.append(f"- {service}: not stated, the count at {level} sessions is missing ({why}); no other "
                             "level is used in its place.")
            else:
                lines.append(f"- {service}: {DESIGN['A']} {rnd(row['A'])}, {DESIGN['B']} {rnd(row['B'])}.")
    lines.append("<!-- p5-7:conclusion end -->")
    return "\n".join(lines)


# --- calibration --------------------------------------------------------------------------------------------------

MODES = ("virtual", "platform")


def _attempts(rows, phase):
    return [r for r in rows if r.get("phase") == phase and r.get("kind") != "decision"]


def _decision(rows, kind):
    found = [r for r in rows if r.get("kind") == kind]
    return found[0] if found else None


def _two_held(tries):
    return prereg_tool.two_held(tries)


FIT_STEPPED = prereg_tool.FIT_STEPPED


def next_action(rows):
    """The next calibration action from the ledger rows (cal.py). Attempt rows carry phase, mode, try, held, kind
    (held, memory, pids, rate, host, void1a, unclassified), killed, limits; csw rows are whole calibration sweeps
    (halvings, held_sessions, lower_bound, beyond, stop_kind). Returns {"action": "run", ...}, {"action":
    "decision", "kind": ..., ...} (append it, ask again), {"action": "done"} or {"action": "escalate", "reason"}."""
    lab = {"gateway_mem_limit_mib": prereg_tool.LAB_MIB, "control_api_mem_limit_mib": prereg_tool.LAB_MIB}
    cap = DESIGN["calibration"]["max_attempts_per_mode_step"]
    # p128: one attempt per mode at the lab's pids_limit (host interference runs again)
    if not _decision(rows, "p128-decision"):
        tries = _attempts(rows, "p128")
        for mode in MODES:
            mine = [r for r in tries if r["mode"] == mode]
            if not mine or (mine[-1]["kind"] == "host" and len(mine) < cap):
                return dict(action="run", phase="p128", mode=mode, attempt=len(mine) + 1, sessions=100,
                            pids_limit=prereg_tool.LAB_PIDS, label=f"p5-7-cal-p128-{mode}-t{len(mine) + 1}", **lab)
            if mine[-1]["kind"] == "void1a":
                return {"action": "escalate", "reason": f"{mine[-1]['label']}: item 1a expectation not met at the "
                                                        "lab's pids_limit (the cgroup namespace or C is wrong)"}
        platform = [r for r in tries if r["mode"] == "platform"][-1]
        virtual = [r for r in tries if r["mode"] == "virtual"][-1]
        return {"action": "decision", "kind": "p128-decision", "binds": platform["kind"] == "pids",
                "platform_kind": platform["kind"], "virtual_kind": virtual["kind"],
                "labels": [virtual["label"], platform["label"]]}
    # c100: both modes hold 100 sessions with the override, at the lab's memory limits or at the limits the memory
    # step found (P5-7 AM2.1); the rule is make-prereg's c100_outcome, so prereg.json's recomputation is the same
    if not _decision(rows, "c100-held"):
        out = prereg_tool.c100_outcome(_attempts(rows, "c100"), cap)
        if out["action"] == "escalate":
            return out
        if out["action"] == "run":
            mode, n, step = out["mode"], out["attempt"], out["step"]
            return dict(action="run", phase="c100", mode=mode, attempt=n, step=step, sessions=100,
                        pids_limit=prereg_tool.PIDS_LIMIT, label=prereg_tool.c100_label(mode, step, n),
                        **out["limits"])
        held = out["held"]
        pools = {}
        for prefix in prereg_tool.THREAD_PREFIXES:
            pools[prefix] = {}
            for m in MODES:
                seen = {((r.get("threads") or {}).get(g) or {}).get(prefix) for r in held[m] for g in GATEWAYS}
                pools[prefix][m] = seen.pop() if len(seen) == 1 else sorted(seen, key=str)
        return {"action": "decision", "kind": "c100-held", "pids_limit": prereg_tool.PIDS_LIMIT, "pools": pools,
                "labels": [r["label"] for m in MODES for r in held[m]], "step": out["step"], **out["limits"]}
    # csw: calibration sweeps, virtual then platform, each mode twice at one rate per session
    if not _decision(rows, "csw-held"):
        # P5-7 AM3.5: the calibration sweeps window s2 ran under the design before AM3 stay in the ledger and the
        # denominator but do not enter AM1.9 or AM1.10; their labels are still taken, so the try numbers go on
        everything = _attempts(rows, "csw")
        superseded = set(prereg_tool.SUPERSEDED_SWEEPS)
        sweeps = [r for r in everything if r.get("label_prefix") not in superseded]
        halvings = max([r["halvings"] for r in sweeps], default=0)
        at = [r for r in sweeps if r["halvings"] == halvings]
        # P5-7 AM3.1, AM2.1: a service outside the four Java services killed on the memory limit at a level up to
        # the stop is not a break of the measured system (cal.py run_sweep's outside)
        for row in sweeps:
            if row.get("outside"):
                label, services = sorted(row["outside"].items())[0]
                return {"action": "escalate", "reason": f"{label}: {', '.join(services)} killed on the memory limit, "
                                                        "a service outside the four Java services (P5-7 AM3.1, "
                                                        "AM2.1)"}
        # a row's beyond lists only the levels whose beyond counts (cal.py run_sweep, P5-7 AM3.1, AM3.2)
        if any(r.get("beyond") for r in at):
            if halvings + 1 > prereg_tool.RATE_HALVINGS_MAX:
                return {"action": "escalate", "reason": "the load generator is beyond its limits after "
                                                        f"{halvings} halvings (it saturates before either mode breaks)"}
            halvings += 1
            at = []
        for row in at:
            if row.get("stop_kind") not in (None, "thread-model", "host", "jvm-records"):
                return {"action": "escalate", "reason": f"{row['label_prefix']}: calibration sweep stopped by "
                                                        f"{row['stop_kind']}: {row.get('cause')}"}
        for m in MODES:
            failed_reads = [r for r in at if r["mode"] == m and r.get("stop_kind") == "jvm-records"]
            if len(failed_reads) > prereg_tool.JVM_RECORDS_REPEATS:
                return {"action": "escalate", "reason": f"csw h{halvings}: {m} stopped on a failed JVM recording "
                                                        f"read {len(failed_reads)} times (P5-7 AM3.3: at most "
                                                        f"{prereg_tool.JVM_RECORDS_REPEATS} runs again)"}
        good = {m: [r for r in at if r["mode"] == m and r.get("stop_kind") not in ("host", "jvm-records")]
                for m in MODES}
        for m in MODES:
            if len([r for r in at if r["mode"] == m]) > cap:
                return {"action": "escalate", "reason": f"csw h{halvings}: {m} ran more than {cap} sweeps"}
        order = [m for _ in range(2) for m in MODES]
        done = {m: 0 for m in MODES}
        for mode in order:
            if done[mode] < len(good[mode]):
                done[mode] += 1
                continue
            # the first try number whose label no ledger row and no superseded sweep has taken (a superseded
            # sweep's label is never used again, even when its row is missing)
            taken = {r.get("label_prefix") for r in everything} | superseded
            n = 1
            while f"p5-7-cal-csw-{mode}-h{halvings}-t{n}-" in taken:
                n += 1
            rate = prereg_tool.RATE_PER_SESSION / (2 ** halvings)
            return dict(action="run", phase="csw", mode=mode, halvings=halvings, attempt=n,
                        rate_per_session=rate, pids_limit=prereg_tool.PIDS_LIMIT,
                        label_prefix=f"p5-7-cal-csw-{mode}-h{halvings}-t{n}-",
                        **prereg_tool.row_limits(_decision(rows, "c100-held")))
        used = good["virtual"][:2] + good["platform"][:2]
        held_values = {m: [r.get("held_sessions") for r in good[m][:2]] for m in MODES}
        values = [v for vs in held_values.values() for v in vs]
        top = None if any(v is None for v in values) else min(values)
        if all(r.get("lower_bound") for r in used) and any(r.get("top_beyond") for r in used):
            return {"action": "escalate", "reason": "both modes exhausted the schedule with the load generator "
                                                    "beyond its limits at the top level"}
        return {"action": "decision", "kind": "csw-held", "halvings": halvings,
                "rate_per_session": prereg_tool.RATE_PER_SESSION / (2 ** halvings), "held": held_values, "top": top,
                "lower_bound": {m: [bool(r.get("lower_bound")) for r in good[m][:2]] for m in MODES},
                "stack_labels": [r["labels"][0] for r in used if r.get("labels")]}
    # fit: idle holds at the largest fit count that fits, both modes, two consecutive holds at one limit; the rule is
    # make-prereg's fit_outcome (P5-7 AM4), so prereg.json's recomputation is the same; window s3's fit attempts
    # from step 1 on count at the step whose limits they ran at (AM4.2) and their labels stay taken
    if not _decision(rows, "fit-held"):
        out = prereg_tool.fit_outcome(_attempts(rows, "fit"), _decision(rows, "csw-held").get("top"), cap)
        if out["action"] == "escalate":
            return out
        if out["action"] == "run":
            return _fit_run(out["count"], out["step"], out["limits"], out["attempt"], out["mode"])
        return {"action": "decision", "kind": "fit-held", "count_held": out["count"],
                "pids_limit": prereg_tool.PIDS_LIMIT, "left_out": out["left_out"], "labels": out["labels"],
                **out["limits"]}
    return {"action": "done"}


def _fit_run(count, step, limits, attempt, mode):
    return dict(action="run", phase="fit", mode=mode, count=count, step=step, attempt=attempt, sessions=count,
                pids_limit=prereg_tool.PIDS_LIMIT, label=prereg_tool.fit_label(mode, count, step, attempt),
                **limits)


# --- counted runs: failures, sweep sides, pair status, repeat plan ------------------------------------------------

def fit_problems(directory, run, cell, letter):
    """Why a counted fit run failed ([] when valid): runner verdict, the hold's sessions, reconnects, service events
    or restarts, I4 (mode, override, item 1a). Timeouts and errors do not apply to a hold."""
    directory = pathlib.Path(directory)
    out = []
    if run.get("void") and "item 1a" in str(run.get("void_reason")):
        return [f"void: {run.get('void_reason')}"]
    if run.get("verdict") != "passed" or run.get("exit_code") != 0:
        failure = run.get("failure") or {}
        out.append(f"runner {run.get('verdict')} exit {run.get('exit_code')}: {failure.get('step', '')}".strip())
    sessions = cell["parameters"]["sessions"]
    if sessions:
        summary = common.loadgen_summary(directory) or {}
        if summary.get("void") or summary.get("failure"):
            out.append(f"loadgen: {summary.get('void_reason') or summary.get('failure')}")
        if int((summary.get("start_checks") or {}).get("sessions") or 0) != sessions:
            out.append(f"sessions {(summary.get('start_checks') or {}).get('sessions')} not {sessions}")
        if int((summary.get("counts") or {}).get("reconnects") or 0):
            out.append(f"{summary['counts']['reconnects']} reconnects")
    if (directory / "services" / "events.jsonl").is_file() and common.service_events(directory):
        out.append("service events: " + ", ".join(sorted({f"{e.get('service')} {e.get('action')}"
                                                          for e in common.service_events(directory)})))
    restarted = sorted(s for s, row in common.service_state(directory).items()
                       if isinstance(row, dict) and int(row.get("restart_count") or 0) > 0)
    if restarted:
        out.append("restarted: " + ", ".join(restarted))
    out += mode_problems(run, cell, letter)
    out += jvm_check_problems(run, cell, letter)
    return out


def side_sets(levels):
    """The label sets sweep_status takes from a side's levels (each with run and directory), read under P5-7 AM3:
    (read_sweep's result, beyond, setup_failed, void_1a, jvm_records, outside)."""
    read = read_sweep(levels)
    setup_failed, void_1a = set(), set()
    for row in levels:
        run, directory = row.get("run") or {}, pathlib.Path(row["directory"])
        if run.get("void") and "item 1a" in str(run.get("void_reason")):
            void_1a.add(row["label"])
        if not run:
            setup_failed.add(row["label"])
        elif not killed_at_limit(directory, run) and (
                (run.get("failure") or {}).get("step") == "setup" or common.signatures.find_signature(directory)):
            setup_failed.add(row["label"])
    jvm_records = {read["stop"]["label"]} if read["jvm_records"] else set()
    return read, set(read["beyond"]), setup_failed, void_1a, jvm_records, set(read["outside"])


def sweep_side(perf, prefix):
    """One counted sweep side from build/perf (or runs/): the runner's decision, the levels read under P5-7 AM3
    (read_sweep), the span, and the label sets sweep_status needs. None when the side has not run."""
    perf = pathlib.Path(perf)
    decision_path = perf / f"{prefix}sweep.json"
    if not decision_path.is_file():
        return None
    decision = json.loads(decision_path.read_text())
    levels = []
    starts, ends = [], []
    for row in decision["levels"]:
        directory = perf / row["label"]
        run = json.loads((directory / "run.json").read_text()) if (directory / "run.json").is_file() else {}
        levels.append(dict(row, run=run, directory=str(directory)))
        if run.get("start"):
            starts.append(run["start"])
        if run.get("end"):
            ends.append(run["end"])
    read, beyond, setup_failed, void_1a, jvm_records, outside = side_sets(levels)
    return {"decision": decision, "levels": read["levels"], "read": read, "start": min(starts) if starts else None,
            "end": max(ends) if ends else None, "beyond": beyond, "setup_failed": setup_failed, "void_1a": void_1a,
            "jvm_records": jvm_records, "outside": outside}


def pairs_without_result(decisions, voided):
    """P5-7 AM3.3, AM1.8: a counted sweep pair's result comes from a try that is not voided and whose two sides are
    valid. decisions {(cell, pair, try, side): {status: [status, cause], ...}}, voided {"<cell>/p<k>/t<r>"}. Returns
    an I2 problem for every pair with no such try (every try failed, escalated or voided): its last try's values are
    never read as a result."""
    out = []
    for cell_name, pair in sorted({(key[0], key[1]) for key in decisions}):
        tries = sorted({key[2] for key in decisions if key[:2] == (cell_name, pair)})
        states = {attempt: {side: ((decisions.get((cell_name, pair, attempt, side)) or {}).get("status")
                                   or ["missing", "no decision"]) for side in ("A", "B")} for attempt in tries}
        if any(f"{cell_name}/p{pair}/t{attempt}" not in voided
               and all(state[0] == "valid" for state in states[attempt].values()) for attempt in tries):
            continue
        last = tries[-1]
        why = "; ".join(f"{side} {state[0]}" + (f" ({state[1]})" if state[1] else "")
                        for side, state in sorted(states[last].items()))
        out.append(f"I2: {cell_name} pair {pair} has no try whose two sides are valid (tries {tries}; t{last}: {why})")
    return out


def sweep_pair_status(sides, voided):
    """(status, cause) of one sweep pair try from its two sides {A: side, B: side} (sweep_side) and whether the
    pair's span is in a quiet-window void group: valid, void, failed, escalate or incomplete."""
    if any(side is None for side in sides.values()):
        return "incomplete", "a side has no sweep decision"
    if voided:
        return "void", "quiet-window void group in the pair's span"
    worst = ("valid", None)
    for letter, side in sorted(sides.items()):
        status, cause = sweep_status(side["levels"], set(), side["beyond"], side["setup_failed"], side["void_1a"],
                                     side.get("jvm_records") or set(), side.get("outside") or set())
        if status == "escalate":
            return status, f"{letter}: {cause}"
        if status != "valid" and worst[0] == "valid":
            worst = (status, f"{letter}: {cause}")
    return worst


def pair_groups(prereg, perf, am5=False):
    """[(cell, k, try, status, cause, kind)] for every counted pair try, fit and sweep, before quiet voiding; and the
    quiet groups ({name, start, end}). AM5: the evidence directory keeps window s4's superseded preregistration
    (make-prereg's am5_active), so the tries its void sweep sides took are skipped (P5-7 AM5.4)."""
    perf = pathlib.Path(perf)
    rows, groups = [], []
    for cell, body in prereg["cells"].items():
        prefix = prereg["label_prefixes"][cell]
        # a fit cell carries the runner's pair schedule; a sweep cell's pair count is the design's
        for k in range(body["parameters"].get("pairs") or (prereg.get("design") or {}).get("pairs") or 0):
            # at most 1 + max_repeats_per_pair tries count; a sweep try whose labels window s4's void sides took is
            # no try of the pair and its number is skipped (P5-7 AM5.4)
            attempt, counted = 0, 0
            while counted < 1 + DESIGN["repeat"]["max_repeats_per_pair"]:
                attempt += 1
                name = f"{cell}/p{k}/t{attempt}"
                if am5 and body["parameters"]["mode"] != "idle" and prereg_tool.am5_void_try(prefix, k, attempt):
                    continue
                counted += 1
                if body["parameters"]["mode"] == "idle":
                    infix = "" if attempt == 1 else f"t{attempt}-"
                    halves = {x: perf / f"{prefix}{infix}p{k}-{x.lower()}" for x in ("A", "B")}
                    if not any(d.exists() for d in halves.values()):
                        break
                    runs = {x: json.loads((d / "run.json").read_text()) for x, d in halves.items()
                            if (d / "run.json").is_file()}
                    if set(runs) != {"A", "B"} or any("end" not in r for r in runs.values()):
                        rows.append((cell, k, attempt, "incomplete", "a half has no finished run.json", "fit"))
                        continue
                    first, second = (("A", "B") if pair_first(k) == "A" else ("B", "A"))
                    groups.append({"name": name, "start": runs[first]["start"], "end": runs[second]["end"]})
                    causes = [f"{halves[x].name}: {'; '.join(p)}" for x in ("A", "B")
                              if (p := fit_problems(halves[x], runs[x], body, x))]
                    rows.append((cell, k, attempt, "failed" if causes else "valid", "; ".join(causes), "fit"))
                else:
                    sides = {x: sweep_side(perf, sweep_prefix(prefix, k, x, attempt)) for x in ("A", "B")}
                    if all(side is None for side in sides.values()):
                        break
                    if all(side is not None and side["start"] and side["end"] for side in sides.values()):
                        first, second = (("A", "B") if pair_first(k) == "A" else ("B", "A"))
                        groups.append({"name": name, "start": sides[first]["start"], "end": sides[second]["end"]})
                    rows.append((cell, k, attempt, None, sides, "sweep"))
    return rows, groups


def repeat_plan(prereg, perf, quiet_rows, am5=False):
    """(statuses, plan, escalate): statuses [(cell, k, try, status, cause)]; plan [(cell, prefix, k, next try)];
    escalate [reason] (design repeat: a fourth failure or void, the load generator beyond its limits, an incomplete
    try)."""
    rows, groups = pair_groups(prereg, perf, am5)
    voided = set(common.quiet.voided_groups(quiet_rows, groups))
    statuses = []
    for cell, k, attempt, status, payload, kind in rows:
        name = f"{cell}/p{k}/t{attempt}"
        if kind == "sweep":
            status, cause = sweep_pair_status(payload, name in voided)
        else:
            cause = payload
            if status == "valid" and name in voided:
                status, cause = "void", "quiet-window void group"
        statuses.append((cell, k, attempt, status, cause))
    plan, escalate = [], []
    by_pair = {}
    for cell, k, attempt, status, cause in statuses:
        by_pair.setdefault((cell, k), []).append((attempt, status, cause))
    for (cell, k), tries in sorted(by_pair.items()):
        if any(status == "valid" for _a, status, _c in tries):
            continue
        attempt, status, cause = tries[-1]
        # the tries counted (a void side of window s4 is none, P5-7 AM5.4); the next try number follows the last
        if status in ("escalate", "incomplete"):
            escalate.append(f"{cell} p{k} t{attempt}: {cause}")
        elif len(tries) >= 1 + DESIGN["repeat"]["max_repeats_per_pair"]:
            escalate.append(f"{cell} p{k}: no valid try in {len(tries)}")
        else:
            plan.append((cell, prereg["label_prefixes"][cell], k, attempt + 1))
    return statuses, plan, escalate


# --- rendering ----------------------------------------------------------------------------------------------------

def rnd(value, digits=1):
    return "–" if value is None else (f"{value:.{digits}f}" if isinstance(value, float) else str(value))


def render_held(held, aa_label="aa-sweep"):
    lines = ["<!-- p5-7:held begin -->",
             f"Sessions held before the ack p99 crosses {prereg_tool.THRESHOLD_US // 1000} ms (schedule "
             f"{', '.join(str(n) for n in prereg_tool.SCHEDULE)}); median of five pairs, per-pair values in "
             f"brackets; noise = the largest per-pair difference of {aa_label}; B − A is a difference only when its "
             "magnitude is strictly greater.", "",
             "| mode | median | per pair | lower bound |", "|---|---|---|---|"]
    for side, mode in (("A", DESIGN["A"]), ("B", DESIGN["B"])):
        row = held[side]
        lines.append(f"| {mode} | {rnd(row['median'])} | {', '.join(rnd(v) for v in row['values'])} | "
                     f"{'yes' if row['lower_bound'] else 'no'} |")
    lines += ["", f"B − A = {rnd(held['B_minus_A'])}; noise {rnd(held['noise'])}; {held['verdict']}.",
              "<!-- p5-7:held end -->"]
    return "\n".join(lines)


def render_fit(fit, block="fit"):
    lines = [f"<!-- p5-7:{block} begin -->",
             f"Memory per session ({fit['target']}), least squares per pair; median and range over the pairs; noise "
             "= the larger range (as P4-5).", "",
             "| statistic | virtual median (range) | platform median (range) | B − A | noise | verdict |",
             "|---|---|---|---|---|---|"]
    for key, unit in (("slope", "KiB per session"), ("intercept", "MiB")):
        scale = 1024 if key == "slope" else MIB
        a, b, d = fit["A"][key], fit["B"][key], fit[key]

        def s(v):
            return None if v is None else round(v / scale, 2)
        lines.append(f"| {key} ({unit}) | {rnd(s(a['median']), 2)} ({rnd(s(a['range']), 2)}) | "
                     f"{rnd(s(b['median']), 2)} ({rnd(s(b['range']), 2)}) | {rnd(s(d['B_minus_A']), 2)} | "
                     f"{rnd(s(d['noise']), 2)} | {d['verdict']} |")
    lines.append(f"<!-- p5-7:{block} end -->")
    return "\n".join(lines)



# --- evidence directory -------------------------------------------------------------------------------------------

class Problems(list):
    def need(self, ok, text):
        if not ok:
            self.append(text)
        return bool(ok)


def phase_doc():
    """The phase doc whose result blocks --render replaces. P57_DOC names another file."""
    named = os.environ.get("P57_DOC")
    if named:
        return pathlib.Path(named)
    return ROOT / "docs" / "java-port" / "phase5" / "P5-7.md"


def expected_overrides(cell, letter):
    """The cell's overrides with that variant's value on every service."""
    overrides = json.loads(json.dumps(cell["overrides"]))
    value = cell["variants"][letter]
    appended = overrides.setdefault("java_opts_append", {})
    for service in SERVICES:
        appended[service] = value if isinstance(value, str) else value[service]
    return overrides


def published_dirs(evidence):
    out = {}
    for area in ("calibration", "runs", "superseded"):
        base = evidence / area
        if base.is_dir():
            for directory in sorted(path for path in base.iterdir() if path.is_dir()):
                out[directory.name] = (area, directory)
    return out


def record_names(evidence):
    base = evidence / "window" / "records"
    if not base.is_dir():
        return {}
    return {path.stem: path for path in sorted(base.glob("*.json"))}


def _jvmrec():
    name = "p57_jvmrec_check"
    if name not in sys.modules:
        _load_path(name, ROOT / "java" / "perf" / "jvmrec.py")
    return sys.modules[name]


def derived_parts(path):
    """(wrapper, document) of a derived JFR print. The document is what parse_jfr reads."""
    outer = json.loads(common.gunzip_one(path))
    if isinstance(outer.get("document"), dict):
        inner = outer["document"]
    elif isinstance(outer.get("print"), dict):
        inner = outer["print"]
    else:
        inner = outer
    return outer, inner


def jfr_peak(document):
    summary = _jvmrec().parse_jfr(document)
    return (summary.get("threads") or {}).get("peak")


def decision_view(doc):
    """The sweep-decision fields the recomputation must match. Labels are the runner's, not the rule's."""
    levels = []
    for row in doc.get("levels") or []:
        levels.append({key: row.get(key) for key in (
            "index", "sessions", "exit_code", "holds", "reasons", "p99_us", "count", "timeouts",
            "receipt_less_failures", "errors")})
    stopped = doc.get("stopped")
    stop = None if not isinstance(stopped, dict) else {
        "sessions": stopped.get("sessions"), "reasons": stopped.get("reasons")}
    return {"schedule": doc.get("schedule"), "threshold_us": doc.get("threshold_us"), "metric": doc.get("metric"),
            "held_sessions": doc.get("held_sessions"), "stop_reason": doc.get("stop_reason"),
            "lower_bound": doc.get("lower_bound"), "levels": levels, "stopped": stop}


def residuals_of(fit):
    out = {}
    pairs = (fit or {}).get("per_pair") or {}
    for pair, sides in sorted(pairs.items(), key=lambda item: str(item[0])):
        out[str(pair)] = {side: (sides.get(side) or {}).get("residuals") for side in ("A", "B")}
    return out


def json_ready(doc):
    return json.loads(json.dumps(doc))


def design_match_problems(design):
    """The published design against the design the tree computes. A reduced design (it carries a fixture note)
    may differ only in pairs, the fit counts and that note."""
    computed = prereg_tool.design_for(prereg_tool.thread_source(ROOT))
    got = ((design.get("sweep") or {}).get("thread_counts") or {}).get("source")
    want = computed["sweep"]["thread_counts"]["source"]
    if got != want:
        return [f"I1: design thread-count source {got} is not the tree's {want}"]
    if "fixture" not in design:
        if design != computed:
            return ["I1: design.json differs from the design the tree computes"]
        return []
    left, right = json.loads(json.dumps(design)), json.loads(json.dumps(computed))
    left.pop("fixture", None)
    left.pop("pairs", None)
    right.pop("pairs", None)
    for side in (left, right):
        if isinstance(side.get("fit"), dict):
            side["fit"].pop("counts", None)
    if left != right:
        return ["I1: design.json differs from the design the tree computes"]
    return []


def render_pids(prereg):
    pids = prereg.get("pids") or {}
    lines = ["<!-- p5-7:pids begin -->",
             f"pids_limit {pids.get('limit')}: C = {pids.get('c')}, A = {pids.get('a')} per gateway. "
             f"Lab pids bind streams: {pids.get('lab_binds')}.",
             "<!-- p5-7:pids end -->"]
    return "\n".join(lines)


def render_pools(prereg):
    pools = prereg.get("pools_in_effect") or {}
    lines = ["<!-- p5-7:pools begin -->",
             "Pool sizes in effect at the 100-session calibration hold.", "",
             "| prefix | virtual | platform |", "|---|---|---|"]
    for name, row in sorted(pools.items()):
        if isinstance(row, dict):
            lines.append(f"| {name} | {row.get('virtual')} | {row.get('platform')} |")
    lines.append("<!-- p5-7:pools end -->")
    return "\n".join(lines)


def memory_peaks_mib(directory):
    """The largest memory.peak of each gateway over an attempt's cgroup samples, MiB to one decimal (P5-7 AM2.3:
    the 256 MiB attempts are a result); None for a gateway without a sample."""
    rows = common.cgroup_rows(directory)
    out = {}
    for gateway in GATEWAYS:
        peaks = [r["memory_peak"] for r in rows.get(gateway) or [] if r.get("memory_peak") is not None]
        out[gateway] = round(max(peaks) / MIB, 1) if peaks else None
    return out


def service_peaks_mib(directory):
    """The largest memory.peak of each of the four Java services over an attempt's cgroup samples, MiB to one decimal;
    None for a service without a sample (P5-7 AM3.3: a failed JVM recording read is listed with them)."""
    try:
        rows = common.cgroup_rows(pathlib.Path(directory))
    except (OSError, ValueError, KeyError, EOFError):
        rows = {}
    out = {}
    for service in SERVICES:
        peaks = [r["memory_peak"] for r in rows.get(service) or [] if r.get("memory_peak") is not None]
        out[service] = round(max(peaks) / MIB, 1) if peaks else None
    return out


def render_calibration(rows, dirs=None):
    """The calibration ledger as a table; an attempt published under calibration/ with cgroup samples also shows its
    gateways' largest memory.peak."""
    dirs = dirs or {}
    lines = ["<!-- p5-7:calibration begin -->",
             "| kind | labels | pids_limit | rate per session | memory MiB | gateway memory.peak MiB (a / b) |",
             "|---|---|---|---|---|---|"]
    for row in rows:
        labels = row.get("label") or ", ".join(row.get("labels") or row.get("stack_labels") or [])
        area, directory = dirs.get(row.get("label") or "", (None, None))
        peak = ""
        if area == "calibration" and (directory / "samplers" / "cgroup.csv.gz").is_file():
            peak = " / ".join("–" if v is None else f"{v:.1f}" for v in memory_peaks_mib(directory).values())
        kind = row.get("kind") or row.get("phase")
        if row.get("phase") == "csw" and row.get("label_prefix") in prereg_tool.SUPERSEDED_SWEEPS:
            kind = f"{kind} (not counted: P5-7 AM3.5)"
        if row.get("phase") == "fit" and row.get("label") in prereg_tool.S3_FIT_LABELS:
            kind = f"{kind} (counts in the fit search at its limits: P5-7 AM4.2)"
        lines.append(f"| {kind} | {labels} | {row.get('pids_limit', '')} | "
                     f"{row.get('rate_per_session', '')} | {row.get('gateway_mem_limit_mib', '')} | {peak} |")
    lines.append("<!-- p5-7:calibration end -->")
    return "\n".join(lines)


def limits_text(limits):
    limits = limits or {}
    return " / ".join(str(limits.get(key, "–")) for key in prereg_tool.LIMIT_KEYS)


def render_breaks(rows):
    lines = ["<!-- p5-7:breaks begin -->",
             "Why each counted sweep stopped. Causes, when a level did not hold, are memory, pids, cpu, errors, "
             "latency; a memory cause names the services killed at their limit (P5-7 AM3.6). Limits are MiB "
             "(gateways / control-api / dispatcher).", "",
             "| cell | pair | side | held | stop | causes | limits |", "|---|---|---|---|---|---|---|"]
    for row in rows:
        causes = "; ".join(f"{item['cause']}: {item['evidence']}" for item in row.get("causes") or []) or "–"
        lines.append(f"| {row['cell']} | {row['pair']} | {row['side']} | {rnd(row.get('held'))} | "
                     f"{row.get('stop_reason')} | {causes} | {limits_text(row.get('limits_mib'))} |")
    lines.append("<!-- p5-7:breaks end -->")
    return "\n".join(lines)


def render_csw(rows):
    """P5-7 AM3.5, AM3.6: every calibration sweep, which service broke it at which limit, and its noted levels."""
    lines = ["<!-- p5-7:csw begin -->",
             "Calibration sweeps. Counted: whether the sweep enters the rate decision (P5-7 AM3.5 leaves out window "
             "s2's six). Held and stop are the levels read under P5-7 AM3; the ledger column is what the ledger "
             "records (the rule in force when the sweep ran). Limits are MiB (gateways / control-api / dispatcher).",
             "",
             "| sweep | rate per session | counted | held (ledger) | held | stop | kind | killed at the limit | "
             "limits | noted levels |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for row in rows:
        noted = "; ".join(f"{label}: {' '.join(notes)}" for label, notes in (row.get("noted") or {}).items()) or "–"
        if row.get("missing"):
            noted = f"levels not published: {', '.join(row['missing'])}"
        lines.append(f"| {row['label_prefix']} | {row.get('rate_per_session')} | "
                     f"{'yes' if row['counted'] else 'no (AM3.5)'} | {rnd(row.get('ledger_held'))} | "
                     f"{rnd(row.get('held'))} | {row.get('stop_label') or '–'} | {row.get('stop_kind') or '–'} | "
                     f"{', '.join(row.get('killed') or []) or '–'} | {limits_text(row.get('limits_mib'))} | {noted} |")
    lines.append("<!-- p5-7:csw end -->")
    return "\n".join(lines)


def render_noted(rows):
    """P5-7 AM3.2-AM3.4: every counted sweep level read differently from the runner's level rule or the load
    generator's verdict alone."""
    lines = ["<!-- p5-7:noted begin -->",
             "Counted sweep levels P5-7 AM3 reads apart: beyond in the warm-up only (with the warm-up sample count "
             "and p99.9), beyond beside a break on a Java service's memory limit or a stream refusal, a memory kill "
             "at a level the runner held, a service outside the four Java services killed on the memory limit "
             "(an Escalate), levels run after the stopping level, a failed JVM recording read (with each Java "
             "service's memory.peak).", "",
             "| cell | pair | try | side | level | note |", "|---|---|---|---|---|---|"]
    for row in rows:
        lines.append(f"| {row['cell']} | {row['pair']} | {row['try']} | {row['side']} | {row['label']} | "
                     f"{' '.join(row['notes'])} |")
    if not rows:
        lines.append("| – | – | – | – | – | none |")
    lines.append("<!-- p5-7:noted end -->")
    return "\n".join(lines)


STATUS_CATEGORY = {
    "valid": "valid", "held": "valid",
    "void": "void", "void1a": "void", "host": "void",
    "failed": "failed", "memory": "failed", "pids": "failed", "rate": "failed",
    "thread-model": "failed", "jvm-records": "failed", "superseded": "superseded",
    "after-break": "other", "unclassified": "other", "record": "other", "calibration": "other",
}


def finite_fields(doc):
    """Replace a non-finite output only after the frozen decisions; name its field on the containing row."""
    def visit(value, path, reasons):
        if isinstance(value, float) and not math.isfinite(value):
            reasons.append(f"{path} is non-finite")
            return None
        if isinstance(value, list):
            for index, item in enumerate(value):
                value[index] = visit(item, f"{path}[{index}]", reasons)
            return value
        if isinstance(value, dict):
            finite_fields(value)
        return value

    reasons = []
    for key, value in list(doc.items()):
        doc[key] = visit(value, key, reasons)
    if reasons:
        doc["reason"] = "; ".join(filter(None, [doc.get("reason"), *reasons]))


def cpu_cell(directory, pair, side, level):
    reason = None
    try:
        value = cpu_per_1000(directory)
        if value is None:
            reason = "no acknowledged command in the steady window"
        elif not math.isfinite(value):
            value, reason = None, "gateway CPU per 1,000 acknowledgements is non-finite"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # Use a portable path in the public explanation.
        value, reason = None, str(exc).replace(str(directory), level["label"])
    return {"pair": pair, "side": side, "sessions": level["sessions"], "label": level["label"],
            "value": value, "reason": reason}


def level_medians(rows, fields, sweep_keys, service=None):
    """A median requires a reading from every counted sweep of that mode, including sweeps that stopped earlier."""
    readings = {(r["side"], r["sessions"], r["pair"]): r for r in rows
                if service is None or r["service"] == service}
    pairs = {side: sorted(pair for pair, letter in sweep_keys if letter == side) for side in ("A", "B")}
    out = []
    for sessions in sorted({r["sessions"] for r in rows}):
        for side, expected in pairs.items():
            row = {"side": side, "sessions": sessions}
            for field in fields:
                values = [readings.get((side, sessions, pair), {}).get(field) for pair in expected]
                row[field] = median(values) if values and None not in values else None
            out.append(row)
    return out


def block(name, lines):
    return "\n".join([f"<!-- p5-7:{name} begin -->", *lines, f"<!-- p5-7:{name} end -->"])


def render_cpu(cpu):
    lines = [cpu["unit"] + ". Medians require a value from every sweep of the mode at that level.", "",
             "| mode | sessions | median |", "|---|---:|---:|"]
    for row in cpu["medians"]:
        lines.append(f"| {DESIGN[row['side']]} | {row['sessions']} | {rnd(row['value'], 3)} |")
    for row in cpu["cells"]:
        if row["value"] is None:
            lines.append(f"- {row['label']}: {row['reason']}")
    return block("cpu", lines)


def render_jfr(rows):
    fields = ["jfr_max_active", "jfr_started"]
    keys = {(r["pair"], r["side"]) for r in rows}
    lines = ["JFR medians over all counted sweeps of each mode at each level. A dash marks an incomplete series.", "",
             "| service | mode | sessions | largest active count | thread starts |", "|---|---|---:|---:|---:|"]
    for service in SERVICES:
        for r in level_medians(rows, fields, keys, service):
            lines.append(f"| {service} | {DESIGN[r['side']]} | {r['sessions']} | {rnd(r[fields[0]], 1)} | "
                         f"{rnd(r[fields[1]], 1)} |")
    return block("threads-jfr", lines)


def render_fit_holds(rows, segment):
    early = {"p5-7-cal-fit-virtual-n2500-s0-t1", *prereg_tool.S3_FIT_LABELS}
    lines = ["| attempt | gateways / control-api MiB | outcome | services killed |",
             "|---|---:|---|---|"]
    for row in rows:
        if row.get("phase") == "fit" and row.get("label") and ((row["label"] in early) == (segment == "s3")):
            lines.append(f"| {row['label']} | {row.get('gateway_mem_limit_mib')} / "
                         f"{row.get('control_api_mem_limit_mib')} | {row.get('kind')} | "
                         f"{', '.join(row.get('killed') or []) or '–'} |")
        if row.get("kind") == "fit-held" and segment == "s4":
            lines += ["", f"Fit limit at {row.get('count_held')} sessions: gateways {row.get('gateway_mem_limit_mib')} "
                      f"MiB each, control-api {row.get('control_api_mem_limit_mib')} MiB."]
    return block("fit-cal-" + segment, lines)


def render_limits(report):
    lines = [f"Instrument checks read: {report['levels_read']}. Missing or unreadable: {report['unreadable']}. "
             f"Beyond the instrument: {report['with_beyond']}, including {report['warmup_only']} warm-up only.", "",
             "| area | level | sessions | warm-up only | instrument reasons |", "|---|---|---:|---|---|"]
    for row in report["levels"]:
        reasons = "; ".join(row["beyond"]).replace("|", "\\|")
        lines.append(f"| {row['area']} | {row['label']} | {row['sessions']} | "
                     f"{'yes' if row['warmup_only'] else 'no'} | {reasons} |")
    return block("loadgen-limits", lines)


def render_window(report):
    lines = ["| segment | start UTC | end UTC | quiet samples | hits | host before start |",
             "|---|---|---|---:|---:|---|"]
    for seg in report["segments"]:
        name = seg["name"]
        quiet = report["quiet"][name]
        host = report["host_yield"][name]
        state = "yielded" if host["yielded"] else (report["background_load"][name] or "no yield recorded")
        lines.append(f"| {name} | {seg['start_utc']} | {seg['end_utc'] or '–'} | {quiet['samples']} | "
                     f"{quiet['hits']} | {state} |")
    lines += ["", "Groups voided by the quiet monitor: " + (", ".join(report["voided_groups"]) or "none") + "."]
    return block("window", lines)


def cause_text(value, fallback):
    if not value:
        return fallback
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)


AM5_VOID_CAUSE = ("refused at setup in window s4 (parameters differs) before any service started: void, no pair's "
                  "try (P5-7 AM5.4)")


def render_readme(prereg_sha, doc, am5=False):
    held, fit, threads = doc["held"], doc["fit"], doc["threads"]
    lines = ["# P5-7 evidence: virtual threads against platform thread pools", "",
             f"prereg.json SHA-256 `{prereg_sha}`; `python3 -B check.py` recomputes every figure below.", ""]
    if "provenance" in doc:
        lines += [f"Fingerprint `{doc['provenance']['fingerprint']}`.",
                  f"Preregistered Git SHA `{doc['provenance']['git_sha']}`.", ""]
    if am5:
        void = sum(1 for attempt in doc["attempts"] if AM5_VOID_CAUSE in (attempt.get("causes") or []))
        lines += [f"Window s4 ran under the preregistration kept as `{prereg_tool.SUPERSEDED_PREREG_FILE}` (SHA-256 "
                  f"`{prereg_tool.SUPERSEDED_PREREG_SHA256}`), superseded by amendment AM5: its fit runs are kept "
                  f"(their cells are the same in both documents) and its {void} sweep sides, refused at setup before "
                  f"any service started, are void and stay in the denominator.", ""]
    lines += [f"Attempts in the denominator: {len(doc['attempts'])}.", "",
              "| label | area | status | cause |", "|---|---|---|---|"]
    for attempt in doc["attempts"]:
        cause = "; ".join(attempt["causes"]).replace("|", "\\|").replace("\n", " ")
        lines.append(f"| {attempt['label']} | {attempt['area']} | {attempt['status']} | {cause} |")
    lines += ["", "## Held sessions", "",
              f"A median {held['A']['median']}; B median {held['B']['median']}; B − A {held['B_minus_A']}; "
              f"noise {held['noise']}; {held['verdict']}.",
              "", "## Fit", "",
              f"Gateway-memory slope B − A {fit['slope']['B_minus_A']}; noise {fit['slope']['noise']}; "
              f"{fit['slope']['verdict']}. Residuals are in results.json.",
              *([f"Control-api memory slope B − A {doc['fit_control_api']['slope']['B_minus_A']}; "
                 f"noise {doc['fit_control_api']['slope']['noise']}; {doc['fit_control_api']['slope']['verdict']}."]
                if "fit_control_api" in doc else []),
              "", "## Threads", "",
              f"Under load: {threads['under_load_label']}.",
              f"After the load: {threads['after_the_load_label']}.",
              f"Comparison level: {threads['comparison'].get('level')}.",
              "", "## Conclusion", "", doc["conclusion"], ""]
    return "\n".join(lines)


def replace_blocks(text, rendered):
    out = text
    for match in re.finditer(r"(<!-- p5-7:([a-z0-9-]+) begin -->.*?<!-- p5-7:\2 end -->)", rendered, re.S):
        block, name = match.group(1), match.group(2)
        pattern = re.compile(rf"<!-- p5-7:{re.escape(name)} begin -->.*?<!-- p5-7:{re.escape(name)} end -->", re.S)
        out = pattern.sub(lambda _m, replacement=block: replacement, out)
    return out


class Evidence:
    def __init__(self, evidence):
        self.dir = pathlib.Path(evidence)
        self.problems = Problems()
        self.design = self._read(self.dir / "design.json", "I1: design.json is missing")
        self.prereg_path = self.dir / "prereg.json"
        self.prereg = self._read(self.prereg_path, "I1: prereg.json is missing")
        self.prereg_sha = common.sha256_file(self.prereg_path) if self.prereg_path.is_file() else ""
        self.events = common.read_jsonl(self.dir / "window" / "events.jsonl")
        self.superseded_path = self.dir / prereg_tool.SUPERSEDED_PREREG_FILE
        self.superseded = None
        if self.superseded_path.is_file():
            try:
                self.superseded = common.read_json(self.superseded_path)
            except json.JSONDecodeError:
                self.superseded = {}
        self.cal_rows = common.read_jsonl(self.dir / "window" / "cal-steps.jsonl")
        self.manifest = common.read_jsonl(self.dir / "window" / "manifest.jsonl")
        self.dirs = published_dirs(self.dir)
        self.records = record_names(self.dir)
        self.runs = {}
        for label, (_area, directory) in self.dirs.items():
            path = directory / "run.json"
            if path.is_file():
                self.runs[label] = common.read_json(path)
        self.rendered = ""
        self.readme = ""
        self.doc = {}

    def _read(self, path, problem):
        if not path.is_file():
            self.problems.append(problem)
            return {}
        try:
            return common.read_json(path)
        except json.JSONDecodeError as exc:
            self.problems.append(problem.replace(" is missing", f" is not JSON ({exc})"))
            return {}

    def cell_of(self, label):
        parsed = parse_counted(label)
        if not parsed:
            return None, None
        prefixes = {value: key for key, value in (self.prereg.get("label_prefixes") or {}).items()}
        return prefixes.get(parsed["prefix"]), parsed

    def am5_applies(self):
        """P5-7 AM5: window s4's preregistration is superseded once its copy is kept, prereg.json or a published run
        records it or an event names it; from then on its rules hold."""
        old = prereg_tool.SUPERSEDED_PREREG_SHA256
        return (self.superseded_path.is_file() or self.prereg_sha == old
                or any(run.get("prereg_sha256") == old for run in self.runs.values())
                or any(event.get("event") == "prereg" and event.get("value") == old for event in self.events))

    def am5_window(self):
        """(segment s4's start, its end, the superseded preregistration's event time); None for what is missing."""
        start, end = self.segments().get(prereg_tool.SUPERSEDED_PREREG_SEGMENT, (None, None))
        marks = [common.parse_utc(event["utc"]) for event in self.events if event.get("event") == "prereg"
                 and event.get("value") == prereg_tool.SUPERSEDED_PREREG_SHA256 and event.get("utc")]
        return start, end, (marks[0] if marks else None)

    def check_am5_prereg(self, prereg_events):
        """P5-7 AM5.2: the superseded preregistration kept byte-identical; the current one differs from it only in
        created_utc and the sweep cells' pairs and first; the events record the superseded one inside segment s4 and
        the current one inside a later segment, once each, in that order."""
        need, old = self.problems.need, prereg_tool.SUPERSEDED_PREREG_SHA256
        kept = prereg_tool.SUPERSEDED_PREREG_FILE
        if not need(self.superseded_path.is_file() and common.sha256_file(self.superseded_path) == old,
                    f"I1: the superseded preregistration {old[:12]} is not kept byte-identical in {kept} (P5-7 AM5.2)"):
            return
        if not need(self.prereg_sha != old, "I1: prereg.json is window s4's superseded preregistration: the next "
                                            "segment writes the new one before its first sweep (P5-7 AM5.2)"):
            return
        for text in prereg_tool.am5_prereg_difference(self.superseded or {}, self.prereg):
            self.problems.append(f"I1: prereg.json against {kept}: {text} (P5-7 AM5.2)")
        values = [event.get("value") for event in prereg_events]
        need(values == [old, self.prereg_sha],
             f"I1: window/events.jsonl does not record the superseded preregistration and then prereg.json, once each "
             f"(found {[str(value)[:12] for value in values]}) (P5-7 AM5.2)")
        segments = self.segments()
        s4_start, s4_end, _mark = self.am5_window()
        if not need(s4_start is not None and s4_end is not None, "I1: segment s4 has no start or no end (P5-7 AM5.2)"):
            return
        for event in prereg_events:
            moment = common.parse_utc(event["utc"])
            if event.get("value") == old:
                need(s4_start <= moment <= s4_end,
                     "I1: the superseded preregistration is not recorded inside segment s4 (P5-7 AM5.2)")
            elif event.get("value") == self.prereg_sha:
                need(any(s4_end < start <= moment and (end is None or moment <= end)
                         for start, end in segments.values()),
                     "I1: prereg.json is not recorded inside a segment after s4 (P5-7 AM5.2)")

    def am5_kept_fit(self, label, run, cell_name):
        """P5-7 AM5.3: whether LABEL is one of window s4's kept fit runs recording the superseded preregistration
        (then the problems with it are reported here): its run.json the one listed, its cell the same in both
        documents, run between the superseded preregistration's event and segment s4's end. The caller's other
        counted-run checks compare it with the current cell."""
        if (label not in prereg_tool.AM5_KEPT_FIT_RUNS
                or run.get("prereg_sha256") != prereg_tool.SUPERSEDED_PREREG_SHA256 or not self.am5_applies()):
            return False
        problems = []
        if prereg_tool.run_digest(run) != prereg_tool.AM5_KEPT_FIT_RUNS[label]:
            problems.append("its run.json is not the one listed")
        old_cell = ((self.superseded or {}).get("cells") or {}).get(cell_name)
        new_cell = (self.prereg.get("cells") or {}).get(cell_name)
        if not str(cell_name or "").startswith("fit-") or old_cell is None or old_cell != new_cell:
            problems.append(f"its cell {cell_name} is not the same fit cell in both preregistrations")
        s4_start, s4_end, mark = self.am5_window()
        if mark is None or s4_end is None or not run.get("start") or not run.get("end") \
                or not (mark <= common.parse_utc(run["start"]) and common.parse_utc(run["end"]) <= s4_end):
            problems.append("it did not run between the superseded preregistration's event and segment s4's end")
        for text in problems:
            self.problems.append(f"I1: {label} records the superseded preregistration and {text} (P5-7 AM5.3)")
        return True

    def check_am5_runs(self):
        """P5-7 AM5.3, AM5.4: the closed lists. Every kept fit run is published in runs/; every void sweep side is
        published in superseded/ as listed: refused at setup on 'parameters differs' under the superseded
        preregistration, past flags-check only, no summary.json, run inside segment s4."""
        need, old = self.problems.need, prereg_tool.SUPERSEDED_PREREG_SHA256
        for label in sorted(prereg_tool.AM5_KEPT_FIT_RUNS):
            need((self.dirs.get(label) or ("",))[0] == "runs",
                 f"I2: {label}, a kept fit run of window s4, is not published in runs/ (P5-7 AM5.3)")
        s4_start, s4_end, _mark = self.am5_window()
        for label, digest in sorted(prereg_tool.AM5_VOID_SWEEP_RUNS.items()):
            area, directory = self.dirs.get(label) or ("", None)
            if not need(area == "superseded",
                        f"I2: {label}, a void sweep side of window s4, is not published in superseded/ (P5-7 AM5.4)"):
                continue
            run = self.runs.get(label) or {}
            failure = run.get("failure") or {}
            checks = [
                (prereg_tool.run_digest(run) == digest, "its run.json is not the one listed"),
                (run.get("prereg_sha256") == old, "it does not record the superseded preregistration"),
                (run.get("prereg_cell") in prereg_tool.AM5_SWEEP_CELLS, "its cell is not a sweep cell"),
                (failure.get("step") == "setup" and failure.get("error") == "parameters differs",
                 "it was not refused at setup on 'parameters differs'"),
                ([step.get("step") for step in run.get("steps") or []] == ["flags-check"],
                 "it went past flags-check"),
                (not (directory / "summary.json").exists(), "it has a summary.json"),
                (s4_start is not None and s4_end is not None and bool(run.get("start")) and bool(run.get("end"))
                 and s4_start <= common.parse_utc(run["start"]) and common.parse_utc(run["end"]) <= s4_end,
                 "it did not run inside segment s4"),
            ]
            for ok, text in checks:
                need(ok, f"I2: {label} is listed as a void sweep side of window s4 but {text} (P5-7 AM5.4)")

    def check_prereg(self):
        need, prereg = self.problems.need, self.prereg
        need(prereg.get("design") == self.design, "I1: prereg.json's design differs from design.json")
        design_path = self.dir / "design.json"
        if design_path.is_file():
            need(prereg.get("design_sha256") == common.sha256_file(design_path), "I1: design_sha256 differs")
        self.problems.extend(design_match_problems(self.design))
        for text in thread_comparison_rule_problems(prereg):
            self.problems.append(f"I1: {text}")
        shared = prereg.get("shared_code") or {}
        names = sorted(((self.design.get("shared_code") or {}).get("files") or {"common.py": ""}))
        for name in names:
            staged = self.dir / name
            entry = shared.get(name)
            recorded = entry.get("sha256") if isinstance(entry, dict) else None
            if not staged.is_file():
                self.problems.append(f"I1: shared code {name} is not staged next to check.py")
            elif recorded != common.sha256_file(staged):
                self.problems.append(f"I1: shared_code {name} SHA-256 differs from the staged file")
        self.check_design_events()
        self.check_memory_limits()
        prereg_events = [event for event in self.events if event.get("event") == "prereg"]
        counted = [self.runs[label]["start"] for label, (area, _directory) in self.dirs.items()
                   if area == "runs" and self.runs.get(label, {}).get("start")]
        if self.am5_applies():
            # P5-7 AM5.2, AM5.3: the current preregistration precedes every counted run that records it; window
            # s4's kept fit runs follow the superseded one (am5_kept_fit)
            self.check_am5_prereg(prereg_events)
            self.check_am5_runs()
            counted = [self.runs[label]["start"] for label, (area, _directory) in self.dirs.items()
                       if area == "runs" and self.runs.get(label, {}).get("start")
                       and self.runs[label].get("prereg_sha256") == self.prereg_sha]
            prereg_events = [event for event in prereg_events if event.get("value") == self.prereg_sha]
        else:
            need(len(prereg_events) == 1 and prereg_events[0].get("value") == self.prereg_sha,
                 "I1: prereg.json is not recorded once in window/events.jsonl")
        if counted and prereg.get("created_utc"):
            need(common.parse_utc(prereg["created_utc"]) < common.parse_utc(min(counted)),
                 "I1: prereg.json was written after the first counted run")
        if counted and prereg_events:
            need(common.parse_utc(prereg_events[0]["utc"]) < common.parse_utc(min(counted)),
                 "I1: prereg.json was recorded after the first counted run")

    def check_design_events(self):
        """Every segment records the design once, inside the segment: a superseded design's SHA-256 in the segments
        design.json lists under it (P5-7 AM2.4: s1 ran before AM2), the published design.json's in every other; a
        superseded design is kept byte-identical in the file it names."""
        need = self.problems.need
        design_path = self.dir / "design.json"
        current = common.sha256_file(design_path) if design_path.is_file() else ""
        superseded = {}
        for entry in self.design.get("superseded_designs") or []:
            path = self.dir / str(entry.get("file") or "")
            need(path.is_file() and common.sha256_file(path) == entry.get("sha256"),
                 f"I1: superseded design {str(entry.get('sha256'))[:12]} is not kept in {entry.get('file')}")
            for segment in entry.get("segments") or []:
                superseded[segment] = entry.get("sha256")
        events = [(common.parse_utc(e["utc"]), e) for e in self.events if e.get("event") == "design"]
        placed = 0
        for name, (start, end) in sorted(self.segments().items()):
            inside = [e for moment, e in events if start <= moment and (end is None or moment <= end)]
            placed += len(inside)
            want = superseded.get(name, current)
            need(len(inside) == 1 and inside[0].get("value") == want,
                 f"I1: segment {name} does not record design {want[:12]} once in window/events.jsonl "
                 f"(found {[str(e.get('value', ''))[:12] for e in inside]})")
        need(placed == len(events), "I1: a design event lies outside every segment")

    def check_memory_limits(self):
        """P5-7 AM2: the sweep cells run at the limits the 100-session step found, recomputed from the calibration
        ledger; the calibration sweeps ran there; MaxHeapSize as the published held attempts record it; no escalate
        row AM2 does not settle."""
        need, prereg, rows = self.problems.need, self.prereg, self.cal_rows
        self.check_calibration_attempts()
        for row in rows:
            if row.get("kind") == "escalate":
                need(prereg_tool.settled_escalation(row, rows),
                     f"I1: the calibration ledger escalates ({str(row.get('reason'))[:80]})")
        values = prereg.get("experiment_parameter_values") or {}
        self.check_fit_limits(values)
        try:
            held, replay = prereg_tool.c100_recomputed(rows)
        except ValueError as exc:
            self.problems.append(f"I1: {exc}")
            return
        limits = replay["limits"]
        sweep = values.get("sweep") or {}
        need(sweep.get("memory_limits_mib") == prereg_tool.service_limits(limits),
             f"I1: prereg.json's sweep memory limits {sweep.get('memory_limits_mib')} are not the recomputed "
             f"{prereg_tool.service_limits(limits)}")
        need(sweep.get("labels") == held.get("labels"), "I1: prereg.json's sweep limit labels are not c100-held's")
        for name, cell in sorted((prereg.get("cells") or {}).items()):
            if name.startswith("fit-"):
                continue
            ov = cell.get("overrides") or {}
            got = {key: ov.get(key, prereg_tool.LAB_MIB) for key in prereg_tool.LIMIT_KEYS}
            need(got == limits, f"I1: cell {name} memory limits {got} are not the recomputed {limits}")
            for text in prereg_tool.stack_limit_problems((cell.get("limits") or {}, {}), limits, f"cell {name}"):
                self.problems.append(f"I1: {text}")
        for row in rows:
            if row.get("phase") == "csw":
                need(prereg_tool.row_limits(row) == limits,
                     f"I1: {row.get('label_prefix')} ran at {prereg_tool.row_limits(row)}, not at {limits}")
        heaps = {}
        for label in held.get("labels") or []:
            area, directory = self.dirs.get(label, (None, None))
            heaps[label] = prereg_tool.read_heaps(directory) if area == "calibration" else {}
        try:
            heap = prereg_tool.heap_values(held.get("labels") or [], heaps, "c100")
        except ValueError as exc:
            self.problems.append(f"I1: {exc}")
        else:
            need(sweep.get("max_heap_bytes") == heap,
                 f"I1: prereg.json's sweep MaxHeapSize {sweep.get('max_heap_bytes')} is not the held attempts' {heap}")

    def check_fit_limits(self, values):
        """P5-7 AM4.3: the fit cells run at the limits the fit calibration found, recomputed from the calibration
        ledger with window s3's fit attempts placed by their limits (make-prereg's fit_recomputed, AM4.2); the fit
        counts, the counts left out and the fit cells are the ones the recomputation gives (AM4.3)."""
        need, prereg = self.problems.need, self.prereg
        try:
            _held, replay = prereg_tool.fit_recomputed(self.cal_rows, (self.design.get("fit") or {}).get("counts"))
        except ValueError as exc:
            self.problems.append(f"I1: {exc}")
            return
        fit = values.get("fit") or {}
        want = prereg_tool.service_limits(dict(prereg_tool.lab_limits(), **replay["limits"]))
        need(fit.get("memory_limits_mib") == want,
             f"I1: prereg.json's fit memory limits {fit.get('memory_limits_mib')} are not the recomputed {want}")
        need(fit.get("labels") == replay["labels"], "I1: prereg.json's fit limit labels are not the recomputed "
                                                    f"{replay['labels']}")
        for name, cell in sorted((prereg.get("cells") or {}).items()):
            if not name.startswith("fit-"):
                continue
            ov = cell.get("overrides") or {}
            got = {key: ov.get(key, prereg_tool.LAB_MIB) for key in replay["limits"]}
            need(got == replay["limits"], f"I1: cell {name} memory limits {got} are not the recomputed fit limits "
                                          f"{replay['limits']}")
        csw = [r for r in self.cal_rows if r.get("kind") == "csw-held"]
        top = csw[0].get("top") if len(csw) == 1 else None
        counts = [n for n in prereg_tool.fit_counts(top, (self.design.get("fit") or {}).get("counts"))
                  if str(n) not in replay["left_out"]]
        got_fit = prereg.get("fit") or {}
        need(got_fit.get("counts") == counts, f"I1: prereg.json's fit counts {got_fit.get('counts')} are not the "
                                              f"recomputed {counts}")
        need(got_fit.get("left_out") == replay["left_out"], f"I1: prereg.json's fit left_out "
                                                            f"{got_fit.get('left_out')} is not the recomputed "
                                                            f"{replay['left_out']}")
        cells = sorted(name for name in prereg.get("cells") or {} if name.startswith("fit-"))
        need(cells == sorted(f"fit-{n}" for n in counts), f"I1: prereg.json's fit cells {cells} are not the "
                                                          f"recomputed counts' {counts}")

    def check_calibration_attempts(self):
        """P5-7 AM2.1 (the limit found is a result) and AM2.2 (the fit limit too; AM4.3): every c100 and
        fit attempt row a limit's recomputation reads is classified again from its published attempt directory with
        cal.py's classify_attempt (a fit attempt as cal.py's run_attempt classifies it, not open-loop), and its held,
        kind and killed must be the ledger's; a fit row's limits must be the ones its run.json's verified stack
        records. A row without a published directory must be cal.py's own record of an attempt that left none. Every
        published calibration attempt records prereg.json's fingerprint and images (make-prereg's image_problems)."""
        need = self.problems.need
        cal = _load_path("p57_cal_reclassify", HERE / "cal.py")
        reader = types.SimpleNamespace(common=common, refused_streams=refused_streams)
        for row in self.cal_rows:
            phase = row.get("phase")
            if phase not in ("c100", "fit") or row.get("kind") == "decision":
                continue
            label = row.get("label")
            area, directory = self.dirs.get(label, (None, None))
            ledger = (bool(row.get("held")), row.get("kind"), sorted(row.get("killed") or []))
            if area != "calibration" or label not in self.runs:
                need(ledger[:2] == (False, "unclassified") and str(row.get("cause") or "").startswith(
                    "no attempt directory"),
                     f"I3: {phase} attempt {label} ({ledger[1]}) has no published attempt directory to classify "
                     "again")
                continue
            run = self.runs[label]
            sessions = row.get("sessions") or (100 if phase == "c100" else row.get("count"))
            kind, killed, cause = cal.classify_attempt(reader, directory, run, sessions, open_loop=phase != "fit")
            again = (kind == "held", kind, sorted(killed))
            need(again == ledger, f"I3: {phase} attempt {label}: the ledger records held={ledger[0]} kind "
                                  f"{ledger[1]} killed {ledger[2]}, its directory gives held={again[0]} kind "
                                  f"{again[1]} killed {again[2]} ({str(cause)[:80]})")
            if phase == "fit":
                try:
                    stack = prereg_tool.stack_of(run)
                except (ValueError, KeyError, TypeError) as exc:
                    self.problems.append(f"I3: fit attempt {label}: {exc}")
                    continue
                for text in prereg_tool.stack_limit_problems(stack, prereg_tool.row_limits(row),
                                                             f"fit attempt {label}"):
                    self.problems.append(f"I3: {text} (the ledger's limits)")
        # Common to phase 5 for every published calibration attempt (a decision can span segments, AM4.2): the
        # preregistration's fingerprint and images, one set of service images
        calibration = {label: run for label, run in self.runs.items()
                       if (self.dirs.get(label) or (None,))[0] == "calibration"}
        if self.prereg:
            for code, text in prereg_tool.image_problems(
                    calibration, fingerprint=self.prereg.get("fingerprint"),
                    image_ids=self.prereg.get("image_ids") or {}, images_sha256=self.prereg.get("images_sha256")):
                self.problems.append(f"{code}: {text}")

    def check_counted_run(self, label, run, cell_name, letter):
        need = self.problems.need
        cell = (self.prereg.get("cells") or {}).get(cell_name) or {}
        if run.get("prereg_sha256") != self.prereg_sha and not self.am5_kept_fit(label, run, cell_name):
            self.problems.append(f"I1: {label} prereg SHA-256 differs")
            if (self.dirs.get(label) or [""])[0] == "runs":
                self.problems.append(f"I2: {label} records another preregistration and is not in superseded/")
        need(run.get("prereg_cell") == cell_name, f"I1: {label} cell {run.get('prereg_cell')} is not {cell_name}")
        need(run.get("variant") == letter, f"I1: {label} variant {run.get('variant')} is not {letter}")
        need(run.get("parameters") == cell.get("parameters"), f"I1: {label} parameters differ from the cell")
        if cell:
            need(run.get("overrides") == expected_overrides(cell, letter),
                 f"I1: {label} overrides differ from the cell")
            need(run.get("limits") == cell.get("limits"), f"I1: {label} limits differ from the cell")
            need(run.get("cpusets") == cell.get("cpusets"), f"I1: {label} cpusets differ from the cell")
        if run.get("fingerprint") != self.prereg.get("fingerprint"):
            self.problems.append(f"I6: {label} fingerprint differs from prereg.json")
        elif cell:
            try:
                perfkit._check_prereg_values(self.prereg, run)
            except (perfkit.CheckFailed, perfkit.SetupError) as exc:
                self.problems.append(f"I1: {label} the runner's prereg comparison refuses the run: {exc}")
        for tag, image_id in (run.get("image_ids") or {}).items():
            need((self.prereg.get("image_ids") or {}).get(tag) == image_id,
                 f"I1: {label} image {tag} differs from prereg")

    def check_attempts(self):
        places = {}
        for label, (area, _directory) in self.dirs.items():
            if label.startswith(PACKAGE_PREFIX):
                places.setdefault(label, []).append(area)
        for label in self.records:
            if label.startswith(PACKAGE_PREFIX):
                places.setdefault(label, []).append("records")
        manifest = [row.get("label", "") for row in self.manifest
                    if str(row.get("label", "")).startswith(PACKAGE_PREFIX)]
        known = set(manifest)
        for label in manifest:
            where = places.get(label) or []
            if not where:
                self.problems.append(f"I2: manifest attempt {label} is not published")
            elif len(where) != 1:
                self.problems.append(f"I2: {label} is published in more than one place ({', '.join(where)})")
        for label, where in sorted(places.items()):
            if label not in known:
                self.problems.append(f"I2: {label} is published but not in the window manifest")
            elif len(where) != 1:
                self.problems.append(f"I2: {label} is published in more than one place ({', '.join(where)})")

    def check_run_mode(self, label, run, cell, letter):
        for text in mode_problems(run, cell, letter):
            self.problems.append(f"I4: {label} {text}")
        for text in jvm_check_problems(run, cell, letter):
            self.problems.append(f"I4: {label} {text}")

    def check_pair_sides(self, name, dir_a, dir_b, run_a, run_b, cell):
        for text in flags_problems(dir_a, dir_b):
            self.problems.append(f"I4: {name} {text}")
        for text in pair_record_problems(run_a, run_b, cell):
            self.problems.append(f"I4: {name} {text}")

    def check_jfr(self, label, run):
        """The derived document names the record's SHA-256 and, when the run stored a summary of the record, its
        JavaThreadStatistics peak is the summary's.
        A missing peak, with no derived document, is a gap in the thread cells, not a failure."""
        records = run.get("jvm_records") or {}
        for service in SERVICES:
            item = (records.get(service) or {}).get("jfr") or {}
            summary_peak = ((item.get("summary") or {}).get("threads") or {}).get("peak")
            path = self.dir / "derived" / label / f"{service}.jfr.json.gz"
            if not item and not path.is_file():
                continue
            if item and not path.is_file():
                self.problems.append(f"JFR: {label} {service} has a JFR record and no derived document")
                continue
            if path.is_file() and not item:
                self.problems.append(f"JFR: {label} {service} derived document has no JFR record in run.json")
                continue
            try:
                outer, inner = derived_parts(path)
                got = jfr_peak(inner)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                self.problems.append(f"JFR: {label} {service} derived document is not a JFR print ({exc})")
                continue
            if (outer.get("record") or {}).get("sha256") != item.get("sha256"):
                self.problems.append(f"JFR: {label} {service} derived record SHA-256 differs from run.json")
            if item.get("summary") is not None and got != summary_peak:
                self.problems.append(
                    f"JFR: {label} {service} derived peak {got} is not the record summary's {summary_peak}")

    def run_with_threads(self, label):
        """A copy of the run in which a recording without a stored summary carries the thread statistics of its
        derived JFR print. A service killed on its memory limit was started again: its recording covers only the
        later JVM, so it gives no figure and the reason is recorded."""
        run = json_ready(self.runs.get(label) or {})
        killed = killed_at_limit(self.dirs[label][1], run)
        for service, record in (run.get("jvm_records") or {}).items():
            item = (record or {}).get("jfr")
            if not isinstance(item, dict) or item.get("summary") is not None:
                continue
            if service in killed:
                item["gap"] = "killed on its memory limit during the level; the recording covers only the later JVM"
                continue
            try:
                _outer, inner = derived_parts(self.dir / "derived" / label / f"{service}.jfr.json.gz")
                item["summary"] = {"threads": _jvmrec().parse_jfr(inner)["threads"]}
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return run

    def load_summary(self, label):
        return common.loadgen_summary(self.dirs[label][1])

    def recompute_sweep(self, labels_by_sessions):
        """The levels that were published, in schedule order. sweep_from_levels applies the stop rule: a level the
        rule still needs and that has no attempt, or a level that ran after the sweep had stopped, is an error."""
        order = list(prereg_tool.SCHEDULE) + sorted(set(labels_by_sessions) - set(prereg_tool.SCHEDULE))
        levels = []
        for sessions in order:
            label = labels_by_sessions.get(sessions)
            if label is None:
                continue
            run = self.runs.get(label) or {}
            levels.append((sessions, run.get("exit_code"), self.load_summary(label)))
        return sweep_from_levels(levels)

    def check_sweep_file(self, name, path, fresh):
        if not path.is_file():
            self.problems.append(f"I3: {name} sweep decision is missing")
            return
        try:
            stored = common.read_json(path)
        except json.JSONDecodeError as exc:
            self.problems.append(f"I3: {name} sweep decision is not JSON ({exc})")
            return
        if decision_view(stored) != decision_view(fresh):
            self.problems.append(f"I3: {name} sweep decision differs from sweep_from_levels")

    def sweep_groups(self):
        """{(cell, pair, try, side): {sessions: label}} for counted sweep levels in runs/."""
        groups = {}
        for label, (area, _directory) in self.dirs.items():
            if area != "runs":
                continue
            cell_name, parsed = self.cell_of(label)
            if parsed is None or parsed["kind"] != "sweep":
                continue
            if cell_name is None:
                self.problems.append(f"I1: {label} names no preregistered cell")
                continue
            key = (cell_name, parsed["pair"], parsed["try"], parsed["side"])
            groups.setdefault(key, {})[parsed["sessions"]] = label
        return groups

    def fit_groups(self):
        """{(cell, pair, try): {side: label}} for counted fit runs in runs/."""
        groups = {}
        for label, (area, _directory) in self.dirs.items():
            if area != "runs":
                continue
            cell_name, parsed = self.cell_of(label)
            if parsed is None or parsed["kind"] != "fit":
                continue
            if cell_name is None:
                self.problems.append(f"I1: {label} names no preregistered cell")
                continue
            groups.setdefault((cell_name, parsed["pair"], parsed["try"]), {})[parsed["side"]] = label
        return groups

    def segments(self):
        starts, ends = {}, {}
        for event in self.events:
            if event.get("event") == "segment_start" and event.get("segment"):
                starts[event["segment"]] = common.parse_utc(event["utc"])
            elif event.get("event") == "segment_end" and event.get("segment"):
                ends[event["segment"]] = common.parse_utc(event["utc"])
        return {name: (starts[name], ends.get(name)) for name in starts}

    def check_window(self, groups):
        need = self.problems.need
        segments = self.segments()
        need(bool(segments), "I5: no segment in window/events.jsonl")
        # window.json is optional, as in P5-6: the exclusive window is the segments in events.jsonl; window.json
        # adds a background-load statement per segment and, when it names them, outer start and end bounds.
        window_path = self.dir / "window" / "window.json"
        window = common.read_json(window_path) if window_path.is_file() else {}
        markers = [(common.parse_utc(event["utc"]), event) for event in self.events
                   if event.get("event") in ("marker", "marker_deleted")]
        for name, (start, end) in sorted(segments.items()):
            if not need(end is not None, f"I5: segment {name} has no end"):
                continue
            state = None
            for moment, event in markers:
                if moment <= start:
                    state = event
            marker_ok = (state is not None and state["event"] == "marker"
                         and (state.get("value") or {}).get("wp") == "P5-7")
            need(marker_ok, f"I5: no host marker written before segment {name}")
            if state is not None and state["event"] == "marker":
                until = (state.get("value") or {}).get("until")
                need(until is not None and common.parse_utc(until) >= end,
                     f"I5: marker until ends before segment {name}")
            inside = any(start <= moment <= end and event["event"] == "marker_deleted" for moment, event in markers)
            need(not inside, f"I5: marker deleted inside segment {name}")
            yields = common.read_jsonl(self.dir / "window" / f"hostyield-{name}.jsonl")
            before = [row for row in yields if common.parse_utc(row["utc"]) <= start]
            if need(bool(before), f"I5: no host-yield check before segment {name}"):
                last = before[-1]
                yielded = all(last.get(key) for key in ("gpu_lock_free", "other_build_lock_free", "other_worker_idle"))
                yielded = yielded and int(last.get("other_containers") or 0) == 0
                background = (window.get("background_load") or {}).get(name)
                need(yielded or bool(background), f"I5: host not yielded at the last check before {name} and no "
                                                  "background-load statement")
                need((start - common.parse_utc(last["utc"])).total_seconds() <= 330,
                     f"I5: the last host-yield check is more than 5 min 30 s before segment {name}")
            need((self.dir / "window" / f"quiet-{name}.jsonl").is_file(), f"I5: no quiet summary for {name}")
        if markers:
            need(markers[-1][1]["event"] == "marker_deleted", "I5: the marker was not deleted after the window")
        summary_rows = []
        for name in segments:
            summary_rows += common.read_jsonl(self.dir / "window" / f"quiet-{name}.jsonl")
        voided = set(common.quiet.voided_groups(summary_rows, groups))
        for group in groups:
            start, end = common.parse_utc(group["start"]), common.parse_utc(group["end"])
            covered = any(seg_start <= start and seg_end is not None and end <= seg_end
                          for seg_start, seg_end in segments.values())
            need(covered, f"I5: group {group['name']} is not inside one segment")
        bounds = None
        if window.get("start") and window.get("end"):
            bounds = common.parse_utc(window["start"]), common.parse_utc(window["end"])
        for label, (area, _directory) in self.dirs.items():
            if area != "runs":
                continue
            run = self.runs.get(label) or {}
            if not run.get("start") or not run.get("end"):
                self.problems.append(f"I5: {label} is outside the exclusive window")
                continue
            start, end = common.parse_utc(run["start"]), common.parse_utc(run["end"])
            in_window = bounds is None or (bounds[0] <= start and end <= bounds[1])
            in_segment = any(seg_start <= start and seg_end is not None and end <= seg_end
                             for seg_start, seg_end in segments.values())
            if not in_window or not in_segment:
                self.problems.append(f"I5: {label} is outside the exclusive window")
        return voided

    def _span(self, labels):
        runs = [self.runs.get(label) or {} for label in labels]
        starts = [run["start"] for run in runs if run.get("start")]
        ends = [run["end"] for run in runs if run.get("end")]
        return starts, ends

    def build(self):
        self.check_prereg()
        self.check_attempts()
        sweep_sides = self.sweep_groups()
        fit_sides = self.fit_groups()
        cells = self.prereg.get("cells") or {}
        decisions = {}
        for (cell_name, pair, attempt, side), by_sessions in sorted(sweep_sides.items()):
            cell = cells.get(cell_name) or {}
            prefix = sweep_prefix((self.prereg.get("label_prefixes") or {}).get(cell_name, ""), pair, side, attempt)
            name = f"{cell_name} p{pair} {side} t{attempt}"
            try:
                fresh = json_ready(self.recompute_sweep(by_sessions))
            except ValueError as exc:
                self.problems.append(f"I3: {name} {exc}")
                continue
            for row in fresh["levels"]:
                row["label"] = by_sessions[row["sessions"]]
            if isinstance(fresh.get("stopped"), dict):
                fresh["stopped"]["label"] = by_sessions.get(fresh["stopped"].get("sessions"))
            self.check_sweep_file(name, self.dir / "window" / "sweeps" / f"{prefix}sweep.json", fresh)
            decisions[(cell_name, pair, attempt, side)] = self.amend_sweep(fresh)
            for label in by_sessions.values():
                run = self.runs.get(label) or {}
                self.check_counted_run(label, run, cell_name, side)
                if cell:
                    self.check_run_mode(label, run, cell, side)
                self.check_jfr(label, run)
        for (cell_name, pair, attempt), halves in sorted(fit_sides.items()):
            cell = cells.get(cell_name) or {}
            for side, label in sorted(halves.items()):
                run = self.runs.get(label) or {}
                self.check_counted_run(label, run, cell_name, side)
                if cell:
                    self.check_run_mode(label, run, cell, side)
                self.check_jfr(label, run)
        quiet_groups = []
        for (cell_name, pair, attempt), by_a in ((key[:3], sides) for key, sides in sorted(sweep_sides.items())
                                                 if key[3] == "A"):
            by_b = sweep_sides.get((cell_name, pair, attempt, "B")) or {}
            if not by_a or not by_b:
                self.problems.append(f"I2: {cell_name} pair {pair} try {attempt} lacks a side")
                continue
            cell = cells.get(cell_name) or {}
            for sessions in sorted(set(by_a) & set(by_b)):
                self.check_pair_sides(
                    f"{cell_name} p{pair} t{attempt} s{sessions}", self.dirs[by_a[sessions]][1],
                    self.dirs[by_b[sessions]][1], self.runs[by_a[sessions]], self.runs[by_b[sessions]], cell)
            first, second = ("A", "B") if pair_first(pair) == "A" else ("B", "A")
            by_side = {"A": by_a, "B": by_b}
            starts, ends = self._span(by_side[first].values())
            other_starts, other_ends = self._span(by_side[second].values())
            if starts and ends and other_starts and other_ends:
                self.problems.need(common.parse_utc(max(ends)) <= common.parse_utc(min(other_starts)),
                                   f"I1: {cell_name} pair {pair} try {attempt} ran out of order")
                quiet_groups.append({"name": f"{cell_name}/p{pair}/t{attempt}", "start": min(starts + other_starts),
                                     "end": max(ends + other_ends)})
        for (cell_name, pair, attempt), halves in sorted(fit_sides.items()):
            if set(halves) != {"A", "B"}:
                self.problems.append(f"I2: {cell_name} pair {pair} try {attempt} lacks a half")
                continue
            cell = cells.get(cell_name) or {}
            self.check_pair_sides(f"{cell_name} p{pair} t{attempt}", self.dirs[halves["A"]][1],
                                  self.dirs[halves["B"]][1], self.runs[halves["A"]], self.runs[halves["B"]], cell)
            first, second = ("A", "B") if pair_first(pair) == "A" else ("B", "A")
            run_first, run_second = self.runs[halves[first]], self.runs[halves[second]]
            if run_first.get("end") and run_second.get("start"):
                self.problems.need(common.parse_utc(run_first["end"]) <= common.parse_utc(run_second["start"]),
                                   f"I1: {cell_name} pair {pair} try {attempt} ran out of order")
                quiet_groups.append({"name": f"{cell_name}/p{pair}/t{attempt}", "start": run_first["start"],
                                     "end": run_second["end"]})
        voided = self.check_window(quiet_groups)
        valid_tries = {}
        for cell_name, pair, attempt, _side in decisions:
            if f"{cell_name}/p{pair}/t{attempt}" not in voided:
                valid_tries.setdefault((cell_name, pair), set()).add(attempt)
        for cell_name, pair, attempt in fit_sides:
            if set(fit_sides[(cell_name, pair, attempt)]) == {"A", "B"} \
                    and f"{cell_name}/p{pair}/t{attempt}" not in voided:
                valid_tries.setdefault((cell_name, pair), set()).add(attempt)
        for name in sorted(voided):
            cell_name, _mark, rest = name.partition("/p")
            pair_s, _mark, attempt_s = rest.partition("/t")
            try:
                pair, attempt = int(pair_s), int(attempt_s)
            except ValueError:
                self.problems.append(f"I5: {name} was voided by the quiet window and not repeated")
                continue
            if not any(item > attempt for item in valid_tries.get((cell_name, pair), ())):
                self.problems.append(f"I5: {name} was voided by the quiet window and not repeated")
        for text in pairs_without_result(decisions, voided):
            self.problems.append(text)
        attempts = self.classify(decisions, fit_sides, voided)
        (held, breaks, fit, thread_doc, live_cells, live_comparison,
         control_fit, cpu, used) = self.figures(decisions, fit_sides, voided)
        csw = self.csw_readings()
        attempts = self.describe_attempts(attempts, decisions, voided, used, csw)
        noted = [{"cell": cell_name, "pair": pair, "try": attempt, "side": side, "label": label, "notes": notes}
                 for (cell_name, pair, attempt, side), result in sorted(decisions.items())
                 for label, notes in sorted((result.get("noted") or {}).items())]
        doc = json_ready({"attempts": attempts, "breaks": breaks, "conclusion": conclusion(held, fit), "fit": fit,
                          "held": held, "threads": thread_doc, "calibration_sweeps": csw, "noted_levels": noted,
                          "cpu": cpu, "fit_control_api": control_fit, "loadgen_limits": self.loadgen_limits(),
                          "provenance": self.provenance(), "window": self.window_report(voided)})
        finite_fields(doc)
        json.dumps(doc, allow_nan=False)
        rendered = "\n\n".join([
            render_pids(self.prereg), render_pools(self.prereg), render_calibration(self.cal_rows, self.dirs),
            render_csw(csw), render_held(held), render_breaks(breaks), render_noted(noted), render_fit(fit),
            render_threads(live_cells), render_conclusion(held, fit, live_comparison),
            render_fit(doc["fit_control_api"], "fit-control-api"), render_cpu(doc["cpu"]),
            render_jfr(doc["threads"]["cells"]), render_limits(doc["loadgen_limits"]), render_window(doc["window"]),
            render_fit_holds(self.cal_rows, "s3"), render_fit_holds(self.cal_rows, "s4")])
        self.doc, self.rendered, self.readme = doc, rendered, render_readme(self.prereg_sha, doc, self.am5_applies())
        return doc

    def provenance(self):
        fields = ("fingerprint", "design_sha256", "git_sha", "git_status_outside_docs", "image_ids", "images_sha256")
        result = {key: self.prereg.get(key) for key in fields}
        result.update(prereg_sha256=self.prereg_sha, checked=[
            "counted runs: fingerprint and recorded image IDs against prereg.json",
            "calibration runs: fingerprint, image IDs and images_sha256 against prereg.json",
            "design_sha256 against design.json"])
        if self.am5_applies():
            result["superseded_prereg_sha256"] = prereg_tool.SUPERSEDED_PREREG_SHA256
        return result

    def window_report(self, voided):
        folder = self.dir / "window"
        window = common.read_json(folder / "window.json") if (folder / "window.json").is_file() else {}
        report = {"segments": [], "quiet": {}, "host_yield": {}, "background_load": {},
                  "voided_groups": sorted(voided)}
        for name, (start, end) in self.segments().items():
            report["segments"].append({"name": name, "start_utc": start.isoformat().replace("+00:00", "Z"),
                                       "end_utc": end.isoformat().replace("+00:00", "Z") if end else None})
            samples = common.read_jsonl(folder / f"quiet-{name}.jsonl")
            report["quiet"][name] = {"samples": len(samples), "hits": sum(int(s.get("hits") or 0) for s in samples)}
            checks = common.read_jsonl(folder / f"hostyield-{name}.jsonl")
            before = [r for r in checks if common.parse_utc(r["utc"]) <= start]
            last = before[-1] if before else {}
            yielded = all(last.get(k) for k in ("gpu_lock_free", "other_build_lock_free", "other_worker_idle"))
            report["host_yield"][name] = {"utc": last.get("utc"),
                                          "yielded": yielded and int(last.get("other_containers") or 0) == 0}
            report["background_load"][name] = (window.get("background_load") or {}).get(name)
        return report

    def loadgen_limits(self):
        calibration = {label for row in self.cal_rows if row.get("phase") == "csw"
                       for label in row.get("labels", [])}
        levels, read, missing = [], 0, 0
        for label, (area, directory) in sorted(self.dirs.items()):
            parsed = parse_counted(label)
            if parsed and parsed["kind"] == "sweep":
                sessions = parsed["sessions"]
            elif label in calibration:
                match = CAL_LABEL.fullmatch(label)
                sessions = int(match.group(12)) if match and match.group(12) else None
            else:
                continue
            beyond = beyond_reasons(directory)
            if beyond is None:
                missing += 1
                continue
            read += 1
            if beyond:
                levels.append({"label": label, "area": area, "sessions": sessions, "beyond": beyond,
                               "warmup_only": warmup_only(directory)})
        return {"levels_read": read, "with_beyond": len(levels), "warmup_only": sum(r["warmup_only"] for r in levels),
                "unreadable": missing, "levels": levels}

    def calibration_details(self, csw):
        readings = {r["label_prefix"]: r for r in csw}
        details = {}
        for row in self.cal_rows:
            phase = row.get("phase")
            if phase in ("p128", "c100", "fit") and row.get("label") and row.get("kind") != "decision":
                status = row["kind"]
                details[row["label"]] = (phase, status, [cause_text(row.get("cause"), status)])
            elif phase == "csw":
                result = readings[row["label_prefix"]]
                stop = result.get("stop_label")
                after = False
                for label in row.get("labels", []):
                    status, causes = "held", ["held"]
                    if result.get("missing"):
                        status, causes = "unclassified", ["calibration sweep has unpublished levels"]
                    elif label == stop:
                        status = result["stop_kind"]
                        causes = [cause_text(row.get("cause"), status)]
                        after = True
                    elif after:
                        status, causes = "after-break", [f"run after the break ({stop})"]
                    if not result["counted"]:
                        causes.append("left out of the rate decision (P5-7 AM3.5)")
                    details[label] = (phase, status, causes)
        return details

    def describe_attempts(self, rows, decisions, voided, used, csw):
        calibration = self.calibration_details(csw)
        for row in rows:
            label, area, status = row["label"], row["area"], row["status"]
            row["used"] = area == "runs" and label in used and status != "void"
            if area == "runs":
                row["kind"] = "counted"
                if status == "after-break":
                    side = decisions[row["cell"], row["pair"], row["try"], row["side"]]
                    stop = (side.get("stopped") or {}).get("label")
                    row["causes"] = ([f"run after the break: {note}" for note in row["causes"]]
                                     or [f"run after the break ({stop})"])
                if status in ("failed", "after-break") and f"{row['cell']}/p{row['pair']}/t{row['try']}" in voided:
                    row["causes"].append("quiet window (the pair's try is void)")
                if status == "failed" and not row["causes"]:
                    row["causes"] = ["level did not hold"]
            elif area == "calibration" and label in calibration:
                phase, row["status"], row["causes"] = calibration[label]
                row["kind"] = f"calibration-{phase}"
            elif area == "calibration":
                row.update(kind="calibration", causes=["no calibration ledger row for this label"])
            elif area == "superseded" and status == "void":
                row["kind"] = "void-am5"
            elif area == "superseded":
                row["kind"] = "superseded"
                if label in calibration:
                    phase, kind, causes = calibration[label]
                    row["calibration_source"] = {"phase": phase, "kind": kind, "causes": causes}
                    row["causes"].extend(causes)
                run = self.runs.get(label)
                row["causes"].append(f"recorded under preregistration {run.get('prereg_sha256')}, "
                                     "not the published prereg.json" if run is not None
                                     else "published in superseded/ without a run.json")
            elif area == "records":
                try:
                    record = common.read_json(self.records[label])
                    if not isinstance(record, dict):
                        record = {}
                except (OSError, ValueError):
                    record = {}
                row.update(kind="record", causes=[cause_text(record.get("cause") or record.get("reason"),
                                                             "record without an attempt directory")])
        for label, (phase, status, causes) in calibration.items():
            if label not in self.dirs and status == "unclassified" and causes[0].startswith("no attempt directory"):
                rows.append({"label": label, "area": "records", "cell": None, "pair": None, "try": None, "side": None,
                             "status": status, "used": False, "causes": causes, "kind": f"calibration-{phase}"})
        for row in rows:
            if row["status"] in STATUS_CATEGORY:
                row["category"] = STATUS_CATEGORY[row["status"]]
        return sorted(rows, key=lambda r: (r["area"], r["label"], r["kind"]))

    def csw_readings(self):
        """P5-7 AM3.6, AM3.2, AM3.3: every calibration sweep of the ledger read again from its published levels
        (the runner's level rule from run.json and summary.json, then read_sweep): which service broke it at which
        limit, and the levels P5-7.md lists. A sweep AM3.5 leaves out (window s2) is shown with the ledger's values
        and its reading under AM3 beside them; for every other sweep the ledger's held value, stopping kind and
        counted beyond must be the reading's (I3)."""
        out = []
        superseded = set(prereg_tool.SUPERSEDED_SWEEPS)
        for row in self.cal_rows:
            if row.get("phase") != "csw":
                continue
            prefix = row.get("label_prefix") or ""
            counted = prefix not in superseded
            levels, missing = [], []
            for label in row.get("labels") or []:
                area, directory = self.dirs.get(label, (None, None))
                run = self.runs.get(label)
                if area != "calibration" or run is None:
                    missing.append(label)
                    continue
                parsed = CAL_LABEL.match(label)
                sessions = int(parsed.group(12)) if parsed and parsed.group(12) else None
                holds, reasons, _figures = sweep_rule.level_verdict(
                    run.get("exit_code"), common.loadgen_summary(directory), prereg_tool.THRESHOLD_US,
                    prereg_tool.METRIC)
                levels.append({"label": label, "sessions": sessions, "holds": holds, "reasons": reasons,
                               "directory": str(directory), "run": run})
            limits = prereg_tool.row_limits(row)
            item = {"label_prefix": prefix, "mode": row.get("mode"), "rate_per_session": row.get("rate_per_session"),
                    "counted": counted, "limits_mib": limits, "ledger_held": row.get("held_sessions"),
                    "ledger_stop_kind": row.get("stop_kind"), "missing": missing}
            if missing:
                self.problems.need(not counted, f"I3: calibration sweep {prefix} levels not published: {missing}")
                out.append(item)
                continue
            read = read_sweep(levels)
            stop = read["stop"]
            stop_dir = self.dirs[stop["label"]][1] if stop else None
            kind, _cause = sweep_stop_kind(stop, stop_dir, self.runs.get(stop["label"]) if stop else None,
                                           row.get("mode"), row.get("pids_limit"))
            item.update(held=read["held_sessions"], lower_bound=read["lower_bound"],
                        stop_label=stop["label"] if stop else None, stop_kind=kind,
                        killed=list(stop.get("killed") or []) if stop else [], beyond=read["beyond"],
                        noted={label: notes for label, notes in sorted(read["noted"].items())})
            if counted:
                again = (read["held_sessions"], kind, sorted(read["beyond"]), read["outside"])
                ledger = (row.get("held_sessions"), row.get("stop_kind"), sorted(row.get("beyond") or []),
                          row.get("outside") or {})
                self.problems.need(again == ledger, f"I3: calibration sweep {prefix}: the ledger records held, stop "
                                                    f"kind and beyond {ledger}, its levels give {again}")
            out.append(item)
        return out

    def amend_sweep(self, fresh):
        """The runner's decision (checked against window/sweeps/) read under P5-7 AM3 (read_sweep): a memory kill at
        a level the runner held stops the sweep there (AM3.4), the held value is the level below it, the levels
        above are marked as run after the break; the side's status (sweep_status) is kept for the try choice. The
        runner's own held value stays as runner_held_sessions."""
        levels = []
        for row in fresh["levels"]:
            label = row["label"]
            area, directory = self.dirs.get(label, (None, self.dir / "runs" / label))
            levels.append(dict(row, directory=str(directory), run=self.runs.get(label) or {}))
        read, beyond, setup_failed, void_1a, jvm_records, outside = side_sets(levels)
        out = dict(fresh)
        out["levels"] = read["levels"]
        out["runner_held_sessions"] = fresh.get("held_sessions")
        out["held_sessions"] = read["held_sessions"]
        out["lower_bound"] = read["lower_bound"]
        stop = read["stop"]
        out["stopped"] = (None if stop is None else
                          {"sessions": stop["sessions"], "label": stop["label"], "reasons": stop["reasons"]})
        out["stop_reason"] = "schedule exhausted" if stop is None else "; ".join(stop["reasons"])
        out["status"] = list(sweep_status(read["levels"], set(), beyond, setup_failed, void_1a, jvm_records, outside))
        out["noted"] = read["noted"]
        return out

    def _chosen_attempt(self, decisions, cell_name, pair, side, voided):
        """The pair's first try that is not voided and whose two sides are valid (P5-7 AM3.3: a failed side fails
        the pair, which runs again); the last try when none is, which build() reports as an I2 problem (the pair
        has no result), so its values never pass as one."""
        attempts = sorted(item[2] for item in decisions if item[0] == cell_name and item[1] == pair and item[3] == side)
        for attempt in attempts:
            sides = [decisions.get((cell_name, pair, attempt, letter)) or {} for letter in ("A", "B")]
            if f"{cell_name}/p{pair}/t{attempt}" not in voided and all(
                    (one.get("status") or ["valid"])[0] == "valid" for one in sides):
                return attempt
        return attempts[-1]

    def figures(self, decisions, fit_sides, voided):
        cells = self.prereg.get("cells") or {}
        chosen = {}
        for cell_name, pair, _attempt, side in decisions:
            chosen[(cell_name, pair, side)] = self._chosen_attempt(decisions, cell_name, pair, side, voided)
        sweeps, aa = {}, {}
        levels_by_sweep = {}
        used = set()
        thread_rows = []
        cpu_rows = []
        breaks = []
        for (cell_name, pair, attempt, side), result in sorted(decisions.items()):
            if attempt != chosen.get((cell_name, pair, side)):
                continue
            # Keep the original choice for the frozen calculations. A fallback try with an I2
            # problem is still visible, but its rows are never marked as contributing a result.
            if (f"{cell_name}/p{pair}/t{attempt}" not in voided
                    and all((cell_name, pair, attempt, half) in decisions
                            and (decisions[cell_name, pair, attempt, half].get("status") or ["valid"])[0] == "valid"
                            for half in ("A", "B"))):
                used.update(row["label"] for row in result["levels"])
            if cell_name == "sweep":
                sweeps.setdefault(pair, {})[side] = result
            elif cell_name == "aa-sweep":
                aa.setdefault(pair, {})[side] = result
            if cell_name == "sweep":
                level_rows = [{"sessions": row["sessions"], "label": row["label"], "holds": row["holds"],
                               "run": self.run_with_threads(row["label"])} for row in result["levels"]
                              if not row.get("after_break")]
                levels_by_sweep[(pair, side)] = level_rows
                for row in level_rows:
                    cpu_rows.append(cpu_cell(self.dirs[row["label"]][1], pair, side, row))
                    figures = thread_figures(row["run"], "jfr")
                    for service in SERVICES:
                        one = figures[service]
                        thread_rows.append({
                            "cell": cell_name, "pair": pair, "side": side, "sessions": row["sessions"],
                            "service": service, "label": row["label"], "under_load": one["under_load"],
                            "under_load_source": "jfr", "under_load_error": one["under_load_error"],
                            "jfr_max_active": one["jfr_max_active"], "jfr_started": one["jfr_started"],
                            "after_the_load": one["after_total"], "after_the_load_source": "jvm_checks_after",
                            "after_the_load_label": "the reading after the load",
                            "after_the_load_error": one["after_error"]})
            if cell_name in ("sweep", "aa-sweep"):
                cell = cells.get(cell_name) or {}
                stopped = result.get("stopped") if isinstance(result.get("stopped"), dict) else None
                causes = []
                if stopped and stopped.get("sessions") is not None:
                    label = next((row["label"] for row in result["levels"] if row["sessions"] == stopped["sessions"]),
                                 None)
                    if label and label in self.dirs:
                        mode = mode_of_value((cell.get("variants") or {}).get(side)) or side
                        try:
                            causes = level_causes(self.dirs[label][1], self.runs.get(label) or {}, mode, cell,
                                                  stopped.get("reasons") or [], stopped["sessions"])
                        except (OSError, ValueError, KeyError) as exc:
                            causes = [{"cause": "errors", "evidence": str(exc)}]
                limits = {key: (cell.get("overrides") or {}).get(key, prereg_tool.LAB_MIB)
                          for key in prereg_tool.LIMIT_KEYS}
                breaks.append({"cell": cell_name, "pair": pair, "side": side, "held": result.get("held_sessions"),
                               "lower_bound": bool(result.get("lower_bound")),
                               "stop_reason": result.get("stop_reason"), "causes": causes, "limits_mib": limits})
        sweeps = {pair: sides for pair, sides in sweeps.items() if {"A", "B"} <= set(sides)}
        aa = {pair: sides for pair, sides in aa.items() if {"A", "B"} <= set(aa.get(pair, {}))}
        held = held_table(sweeps, aa)
        per_pair = {}
        point_labels = {}
        for (cell_name, pair, _attempt), halves in sorted(fit_sides.items()):
            if set(halves) != {"A", "B"}:
                continue
            for side, label in halves.items():
                try:
                    point = idle_point(self.dirs[label][1])
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    self.problems.append(f"I3: {label} memory point: {exc}")
                    continue
                count = (cells.get(cell_name) or {}).get("parameters", {}).get("sessions")
                per_pair.setdefault(pair, {}).setdefault(side, {})[count] = point
                point_labels[pair, side, count] = label
        fit = fit_table(per_pair, "gateways")
        live_cells = thread_cells(levels_by_sweep, "jfr")
        level = thread_comparison_level(sweeps)
        live_comparison = thread_comparison(live_cells, level, sorted(sweeps), unheld_sweeps(sweeps))
        source = DESIGN["sweep"]["thread_counts"]["source"]
        under = ("JFR jdk.JavaThreadStatistics peak" if source == "jfr"
                 else "the /proc reading after the measurement")
        thread_doc = {
            "under_load_source": source, "under_load_label": under,
            "after_the_load_label": "jvm_checks_after, the reading after the load", "cells": thread_rows,
            "comparison": {
                "level": live_comparison.get("level"),
                "unheld": [list(item) for item in live_comparison.get("unheld") or []],
                "services": {service: {"A": row["A"], "B": row["B"], "gaps": [list(gap) for gap in row["gaps"]]}
                             for service, row in (live_comparison.get("services") or {}).items()}},
            "gaps": [list(item) for item in thread_gaps(live_cells)]}
        used.update(point_labels.values())
        cpu = {"unit": "CPU seconds of both gateways per 1,000 acknowledged commands in the steady window",
               "cells": cpu_rows, "medians": level_medians(cpu_rows, ["value"], levels_by_sweep)}
        return held, breaks, fit, thread_doc, live_cells, live_comparison, fit_table(per_pair, "control-api"), cpu, used

    def classify(self, decisions, fit_sides, voided):
        rows, seen = [], set()
        for (cell_name, pair, attempt, side), result in sorted(decisions.items()):
            name = f"{cell_name}/p{pair}/t{attempt}"
            for level in result["levels"]:
                label = level["label"]
                seen.add(label)
                status, causes = ("valid", []) if level.get("holds") else ("failed", list(level.get("reasons") or []))
                if level.get("after_break"):
                    status, causes = "after-break", list(level.get("notes") or [])
                elif level.get("jvm_records"):
                    causes.append("a JVM recording could not be read; the pair runs again (P5-7 AM3.3)")
                if status == "valid" and name in voided:
                    status, causes = "void", ["quiet window"]
                rows.append({"label": label, "area": "runs", "cell": cell_name, "pair": pair, "try": attempt,
                             "side": side, "status": status, "causes": causes})
        cells = self.prereg.get("cells") or {}
        for (cell_name, pair, attempt), halves in sorted(fit_sides.items()):
            name = f"{cell_name}/p{pair}/t{attempt}"
            cell = cells.get(cell_name) or {}
            for side, label in sorted(halves.items()):
                seen.add(label)
                problems = fit_problems(self.dirs[label][1], self.runs.get(label) or {}, cell, side) if cell else []
                status, causes = ("failed", problems) if problems else ("valid", [])
                if status == "valid" and name in voided:
                    status, causes = "void", ["quiet window"]
                rows.append({"label": label, "area": "runs", "cell": cell_name, "pair": pair, "try": attempt,
                             "side": side, "status": status, "causes": causes})
        am5 = self.am5_applies()
        for label, (area, _directory) in sorted(self.dirs.items()):
            if label in seen or not label.startswith(PACKAGE_PREFIX):
                continue
            if am5 and area == "superseded" and label in prereg_tool.AM5_VOID_SWEEP_RUNS:
                cell_name, parsed = (self.runs.get(label) or {}).get("prereg_cell"), parse_counted(label) or {}
                rows.append({"label": label, "area": area, "cell": cell_name, "pair": parsed.get("pair"),
                             "try": parsed.get("try"), "side": parsed.get("side"), "status": "void",
                             "causes": [AM5_VOID_CAUSE]})
                continue
            status = {"calibration": "calibration", "superseded": "superseded"}.get(area, area)
            rows.append({"label": label, "area": area, "cell": None, "pair": None, "try": None, "side": None,
                         "status": status, "causes": []})
        for label in sorted(self.records):
            if label in seen or any(row["label"] == label for row in rows) or not label.startswith(PACKAGE_PREFIX):
                continue
            rows.append({"label": label, "area": "records", "cell": None, "pair": None, "try": None, "side": None,
                         "status": "record", "causes": []})
        return sorted(rows, key=lambda row: (row["area"], row["label"]))


def compare_stored(evidence):
    """Check mode: stored results, the README and the phase-doc blocks match the recomputation."""
    need = evidence.problems.need
    stored_path = evidence.dir / "results.json"
    if need(stored_path.is_file(), "results.json is missing (run --write)"):
        stored = common.read_json(stored_path)
        fresh = evidence.doc
        if residuals_of(stored.get("fit")) != residuals_of(fresh.get("fit")):
            evidence.problems.append("I3: fit residuals differ from the recomputation")
        if stored.get("held") != fresh.get("held"):
            evidence.problems.append("I3: held levels differ from the recomputation")
        if stored != fresh:
            evidence.problems.append("I3: results.json differs from the recomputation")
    readme_path = evidence.dir / "README.md"
    need(readme_path.is_file() and readme_path.read_text(encoding="utf-8") == evidence.readme,
         "README.md differs from the rendering")
    doc_path = phase_doc()
    if doc_path.is_file():
        text = doc_path.read_text(encoding="utf-8")
        need(replace_blocks(text, evidence.rendered) == text, "P5-7.md result blocks differ from the rendering")
        for name in re.findall(r"<!-- p5-7:([a-z0-9-]+) begin -->", evidence.rendered):
            need(f"<!-- p5-7:{name} begin -->" in text, f"P5-7.md has no {name} block")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    evidence = Evidence(HERE)
    evidence.build()
    doc_path = phase_doc()
    if "--write" in argv or "--render" in argv:
        if evidence.problems:
            for problem in evidence.problems:
                print(problem)
            print(f"{len(evidence.problems)} problem(s): nothing written")
            return 1
        (HERE / "results.json").write_text(json.dumps(evidence.doc, indent=2, sort_keys=True, allow_nan=False) + "\n", encoding="utf-8")
        (HERE / "README.md").write_text(evidence.readme, encoding="utf-8")
        if "--render" in argv and doc_path.is_file():
            doc_path.write_text(replace_blocks(doc_path.read_text(encoding="utf-8"), evidence.rendered),
                                encoding="utf-8")
        print("written")
        return 0
    compare_stored(evidence)
    for problem in evidence.problems:
        print(problem)
    print("OK" if not evidence.problems else f"{len(evidence.problems)} problem(s)")
    return 1 if evidence.problems else 0


if __name__ == "__main__":
    sys.exit(main())
