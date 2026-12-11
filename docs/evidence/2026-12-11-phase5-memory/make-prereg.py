#!/usr/bin/env python3
"""Design and preregistration of the container-memory measurement (P5-11).

  make-prereg.py design --out E/design.json
  make-prereg.py images --raw IMAGES --out E/images/images.json [--root R]
  make-prereg.py prereg --evidence E --collector-option OPT --collector-doc DOC --thread-option OPT --thread-doc DOC
                        [--root R] [--now UTC]

`design` writes the fixed rules below before the first attempt. `prereg` writes prereg.json after the images are
built and before the first attempt: every cell with its parameters, option strings and limits, the image ids, the
code fingerprint and the SHA-256 of the design, of the shared code and of the two documents the collector and the
thread mode come from. Neither file is ever rewritten.

Four questions, one attempt at a time, in this order:

  budget     what each Java service's memory is made of, idle with 1000 sessions and at 50 commands/s with 1000
             sessions (native memory under load from JFR, at exit from the NMT summary, sampled memory.current, RSS)
  ca-limit   the smallest control-api limit that holds the load with the image's own heap setting
  heap       which fixed heap sizes hold the load with every Java service at 256 MiB, and then (confirm) whether the
             middle one holds it seven more times
  gw-limit   the smallest gateway limit that holds the load (optional: the window may end before it)
"""
import argparse
import copy
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys

PACKAGE = "P5-11"
PREFIX = "p5-11-"
TOPIC = "phase5-memory"
MIB = 1024 * 1024
LAB_MIB = 256
RUNTIME_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
# The caps deploy/docker/java-service.Dockerfile sets. They are appended again verbatim, so that the option string of
# a configuration names every setting that decides its memory.
IMAGE_CAPS = ["-XX:MaxRAMPercentage=50", "-XX:InitialRAMPercentage=25", "-Xss512k", "-XX:MaxDirectMemorySize=32m",
              "-XX:ReservedCodeCacheSize=48m", "-XX:MaxMetaspaceSize=128m"]
EXPERIMENT_PARAMETERS = ("MaxHeapSize", "InitialHeapSize", "MinHeapSize", "ThreadStackSize", "MaxDirectMemorySize",
                         "ReservedCodeCacheSize", "MaxMetaspaceSize", "MaxRAMPercentage", "InitialRAMPercentage")
