#!/usr/bin/env python3
"""P5-8 calibration driver: runs design.json's calibration procedure one attempt at a time (level 1, then the
level-3 search; java21 and java25 interleaved) and appends every attempt, and every decided level, to the
calibration ledger (cal-steps.jsonl). The rules (next action, levels) are check.py's.

  cal.py --design E/design.json --steps window/cal-steps.jsonl --images-java21 P --images-java25 P
         --settings E/pinning.jfc --rate1 R [--cap R] --log LOGDIR [--deadline YYYY-MM-DDTHH:MMZ] [--dry-run]
         [--stop-file PATH]

exit: 0 calibration complete (every level decided), 3 escalate (stop the window), 5 deadline or stop file, 6 host
marker missing or not P5-8, 2 bad arguments. The stop file: STOP next to the ledger (the package's own stop file), or
--stop-file; either one present, no new attempt starts. Run from the repository root with FRJ_PERF_PRIVATE and
FRJ_PERF_MANIFEST exported. Each runner call's output goes to LOGDIR/<label>.out.

An attempt's kind: check.py's shared classification (held, memory, rate, host, unclassified) and, for an attempt
that held otherwise, the P5-8 rule: both gateways' JFR records cover the steady window (else kind "jfr"). A record
that cannot be read makes the attempt "unclassified", and the procedure runs it again.
"""
from __future__ import annotations

import argparse
import gzip
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
from datetime import datetime, timedelta, timezone

HERE = pathlib.Path(__file__).resolve().parent
GATEWAYS = ("gateway-a", "gateway-b")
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
    return path.is_file() and "wp=P5-8" in path.read_text().split()


def fmt(rate):
    return str(int(rate)) if float(rate).is_integer() else repr(float(rate))


def runner_argv(action, design, recording, images, steady):
    d = design["durations"]
    argv = [sys.executable, "-I", "java/loadgen/selftest/run", "open", "--side", "java", "--label", action["label"],
            "--sessions", str(action["sessions"]), "--rate", fmt(action["rate"]), "--warmup", str(d["warmup_seconds"]),
            "--steady", str(steady), "--timeout-ms", str(d["timeout_ms"]),
            "--pre-idle-seconds", str(d["pre_idle_seconds"])]
    if action["gateway_mem_limit_mib"] != LAB_MIB:
        argv += ["--gateway-mem-limit-mib", str(action["gateway_mem_limit_mib"])]
    if action["control_api_mem_limit_mib"] != LAB_MIB:
        argv += ["--control-api-mem-limit-mib", str(action["control_api_mem_limit_mib"])]
    for service in GATEWAYS:
        argv += ["--java-opts", f"{service}={recording}"]
    return argv + ["--images", images[action["variant"]]]


