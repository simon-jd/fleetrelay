#!/usr/bin/env python3
"""P5-6 design and preregistration (G1 against generational ZGC, Serial as context, Java only).

  make-prereg.py design --out DIR
      write DIR/design.json: every rule fixed before the first calibration attempt (arms, recording options,
      durations, calibration procedure, the two-CPU decision, cells, statistics, decision rule, repeat rule)
  make-prereg.py prereg --evidence DIR --images IMAGES.json --cal-steps CAL.jsonl [--runs RUNSDIR] [--root ROOT]
      write DIR/prereg.json from design.json and the calibration ledger (cal.py's cal-steps.jsonl): the rate and
      limits of the held step, the cells (the two-CPU cells only when calibration decided they are needed), the
      code fingerprint, the image ids, the limits and cpusets the held calibration attempts recorded. Refuses to
      overwrite an existing prereg.json (a new preregistration moves the old one to superseded/ by hand).
  make-prereg.py show-arm ARM [--two-cpu]
      print the --java-opts value of one arm (what calibration passes on the command line)

Paths are repository-relative; ROOT is found by walking up from the current directory (or --root).
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import importlib.util
import json
import math
import pathlib
import subprocess
import sys

PACKAGE = "P5-6"
SESSIONS = 1000
LAB_MIB = 256
GROUP_SERVICES = ("control-api", "gateway-a", "gateway-b")
GROUP_KEY = "java_opts_append[" + ",".join(sorted(GROUP_SERVICES)) + "]"
ARMS = {"serial": "-XX:+UseSerialGC", "g1": "-XX:+UseG1GC", "zgc": "-XX:+UseZGC"}
RECORDS = {"kinds": ["gc", "jfr"], "gc_filecount": 2, "gc_filesize_mib": 16, "jfr_maxsize_mib": 16,
           "settings": "java/perf/jvmrec-default.jfc"}
MIN_COUNTED = 10_000
CELLS_1CPU = {
    # cell: (kind, A arm, B arm, label prefix)
    "aa": ("java-aa", "g1", "g1", "p5-6-aa-"),
    "g1-vs-zgc": ("java-only", "g1", "zgc", "p5-6-gz-"),
    "serial-vs-g1": ("java-only", "serial", "g1", "p5-6-sg-"),
}
CELLS_2CPU = {
    "aa-2cpu": ("java-aa", "g1", "g1", "p5-6-aa2-"),
    "g1-vs-zgc-2cpu": ("java-only", "g1", "zgc", "p5-6-gz2-"),
}
WINDOW_ORDER = ["aa", "g1-vs-zgc", "serial-vs-g1", "aa-2cpu", "g1-vs-zgc-2cpu"]


def steady_seconds(rate):
    """The shortest steady window, in whole tens of seconds, that holds at least MIN_COUNTED intended sends."""
    if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate <= 0:
        raise ValueError(f"rate must be a positive number, got {rate!r}")
    seconds = math.ceil(round(MIN_COUNTED / rate, 9))
    return int(math.ceil(seconds / 10.0) * 10)


DESIGN = {
    "package": PACKAGE,
    "schema": "p5-6-design-1",
    "amendments": "the package's amendment AM1 (AM1.1 to AM1.7), settled before any calibration attempt; each "
                  "rule below that rests on one names it as P5-6 AM1.n",
    "sessions": SESSIONS,
    "variant_key": GROUP_KEY,
    "arms": ARMS,
    "arm_rule": "one selector per arm, appended with the same recording options to control-api, gateway-a and "
                "gateway-b (one string for the three services); the dispatcher and the device simulators keep the "
                "image's configuration; heap caps stay the image's (MaxRAMPercentage 50, InitialRAMPercentage 25) "
                "unless calibration raised a memory limit, which is then equal in every arm",
    "experiment_parameters": ["UseSerialGC", "UseG1GC", "UseZGC"],
    "records": dict(RECORDS, services=list(GROUP_SERVICES),
                    note="GC log (gc*=info, safepoint=info, jvmrec's decorations) and JFR with the committed "
                         "default settings on the three group services in every arm, calibration included; the "
                         "GC log is one 16 MiB file that no attempt may rotate (P5-6 AM1.4 (b)): a log with a "
                         "second file fails the attempt (calibration: heap pressure; counted: a failed run). The "
                         "file count of 2 only keeps a rotated log's start readable so that the service is "
                         "named (jvmrec accepts 1 to 64 files, not 0, and a log without rotation would grow in "
                         "tmpfs without bound); the bytes in /tmp are reported as recording memory"),
    "durations": {"pre_idle_seconds": 30, "warmup_seconds": 60, "timeout_ms": 10000,
                  "min_counted_commands": MIN_COUNTED,
                  "steady_rule": "steady_seconds = ceil(10000 / rate), rounded up to whole tens of seconds "
                                 "(50/s: 200 s); calibration runs the same durations as the counted runs"},
    "calibration": {
        "labels": "p5-6-cal-<1c|2c>-<arm>-s<step>-t<try>",
        "published_under": "calibration/",
        "start": {"rate": 50, "gateway_mem_limit_mib": 256, "control_api_mem_limit_mib": 320, "gateway_cpus": 1,
                  "source": "P4-5 at 1,000 sessions: 50 commands/s, gateways 256 MiB, control-api 320 MiB "
                            "(docs/java-port/phase4/P4-5.md, preregistration and calibration table)"},
        "holds": "runner exit 0; loadgen summary not void and without failure; instrument_verdict within; zero "
                 "timeouts, zero receipt-less failures, zero errors; 1,000 sessions connected; no service event "
                 "(oom, die, restart) and no restart or OOM kill in the container state; every JVM record "
                 "complete and the GC log not rotated",
        "consecutive": 2,
        "step_held": "a step holds when every arm of the cell has two consecutive holding attempts at the step's "
                     "rate and limits (the last two attempts of that arm at the step); every attempt is kept",
        "arm_order": "step 0: serial, g1, zgc (two-CPU cell: g1, zgc); a later step runs first the arms whose "
                     "attempt ended the previous step, then the others",
        "memory_step": "an attempt that does not hold because a service was killed at or exited on its memory "
                       "limit (docker oom event, die 137, or exit 3 from -XX:+ExitOnOutOfMemoryError) raises that "
                       "service's limit by 64 MiB in every arm alike (the two gateways together) and starts the "
                       "next step at once; limits only rise",
        "start_failure": "an attempt that fails in its setup step because compose reports an application service "
                         "unhealthy (\"container frj-<label>-<service>-1 is unhealthy\") and that "
                         "java/scripts/lab_signatures.py does not classify as host interference counts as that service "
                         "not starting within its memory limit and raises it like a memory kill (Scope 1: check that "
                         "ZGC starts within the limits; in P5-1's development trial control-api with ZGC did not "
                         "become healthy at 256 MiB, failing exactly this way) (P5-6 AM1.4 (a)); when run.json "
                         "holds setup_state (P5-15 AM2.1), each service's status, health, OOM kill, exit code, "
                         "restart count and OutOfMemoryError line count are reported with the attempt, and a "
                         "service whose state shows an OOM kill, exit 137 or 3, or OutOfMemoryError lines counts "
                         "as not starting within its limit too",
        "gc_log_rotation": "an attempt whose only failure is a GC log that rotated (the record step fails when the "
                           "log's start rotated away; its error names the service, P5-15 AM2.2) counts as a memory "
                           "kill of the services whose logs rotated: a "
                           "log that outgrows the preregistered file is a collector under heap pressure (ZGC wrote "
                           "14.8 MB of GC log in 4 s during an allocation-stall storm in a 24 MiB heap, JDK 25, "
                           "measured while preparing), and the next step raises those limits by 64 MiB "
                           "(P5-6 AM1.4 (b))",
        "rate_step": "an attempt that does not hold with timeouts, sender lag or instrument_verdict beyond and no "
                     "memory event halves the rate (same limits) for every arm and starts the next step; the "
                     "steady window follows the steady rule",
        "rate_floor": "at most four halvings; a cell that still does not hold on rate grounds escalates",
        "host_interference": "an attempt classified as host interference (java/scripts/lab_signatures.py) does not "
                             "hold; the arm runs again at the same step (its consecutive count starts again)",
        "max_attempts_per_arm_step": 6,
        "ceiling_mib": 1024,
        "escalate": "a limit above 1024 MiB for any service; a rate failure after four halvings; an attempt that "
                    "does not hold for a reason that is neither a memory kill, a rate failure nor host "
                    "interference; more than six attempts of one arm at one step",
        "zgc_holds": "the step at which the one-CPU cell is taken has two consecutive ZGC attempts that held 1,000 "
                     "sessions for the preregistered durations",
        "two_cpu": {
            "decided_on": "the two consecutive held ZGC attempts at the held one-CPU step (P5-6 AM1.6)",
            "needed_when": "for gateway-a or gateway-b in either attempt: at least one ZGC allocation stall in the "
                           "steady window (GC log 'Allocation Stall' lines), or the gateway's cgroup throttled in "
                           "at least 10 % of the steady window's CPU periods (nr_throttled over the window divided "
                           "by the window's length in periods of the cgroup's verified cpu.max, Docker's 100 ms "
                           "when not recorded); the throttled time's share of the window is reported beside it "
                           "(P5-6 AM1.6)",
            "control_api": "the same test on control-api; when the gateways and control-api both meet it, escalate "
                           "(P5-1's two-CPU gateway plan does not combine with a two-CPU control-api); control-api "
                           "alone meeting it is reported, not a cell: the tables give control-api's throttled time "
                           "per run at one CPU and the conclusion states the limit (P5-6 AM1.2)",
            "cell": "when needed: g1-vs-zgc-2cpu and aa-2cpu, every arm with gateway_cpus 2 (plan gateways-2cpu), "
                    "calibrated by the same procedure (labels p5-6-cal-2c-…, arms g1 and zgc) starting from the "
                    "held one-CPU rate and limits; a two-CPU difference is judged only against aa-2cpu's noise "
                    "(P5-6 AM1.1)",
            "throttled_share_threshold": 0.10,
        },
    },
    "cells": {name: {"kind": kind, "A": a, "B": b, "label_prefix": prefix}
              for name, (kind, a, b, prefix) in {**CELLS_1CPU, **CELLS_2CPU}.items()},
    "aa_arm": "g1 (the arm common to both comparisons) (P5-6 AM1.1)",
    "window_order": WINDOW_ORDER,
    "pairs": 5,
    "pair_order": "pair k runs A first when k is even and B first when k is odd (first = A)",
    "statistics": {
        "latency": "steady-window p99 and p99.9 of submission to acknowledgement, from the CO-corrected ack.hlog "
                   "intervals whose intended send times fall in the steady window (HdrHistogram, microseconds); "
                   "each table states the count its p99.9 rests on; receipt is reported as context",
        "pauses": "per service and run, from the GC log: the stop-the-world pauses whose end falls in the steady "
                  "window (Serial and G1: the [gc] pause lines; generational ZGC: Pause Mark Start, Pause Mark End, "
                  "Pause Relocate Start of every generation): count, total ms, max ms, nearest-rank p99 ms",
        "zgc_stalls": "ZGC allocation stalls in the steady window (count, total ms, max ms) next to its pauses: a "
                      "stall stops the allocating thread and is not a pause; ZGC collection lines and concurrent "
                      "phases are work beside the application and are not pauses",
        "jfr_cross_check": "every GC-log pause inside the JFR recording's span (its earliest event to its last "
                           "jdk.JavaThreadStatistics heartbeat) has a jdk.GCPhasePause event with the same gcId (ZGC: the same name without "
                           "the generation prefix), counts equal per gcId, durations within 0.05 ms + 1 %; pauses "
                           "outside the span (before the recording started or after its last flush) are counted "
                           "and reported, never matched",
        "cpu": "per service: cgroup usage_usec over the steady window, interpolated at its edges, divided by the "
               "commands acknowledged in it (the count of the acknowledgement histogram's steady intervals, as "
               "P4-5 did; P5-6 AM1.7), x 1000; nr_throttled and throttled_usec over the same window",
        "memory": "per service: mean and maximum of memory.current and of VmRSS over the steady window, "
                  "memory.peak at its end; the GC log and JFR bytes in /tmp at read-out (tmpfs, charged to "
                  "memory.current) next to them",
    },
    "decision_rule": {
        "per_pair_value": "each statistic is one value per run; per arm the median over the five used pairs",
        "noise": "for each statistic and service: the largest absolute per-pair difference (A minus B) over the "
                 "five used pairs of the A/A cell of the same CPU plan, as P4-4 did (P5-6 AM1.3)",
        "rule": "B median minus A median is a difference when its absolute value is strictly larger than the noise "
                "of the same statistic (equal is within noise); otherwise within noise; every table shows the "
                "noise next to the difference (P5-6 AM1.3)",
        "after_data": "the rule is not changed after seeing the data",
        "recommendation": "P5-12's input: keep Serial, select G1 or select ZGC, at the memory limit the cell ran "
                          "at; a collector that is better on latency and worse on memory or CPU beyond noise is "
                          "stated as such",
    },
    "repeat": {
        "failed": "runner exit not 0, instrument_verdict not within, any service event, a restart or OOM kill in "
                  "the container state, an incomplete JVM record or a rotated GC log: the run stays, the pair is "
                  "repeated whole; timeouts, receipt-less failures and errors in a counted run are results "
                  "(reported per run), not a failure (P5-6 AM1.5)",
        "void": "quiet.voided_groups: a quiet-window hit, a sample gap longer than three intervals, or no sample in "
                "the pair's span",
        "label": "<cell prefix>t<r>-p<k>-<a|b> through --only-pair k, r = 2, 3, 4",
        "max_repeats_per_pair": 3,
        "used_try": "the first valid try of the pair; a try after a valid try is a check failure",
        "escalate": "a fourth failure or void of one pair; a failure that is neither host interference nor a "
                    "memory kill at the calibrated limit, which includes a load-generator self-saturation verdict "
                    "beyond its limit (P5-6 AM1.5; Escalate: the load generator saturates)",
    },
    "host": {"marker": "the host-marker rules (a) to (d) of Common to phase 5",
             "quiet_window": "java/perf/quietwatch with prefix p5-6- for every segment, the manifest exported",
             "summaries": "window/hostyield-<segment>.jsonl and window/quiet-<segment>.jsonl (neutral summaries)"},
}


# --- repository ---------------------------------------------------------------------------------------------------

def find_root(start=None):
    here = pathlib.Path(start or pathlib.Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / "java" / "perf" / "perfkit.py").is_file():
            return candidate
    raise SystemExit("run from inside the repository (or give --root)")


def _load(root, name, rel):
    path = pathlib.Path(root) / rel
    if str(path.parent) not in sys.path:
        # labkit imports its sibling harness module, as the tools do when run from java/scripts.
        sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def recording_options(root, records=None):
    """The recording tokens of every arm (jvmrec.options_for with the design's sizes and settings)."""
    records = records or RECORDS
    jvmrec = _load(root, "p56_jvmrec", "java/perf/jvmrec.py")
    tokens = jvmrec.options_for(records["kinds"], settings=pathlib.Path(root) / records["settings"],
                                gc_filecount=records["gc_filecount"], gc_filesize_mib=records["gc_filesize_mib"],
                                jfr_maxsize_mib=records["jfr_maxsize_mib"])
    return " ".join(tokens)


def arm_value(arm, recording):
    if arm not in ARMS:
        raise ValueError(f"unknown arm {arm!r}")
    return f"{ARMS[arm]} {recording}"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


# --- calibration ledger -------------------------------------------------------------------------------------------

def read_jsonl(path):
    text = pathlib.Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def load_check(root):
    """check.py next to this file (prep/ or the evidence directory): one implementation of the calibration rules."""
    import os
    os.environ.setdefault("P56_ROOT", str(root))
    spec = importlib.util.spec_from_file_location("p56_check", pathlib.Path(__file__).resolve().parent / "check.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["p56_check"] = module
    spec.loader.exec_module(module)
    return module


def two_cpu_decision(rows):
    """The decision row cal.py appended, or ValueError."""
    rows = [r for r in rows if r.get("kind") == "two-cpu-decision"]
    if len(rows) != 1:
        raise ValueError(f"expected one two-CPU decision row, found {len(rows)}")
    return rows[0]


# --- prereg -------------------------------------------------------------------------------------------------------

def cell_overrides(rate_step, recording, arm_a, gateway_cpus):
    overrides = {"java_opts_append": {s: arm_value(arm_a, recording) for s in GROUP_SERVICES}}
    if rate_step["gateway_mem_limit_mib"] != LAB_MIB:
        overrides["gateway_mem_limit_mib"] = rate_step["gateway_mem_limit_mib"]
    if rate_step["control_api_mem_limit_mib"] != LAB_MIB:
        overrides["control_api_mem_limit_mib"] = rate_step["control_api_mem_limit_mib"]
    if rate_step.get("dispatcher_mem_limit_mib", LAB_MIB) != LAB_MIB:
        overrides["dispatcher_mem_limit_mib"] = rate_step["dispatcher_mem_limit_mib"]
    if gateway_cpus == 2:
        overrides["gateway_cpus"] = 2
        overrides["cpuset_plan"] = "gateways-2cpu"
    return overrides


def cell_parameters(rate):
    d = DESIGN["durations"]
    return {"mode": "open", "sessions": SESSIONS, "rate": rate, "warmup_seconds": d["warmup_seconds"],
            "steady_seconds": steady_seconds(rate), "timeout_ms": d["timeout_ms"],
            "pre_idle_seconds": d["pre_idle_seconds"], "pairs": DESIGN["pairs"], "first": "A"}


def stack_of(run):
    """(limits, cpusets) of a calibration attempt: run.json's own when it recorded them (a run with --prereg), else
    the values verify_stack read back from every container (HostConfig CpusetCpus, NanoCpus, Memory, PidsLimit; a
    null PidsLimit is 0, as perfkit.limits_of writes it). verify_stack refuses a container whose values differ from
    perfkit's expected stack, so the two agree for a run that passed verification."""
    if run.get("limits") and run.get("cpusets"):
        return run["limits"], run["cpusets"]
    limits = {}
    for service, entry in sorted((run.get("verified_stack") or {}).items()):
        host = entry["HostConfig"]
        limits[service] = {"cpuset": host.get("CpusetCpus") or "", "nano_cpus": int(host.get("NanoCpus") or 0),
                           "memory": int(host.get("Memory") or 0), "pids_limit": int(host.get("PidsLimit") or 0)}
    if not limits:
        raise ValueError(f"{run.get('label')}: no verified stack")
    return limits, {service: row["cpuset"] for service, row in limits.items()}


def build_prereg(*, held_step, design, design_sha256, rows, images_rows, images_sha256, fingerprint, git_sha,
                 git_status_outside_docs, runs, recording, created_utc):
    """prereg.json as a dict. ``runs`` maps a calibration label to its run.json (dict)."""
    one = held_step(rows, "1c")
    decision = two_cpu_decision(rows)
    if decision.get("escalate"):
        raise ValueError("the two-CPU decision escalated: no preregistration")
    cells = {}
    calibration = {"1c": one, "two_cpu": {k: decision[k] for k in ("needed", "reasons", "gateways", "control_api")
                                          if k in decision}}
    plans = [("1c", one, CELLS_1CPU, 1)]
    if decision["needed"]:
        two = held_step(rows, "2c")
        calibration["2c"] = two
        plans.append(("2c", two, CELLS_2CPU, 2))
    for cal_cell, step, table, cpus in plans:
        stacks = set()
        limits = cpusets = None
        for arm_labels in step["labels"].values():
            for label in arm_labels:
                run = runs[label]
                limits, cpusets = stack_of(run)
                stacks.add(json.dumps([limits, cpusets], sort_keys=True))
        if len(stacks) != 1:
            raise ValueError(f"{cal_cell}: the held attempts recorded different limits or cpusets")
        for name, (kind, a, b, _prefix) in table.items():
            cells[name] = {
                "kind": kind, "variant_key": GROUP_KEY,
                "variants": {"A": arm_value(a, recording), "B": arm_value(b, recording)},
                "overrides": cell_overrides(step, recording, a, cpus),
                "parameters": cell_parameters(step["rate"]),
                "limits": copy.deepcopy(limits), "cpusets": copy.deepcopy(cpusets),
            }
    one_cells = {name: cells[name] for name in CELLS_1CPU}
    first_cell = one_cells["aa"]
    return {
        "package": PACKAGE, "schema": "p5-6-prereg-1",
        "description": "P5-6 preregistration: G1 against generational ZGC on control-api and both gateways at "
                       "1,000 open-loop sessions, Serial (the image's ergonomic default at the lab's limits) as "
                       "context, Java only. Written after calibration and before the first counted run; never "
                       "edited afterwards.",
        "created_utc": created_utc,
        "design": design, "design_sha256": design_sha256,
        "kind": "java-only", "device_side": "go",
        "fingerprint": fingerprint, "git_sha": git_sha, "git_status_outside_docs": git_status_outside_docs,
        "image_ids": {row["tag"]: row["image_id"] for row in images_rows}, "images_sha256": images_sha256,
        "experiment_parameters": list(design["experiment_parameters"]),
        "cpuset_plan": "lab", "cpusets": copy.deepcopy(first_cell["cpusets"]),
        "limits": copy.deepcopy(first_cell["limits"]), "overrides": {}, "parameters": {},
        "recording": {"options": recording, "records": dict(RECORDS), "services": list(GROUP_SERVICES)},
        "calibration": calibration,
        "cells": cells,
        "window_order": [name for name in WINDOW_ORDER if name in cells],
        "label_prefixes": {name: DESIGN["cells"][name]["label_prefix"] for name in cells},
    }


def git_out(root, *args):
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return proc.stdout


def main(argv=None):
    parser = argparse.ArgumentParser(prog="make-prereg.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("design")
    d.add_argument("--out", required=True)
    p = sub.add_parser("prereg")
    p.add_argument("--evidence", required=True)
    p.add_argument("--images", required=True)
    p.add_argument("--cal-steps", required=True)
    p.add_argument("--runs", default="build/perf", help="where the calibration attempts are (default build/perf)")
    s = sub.add_parser("show-arm")
    s.add_argument("arm", choices=sorted(ARMS))
    args = parser.parse_args(argv)
    root = find_root(args.root)
    if args.cmd == "design":
        out = pathlib.Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        target = out / "design.json"
        if target.exists():
            print(f"{target} exists: the design is fixed", file=sys.stderr)
            return 2
        target.write_text(json.dumps(DESIGN, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(sha256_bytes(target.read_bytes()))
        return 0
    if args.cmd == "show-arm":
        print(arm_value(args.arm, recording_options(root)))
        return 0
    evidence = pathlib.Path(args.evidence)
    target = evidence / "prereg.json"
    if target.exists():
        print(f"{target} exists: prereg.json is never edited (a new preregistration supersedes it by hand)",
              file=sys.stderr)
        return 2
    design_bytes = (evidence / "design.json").read_bytes()
    design = json.loads(design_bytes)
    if design != json.loads(json.dumps(DESIGN)):
        print("design.json differs from this script's design", file=sys.stderr)
        return 2
    rows = read_jsonl(args.cal_steps)
    runs_dir = pathlib.Path(args.runs)
    runs_dir = runs_dir if runs_dir.is_absolute() else root / runs_dir
    runs = {}
    for row in rows:
        path = runs_dir / row.get("label", "") / "run.json"
        if row.get("label") and path.is_file():
            runs[row["label"]] = json.loads(path.read_text(encoding="utf-8"))
    images_bytes = pathlib.Path(args.images).read_bytes()
    labkit = _load(root, "p56_labkit", "java/scripts/labkit.py")
    status = [line for line in git_out(root, "status", "--porcelain").splitlines()
              if line[3:].split("/", 1)[0] not in ("docs", "README.md") and line[3:] != "README.md"]
    try:
        doc = build_prereg(
            held_step=load_check(root).held_step, design=design, design_sha256=sha256_bytes(design_bytes), rows=rows, images_rows=json.loads(images_bytes),
            images_sha256=sha256_bytes(images_bytes), fingerprint=labkit.fingerprint(root),
            git_sha=git_out(root, "rev-parse", "HEAD").strip(), git_status_outside_docs=status, runs=runs,
            recording=recording_options(root),
            created_utc=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"))
    except (KeyError, ValueError) as exc:
        print(f"no preregistration: {exc}", file=sys.stderr)
        return 2
    target.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(sha256_bytes(target.read_bytes()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
