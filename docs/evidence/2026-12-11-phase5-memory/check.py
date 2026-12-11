#!/usr/bin/env python3
"""Check the container-memory measurement's evidence (P5-11) and recompute every published number from raw files.

  python3 -B check.py [--root REPO] [--write]

The evidence directory is this file's directory. Shared rules (sampler reading, record binding, file checks) come from
common.py, a copy of P5-6's evidence check.py whose SHA-256 prereg.json records. What is recomputed here:

  attempts   every row of window/attempts.jsonl is judged again from its published record: held, killed, failed, void
             or outside (design.json, rules). A quiet-window hit is read before a kill, so a disturbed attempt never
             decides a step. An attempt whose memory or load record cannot be read is void.
  schedule   the rows are replayed: each one must be the attempt the preregistered rules ask for next, and the last
             one must leave nothing to do (the optional phase may be unfinished).
  binding    each attempt that counts ran the preregistered cell (perfkit's own comparison), on the recorded images,
             with the JVM flags of its configuration.
  window     every attempt lies inside a segment that started after a fresh host-yield check; prereg.json was written
             before the first attempt.
  numbers    budgets, ladders and the recommendation, from the raw records only (results.json, the generated blocks).
"""
from __future__ import annotations

import argparse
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

HERE = pathlib.Path(__file__).resolve().parent
MIB = 1024 * 1024
PREFIX = "p5-11-"
JAVA_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
COUNTS = ("held", "killed", "failed")        # results that decide a step; void and outside are repeated
READ_ERRORS = (OSError, EOFError, KeyError, IndexError, TypeError, ValueError, AttributeError, ZeroDivisionError,
               StopIteration, AssertionError)


def find_root():
    env = os.environ.get("P511_ROOT")
    if "--root" in sys.argv:
        env = sys.argv[sys.argv.index("--root") + 1]
    if env:
        return pathlib.Path(env).resolve()
    for candidate in HERE.parents:
        if (candidate / "java" / "perf" / "perfkit.py").is_file():
            return candidate
    raise SystemExit("cannot find the repository: give --root or P511_ROOT")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_COMMON = {}


def common(root):
    """The shared rules: common.py (P5-6's evidence check.py, SHA-256 in prereg.json), loaded against the tree at
    root (its parsers: checker, jvmrec, quiet, lab_signatures)."""
    key = str(pathlib.Path(root).resolve())
    if key not in _COMMON:
        # The frozen parser accepts --root. Supply it for this import and restore the caller's argument list.
        argv = sys.argv
        try:
            sys.argv = [str(HERE / "common.py"), "--root", key]
            _COMMON[key] = load(f"p511_common_{len(_COMMON)}", HERE / "common.py")
        finally:
            sys.argv = argv
    return _COMMON[key]


def read_json(path):
    return json.loads(pathlib.Path(path).read_text())


def read_jsonl(path):
    path = pathlib.Path(path)
    if not path.is_file():
        return []
    try:
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    except ValueError as exc:
        raise ValueError(f"{path.name}: invalid JSON line: {exc}") from exc


