#!/usr/bin/env python3
"""Window driver of the startup measurement (P5-9), on the merged P5-1 and P5-15 tools and P5-2's images tool.

  drive.py r17     --evidence E --window W --log LOG [--root R]
  drive.py image-sizes --evidence E --window W --log LOG [--root R]
  drive.py classload --evidence E --window W --log LOG [--root R]
  drive.py reps    --evidence E --window W --log LOG --deadline UTC [--root R]
  drive.py counted --evidence E --window W --log LOG --deadline UTC [--root R]

r17: plain-against-CDS and plain-against-AOT startup pairs (service mode, control-api, --reps 1) on the window's
images files, before preregistration (check.py r17_causes, next_r17_action): an attempt holds when it passed and every
repetition records its variant and the images file and image ids of that variant's cal-prereg cell; a comparison's
step holds after two consecutive held attempts (contract Scope 1, P4-5 AM6); three failed attempts escalate (a
tooling fix package); an attempt with a quiet-window hit is void and repeated (causes end with "quiet window"; it
neither holds nor counts as failed; a fourth void attempt escalates, P5-9 AM3.1).

image-sizes (P5-9 AM1.12): `docker image inspect` of every image id of the plain, cds and aot images files, written to
E/window/image-sizes.json with the docker version.

classload (P5-9 AM1.4): one descriptive loadgen-runner attempt per variant with the classload JVM record on the three
Java services (images: plainref for plain, cds, aot), judged by check.py's classload_rows/classload_verdict: used,
escalate (an archive not used at run time), failed or void (repeated, at most three repeats).

reps: the repetition calibration on the A/A cell (plain against plain) through check.py's next_reps_action. The
design fixes the repetition count (calibration.reps.measurements is empty), so there is nothing to run.

counted: every cell of the design through check.py's next_counted_action: startup attempts with --prereg/--cell, and
the pair cells (memory through the loadgen runner's `pairs`; failover through `failover.py pairs` if a design
measures it). In a pair cell one AB/BA pair is the group and the repeat unit: the first try submits each original
pair index with `--only-pair K`, and a pair without a valid try is repeated under the prefix of its next try; one
counted.jsonl row per pair. A counted attempt's quiet-window group is bounded by its run.json start and end, as
check.py bounds it; a calibration attempt's by the subprocess's own wall times, the start_utc and end_utc of its
ledger row, from which check.py recomputes whether the summary voids it (P5-9 AM3.2). Every ledger row that did not
end well records its causes (exit code, judgement, "quiet window"). Rows go to W/cal-steps.jsonl and W/counted.jsonl;
runner output to LOG (private).

Exit 0 complete, 3 escalate, 5 deadline (or --stop-file present, checked where the deadline is: no new attempt starts
while it exists), 2 driver error.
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

QUIET_SETTLE_S = 20
cancelled = False
active_process = None


def cancel(signum, frame):
    global cancelled
    cancelled = True
    # GNU timeout manages its own process group and forwards TERM to the measurement.
    if active_process is not None:
        active_process.terminate()


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def rows_of(path):
    path = pathlib.Path(path)
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.is_file() else []


def append(path, row):
    with open(path, "a") as f:
        f.write(json.dumps(row, sort_keys=True) + "\n")


def past(deadline):
    return datetime.datetime.now(datetime.timezone.utc) >= datetime.datetime.fromisoformat(deadline.replace("Z", "+00:00"))


def stopped(stop_file):
    """The project's stop file exists (run.sh passes it): no new attempt starts, as after the deadline."""
    return cancelled or (bool(stop_file) and pathlib.Path(stop_file).exists())


def startup_argv(mode, label, images_a, images_b, service=None, reps=1, prereg=None, cell=None, extra=()):
    argv = [sys.executable, "-B", "java/perf/startup", mode, "--label", label, "--images-a", images_a,
            "--images-b", images_b, "--reps", str(reps), "--order", "AB"]
    if service:
        argv += ["--service", service]
    if prereg:
        argv += ["--prereg", prereg] + (["--cell", cell] if cell else [])
    return argv + list(extra)


