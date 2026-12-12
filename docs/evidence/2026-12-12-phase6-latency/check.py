#!/usr/bin/env python3
"""Check the evidence of the latency and cache comparison (P6-2) and recompute every published number from raw files.

  python3 -B check.py [--root REPO] [--write]

The evidence directory is this file's directory. common.py is a copy of P5-6's evidence check.py (sampler reading,
file checks); prereg.json records its SHA-256. The hop rows are joined again by java/perf/hops.py and the reads are
read again by java/perf/cachereads.py. What is recomputed here:

  attempts   every row of window/attempts.jsonl is judged again from its published record. A quiet-window hit is read
             before a failure, so a disturbed attempt never counts.
  schedule   the rows are replayed: each one must be the attempt the preregistered schedule asks for next.
  binding    each held attempt ran its preregistered cell on the recorded images.
  window     each held attempt lies inside a segment that started after a fresh host check, after prereg.json.
  numbers    the hops, the comparisons and the decisions (results.json and the generated blocks).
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
PREFIX = "p6-2-"
JAVA_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
READ_ERRORS = (OSError, EOFError, KeyError, IndexError, TypeError, ValueError, AttributeError, ZeroDivisionError,
               StopIteration, AssertionError)
PRE_MEASURE_STEPS = ("setup", "cpuset-check", "flags-check", "prereg")
INSTRUMENT_STEPS = ("jvm-checks", "jvm-records")
QUIET_TAIL_S = 20      # the monitor samples every 5 s; a longer gap at an end means it did not watch the attempt
GENERATED = ("<!-- BEGIN GENERATED -->", "<!-- END GENERATED -->")
_COMMON = {}
_QUIET = {}


def find_root():
    env = os.environ.get("P62_ROOT")
    if "--root" in sys.argv:
        env = sys.argv[sys.argv.index("--root") + 1]
    if env:
        return pathlib.Path(env).resolve()
    for candidate in HERE.parents:
        if (candidate / "java" / "perf" / "perfkit.py").is_file():
            return candidate
    raise SystemExit("cannot find the repository: give --root or P62_ROOT")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def common(root):
    """The shared rules: common.py (P5-6's evidence check.py, SHA-256 in prereg.json), loaded against the tree at
    root (its parsers: checker, jvmrec, quiet, lab_signatures)."""
    key = str(pathlib.Path(root).resolve())
    if key not in _COMMON:
        # The frozen parser accepts --root. Supply it for this import and restore the caller's argument list.
        argv = sys.argv
        try:
            sys.argv = [str(HERE / "common.py"), "--root", key]
            _COMMON[key] = load(f"p62_common_{len(_COMMON)}", HERE / "common.py")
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


def quiet_module(root):
    key = str(pathlib.Path(root).resolve())
    if key not in _QUIET:
        _QUIET[key] = load(f"p62_quiet_{len(_QUIET)}", pathlib.Path(root) / "java" / "perf" / "quiet.py")
    return _QUIET[key]


def disturbed(root, samples, label, start, end, run):
    """True when the quiet monitor saw another load during the attempt, or did not watch all of it."""
    if attempt_quiet(root, samples, label, start, end, run):
        return True
    first, last = utc_of(start), utc_of(end)
    times = [t for t in (utc_of(r.get("utc")) for r in samples) if t is not None]
    near = [t for t in times if abs((t - first).total_seconds()) <= QUIET_TAIL_S]
    tail = [t for t in times if abs((t - last).total_seconds()) <= QUIET_TAIL_S]
    return not near or not tail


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
            if value.get("wp") == "P6-2" and until and until.tzinfo and until >= moment:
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


def cause_key(text, root=None):
    """A cause as compared between the ledger and the recomputation: paths left out (publish.py rewrites the
    repository root and the home directory in the ledgers, lab-run publish in run.json), white space collapsed."""
    if text is None:
        return None
    text = str(text)
    if root is not None:
        text = text.replace(str(pathlib.Path(root).resolve()), "<repo>")
    return " ".join(text.replace(str(pathlib.Path.home()), "~").split())


def replace_generated(text, block):
    head, sep, rest = text.partition(GENERATED[0])
    _old, sep2, tail = rest.partition(GENERATED[1])
    if not sep or not sep2 or any(text.count(marker) != 1 for marker in GENERATED):
        raise ValueError("the README has no generated block")
    return f"{head}{GENERATED[0]}\n{block}{GENERATED[1]}{tail}"


# --- one attempt -----------------------------------------------------------------------------------------------------
WHOLE = "intended_us_to_ack_status_us"
STATS = ("p50", "p99")
CPU_SERVICES = JAVA_SERVICES + ("postgres",)


def nearest_rank(values, percent):
    return values[math.ceil(len(values) * percent / 100) - 1] if values else None


def perf_module(root, name):
    """java/perf/<name>.py of the tree."""
    key = (str(root), name)
    if key not in _MODULES:
        saved = sys.path[:]
        sys.path.insert(0, str(pathlib.Path(root) / "java" / "perf"))
        try:
            _MODULES[key] = load(f"p62_{name}_{len(_MODULES)}", pathlib.Path(root) / "java" / "perf" / f"{name}.py")
        finally:
            sys.path[:] = saved
    return _MODULES[key]


_MODULES = {}


def cpu_seconds(directory, shared, start, end):
    rows = shared.cgroup_rows(pathlib.Path(directory))
    return {s: (shared.value_at(rows[s], end, "usage_usec") - shared.value_at(rows[s], start, "usage_usec")) / 1e6
            for s in CPU_SERVICES}


def command_figures(directory, run, shared, root):
    """The hops of every command of the steady window, joined again from the stored rows and the client's records."""
    directory = pathlib.Path(directory)
    hops = perf_module(root, "hops")
    perf_module(root, "methodtrace").require_countable(run)
    clients = hops.client_rows(directory / "loadgen" / "per-command.csv.gz", read_json(directory / "loadgen" / "summary.json"))
    raw = gzip.decompress((directory / "hop-db.jsonl.gz").read_bytes()).decode("utf-8")
    rows = hops.derive(raw, clients)
    if hops.render(rows) != gzip.decompress((directory / "hops.csv.gz").read_bytes()).decode("utf-8"):
        raise ValueError("hops.csv.gz differs from the stored rows")
    steady = [r for r in rows if r["window"] == "steady"]
    segments = {}
    for start, end in (*hops.SEGMENTS, ("intended_us", "ack_status_us")):
        values = sorted(r[end] - r[start] for r in steady if r[start] is not None and r[end] is not None)
        segments[f"{start}_to_{end}"] = {**{name: nearest_rank(values, int(name[1:])) for name in STATS},
                                         "missing": len(steady) - len(values)}
    done = segments[WHOLE]["missing"]
    if not steady or done > len(steady) / 100:
        raise ValueError(f"{done} of {len(steady)} commands of the steady window have no final status")
    start, end = window_of(directory, shared)
    cpu = cpu_seconds(directory, shared, start, end)
    return {"commands": len(steady), "unfinished": done, "segments_us": segments,
            "cpu_s_per_1000": {s: v / (len(steady) - done) * 1000 for s, v in cpu.items()}}


def read_figures(directory, root):
    """Read latency, scans and transactions of the steady window from cachereads' own reading of the raw files."""
    reads = perf_module(root, "cachereads")
    checked = reads.check_result(pathlib.Path(directory) / "loadgen")
    if checked.problems or checked.beyond_instrument:
        raise ValueError("; ".join(checked.problems + checked.beyond_instrument))
    found = reads.figures(pathlib.Path(directory) / "loadgen")["steady"]
    if found["reads"]["errors"]:
        raise ValueError(f"failed reads: {found['reads']['errors']}")
    out = {"reads": found["reads"]["succeeded"], "hit_rate": found["hit_rate"],
           "read_us": {name: found["latency_us"][name] for name in STATS},
           "scans": found["commands_primary_key_scans"], "transactions_per_second": found["transactions_per_second"]}
    if "observers" in found:
        out["terminal_us"] = {name: found["observers"]["terminal_us"][name] for name in STATS}
    return out


def control_api_memory(directory):
    """Median of control-api's sampled memory over the attempt's last minute of samples, MiB."""
    lines = gzip.decompress((pathlib.Path(directory) / "samplers" / "cgroup.csv.gz").read_bytes()).decode().splitlines()
    header = lines[0].split(",")
    rows = [dict(zip(header, line.split(","))) for line in lines[1:]]
    rows = [(int(r["mono_ns"]), int(r["memory_current"])) for r in rows if r["service"] == "control-api"]
    last = max(t for t, _v in rows)
    return statistics.median(v for t, v in rows if t >= last - 60e9) / MIB


def judge(cell, directory, run, events, state, exit_code, quiet_hit, shared, root):
    """{result, detail, kills, figures} of one attempt: the driver's and the checker's only reading of an attempt."""
    result, detail, kills = attempt_result(run, events, state, JAVA_SERVICES, exit_code, quiet_hit)
    result = "failed" if result in ("killed", "outside") else result
    figures = None
    if result == "held":
        try:
            if cell["parameters"]["mode"] == "open":
                figures = command_figures(directory, run, shared, root)
            else:
                figures = dict(read_figures(directory, root), control_api_mib=control_api_memory(directory))
        except READ_ERRORS as exc:
            what = pathlib.Path(exc.filename).name if isinstance(exc, OSError) and exc.filename else exc
            result, detail = "void", f"a record cannot be read: {type(exc).__name__}: {what}"
    return {"result": result, "detail": detail, "kills": kills, "figures": figures}


# --- the schedule ----------------------------------------------------------------------------------------------------
def places(design):
    """Every place of the schedule in order: (experiment, block, variant)."""
    return [(e["name"], index, variant) for e in design["experiments"] for index, block in enumerate(e["blocks"])
            for variant in block]


def place_rows(rows, place):
    return [r for r in rows if (r["experiment"], r["block"], r["variant"]) == place]


def next_action(design, rows, segment):
    """What the schedule asks for after `rows`: the first place without a held attempt."""
    limit = design["max_failed_in_a_row"]
    recent = [r for r in rows if r.get("segment") == segment][-limit:]
    if len(recent) == limit and all(r["result"] != "held" for r in recent):
        return {"do": "escalate", "why": f"{limit} attempts in a row did not hold: {recent[-1].get('detail')}"}
    for place in places(design):
        tried = place_rows(rows, place)
        if not any(r["result"] == "held" for r in tried):
            name, block, variant = place
            return {"do": "run", "experiment": name, "block": block, "variant": variant, "cell": f"{name}.{variant}",
                    "label": f"{PREFIX}{name}-b{block}-{variant}-t{len(tried) + 1}"}
    return {"do": "done"}


def attempts_left(design, rows):
    return sum(not any(r["result"] == "held" for r in place_rows(rows, place)) for place in places(design))


# --- binding and window ----------------------------------------------------------------------------------------------
def binding_problems(evidence, prereg, prereg_sha, row, run, root):
    """Whether a held attempt ran its preregistered cell, on the recorded images, with exactly its switches."""
    perfkit = perf_module(root, "perfkit")
    out = []
    try:
        perfkit._check_prereg_values(prereg, run)
    except perfkit.CheckFailed as exc:
        out.append(str(exc))
    for key, want in (("prereg_cell", row["cell"]), ("prereg_sha256", prereg_sha), ("label", row["label"]),
                      ("images_sha256", sha256_file(pathlib.Path(evidence) / "images" / "images.json"))):
        if run.get(key) != want:
            out.append(f"{key} is {run.get(key)}")
    return [f"{row['label']}: {p}" for p in out]


def window_problems(window, rows, prereg_sha):
    """Held attempts lie inside their segment and after prereg.json, one after the other."""
    events = read_jsonl(pathlib.Path(window) / "events.jsonl")
    segments, out = segments_of(events), []
    by_name = {s["name"]: s for s in segments}
    if len(by_name) != len(segments):
        out.append("a segment name is used twice")
    stamps = [utc_of(e["utc"]) for e in events if e.get("event") == "prereg" and e.get("value") == prereg_sha]
    if not stamps:
        out.append("no prereg event with prereg.json's SHA-256")
    for segment in segments:
        summary = read_jsonl(pathlib.Path(window) / f"hostyield-{segment['name']}.jsonl")
        checks = [r for r in summary if utc_of(r.get("utc")) and utc_of(r["utc"]) <= segment["start"]]
        rc = 3 if background_load(window, segment["name"]) else 0
        if not checks or not fresh_yield(checks[-1], segment["start"], rc):
            out.append(f"segment {segment['name']}: no fresh host check before its start")
    last = None
    for row in rows:
        start, end = utc_of(row["start_utc"]), utc_of(row["end_utc"])
        segment = by_name.get(row.get("segment"))
        if start is None or end is None or end < start or (last and start < last):
            out.append(f"{row['label']}: its times are out of order")
            continue
        last = end
        if row["result"] != "held":
            continue
        if segment is None or segment["end"] is None or not segment["start"] <= start <= end <= segment["end"]:
            out.append(f"{row['label']}: outside segment {row.get('segment')}")
        if stamps and start < min(stamps):
            out.append(f"{row['label']}: started before prereg.json was written")
    return out


def background_load(window, segment):
    path = pathlib.Path(window) / "window.json"
    return ((read_json(path).get("background_load") or {}).get(segment) or "").strip() if path.is_file() else ""


# --- the comparison --------------------------------------------------------------------------------------------------
def figure(figures, path):
    for key in path:
        figures = figures[key]
    return figures


def total_cpu(figures):
    return sum(figures["cpu_s_per_1000"].values())


def statistics_of(experiment):
    """{name: how to read it from an attempt's figures} of one experiment."""
    if experiment["parameters"]["mode"] == "open":
        segments = (WHOLE, "created_us_to_routed_us", "routed_us_to_published_us", "published_us_to_receipt_us",
                    "ack_sent_us_to_ack_status_us")
        out = {f"{segment}.{stat}": (lambda f, s=segment, p=stat: f["segments_us"][s][p] / 1000)
               for segment in segments for stat in STATS}
        out["cpu_s_per_1000"] = total_cpu
        return out
    out = {f"read.{stat}": (lambda f, p=stat: f["read_us"][p] / 1000) for stat in STATS}
    out["scans"] = lambda f: f["scans"]
    out["transactions_per_second"] = lambda f: f["transactions_per_second"]
    out["control_api_mib"] = lambda f: f["control_api_mib"]
    if experiment["parameters"].get("observers"):
        out.update({f"terminal.{stat}": (lambda f, p=stat: f["terminal_us"][p] / 1000) for stat in STATS})
    return out


def compare(off, on):
    """The rule of design.json for one statistic. `off` is [(off1, off2)] and `on` the variant, per block."""
    noise = max(abs(b - a) for a, b in off)
    differences = [value - (a + b) / 2 for (a, b), value in zip(off, on)]
    middle = statistics.median(differences)
    verdict = "within noise"
    if abs(middle) > noise:
        if all(d < 0 for d in differences):
            verdict = "lower"
        elif all(d > 0 for d in differences):
            verdict = "higher"
    return {"off": statistics.median(v for pair in off for v in pair), "on": statistics.median(on),
            "difference": middle, "differences": differences, "noise": noise, "verdict": verdict}


def comparisons(design, held):
    """{experiment: {variant: {statistic: compare()}}}; held is {place: figures}."""
    out = {}
    for experiment in design["experiments"]:
        name, count = experiment["name"], len(experiment["blocks"])
        out[name] = {}
        variants = [v for v in design["variants"] if v not in ("off1", "off2") and v in experiment["blocks"][0]]
        for variant in variants:
            out[name][variant] = {
                stat: compare([(read(held[name, b, "off1"]), read(held[name, b, "off2"])) for b in range(count)],
                              [read(held[name, b, variant]) for b in range(count)])
                for stat, read in statistics_of(experiment).items()}
    return out


def decisions(design, compared, rows):
    """{candidate: {keep, reasons}} by design.json's keep rules."""
    out = {}
    for name in ("wake", "keepalive", "reclaim", "cache"):
        failed = [r["label"] for r in rows if r["variant"] in (name, *(("all",) if name != "cache" else ()))
                  and r["result"] == "failed"]
        good, bad = [], [f"failed attempts: {', '.join(failed)}"] if failed else []

        def look(experiment, statistic, wants_lower=False):
            verdict = compared[experiment][name][statistic]["verdict"]
            if verdict == "lower" and wants_lower:
                good.append(f"{experiment}: {statistic} is lower")
            if verdict == "higher":
                bad.append(f"{experiment}: {statistic} is higher")
        if name == "cache":
            for stat in ("read.p50", "read.p99", "scans"):
                look("reads", stat, wants_lower=True)
            for stat in ("read.p50", "read.p99", "terminal.p50", "terminal.p99"):
                look("consoles", stat)
        else:
            for stat in STATS:
                look("c50", f"{design['targets'][name]}.{stat}", wants_lower=True)
            for experiment in ("c50", "c100") if name == "wake" else ("c50",):
                for stat in (*(f"{WHOLE}.{p}" for p in STATS), "cpu_s_per_1000"):
                    look(experiment, stat)
        if not good:
            bad.append("nothing it targets is lower beyond the noise")
        out[name] = {"keep": bool(good) and not bad, "for": good, "against": bad}
    return out


# --- the evidence ----------------------------------------------------------------------------------------------------
class Evidence:
    def __init__(self, evidence, root):
        self.e, self.root = pathlib.Path(evidence), pathlib.Path(root)
        self.window, self.shared, self.problems = self.e / "window", common(root), []
        self.design, self.prereg = read_json(self.e / "design.json"), read_json(self.e / "prereg.json")
        self.prereg_sha = sha256_file(self.e / "prereg.json")
        self.rows, self.held = read_jsonl(self.window / "attempts.jsonl"), {}

    def check_prereg(self):
        mp, add = load("p62_mp_check", self.e / "make-prereg.py"), self.problems.append
        if (self.e / "design.json").read_text() != mp.canonical(mp.DESIGN):
            add("design.json differs from make-prereg.py")
        if self.prereg.get("design_sha256") != sha256_file(self.e / "design.json"):
            add("prereg.json names another design.json")
        if self.prereg["shared_code"]["common.py"]["sha256"] != sha256_file(self.e / "common.py"):
            add("common.py differs from prereg.json")
        if self.prereg["cells"] != mp.cells(self.root):
            add("prereg.json's cells differ from the design")
        if self.prereg["image_ids"] != mp.image_ids_of(self.e):
            add("prereg.json's image ids differ from images/images.json")

    def check_rows(self):
        samples = [r for path in sorted(self.window.glob("quiet-*.jsonl")) for r in read_jsonl(path)]
        for index, row in enumerate(self.rows):
            label = row["label"]
            want = next_action(self.design, self.rows[:index], row.get("segment"))
            if any(want.get(key) != row.get(key) for key in ("experiment", "block", "variant", "cell", "label")):
                self.problems.append(f"{label}: the schedule asks for {want.get('label') or want['do']}")
            directory = self.e / "runs" / label
            run, events, state = attempt_record(directory)
            if run is None and not (self.window / "records" / f"{label}.json").is_file():
                self.problems.append(f"{label}: neither a published run nor a record of a missing one")
            quiet = disturbed(self.root, samples, label, row["start_utc"], row["end_utc"], run)
            found = judge(self.prereg["cells"][row["cell"]], directory, run, events, state, row.get("exit_code"), quiet,
                          self.shared, self.root)
            row["detail"] = cause_key(found["detail"], self.root)
            if found["result"] != row["result"]:
                self.problems.append(f"{label}: the ledger says {row['result']}, its record gives {found['result']} "
                                     f"({found['detail']})")
            elif row["result"] == "held":
                self.held[row["experiment"], row["block"], row["variant"]] = found["figures"]
                self.problems += binding_problems(self.e, self.prereg, self.prereg_sha, row, run, self.root)

    def check_files(self):
        labels = {r["label"] for r in self.rows}
        if len(labels) != len(self.rows):
            self.problems.append("a label is used twice")
        for name in sorted(p.name for p in (self.e / "runs").glob("*") if p.name not in labels):
            self.problems.append(f"runs/{name} is in no ledger row")
        started = {r["label"] for name in ("manifest", "invocations") for r in read_jsonl(self.window / f"{name}.jsonl")}
        for name in sorted(started - labels - {p.name for p in (self.e / "superseded").glob("*")}):
            self.problems.append(f"{name} was started and is in no ledger row")
        self.problems += self.shared.file_problems(self.e)

    def run(self):
        self.check_prereg()
        self.check_rows()
        self.check_files()
        self.problems += window_problems(self.window, self.rows, self.prereg_sha)
        missing = [place for place in places(self.design) if place not in self.held]
        if missing:
            raise ValueError(f"{len(missing)} places of the schedule have no held attempt, the first is {missing[0]}")
        compared = comparisons(self.design, self.held)
        baseline = {e["name"]: self.baseline(e["name"]) for e in self.design["experiments"]
                    if e["parameters"]["mode"] == "open"}
        quiet = [r for path in sorted(self.window.glob("quiet-*.jsonl")) for r in read_jsonl(path)]
        return {
            "package": "P6-2", "prereg_sha256": self.prereg_sha, "fingerprint": self.prereg["fingerprint"],
            "git_sha": self.prereg["git_sha"], "image_options": self.prereg["image_options"],
            "comparisons": compared, "decisions": decisions(self.design, compared, self.rows), "baseline": baseline,
            "hit_rate": [self.held["reads", b, v]["hit_rate"] for b in range(len(self.blocks("reads")))
                         for v in ("off1", "off2", "cache")],
            "attempts": [{key: row.get(key) for key in ("label", "cell", "result", "detail", "start_utc", "end_utc")}
                         for row in self.rows],
            "window": {"segments": [{"name": s["name"], "start": str(s["start"]), "end": str(s["end"]),
                                     "background_load": background_load(self.window, s["name"]) or None}
                                    for s in segments_of(read_jsonl(self.window / "events.jsonl"))],
                       "quiet_samples": len(quiet), "quiet_hits": sum(int(r.get("hits") or 0) for r in quiet)}}

    def blocks(self, name):
        return next(e["blocks"] for e in self.design["experiments"] if e["name"] == name)

    def baseline(self, name):
        """The hops without any switch: the median over the off attempts of each attempt's p50 and p99, in ms."""
        runs = [figures for (experiment, _b, variant), figures in self.held.items()
                if experiment == name and variant in ("off1", "off2")]
        return {"attempts": len(runs), "commands": sum(r["commands"] for r in runs),
                "segments_ms": {segment: {stat: statistics.median(r["segments_us"][segment][stat] for r in runs) / 1000
                                          for stat in STATS} for segment in runs[0]["segments_us"]}}


# --- rendering -------------------------------------------------------------------------------------------------------
HOPS = (("intended_us_to_sent_us", "due time to REST call"), ("sent_us_to_created_us", "REST call to created"),
        ("created_us_to_routed_us", "created to routed (the dispatcher's scan)"),
        ("routed_us_to_published_us", "routed to published in Redis"),
        ("published_us_to_receipt_us", "published to received by the device"),
        ("receipt_us_to_ack_sent_us", "received to acknowledgement sent"),
        ("ack_sent_us_to_ack_status_us", "acknowledgement sent to final status stored"),
        (WHOLE, "whole path: due time to final status stored"))
NAMES = {"wake": "wake on commit", "keepalive": "pooled callbacks", "reclaim": "reclaim off the read path",
         "all": "all three", "cache": "terminal-status cache"}
STAT_NAMES = {f"{WHOLE}": "whole path", "created_us_to_routed_us": "created to routed",
              "routed_us_to_published_us": "routed to published", "published_us_to_receipt_us": "published to received",
              "ack_sent_us_to_ack_status_us": "acknowledgement to status", "read": "read", "terminal": "console status"}


def number(value):
    if value is None:
        return "-"
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:.1f}" if abs(value) >= 10 else f"{value:.2f}"