def sha256_file(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


# --- one attempt -----------------------------------------------------------------------------------------------------
def _setup_kill(run, service):
    """The kill kind P5-15 AM2.1's setup_state shows for a service whose start failed at step setup, or None."""
    if not isinstance(run, dict) or not isinstance(run.get("failure"), dict) or run["failure"].get("step") != "setup":
        return None
    row = (run.get("setup_state") or {}).get(service) if isinstance(run.get("setup_state"), dict) else None
    if not isinstance(row, dict) or row.get("error"):
        return None
    if row.get("oom_killed") is True:
        return "oom"
    try:
        code = int(row.get("exit_code")) if row.get("exit_code") is not None else None
    except (TypeError, ValueError):
        code = None
    return {137: "137", 3: "exit-3"}.get(code)


def kill_of(events, state, service, run=None):
    """How one service died at its memory limit: "oom" (docker oom event), "137" (die 137), "exit-3"
    (ExitOnOutOfMemoryError), or None. A service whose recorded state shows an OOM kill counts as "oom"; with the
    run record, a start that failed at step setup is read from setup_state (P5-15 AM2.1)."""
    found = None
    for event in events or ():
        if event.get("service") != service:
            continue
        if event.get("action") == "oom":
            return "oom"
        if event.get("action") == "die" and event.get("exit_code") == 137:
            found = found or "137"
        if event.get("action") == "die" and event.get("exit_code") == 3:
            found = found or "exit-3"
    if found is None and ((state or {}).get(service) or {}).get("oom_killed"):
        return "oom"
    return found or _setup_kill(run, service)


def kills_of(events, state, services, run=None):
    """{service: kind} of every listed service that died at its memory limit (audit C3: the gateway cells step both
    gateways, so either one being killed is the cell's kill)."""
    return {s: k for s in services for k in [kill_of(events, state, s, run)] if k}


PRE_MEASURE_STEPS = ("setup", "cpuset-check", "flags-check", "prereg")


INSTRUMENT_STEPS = ("jvm-checks", "jvm-records")


def start_memory_services(run, services):
    """Listed services whose start failed at step setup with OutOfMemoryError lines in the log tail (P5-15 AM2.1
    oom_lines) but no kill: the service did not start within its limit, a real result."""
    if not isinstance(run, dict) or not isinstance(run.get("failure"), dict) or run["failure"].get("step") != "setup":
        return []
    state = run.get("setup_state") if isinstance(run.get("setup_state"), dict) else {}
    out = []
    for service in services:
        row = state.get(service)
        if not isinstance(row, dict) or row.get("error"):
            continue
        try:
            lines = int(row.get("oom_lines") or 0)
        except (TypeError, ValueError):
            lines = 0
        if lines > 0:
            out.append(service)
    return out


def attempt_result(run, events, state, stepped, exit_code=None, quiet_hit=False):
    """(result, detail, {service: kind of kill}) of one attempt, before its figures are read.

    The order matters. A quiet-window hit comes first: a disturbed attempt is void even when a service was killed in
    it. An interrupted or unfinished attempt is void too, because its teardown stops the services. Then a kill, or a
    start that ran out of memory, decides the attempt: `killed` or `failed` for a stepped service, `outside` for any
    other Java service. Refusals, failures before the load and instrument failures are void. The rest is `held`
    (exit 0 and verdict passed) or `failed`."""
    if quiet_hit:
        return "void", "quiet-window hit during the attempt", {}
    if not isinstance(run, dict) or not run:
        return "void", f"no run record (runner exit {exit_code})", {}
    if run.get("verdict") in ("interrupted", "incomplete") or not run.get("end"):
        return "void", "the attempt was interrupted", {}
    kills = kills_of(events, state, JAVA_SERVICES, run)
    if kills:
        own = {s: k for s, k in kills.items() if s in stepped}
        if own:
            return "killed", "killed at the memory limit: " + ", ".join(sorted(own)), kills
        return "outside", "killed, but not stepped: " + ", ".join(sorted(kills)), kills
    late = start_memory_services(run, JAVA_SERVICES)
    if late:
        own = [s for s in late if s in stepped]
        return ("failed" if own else "outside"), "did not start within its limit: " + ", ".join(own or late), {}
    failure = run.get("failure") if isinstance(run.get("failure"), dict) else {}
    step = failure.get("step")
    if run.get("exit_code") == 2 or (exit_code == 2 and run.get("exit_code") in (None, 2)):
        return "void", f"refused with exit 2 at step {step}", {}
    if step in PRE_MEASURE_STEPS:
        return "void", f"failed before the load at step {step}", {}
    if step in INSTRUMENT_STEPS:
        return "void", f"instrument step {step} failed", {}
    if run.get("instrument_verdict", "within") not in ("within", None):
        return "void", f"instrument verdict {run.get('instrument_verdict')}", {}
    if run.get("exit_code") == 0 and run.get("verdict") == "passed":
        return "held", None, {}
    return "failed", f"the load failed: verdict {run.get('verdict')}, exit {run.get('exit_code')}, step {step}", {}


def native_means(parsed, start_offset_s=None, end_offset_s=None):
    """{category: mean committed bytes} and the direct-buffer mean from jvmrec.parse_native's output, over the
    window [start_offset_s, end_offset_s] (seconds after the first native-memory event; None = all)."""
    def inside(row):
        return ((start_offset_s is None or row["offset_s"] >= start_offset_s)
                and (end_offset_s is None or row["offset_s"] <= end_offset_s))
    cats = {name: mean([r["committed"] for r in rows if inside(r)])
            for name, rows in (parsed.get("categories") or {}).items()}
    direct = mean([r["memory_used"] for r in parsed.get("direct_buffers") or [] if inside(r)])
    total = mean([r["committed"] for r in parsed.get("total") or [] if inside(r)])
    return {"categories": cats, "total": total, "direct_memory_used": direct}


BUDGET_ROWS = (("heap", "Java Heap"), ("class/metaspace", ("Class", "Metaspace")),
               ("thread stacks", ("Thread", "Thread Stack")),
               ("code cache", "Code"), ("GC structures", "GC"), ("Other (NIO direct buffers)", "Other"),
               ("internal", "Internal"))


def budget_table(under_load, at_exit, sampled):
    """Rows of the budget table for one service and level: (row, under load MiB, at exit MiB), then NMT totals,
    memory.current/anon/file/RSS (sampled under load) and RSS beyond NMT's committed total under load."""
    def pick(source, names):
        names = names if isinstance(names, tuple) else (names,)
        values = [source.get(n) for n in names if source.get(n) is not None]
        return sum(values) if values else None

    def mib(value):
        return None if value is None else round(value / MIB, 1)
    exit_cats = {k: (v or {}).get("committed") for k, v in (at_exit.get("categories") or {}).items()}
    named_under = [mib(pick(under_load["categories"], names)) for _label, names in BUDGET_ROWS]
    named_exit = [mib(pick(exit_cats, names)) for _label, names in BUDGET_ROWS]
    rows = [(label, under, at) for (label, _names), under, at in zip(BUDGET_ROWS, named_under, named_exit)]
    total_exit = (at_exit.get("total") or {}).get("committed")
    total_under, total_exit_mib = mib(under_load["total"]), mib(total_exit)

    def gap(total, parts):
        # other NMT categories: the committed total minus the named rows, so the rows sum to the total.
        if total is None:
            return None
        return round(total - sum(part or 0 for part in parts), 1)

    rows.append(("other NMT categories", gap(total_under, named_under), gap(total_exit_mib, named_exit)))
    rows.append(("NMT committed total", total_under, total_exit_mib))
    rows.append(("direct buffers (jdk.DirectBufferStatistics)", mib(under_load["direct_memory_used"]), None))
    for key in ("memory_current", "anon", "file", "rss"):
        rows.append((f"{key} (sampled)", mib(sampled.get(key)), None))
    beyond = None if sampled.get("rss") is None or under_load["total"] is None else sampled["rss"] - under_load["total"]
    rows.append(("RSS beyond NMT committed", mib(beyond), None))
    return rows


def memory_rows(directory):
    """{service: [row]} of an attempt's samplers/cgroup.csv.gz with the memory columns (empty fields None)."""
    lines = gzip.decompress((pathlib.Path(directory) / "samplers" / "cgroup.csv.gz").read_bytes()).decode(
        "utf-8").splitlines()
    header = lines[0].split(",")

    def num(value):
        return int(value) if value not in (None, "") else None
    rows = {}
    for line in lines[1:]:
        row = dict(zip(header, line.split(",")))
        rows.setdefault(row["service"], []).append({
            "mono_ns": int(row["mono_ns"]), **{key: num(row.get(key)) for key in (
                "memory_current", "memory_peak", "anon", "file", "rss_kib")}})
    for series in rows.values():
        series.sort(key=lambda r: r["mono_ns"])
    return rows


def sampled_means(series, start_ns, end_ns):
    """Means of memory_current, anon (if sampled), file and RSS bytes over a window of one service's cgroup rows
    (memory_rows)."""
    rows = [r for r in series if start_ns <= r["mono_ns"] <= end_ns]
    return {"memory_current": mean([r["memory_current"] for r in rows]),
            "anon": mean([r.get("anon") for r in rows]),
            "file": mean([r.get("file") for r in rows]),
            "rss": mean([r["rss_kib"] * 1024 if r.get("rss_kib") is not None else None for r in rows])}


def budget_sum_problems(table):
    """A problem when the rows before "NMT committed total" do not sum to that total (0.6 MiB, the tolerance of the
    self-test), or when the named rows exceed the total (a negative "other NMT categories": a category counted
    twice). A column whose total is missing is not checked. Rows after the total (direct buffers, sampled) are
    not part of the sum."""
    labels = [row[0] for row in table]
    if "NMT committed total" not in labels:
        return ["NMT committed total is missing"]
    index = labels.index("NMT committed total")
    problems = []
    for column, side in ((1, "under load"), (2, "at exit")):
        total = table[index][column]
        if total is None:
            continue
        other = next((row[column] for row in table[:index] if row[0] == "other NMT categories"), None)
        if other is not None and other < -0.6:
            problems.append(f"{side}: the named rows exceed the NMT committed total by {-other} MiB")
        got = sum(row[column] or 0 for row in table[:index])
        if abs(got - total) > 0.6:
            problems.append(f"{side}: rows sum to {got}, NMT committed total is {total}")
    return problems


def utc_of(text):
    """A UTC timestamp (…Z, optional fraction) as an aware datetime, or None."""
    import datetime
    try:
        moment = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
        return moment if moment.tzinfo is not None else None
    except ValueError:
        return None


def window_of(directory, shared):
    """(start, end) in monotonic ns of the attempt's hold (idle) or steady window (open). Both modes write them to
    loadgen/summary.json."""
    start, end = shared.steady_bounds(pathlib.Path(directory))
    if end <= start:
        raise ValueError(f"invalid window {start} to {end}")
    return start, end


def need(value, what):
    if value is None:
        raise ValueError(f"no {what}")
    return value


def sampled_memory(directory, shared):
    """{service: sampled means in bytes and the peak} over the attempt's window, every column present."""
    start, end = window_of(directory, shared)
    rows = memory_rows(directory)
    out = {}
    for service in JAVA_SERVICES:
        series = rows.get(service) or []
        means = sampled_means(series, start, end)
        for key, value in means.items():
            need(value, f"{key} sample of {service} in the window")
        out[service] = dict(means, peak=need(max((r["memory_peak"] for r in series if r["memory_peak"] is not None),
                                                 default=None), f"memory peak of {service}"))
    return out


def budget_of(evidence, label, directory, run, service, sampled, shared):
    """One service's budget table: native memory under load from the JFR record (derived document, bound to the stored
    record) over the attempt's window, at exit from the NMT summary, next to the sampled memory. A missing part is a
    ValueError: the attempt is then void, never published with a gap."""
    directory = pathlib.Path(directory)
    entry = (run.get("jvm_records") or {})[service]
    nmt = directory / run.get("jvm_records_dir", "jvm") / entry["nmt"]["file"]
    raw = nmt.read_bytes()
    if hashlib.sha256(raw).hexdigest() != entry["nmt"]["gzip_sha256"]:
        raise ValueError(f"{service}: the NMT record differs from run.json")
    at_exit = shared.jvmrec.parse_nmt(gzip.decompress(raw).decode("utf-8", "replace"))
    need((at_exit.get("total") or {}).get("committed"), f"NMT total at exit of {service}")
    need(((at_exit.get("categories") or {}).get("Java Heap") or {}).get("committed"), f"NMT heap at exit of {service}")
    parsed = shared.jvmrec.parse_native(shared.derived_jfr(pathlib.Path(evidence), label, service, run,
                                                           directory)["document"])
    first = shared.to_ns(need(utc_of(need(parsed.get("first_time"), f"native-memory event of {service}")), "time"))
    offset = shared.wall_minus_mono(directory)
    start, end = window_of(directory, shared)
    under = native_means(parsed, (start + offset - first) / 1e9, (end + offset - first) / 1e9)
    need(under["total"], f"native-memory total of {service} in the window")
    need(under["categories"].get("Java Heap"), f"native-memory heap of {service} in the window")
    need(under["direct_memory_used"], f"direct-buffer statistics of {service} in the window")
    table = budget_table(under, at_exit, sampled)
    wrong = budget_sum_problems(table)
    if wrong:
        raise ValueError(f"{service}: " + "; ".join(wrong))
    return [list(row) for row in table]


def load_figures(directory, run, shared):
    """{p99_ms, cpu_s_per_1000: {service: s}} of one attempt under load, over the steady window: receipt p99 from the
    interval log, and each Java service's CPU seconds per 1000 acknowledged commands."""
    directory = pathlib.Path(directory)
    warmup = int(run["parameters"]["warmup_seconds"])
    found = {}
    for name in ("ack", "receipt"):
        intervals = shared.checker.read_hlog(directory / "loadgen" / f"{name}.hlog")
        found[name] = shared.checker.figures(shared.checker.merge_window(intervals, warmup, steady=True))
    start, end = window_of(directory, shared)
    rows = shared.cgroup_rows(directory)
    acks = found["ack"]["count"]
    if not acks:
        raise ValueError("no acknowledged command in the steady window")
    return {"p99_ms": need(found["receipt"]["p99"], "receipt p99") / 1000.0,
            "cpu_s_per_1000": {s: (shared.value_at(rows[s], end, "usage_usec")
                                   - shared.value_at(rows[s], start, "usage_usec")) / 1e6 / acks * 1000
                               for s in JAVA_SERVICES}}


def figures_of(evidence, cell, label, directory, run, shared):
    """Every figure a held attempt gives, or one of READ_ERRORS."""
    memory = sampled_memory(directory, shared)
    out = {"memory": {s: {"current_mib": row["memory_current"] / MIB, "rss_mib": row["rss"] / MIB,
                          "peak_mib": row["peak"] / MIB} for s, row in memory.items()}}
    if cell["parameters"]["mode"] == "open":
        out.update(load_figures(directory, run, shared))
    if cell["p511"]["records"]:
        out["budget"] = {s: budget_of(evidence, label, directory, run, s, memory[s], shared) for s in JAVA_SERVICES}
    return out


def judge(evidence, cell, label, directory, run, events, state, exit_code, quiet_hit, shared):
    """{result, detail, kills, figures} of one attempt: the driver's and the checker's only reading of an attempt."""
    result, detail, kills = attempt_result(run, events, state, cell["p511"]["stepped"], exit_code, quiet_hit)
    figures = None
    if result == "held":
        try:
            figures = figures_of(evidence, cell, label, directory, run, shared)
        except READ_ERRORS as exc:
            what = pathlib.Path(exc.filename).name if isinstance(exc, OSError) and exc.filename else exc
            result, detail = "void", f"a record cannot be read: {type(exc).__name__}: {what}"
    return {"result": result, "detail": detail, "kills": kills, "figures": figures}


def attempt_record(directory):
    """(run.json or None, service events, service state) of an attempt directory."""
    directory = pathlib.Path(directory)
    try:
        run = read_json(directory / "run.json")
    except (OSError, ValueError):
        run = None
    try:
        state = read_json(directory / "services" / "state.json")
    except (OSError, ValueError):
        state = {}
    return run, read_jsonl(directory / "services" / "events.jsonl"), state


def quiet_voided(root, quiet_rows, label, start, end):
    """True when the quiet-window summary voids the attempt's span (java/perf/quiet.py voided_groups: a hit, a gap
    larger than three intervals, or no sample in the span). An empty span has no samples."""
    if not start or not end:
        return True
    return label in set(quiet_module(root).voided_groups(quiet_rows, [{"name": label, "start": start, "end": end}]))


def attempt_quiet(root, samples, label, start, end, raw):
    if quiet_voided(root, samples, label, start, end):
        return True
    if raw and raw.get("start") and raw.get("end"):
        return quiet_voided(root, samples, label, raw["start"], raw["end"])
    return False


_QUIET = {}


def quiet_module(root):
    key = str(pathlib.Path(root).resolve())
    if key not in _QUIET:
        _QUIET[key] = load(f"p511_quiet_{len(_QUIET)}", pathlib.Path(root) / "java" / "perf" / "quiet.py")
    return _QUIET[key]

QUIET_TAIL_S = 20      # the monitor samples every 5 s; a longer gap at an end means it did not watch the attempt


def disturbed(root, samples, label, start, end, run):
    """True when the quiet monitor saw another load during the attempt, or did not watch all of it."""
    if attempt_quiet(root, samples, label, start, end, run):
        return True
    first, last = utc_of(start), utc_of(end)
    times = [t for t in (utc_of(r.get("utc")) for r in samples) if t is not None]
    near = [t for t in times if abs((t - first).total_seconds()) <= QUIET_TAIL_S]
    tail = [t for t in times if abs((t - last).total_seconds()) <= QUIET_TAIL_S]
    return not near or not tail


# --- the schedule ----------------------------------------------------------------------------------------------------

def step_rows(rows, phase, step):
    return [r for r in rows if r["phase"] == phase["name"] and r["step"] == step]


def decide(phase, rows, steps):
    """(decisions {step: accepted|rejected}, next step or None) of one phase over its steps in order."""
    decisions = {}
    for step in steps:
        counted = [r["result"] for r in step_rows(rows, phase, step) if r["result"] in COUNTS]
        if any(result != "held" for result in counted):
            decisions[step] = "rejected"
        elif len(counted) >= phase["attempts"]:
            decisions[step] = "accepted"
        else:
            return decisions, step
        seen = list(decisions.values())
        if phase["rule"] == "first-held" and seen[-1] == "accepted":
            break
        if phase["rule"] == "first-failed" and seen[-1] == "rejected":
            break
        if phase["rule"] == "failed-after-held" and seen[-1] == "rejected" and "accepted" in seen:
            break
    return decisions, None


def steps_of(design, phase, rows):
    """The phase's steps in order. The confirm phase takes the middle accepted heap step (the larger of two middle
    ones) and then the next smaller accepted one."""
    if not phase.get("candidates_from"):
        return [s["step"] for s in phase["steps"]]
    source = next(p for p in design["phases"] if p["name"] == phase["candidates_from"])
    decisions, pending = decide(source, rows, steps_of(design, source, rows))
    if pending:
        return []
    accepted = [s["step"] for s in source["steps"] if decisions.get(s["step"]) == "accepted"]
    middle = (len(accepted) - 1) // 2
    return accepted[middle:middle + 2] if accepted else []


def next_action(design, rows, segment):
    """What the preregistered rules ask for after `rows`: {"do": "run", phase, step, cell, label}, {"do": "done"} or
    {"do": "escalate", "why"} (the segment's last attempts were all void or outside)."""
    limit = design["max_voids_in_a_row"]
    recent = [r for r in rows if r.get("segment") == segment][-limit:]
    if len(recent) == limit and all(r["result"] not in COUNTS for r in recent):
        return {"do": "escalate", "why": f"{limit} attempts in a row gave no result: {recent[-1].get('detail')}"}
    for phase in design["phases"]:
        _decisions, step = decide(phase, rows, steps_of(design, phase, rows))
        if step is not None:
            number = len(step_rows(rows, phase, step)) + 1
            return {"do": "run", "phase": phase["name"], "step": step, "cell": f"{phase['name']}.{step}",
                    "label": f"{PREFIX}{phase['name']}-{step}-t{number}"}
    return {"do": "done"}


def attempts_left(design, rows):
    """The most attempts the schedule can still ask for when none of them is void."""
    total = 0
    for phase in design["phases"]:
        source = phase.get("candidates_from")
        steps = steps_of(design, phase, rows)
        if source and not steps:
            src = next(p for p in design["phases"] if p["name"] == source)
            steps = [s["step"] for s in phase["steps"]][:2] if decide(src, rows, steps_of(design, src, rows))[1] else []
        decisions, pending = decide(phase, rows, steps)
        if pending is None and decisions:
            continue
        for step in steps:
            if step not in decisions:
                total += phase["attempts"] - sum(r["result"] == "held" for r in step_rows(rows, phase, step))
    return total


# --- flags and preregistered cell ------------------------------------------------------------------------------------
SIZE_SUFFIX = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}