def only_pair_args(pairs):
    """`--only-pair K` for each repeated pair (java/perf/modecli.py and the loadgen runner's pairs: the pair keeps
    its index and its AB/BA order); nothing for the whole schedule."""
    return [arg for k in (pairs or []) for arg in ("--only-pair", str(k))]


def failover_argv(prefix, prereg, cell, images_a, images_b, pairs=None):
    return [sys.executable, "-B", "java/perf/failover.py", "pairs", "--label-prefix", prefix, "--prereg", prereg,
            "--cell", cell, "--images-a", images_a, "--images-b", images_b] + only_pair_args(pairs)


def memory_argv(prefix, prereg, cell, images_a, images_b, pairs=None):
    """pairs of one memory cell. Both image sets are Java. pre_idle_seconds is the cell parameter: the pairs
    command has no --pre-idle-seconds flag (that flag belongs to the idle command)."""
    return [sys.executable, "-B", "java/loadgen/selftest/run", "pairs", "--label-prefix", prefix, "--prereg", prereg,
            "--cell", cell, "--images-a", images_a, "--images-b", images_b,
            "--image-set-a", "java", "--image-set-b", "java"] + only_pair_args(pairs)


def memory_problem(parameters):
    """None when the cell is the idle hold this window measures, else why it is refused.

    A load is a rate, a warmup, a steady duration, or any sessions count other than 0. duration_seconds 1 is the
    shortest hold the runner accepts for idle with 0 sessions; the measured window is the pre-idle, not that hold.
    """
    if not isinstance(parameters, dict):
        return "memory cell has no parameters"
    if parameters.get("mode") != "idle":
        return "memory cell mode must be idle"
    if parameters.get("sessions") != 0:
        return "memory cell sessions must be 0 (no load generator)"
    if parameters.get("pre_idle_seconds") != 60:
        return "memory cell needs pre_idle_seconds 60"
    if parameters.get("duration_seconds") != 1:
        return "memory cell duration_seconds must be 1"
    if parameters.get("pairs") != 5 or parameters.get("first") != "A":
        return "memory cell pairs must be 5 and first A"
    for key in ("rate", "warmup_seconds", "steady_seconds"):
        if key in parameters and parameters.get(key) not in (None, 0):
            return f"memory cell sends no load ({key})"
    return None


def memory_argv_problem(argv, root=None):
    """Refuse an argv whose cell is not the idle hold, or whose argv itself names a load.

    Missing pre_idle_seconds is refused here: `pairs` has no --pre-idle-seconds flag, so the value lives only on
    the cell the argv names.
    """
    argv = list(argv)
    for flag in ("--rate", "--warmup", "--steady", "--sessions"):
        if flag in argv:
            return f"memory argv names a load ({flag})"
    if "--prereg" not in argv or "--cell" not in argv:
        return "memory argv needs --prereg and --cell"
    prereg = pathlib.Path(argv[argv.index("--prereg") + 1])
    if root is not None and not prereg.is_absolute():
        prereg = pathlib.Path(root) / prereg
    cell = argv[argv.index("--cell") + 1]
    try:
        doc = json.loads(prereg.read_text())
    except (OSError, ValueError) as exc:
        return f"memory prereg is unreadable: {exc}"
    parameters = ((doc.get("cells") or {}).get(cell) or {}).get("parameters")
    return memory_problem(parameters)


# Four runs per variant, plus the four of segment s1 that ended before any load (P5-9 AM5).
CLASSLOAD_TRIES = 4


def classload_argv(label, images, services, load):
    """The loadgen runner's open run with the classload record on the named services (design calibration.classload:
    the runner requires the load parameters)."""
    argv = [sys.executable, "-B", "java/loadgen/selftest/run", "open", "--label", label, "--side", "java",
            "--images", images, "--sessions", str(load["sessions"]), "--rate", str(load["rate"]),
            "--warmup", str(load["warmup_s"]), "--steady", str(load["steady_s"])]
    for service in services:
        argv += ["--jvm-record", f"{service}=classload"]
    return argv


