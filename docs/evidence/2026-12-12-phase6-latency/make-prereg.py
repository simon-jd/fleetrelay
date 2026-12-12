#!/usr/bin/env python3
"""Design and preregistration of the latency and cache comparison (P6-2).

  make-prereg.py design --out E/design.json
  make-prereg.py images --raw IMAGES --out E/images/images.json [--root R]
  make-prereg.py prereg --evidence E [--root R] [--now UTC]

`design` writes the fixed rules below before the first attempt. `prereg` writes prereg.json after the images are built
and before the first attempt: every cell with its parameters, options and limits, the image ids, the code fingerprint
and the SHA-256 of the design and of the shared code. Neither file is ever rewritten.

Every attempt is a fresh stack on the same images. Within an experiment only the switches of the candidates differ.
An experiment is a list of blocks. Each block runs every variant once and the variant without any switch twice (off1 and
off2), so each block has its own baseline and its own noise.
"""
import argparse
import copy
import datetime
import hashlib
import importlib.util
import json
import pathlib
import subprocess
import sys

PACKAGE = "P6-2"
PREFIX = "p6-2-"
MIB = 1024 * 1024
JAVA_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
GATEWAYS = ("gateway-a", "gateway-b")
# Every switch, the services that read it, and the candidate it belongs to. Each attempt names all of them.
SWITCHES = (
    ("fleetrelay.store.notify-on-create", ("control-api",), "wake"),
    ("fleetrelay.dispatcher.listen-notify", ("dispatcher",), "wake"),
    ("fleetrelay.gateway.callback-keepalive", GATEWAYS, "keepalive"),
    ("fleetrelay.gateway.reclaim-off-read-path", GATEWAYS, "reclaim"),
    ("fleetrelay.control-api.terminal-cache", ("control-api",), "cache"),
)
VARIANTS = {"off1": (), "off2": (), "wake": ("wake",), "keepalive": ("keepalive",), "reclaim": ("reclaim",),
            "all": ("wake", "keepalive", "reclaim"), "cache": ("cache",)}
# More memory than the lab gives: this is a comparison of latency, and a kill would void it. Equal in every variant.
LIMITS_MIB = {"control-api": 384, "dispatcher": 320, "gateway-a": 512, "gateway-b": 512}
COMMANDS = {"mode": "open", "sessions": 1000, "warmup_seconds": 60, "steady_seconds": 120, "per_command_records": True,
            "hop_readout": True}
READS = {"mode": "reads", "rate": 200, "warmup_seconds": 30, "steady_seconds": 60, "read_ids": 1000}