def read_flags(text):
    """{flag: value} from PrintFlagsFinal text."""
    found = {}
    for line in str(text).splitlines():
        parts = line.split()
        if len(parts) >= 4 and parts[2] in ("=", ":="):
            found[parts[1]] = parts[3]
    return found


def _size(text):
    import re
    m = re.fullmatch(r"(\d+)([kKmMgG]?)", text)
    if not m:
        raise ValueError(f"not a size: {text!r}")
    return int(m.group(1)) * SIZE_SUFFIX[m.group(2).lower()]


SIZE_FLAGS = ("MaxDirectMemorySize", "ReservedCodeCacheSize", "MaxMetaspaceSize", "MaxHeapSize", "InitialHeapSize",
              "MinHeapSize", "MetaspaceSize")


def _xx_value(name, value):
    """The expected PrintFlagsFinal value of -XX:<name>=<value>: sizes in bytes, ThreadStackSize in KiB, percentages
    and other numbers as numbers, anything else (a path, a mode such as NativeMemoryTracking=summary, a recording
    option) as its text, compared as text (audit item c: never an exception)."""
    try:
        if name in SIZE_FLAGS:
            return _size(value)
        if name == "ThreadStackSize":
            return int(value)
        return float(value) if "." in value or "Percentage" in name else int(value)
    except ValueError:
        return value