SIZE_SETS = ("plain", "cds", "aot")


def docker_image_size(image_id):
    """(id, bytes) from `docker image inspect` of one image id. Tests replace this function."""
    proc = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}} {{.Size}}", image_id],
                          capture_output=True, text=True, timeout=60)
    fields = proc.stdout.split()
    if proc.returncode != 0 or len(fields) != 2 or not fields[1].isdigit():
        raise RuntimeError(f"docker image inspect {image_id} exited {proc.returncode}: {proc.stderr.strip()}")
    return fields[0], int(fields[1])


def docker_version():
    """The docker server's version. Tests replace this function."""
    proc = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True,
                          timeout=60)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"docker version exited {proc.returncode}: {proc.stderr.strip()}")
    return proc.stdout.strip()


def image_sizes(evidence):
    """window/image-sizes.json (P5-9 AM1.12): one entry per record of the plain, cds and aot images files with
    the size in bytes `docker image inspect` reports for its image id (each id inspected once)."""
    sizes, entries = {}, []
    for name in SIZE_SETS:
        for rec in json.loads((pathlib.Path(evidence) / "images" / f"{name}.json").read_text()):
            image_id = rec["image_id"]
            if image_id not in sizes:
                got, size = docker_image_size(image_id)
                if got != image_id:
                    raise RuntimeError(f"docker image inspect {image_id} reports id {got}")
                sizes[image_id] = size
            entries.append({"set": name, "service": rec["service"], "side": rec["side"], "image_id": image_id,
                            "size_bytes": sizes[image_id]})
    return {"docker_version": docker_version(), "images": entries}


def run(root, argv, log, label):
    global active_process
    if cancelled:
        raise SystemExit(5)
    log.mkdir(parents=True, exist_ok=True)
    start = utc_now()
    with open(log / f"{label}.out", "wb") as out:
        with subprocess.Popen(argv, cwd=str(root), stdout=out, stderr=subprocess.STDOUT) as proc:
            active_process = proc
            try:
                if cancelled:
                    proc.terminate()
                code = proc.wait()
            finally:
                active_process = None
    return start, utc_now(), code


def attempt_reps(root, label, code=0):
    path = root / "build" / "perf" / label / "startup.json"
    try:
        return json.loads(path.read_text()) if path.is_file() else []
    except ValueError:
        if code == 0:
            raise
        # A timeout can interrupt the writer. Leave the file for diagnosis and ledger the failure.
        return []


def attempt_run(root, label):
    """build/perf/<label>/run.json, or None."""
    path = pathlib.Path(root) / "build" / "perf" / label / "run.json"
    try:
        return json.loads(path.read_text()) if path.is_file() else None
    except ValueError:
        return None


def run_bounds(runs, start, end):
    """The quiet-window bounds check.py uses: the earliest run.json start and the latest end of the group's runs;
    the subprocess's own wall times when any half lacks either boundary."""
    found = [r for r in runs if r and r.get("start") and r.get("end")]
    if not found or len(found) != len(runs):
        return start, end
    return min(r["start"] for r in found), max(r["end"] for r in found)


def voided_groups(root, window, groups):
    """The names of groups ({name, start, end}) with a quiet-window hit, after the monitor's settle time."""
    time.sleep(QUIET_SETTLE_S)
    rows = [r for p in sorted(pathlib.Path(window).glob("quiet-*.jsonl")) for r in rows_of(p)]
    quiet = load("p59_quiet_drive", root / "java" / "perf" / "quiet.py")
    return set(quiet.voided_groups(rows, groups))


def voided(check, root, window, name, start, end):
    return name in voided_groups(root, window, [{"name": name, "start": start, "end": end}])


