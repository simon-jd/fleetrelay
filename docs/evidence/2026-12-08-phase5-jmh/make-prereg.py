#!/usr/bin/env python3
"""Design, runner parameter files and preregistration of the JMH measurement (P5-10).

  make-prereg.py design  --out E/design.json
  make-prereg.py params  --design E/design.json --out-dir E/params [--held E/window/cal-steps.jsonl]
  make-prereg.py prereg  --design E/design.json --evidence E --p55 <P5-5 commit> [--root .] [--now UTC]

`design` writes every rule fixed before the first calibration attempt (cells, benchmark lists, the calibration ladder,
the stability rule, the JVM options, the statistic and the decision rule). `params` writes the runner's parameter
files: one per calibration step and benchmark set, and, once calibration has held both sets, one per counted cell and
first variant. `prereg` resolves the two commits (B is P5-5's commit on the integration branch, A its only parent),
checks the parent relation and the changed paths, and writes prereg.json with the held steps, each set's calibration
outcome (held, or held-last with its calibration-unstable rows and the attempts they come from: P5-10 AM3), every
parameter file's SHA-256, the code fingerprint and the image's JVM options read from the Dockerfile at that tree.

Nothing here runs a benchmark, a build or Docker.
"""
from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import json
import pathlib
import re
import shlex
import subprocess
import sys

PACKAGE = "P5-10"
PREFIX = "p5-10-"
TOPIC = "phase5-jmh"
NS = "dev.fleetrelay."

# Benchmark families as the benchmark sources name them (P5-4; Struct per P5-4 AM1).
FAMILIES = {
    "struct": ["gateway.delivery.StructBench.jsonToStruct", "gateway.delivery.StructBench.structToText",
               "gateway.delivery.StructBench.structToJsonReference"],
    "digest": ["devicesim.DigestBench.fingerprint"],
    "outbound": [f"benchmarks.OutboundBench.{lane}_p{n}" for lane in ("reliable", "telemetry") for n in (1, 2, 4, 8)],
    "gomux": ["benchmarks.GoMuxFilterBench.filter", "benchmarks.GoMuxFilterBench.filterShared4"],
    "controls": ["benchmarks.Controls.consumed", "benchmarks.Controls.unconsumed"],
}
REFERENCE_ROWS = ["gateway.delivery.StructBench.structToJsonReference"]
# design.json's SHA-256 before P5-10 AM3 (the design segment s1 recorded; P5-10 AM3.6)
SUPERSEDED_DESIGN_SHA256 = "b90164f1838fcff4c9a471e8b0ec80c0ab23fffe755c2efeb2a61b650bb22823"
NEGATIVE_CONTROL = "Controls.unconsumed"


def pattern(names):
    return "^" + re.escape(NS) + "(" + "|".join(re.escape(n) for n in names) + ")$"


SETS = {
    # the before/after set: the two classes P5-5 changes, plus the negative control (the runner adds the baseline)
    "ab": FAMILIES["outbound"] + FAMILIES["gomux"] + ["benchmarks.Controls.unconsumed"],
    # the other benchmarks, one jar
    "one": FAMILIES["struct"] + FAMILIES["digest"] + FAMILIES["controls"],
}

# Result rows per JMH run of each set, the baseline the runner adds included (P5-4 smoke test: 67 rows = Struct 36,
# Digest 6, Outbound 16, GoMuxFilter 6, Controls 3).
RESULTS = {"ab": 16 + 6 + 1 + 1, "one": 36 + 6 + 2 + 1}
FORK_OVERHEAD_S = 1.5   # JVM start and JMH set-up per fork, from P5-4's self-test runs

# Calibration ladder (Scope 1). Step 0 is P5-4's self-test setting (500 ms iterations, 2 warm-up, 3 measured) made
# long enough to estimate a between-fork spread: 3 forks, 1 s iterations, 5 + 5. Later steps add warm-up first (a fork
# still warming shows as a trend inside the fork), then measurement iterations (averages out per-iteration noise),
# then forks (a range over more forks is a stricter test). The last step is the calibration budget: a run of the
# before/after set takes about 43 min there, so a window of 20 such runs stays under a day.
LADDER = [
    {"forks": 3, "warmup_iterations": 5, "warmup_time": "1s", "iterations": 5, "time": "1s"},
    {"forks": 3, "warmup_iterations": 10, "warmup_time": "1s", "iterations": 5, "time": "1s"},
    {"forks": 3, "warmup_iterations": 10, "warmup_time": "1s", "iterations": 10, "time": "1s"},
    {"forks": 5, "warmup_iterations": 10, "warmup_time": "1s", "iterations": 10, "time": "1s"},
]

