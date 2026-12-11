#!/usr/bin/env python3
"""Window driver of the container-memory measurement (P5-11).

  drive.py --evidence E --window W --log LOG --segment NAME --deadline UTC [--root R] [--stop-file F]
           [--progress F] [--pid-file F]

It asks check.py for the next attempt of the preregistered schedule, runs it, judges it with check.py's own reading
and appends one row to W/attempts.jsonl, until the schedule is done. Nothing is decided here. An attempt that an
earlier driver left without a row (a crash, a stop) is judged from its record first.

Exit codes: 0 schedule done, 3 three attempts in a row gave no result, 5 the deadline passed or a stop was asked for.
A stop file ends the driver after the running attempt; SIGTERM or SIGINT also interrupts the running attempt (the
runner takes its stack down, and the attempt is void and repeated later).
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import json
import os
import pathlib
import signal
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
QUIET_SETTLE_S = 20      # the quiet monitor samples every 5 s; its samples must cover the attempt's end
OVERRIDE_FLAGS = (("control_api_mem_limit_mib", "--control-api-mem-limit-mib"),
                  ("dispatcher_mem_limit_mib", "--dispatcher-mem-limit-mib"),
                  ("gateway_mem_limit_mib", "--gateway-mem-limit-mib"))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check = load("p511_check_drive", HERE / "check.py")
publish = load("p511_publish_drive", HERE / "publish.py")


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def append(path, row):
    with open(path, "a") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


def argv_of(label, images, cell_name, cell, prereg_path, experiment_parameters):
    """The runner's command line for one attempt: exactly the cell's parameters, options and memory overrides."""
    params, overrides = cell["parameters"], cell["overrides"]
    argv = [sys.executable, "-B", "java/loadgen/selftest/run", params["mode"], "--label", label, "--side", "java",
            "--images", images, "--sessions", str(params["sessions"])]
    if params["mode"] == "open":
        argv += ["--rate", str(params["rate"]), "--warmup", str(params["warmup_seconds"]),
                 "--steady", str(params["steady_seconds"])]
    else:
        argv += ["--duration", str(params["duration_seconds"])]
    for service, text in sorted(overrides["java_opts_append"].items()):
        argv += ["--java-opts", f"{service}={text}"]
    for key, flag in OVERRIDE_FLAGS:
        if overrides.get(key) is not None:
            argv += [flag, str(overrides[key])]
    for name in experiment_parameters:
        argv += ["--experiment-parameter", name]
    return argv + ["--prereg", prereg_path, "--cell", cell_name]


class Driver:
    def __init__(self, args):
        self.root = pathlib.Path(args.root).resolve()
        self.e = (self.root / args.evidence).resolve()
        self.window, self.log = pathlib.Path(args.window), pathlib.Path(args.log)
        self.segment, self.deadline = args.segment, check.utc_of(args.deadline)
        if self.deadline is None:
            raise SystemExit(f"not a UTC time: {args.deadline}")
        self.stop_file = pathlib.Path(args.stop_file) if args.stop_file else None
        self.progress_file = pathlib.Path(args.progress) if args.progress else None
        self.pid_file = pathlib.Path(args.pid_file) if args.pid_file else None
        self.ledger, self.calls = self.window / "attempts.jsonl", self.window / "invocations.jsonl"
        self.design = check.read_json(self.e / "design.json")
        self.prereg = check.read_json(self.e / "prereg.json")
        self.prereg_sha = check.sha256_file(self.e / "prereg.json")
        self.shared = check.common(self.root)
        self.perf = self.root / "build" / "perf"
        self.child, self.signalled = None, False

    # --- state files ---
    def progress(self, state, **fields):
        if not self.progress_file:
            return
        rows = check.read_jsonl(self.ledger)
        doc = {"state": state, "segment": self.segment, "updated_utc": utc_now(),
               "deadline_utc": self.deadline.strftime("%Y-%m-%dT%H:%M:%SZ"), "attempts_done": len(rows),
               "attempts_left_at_most": check.attempts_left(self.design, rows),
               "last": {k: rows[-1].get(k) for k in ("label", "result", "detail")} if rows else None, **fields}
        tmp = self.progress_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        tmp.replace(self.progress_file)

    def stopping(self):
        return self.signalled or bool(self.stop_file and self.stop_file.exists())

    def on_signal(self, signum, _frame):
        self.signalled = True
        if self.child is not None and self.child.poll() is None:
            self.child.send_signal(signal.SIGINT)

    # --- one attempt ---
    def spawn(self, argv, label):
        self.log.mkdir(parents=True, exist_ok=True)
        with open(self.log / f"{label}.out", "wb") as out:
            self.child = subprocess.Popen(argv, cwd=str(self.root), stdout=out, stderr=subprocess.STDOUT)
            if self.pid_file:
                self.pid_file.write_text(f"{self.child.pid}\n")
            code = self.child.wait()
        self.child = None
        if self.pid_file:
            self.pid_file.unlink(missing_ok=True)
        return code

    def judged_row(self, call, end, code):
        """The ledger row of one started attempt, read from its record."""
        label, cell = call["label"], self.prereg["cells"][call["cell"]]
        directory = self.perf / label
        run, events, state = check.attempt_record(directory)
        samples = [r for path in sorted(self.window.glob("quiet-*.jsonl")) for r in check.read_jsonl(path)]
        quiet = check.disturbed(self.root, samples, label, call["utc"], end, run)
        if run and cell["p511"]["records"] and run.get("verdict") == "passed":
            try:
                publish.derived_documents(self.root, self.e, label, directory, run)
            except (Exception, SystemExit) as exc:  # noqa: BLE001  (judge then finds no readable record: void)
                print(f"{label}: no derived JFR document: {type(exc).__name__}: {exc}", flush=True)
        found = check.judge(self.e, cell, label, directory, run, events, state, code, quiet, self.shared)
        return {"segment": call["segment"], "phase": call["phase"], "step": call["step"], "cell": call["cell"],
                "label": label, "start_utc": call["utc"], "end_utc": end, "exit_code": code,
                "result": found["result"], "detail": found["detail"], "kills": found["kills"],
                "prereg_sha256": self.prereg_sha}

    def reconcile(self):
        """Judge an attempt whose driver stopped before writing its row."""
        done = {r["label"] for r in check.read_jsonl(self.ledger)}
        for call in check.read_jsonl(self.calls):
            if call["label"] in done:
                continue
            run, _events, _state = check.attempt_record(self.perf / call["label"])
            end = (run or {}).get("end") or call["utc"]
            row = self.judged_row(call, end, (run or {}).get("exit_code"))
            append(self.ledger, row)
            print(f"{call['label']}: no row from the earlier driver, judged {row['result']}", flush=True)

    def attempt(self, action):
        call = {"label": action["label"], "cell": action["cell"], "phase": action["phase"], "step": action["step"],
                "segment": self.segment, "utc": utc_now()}
        append(self.calls, call)
        images = (self.e / "images" / "images.json").relative_to(self.root)
        argv = argv_of(action["label"], str(images), action["cell"], self.prereg["cells"][action["cell"]],
                       str((self.e / "prereg.json").relative_to(self.root)), self.prereg["experiment_parameters"])
        code = self.spawn(argv, action["label"])
        end = utc_now()
        time.sleep(QUIET_SETTLE_S)
        row = self.judged_row(call, end, code)
        append(self.ledger, row)
        print(f"{end} {row['label']} {row['result']} {row['detail'] or ''}".rstrip(), flush=True)

    def run(self):
        signal.signal(signal.SIGTERM, self.on_signal)
        signal.signal(signal.SIGINT, self.on_signal)
        self.reconcile()
        while True:
            action = check.next_action(self.design, check.read_jsonl(self.ledger), self.segment)
            if action["do"] == "done":
                self.progress("measured")
                return 0
            if action["do"] == "escalate":
                self.progress("failed", why=action["why"])
                print(action["why"], flush=True)
                return 3
            if self.stopping():
                self.progress("stopped", why="stop asked for")
                return 5
            if datetime.datetime.now(datetime.timezone.utc) >= self.deadline:
                self.progress("stopped", why="segment deadline")
                return 5
            self.progress("measuring", running=action["label"])
            self.attempt(action)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="drive.py")
    for name in ("--evidence", "--window", "--log", "--segment", "--deadline"):
        parser.add_argument(name, required=True)
    parser.add_argument("--root", default=".")
    for name in ("--stop-file", "--progress", "--pid-file"):
        parser.add_argument(name, default=None)
    return Driver(parser.parse_args(argv)).run()


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