def signed(value):
    return ("+" if value > 0 else "") + number(value)


def stat_name(stat):
    special = {"cpu_s_per_1000": "CPU s per 1,000 commands, Java services and PostgreSQL",
               "scans": "primary-key scans of commands in the window", "transactions_per_second":
               "database transactions per second", "control_api_mib": "control-api memory, MiB"}
    if stat in special:
        return special[stat]
    segment, percentile = stat.rsplit(".", 1)
    return f"{STAT_NAMES[segment]} {percentile}, ms"


def render(results):
    out = ["### Where the time goes without any switch", ""]
    for name, rate in (("c50", 50), ("c100", 100)):
        base = results["baseline"][name]
        out += [f"{rate} commands per second, 1,000 sessions. Median of {base['attempts']} runs, {base['commands']:,} "
                "commands.", "", "| hop | p50, ms | p99, ms |", "|---|---|---|"]
        out += [f"| {text} | {number(base['segments_ms'][key]['p50'])} | {number(base['segments_ms'][key]['p99'])} |"
                for key, text in HOPS] + [""]
    titles = {"c50": "The candidates at 50 commands per second", "c100": "Wake on commit at 100 commands per second",
              "reads": "The cache under repeated reads of 1,000 finished commands, 200 per second",
              "consoles": "The cache with 1,000 consoles beside the reads"}
    for name, title in titles.items():
        out += [f"### {title}", "", "| switch | figure | off | on | difference | noise | verdict |",
                "|---|---|---|---|---|---|---|"]
        for variant, stats in results["comparisons"][name].items():
            out += [f"| {NAMES[variant]} | {stat_name(stat)} | {number(c['off'])} | {number(c['on'])} | "
                    f"{signed(c['difference'])} | {number(c['noise'])} | {c['verdict']} |" for stat, c in stats.items()]
        out.append("")
    out += ["### Decisions by the preregistered rule", "", "| candidate | kept | for | against |", "|---|---|---|---|"]
    for name, row in results["decisions"].items():
        text = [("; ".join(stat_phrase(item) for item in row[side]) or "-") for side in ("for", "against")]
        out.append(f"| {NAMES[name]} | {'yes' if row['keep'] else 'no'} | {text[0]} | {text[1]} |")
    held = sum(r["result"] == "held" for r in results["attempts"])
    others = [r for r in results["attempts"] if r["result"] != "held"]
    window = results["window"]
    out += ["", "### The window", "", f"{held} held attempts in {len(window['segments'])} exclusive segment(s). "
            f"{len(others)} other attempt(s){':' if others else '.'}"]
    out += [f"- `{r['label']}`: {r['result']}, {r['detail']}" for r in others]
    out += [f"- Background load of {s['name']}: {s['background_load']}" for s in window["segments"] if s["background_load"]]
    out += [f"{window['quiet_samples']} quiet-window samples with {window['quiet_hits']} hits.", ""]
    return "\n".join(out)