def pair_rows(check, action, prereg_cell, root, window, start, end, code, services=None):
    """counted.jsonl rows of one pairs invocation: one row per AB/BA pair it ran (check.py's failover_attempt or
    memory_attempt on the halves' run.json; the quiet group is the pair, bounded by its halves' run.json start and
    end, as check.py groups it)."""
    n = prereg_cell["parameters"]["pairs"]
    ran = action.get("pairs") if action.get("pairs") is not None else list(range(n))
    if services is None:
        services = check.MEMORY_SERVICES
    pending = []
    for k in ran:
        group, labels = check.pair_group(action["label"], k)
        directories = {label: root / "build" / "perf" / label for label in labels}
        # A historical whole-schedule invocation alone proves no individual empty pair was started.
        if action.get("pairs") is None and not any(path.is_dir() for path in directories.values()):
            continue
        runs = {label: attempt_run(root, label) for label in labels}
        status, causes, _data = check.pair_evidence(action["cell"], k, directories, runs, prereg_cell, services)
        lo, hi = run_bounds(runs.values(), start, end)
        if status != "valid" and code:
            causes.append(f"exit {code}")
        pending.append((k, group, status, causes, lo, hi))
    hit = voided_groups(root, window, [{"name": g, "start": lo, "end": hi} for _k, g, _s, _c, lo, hi in pending])
    rows = []
    for k, group, status, causes, lo, hi in pending:
        if group in hit:
            status, causes = ("void" if status == "valid" else status), causes + ["quiet window"]
        rows.append({"cell": action["cell"], "attempt": k, "try": action["try"], "label": group,
                     "start_utc": lo, "end_utc": hi, "exit_code": code, "status": status, "causes": causes})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(prog="drive.py")
    parser.add_argument("mode", choices=("r17", "image-sizes", "classload", "reps", "counted"))
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--window", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--deadline", default="2999-01-01T00:00Z")
    parser.add_argument("--root", default=".")
    parser.add_argument("--stop-file", default="")
    args = parser.parse_args(argv)
    if args.mode == "image-sizes":
        try:
            doc = image_sizes(args.evidence)
        except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"image-sizes: {exc}")
            return 2
        out = pathlib.Path(args.evidence) / "window" / "image-sizes.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        print(f"image-sizes: {len(doc['images'])} records, docker {doc['docker_version']}")
        return 0
    root = pathlib.Path(args.root).resolve()
    os.environ.setdefault("P59_ROOT", str(root))
    e = pathlib.Path(args.evidence)
    rel = e.resolve().relative_to(root).as_posix()
    check = load("p59_check_drive", e / "check.py")
    design = json.loads((e / "design.json").read_text())
    steps = pathlib.Path(args.window) / "cal-steps.jsonl"
    log = pathlib.Path(args.log)
    def run_attempt(root, argv, log, label):
        # Give a running batch 15 minutes beyond the admission deadline to finish normally.
        # SIGINT lets the tool run its normal cleanup. Keep another 2 minutes for that cleanup
        # and at least 13 minutes before the marker expires for ledger and segment closure.
        if args.deadline != parser.get_default("deadline"):
            end = datetime.datetime.fromisoformat(args.deadline.replace("Z", "+00:00")) + datetime.timedelta(minutes=15)
            seconds = max(1, int((end - datetime.datetime.now(datetime.timezone.utc)).total_seconds()))
            argv = ["timeout", "--signal=INT", "--kill-after=120s", f"{seconds}s", *argv]
        return run(root, argv, log, label)

    if args.mode == "r17":
        cells = json.loads((e / "calibration" / "cal-prereg.json").read_text())["cells"]
        for comp in check.R17_COMPARISONS:
            short = check.SHORT[comp]
            while True:
                action = check.next_r17_action(rows_of(steps), comp)
                if action["action"] == "held":
                    break
                if action["action"] == "escalate":
                    print(action["why"])
                    return 3
                if past(args.deadline) or stopped(args.stop_file):
                    return 5
                label = f"p5-9-cal-2-r17-{short}-t{action['try']}"
                start, end, code = run_attempt(root, startup_argv("service", label, f"{rel}/images/plain.json",
                                                          f"{rel}/images/{short}.json", service="control-api",
                                                          prereg=f"{rel}/calibration/cal-prereg.json",
                                                          cell=f"r17-{short}"), log / "cal", label)
                raw = attempt_run(root, label)
                causes = check.r17_causes(raw, attempt_reps(root, label, code), cells[f"r17-{short}"], code)
                if raw and (raw.get("label") != label or raw.get("prereg_cell") != f"r17-{short}"):
                    causes.append("raw calibration label or cell differs from invocation")
                result = "failed" if causes else "held"
                if voided(check, root, args.window, label, start, end):
                    # the contract's common rule: a group with a quiet-window hit is void and repeated (P5-9 AM3.1)
                    result, causes = "void", causes + ["quiet window"]
                append(steps, {"kind": "r17", "comparison": comp, "label": label, "start_utc": start, "end_utc": end,
                               "exit_code": code, "result": result, "causes": causes})
                print(f"{label}: {result}")
        return 0
    if args.mode == "classload":
        spec = design["calibration"]["classload"]
        for variant, images in spec["images"].items():
            rows = [r for r in rows_of(steps) if r.get("kind") == "classload" and r.get("variant") == variant]
            if any(r["result"] == "used" for r in rows):
                continue
            if any(r["result"] == "escalate" for r in rows):
                print(f"classload {variant}: escalate")
                return 3
            while True:
                rows = [r for r in rows_of(steps) if r.get("kind") == "classload" and r.get("variant") == variant]
                if len(rows) >= CLASSLOAD_TRIES:
                    print(f"classload {variant}: {CLASSLOAD_TRIES} runs without a result")
                    return 3
                if past(args.deadline) or stopped(args.stop_file):
                    return 5
                label = f"p5-9-cal-2-classload-{variant}-t{len(rows) + 1}"
                start, end, code = run_attempt(root, classload_argv(label, f"{rel}/images/{images}.json", spec["services"],
                                                             spec["load"]),
                                       log / "cal", label)
                run_json = attempt_run(root, label) or {}
                result, causes = "failed", [f"runner exit {code}" if code != 0 else "no run.json"]
                if code == 0 and run_json:
                    found, missing = check.classload_rows(run_json, spec["services"])
                    problems, escalations = check.classload_verdict(variant, found)
                    causes = missing + problems + escalations
                    result = "escalate" if escalations else ("failed" if missing or problems else "used")
                if result != "escalate" and voided(check, root, args.window, label, start, end):
                    result, causes = "void", causes + ["quiet window"]
                append(steps, {"kind": "classload", "variant": variant, "label": label, "start_utc": start,
                               "end_utc": end, "exit_code": code, "result": result, "causes": causes})
                print(f"{label}: {result}")
                if result == "escalate":
                    return 3
                if result == "used":
                    break
        return 0
    if args.mode == "reps":
        keys = [m if not design["measurements"][m]["per_service"] else f"{m}.{s}"
                for m in design["calibration"]["reps"]["measurements"]
                for s in (design["services"] if design["measurements"][m]["per_service"] else [None])]
        for key in keys:
            while True:
                action = check.next_reps_action(design, rows_of(steps), key)
                if action["action"] == "held":
                    if not any(r.get("kind") == "held" and r.get("measurement") == key for r in rows_of(steps)):
                        append(steps, {"kind": "held", "measurement": key, "reps": action["reps"]})
                    break
                if action["action"] != "run":
                    print(f"reps {key}: {action}")
                    return 3
                if past(args.deadline) or stopped(args.stop_file):
                    return 5
                name, *svc = key.split(".")
                m = design["measurements"][name]
                t = 1 + sum(r.get("kind") == "attempt" and r.get("measurement") == key for r in rows_of(steps))
                label = f"p5-9-cal-2-reps-{key.replace('.', '-')}-r{action['reps']}-t{t}"
                extra = ["--stop-grace", str(m["stop_grace_s"])] if name == "sigterm" else []
                start, end, code = run_attempt(root, startup_argv(m["tool"].split()[1], label, f"{rel}/images/plain.json",
                                                          f"{rel}/images/plain.json", service=svc[0] if svc else None,
                                                          reps=action["reps"],
                                                          prereg=f"{rel}/calibration/cal-prereg.json",
                                                          cell=f"reps.{key}.r{action['reps']}", extra=extra),
                                       log / "cal", label)
                reps = attempt_reps(root, label, code)
                medians = {letter: {s: check.median([check.get(r, s) for r in reps if r.get("variant") == letter
                                                     and not r.get("void")]) for s in m["statistics"]}
                           for letter in ("A", "B")}
                result, causes = ("ok", []) if code == 0 else ("failed", [f"exit {code}"])
                if result == "ok" and voided(check, root, args.window, label, start, end):
                    result, causes = "void", ["quiet window"]
                append(steps, {"kind": "attempt", "measurement": key, "reps": action["reps"], "try": t, "label": label,
                               "start_utc": start, "end_utc": end, "exit_code": code, "result": result,
                               "causes": causes, "medians": medians})
        return 0
    prereg_path = f"{rel}/prereg.json"
    prereg = json.loads((e / "prereg.json").read_text())
    counted = pathlib.Path(args.window) / "counted.jsonl"
    while True:
        statuses = {}
        for r in rows_of(counted):
            statuses.setdefault((r["cell"], r["attempt"]), []).append(r["status"])
        action = check.next_counted_action(design, statuses)
        if action["action"] == "done":
            return 0
        if action["action"] != "run":
            print(f"counted: {action}")
            return 3
        if past(args.deadline) or stopped(args.stop_file):
            return 5
        cell = prereg["cells"][action["cell"]]
        a, b = cell["variants"]["A"]["images"], cell["variants"]["B"]["images"]
        p = cell["parameters"]
        if p.get("mode") in ("failover", "idle"):
            # Submit each AB/BA pair by its original index. This gives even a pre-directory
            # exit an unambiguous invocation receipt, without charging the rest of the schedule.
            scheduled = action["pairs"] if action["pairs"] is not None else range(p["pairs"])
            for k in scheduled:
                if past(args.deadline) or stopped(args.stop_file):
                    return 5
                single = dict(action, pairs=[k])
                build = failover_argv if p["mode"] == "failover" else memory_argv
                argv = build(action["label"], prereg_path, action["cell"], a, b, [k])
                if p["mode"] == "idle":
                    problem = memory_argv_problem(argv, root)
                    if problem:
                        print(problem)
                        return 2
                label, _ = check.pair_group(action["label"], k)
                start, end, code = run_attempt(root, argv, log / "counted", label)
                receipt = {"label": label, "cell": action["cell"], "only_pair": k, "start_utc": start,
                           "end_utc": end, "exit_code": code, "argv": argv[2:]}
                append(pathlib.Path(args.window) / "pair-calls.jsonl", receipt)
                row, = pair_rows(check, single, cell, root, args.window, start, end, code,
                                 design["measurements"]["memory"]["services"])
                row["invocation"] = label
                append(counted, row)
            continue
        else:
            extra = (["--stop-grace", str(p["stop_grace_s"])] if "stop_grace_s" in p else []) + \
                    (["--exit-timeout", str(p["exit_timeout_s"])] if "exit_timeout_s" in p else [])
            argv = startup_argv(p["mode"], action["label"], a, b, service=p.get("service"), reps=p["reps"],
                                prereg=prereg_path, cell=action["cell"], extra=extra)
        start, end, code = run_attempt(root, argv, log / "counted", action["label"])
        raw = attempt_run(root, action["label"]) or {}
        status, causes, _ = check.startup_attempt(root / "build/perf" / action["label"], raw, cell)
        if code:
            status, causes = "failed", causes + [f"exit {code}"]
        # check.py's quiet group of a startup attempt: its run.json start and end
        start, end = run_bounds([raw], start, end)
        if voided(check, root, args.window, action["label"], start, end):
            status, causes = ("void" if status == "valid" else status), causes + ["quiet window"]
        append(counted, {"cell": action["cell"], "attempt": action["attempt"], "try": action["try"],
                         "label": action["label"], "start_utc": start, "end_utc": end, "exit_code": code,
                         "status": status, "causes": causes})


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, cancel)
    sys.exit(main())