def flags_set_by(options):
    """{flag: expected value} that a configuration's options set: -XX:+/-Name (true/false), -XX:Name=value (sizes in
    bytes, percentages as numbers, ThreadStackSize in KiB), -Xmx (MaxHeapSize), -Xms (InitialHeapSize and
    MinHeapSize), -Xss (ThreadStackSize in KiB). System properties (-D) set no flag."""
    out = {}
    for option in options:
        if option.startswith("-XX:+") or option.startswith("-XX:-"):
            out[option[5:]] = option[4] == "+"
        elif option.startswith("-XX:") and "=" in option:
            name, value = option[4:].split("=", 1)
            out[name] = _xx_value(name, value)
        elif option.startswith(("-Xmx", "-Xms", "-Xss")):
            try:
                size = _size(option[4:])
            except ValueError:
                continue                                  # not a size: the JVM refuses it, the probe shows that
            if option.startswith("-Xmx"):
                out["MaxHeapSize"] = size
            elif option.startswith("-Xms"):
                out["InitialHeapSize"] = out["MinHeapSize"] = size
            else:
                out["ThreadStackSize"] = size // 1024
    return out


def _flag_value(text):
    if text in ("true", "false"):
        return text == "true"
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return text


def flags_problems(directory, config_text):
    """Each Java service's PrintFlagsFinal (taken with the attempt's options and limit) against the configuration."""
    out = []
    for service in JAVA_SERVICES:
        path = pathlib.Path(directory) / f"flags-generated-{service}.txt"
        flags = read_flags(path.read_text()) if path.is_file() else {}
        if not flags:
            out.append(f"{service}: no PrintFlagsFinal record")
            continue
        for name, want in sorted(flags_set_by(config_text.split()).items()):
            seen = _flag_value(flags[name]) if name in flags else None
            same = seen is not None and (abs(float(seen) - float(want)) < 1e-6 if isinstance(want, float) or isinstance(
                seen, float) else seen == want)
            if not same:
                out.append(f"{service}: {name} is {flags.get(name)}, the configuration sets {want}")
    return out


