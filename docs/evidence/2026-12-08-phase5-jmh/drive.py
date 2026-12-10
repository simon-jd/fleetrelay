#!/usr/bin/env python3
"""Window driver of the JMH measurement (P5-10): calibration and counted attempts through the frozen runner.

  drive.py cal     --evidence E --window W --log LOG --deadline UTC [--root R]
  drive.py counted --evidence E --window W --log LOG --deadline UTC [--root R]
  drive.py status  --evidence E --window W [--root R]

Both loops ask check.py's procedure for the next attempt (next_cal_action / next_counted_action), run
`java/benchmarks/run` for it, classify the attempt from its records exactly as check.py will after publishing, and
append one row (cal: W/cal-steps.jsonl, counted: W/counted.jsonl). A set whose calibration ends (held, or held-last
at the last step with its calibration-unstable rows: P5-10 AM3) gets one `held` row. A quiet-window hit inside an attempt (W/quiet-*.jsonl,
read QUIET_SETTLE_S after the attempt ends) voids it. Exit 0 when the loop is complete, 3 on an escalation, 5 at the
deadline (rerun in the next segment), 2 on a driver error. Runner output goes to LOG (private, never committed).
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
QUIET_SETTLE_S = 20


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def append(path, row):
    with open(path, "a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def runner_argv(label, params, revs, prereg=None):
    argv = [sys.executable, "-I", "java/benchmarks/run", "--label", label, "--params", str(params), "--a", revs["A"]]
    if prereg is not None:
        argv += ["--prereg", str(prereg)]
    if "B" in revs:
        argv += ["--b", revs["B"]]
    return argv


def run_attempt(root, label, params, revs, log, prereg=None):
    """Run one attempt; (start, end, exit code)."""
    log.mkdir(parents=True, exist_ok=True)
    start = utc_now()
    with open(log / f"{label}.out", "wb") as out:
        code = subprocess.run(runner_argv(label, params, revs, prereg), cwd=str(root), stdout=out,
                              stderr=subprocess.STDOUT).returncode
    return start, utc_now(), code


def quiet_rows(window):
    rows = []
    for path in sorted(pathlib.Path(window).glob("quiet-*.jsonl")):
        rows += [json.loads(l) for l in path.read_text().splitlines() if l.strip()]
    return rows


def voided(check, root, window, name, start, end):
    time.sleep(QUIET_SETTLE_S)
    return name in set(check.load_quiet(root).voided_groups(quiet_rows(window), [{"name": name, "start": start,
                                                                                  "end": end}]))


def attempt_record(root, label):
    directory = root / "build" / "perf" / label
    run = directory / "run.json"
    return directory, (json.loads(run.read_text()) if run.is_file() else None)


def rows_of(path):
    path = pathlib.Path(path)
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.is_file() else []


def past(deadline):
    return datetime.datetime.now(datetime.timezone.utc) >= datetime.datetime.fromisoformat(
        deadline.replace("Z", "+00:00"))


def held_row(set_name, action):
    """The ledger row that ends a set's calibration: held, or held-last with the calibration-unstable rows check.py
    recomputed from the last-step attempts (P5-10 AM3.1, AM3.2); make-prereg.py carries it into prereg.json."""
    return {"kind": "held", "set": set_name, "step": action["step"], "outcome": action["action"],
            "attempts": action.get("attempts", []), "calibration_unstable": action.get("calibration_unstable", []),
            "spread": action.get("spread", {}), "utc": utc_now()}


def calibration(args, check, design, prereg_commits, root):
    steps = pathlib.Path(args.window) / "cal-steps.jsonl"
    while True:
        rows = rows_of(steps)
        pending = None
        for set_name in design["sets"]:
            action = check.next_cal_action(design, rows, set_name, records=lambda label: attempt_record(root, label))
            if action["action"] in check.HELD:
                if not any(r.get("kind") == "held" and r.get("set") == set_name for r in rows):
                    append(steps, held_row(set_name, action))
                    print(f"calibration {set_name}: {action['action']} at step {action['step']}")
                continue
            if action["action"] in ("escalate", "error"):
                print(f"calibration {set_name}: {action}")
                return 3
            pending = (set_name, action)
            break
        if pending is None:
            print("calibration complete")
            return 0
        if past(args.deadline):
            return 5
        set_name, action = pending
        params = pathlib.Path(args.evidence) / action["params"]
        start, end, code = run_attempt(root, action["label"], params, {"A": prereg_commits["A"]},
                                       pathlib.Path(args.log) / "cal")
        directory, run = attempt_record(root, action["label"])
        if run is None:
            result, details = "failed", [f"no run.json (runner exit {code})"]
        else:
            result, details = check.cal_result(directory, run, design)
            start, end = run.get("start", start), run.get("end", end)
        if result != "escalate" and voided(check, root, args.window, action["label"], start, end):
            result = "void"
        append(steps, {"kind": "attempt", "set": set_name, "step": action["step"], "try": action["try"],
                       "label": action["label"], "start_utc": start, "end_utc": end, "exit_code": code,
                       "result": result, "details": details})
        print(f"{action['label']}: {result}")


def counted_statuses(check, design, root, window):
    """{(cell, pair): [status, ...]} from W/counted.jsonl (the rows this driver wrote)."""
    out = {}
    for row in rows_of(pathlib.Path(window) / "counted.jsonl"):
        out.setdefault((row["cell"], row["pair"]), []).append(row["status"])
    return out


def counted(args, check, design, prereg, root):
    path = pathlib.Path(args.window) / "counted.jsonl"
    while True:
        action = check.next_counted_action(design, counted_statuses(check, design, root, args.window))
        if action["action"] == "done":
            print("counted runs complete")
            return 0
        if action["action"] == "escalate":
            print(f"counted: {action}")
            return 3
        if past(args.deadline):
            return 5
        cell = prereg["cells"][action["cell"]]
        params = pathlib.Path(args.evidence) / action["params"]
        start, end, code = run_attempt(root, action["label"], params, cell["revs"], pathlib.Path(args.log) / "counted",
                                       prereg=pathlib.Path(args.evidence) / "prereg.json")
        directory, run = attempt_record(root, action["label"])
        if run is None:
            status, causes = "failed", [f"no run.json (runner exit {code})"]
        else:
            status, causes, _rows = check.classify(directory, run, design)
            start, end = run.get("start", start), run.get("end", end)
        if voided(check, root, args.window, action["label"], start, end):
            status = {"valid": "void", "timing": "void"}.get(status, status)
            causes = causes + ["quiet window"]
        elif status == "timing":
            status = "sanity"
        append(path, {"cell": action["cell"], "pair": action["pair"], "try": action["try"], "label": action["label"],
                      "start_utc": start, "end_utc": end, "exit_code": code, "status": status, "causes": causes})
        print(f"{action['label']}: {status}")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="drive.py")
    parser.add_argument("mode", choices=("cal", "counted", "status"))
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--window", required=True)
    parser.add_argument("--log", default=None)
    parser.add_argument("--deadline", default="2999-01-01T00:00Z")
    parser.add_argument("--root", default=".")
    parser.add_argument("--a", default=None, help="calibration only, before prereg.json exists: commit A")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve()
    os.environ.setdefault("P510_ROOT", str(root))
    check = load("p510_check_drive", pathlib.Path(args.evidence) / "check.py")
    design = json.loads((pathlib.Path(args.evidence) / "design.json").read_text())
    if args.mode == "cal":
        if not args.a:
            print("drive.py cal needs --a (P5-5's parent)", file=sys.stderr)
            return 2
        return calibration(args, check, design, {"A": args.a}, root)
    prereg = json.loads((pathlib.Path(args.evidence) / "prereg.json").read_text())
    if args.mode == "counted":
        return counted(args, check, design, prereg, root)
    statuses = counted_statuses(check, design, root, args.window)
    print(json.dumps({f"{c}-p{k}": v for (c, k), v in sorted(statuses.items())}, sort_keys=True))
    print(json.dumps(check.next_counted_action(design, statuses), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
