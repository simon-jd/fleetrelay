#!/usr/bin/env python3
"""P5-6 calibration driver: runs the calibration procedure of design.json one attempt at a time and appends every
attempt to the calibration ledger (cal-steps.jsonl), then the two-CPU decision row, then the two-CPU cell's steps
when the decision needs them.

  cal.py --design E/design.json --steps window/cal-steps.jsonl --images IMAGES.json --log LOGDIR
         [--deadline YYYY-MM-DDTHH:MMZ] [--max-attempts N] [--dry-run]

exit: 0 calibration complete (held; the decision row written), 3 escalate (stop the window), 5 deadline, stop file
or --max-attempts reached before the next attempt, 6 host marker missing or not P5-6, 2 bad arguments.
Run from the repository root with FRJ_PERF_PRIVATE and FRJ_PERF_MANIFEST exported. Each runner call's output goes to
LOGDIR/<label>.out. The rules (next step, classification, two-CPU decision) are check.py's, so the driver and the
published check agree; --dry-run prints the next action and exits 0.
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
GROUP = ("control-api", "gateway-a", "gateway-b")
LAB_MIB = 256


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
    return path.is_file() and "wp=P5-6" in path.read_text().split()


def runner_argv(action, design, recording, images, arms):
    d = design["durations"]
    steady = steady_seconds(action["rate"], d["min_counted_commands"])
    argv = [sys.executable, "-I", "java/loadgen/selftest/run", "open", "--side", "java", "--label", action["label"],
            "--sessions", str(design["sessions"]), "--rate", fmt(action["rate"]), "--warmup", str(d["warmup_seconds"]),
            "--steady", str(steady), "--timeout-ms", str(d["timeout_ms"]),
            "--pre-idle-seconds", str(d["pre_idle_seconds"])]
    if action["gateway_mem_limit_mib"] != LAB_MIB:
        argv += ["--gateway-mem-limit-mib", str(action["gateway_mem_limit_mib"])]
    if action["control_api_mem_limit_mib"] != LAB_MIB:
        argv += ["--control-api-mem-limit-mib", str(action["control_api_mem_limit_mib"])]
    if action["dispatcher_mem_limit_mib"] != LAB_MIB:
        argv += ["--dispatcher-mem-limit-mib", str(action["dispatcher_mem_limit_mib"])]
    if action["gateway_cpus"] != 1:
        argv += ["--gateway-cpus", str(action["gateway_cpus"])]
    value = f"{design['arms'][action['arm']]} {recording}"
    for service in GROUP:
        argv += ["--java-opts", f"{service}={value}"]
    for flag in design["experiment_parameters"]:
        argv += ["--experiment-parameter", flag]
    return argv + ["--images", images]


def fmt(rate):
    return str(int(rate)) if float(rate).is_integer() else repr(float(rate))


def steady_seconds(rate, minimum):
    import math
    return int(math.ceil(math.ceil(round(minimum / rate, 9)) / 10.0) * 10)


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
    print(json.dumps(row, sort_keys=True), flush=True)


def run_attempt(check, action, argv, log, steps, root, run=subprocess.run):
    out = log / f"{action['label']}.out"
    out.parent.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    with out.open("w") as handle:
        handle.write(" ".join(argv) + "\n")
        handle.flush()
        code = run(argv, cwd=str(root), stdout=handle, stderr=subprocess.STDOUT).returncode
    directory = root / "build" / "perf" / action["label"]
    row = {k: action[k] for k in ("cal_cell", "arm", "step", "label") + tuple(check.PARAM_KEYS)}
    row.update({"try": action["attempt"], "exit_code": code, "start_utc": started, "end_utc": utc_now()})
    if not (directory / "run.json").is_file():
        lines = [line for line in out.read_text(errors="replace").splitlines() if line.strip()]
        row.update(held=False, kind="refused", killed=[], cause=f"no attempt directory: {lines[-1] if lines else ''}")
    else:
        kind, killed, cause = check.classify(directory, json.loads((directory / "run.json").read_text()),
                                             action["sessions"])
        row.update(held=kind == "held", kind=kind, killed=killed, cause=cause)
        state = check.setup_state(json.loads((directory / "run.json").read_text()))
        if state:
            row["setup_state"] = state
    append(steps, row)
    return row


def main(argv=None, run=subprocess.run, now=None):
    parser = argparse.ArgumentParser(prog="cal.py")
    parser.add_argument("--design", required=True)
    parser.add_argument("--steps", required=True)
    parser.add_argument("--images", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--deadline", default=None)
    parser.add_argument("--max-attempts", type=int, default=None)
    parser.add_argument("--minutes-per-attempt", type=float, default=7.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve()
    os.environ.setdefault("P56_ROOT", str(root))
    check = load("p56_check_cal", HERE / "check.py")
    prereg_tool = load("p56_make_prereg", HERE / "make-prereg.py")
    design = json.loads(pathlib.Path(args.design).read_text())
    recording = prereg_tool.recording_options(root, {k: design["records"][k] for k in
                                                     ("kinds", "gc_filecount", "gc_filesize_mib", "jfr_maxsize_mib",
                                                      "settings")})
    steps = pathlib.Path(args.steps)
    log = pathlib.Path(args.log)
    stop = steps.parent / "STOP"
    deadline = None
    if args.deadline:
        deadline = datetime.strptime(args.deadline, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
    ran = 0
    while True:
        rows = check.read_jsonl(steps)
        decisions = [r for r in rows if r.get("kind") == "two-cpu-decision"]
        cal_cell = "2c" if decisions and decisions[0]["needed"] else "1c"
        action = check.next_action(design, rows, cal_cell)
        if action["action"] == "escalate":
            print(f"escalate: {action['reason']}")
            return 3
        if action["action"] == "held":
            if cal_cell == "1c" and not decisions:
                attempts = {r["label"]: root / "build" / "perf" / r["label"] for r in rows if r.get("label")}
                decision = check.two_cpu_decision(design, rows, attempts)
                decision["utc"] = utc_now()
                if args.dry_run:
                    print(json.dumps(decision, sort_keys=True))
                    return 0
                append(steps, decision)
                if decision["escalate"]:
                    print("escalate: two-CPU gateways and a two-CPU control-api would both be needed")
                    return 3
                continue
            print(f"calibration complete: {json.dumps(action, sort_keys=True)}")
            return 0
        action["sessions"] = design["sessions"]
        argv_run = runner_argv(action, design, recording, args.images, check.cal_arms(cal_cell))
        if args.dry_run:
            print(json.dumps(action, sort_keys=True))
            print(" ".join(argv_run))
            return 0
        if stop.exists():
            print("stop file present")
            return 5
        if args.max_attempts is not None and ran >= args.max_attempts:
            print(f"--max-attempts {args.max_attempts} reached; next: {action['label']}")
            return 5
        current = (now or (lambda: datetime.now(timezone.utc)))()
        steady = steady_seconds(action["rate"], design["durations"]["min_counted_commands"])
        minutes = max(args.minutes_per_attempt, (steady + 90 + 120) / 60.0)
        if deadline and current + timedelta(minutes=minutes) > deadline:
            print(f"deadline: {action['label']} would end after it")
            return 5
        if not marker_ok():
            print("host marker missing or not P5-6")
            return 6
        run_attempt(check, action, argv_run, log, steps, root, run=run)
        ran += 1


if __name__ == "__main__":
    sys.exit(main())
