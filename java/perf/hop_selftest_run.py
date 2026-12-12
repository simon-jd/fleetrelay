"""Run the P6-1 instrument self-test. Supply the selected images and (when needed) same-commit JDK 25 images.

Run from the repository root in an allocated validation slot. Archives live below selftest/<role>/<label>.
Use a fresh label suffix/destination on retry and retain earlier attempts in the ledger.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

import hop_replay
import hop_selftest
import jvmrec
import perfkit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE / "closedloop"))
import closedloop


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def capability(images, label, output):
    """Run the image's JVM, copy the recording out of the stopped probe and parse it with the build JDK."""
    entries = perfkit.load_images(images)
    image = next(r["image_id"] for r in entries if r["service"] == "stream-gateway" and r["side"] == "java")
    name = f"frj-{label}-imgprobe"
    opt = ("-XX:StartFlightRecording:name=frj,settings=none,maxsize=8m,filename=/tmp/support.jfr,"
           "dumponexit=true,+jdk.MethodTrace#enabled=true,+jdk.MethodTrace#filter=java.lang.System::getProperty,"
           "+jdk.MethodTiming#enabled=true,+jdk.MethodTiming#filter=java.lang.System::getProperty")
    args = ["docker", "create", "--name", name, "--network", "none", "--cpus", "1", "--memory", "256m",
            "--entrypoint", "java", image, opt, "-XshowSettings:vm", "-version"]
    cid = subprocess.check_output(args, text=True).strip()
    try:
        proc = subprocess.run(["docker", "start", "-a", cid], capture_output=True, check=True)
        with tempfile.TemporaryDirectory() as tmp:
            file = Path(tmp) / "support.jfr"
            subprocess.run(["docker", "cp", f"{cid}:/tmp/support.jfr", str(file)], check=True)
            doc, version = jvmrec.jfr_print(file, ("jdk.MethodTrace", "jdk.MethodTiming"))
            events = sorted({entry["type"] for entry in doc["recording"]["events"]})
            output.mkdir(parents=True, exist_ok=True)
            result = {"image_id": image, "options": opt, "jfr_version": version, "events": events,
                      "recording": jvmrec.store(file.read_bytes(), output / "support.jfr.gz")}
            write(output / "capability.json", result)
            if set(events) != {"jdk.MethodTrace", "jdk.MethodTiming"}:
                raise ValueError("diagnostic JVM did not emit both method event kinds")
    finally:
        subprocess.run(["docker", "rm", "-f", cid], check=True)


def prereg(images, cells):
    config = perfkit.merged_config(ROOT, env=perfkit.stack_environment(os.environ, "java", "go", str(images)),
                                   include_stack=False)
    stack = perfkit.expected_stack(config, cpuset_plan="lab")
    return {"fingerprint": perfkit.labkit.fingerprint(ROOT), "image_ids": {
        r["tag"]: r["image_id"] for r in perfkit.load_images(images)},
        "cpusets": {k: stack[k]["cpuset"] for k in perfkit.STACK_SERVICES},
        "limits": {k: {field: stack[k][field] for field in ("cpuset", "nano_cpus", "memory", "pids_limit")}
                   for k in perfkit.STACK_SERVICES}, "cells": cells}