def append(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
    print(json.dumps(row, sort_keys=True), flush=True)


def pinned_documents(common, directory, run):
    """{gateway: jfr print document} of the attempt's gateway JFR records (pinned events and heartbeats)."""
    out = {}
    jvmrec = common.jvmrec
    for gateway in GATEWAYS:
        item = ((run.get("jvm_records") or {}).get(gateway) or {}).get("jfr")
        if not item:
            raise ValueError(f"{gateway} has no JFR record")
        packed = directory / run.get("jvm_records_dir", "jvm") / item["file"]
        plain = directory / f".{gateway}.jfr"
        plain.write_bytes(gzip.decompress(packed.read_bytes()))
        try:
            out[gateway], _version = jvmrec.jfr_print(plain, events=("jdk.VirtualThreadPinned",
                                                                      "jdk.JavaThreadStatistics"))
        finally:
            plain.unlink()
    return out


def classify(check, directory, run, sessions):
    """(kind, killed, cause) with the P5-8 rules on top of the shared classification."""
    kind, killed, cause = check.classify(directory, run, sessions)
    if kind != "held":
        return kind, killed, cause
    try:
        check.raw_figures(directory, run)
        docs = pinned_documents(check.common, directory, run)
        start, end = check.common.steady_bounds(directory)
        shift = check.common.wall_minus_mono(directory)
        for document in docs.values():
            check.pinned_figures(document, start + shift, end + shift)
    except Exception as exc:  # noqa: BLE001 - jvmrec's own error types included: the attempt runs again
        return "unclassified", [], f"read-out: {type(exc).__name__}: {exc}"
    problems = [f"{g}: {p}" for g, doc in docs.items()
                if (p := check.span_problem(doc, start + shift, end + shift))]
    if problems:
        return "jfr", [], "; ".join(problems)
    return "held", [], None


def run_attempt(check, action, argv, log, steps, root, run=subprocess.run):
    out = log / f"{action['label']}.out"
    out.parent.mkdir(parents=True, exist_ok=True)
    started = utc_now()
    with out.open("w") as handle:
        handle.write(" ".join(argv) + "\n")
        handle.flush()
        code = run(argv, cwd=str(root), stdout=handle, stderr=subprocess.STDOUT).returncode
    directory = root / "build" / "perf" / action["label"]
    row = {k: action[k] for k in ("phase", "variant", "step", "label", "sessions", "rate", "gateway_mem_limit_mib",
                                  "control_api_mem_limit_mib")}
    row.update({"try": action["attempt"], "exit_code": code, "start_utc": started, "end_utc": utc_now()})
    if not (directory / "run.json").is_file():
        lines = [line for line in out.read_text(errors="replace").splitlines() if line.strip()]
        row.update(held=False, kind="unclassified", killed=[],
                   cause=f"no attempt directory: {lines[-1] if lines else ''}")
    else:
        try:
            record = json.loads((directory / "run.json").read_text())
        except ValueError:
            record = {}
        kind, killed, cause = classify(check, directory, record, action["sessions"])
        row.update(held=kind == "held", kind=kind, killed=killed, cause=cause)
    append(steps, row)
    return row


def main(argv=None, run=subprocess.run, now=None):
    parser = argparse.ArgumentParser(prog="cal.py")
    parser.add_argument("--design", required=True)
    parser.add_argument("--steps", required=True)
    parser.add_argument("--images-java21", required=True)
    parser.add_argument("--images-java25", required=True)
    parser.add_argument("--settings", required=True)
    parser.add_argument("--rate1", type=float, required=True)
    parser.add_argument("--cap", type=float, default=None)
    parser.add_argument("--log", required=True)
    parser.add_argument("--deadline", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--root", default=".")
    parser.add_argument("--stop-file", default="")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve()
    os.environ.setdefault("P58_ROOT", str(root))
    check = load("p58_check_cal", HERE / "check.py")
    design = json.loads(pathlib.Path(args.design).read_text())
    settings_rel = pathlib.Path(args.settings).resolve().relative_to(root).as_posix()
    recording = check.prereg_tool.recording_options(root, settings_rel)
    images = {"java21": args.images_java21, "java25": args.images_java25}
    steps = pathlib.Path(args.steps)
    log = pathlib.Path(args.log)
    stops = [steps.parent / "STOP"] + ([pathlib.Path(args.stop_file)] if args.stop_file else [])
    deadline = (datetime.strptime(args.deadline, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)
                if args.deadline else None)
    rate1 = int(args.rate1) if args.rate1.is_integer() else args.rate1
    while True:
        rows = check.common.read_jsonl(steps) if steps.is_file() else []
        action = check.next_action(rows, rate1, args.cap)
        if action["action"] == "escalate":
            print(f"escalate: {action['reason']}")
            return 3
        if action["action"] == "done":
            print("calibration complete")
            return 0
        if action["action"] == "level":
            row = {k: v for k, v in action.items() if k != "action"}
            row["utc"] = utc_now()
            if args.dry_run:
                print(json.dumps(row, sort_keys=True))
                return 0
            append(steps, row)
            continue
        steady = check.prereg_tool.steady_seconds(action["rate"])
        argv_run = runner_argv(action, design, recording, images, steady)
        if args.dry_run:
            print(json.dumps(action, sort_keys=True))
            print(" ".join(argv_run))
            return 0
        if any(stop.exists() for stop in stops):
            print("stop file present")
            return 5
        current = (now or (lambda: datetime.now(timezone.utc)))()
        if deadline and current + timedelta(seconds=steady + 90 + 300) > deadline:
            print(f"deadline: {action['label']} would end after it")
            return 5
        if not marker_ok():
            print("host marker missing or not P5-8")
            return 6
        run_attempt(check, action, argv_run, log, steps, root, run=run)


if __name__ == "__main__":
    sys.exit(main())