DESIGN = {
    "package": PACKAGE,
    "topic": TOPIC,
    "amendments": "P5-10 AM1 (AM1.1-AM1.13), AM2 (AM2.1) and AM3 (AM3.1-AM3.7); the runner changes of P5-4 AM2",
    "superseded_designs": [
        {"sha256": SUPERSEDED_DESIGN_SHA256, "segments": ["s1"],
         "why": ("design.json before P5-10 AM3: segment s1's calibration attempts ran under it; AM3 changes no "
                 "calibration parameter file, so those attempts stand under this design (P5-10 AM3.6)")},
    ],
    "label_prefix": PREFIX,
    "runner": "java/benchmarks/run",
    "namespace": NS,
    "families": FAMILIES,
    "reference_rows": REFERENCE_ROWS,
    "reference_label": "library reference, on no service path",
    "negative_control": NEGATIVE_CONTROL,
    "sets": SETS,
    "jvm": {
        "source": ("deploy/docker/java-service.Dockerfile ENV JAVA_TOOL_OPTIONS (the image's caps, verbatim: the one "
                   "line that sets the value, not the variant stages that extend it)"),
        "append": ["-XX:MaxRAM=256m", "-XX:+UseSerialGC"],
        "why": ("the benchmarks run on the host with no container limit: MaxRAM gives the image's percentage caps the "
                "lab's 256 MiB, and the collector is the one the image's JVM selects ergonomically in the lab's "
                "1-CPU 256 MiB container (Serial), named because the host's CPU count would select G1"),
        "expected_flags": {"UseSerialGC": "true", "MaxRAM": "268435456", "MaxHeapSize": "134217728",
                           "ThreadStackSize": "512", "MaxDirectMemorySize": "33554432",
                           "ReservedCodeCacheSize": "50331648", "MaxMetaspaceSize": "134217728",
                           "ExitOnOutOfMemoryError": "true"},
    },
    "cpuset": {"name": "performance",
               "why": ("the runner's named set of P-cores (0-15, P4-1 plan); the largest group (8 producers and 1 "
                       "consumer) needs at least 9 CPUs, which P4-1's unused P-core pair (14-15) cannot give, and no "
                       "lab stack runs during the window")},
    "results_per_run": RESULTS,
    "timeout_rule": "timeout_s = 2 x the estimated run length + 300 s (estimate: rows x forks x (warm-up + measurement + 1.5 s))",
    "runner_fixed": {"fold_factor": 3, "expect_folded": [NEGATIVE_CONTROL], "pairs": 1},
    "prereg_binding": ("every counted attempt runs with --prereg prereg.json (P5-4 AM2.2) and records its path and "
                       "SHA-256 at its start; check.py fails a counted run whose prereg_sha256 differs from the "
                       "published file's; the before/after and A/A cells use an explicit --b (P5-4 AM2.1) and every "
                       "attempt of them records separate_builds true with two build logs; the one-jar cell and "
                       "calibration record separate_builds false (P5-10 AM1.12)"),
    "calibration": {
        "ladder": LADDER,
        "label": "p5-10-cal-<set>-s<step>-t<try>",
        "rev": "A",
        "stability": {
            "statistic": ("between-fork spread of one result row in one JMH run: (max - min) / median of the fork "
                          "means, a fork mean being the mean of its measurement iterations (JMH rawData)"),
            "max_spread_single_thread": 0.05,
            "max_spread_multi_thread": 0.10,
            "attempt_stable": "every row of the set within its limit in both JMH runs of one attempt (pairs 1: two runs)",
        },
        "consecutive": 2,
        "step_held": ("a step holds when two consecutive attempts at that step are stable (P5-10 AM1.6, P4-5 AM6); an "
                      "unstable attempt ends the step and the next ladder step starts"),
        "held_last": ("an unstable attempt at the last ladder step ends the set's calibration with the outcome "
                      "held-last at that step: its counted runs use the last step's forks and iterations; a void or "
                      "failed attempt there is repeated as for every step and is not an outcome; the last step is "
                      "the largest budget of the ladder above (P5-10 AM3.1)"),
        "calibration_unstable": ("the rows of a held-last set over their limit in either run of any stable or "
                                 "unstable attempt of that set at the last step; check.py computes the list from the "
                                 "attempts' JMH results, prereg.json records it (calibration_unstable, with "
                                 "calibration_unstable_attempts) and check.py recomputes it; a held set's list is "
                                 "empty (P5-10 AM3.2)"),
        "calibration_unstable_rows": ("measured, tabled and judged as every row (the decision rule unchanged); every "
                                      "results table labels them calibration-unstable with the largest last-step "
                                      "between-fork spread (P5-10 AM3.3)"),
        "void": ("an attempt overlapping a quiet-window hit, or a failed attempt, is repeated at the same step and "
                 "restarts the consecutive count; at most 3 repeats per step, a fourth void or failed attempt "
                 "escalates (P5-10 AM1.6)"),
        "escalate": ["a sanity check fails (setup assertion, fold check, Outbound regime check, jar identity)",
                     "a fourth void or failed attempt at one step"],
    },
    "cells": {
        "ab": {"kind": "before-after", "set": "ab", "revs": {"A": "A", "B": "B"}, "pairs": 5,
               "separate_builds": True},
        "aa": {"kind": "aa", "set": "ab", "revs": {"A": "A", "B": "A"}, "pairs": 5, "separate_builds": True},
        "one": {"kind": "single", "set": "one", "revs": {"A": "B"}, "pairs": 3, "separate_builds": False},
    },
    "order": {
        "pair_first": "pair k runs A first when k is even and B first when k is odd (runner pairs 1, first A / B)",
        "window": "for k in 0..4: ab-p<k> then aa-p<k> when k is even, aa-p<k> then ab-p<k> when k is odd; then "
                  "one-p0..p2",
    },
    "labels": {"counted": "p5-10-<cell>-p<k>-t<try>", "calibration": "p5-10-cal-<set>-s<step>-t<try>"},
    "repeat": ("a void (quiet-window hit) or failed pair is kept and repeated as try t+1, at most three repeats per "
               "pair, then escalate (as P5-6 item 3); a failed run whose cause is a sanity check escalates at once"),
    "group": ("one runner attempt (one pair: two JMH runs, every fork set of both); the runner records start and end "
              "per run, not per fork set, so a quiet-window hit voids the attempt"),
    "statistic": {
        "row": "(benchmark, mode, threads, params)",
        "per_run": "JMH's score and scoreError (99.9 % half-width) from jmh.json",
        "cell": "median over the cell's used pairs of each variant's score; difference = median(B) - median(A)",
        "jmh_error": "median(scoreError of A) + median(scoreError of B)",
        "aa_range": "largest |B - A| of the row over the A/A cell's used pairs",
        "single": "median score, min..max and median scoreError over the one cell's runs (both runs of each try)",
    },
    "decision": ("a before/after difference counts only when |difference| is strictly greater than both the JMH error "
                 "and the A/A range of the same row; otherwise it is reported as within"),
    "i4": {"parent": "B has exactly one parent and it is A",
           "paths": "every path of the committed `git diff --name-only A B` matches P5-5's allowed paths",
           "benchmarks_tree": "A and B hold the same java/benchmarks tree (the runner refuses otherwise)"},
    "p55_allowed_paths": [
        "java/fleetrelay-runtime/src/main/java/dev/fleetrelay/runtime/GoMuxFilter.java",
        "java/fleetrelay-relay/src/main/java/dev/fleetrelay/relay/Outbound.java",
        "java/fleetrelay-runtime/src/test/*",
        "java/fleetrelay-relay/src/test/*",
        "java/jcstress-tests/src/main/java/dev/fleetrelay/jcstress/relay/*",
        "docs/java-port/phase5/P5-5.md",
        "java/stream-gateway/src/test/java/dev/fleetrelay/gateway/ws/WsBackpressureIT.java",
        "java/stream-gateway/src/test/java/dev/fleetrelay/gateway/ws/WsConcurrencyIT.java",
        "docs/java-port/contract-inventory.md",
        "README.md",
    ],
    "jar_sha256": "runs/<label>/run.json builds.<A|B>.jar_sha256 (calibration: calibration/<label>/run.json)",
    "per_command": {
        "gateway.delivery.StructBench.jsonToStruct": "1 per command the gateway delivers (DeliveryLoop)",
        "gateway.delivery.StructBench.structToText": "1 per telemetry message the gateway receives (ConnectService)",
        "gateway.delivery.StructBench.structToJsonReference": "none (no service calls it)",
        "devicesim.DigestBench.fingerprint": ("1 per command a Java simulated device receives (DeviceState); the lab's "
                                              "devices are the Go simulators"),
        "benchmarks.OutboundBench.reliable": "1 push and 1 poll per reliable frame to one console session",
        "benchmarks.OutboundBench.telemetry": "1 put per telemetry frame to one console session, drains coalesce",
        "benchmarks.GoMuxFilterBench": ("1 per HTTP request on each Java service (control-api: one per command "
                                        "submission; the benchmark's mux holds the gateway's routes)"),
    },
}