def stat_phrase(item):
    head, sep, rest = item.partition(": ")
    stat = rest.split(" is ")[0]
    if not sep or head == "failed attempts" or " is " not in rest:
        return item
    return f"{head}: {stat_name(stat)} {rest.split(' is ')[1]}"


DOC = "docs/java-port/phase6/P6-2.md"


def stored_problems(evidence, results, root):
    out = []
    stored = pathlib.Path(evidence) / "results.json"
    if not stored.is_file() or read_json(stored) != results:
        out.append("results.json differs from the recomputed figures (check.py --write)")
    for path in (pathlib.Path(evidence) / "README.md", pathlib.Path(root) / DOC):
        try:
            if path.read_text() != replace_generated(path.read_text(), render(results)):
                out.append(f"{path.name}'s generated block differs from the recomputed figures")
        except (OSError, ValueError) as exc:
            out.append(f"{path.name}: {exc}")
    return out


def rounded(value):
    """Figures with six significant digits, so a stored result compares equal on every machine."""
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [rounded(v) for v in value]
    return float(f"{value:.6g}") if isinstance(value, float) else value


def evaluate(evidence, root, compare_stored=True):
    """(problems, results). Writes nothing; every exception is a problem."""
    problems, results = [], {}
    try:
        ev = Evidence(evidence, root)
        problems = ev.problems
        results = json.loads(json.dumps(rounded(ev.run()), sort_keys=True, allow_nan=False))
        if compare_stored:
            problems.extend(stored_problems(evidence, results, root))
    except Exception as exc:  # noqa: BLE001  (the entry point reports, never raises)
        problems.append(f"check failed: {type(exc).__name__}: {exc}")
    return problems, results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="check.py")
    parser.add_argument("--root", default=None)
    parser.add_argument("--write", action="store_true",
                        help="write results.json and the generated blocks (only when every check passes)")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve() if args.root else find_root()
    problems, results = evaluate(HERE, root, compare_stored=not args.write)
    if args.write and not problems:
        paths = [HERE / "README.md", root / DOC]
        for path, text in [(p, replace_generated(p.read_text(), render(results))) for p in paths]:
            path.write_text(text)
        (HERE / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True, allow_nan=False) + "\n")
    for p in problems:
        print(p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
