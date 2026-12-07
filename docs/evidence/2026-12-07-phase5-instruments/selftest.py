#!/usr/bin/env python3
"""P5-1 self-test driver (Scope 8): one short cell per new instrument feature, the negative controls and the
recording-overhead cells, each run through the committed tools exactly as a measuring package would run them.

Usage:
  python3 -B selftest.py run --prefix PREFIX --images IMAGES --images-other IMAGES2 --out DIR [--only STEP ...]
  python3 -B selftest.py list

PREFIX is the label prefix of every attempt (for example p5-1-st-); a self-test label carries the -st- infix, so it
runs without a quiet window's manifest (labkit.manifest_required). IMAGES is the stack images.json the cells run on;
IMAGES2 is a second Java images.json with another control-api image, used only by the two-keys negative control.
DIR receives commands.jsonl (one line per step: step, argv, expected and actual exit code, UTC start and end),
logs/<step>.log (the step's stdout and stderr) and the prereg.json files the pair steps use. Attempt directories
stay where the tools write them (build/perf/<label>); publishing them is a separate step.

Steps run in the order listed by `list`. Each step is a separate process. Options that only govern how the host
schedules the run (a lock file each step is wrapped in, a file whose presence stops the run before the next step)
are given with --step-lock and --pause-file and are not recorded.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve()
while not (ROOT / "java" / "perf" / "perfkit.py").is_file():
    if ROOT.parent == ROOT:
        raise SystemExit("selftest.py must live inside the repository")
    ROOT = ROOT.parent
sys.path.insert(0, str(ROOT / "java" / "perf"))
sys.path.insert(0, str(ROOT / "java" / "scripts"))

PY = ["python3", "-B"]
RUNNER = PY + ["java/loadgen/selftest/run"]
STARTUP = PY + ["java/perf/startup"]
LAB_RUN = PY + ["java/scripts/lab-run"]
FAILOVER = PY + ["java/perf/failover.py", "run"]
HEADERLOAD = PY + ["java/perf/headerload.py", "perf"]
OPEN = ["--side", "java", "--sessions", "100", "--rate", "50", "--warmup", "10", "--steady", "30"]
SHORT = ["--side", "java", "--sessions", "20", "--rate", "10", "--warmup", "5", "--steady", "10"]
GC_OPTS = {"g1": "-XX:+UseG1GC", "zgc": "-XX:+UseZGC"}
GC_MEM_MIB = 512
AA_OPTS = "-XX:+UseSerialGC"
UNUSED_PROPERTY = "-Dfrj.selftest.unused=true"
# Steps that start no container and no build (the prereg file and the refusals that stop before an attempt): they
# do not take the step lock.
LIGHT_STEPS = ("prereg", "neg-build-arg", "neg-two-keys", "neg-no-manifest", "neg-measuring-st")
FAILOVER_WARMUP_S, FAILOVER_SETTLE_S = 20, 30
HEADER_BYTES, HEADER_HOLD_S = 8192, 20


def steps(prefix, images, other, out):
    """[(step, argv, expected exit code or 'nonzero')]. Paths are repository-relative where they can be."""
    p, img = prefix, images
    me = PY + [rel(pathlib.Path(__file__).resolve())]
    rows = []
    for name, opts in GC_OPTS.items():
        rows.append((f"gc-{name}", RUNNER + ["open", "--label", f"{p}gc-{name}", *OPEN, "--images", img,
                                             "--java-opts", f"gateway-a={opts}", "--java-opts", f"control-api={opts}",
                                             # ZGC at the image's heap percentage sits at the lab's 256 MiB limit
                                             # (control-api never became ready there); both collectors run at 512 MiB.
                                             "--gateway-mem-limit-mib", str(GC_MEM_MIB),
                                             "--control-api-mem-limit-mib", str(GC_MEM_MIB),
                                             "--jvm-record", "gateway-a=gc,jfr", "--jvm-record", "control-api=gc,jfr,nmt"],
                     0))
    rows.append(("overrides", RUNNER + ["open", "--label", f"{p}ov", *SHORT, "--images", img,
                                        "--dispatcher-mem-limit-mib", "384", "--gateway-cpus", "2"], 0))
    rows.append(("prereg", me + ["prereg", "--images", img, "--out", out], 0))
    rows.append(("aa-pair", RUNNER + ["pairs", "--prereg", f"{out}/prereg.json", "--cell", "aa", "--label-prefix",
                                      f"{p}aa-", "--images-a", img, "--images-b", img, "--image-set-a", "java",
                                      "--image-set-b", "java"], 0))
    rows.append(("sweep", RUNNER + ["sweep", "--side", "java", "--label-prefix", f"{p}sw-", "--schedule", "100,200",
                                    "--threshold-us", "1000000", "--rate", "50", "--warmup", "10", "--steady", "20",
                                    "--images", img, "--out", f"{out}/sweep.json"], 0))
    rows.append(("sigterm", STARTUP + ["sigterm", "--service", "gateway-a", "--reps", "2", "--label", f"{p}sigterm",
                                       "--images", img], 0))
    rows.append(("silent-pg", STARTUP + ["silent-pg", "--service", "gateway-a", "--reps", "2", "--label",
                                         f"{p}silentpg", "--images", img], 0))
    # control-api exits against a silent PostgreSQL (D-30), so the exit path runs on real containers too.
    rows.append(("silent-pg-api", STARTUP + ["silent-pg", "--service", "control-api", "--reps", "2", "--label",
                                             f"{p}silentpg-api", "--images", img], 0))
    for side in ("go", "java"):
        rows.append((f"failover-{side}", FAILOVER + ["--side", side, "--label", f"{p}fo-{side}", "--images", img,
                                                     "--gateway", "gateway-a", "--warmup", str(FAILOVER_WARMUP_S),
                                                     "--settle", str(FAILOVER_SETTLE_S)], 0))
    for n in (10, 100):
        rows.append((f"headerload-{n}", HEADERLOAD + ["--label", f"{p}hl-{n}", "--images", img, "--service",
                                                      "gateway-a", "--connections", str(n), "--head-bytes",
                                                      str(HEADER_BYTES), "--hold", str(HEADER_HOLD_S)], 0))
    rows.append(("lab-run", LAB_RUN + ["--label", f"{p}lab", "--image-set", "java", "--build", "--build-arg",
                                       f"MAVEN_ARGS={UNUSED_PROPERTY}"], 0))
    # Negative controls.
    rows.append(("neg-missing-record", me + ["cell", "missing-record", "--label", f"{p}neg-missing", "--images", img],
                 1))
    rows.append(("neg-build-arg", LAB_RUN + ["--label", f"{p}neg-ba", "--image-set", "java", "--build",
                                             "--build-arg", "SERVICE=control-api"], 2))
    rows.append(("neg-two-keys", RUNNER + ["pairs", "--prereg", f"{out}/prereg.json", "--cell", "twokeys",
                                           "--label-prefix", f"{p}neg-2k-", "--images-a", img, "--images-b", other,
                                           "--image-set-a", "java", "--image-set-b", "java"], 2))
    counted = prefix.replace("-st-", "-", 1) if "-st-" in prefix else prefix + "x-"
    rows.append(("neg-no-manifest", RUNNER + ["open", "--label", f"{counted}neg-manifest", *SHORT, "--images", img,
                                              "--prereg", f"{out}/prereg.json", "--cell", "single"], "nonzero"))
    # A measuring package's number (P5-6) with the self-test infix is still a counted label: refused without prereg.
    rows.append(("neg-measuring-st", FAILOVER + ["--label", "p5-6-st-neg-fo", "--images", img], 2))
    # Recording overhead: the same cell without and with each record.
    rows.append(("overhead-none", RUNNER + ["open", "--label", f"{p}oh-none", *OPEN, "--images", img], 0))
    for kind in ("gc", "jfr", "nmt"):
        rows.append((f"overhead-{kind}", RUNNER + ["open", "--label", f"{p}oh-{kind}", *OPEN, "--images", img,
                                                   "--jvm-record", f"gateway-a={kind}",
                                                   "--jvm-record", f"control-api={kind}"], 0))
    return rows


def rel(path):
    path = pathlib.Path(path).resolve()
    try:
        return path.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def utc():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def run_steps(args):
    out = pathlib.Path(args.out)
    (out / "logs").mkdir(parents=True, exist_ok=True)
    rows = steps(args.prefix, rel(args.images), rel(args.images_other), rel(out))
    known = [name for name, _argv, _expected in rows]
    unknown = sorted(set(args.only or ()) - set(known))
    if unknown:
        print(f"unknown step {unknown[0]}", file=sys.stderr)
        return 2
    env = dict(os.environ)
    env.pop("FRJ_PERF_MANIFEST", None)
    failed = 0
    for name, argv, expected in rows:
        if args.only and name not in args.only:
            continue
        if args.pause_file and pathlib.Path(args.pause_file).exists():
            print(f"pause file present before {name}; stopping", file=sys.stderr)
            return 3
        light = name in LIGHT_STEPS
        command = (["flock", args.step_lock] if args.step_lock and not light else []) + argv
        # A step that reads prereg.json does not run before the prereg step wrote it: its refusal would then be
        # about the missing file, not about what the step checks.
        needs = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "--prereg"]
        missing = [path for path in needs if not (ROOT / path).is_file()]
        start = utc()
        if missing:
            (out / "logs" / f"{name}.log").write_text(f"not run: {missing[0]} is missing (run the prereg step first)\n")
            code = None
        else:
            with open(out / "logs" / f"{name}.log", "wb") as log:
                code = subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        end = utc()
        ok = code is not None and (code != 0 if expected == "nonzero" else code == expected)
        row = {"step": name, "argv": argv, "expected": expected, "exit_code": code, "start": start, "end": end,
               "as_expected": ok}
        if args.pause_file and pathlib.Path(args.pause_file).exists():
            row["host_marker_appeared"] = True
            ok = False
        with open(out / "commands.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
        print(f"{name:<22} exit {code!s:>4} expected {expected!s:>7} {'ok' if ok else 'UNEXPECTED'}", flush=True)
        failed += 0 if ok else 1
    return 1 if failed else 0


# --- in-process cells (perfkit.run_measurement with a measure callback) ------------------------------------------

def _perfkit():
    import perfkit
    return perfkit


def cell_main(argv):
    parser = argparse.ArgumentParser(prog="selftest.py cell")
    parser.add_argument("name", choices=("missing-record",))
    parser.add_argument("--label", required=True)
    parser.add_argument("--images", required=True)
    args = parser.parse_args(argv)
    perfkit = _perfkit()
    images = rel(args.images)
    os.chdir(ROOT)
    import jvmrec

    def measure(attempt, records):
        # The record exists until this callback removes it, so the read-out that follows must fail the attempt.
        container = records["gateway-a"]["container_id"]
        done = subprocess.run(["docker", "exec", container, "sh", "-c", f"rm -f {jvmrec.GC_LOG}*"],
                              capture_output=True, text=True)
        attempt.record["selftest_removed_record"] = {"service": "gateway-a", "path": jvmrec.GC_LOG,
                                                     "exit_code": done.returncode}
        attempt.save()
        return 0

    override = {"java_opts_append": {"gateway-a": jvmrec.options_text(["gc"])}}
    try:
        return perfkit.run_measurement(args.label, side="java", kind="java-only", images=images, root=ROOT,
                                       measure=measure, override_kwargs=override, parameters={"cell": args.name})
    except (perfkit.SetupError, perfkit.CheckFailed) as exc:
        print(f"{args.name}: {exc}", file=sys.stderr)
        return 2


# --- prereg.json for the pair steps and the manifest control ------------------------------------------------------

def prereg_main(argv):
    parser = argparse.ArgumentParser(prog="selftest.py prereg")
    parser.add_argument("--images", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    perfkit = _perfkit()
    import labkit
    rows = json.loads(pathlib.Path(args.images).read_text())
    env = perfkit.stack_environment(dict(os.environ), "java", "go", rel(args.images))
    config = perfkit.merged_config(ROOT, None, env=env, include_stack=False)
    stack = perfkit.expected_stack(config, cpuset_plan="lab")
    cpusets = {name: stack[name]["cpuset"] for name in perfkit.STACK_SERVICES}
    limits = {name: {key: stack[name][key] for key in ("cpuset", "nano_cpus", "memory", "pids_limit")}
              for name in perfkit.STACK_SERVICES}
    run = {"mode": "open", "sessions": 100, "rate": 50, "warmup_seconds": 10, "steady_seconds": 30}
    body = {
        "fingerprint": labkit.fingerprint(ROOT),
        "image_ids": {row["tag"]: row["image_id"] for row in rows},
        "cpusets": cpusets,
        "limits": limits,
        "overrides": {},
        "parameters": {},
        "experiment_parameters": [],
        "kind": "java-only",
        "cells": {
            "aa": {"kind": "java-aa", "variant_key": "java_opts_append.gateway-a",
                   "variants": {"A": AA_OPTS, "B": AA_OPTS},
                   "overrides": {"java_opts_append": {"gateway-a": AA_OPTS}},
                   "parameters": dict(run, pairs=1, first="A")},
            "twokeys": {"kind": "java-only", "variant_key": "java_opts_append.gateway-a",
                        "variants": {"A": GC_OPTS["g1"], "B": GC_OPTS["zgc"]},
                        "overrides": {"java_opts_append": {"gateway-a": GC_OPTS["g1"]}},
                        "parameters": dict(run, pairs=1, first="A")},
            "single": {"parameters": {"mode": "open", "sessions": 20, "rate": 10, "warmup_seconds": 5,
                                      "steady_seconds": 10}},
        },
    }
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "prereg.json").write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


# --- publishing -----------------------------------------------------------------------------------------------

IGNORED_PREFIX = b"build/" + b"hybrid/"
IGNORED_NAME = b"<untracked>/"


def drop_ignored_paths(target):
    """Published copies name no file of the ignored build directory that is not part of the evidence (two development
    attempts read their images file from there): that prefix becomes <untracked>/ in the copy's plain-text files.
    Returns the number of replacements."""
    count = 0
    for path in sorted(pathlib.Path(target).rglob("*")):
        if not path.is_file() or path.suffix == ".gz":
            continue
        data = path.read_bytes()
        if IGNORED_PREFIX in data:
            count += data.count(IGNORED_PREFIX)
            path.write_bytes(data.replace(IGNORED_PREFIX, IGNORED_NAME))
    if count:
        print(f"publish: {target}: {count} ignored build path(s) renamed {IGNORED_NAME.decode()}")
    return count


def publish_main(argv):
    """Publish every attempt whose label starts with PREFIX (build/perf/<label>) with `lab-run publish`: to
    runs/<label> when it records the worktree's current code fingerprint, else to superseded/<label>. Then write
    derived/<label>/<service>.jfr.json.gz for each counted JFR record: `jfr print --json` of the build JDK (the
    events jvmrec parses), the tool's version and the stored record it was made from (file, SHA-256 of the record
    and of its gzip file), which check.py parses without a JDK and binds to run.json's jvm_records entry."""
    parser = argparse.ArgumentParser(prog="selftest.py publish")
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    import gzip
    import tempfile

    import jvmrec
    import labkit
    out = pathlib.Path(args.out)
    current = labkit.fingerprint(ROOT)
    failed = 0
    for source in sorted((ROOT / "build" / "perf").glob(args.prefix + "*")):
        if not (source / "run.json").is_file():
            continue
        record = json.loads((source / "run.json").read_text())
        counted = record.get("fingerprint") == current
        target = out / ("runs" if counted else "superseded") / source.name
        code = subprocess.run(LAB_RUN + ["publish", "--from", str(source), "--to", str(target)], cwd=ROOT).returncode
        if code != 0:
            failed += 1
            continue
        drop_ignored_paths(target)
        if not counted:
            continue
        for service, entry in sorted((record.get("jvm_records") or {}).items()):
            jfr = entry.get("jfr") if isinstance(entry, dict) else None
            if not jfr:
                continue
            stored = target / (record.get("jvm_records_dir") or "jvm") / jfr["file"]
            with tempfile.TemporaryDirectory() as tmp:
                plain = pathlib.Path(tmp) / "recording.jfr"
                plain.write_bytes(gzip.decompress(stored.read_bytes()))
                document, version = jvmrec.jfr_print(plain)
            origin = {"file": jfr["file"], "sha256": jfr["sha256"], "gzip_sha256": jfr["gzip_sha256"]}
            body = json.dumps({"print": document, "jfr_tool_version": version, "source": origin},
                              sort_keys=True).encode()
            derived = out / "derived" / source.name
            derived.mkdir(parents=True, exist_ok=True)
            (derived / f"{service}.jfr.json.gz").write_bytes(gzip.compress(body, compresslevel=9, mtime=0))
    return 1 if failed else 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "publish":
        return publish_main(argv[1:])
    if argv and argv[0] == "cell":
        return cell_main(argv[1:])
    if argv and argv[0] == "prereg":
        return prereg_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--prefix", required=True)
    run_p.add_argument("--images", required=True)
    run_p.add_argument("--images-other", required=True)
    run_p.add_argument("--out", required=True)
    run_p.add_argument("--only", action="append", default=None)
    run_p.add_argument("--step-lock", default=None, help=argparse.SUPPRESS)
    run_p.add_argument("--pause-file", default=None, help=argparse.SUPPRESS)
    sub.add_parser("list")
    args = parser.parse_args(argv)
    if args.cmd == "list":
        for name, argv_, expected in steps("<prefix>", "<images>", "<images-other>", "<out>"):
            print(f"{name:<22} expect {expected}  {' '.join(argv_[1:])}")
        return 0
    if "-st-" not in args.prefix:
        print("the prefix must carry the -st- infix (a self-test label)", file=sys.stderr)
        return 2
    return run_steps(args)


if __name__ == "__main__":
    sys.exit(main())