def canonical(doc):
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def git(root, *args):
    proc = subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout


# --- runner parameter files ------------------------------------------------------------------------------------------

def image_java_tool_options(dockerfile_text):
    """The options of the Dockerfile's `ENV JAVA_TOOL_OPTIONS="..."` line that sets the image's caps, as a list.

    Exactly one line sets the value; any other `ENV JAVA_TOOL_OPTIONS` line must extend the earlier value
    (start with `${JAVA_TOOL_OPTIONS}`): those are the image variants' stages and build arguments, which append
    nothing to the default image."""
    found = re.findall(r'^ENV JAVA_TOOL_OPTIONS="([^"]*)"\s*$', dockerfile_text, re.M)
    base = [value for value in found if not value.startswith("${JAVA_TOOL_OPTIONS}")]
    if len(base) != 1:
        raise SystemExit(f"expected one ENV JAVA_TOOL_OPTIONS line that sets the image's caps, found {len(base)}")
    if "$" in base[0]:
        raise SystemExit("the image's ENV JAVA_TOOL_OPTIONS line refers to a variable")
    if len(re.findall(r'^ENV JAVA_TOOL_OPTIONS\b', dockerfile_text, re.M)) != len(found):
        raise SystemExit("an ENV JAVA_TOOL_OPTIONS line is not of the form ENV JAVA_TOOL_OPTIONS=\"...\"")
    return shlex.split(base[0])