_PERF = {}


def _load_perf(root):
    """(perfkit, variants) from the tree. Imported on first use so a check with no runs does not load them."""
    root = pathlib.Path(root or find_root()).resolve()
    if root not in _PERF:
        perf_dir = str(root / "java" / "perf")
        saved = sys.path[:]
        try:
            sys.path.insert(0, perf_dir)
            perfkit = load(f"p511_perfkit_check_{len(_PERF)}", root / "java/perf/perfkit.py")
            variants = load(f"p511_variants_check_{len(_PERF)}", root / "java/perf/variants.py")
            _PERF[root] = (perfkit, variants)
        finally:
            sys.path[:] = saved
    return _PERF[root]


def binding_problems(evidence, prereg, prereg_sha, row, run, directory, root):
    """Whether a counted attempt ran its preregistered cell."""
    perfkit, _variants = _load_perf(root)
    out = []
    try:
        perfkit._check_prereg_values(prereg, run)
    except perfkit.CheckFailed as exc:
        out.append(str(exc))
    if run.get("prereg_cell") != row["cell"]:
        out.append(f"ran cell {run.get('prereg_cell')}, not {row['cell']}")
    if run.get("prereg_sha256") != prereg_sha:
        out.append("ran under another prereg.json")
    if run.get("images_sha256") != sha256_file(pathlib.Path(evidence) / "images" / "images.json"):
        out.append("ran on another images.json")
    if run.get("label") != row["label"]:
        out.append(f"run.json names {run.get('label')}")
    out += flags_problems(directory, prereg["configs"][prereg["cells"][row["cell"]]["p511"]["config"]])
    return [f"{row['label']}: {p}" for p in out]


# --- the window ------------------------------------------------------------------------------------------------------
def yield_state(row):
    keys = ("gpu_lock_free", "other_build_lock_free", "other_worker_idle")
    count = row.get("other_containers")
    if (not all(type(row.get(key)) is bool for key in keys) or type(count) is not int or count < 0
            or not re.fullmatch(r"[0-9a-f]{64}", str(row.get("private_log_sha256")))):
        return None
    return all(row[key] for key in keys) and count == 0


def fresh_yield(row, now, rc):
    moment = utc_of(row.get("utc"))
    return (rc in (0, 3) and moment is not None and moment.tzinfo is not None
            and 0 <= (now - moment).total_seconds() <= 330 and yield_state(row) is (rc == 0))


def completed_wait(events, segment, rows, before):
    """A single four-hour hostyield invocation for this segment, including its own five-minute checks."""
    first = None
    held_until = None
    completed = False
    previous = None
    for event in events:
        action = event.get("event")
        if action not in {"marker", "marker_deleted"} and event.get("segment") != segment:
            continue
        moment = utc_of(event.get("utc"))
        if moment is None or moment.tzinfo is None:
            return False
        if moment > before:
            continue
        if previous is not None and moment < previous:
            return False
        previous = moment
        if held_until is None or moment > held_until:
            first = None
            held_until = None
        if action == "marker_deleted":
            first = held_until = None
        elif action == "marker":
            value = event.get("value") or {}
            until = utc_of(value.get("until"))
            if value.get("wp") == "P5-11" and until and until.tzinfo and until >= moment:
                held_until = until
            else:
                first = held_until = None
        elif action == "segment_start":
            # The earlier exception was only good for this as-yet unopened segment.
            return False
        elif action == "yield_wait_start" and held_until is not None:
            first = event
        elif action == "yield_wait_timeout" and first:
            start = utc_of(first["utc"])
            lo, hi = first.get("value"), event.get("value")
            if type(lo) is int and type(hi) is int and 0 <= lo < hi <= len(rows):
                samples = rows[lo:hi]
                times = [start] + [utc_of(row.get("utc")) for row in samples] + [moment]
                if ((moment - start).total_seconds() >= 4 * 3600
                        and all(yield_state(row) is False for row in samples)
                        and all(t is not None and t.tzinfo is not None for t in times)
                        and all(0 <= (b - a).total_seconds() <= 330 for a, b in zip(times, times[1:]))):
                    completed = True
            first = None
    return completed


def segments_of(events):
    """[{name, start, end}] from the window events; end is None while a segment is open."""
    out = []
    for event in events:
        if event.get("event") == "segment_start":
            out.append({"name": event.get("segment"), "start": utc_of(event["utc"]), "end": None})
        elif event.get("event") == "segment_end":
            for segment in out:
                if segment["name"] == event.get("segment") and segment["end"] is None:
                    segment["end"] = utc_of(event["utc"])
    return out