HEAP_STEPS_MIB = [112, 96, 80, 64, 48]
CONTROL_API_STEPS_MIB = [256, 272, 288, 304, 320, 352, 384]
GATEWAY_STEPS_MIB = [224, 192, 160, 128]
MARGIN_MIB = 16
LEVELS = {
    "idle-1000": {"mode": "idle", "sessions": 1000, "duration_seconds": 60},
    "open-1000": {"mode": "open", "sessions": 1000, "rate": 50, "warmup_seconds": 60, "steady_seconds": 120},
    "open-1000-short": {"mode": "open", "sessions": 1000, "rate": 50, "warmup_seconds": 60, "steady_seconds": 60},
}
PHASES = [
    {"name": "budget-idle", "rule": "first-held", "attempts": 3, "level": "idle-1000", "config": "c-tuned",
     "steps": [{"step": "m320", "limits": {"control-api": 320}},
               {"step": "m384", "limits": {"control-api": 384, "gateway-a": 320, "gateway-b": 320}}],
     "stepped": list(RUNTIME_SERVICES), "records": ["nmt", "native"], "optional": False},
    {"name": "budget-open", "rule": "first-held", "attempts": 3, "level": "open-1000", "config": "c-tuned",
     "steps": [{"step": "m320", "limits": {"control-api": 320}},
               {"step": "m384", "limits": {"control-api": 384, "gateway-a": 320, "gateway-b": 320}}],
     "stepped": list(RUNTIME_SERVICES), "records": ["nmt", "native"], "optional": False},
    {"name": "ca-limit", "rule": "first-held", "attempts": 8, "level": "open-1000-short", "config": "c-tuned",
     "steps": [{"step": f"m{mib}", "limits": {"control-api": mib}} for mib in CONTROL_API_STEPS_MIB],
     "stepped": ["control-api"], "records": [], "optional": False},
    {"name": "heap", "rule": "failed-after-held", "attempts": 3, "level": "open-1000-short",
     "steps": [{"step": f"x{mib}", "config": f"heap-{mib}", "limits": {}} for mib in HEAP_STEPS_MIB],
     "stepped": list(RUNTIME_SERVICES), "records": [], "optional": False},
    {"name": "confirm", "rule": "first-held", "attempts": 7, "level": "open-1000",
     "steps": [{"step": f"x{mib}", "config": f"heap-{mib}", "limits": {}} for mib in HEAP_STEPS_MIB],
     "candidates_from": "heap", "stepped": list(RUNTIME_SERVICES), "records": [], "optional": False},
    {"name": "gw-limit", "rule": "first-failed", "attempts": 3, "level": "open-1000-short", "config": "c-tuned",
     "steps": [{"step": f"g{mib}", "limits": {"control-api": 320, "gateway-a": mib, "gateway-b": mib}}
               for mib in GATEWAY_STEPS_MIB],
     "stepped": ["gateway-a", "gateway-b"], "records": [], "optional": True},
]
DESIGN = {
    "package": PACKAGE,
    "levels": LEVELS,
    "image_caps": IMAGE_CAPS,
    "configs": {"c-tuned": "image caps, collector of P5-6, thread mode of P5-7",
                "heap-<N>": "c-tuned with -Xmx<N>m on every Java service"},
    "phases": PHASES,
    "max_voids_in_a_row": 3,
    "margin_mib": MARGIN_MIB,
    "rules": {
        "held": "the runner exits 0 with verdict passed and no Java service died or failed to start in its limit",
        "void": ("repeated, never a result: a quiet-window hit (read before a kill), no run record, an interrupted "
                 "attempt, a failure before the load, an instrument failure, or a memory or load record that cannot "
                 "be read; three voids in a row end the window"),
        "outside": ("a Java service the phase does not step was killed: repeated like a void attempt and listed, "
                    "because it says nothing about the stepped limit"),
        "step": "accepted when every attempt of the step held; rejected at the first killed or failed attempt",
        "first-held": "steps in order until one is accepted",
        "first-failed": "steps in order until one is rejected; the result is the last accepted step",
        "failed-after-held": "steps in order until one is rejected after one was accepted",
        "confirm": ("the middle accepted heap step (the larger of the two middle ones), then the next smaller "
                    "accepted one"),
        "recommendation": ("the confirmed heap size with every Java service at 256 MiB; when no heap size is "
                           "confirmed, the image's own heap setting with control-api at its smallest accepted limit "
                           "plus 16 MiB and the other services at 256 MiB"),
    },
    "statistic": "median over a step's held attempts; memory figures are means over the attempt's hold or steady window",
    "dropped": {
        "lab per configuration": ("P5-12 runs the lab, the cross matrix and the failover on the defaults chosen here; "
                                  "a lab run per configuration would repeat that"),
        "a-jvm-defaults and b-ram75 with their A/B pairs": ("neither is a candidate default: the question is the heap "
                                                            "and limit of the image's own setting"),
        "levels with 100 and 5000 sessions": ("P4-5 and P5-7 published runs at other session counts; the "
                                              "registered load is 1000 sessions"),
        "header buffers": "the choice of heap and limit does not need a cost per connection",
        "recording overhead": "P5-15 compared runs with and without the native-memory records",
        "OOM threshold per service": ("the limit ladders end at the first killed step, which is that threshold for "
                                      "control-api and the gateways; no published run killed the dispatcher at 256 MiB"),
    },
}


def canonical(doc):
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def phase_of(design, name):
    return next(p for p in design["phases"] if p["name"] == name)


def config_texts(collector, thread):
    """{configuration: option string} appended to each Java service."""
    for option in (collector, thread):
        if not re.fullmatch(r"-(XX:[+-]\w+|D[\w.]+=[\w.-]+)", option or ""):
            raise SystemExit(f"not one JVM option: {option!r}")
    base = " ".join(IMAGE_CAPS + [collector, thread])
    return {"c-tuned": base, **{f"heap-{mib}": f"{base} -Xmx{mib}m" for mib in HEAP_STEPS_MIB}}