def jvm_options(design, dockerfile_text):
    return image_java_tool_options(dockerfile_text) + list(design["jvm"]["append"])


def seconds(text):
    m = re.fullmatch(r"([1-9][0-9]*)(ms|s|m)", text)
    return int(m.group(1)) * {"ms": 0.001, "s": 1, "m": 60}[m.group(2)]


def estimate_run_s(design, set_name, step):
    """The expected length of one JMH run of a set at a ladder step, seconds."""
    s = design["calibration"]["ladder"][step]
    per_fork = s["warmup_iterations"] * seconds(s["warmup_time"]) + s["iterations"] * seconds(s["time"]) \
        + FORK_OVERHEAD_S
    return design["results_per_run"][set_name] * s["forks"] * per_fork


def timeout_s(design, set_name, step):
    return int(2 * estimate_run_s(design, set_name, step) + 300)


def runner_params(design, set_name, step, first, options):
    fixed = design["runner_fixed"]
    params = {
        "include": [pattern(design["sets"][set_name])],
        **design["calibration"]["ladder"][step],
        "jvm_options": list(options),
        "cpuset": design["cpuset"]["name"],
        "timeout_s": timeout_s(design, set_name, step),
        "pairs": fixed["pairs"],
        "first": first,
        "fold_factor": fixed["fold_factor"],
        "expect_folded": list(fixed["expect_folded"]),
    }
    return params


def held_steps(rows):
    """{set: step} from the calibration ledger's `held` rows (outcome held or held-last)."""
    out = {}
    for row in rows:
        if row.get("kind") == "held":
            out[row["set"]] = row["step"]
    return out