def window_problems(window, rows, prereg_sha):
    """Every attempt inside its segment and after prereg.json; every segment after a fresh host-yield check."""
    window = pathlib.Path(window)
    events = read_jsonl(window / "events.jsonl")
    segments = segments_of(events)
    out = []
    if len({s["name"] for s in segments}) != len(segments):
        out.append("a segment name is used twice")
    by_name = {s["name"]: s for s in segments}
    stamps = [utc_of(e["utc"]) for e in events if e.get("event") == "prereg" and e.get("value") == prereg_sha]
    if not stamps:
        out.append("no prereg event with prereg.json's SHA-256")
    last = None
    for row in rows:
        start, end = utc_of(row["start_utc"]), utc_of(row["end_utc"])
        segment = by_name.get(row.get("segment"))
        if start is None or end is None or end < start or (last and start < last):
            out.append(f"{row['label']}: its times are out of order")
            continue
        last = end
        if row["result"] not in COUNTS:
            continue                             # a void attempt decides nothing, wherever it ended
        if segment is None or segment["end"] is None or not segment["start"] <= start <= end <= segment["end"]:
            out.append(f"{row['label']}: outside segment {row.get('segment')}")
        if stamps and start < min(stamps):
            out.append(f"{row['label']}: started before prereg.json was written")
    doc = read_json(window / "window.json") if (window / "window.json").is_file() else {}
    for segment in segments:
        checks = [r for r in read_jsonl(window / f"hostyield-{segment['name']}.jsonl")
                  if utc_of(r.get("utc")) and utc_of(r["utc"]) <= segment["start"]]
        if not checks:
            out.append(f"segment {segment['name']}: no host-yield check before it")
        elif not fresh_yield(checks[-1], segment["start"], 0):
            stated = str((doc.get("background_load") or {}).get(segment["name"]) or "").strip()
            if not (stated and fresh_yield(checks[-1], segment["start"], 3)
                    and completed_wait(events, segment["name"], checks, segment["start"])):
                out.append(f"segment {segment['name']}: started without a yielded host")
    return out


# --- the evidence ----------------------------------------------------------------------------------------------------

def rounded(value, digits=1):
    return None if value is None else round(value, digits)


def step_summary(phase, step, cell, rows, judged, decision):
    """One ladder step: counts, who was killed, and medians over the held attempts."""
    mine = step_rows(rows, phase, step)
    held = [judged[r["label"]]["figures"] for r in mine if r["result"] == "held" and judged[r["label"]]["figures"]]
    killed = {}
    for row in mine:
        if row["result"] == "killed":
            for service in row["kills"]:
                killed[service] = killed.get(service, 0) + 1
    out = {"step": step, "config": cell["p511"]["config"], "limits_mib": cell["p511"]["limits_mib"],
           "decision": decision, "killed_services": killed,
           "attempts": {name: sum(r["result"] == name for r in mine) for name in COUNTS + ("void", "outside")},
           "memory_mib": {}, "p99_ms": None, "cpu_s_per_1000": {}}
    if held:
        for service in JAVA_SERVICES:
            out["memory_mib"][service] = {key: rounded(median(f["memory"][service][f"{key}_mib"] for f in held))
                                          for key in ("current", "rss", "peak")}
        if cell["parameters"]["mode"] == "open":
            out["p99_ms"] = rounded(median(f["p99_ms"] for f in held), 2)
            out["cpu_s_per_1000"] = {s: rounded(median(f["cpu_s_per_1000"][s] for f in held), 3)
                                     for s in JAVA_SERVICES}
    return out


def recommendation(phases, margin_mib):
    """The preregistered choice. `phases` is results' ladder summary."""
    def accepted(name):
        row = phases.get(name) or {}
        steps = {s["step"]: s for s in row.get("steps") or []}
        return steps.get(row.get("result"))
    confirm, limit = accepted("confirm"), accepted("ca-limit")
    own = limit["limits_mib"]["control-api"] if limit else None
    gateway = accepted("gw-limit")
    out = {"control_api_smallest_limit_mib": own,
           "gateway_smallest_limit_mib": gateway["limits_mib"]["gateway-a"] if gateway else None,
           "control_api_limit_with_image_heap_mib": own + margin_mib if own else None, "choice": None}
    if confirm:
        heap = int(confirm["step"][1:])
        tried = [s for name in ("heap", "confirm") for s in (phases.get(name) or {}).get("steps") or []
                 if s["step"] == confirm["step"]]
        out.update(choice="fixed-heap", heap_mib=heap, option=f"-Xmx{heap}m", share_of_256_percent=heap / 256 * 100,
                   held_attempts=sum(s["attempts"]["held"] for s in tried),
                   limits_mib={s: 256 for s in JAVA_SERVICES})
    elif own:
        out.update(choice="image-heap", heap_mib=None, option=None, held_attempts=limit["attempts"]["held"],
                   limits_mib={**{s: 256 for s in JAVA_SERVICES}, "control-api": own + margin_mib})
    return out