# --- the stack -------------------------------------------------------------------------------------------------------
_LAB_CPUSETS = {
    "control-api": "0-1", "dispatcher": "2-3", "gateway-a": "4-5", "gateway-b": "6-7",
    "postgres": "8-11", "migrate": "8-11", "redis": "12-13",
    "device-1": "16", "device-2": "17", "device-3": "18", "device-4": "19",
}


def lab_stack():
    """(limits, cpusets) of the lab plan, as perfkit compares them. A different compose file is refused by the first
    attempt's prereg step, before the stack starts."""
    limits = {}
    for service, cpuset in _LAB_CPUSETS.items():
        if service == "postgres":
            nano, memory, pids = 2_000_000_000, 512 * MIB, 0
        elif service == "redis":
            nano, memory, pids = 1_000_000_000, 256 * MIB, 0
        elif service == "migrate":
            nano, memory, pids = 0, 0, 0
        else:
            nano, memory, pids = 1_000_000_000, 256 * MIB, 128
        limits[service] = {"cpuset": cpuset, "nano_cpus": nano, "memory": memory, "pids_limit": pids}
    return limits, {service: row["cpuset"] for service, row in limits.items()}


def memory_overrides(limits_mib):
    """The runner's memory override fields. A service at the lab's 256 MiB names none; the two gateways share one."""
    out = {}
    if limits_mib.get("gateway-a", LAB_MIB) != limits_mib.get("gateway-b", LAB_MIB):
        raise ValueError("the two gateways share one memory override")
    for service, key in (("control-api", "control_api_mem_limit_mib"), ("dispatcher", "dispatcher_mem_limit_mib"),
                         ("gateway-a", "gateway_mem_limit_mib")):
        mib = int(limits_mib.get(service, LAB_MIB))
        if mib != LAB_MIB:
            out[key] = mib
    return out


_JVMREC = {}