def held_outcomes(design, rows):
    """{set: (outcome, calibration-unstable rows, attempts)} from the ledger's `held` rows (P5-10 AM3.1, AM3.2).

    drive.py writes the list from check.py's recomputation over the last-step attempts; check.py recomputes it from
    the published records. A held-last row must be at the last ladder step; a held row has an empty list."""
    last = len(design["calibration"]["ladder"]) - 1
    out = {}
    for row in rows:
        if row.get("kind") != "held":
            continue
        outcome = row.get("outcome", "held")
        unstable, attempts = list(row.get("calibration_unstable", [])), list(row.get("attempts", []))
        if outcome == "held-last":
            if row["step"] != last or not attempts:
                raise SystemExit(f"set {row['set']}: held-last at step {row['step']} with attempts {attempts}; "
                                 f"held-last is the last step ({last}) after its attempts")
        elif outcome != "held" or unstable or attempts:
            raise SystemExit(f"set {row['set']}: outcome {outcome} with calibration-unstable rows {unstable}")
        out[row["set"]] = (outcome, unstable, attempts)
    return out


def params_files(design, options, held=None):
    """{relative file name: params} for every calibration step and, for held sets, every counted cell."""
    files = {}
    for set_name in design["sets"]:
        for step in range(len(design["calibration"]["ladder"])):
            files[f"cal-{set_name}-s{step}.json"] = runner_params(design, set_name, step, "A", options)
    for cell, spec in design["cells"].items():
        if held and spec["set"] in held:
            for first in ("A", "B"):
                files[f"{cell}-first{first}.json"] = runner_params(design, spec["set"], held[spec["set"]], first,
                                                                   options)
    return files


# --- prereg ----------------------------------------------------------------------------------------------------------

def path_allowed(path, patterns):
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def i4_facts(root, b):
    """(A, B, changed paths, diffstat text) for P5-5's commit B; SystemExit when B is not a one-parent commit."""
    b_sha = git(root, "rev-parse", "--verify", f"{b}^{{commit}}").strip()
    parents = git(root, "rev-list", "--parents", "-n", "1", b_sha).split()[1:]
    if len(parents) != 1:
        raise SystemExit(f"{b_sha} has {len(parents)} parents; P5-5's commit must have exactly one")
    a_sha = parents[0]
    names = [n for n in git(root, "diff", "--name-only", "--no-renames", a_sha, b_sha).splitlines() if n]
    stat = git(root, "diff", "--stat=1000,1000", "--no-renames", a_sha, b_sha)
    return a_sha, b_sha, names, stat


def fingerprint(root):
    """The phase-3 code fingerprint (labkit.fingerprint) of the tree at root."""
    sys.path.insert(0, str(pathlib.Path(root) / "java" / "scripts"))
    import labkit  # noqa: E402
    return labkit.fingerprint(pathlib.Path(root))


