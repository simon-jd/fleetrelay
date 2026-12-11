#!/usr/bin/env python3
"""P5-7 calibration driver: runs design.json's calibration procedure one action at a time (p128, c100, the
calibration sweeps, the fit limit) and appends every attempt, every calibration sweep and every decision to the
calibration ledger (cal-steps.jsonl). The rules (next action, decisions) are check.py's.

  cal.py --steps window/cal-steps.jsonl --images IMAGES --log LOGDIR [--deadline YYYY-MM-DDTHH:MMZ] [--dry-run]

exit: 0 calibration complete, 3 escalate (stop the window), 5 deadline or stop file, 6 host marker missing or not
P5-7, 2 bad arguments. Run from the repository root with FRJ_PERF_PRIVATE and FRJ_PERF_MANIFEST exported. Each
runner call's output goes to LOGDIR/<label>.out.

An attempt's kind: held, memory (killed at or exited on its memory limit, or did not start within it), pids (streams
refused while connecting), rate (timeouts or the load generator beyond its limits), void1a (an unmet item 1a
expectation), host (host interference), unclassified. A calibration sweep's levels are read as check.py reads a
counted sweep's (P5-7 AM3, check.read_sweep): a memory kill at a level the runner held stops the sweep there
(AM3.4) and held_sessions is the level below it (the runner's own value stays as runner_held_sessions). Its
stop_kind: thread-model (the stopping level broke for memory, pids, CPU, errors or latency), jvm-records (AM3.3: the
runner could not read a JVM recording with the load metrics within the level rule; the sweep runs again), host,
void1a or unclassified; `beyond` lists the levels at or below the stop whose load-generator beyond counts (AM3.1:
not beside a break on one of the four Java services' memory limit or a stream refusal (RESOURCE_EXHAUSTED
"stream thread limit reached"); a reconnection alone is no refusal; AM3.2: not in the warm-up only); `outside`
names a service outside the four Java services killed on the memory limit at a level up to the stop (AM3.1, AM2.1:
the next action escalates); `noted` lists every level read apart, for P5-7.md.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
RUNNER = "java/loadgen/selftest/run"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def utc_now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def marker_ok():
    cfg_path = os.environ.get("FRJ_PERF_PRIVATE")
    if not cfg_path:
        return False
    cfg = json.loads(pathlib.Path(cfg_path).read_text())
    path = pathlib.Path(cfg.get("host_marker", ""))
    return path.is_file() and "wp=P5-7" in path.read_text().split()


def fmt(value):
    return str(int(value)) if float(value).is_integer() else repr(float(value))


def common_args(check, action, recording):
    """The options every calibration call carries: the mode on all four services, the pids override (absent at the
    lab's 128), the item 1a prefixes and the expectations of this mode at this pids.max, the memory limits (each only when it is not the lab's 256 MiB; P5-7 AM2.1 steps the dispatcher's too)."""
    tool = check.prereg_tool
    argv = []
    for service in tool.GROUP_SERVICES:
        argv += ["--java-opts", f"{service}={tool.mode_value(action['mode'], recording)}"]
    if action["pids_limit"] != tool.LAB_PIDS:
        argv += ["--pids-limit", str(action["pids_limit"])]
    for prefix in tool.THREAD_PREFIXES:
        argv += ["--thread-prefix", prefix]
    c = tool.budget(action["pids_limit"])[0] if action["mode"] == "platform" else 0
    for gateway in tool.GATEWAYS:
        argv += ["--expect", f"cgroup_root.{gateway}=0::/", "--expect", f"threads.{gateway}.grpc-pt-={c}"]
    for key, flag in (("gateway_mem_limit_mib", "--gateway-mem-limit-mib"),
                      ("control_api_mem_limit_mib", "--control-api-mem-limit-mib"),
                      ("dispatcher_mem_limit_mib", "--dispatcher-mem-limit-mib")):
        if action.get(key, tool.LAB_MIB) != tool.LAB_MIB:
            argv += [flag, str(action[key])]
    return argv


def runner_argv(check, action, images, recording):
    tool = check.prereg_tool
    d = tool.DURATIONS
    py = [sys.executable, "-I", RUNNER]
    if action["phase"] in ("p128", "c100"):
        rate = tool.level_rate(action["sessions"], tool.RATE_PER_SESSION)
        argv = py + ["open", "--side", "java", "--label", action["label"], "--sessions", str(action["sessions"]),
                     "--rate", fmt(rate), "--warmup", str(d["warmup_seconds"]), "--steady", str(d["steady_seconds"]),
                     "--timeout-ms", str(d["timeout_ms"]), "--pre-idle-seconds", str(d["pre_idle_seconds"])]
        argv += common_args(check, action, None)
    elif action["phase"] == "csw":
        argv = py + ["sweep", "--side", "java", "--label-prefix", action["label_prefix"],
                     "--schedule", ",".join(str(n) for n in tool.SCHEDULE), "--threshold-us", str(tool.THRESHOLD_US),
                     "--metric", tool.METRIC, "--rate-per-session", repr(action["rate_per_session"]),
                     "--warmup", str(d["warmup_seconds"]), "--steady", str(d["steady_seconds"]),
                     "--timeout-ms", str(d["timeout_ms"]), "--pre-idle-seconds", str(d["pre_idle_seconds"])]
        argv += common_args(check, action, recording)
    else:
        argv = py + ["idle", "--side", "java", "--label", action["label"], "--sessions", str(action["sessions"]),
                     "--duration", str(d["hold_seconds"]), "--pre-idle-seconds", str(d["pre_idle_seconds"])]
        argv += common_args(check, action, None)
    return argv + ["--images", images]


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
    print(json.dumps(row, sort_keys=True), flush=True)


def classify_attempt(check, directory, run, sessions, open_loop=True):
    """(kind, killed, cause) of one p128, c100 or fit attempt (see the module doc)."""
    common = check.common
    problems = []
    if run.get("void") and "item 1a" in str(run.get("void_reason")):
        return "void1a", [], run.get("void_reason")
    if run.get("verdict") != "passed" or run.get("exit_code") != 0:
        failure = run.get("failure") or {}
        problems.append(f"runner {run.get('verdict')} exit {run.get('exit_code')}: {failure.get('step', '')} "
                        f"{failure.get('error', '')}".strip())
    summary = common.loadgen_summary(directory) if directory.joinpath("loadgen").is_dir() else None
    if open_loop and run.get("instrument_verdict") != "within":
        problems.append(f"instrument_verdict {run.get('instrument_verdict')}")
    if summary is not None:
        if summary.get("void") or summary.get("failure"):
            problems.append(f"loadgen: {summary.get('void_reason') or summary.get('failure')}")
        counts = summary.get("counts") or {}
        for key in ("timeouts", "receipt_less_failures", "reconnects"):
            if int(counts.get(key) or 0):
                problems.append(f"{counts[key]} {key}")
    elif sessions:
        problems.append("no loadgen summary")
    killed = sorted(common.memory_killed(directory)) if (directory / "services").is_dir() else []
    events = common.service_events(directory) if (directory / "services" / "events.jsonl").is_file() else []
    if killed:
        problems.append(f"killed at or exited on the memory limit: {', '.join(killed)}")
    if [e for e in events if e.get("service") not in killed]:
        problems.append("service events")
    if not problems:
        return "held", [], None
    cause = "; ".join(problems)
    if killed:
        return "memory", killed, cause
    starting = common.start_failures(directory, run)
    from_state = common.setup_state_memory(run) if (run.get("failure") or {}).get("step") == "setup" else []
    if (starting or from_state) and not common.signatures.find_signature(directory):
        return "memory", sorted(set(starting) | set(from_state)), cause
    refused, _detail = check.refused_streams(directory) if summary is not None else (False, None)
    if refused:
        return "pids", [], cause
    if int(((summary or {}).get("counts") or {}).get("timeouts") or 0) or run.get("instrument_verdict") == "beyond":
        return "rate", [], cause
    if common.signatures.find_signature(directory):
        return "host", [], cause
    return "unclassified", [], cause


def threads_of(run):
    return {service: (row or {}).get("threads")
            for service, row in (((run.get("jvm_checks") or {}).get("services")) or {}).items()}


def run_attempt(check, action, argv, log, steps, root, run=subprocess.run):
    out = log / f"{action['label']}.out"
    out.parent.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    with out.open("w") as handle:
        handle.write(" ".join(argv) + "\n")
        handle.flush()
        code = run(argv, cwd=str(root), stdout=handle, stderr=subprocess.STDOUT).returncode
    directory = root / "build" / "perf" / action["label"]
    row = {k: action[k] for k in ("phase", "mode", "label", "sessions", "pids_limit", "gateway_mem_limit_mib",
                                  "control_api_mem_limit_mib", "dispatcher_mem_limit_mib") if k in action}
    for key in ("count", "step"):
        if key in action:
            row[key] = action[key]
    row.update({"try": action["attempt"], "exit_code": code, "start_utc": started, "end_utc": utc_now()})
    if not (directory / "run.json").is_file():
        lines = [line for line in out.read_text(errors="replace").splitlines() if line.strip()]
        row.update(held=False, kind="unclassified", killed=[], cause=f"no attempt directory: {lines[-1] if lines else ''}")
    else:
        record = json.loads((directory / "run.json").read_text())
        kind, killed, cause = classify_attempt(check, directory, record, action["sessions"],
                                               open_loop=action["phase"] != "fit")
        row.update(held=kind == "held", kind=kind, killed=killed, cause=cause, threads=threads_of(record))
    append(steps, row)
    return row


def run_sweep(check, action, argv, log, steps, root, run=subprocess.run):
    """One calibration sweep: the runner's sweep.json decision read under P5-7 AM3 (check.read_sweep), the levels
    whose load-generator beyond counts, and the stopping level's kind (check.sweep_stop_kind)."""
    prefix = action["label_prefix"]
    out = log / f"{prefix}sweep.out"
    out.parent.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    with out.open("w") as handle:
        handle.write(" ".join(argv) + "\n")
        handle.flush()
        code = run(argv, cwd=str(root), stdout=handle, stderr=subprocess.STDOUT).returncode
    row = {k: action[k] for k in ("phase", "mode", "halvings", "label_prefix", "rate_per_session", "pids_limit",
                                  "gateway_mem_limit_mib", "control_api_mem_limit_mib", "dispatcher_mem_limit_mib")
           if k in action}
    row.update({"try": action["attempt"], "exit_code": code, "start_utc": started, "end_utc": utc_now()})
    decision = root / "build" / "perf" / f"{prefix}sweep.json"
    if not decision.is_file():
        row.update(stop_kind="unclassified", cause="no sweep decision", labels=[], beyond=[])
        append(steps, row)
        return row
    result = json.loads(decision.read_text())
    # P5-7 AM3: the levels are read as check.py reads a counted sweep's (read_sweep): a memory kill at a level the
    # runner held stops the sweep there (AM3.4); beyond lists only the levels whose beyond counts (AM3.1, AM3.2);
    # outside names a service outside the four Java services killed on the memory limit (next_action escalates);
    # a stop on a failed JVM recording read is kind jvm-records and runs again (AM3.3)
    levels = []
    for level in result["levels"]:
        directory = root / "build" / "perf" / level["label"]
        record = json.loads((directory / "run.json").read_text()) if (directory / "run.json").is_file() else {}
        levels.append(dict(level, directory=str(directory), run=record))
    read = check.read_sweep(levels)
    stop = read["stop"]
    stop_dir = root / "build" / "perf" / stop["label"] if stop else None
    stop_run = next((level["run"] for level in levels if stop and level["label"] == stop["label"]), None)
    stop_kind, cause = check.sweep_stop_kind(stop, stop_dir, stop_run, action["mode"], action["pids_limit"])
    labels = [level["label"] for level in result["levels"]]
    counted = [level["label"] for level in read["levels"] if not level.get("after_break")]
    top = counted[-1] if counted else None
    row.update(held_sessions=read["held_sessions"], runner_held_sessions=result.get("held_sessions"),
               lower_bound=read["lower_bound"], stop_label=stop["label"] if stop else None, stop_kind=stop_kind,
               cause=cause, labels=labels, beyond=read["beyond"], top_beyond=top in read["beyond"],
               outside=read["outside"], noted=read["noted"])
    append(steps, row)
    return row


def main(argv=None, run=subprocess.run, now=None):
    parser = argparse.ArgumentParser(prog="cal.py")
    parser.add_argument("--steps", required=True)
    parser.add_argument("--images", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--deadline", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve()
    os.environ.setdefault("P57_ROOT", str(root))
    check = load("p57_check_cal", HERE / "check.py")
    tool = check.prereg_tool
    # P5-7 AM1.6: calibration sweeps record what the counted sweeps record (JFR only when the tree has no reading
    # after the measurement).
    recording = tool.sweep_recording(tool.design_for(tool.thread_source(root)), root)
    steps = pathlib.Path(args.steps)
    log = pathlib.Path(args.log)
    stop = steps.parent / "STOP"
    deadline = (datetime.strptime(args.deadline, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
                if args.deadline else None)
    while True:
        rows = check.common.read_jsonl(steps) if steps.is_file() else []
        action = check.next_action(rows)
        if action["action"] == "escalate":
            if not args.dry_run:
                append(steps, {"kind": "escalate", "reason": action["reason"], "utc": utc_now()})
            print(f"escalate: {action['reason']}")
            return 3
        if action["action"] == "done":
            print("calibration complete")
            return 0
        if action["action"] == "decision":
            row = {k: v for k, v in action.items() if k != "action"}
            row["utc"] = utc_now()
            if args.dry_run:
                print(json.dumps(row, sort_keys=True))
                return 0
            append(steps, row)
            continue
        argv_run = runner_argv(check, action, args.images, recording)
        if args.dry_run:
            print(json.dumps(action, sort_keys=True))
            print(" ".join(argv_run))
            return 0
        if stop.exists():
            print("stop file present")
            return 5
        d = check.prereg_tool.DURATIONS
        per_level = d["pre_idle_seconds"] + d["warmup_seconds"] + d["steady_seconds"] + 150
        need = per_level * (len(check.prereg_tool.SCHEDULE) if action["phase"] == "csw" else 1)
        current = (now or (lambda: datetime.now(timezone.utc)))()
        if deadline and current + timedelta(seconds=need) > deadline:
            print(f"deadline: {action.get('label') or action.get('label_prefix')} would end after it")
            return 5
        if not marker_ok():
            print("host marker missing or not P5-7")
            return 6
        if action["phase"] == "csw":
            run_sweep(check, action, argv_run, log, steps, root, run=run)
        else:
            run_attempt(check, action, argv_run, log, steps, root, run=run)


if __name__ == "__main__":
    sys.exit(main())