def jvmrec_of(root):
    path = pathlib.Path(root) / "java" / "perf" / "jvmrec.py"
    if path not in _JVMREC:
        spec = importlib.util.spec_from_file_location(f"p511_jvmrec_{len(_JVMREC)}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _JVMREC[path] = module
    return _JVMREC[path]


def cells(design, texts, root):
    """{"<phase>.<step>": cell} in the runner's format. The runner compares parameters, overrides, limits and cpusets;
    this package's own fields are under p511."""
    base, cpusets = lab_stack()
    out = {}
    for phase in design["phases"]:
        for step in phase["steps"]:
            config = step.get("config") or phase["config"]
            mib = {service: int(step["limits"].get(service, LAB_MIB)) for service in RUNTIME_SERVICES}
            text = texts[config]
            if phase["records"]:
                text += " " + jvmrec_of(root).options_text(list(phase["records"]), native_period_s=1)
            limits = copy.deepcopy(base)
            for service, value in mib.items():
                limits[service]["memory"] = value * MIB
            overrides = dict(memory_overrides(mib), java_opts_append={service: text for service in RUNTIME_SERVICES})
            out[f"{phase['name']}.{step['step']}"] = {
                "parameters": dict(design["levels"][phase["level"]]), "overrides": overrides, "limits": limits,
                "cpusets": dict(cpusets),
                "p511": {"phase": phase["name"], "step": step["step"], "config": config, "level": phase["level"],
                         "limits_mib": mib, "stepped": list(phase["stepped"]), "records": list(phase["records"])}}
    return out


# --- images and preregistration --------------------------------------------------------------------------------------

def publish_images(raw, root):
    """images.json as every attempt records it: the runner's own path rewrite, so the evidence file's SHA-256 is the
    images_sha256 in each run.json."""
    path = pathlib.Path(root) / "java" / "loadgen" / "selftest" / "runner.py"
    saved = list(sys.path)
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location("p511_runner_images", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = saved
    return module.publishable_images(raw, root)


def image_ids_of(evidence):
    path = pathlib.Path(evidence) / "images" / "images.json"
    if not path.is_file():
        raise SystemExit("E/images/images.json is missing: run the images step first")
    data = json.loads(path.read_bytes())
    data = data.get("images") if isinstance(data, dict) else data
    found = {row["tag"]: row["image_id"] for row in data or [] if row.get("tag") and row.get("image_id")}
    if not found:
        raise SystemExit("E/images/images.json lists no image")
    return found


def git_state(root):
    """(HEAD, uncommitted paths outside docs/ and README.md)."""
    def out(*args):
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout
    status = [line for line in out("status", "--porcelain").splitlines()
              if not all(p == "README.md" or p.startswith("docs/") for p in line[3:].split(" -> "))]
    return out("rev-parse", "HEAD").strip(), status


def source_of(root, doc, option):
    """The document an option comes from. The option must be written there; it is never guessed."""
    path = pathlib.Path(root) / doc
    if not path.is_file():
        raise SystemExit(f"{doc} is not in the tree")
    data = path.read_bytes()
    if option not in data.decode("utf-8", "replace"):
        raise SystemExit(f"{option} does not appear in {doc}")
    return {"option": option, "path": doc, "sha256": sha256_bytes(data)}


def build_prereg(evidence, root, collector, thread, now, fingerprint, git_sha, git_status):
    """prereg.json's document. `collector` and `thread` are source_of rows."""
    evidence = pathlib.Path(evidence)
    texts = config_texts(collector["option"], thread["option"])
    limits, cpusets = lab_stack()
    return {
        "package": PACKAGE, "created_utc": now,
        "design_sha256": sha256_bytes((evidence / "design.json").read_bytes()),
        "fingerprint": fingerprint, "git_sha": git_sha, "git_status_outside_docs": git_status,
        "image_ids": image_ids_of(evidence), "cpusets": cpusets, "limits": limits, "overrides": {}, "parameters": {},
        "configs": texts, "sources": {"collector": collector, "thread_mode": thread},
        "experiment_parameters": list(EXPERIMENT_PARAMETERS), "cells": cells(DESIGN, texts, root),
        "shared_code": {"common.py": {"sha256": sha256_bytes((evidence / "common.py").read_bytes()),
                                      "source": "P5-6's evidence check.py"}},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="make-prereg.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("design")
    d.add_argument("--out", required=True)
    im = sub.add_parser("images")
    im.add_argument("--raw", required=True)
    im.add_argument("--out", required=True)
    im.add_argument("--root", default=".")
    r = sub.add_parser("prereg")
    for name in ("--evidence", "--collector-option", "--collector-doc", "--thread-option", "--thread-doc"):
        r.add_argument(name, required=True)
    r.add_argument("--root", default=".")
    r.add_argument("--now", default=None)
    args = parser.parse_args(argv)
    if args.cmd == "design":
        out = pathlib.Path(args.out)
        if out.exists():
            raise SystemExit(f"{out} exists; it is never rewritten")
        out.write_text(canonical(DESIGN))
        print(sha256_bytes(out.read_bytes()))
        return 0
    root = pathlib.Path(args.root).resolve()
    if args.cmd == "images":
        out, raw = pathlib.Path(args.out), pathlib.Path(args.raw)
        if out.exists():
            raise SystemExit(f"{out} exists; it is never rewritten")
        published = publish_images(raw.read_bytes(), root)
        out.parent.mkdir(parents=True, exist_ok=True)
        for log in sorted(raw.parent.glob("build-*.log")):
            (out.parent / log.name).write_bytes(publish_images(log.read_bytes(), root))
        out.write_bytes(published)
        print(sha256_bytes(published))
        return 0
    evidence = pathlib.Path(args.evidence).resolve()
    target = evidence / "prereg.json"
    if target.exists():
        raise SystemExit("prereg.json exists; it is never rewritten")
    if (evidence / "design.json").read_text() != canonical(DESIGN):
        raise SystemExit("design.json differs from this script's DESIGN")
    sys.path.insert(0, str(root / "java" / "scripts"))
    import labkit  # noqa: E402
    git_sha, status = git_state(root)
    now = args.now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = build_prereg(evidence, root, source_of(root, args.collector_doc, args.collector_option),
                       source_of(root, args.thread_doc, args.thread_option), now, labkit.fingerprint(root), git_sha,
                       status)
    target.write_text(canonical(doc))
    print(sha256_bytes(target.read_bytes()))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