def build_prereg(design, design_sha, evidence, root, b, now, fp=None):
    rows = []
    ledger = evidence / "window" / "cal-steps.jsonl"
    if ledger.is_file():
        rows = [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()]
    held = held_steps(rows)
    outcomes = held_outcomes(design, rows)
    missing = sorted(set(design["sets"]) - set(held))
    if missing:
        raise SystemExit(f"calibration has not held the set(s) {', '.join(missing)}")
    a_sha, b_sha, names, stat = i4_facts(root, b)
    outside = [n for n in names if not path_allowed(n, design["p55_allowed_paths"])]
    if outside:
        raise SystemExit("A..B changes paths outside P5-5's allowed paths: " + ", ".join(outside))
    if git(root, "rev-parse", f"{a_sha}:java/benchmarks") != git(root, "rev-parse", f"{b_sha}:java/benchmarks"):
        raise SystemExit("A and B hold different java/benchmarks trees")
    dockerfile = git(root, "show", f"{b_sha}:deploy/docker/java-service.Dockerfile")
    options = jvm_options(design, dockerfile)
    params_dir = evidence / "params"
    files = params_files(design, options, held)
    recorded = {}
    for name, params in sorted(files.items()):
        path = params_dir / name
        if not path.is_file():
            raise SystemExit(f"{path} is missing; run `make-prereg.py params --held ...` first")
        if json.loads(path.read_text()) != params:
            raise SystemExit(f"{path} differs from the design's parameters")
        recorded[name] = sha256_bytes(path.read_bytes())
    cells = {}
    for cell, spec in design["cells"].items():
        commits = {"A": a_sha, "B": b_sha}
        cells[cell] = {
            "kind": spec["kind"], "set": spec["set"], "pairs": spec["pairs"],
            "revs": {v: commits[r] for v, r in spec["revs"].items()},
            "separate_builds": spec["separate_builds"],
            "step": held[spec["set"]],
            "params": {f: f"params/{cell}-first{f}.json" for f in ("A", "B")},
        }
    return {
        "package": PACKAGE,
        "created_utc": now,
        "design_sha256": design_sha,
        "fingerprint": fp if fp is not None else fingerprint(root),
        "git_sha": git(root, "rev-parse", "HEAD").strip(),
        "commits": {"A": a_sha, "B": b_sha},
        "diff_name_only": names,
        "diffstat_sha256": sha256_bytes(stat.encode()),
        "jvm_options": options,
        "cpuset": design["cpuset"]["name"],
        "held": held,
        "held_outcome": {s: outcomes[s][0] for s in sorted(outcomes)},
        "calibration_unstable": {s: outcomes[s][1] for s in sorted(outcomes)},
        "calibration_unstable_attempts": {s: outcomes[s][2] for s in sorted(outcomes)},
        "cells": cells,
        "params_sha256": recorded,
        "label_prefixes": {cell: f"{PREFIX}{cell}-" for cell in design["cells"]},
        "statistic": design["statistic"],
        "decision": design["decision"],
        "repeat": design["repeat"],
        "group": design["group"],
        "jar_sha256": design["jar_sha256"],
    }, stat


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="make-prereg.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("design")
    d.add_argument("--out", required=True)
    p = sub.add_parser("params")
    p.add_argument("--design", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--held", default=None, help="window/cal-steps.jsonl; adds the counted cells' files")
    p.add_argument("--root", default=".")
    r = sub.add_parser("prereg")
    r.add_argument("--design", required=True)
    r.add_argument("--evidence", required=True)
    r.add_argument("--p55", required=True, help="P5-5's commit on the integration branch (B)")
    r.add_argument("--root", default=".")
    r.add_argument("--now", default=None)
    args = parser.parse_args(argv)
    if args.cmd == "design":
        pathlib.Path(args.out).write_text(canonical(DESIGN))
        print(sha256_bytes(pathlib.Path(args.out).read_bytes()))
        return 0
    design = json.loads(pathlib.Path(args.design).read_text())
    if design != DESIGN:
        raise SystemExit("design.json differs from this script's DESIGN")
    if args.cmd == "params":
        dockerfile = (pathlib.Path(args.root) / "deploy/docker/java-service.Dockerfile").read_text()
        held = None
        if args.held:
            held = held_steps([json.loads(l) for l in pathlib.Path(args.held).read_text().splitlines() if l.strip()])
        out = pathlib.Path(args.out_dir)
        out.mkdir(parents=True, exist_ok=True)
        for name, params in sorted(params_files(design, jvm_options(design, dockerfile), held).items()):
            path = out / name
            text = canonical(params)
            if path.exists() and path.read_text() != text:
                raise SystemExit(f"{path} exists with other content; a parameter file is never rewritten")
            path.write_text(text)
            print(f"{name} {sha256_bytes(text.encode())}")
        return 0
    evidence = pathlib.Path(args.evidence)
    if (evidence / "prereg.json").exists():
        raise SystemExit("prereg.json exists; it is never rewritten (a change starts a new preregistration)")
    design_sha = sha256_bytes(pathlib.Path(args.design).read_bytes())
    prereg, stat = build_prereg(design, design_sha, evidence, pathlib.Path(args.root), args.p55,
                                args.now or now_utc())
    (evidence / "diffstat.txt").write_text(stat)
    (evidence / "prereg.json").write_text(canonical(prereg))
    print(sha256_bytes((evidence / "prereg.json").read_bytes()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