class Evidence:
    def __init__(self, evidence, root):
        self.e, self.root = pathlib.Path(evidence), pathlib.Path(root)
        self.window = self.e / "window"
        self.shared = common(root)
        self.problems = []
        self.judged = {}
        self.design = read_json(self.e / "design.json")
        self.prereg = read_json(self.e / "prereg.json")
        self.prereg_sha = sha256_file(self.e / "prereg.json")
        self.rows = read_jsonl(self.window / "attempts.jsonl")

    def check_prereg(self):
        mp = load("p511_mp_check", self.e / "make-prereg.py")
        add = self.problems.append
        if (self.e / "design.json").read_text() != mp.canonical(mp.DESIGN):
            add("design.json differs from make-prereg.py")
        if self.prereg.get("design_sha256") != sha256_file(self.e / "design.json"):
            add("prereg.json names another design.json")
        if self.prereg["shared_code"]["common.py"]["sha256"] != sha256_file(self.e / "common.py"):
            add("common.py differs from prereg.json")
        texts = mp.config_texts(self.prereg["sources"]["collector"]["option"],
                                self.prereg["sources"]["thread_mode"]["option"])
        if self.prereg["configs"] != texts or self.prereg["cells"] != mp.cells(mp.DESIGN, texts, self.root):
            add("prereg.json's configurations or cells differ from the design")
        if self.prereg["image_ids"] != mp.image_ids_of(self.e):
            add("prereg.json's image ids differ from images/images.json")

    def check_rows(self):
        samples = [r for path in sorted(self.window.glob("quiet-*.jsonl")) for r in read_jsonl(path)]
        for index, row in enumerate(self.rows):
            label = row["label"]
            want = next_action(self.design, self.rows[:index], row.get("segment"))
            if any(want.get(key) != row.get(key) for key in ("phase", "step", "cell", "label")):
                self.problems.append(f"{label}: the schedule asks for {want.get('label') or want['do']}")
            directory = self.e / "runs" / label
            run, events, state = attempt_record(directory)
            if run is None and not (self.window / "records" / f"{label}.json").is_file():
                self.problems.append(f"{label}: neither a published run nor a record of a missing one")
            quiet = disturbed(self.root, samples, label, row["start_utc"], row["end_utc"], run)
            found = judge(self.e, self.prereg["cells"][row["cell"]], label, directory, run, events, state,
                          row.get("exit_code"), quiet, self.shared)
            self.judged[label] = found
            if found["result"] != row["result"] or found["kills"] != (row.get("kills") or {}):
                self.problems.append(f"{label}: the ledger says {row['result']} {row.get('kills') or ''}, its record "
                                     f"gives {found['result']} {found['kills'] or ''} ({found['detail']})")
            elif row["result"] in COUNTS:
                self.problems += binding_problems(self.e, self.prereg, self.prereg_sha, row, run, directory, self.root)

    def check_files(self):
        labels = {r["label"] for r in self.rows}
        if len(labels) != len(self.rows):
            self.problems.append("a label is used twice")
        runs = {p.name for p in (self.e / "runs").glob("*")} if (self.e / "runs").is_dir() else set()
        for name in sorted(runs - labels):
            self.problems.append(f"runs/{name} is in no ledger row")
        old = {p.name for p in (self.e / "superseded").glob("*")} if (self.e / "superseded").is_dir() else set()
        started = {r["label"] for r in read_jsonl(self.window / "manifest.jsonl")}
        started |= {r["label"] for r in read_jsonl(self.window / "invocations.jsonl")}
        for name in sorted(started - labels - old):
            self.problems.append(f"{name} was started and is in no ledger row")
        self.problems += self.shared.file_problems(self.e)

    def phases(self):
        out = {}
        for phase in self.design["phases"]:
            steps = steps_of(self.design, phase, self.rows)
            decisions, pending = decide(phase, self.rows, steps)
            accepted = [s for s in steps if decisions.get(s) == "accepted"]
            if phase["rule"] == "failed-after-held":
                result = accepted
            else:
                result = accepted[-1] if accepted else None
            if pending is not None and not phase["optional"]:
                self.problems.append(f"phase {phase['name']} is not finished at step {pending}")
            out[phase["name"]] = {
                "rule": phase["rule"], "attempts_per_step": phase["attempts"], "level": phase["level"],
                "finished": pending is None, "result": result,
                "steps": [step_summary(phase, s, self.prereg["cells"][f"{phase['name']}.{s}"], self.rows, self.judged,
                                       decisions.get(s, "not finished")) for s in steps
                          if s in decisions or step_rows(self.rows, phase, s)]}
        return out

    def budgets(self):
        """{level: {limits_mib, services: {service: [[row, median under load, median at exit]]}, attempts}}."""
        out = {}
        for phase in self.design["phases"]:
            if not phase["records"]:
                continue
            decisions, _pending = decide(phase, self.rows, steps_of(self.design, phase, self.rows))
            step = next((s for s, d in decisions.items() if d == "accepted"), None)
            if step is None:
                continue
            tables = {r["label"]: self.judged[r["label"]]["figures"]["budget"] for r in step_rows(self.rows, phase, step)
                      if r["result"] == "held" and self.judged[r["label"]]["figures"]}
            services = {}
            for service in JAVA_SERVICES if tables else ():
                per_run = [table[service] for table in tables.values()]
                services[service] = [[rows[0][0], rounded(median(r[1] for r in rows)), rounded(median(
                    r[2] for r in rows))] for rows in zip(*per_run)]
            if tables:
                out[phase["level"]] = {"limits_mib": self.prereg["cells"][f"{phase['name']}.{step}"]["p511"]["limits_mib"],
                                       "services": services, "attempts": tables}
        return out

    def run(self):
        self.check_prereg()
        self.check_rows()
        self.check_files()
        self.problems += window_problems(self.window, self.rows, self.prereg_sha)
        if not self.rows:
            self.problems.append("no attempt")
        phases = self.phases()
        events = read_jsonl(self.window / "events.jsonl")
        quiet = [r for path in sorted(self.window.glob("quiet-*.jsonl")) for r in read_jsonl(path)]
        return {
            "package": "P5-11", "prereg_sha256": self.prereg_sha, "fingerprint": self.prereg["fingerprint"],
            "git_sha": self.prereg["git_sha"], "configs": self.prereg["configs"], "sources": self.prereg["sources"],
            "budget": self.budgets(), "ladders": phases,
            "recommendation": recommendation(phases, self.design["margin_mib"]),
            "kernel_memory": "not measured: the samplers do not split kernel memory out of memory.current",
            "attempts": [{key: row.get(key) for key in ("label", "cell", "result", "kills", "start_utc", "end_utc")}
                         | {"detail": cause_key(self.judged[row["label"]]["detail"], self.root)} for row in self.rows],
            "window": {"segments": [{"name": s["name"], "start": str(s["start"]), "end": str(s["end"])}
                                    for s in segments_of(events)],
                       "quiet_samples": len(quiet), "quiet_hits": sum(int(r.get("hits") or 0) for r in quiet)},
        }


# --- rendering -------------------------------------------------------------------------------------------------------
GENERATED = ("<!-- BEGIN GENERATED -->", "<!-- END GENERATED -->")


def cause_key(text, root=None):
    """A cause as compared between the ledger and the recomputation: paths left out (publish.py rewrites the
    repository root and the home directory in the ledgers, lab-run publish in run.json), white space collapsed."""
    if text is None:
        return None
    text = str(text)
    if root is not None:
        text = text.replace(str(pathlib.Path(root).resolve()), "<repo>")
    return " ".join(text.replace(str(pathlib.Path.home()), "~").split())


def table(header, rows):
    out = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    return out + ["| " + " | ".join("-" if c is None else str(c) for c in row) + " |" for row in rows]


LADDER_TITLES = {
    "ca-limit": "Smallest control-api limit with the image's own heap setting (gateways and dispatcher at 256 MiB)",
    "heap": "Fixed heap sizes with every Java service at 256 MiB",
    "confirm": "The chosen heap size again, longer",
    "gw-limit": "Smallest gateway limit with the image's own heap setting (control-api at 320 MiB)"}


def recommendation_lines(rec):
    smallest = rec["control_api_smallest_limit_mib"]
    if rec["choice"] == "fixed-heap":
        lines = [f"Recommendation: `{rec['option']}` on every Java service, every Java service at 256 MiB. "
                 f"It held {rec['held_attempts']} of {rec['held_attempts']} attempts. This heap is "
                 f"{rec['share_of_256_percent']:g} percent of the limit."]
    elif rec["choice"] == "image-heap":
        lines = [f"Recommendation: keep the image's heap setting and give control-api {rec['limits_mib']['control-api']}"
                 " MiB. The other Java services stay at 256 MiB. No fixed heap size was confirmed at 256 MiB."]
    else:
        lines = ["No recommendation: no limit and no heap size held every attempt."]
    if smallest:
        lines.append(f"With the image's own heap setting the smallest control-api limit that held every attempt is "
                     f"{smallest} MiB.")
    if rec["gateway_smallest_limit_mib"]:
        lines.append("With the image's own heap setting the smallest gateway limit that held every attempt is "
                     f"{rec['gateway_smallest_limit_mib']} MiB.")
    return lines