def run(args):
    base = f"p6-1-st-{args.suffix}"
    perfkit.labkit.project_name(base)
    evidence = args.out.resolve()
    evidence.mkdir(parents=True, exist_ok=False)
    diagnostic_images = args.diagnostic_images or args.images
    for images in (args.images, diagnostic_images):
        if images.is_absolute() or ".." in images.parts:
            raise ValueError("images.json paths must be repository-relative")
    orig = lambda p: {r["git_sha"] for r in perfkit.load_images(p)}
    if orig(args.images) != orig(diagnostic_images) or len(orig(args.images)) != 1:
        raise ValueError("diagnostic and ordinary images must have the same commit")
    capability(diagnostic_images, base, evidence / "runtime")
    group = "java_opts_append[control-api,dispatcher]"
    closed = dict(closedloop.measurement_parameters(60), pairs=1, first="A", hop_readout=True)
    opened = dict(mode="open", sessions=4, rate=4, warmup_seconds=5, steady_seconds=15, hop_readout=True)
    cells = {}
    for role in ("closed-ab", "closed-aa"):
        cells[role] = {"parameters": closed, "overrides": {}, "kind": "java-aa" if role == "closed-aa" else "java-only",
                       "variant_key": group, "variants": {"A": "-Dfleetrelay.probe=a", "B": "-Dfleetrelay.probe=" +
                       ("a" if role == "closed-aa" else "b")}}
    for role in ("open-on", "open-off", "trace-on", "trace-off"):
        params = dict(opened)
        if role != "open-off":
            params["per_command_records"] = True
        cells[role] = {"parameters": params, "overrides": {}, "kind": "java-only"}
        if role.startswith("trace"):
            cells[role]["diagnostic"] = True
    settings = "java/perf/method-trace.jfc"
    cells["trace-on"]["overrides"] = {"jvm_settings": {}, "java_opts_append": {}}
    for service in ("gateway-a", "gateway-b"):
        ovs = cells["trace-on"]["overrides"]
        ovs["jvm_settings"][service] = jvmrec.check_settings_file(settings, root=ROOT)
        ovs["java_opts_append"][service] = jvmrec.options_text(["jfr"], settings=ROOT / settings)
    regular_path, diag_path = evidence / "prereg.json", evidence / "trace-prereg.json"
    write(regular_path, prereg(args.images, {k:v for k,v in cells.items() if not k.startswith("trace")}))
    write(diag_path, prereg(diagnostic_images, {k:v for k,v in cells.items() if k.startswith("trace")}))
    (evidence / "check.py").write_text(
        'from pathlib import Path\nimport sys\n'
        'directory = Path(__file__).resolve().parent\n'
        'sys.path.insert(0, str(directory.parents[2] / "java" / "perf"))\n'
        'from hop_selftest import check\ncheck(directory)\n'
    )
    overhead = {}
    for role in cells:
        path = diag_path if role.startswith("trace") else regular_path
        images = diagnostic_images if role.startswith("trace") else args.images
        label = base + "-" + role
        output = ROOT / "build" / "perf" / (label + "-workload")
        common = ["--prereg", str(path), "--cell", role, "--images", str(images), "--label", label, "--hop-readout"]
        if role.startswith("closed"):
            argv = ["java/perf/closedloop/run", "--kind", cells[role]["kind"], "--pairs", "1", "--first", "A",
                    "--warmup-seconds", "60", "--out", str(output), *common]
            labels = [label + "-p0-" + letter for letter in ("a", "b")]
        else:
            argv = ["java/loadgen/selftest/run", "open", "--side", "java", "--sessions", "4", "--rate", "4",
                    "--warmup", "5", "--steady", "15", "--variant", "A", *common]
            if role != "open-off":
                argv += ["--per-command-records"]
            if role == "trace-on":
                for service in ("gateway-a", "gateway-b"):
                    argv += ["--jvm-record", service + "=jfr", "--jvm-settings", service + "=" + settings]
            labels = [label]
        result = subprocess.run(argv, cwd=ROOT)
        for full in labels:
            source = ROOT / "build" / "perf" / full
            if not source.is_dir():
                continue
            dest = evidence / "selftest" / role / full
            subprocess.run(["java/scripts/lab-run", "publish", "--from", str(source), "--to", str(dest)], check=True)
            if role.startswith("closed"):
                for file in output.glob("pair-00-" + full[-1].upper() + ".*"):
                    shutil.copyfile(file, dest / file.name)
            if role.startswith("trace") and result.returncode == 0:
                overhead[role] = hop_selftest.gateway_hops(hop_selftest.read(dest / "hop-segments.json"))
        result.check_returncode()
    overhead["difference_us"] = {k: n-overhead["trace-off"][k] for k,n in overhead["trace-on"].items()}
    write(evidence / "diagnostic-overhead.json", overhead)
    on_attempt = evidence / "selftest" / "open-on" / (base + "-open-on")
    hop_replay.compare(evidence, on_attempt)
    hop_selftest.check(evidence)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--images", type=Path, required=True)
    parser.add_argument("--diagnostic-images", type=Path)
    parser.add_argument("--suffix", required=True)
    parser.add_argument("--out", type=Path, required=True)
    run(parser.parse_args())