def blocks(variants, count):
    """Block 2n+1 runs the order of block 2n backwards. Each further pair of blocks starts two variants later."""
    out = []
    for index in range(count):
        shift = 2 * (index // 2) % len(variants)
        order = variants[shift:] + variants[:shift]
        out.append(order[::-1] if index % 2 else order)
    return out


EXPERIMENTS = [
    {"name": "c50", "parameters": dict(COMMANDS, rate=50),
     "blocks": blocks(["off1", "wake", "keepalive", "reclaim", "all", "off2"], 4)},
    {"name": "c100", "parameters": dict(COMMANDS, rate=100), "blocks": blocks(["off1", "wake", "off2"], 3)},
    {"name": "reads", "parameters": dict(READS, sessions=100), "blocks": blocks(["off1", "cache", "off2"], 4)},
    {"name": "consoles", "parameters": dict(READS, sessions=1000, observers=1000, observer_rate=0.02),
     "blocks": blocks(["off1", "cache", "off2"], 3)},
]
DESIGN = {
    "package": PACKAGE, "experiments": EXPERIMENTS, "limits_mib": LIMITS_MIB,
    "switches": [{"property": name, "services": list(services), "candidate": owner}
                 for name, services, owner in SWITCHES],
    "variants": {name: list(on) for name, on in VARIANTS.items()},
    "max_failed_in_a_row": 3,
    # What each candidate is meant to make faster. Segments are the hop readout's columns.
    "targets": {"wake": "created_us_to_routed_us", "keepalive": "ack_sent_us_to_ack_status_us",
                "reclaim": "published_us_to_receipt_us"},
    "rules": {
        "whole path": "intended send of a command to the stored final status, from the hop rows of the steady window",
        "held": "the runner exits 0 with verdict passed and no Java service died",
        "void": ("repeated, never a result: a quiet-window hit, no run record, an interrupted attempt, a failure before "
                 "the load, an instrument failure or a record that cannot be read"),
        "failed": "a service died or the load failed; listed, and the same place in the schedule runs again",
        "stop": "three attempts in a row that did not hold end the window",
        "difference": "per block: the variant minus the mean of off1 and off2",
        "noise": "the largest |off2 - off1| over the blocks of the same experiment",
        "lower": "the difference is below zero in every block and its median is larger than the noise",
        "higher": "the difference is above zero in every block and its median is larger than the noise",
        "keep": {
            "wake, keepalive, reclaim": ("c50: the candidate's target segment is lower at p50 or p99 and higher at "
                                         "neither, the whole path is higher at neither p50 nor p99, CPU per command is "
                                         "not higher, and no attempt with the switch failed"),
            "wake, also": "c100: the whole path and CPU per command are not higher, and no attempt with it failed",
            "cache": ("reads: the read latency is lower at p50 or p99, or the primary-key scans are lower, and neither "
                      "percentile is higher; consoles: neither the read p50 and p99 nor the console's time to the final "
                      "status at p50 and p99 is higher; no attempt with the switch failed"),
            "all": "described, not judged",
        },
    },
    "dropped": {
        "closed loop": ("its devices send the next command when the last one ends, so they stay in step with the "
                        "dispatcher's 250 ms scan, and its client polls every 20 ms. The open loop decides"),
        "method tracing": "no candidate was chosen from the split inside the gateway, so no run is traced",
        "scrape load": "the shared poller of P5-14 is merged, and no further change to it is planned",
        "device list cache": "the instruments have no load of console subscriptions. The switch stays off",
    },
}


def canonical(doc):
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def options_of(variant):
    """{service: options} of one variant: every switch named, on or off."""
    on = VARIANTS[variant]
    out = {}
    for service in JAVA_SERVICES:
        out[service] = " ".join(f"-D{name}={'true' if owner in on else 'false'}"
                                for name, services, owner in SWITCHES if service in services)
    return out


def cells(root):
    """{"<experiment>.<variant>": cell} in the runner's format; this package's own fields are under p62."""
    limits, cpusets = lab_stack(root)
    for service, mib in LIMITS_MIB.items():
        limits[service]["memory"] = mib * MIB
    out = {}
    for experiment in EXPERIMENTS:
        for variant in sorted(set(v for block in experiment["blocks"] for v in block)):
            out[f"{experiment['name']}.{variant}"] = {
                "parameters": dict(experiment["parameters"]), "limits": copy.deepcopy(limits), "cpusets": dict(cpusets),
                "overrides": {"control_api_mem_limit_mib": LIMITS_MIB["control-api"],
                              "dispatcher_mem_limit_mib": LIMITS_MIB["dispatcher"],
                              "gateway_mem_limit_mib": LIMITS_MIB["gateway-a"], "java_opts_append": options_of(variant)},
                "p62": {"experiment": experiment["name"], "variant": variant}}
    return out


def lab_stack(root):
    """(limits, cpusets) of the lab plan as P5-11 compared them; a compose file that differs is refused by the first
    attempt before its stack starts."""
    plan = {"control-api": "0-1", "dispatcher": "2-3", "gateway-a": "4-5", "gateway-b": "6-7", "postgres": "8-11",
            "migrate": "8-11", "redis": "12-13", "device-1": "16", "device-2": "17", "device-3": "18", "device-4": "19"}
    special = {"postgres": (2_000_000_000, 512 * MIB, 0), "redis": (1_000_000_000, 256 * MIB, 0), "migrate": (0, 0, 0)}
    limits = {}
    for service, cpuset in plan.items():
        nano, memory, pids = special.get(service, (1_000_000_000, 256 * MIB, 128))
        limits[service] = {"cpuset": cpuset, "nano_cpus": nano, "memory": memory, "pids_limit": pids}
    return limits, dict(plan)


def publish_images(raw, root):
    """images.json as every attempt records it: the runner's own path rewrite."""
    path = pathlib.Path(root) / "java" / "loadgen" / "selftest" / "runner.py"
    saved = list(sys.path)
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location("p62_runner_images", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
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
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout
    status = [line for line in out("status", "--porcelain").splitlines()
              if not all(p == "README.md" or p.startswith("docs/") for p in line[3:].split(" -> "))]
    return out("rev-parse", "HEAD").strip(), status


def image_options(root):
    """The JVM options of the image, as deploy/docker/java-service.Dockerfile writes them out (the later stages only
    append to this value)."""
    lines = (pathlib.Path(root) / "deploy/docker/java-service.Dockerfile").read_text().splitlines()
    found = [line.split("=", 1)[1].strip().strip('"') for line in lines if line.startswith("ENV JAVA_TOOL_OPTIONS=")]
    found = [options for options in found if "${" not in options]
    if len(found) != 1:
        raise SystemExit("java-service.Dockerfile sets JAVA_TOOL_OPTIONS not exactly once")
    return found[0]


def build_prereg(evidence, root, now, fingerprint, git_sha, git_status):
    evidence = pathlib.Path(evidence)
    limits, cpusets = lab_stack(root)
    return {"package": PACKAGE, "created_utc": now, "design_sha256": sha256_bytes((evidence / "design.json").read_bytes()),
            "fingerprint": fingerprint, "git_sha": git_sha, "git_status_outside_docs": git_status,
            "image_ids": image_ids_of(evidence), "image_options": image_options(root), "cpusets": cpusets,
            "limits": limits, "overrides": {}, "parameters": {}, "cells": cells(root),
            "shared_code": {"common.py": {"sha256": sha256_bytes((evidence / "common.py").read_bytes()),
                                          "source": "P5-6's evidence check.py"}}}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="make-prereg.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("switches", help="the properties of the candidates, one per line")
    sub.add_parser("design").add_argument("--out", required=True)
    im = sub.add_parser("images")
    im.add_argument("--raw", required=True)
    im.add_argument("--out", required=True)
    im.add_argument("--root", default=".")
    pr = sub.add_parser("prereg")
    pr.add_argument("--evidence", required=True)
    pr.add_argument("--root", default=".")
    pr.add_argument("--now", default=None)
    args = parser.parse_args(argv)
    if args.cmd == "switches":
        print("\n".join(name for name, _services, _owner in SWITCHES))
        return 0
    if args.cmd in ("design", "images"):
        out = pathlib.Path(args.out)
        if out.exists():
            raise SystemExit(f"{out} exists; it is never rewritten")
        if args.cmd == "design":
            out.write_text(canonical(DESIGN))
        else:
            root, raw = pathlib.Path(args.root).resolve(), pathlib.Path(args.raw)
            out.parent.mkdir(parents=True, exist_ok=True)
            for log in sorted(raw.parent.glob("build-*.log")):
                (out.parent / log.name).write_bytes(publish_images(log.read_bytes(), root))
            out.write_bytes(publish_images(raw.read_bytes(), root))
        print(sha256_bytes(out.read_bytes()))
        return 0
    root, evidence = pathlib.Path(args.root).resolve(), pathlib.Path(args.evidence).resolve()
    target = evidence / "prereg.json"
    if target.exists():
        raise SystemExit("prereg.json exists; it is never rewritten")
    if (evidence / "design.json").read_text() != canonical(DESIGN):
        raise SystemExit("design.json differs from this script's DESIGN")
    sys.path.insert(0, str(root / "java" / "scripts"))
    import labkit  # noqa: E402
    git_sha, status = git_state(root)
    now = args.now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    target.write_text(canonical(build_prereg(evidence, root, now, labkit.fingerprint(root), git_sha, status)))
    print(sha256_bytes(target.read_bytes()))
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