def render(results):
    """The generated block of the README and the document: every number comes from results.json."""
    lines = recommendation_lines(results["recommendation"])
    for level, budget in results["budget"].items():
        limits = ", ".join(f"{s} {mib}" for s, mib in budget["limits_mib"].items())
        count = len(budget["attempts"])
        lines += ["", f"### Memory of each Java service at {level}", "",
                  f"MiB, under load / at exit, median of {count} attempts. Limits in MiB: {limits}.", ""]
        services = budget["services"]
        names = [row[0] for row in services[JAVA_SERVICES[0]]]
        body = []
        for index, name in enumerate(names):
            cells = []
            for service in JAVA_SERVICES:
                _name, under, at_exit = services[service][index]
                cells.append(f"{under} / {at_exit}" if at_exit is not None else under)
            body.append([name] + cells)
        lines += table(["part"] + list(JAVA_SERVICES), body)
    if results["budget"]:
        lines += ["", "Medians of single rows do not add up exactly. Kernel memory is not measured on its own."]
    for name, title in LADDER_TITLES.items():
        ladder = results["ladders"][name]
        if not ladder["steps"]:
            lines += ["", f"### {title}", "", "Not measured."]
            continue
        lines += ["", f"### {title}", "", f"Load {ladder['level']}, {ladder['attempts_per_step']} attempts per step, a "
                  "step ends at its first killed or failed attempt."
                  + ("" if ladder["finished"] else " This ladder was not finished."), ""]
        body = []
        for step in ladder["steps"]:
            count, memory = step["attempts"], step["memory_mib"]
            limit = step["limits_mib"]
            value = {"ca-limit": f"{limit['control-api']} MiB", "gw-limit": f"{limit['gateway-a']} MiB"}.get(
                name, f"-Xmx{step['step'][1:]}m")
            body.append([value, step["decision"], count["held"], count["killed"], count["failed"],
                         count["void"] + count["outside"],
                         ", ".join(f"{s} {n}" for s, n in sorted(step["killed_services"].items())) or None,
                         " / ".join(str(memory[s]["peak"]) for s in JAVA_SERVICES) if memory else None,
                         step["p99_ms"],
                         " / ".join(str(step["cpu_s_per_1000"][s]) for s in JAVA_SERVICES)
                         if step["cpu_s_per_1000"] else None])
        lines += table(["step", "decision", "held", "killed", "failed", "repeated", "killed service",
                        "peak memory MiB (control-api / dispatcher / gateway-a / gateway-b)", "receipt p99 ms",
                        "CPU s per 1000 commands (same order)"], body)
    attempts, window = results["attempts"], results["window"]
    repeated = [a for a in attempts if a["result"] not in COUNTS]
    lines += ["", "### The window", "", f"{len(attempts)} attempts in {len(window['segments'])} exclusive segment(s), "
              f"{len(repeated)} of them void or outside and repeated. "
              f"{window['quiet_samples']} quiet-window samples with {window['quiet_hits']} hits."]
    if repeated:
        lines += [""] + table(["attempt", "result", "cause"],
                              [[a["label"], a["result"], str(a["detail"]).replace("|", "/")] for a in repeated])
    return "\n".join(lines) + "\n"


def replace_generated(text, block):
    head, sep, rest = text.partition(GENERATED[0])
    _old, sep2, tail = rest.partition(GENERATED[1])
    if not sep or not sep2 or any(text.count(marker) != 1 for marker in GENERATED):
        raise ValueError("the README has no generated block")
    return f"{head}{GENERATED[0]}\n{block}{GENERATED[1]}{tail}"


def root_above(evidence):
    for candidate in pathlib.Path(evidence).resolve().parents:
        if (candidate / "java" / "perf" / "perfkit.py").is_file():
            return candidate
    raise ValueError(f"no repository above {evidence}")


def stored_problems(evidence, results, root):
    """results.json and the README's generated block against the recomputation (only once counted runs exist)."""
    evidence = pathlib.Path(evidence)
    out = []
    stored = evidence / "results.json"
    if not stored.is_file() or read_json(stored) != results:
        out.append("results.json differs from the recomputed figures (check.py --write)")
    for path in (evidence / "README.md", root / "docs/java-port/phase5/P5-11.md"):
        if not path.is_file():
            out.append(f"{path.name}: missing generated results document")
            continue
        text = path.read_text()
        try:
            expected = replace_generated(text, render(results))
        except ValueError:
            expected = None
        if text != expected:
            out.append(f"{path.name}'s generated block differs from the recomputed figures")
    return out


def strict_result_row(row, problems, path="results"):
    """Keep unavailable non-finite figures traceable to their fields, including array indices."""
    reasons = {}

    def field(value, name):
        if isinstance(value, float) and not math.isfinite(value):
            reasons[name] = f"non-finite figure ({value})"
            problems.append(f"{path}.{name}: {reasons[name]}")
            return None
        if isinstance(value, dict):
            return strict_result_row(value, problems, f"{path}.{name}")
        if isinstance(value, (list, tuple)):
            return [field(item, f"{name}[{index}]") for index, item in enumerate(value)]
        return value

    out = {name: field(value, name) for name, value in row.items()}
    if reasons:
        out["non_finite_reasons"] = reasons
    return out


def evaluate(evidence, root=None, compare_stored=True):
    """(problems, results). Writes nothing; every exception is a problem."""
    problems, results = [], {}
    try:
        evidence = pathlib.Path(evidence)
        root = pathlib.Path(root).resolve() if root is not None else root_above(evidence)
        ev = Evidence(evidence, root)
        problems = ev.problems
        found = ev.run()
        results = json.loads(json.dumps(strict_result_row(found, problems), sort_keys=True, allow_nan=False))
        if compare_stored:
            problems.extend(stored_problems(evidence, results, root))
    except SystemExit as exc:
        problems.append(f"check stopped: {exc}")
    except Exception as exc:  # noqa: BLE001  (the entry point reports, never raises)
        problems.append(f"check failed: {type(exc).__name__}: {exc}")
    return problems, results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="check.py")
    parser.add_argument("--root", default=None)
    parser.add_argument("--write", action="store_true", help="write results.json and the README's generated block "
                                                              "(only when every check passes)")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve() if args.root else find_root()
    problems, results = evaluate(HERE, root, compare_stored=not args.write)
    if args.write and not problems:
        paths = [HERE / "README.md", root / "docs/java-port/phase5/P5-11.md"]
        try:
            updated = [replace_generated(path.read_text(), render(results)) for path in paths]
        except (OSError, ValueError) as exc:
            problems.append(str(exc))
        else:
            for path, content in zip(paths, updated):
                path.write_text(content)
            (HERE / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True, allow_nan=False) + "\n")
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
