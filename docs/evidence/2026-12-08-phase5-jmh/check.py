#!/usr/bin/env python3
"""Check the JMH measurement's evidence (P5-10) and recompute every published number from JMH's JSON.

  python3 -B check.py [--root REPO] [--write]

Run from anywhere: the evidence directory is this file's directory, the repository is found above it (or --root /
P510_ROOT). Exit 0 when every invariant holds and README.md's generated block equals the rendering; --write rewrites
that block. Every number in the tables is recomputed here from runs/<label>/runs/<NN>-<A|B>/jmh.json.

Invariants (P5-10 contract, I1 to I6 as P5-6):
  I1  counted attempts match prereg.json (parameter file and its SHA-256, parameters, fingerprint, commits, cells,
      pair order), prereg.json written after calibration and before the first counted attempt; each set's calibration
      outcome (held, or held-last at the last ladder step: P5-10 AM3.1) and its calibration-unstable rows (AM3.2,
      recomputed from the last-step attempts' JMH results) are prereg.json's; every segment records the design once
      (the superseded design in the segments design.json lists under it: AM3.6);
  I2  every attempt (calibration included) is published or recorded, and listed in the attempt tables;
  I3  every run's raw files are present and readable, JMH's rows reproduce summary.json, files are committable;
  I4  B's only parent is A, `git diff --name-only A B` lists only P5-5's paths and equals prereg.json's list,
      diffstat.txt is the recorded diffstat, both commits hold one java/benchmarks tree, every attempt built the
      commits its cell names (the A/A cell two separate builds), identical JVM options and final flags on both sides
      (SharedBaseAddress, which the JVM picks per run, by presence once with the origin {default}: P5-10 AM4.1);
  I5  host marker, host-yield checks and quiet-window summaries; a group (one attempt) with a hit is void;
  sanity  the fold check and the Outbound regime check are recomputed; a sanity failure escalates.
Tables: every calibration-unstable row carries the label "calibration-unstable" and its last-step spread, and no other
row does (P5-10 AM3.3); a row's verdict is the decision rule's, the same for every row.
"""
from __future__ import annotations

import argparse
import datetime
import fnmatch
import gzip
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import statistics
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
PREFIX = "p5-10-"
COUNTED_LABEL = re.compile(r"^p5-10-(ab|aa|one)-p(\d+)-t(\d+)$")
CAL_LABEL = re.compile(r"^p5-10-cal-(ab|one)-s(\d+)-t(\d+)$")
BASELINE = "dev.fleetrelay.benchmarks.Controls.baseline"
CONTROLS = "dev.fleetrelay.benchmarks.Controls."
OUTBOUND = "dev.fleetrelay.benchmarks.OutboundBench."
UNIT_NS = {"ns/op": 1.0, "us/op": 1e3, "ms/op": 1e6, "s/op": 1e9}
# The runner's regime thresholds (java/benchmarks/run), recomputed here; a unit test compares the two.
RELIABLE_EMPTY_MAX_DROP = 0.10
RELIABLE_FULL_MIN_DROP = 0.5
TELEMETRY_EMPTY_MAX_PUTS_PER_DRAIN = 1.5
TELEMETRY_FULL_MIN_PUTS_PER_DRAIN = 4.0
TIMEOUT_EXIT = 124
MAX_TRIES = 4          # the first try and three repeats
MAX_CAL_REPEATS = 3    # void or failed calibration attempts repeated at one step (P5-10 AM1.6); a fourth escalates
CONSECUTIVE = 2        # stable attempts in a row that hold a step (P5-10 AM1.6, P4-5 AM6)
HELD = ("held", "held-last")   # the outcomes that end a set's calibration (P5-10 AM1.6, AM3.1)
UNSTABLE_LABEL = "calibration-unstable"   # the results tables' label of a set's calibration-unstable rows (AM3.3)
OTHER_COMPRESSION = {b"\xfd7zXZ": "xz", b"BZh": "bzip2", b"\x28\xb5\x2f\xfd": "zstd", b"PK\x03\x04": "zip",
                     b"7z\xbc\xaf": "7z"}
BEGIN, END = "<!-- BEGIN GENERATED -->", "<!-- END GENERATED -->"


def find_root():
    env = os.environ.get("P510_ROOT")
    if "--root" in sys.argv:
        env = sys.argv[sys.argv.index("--root") + 1]
    if env:
        return pathlib.Path(env).resolve()
    for candidate in HERE.parents:
        if (candidate / "java" / "benchmarks").is_dir() and (candidate / ".git").exists():
            return candidate
    raise SystemExit("cannot find the repository: give --root or P510_ROOT")


class Problems(list):
    def need(self, ok, text):
        if not ok:
            self.append(text)
        return ok


# --- small helpers -------------------------------------------------------------------------------------------------

def read_json(path):
    return json.loads(read_bytes(path))


def read_jsonl(path):
    path = pathlib.Path(path)
    if not path.is_file():
        return []
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


def read_bytes(path):
    """A file's bytes, gunzipped once when it starts with gzip's magic bytes."""
    data = pathlib.Path(path).read_bytes()
    return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


def sha256_file(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def parse_utc(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def rnd(value, digits=4):
    if value is None:
        return None
    return float(f"{value:.{digits}g}")


def git(root, *args):
    proc = subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, text=True)
    if proc.returncode != 0:
        raise ValueError(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout


def load_quiet(root):
    spec = importlib.util.spec_from_file_location("p510_quiet", root / "java" / "perf" / "quiet.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- JMH rows --------------------------------------------------------------------------------------------------------

def row_key(item):
    """(benchmark, mode, threads, params) of one JMH result; params as sorted key=value text."""
    params = item.get("params") or {}
    return (item.get("benchmark"), item.get("mode"), int(item.get("threads") or 0),
            ",".join(f"{k}={params[k]}" for k in sorted(params)))


def jmh_rows(path):
    """{row key: row} from one jmh.json: score, error, unit, fork means, secondary scores, jvm args."""
    data = read_json(path)
    if not isinstance(data, list) or not data:
        raise ValueError(f"{path}: not a non-empty JMH result list")
    rows = {}
    for item in data:
        primary = item.get("primaryMetric") or {}
        raw = primary.get("rawData") or []
        key = row_key(item)
        if key in rows:
            raise ValueError(f"{path}: duplicate row {key}")
        rows[key] = {
            "benchmark": key[0], "mode": key[1], "threads": key[2], "params": key[3],
            "score": primary.get("score"), "error": primary.get("scoreError"), "unit": primary.get("scoreUnit"),
            "fork_means": [statistics.fmean(fork) for fork in raw if fork],
            "forks": item.get("forks"), "jvm_args": item.get("jvmArgs"), "jdk": item.get("jdkVersion"),
            "warmup": (item.get("warmupIterations"), item.get("warmupTime")),
            "measurement": (item.get("measurementIterations"), item.get("measurementTime")),
            "secondary": {name: (m or {}).get("score") for name, m in (item.get("secondaryMetrics") or {}).items()},
        }
    return rows


def ns(row):
    factor = UNIT_NS.get(row["unit"])
    return None if factor is None or row["score"] is None else float(row["score"]) * factor


def _matches(name, entries):
    return any(name == e or name.endswith("." + e) for e in entries)


def fold_check(rows, factor, expect_folded):
    """(folded names, problems), as the runner's fold check."""
    base = [r for r in rows.values() if r["benchmark"] == BASELINE and r["mode"] == "avgt"]
    if len(base) != 1 or ns(base[0]) is None:
        return [], ["the baseline control has no single average-time result"]
    floor = ns(base[0]) * factor
    folded, problems = set(), []
    for r in rows.values():
        if r["mode"] != "avgt" or r["benchmark"] == BASELINE:
            continue
        value = ns(r)
        if value is None:
            problems.append(f"{r['benchmark']}: unit {r['unit']} is not a time per operation")
        elif value < floor:
            folded.add(r["benchmark"])
            if not _matches(r["benchmark"], expect_folded):
                problems.append(f"{r['benchmark']} {r['params']}: folded ({value:.3f} ns/op)")
    for entry in expect_folded:
        if not any(_matches(n, [entry]) for n in folded):
            problems.append(f"negative control {entry} was not reported folded")
    return sorted(folded), problems


def regime_check(rows):
    problems = []
    for r in rows.values():
        name = r["benchmark"] or ""
        if not name.startswith(OUTBOUND):
            continue
        group = name[len(OUTBOUND):]
        regime = dict(p.split("=", 1) for p in r["params"].split(",") if p).get("regime")
        s = r["secondary"]
        if group.startswith("reliable_"):
            dropped, pushed = s.get("dropped"), s.get("pushed")
            if dropped is None or pushed is None or not dropped + pushed > 0:
                problems.append(f"{group} {regime}: no push counters")
                continue
            share = dropped / (dropped + pushed)
            if (regime == "empty" and share > RELIABLE_EMPTY_MAX_DROP) or \
                    (regime == "full" and share < RELIABLE_FULL_MIN_DROP):
                problems.append(f"{group} {regime}: overflow share {share:.2%}")
        elif group.startswith("telemetry_"):
            empty, drains, puts = s.get("emptyDrains"), s.get("drains"), s.get("puts")
            if empty is None or drains is None or puts is None or not drains > 0:
                problems.append(f"{group} {regime}: no drain counters")
                continue
            per = puts / drains
            if (regime == "empty" and (per > TELEMETRY_EMPTY_MAX_PUTS_PER_DRAIN or not empty > 0)) or \
                    (regime == "full" and per < TELEMETRY_FULL_MIN_PUTS_PER_DRAIN):
                problems.append(f"{group} {regime}: {per:.2f} puts per drain, {empty:g} empty drains")
    return problems


def fork_spread(row):
    """(max - min) / median of the fork means; None with fewer than two forks."""
    means = row["fork_means"]
    if len(means) < 2:
        return None
    mid = statistics.median(means)
    return (max(means) - min(means)) / mid if mid else None


def stability(rows, rule):
    """{row label: (spread, limit, ok)} for every measured row (controls excluded)."""
    out = {}
    for key, r in rows.items():
        if r["benchmark"].startswith(CONTROLS):
            continue
        limit = rule["max_spread_single_thread"] if r["threads"] == 1 else rule["max_spread_multi_thread"]
        spread = fork_spread(r)
        out[f"{r['benchmark']} {r['mode']} t{r['threads']} {r['params']}"] = (spread, limit,
                                                                           spread is not None and spread <= limit)
    return out


# The CDS archive's mapping address: the JVM picks it per run and PrintFlagsFinal prints the value it picked, so two
# runs of one jar differ in this line. Compared by presence (exactly once, origin {default}), not by value (P5-10 AM4.1,
# as P5-2 AM5 item 1).
SHARED_BASE = "SharedBaseAddress"


def flag_lines(path):
    """[(name, value, origin)] of every PrintFlagsFinal flag line; origin is the line's last {...} group or None."""
    out = []
    for line in read_bytes(path).decode("utf-8", "replace").splitlines():
        m = re.match(r"\s*\S+\s+(\w+)\s+:?=\s+(\S+)", line)
        if m:
            origin = re.search(r"(\{[^{}]*\})\s*$", line)
            out.append((m.group(1), m.group(2), origin.group(1) if origin else None))
    return out


# --- one attempt -----------------------------------------------------------------------------------------------------

def attempt_runs(directory, run):
    """[(entry, run directory)] in the order the runner ran them."""
    out = []
    for entry in run.get("runs") or []:
        out.append((entry, directory / "runs" / f"{entry['index']:02d}-{entry['variant']}"))
    return out


def classify(directory, run, design):
    """(status, causes, rows per run index). status: valid | failed | timing | sanity.

    failed: a cause a repeat may clear (timeout, setup or harness error, interruption, a run that never started);
    timing: the fold check or the Outbound regime check failed on complete results (a sanity failure, escalated,
            unless the quiet-window monitor voids the attempt: host load can push a regime over its limit);
    sanity: a check the contract escalates whatever the window shows (a setup assertion or exception inside JMH under
            fail-on-error, jar identity)."""
    causes, per_run = [], {}
    fixed = design["runner_fixed"]
    failure = run.get("failure") or {}
    error = str(failure.get("error") or "")
    if error.startswith("build "):
        return "sanity", [f"jar identity: {error}"], per_run
    sanity, timing = [], []
    for entry, rdir in attempt_runs(directory, run):
        code = entry.get("exit_code")
        if code is None:
            causes.append(f"run {entry['index']} has no exit code")
            continue
        if code == TIMEOUT_EXIT:
            causes.append(f"run {entry['index']} timed out")
            continue
        if code != 0:
            sanity.append(f"run {entry['index']} ({entry['variant']}) JMH exited {code} (fail-on-error: a setup "
                          "assertion or an exception)")
            continue
        try:
            rows = jmh_rows(rdir / "jmh.json")
        except (OSError, ValueError) as exc:
            causes.append(f"run {entry['index']}: {exc}")
            continue
        per_run[entry["index"]] = rows
        _folded, fold = fold_check(rows, fixed["fold_factor"], fixed["expect_folded"])
        timing += [f"run {entry['index']}: {p}" for p in fold + regime_check(rows)]
    if sanity:
        return "sanity", sanity + timing, per_run
    if timing:
        return "timing", timing, per_run
    expected = 2 * int((run.get("parameters") or {}).get("pairs") or 1)
    if run.get("verdict") != "passed" or run.get("exit_code") != 0:
        causes.append(f"verdict {run.get('verdict')} exit {run.get('exit_code')}: {error or '-'}")
    if len(per_run) != expected:
        causes.append(f"{len(per_run)} of {expected} runs have results")
    return ("failed" if causes else "valid"), causes, per_run


# --- calibration -----------------------------------------------------------------------------------------------------

def cal_result(directory, run, design):
    """(result, details): stable | unstable | failed | escalate | timing, from one calibration attempt's records."""
    status, causes, per_run = classify(directory, run, design)
    if status in ("sanity", "timing"):
        return ("escalate" if status == "sanity" else "timing"), causes
    if status == "failed":
        return "failed", causes
    worst = {}
    stable = True
    for index, rows in sorted(per_run.items()):
        for name, (spread, limit, ok) in stability(rows, design["calibration"]["stability"]).items():
            stable &= ok
            if spread is not None:
                worst[name] = max(worst.get(name, 0.0), spread)
            else:
                worst.setdefault(name, None)
    return ("stable" if stable else "unstable"), worst


def next_cal_action(design, rows, set_name, records=None):
    """The calibration procedure for one set, replayed over its ledger rows (window/cal-steps.jsonl).

    P5-10 AM1.6: a step holds when CONSECUTIVE attempts in a row at that step are stable; an unstable attempt ends the
    step and the next ladder step starts; a void or failed attempt is repeated at the same step and restarts the
    consecutive count, at most MAX_CAL_REPEATS repeats per step (the next one escalates).
    P5-10 AM3.1: an unstable attempt at the last ladder step ends the set's calibration with the outcome `held-last`
    at that step (not an escalation); `attempts` are the set's stable and unstable attempts at the last step. With
    records (label -> (attempt directory, run.json or None)), `calibration_unstable` (AM3.2: the rows over their limit
    in either run of any of those attempts) and `spread` (each such row's largest spread there) are added from the
    attempts' JMH results."""
    ladder = len(design["calibration"]["ladder"])
    step, attempt, streak, repeats = 0, 1, 0, 0
    measured = []   # stable and unstable attempts at the current step
    for row in rows:
        if row.get("set") != set_name or row.get("kind") != "attempt":
            continue
        if row["step"] != step or row["try"] != attempt:
            return {"action": "error", "why": f"{row['label']} is not step {step} try {attempt}"}
        result = row["result"]
        if result == "stable":
            measured.append(row["label"])
            streak += 1
            if streak == CONSECUTIVE:
                return {"action": "held", "step": step}
            attempt += 1
        elif result in ("escalate", "timing"):
            return {"action": "escalate", "why": f"{row['label']}: sanity check failed"}
        elif result == "unstable":
            measured.append(row["label"])
            if step == ladder - 1:
                action = {"action": "held-last", "step": step, "attempts": list(measured)}
                if records is not None:
                    try:
                        unstable, spread = unstable_rows(design, [records(label) for label in measured])
                    except ValueError as exc:
                        return {"action": "error", "why": str(exc)}
                    action.update(calibration_unstable=unstable, spread=spread)
                return action
            step, attempt, streak, repeats, measured = step + 1, 1, 0, 0, []
        elif result in ("void", "failed"):
            streak, repeats, attempt = 0, repeats + 1, attempt + 1
            if repeats > MAX_CAL_REPEATS:
                return {"action": "escalate", "why": f"step {step}: {repeats} void or failed attempts "
                                                     f"(at most {MAX_CAL_REPEATS} repeats)"}
        else:
            return {"action": "error", "why": f"{row['label']}: unknown result {result}"}
    return {"action": "run", "step": step, "try": attempt, "label": f"{PREFIX}cal-{set_name}-s{step}-t{attempt}",
            "params": f"params/cal-{set_name}-s{step}.json"}


def unstable_rows(design, records):
    """(sorted row labels over their AM1.6 limit in either run of any attempt, {label: largest spread there}).

    records: [(attempt directory, run.json)] of the last-step attempts (P5-10 AM3.2). A record without complete JMH
    results is an error: those attempts were classified stable or unstable from their results."""
    over, spread = set(), {}
    for directory, run in records:
        if run is None:
            raise ValueError(f"{directory.name}: no run.json to recompute the calibration-unstable rows from")
        status, causes, per_run = classify(directory, run, design)
        if status != "valid":
            raise ValueError(f"{directory.name}: {status} ({'; '.join(causes)}), not a stable or unstable attempt")
        for _index, rows in sorted(per_run.items()):
            for name, (value, _limit, ok) in stability(rows, design["calibration"]["stability"]).items():
                if not ok:
                    over.add(name)
                if value is not None:
                    spread[name] = max(spread.get(name, 0.0), value)
    return sorted(over), {name: spread.get(name) for name in sorted(over)}


# --- counted layout --------------------------------------------------------------------------------------------------

def window_plan(design):
    """[(cell, pair)] in the window order the design fixes."""
    plan = []
    for k in range(design["cells"]["ab"]["pairs"]):
        plan += [("ab", k), ("aa", k)] if k % 2 == 0 else [("aa", k), ("ab", k)]
    plan += [("one", k) for k in range(design["cells"]["one"]["pairs"])]
    return plan


def first_of(pair):
    return "A" if pair % 2 == 0 else "B"


def next_counted_action(design, statuses):
    """statuses: {(cell, pair): [status of try 1, try 2, ...]} → the next attempt to run, done, or escalate."""
    for cell, pair in window_plan(design):
        tries = statuses.get((cell, pair), [])
        if "valid" in tries:
            continue
        if "sanity" in tries:
            return {"action": "escalate", "why": f"{cell} pair {pair}: sanity check failed"}
        if len(tries) >= MAX_TRIES:
            return {"action": "escalate", "why": f"{cell} pair {pair}: {MAX_TRIES} tries without a valid one"}
        t = len(tries) + 1
        return {"action": "run", "cell": cell, "pair": pair, "try": t, "label": f"{PREFIX}{cell}-p{pair}-t{t}",
                "params": f"params/{cell}-first{first_of(pair)}.json"}
    return {"action": "done"}


# --- the evidence ----------------------------------------------------------------------------------------------------

def file_problems(evidence):
    out = []
    for path in sorted(evidence.rglob("*")):
        rel = path.relative_to(evidence)
        if path.is_symlink():
            out.append(f"symbolic link {rel}")
            continue
        if not path.is_file():
            continue
        with path.open("rb") as f:
            head = f.read(6)
        for magic, name in OTHER_COMPRESSION.items():
            if head.startswith(magic):
                out.append(f"{rel} is {name}: only gzip is allowed")
        if head[:2] == b"\x1f\x8b":
            try:
                inner = gzip.decompress(path.read_bytes())
                if inner[:2] == b"\x1f\x8b":
                    out.append(f"{rel}: gzip inside gzip")
            except (OSError, EOFError) as exc:
                out.append(f"{rel}: {exc}")
        if path.suffix in (".jar", ".class", ".so") or head[:4] == b"\x7fELF":
            out.append(f"{rel} is a binary")
    return out


class Evidence:
    def __init__(self, evidence, root):
        self.dir = evidence
        self.root = root
        self.problems = Problems()
        self.design = read_json(evidence / "design.json")
        self.prereg_path = evidence / "prereg.json"
        self.prereg = read_json(self.prereg_path)
        self.prereg_sha = sha256_file(self.prereg_path)
        self.events = read_jsonl(evidence / "window" / "events.jsonl")
        self.cal_rows = read_jsonl(evidence / "window" / "cal-steps.jsonl")
        self.manifest = read_jsonl(evidence / "window" / "manifest.jsonl")
        self.dirs = {}
        for area in ("calibration", "runs", "superseded"):
            base = evidence / area
            if base.is_dir():
                for d in sorted(p for p in base.iterdir() if p.is_dir()):
                    self.dirs[d.name] = (area, d)
        self.runs = {label: read_json(d / "run.json") for label, (_a, d) in self.dirs.items()
                     if (d / "run.json").is_file()}
        self.unstable = {}

    # I1 -------------------------------------------------------------------------------------------------------------
    def check_prereg(self):
        need, p = self.problems.need, self.prereg
        need(p.get("design_sha256") == sha256_file(self.dir / "design.json"), "I1: design_sha256 differs")
        need(p.get("package") == "P5-10", "I1: prereg.json names another package")
        found = [e for e in self.events if e.get("event") == "prereg"]
        need(len(found) == 1 and found[0].get("value") == self.prereg_sha,
             "I1: prereg is not recorded once in window/events.jsonl")
        self.check_design_events()
        for name, sha in (p.get("params_sha256") or {}).items():
            path = self.dir / "params" / name
            need(path.is_file() and sha256_file(path) == sha, f"I1: params/{name} differs from its recorded SHA-256")
        cal_ends = [r["end_utc"] for r in self.cal_rows if r.get("kind") == "attempt"]
        if cal_ends:
            need(parse_utc(max(cal_ends)) < parse_utc(p["created_utc"]),
                 "I1: a calibration attempt ended after prereg.json was written")
        counted = [self.runs[l]["start"] for l in self.runs if COUNTED_LABEL.match(l) and self.dirs[l][0] == "runs"]
        if counted:
            need(parse_utc(p["created_utc"]) < parse_utc(min(counted)),
                 "I1: prereg.json was written after the first counted attempt")
        design_event = [e for e in self.events if e.get("event") == "design"]
        cal_starts = [r["start_utc"] for r in self.cal_rows if r.get("kind") == "attempt"]
        if design_event and cal_starts:
            need(parse_utc(design_event[0]["utc"]) < parse_utc(min(cal_starts)),
                 "I1: the design was recorded after the first calibration attempt")
        for cell, spec in self.design["cells"].items():
            c = (p.get("cells") or {}).get(cell)
            if not need(c is not None, f"I1: prereg.json has no cell {cell}"):
                continue
            need(c.get("pairs") == spec["pairs"] and c.get("kind") == spec["kind"]
                 and c.get("separate_builds") == spec["separate_builds"], f"I1: cell {cell} differs from the design")
            need(c.get("revs") == {v: p["commits"][r] for v, r in spec["revs"].items()},
                 f"I1: cell {cell} commits differ from the design's roles")
            need(c.get("step") == (p.get("held") or {}).get(spec["set"]), f"I1: cell {cell} is not at the held step")

    def check_design_events(self):
        """Every segment records the design once, inside the segment: the superseded design's SHA-256 in the segments
        design.json lists under it (P5-10 AM3.6: s1 ran before AM3), the published design.json's in every other."""
        need = self.problems.need
        current = sha256_file(self.dir / "design.json")
        superseded = {}
        for entry in self.design.get("superseded_designs") or []:
            for segment in entry["segments"]:
                superseded[segment] = entry["sha256"]
        events = [(parse_utc(e["utc"]), e) for e in self.events if e.get("event") == "design"]
        segments = self.segments()
        placed = 0
        for name, (start, end) in sorted(segments.items()):
            inside = [e for moment, e in events if start <= moment and (end is None or moment <= end)]
            placed += len(inside)
            want = superseded.get(name, current)
            need(len(inside) == 1 and inside[0].get("value") == want,
                 f"I1: segment {name} does not record design {want[:12]} once in window/events.jsonl "
                 f"(found {[e.get('value', '')[:12] for e in inside]})")
        need(placed == len(events), "I1: a design event lies outside every segment")

    def check_counted(self, label, run, cell, pair):
        need, p = self.problems.need, self.prereg
        c = p["cells"][cell]
        name = f"{cell}-first{first_of(pair)}.json"
        need(str(run.get("params") or "").endswith(f"-{self.design['topic']}/params/{name}"),
             f"I1: {label} ran {run.get('params')}, not this evidence directory's params/{name}")
        need(run.get("params_sha256") == (p.get("params_sha256") or {}).get(name),
             f"I1: {label} parameter file SHA-256 differs from prereg.json")
        params_path = self.dir / "params" / name
        if params_path.is_file():
            need(run.get("parameters") == read_json(params_path), f"I1: {label} parameters differ from params/{name}")
        need(run.get("prereg_sha256") == self.prereg_sha, f"I1: {label} prereg SHA-256 differs from prereg.json's")
        need(run.get("fingerprint") == p.get("fingerprint"), f"I1: {label} code fingerprint differs from prereg.json")
        revs = run.get("revs") or {}
        want = {"A": c["revs"]["A"], "B": c["revs"].get("B", c["revs"]["A"])}
        need(revs == want, f"I1: {label} built {revs}, the cell names {want}")
        order = [(e.get("pair"), e.get("variant")) for e in run.get("order") or []]
        need(order == [(0, first_of(pair)), (0, "B" if first_of(pair) == "A" else "A")],
             f"I1: {label} order {order} is not pair {pair}'s")
        need((run.get("cpuset") or {}).get("name") == p.get("cpuset"), f"I4: {label} cpuset differs")
        need(sorted(run.get("affinity_check") or []) == sorted((run.get("cpuset") or {}).get("cpus") or [None]),
             f"I4: {label} affinity read back differs from the cpuset")

    # I4 -------------------------------------------------------------------------------------------------------------
    def check_commits(self):
        need, p = self.problems.need, self.prereg
        a, b = p["commits"]["A"], p["commits"]["B"]
        try:
            parents = git(self.root, "rev-list", "--parents", "-n", "1", b).split()[1:]
            names = [n for n in git(self.root, "diff", "--name-only", "--no-renames", a, b).splitlines() if n]
            stat = git(self.root, "diff", "--stat=1000,1000", "--no-renames", a, b)
            trees = {git(self.root, "rev-parse", f"{x}:java/benchmarks").strip() for x in (a, b)}
        except ValueError as exc:
            self.problems.append(f"I4: {exc}")
            return
        need(parents == [a], f"I4: B's parents are {parents}, not [A]")
        need(names == p.get("diff_name_only"), "I4: git diff --name-only A B differs from prereg.json")
        outside = [n for n in names if not any(fnmatch.fnmatchcase(n, pat) for pat in self.design["p55_allowed_paths"])]
        need(not outside, f"I4: A..B changes paths outside P5-5's: {outside}")
        diffstat = self.dir / "diffstat.txt"
        need(diffstat.is_file() and diffstat.read_text() == stat
             and hashlib.sha256(stat.encode()).hexdigest() == p.get("diffstat_sha256"),
             "I4: diffstat.txt is not git diff --stat A B as recorded")
        need(len(trees) == 1, "I4: A and B hold different java/benchmarks trees")

    def check_builds(self, label, directory, run, separate):
        need = self.problems.need
        builds = run.get("builds") or {}
        for variant in ("A", "B"):
            b = builds.get(variant) or {}
            need(re.fullmatch(r"[0-9a-f]{64}", str(b.get("jar_sha256") or "")) is not None,
                 f"I4: {label} build {variant} records no jar SHA-256")
            need(b.get("rev") == (run.get("revs") or {}).get(variant), f"I4: {label} build {variant} rev differs")
        if separate:
            for variant in ("A", "B"):
                log = directory / f"build-{variant}.log"
                need(log.is_file() and "package" in log.read_text(errors="replace"),
                     f"I4: {label} has no separate build of {variant} (build-{variant}.log)")
            need(run.get("separate_builds") is True, f"I4: {label} run.json does not record two separate builds")
        else:
            need(run.get("separate_builds") is False, f"I4: {label} run.json does not record one jar "
                                                      "(separate_builds false)")

    def check_jvm(self, label, per_run_dirs):
        need = self.problems.need
        expected = self.design["jvm"]["expected_flags"]
        seen = []
        for index, rdir in per_run_dirs:
            path = rdir / "flags.txt"
            if not need(path.is_file(), f"I3: {label} run {index} has no flags.txt"):
                continue
            lines = flag_lines(path)
            f = {name: value for name, value, _origin in lines}
            for flag, value in expected.items():
                need(f.get(flag) == value, f"I4: {label} run {index} {flag} = {f.get(flag)}, expected {value}")
            shared = [origin for name, _value, origin in lines if name == SHARED_BASE]
            need(shared == ["{default}"], f"I4: {label} run {index} {SHARED_BASE} is not present exactly once with "
                                          f"the origin {{default}} (origins found: {shared})")
            f.pop(SHARED_BASE, None)  # by presence only, checked above (P5-10 AM4.1)
            seen.append({k: f.get(k) for k in sorted(f)})
        need(all(s == seen[0] for s in seen), f"I4: {label} final flags differ between runs")

    def check_rows(self, label, directory, run, per_run):
        """JMH's rows reproduce summary.json; the forks' JVM arguments are prereg.json's options."""
        need = self.problems.need
        summary = read_json(directory / "summary.json") if (directory / "summary.json").is_file() else {"runs": []}
        by_index = {r["index"]: r for r in summary.get("runs") or []}
        params = run.get("parameters") or {}
        for index, rows in per_run.items():
            s = by_index.get(index)
            if not need(s is not None, f"I3: {label} summary.json lacks run {index}"):
                continue
            need(len(s.get("rows") or []) == len(rows), f"I3: {label} run {index} row count differs from summary")
            for srow in s.get("rows") or []:
                params_text = ",".join(f"{k}={srow['params'][k]}" for k in sorted(srow.get("params") or {}))
                r = rows.get((srow["benchmark"], srow["mode"], int(srow.get("threads") or 0), params_text))
                need(r is not None and r["score"] == srow["score"] and r["error"] == srow["error"],
                     f"I3: {label} run {index} {srow['benchmark']} differs from summary.json")
            for r in rows.values():
                need(r["jvm_args"] == self.prereg.get("jvm_options"), f"I4: {label} run {index} {r['benchmark']} "
                                                                     "forked with other JVM options")
                need(r["forks"] == params.get("forks") and r["warmup"][0] == params.get("warmup_iterations")
                     and r["measurement"][0] == params.get("iterations"),
                     f"I1: {label} run {index} {r['benchmark']} ran other forks or iterations")

    # I5 -------------------------------------------------------------------------------------------------------------
    def segments(self):
        starts = {e["segment"]: parse_utc(e["utc"]) for e in self.events if e.get("event") == "segment_start"}
        ends = {e["segment"]: parse_utc(e["utc"]) for e in self.events if e.get("event") == "segment_end"}
        return {s: (starts[s], ends.get(s)) for s in starts}

    def check_window(self, groups):
        need = self.problems.need
        segments = self.segments()
        need(bool(segments), "I5: no segment in window/events.jsonl")
        markers = [(parse_utc(e["utc"]), e) for e in self.events if e.get("event") in ("marker", "marker_deleted")]
        background = {}
        if (self.dir / "window" / "window.json").is_file():
            background = read_json(self.dir / "window" / "window.json").get("background_load") or {}
        for name, (start, end) in sorted(segments.items()):
            if not need(end is not None, f"I5: segment {name} has no end"):
                continue
            state = None
            for moment, e in markers:
                if moment <= start:
                    state = e
            ok = state is not None and state["event"] == "marker" and state["value"].get("wp") == "P5-10"
            need(ok, f"I5: no host marker written before segment {name}")
            if ok:
                need(parse_utc(state["value"]["until"]) >= end, f"I5: the marker's until ends before segment {name}")
            need(not any(start <= m <= end and e["event"] == "marker_deleted" for m, e in markers),
                 f"I5: marker deleted inside segment {name}")
            yields = [y for y in read_jsonl(self.dir / "window" / f"hostyield-{name}.jsonl")
                      if parse_utc(y["utc"]) <= start]
            if need(bool(yields), f"I5: no host-yield check before segment {name}"):
                last = yields[-1]
                yielded = all(last.get(k) for k in ("gpu_lock_free", "other_build_lock_free", "other_worker_idle")) \
                    and int(last.get("other_containers") or 0) == 0
                need(yielded or bool(background.get(name)),
                     f"I5: host not yielded before segment {name} and no background-load statement")
                need((start - parse_utc(last["utc"])).total_seconds() <= 330,
                     f"I5: the last host-yield check is more than 5 min 30 s before segment {name}")
            need((self.dir / "window" / f"quiet-{name}.jsonl").is_file(), f"I5: no quiet summary for {name}")
        if markers:
            need(markers[-1][1]["event"] == "marker_deleted", "I5: the marker was not deleted after the window")
        rows = []
        for name in segments:
            rows += read_jsonl(self.dir / "window" / f"quiet-{name}.jsonl")
        for g in groups:
            s, e = parse_utc(g["start"]), parse_utc(g["end"])
            need(any(a <= s and b is not None and e <= b for a, b in segments.values()),
                 f"I5: attempt {g['name']} is not inside one segment")
        return set(load_quiet(self.root).voided_groups(rows, groups))

    # I2 -------------------------------------------------------------------------------------------------------------
    def check_attempts(self):
        need = self.problems.need
        records = self.dir / "window" / "records"
        recorded = {p.stem for p in records.glob("*.json")} if records.is_dir() else set()
        cal_labels = {r["label"] for r in self.cal_rows if r.get("kind") == "attempt"}
        for label, (area, _d) in self.dirs.items():
            if area == "calibration":
                need(CAL_LABEL.match(label) is not None and label in cal_labels,
                     f"I2: calibration/{label} has no calibration ledger row")
            elif area == "runs":
                need(COUNTED_LABEL.match(label) is not None, f"I2: runs/{label} is not a counted label")
        for label in cal_labels:
            need(label in self.dirs or label in recorded, f"I2: calibration attempt {label} is not published")
        for row in self.manifest:
            label = row.get("label", "")
            if label.startswith(PREFIX):
                need(label in self.dirs or label in recorded, f"I2: manifest attempt {label} is not published")
        listed = {r.get("label") for r in self.manifest}
        for label, (area, _d) in self.dirs.items():
            if area == "runs":
                need(label in listed, f"I5: counted attempt {label} is not in the window's manifest")

    # calibration ----------------------------------------------------------------------------------------------------
    def check_calibration(self):
        need = self.problems.need
        replay = []
        for row in self.cal_rows:
            if row.get("kind") != "attempt":
                continue
            expected = next_cal_action(self.design, replay, row["set"])
            need(expected.get("action") == "run" and expected["label"] == row["label"]
                 and (expected["step"], expected["try"]) == (row.get("step"), row.get("try")),
                 f"calibration: {row['label']} is not the step the procedure gives ({expected})")
            area = self.dirs.get(row["label"])
            if area and area[0] == "calibration" and row["label"] in self.runs:
                run = self.runs[row["label"]]
                want_params = self.dir / f"params/cal-{row['set']}-s{row['step']}.json"
                need(want_params.is_file() and run.get("parameters") == read_json(want_params)
                     and run.get("params_sha256") == sha256_file(want_params),
                     f"calibration: {row['label']} did not run params/cal-{row['set']}-s{row['step']}.json")
                need((run.get("revs") or {}) == {"A": self.prereg["commits"]["A"], "B": self.prereg["commits"]["A"]},
                     f"calibration: {row['label']} did not run commit A")
                need(run.get("separate_builds") is False,
                     f"calibration: {row['label']} did not run one jar of commit A (separate_builds false)")
                result, _details = cal_result(area[1], run, self.design)
                recorded = row["result"]
                need(result == recorded or (recorded == "void" and result in ("stable", "unstable", "failed")),
                     f"calibration: {row['label']} recorded {recorded}, the records give {result}")
            elif row["result"] not in ("failed", "void"):
                self.problems.append(f"calibration: {row['label']} has no published record for result {row['result']}")
            replay.append(row)
        self.unstable = {}
        for set_name in self.design["sets"]:
            action = next_cal_action(self.design, replay, set_name, records=self.cal_record)
            if not need(action.get("action") in HELD, f"calibration: set {set_name} did not end held ({action})"):
                continue
            outcome = action["action"]
            rows = action.get("calibration_unstable", [])
            attempts = action.get("attempts", [])
            self.unstable[set_name] = {"outcome": outcome, "step": action["step"], "rows": rows,
                                       "attempts": attempts, "spread": action.get("spread", {})}
            need((self.prereg.get("held") or {}).get(set_name) == action["step"],
                 f"I1: prereg.json's held step for {set_name} is not the procedure's")
            need((self.prereg.get("held_outcome") or {}).get(set_name) == outcome,
                 f"I1: prereg.json's calibration outcome for {set_name} is not the procedure's {outcome}")
            need((self.prereg.get("calibration_unstable") or {}).get(set_name) == rows,
                 f"I1: prereg.json's calibration-unstable rows for {set_name} differ from the recomputation {rows}")
            need((self.prereg.get("calibration_unstable_attempts") or {}).get(set_name) == attempts,
                 f"I1: prereg.json's calibration-unstable attempts for {set_name} differ from the procedure's "
                 f"{attempts}")
            held_rows = [r for r in self.cal_rows if r.get("kind") == "held" and r.get("set") == set_name]
            need(len(held_rows) == 1 and held_rows[0]["step"] == action["step"]
                 and held_rows[0].get("outcome", "held") == outcome
                 and held_rows[0].get("calibration_unstable", []) == rows
                 and held_rows[0].get("attempts", []) == attempts,
                 f"calibration: set {set_name} has no single {outcome} row at step {action['step']} with the "
                 "recomputed calibration-unstable rows")
        return replay

    def cal_record(self, label):
        """(directory, run.json or None) of a published calibration attempt."""
        area = self.dirs.get(label)
        if not area or area[0] != "calibration":
            return self.dir / "calibration" / label, None
        return area[1], self.runs.get(label)

    # all ------------------------------------------------------------------------------------------------------------
    def run(self):
        need = self.problems.need
        self.problems += [f"I3: {t}" for t in file_problems(self.dir)]
        self.check_prereg()
        self.check_commits()
        cal = self.check_calibration()
        self.check_attempts()
        layout = {}
        for label, (area, _d) in self.dirs.items():
            m = COUNTED_LABEL.match(label)
            if area == "runs" and m:
                layout.setdefault((m.group(1), int(m.group(2))), {})[int(m.group(3))] = label
        groups = [{"name": label, "start": self.runs[label]["start"], "end": self.runs[label]["end"]}
                  for tries in layout.values() for label in tries.values() if label in self.runs]
        cal_groups = [{"name": r["label"], "start": r["start_utc"], "end": r["end_utc"]}
                      for r in self.cal_rows if r.get("kind") == "attempt"]
        voided = self.check_window(groups + cal_groups)
        for r in self.cal_rows:
            if r.get("kind") == "attempt":
                need((r["result"] == "void") == (r["label"] in voided and r["result"] != "escalate"),
                     f"I5: calibration {r['label']} recorded {r['result']}, the quiet-window summary "
                     f"{'voids' if r['label'] in voided else 'does not void'} it")
        statuses, used, attempts = {}, {}, []
        order = []
        for (cell, pair), tries in sorted(layout.items()):
            need(cell in self.prereg["cells"] and pair < self.prereg["cells"][cell]["pairs"],
                 f"I1: {cell} pair {pair} is not preregistered")
            need(sorted(tries) == list(range(1, len(tries) + 1)), f"I2: {cell} pair {pair} tries are not 1..n")
            for t in sorted(tries):
                label = tries[t]
                if not need(label in self.runs, f"I3: {label} has no run.json"):
                    continue
                directory, run = self.dirs[label][1], self.runs[label]
                self.check_counted(label, run, cell, pair)
                self.check_builds(label, directory, run, self.prereg["cells"][cell]["separate_builds"])
                status, causes, per_run = classify(directory, run, self.design)
                # every run with results needs its flags.txt (the runner writes it before JMH starts); a run
                # that never started has neither
                self.check_jvm(label, [(e["index"], d) for e, d in attempt_runs(directory, run)
                                       if e["index"] in per_run])
                self.check_rows(label, directory, run, per_run)
                if label in voided:
                    causes = causes + ["quiet window"]
                    status = {"valid": "void", "timing": "void"}.get(status, status)
                elif status == "timing":
                    status = "sanity"
                if status == "valid" and "valid" in statuses.get((cell, pair), []):
                    self.problems.append(f"repeat: {label} ran after a valid try of its pair")
                statuses.setdefault((cell, pair), []).append(status)
                first_valid = status == "valid" and (cell, pair) not in used
                if first_valid:
                    used[(cell, pair)] = (label, per_run)
                attempts.append({"label": label, "cell": cell, "pair": pair, "try": t, "status": status,
                                 "causes": causes, "used": first_valid, "start": run.get("start")})
                order.append((run.get("start"), cell, pair, t))
        plan = window_plan(self.design)
        firsts = [(c, k) for _s, c, k, t in sorted(order) if t == 1]
        need(firsts == [x for x in plan if x in set(firsts)], "I1: counted pairs ran out of the design's order")
        action = next_counted_action(self.design, statuses)
        need(action["action"] == "done", f"counted runs incomplete or escalated: {action}")
        return {"attempts": attempts, "used": used, "calibration": cal, "action": action,
                "unstable": self.unstable}


# --- tables ----------------------------------------------------------------------------------------------------------

def rows_of_cell(used, cell, variant_index):
    """{row key: [score per used pair]} for one side (variant A or B) of a cell."""
    out = {}
    for (c, _pair), (_label, per_run) in sorted(used.items()):
        if c != cell:
            continue
        # per_run holds both runs of the attempt; take the one whose variant is variant_index ("A" or "B")
        for index, rows in per_run.items():
            if variant_index(index, _pair):
                for key, r in rows.items():
                    out.setdefault(key, []).append(r)
    return out


def side_rows(used, cell, letter):
    def pick(index, pair):
        first = first_of(pair)
        variant = first if index == 0 else ("B" if first == "A" else "A")
        return variant == letter
    return rows_of_cell(used, cell, pick)


def row_label(key):
    """The stability rule's name of a row (check.stability), as prereg.json's calibration_unstable lists it."""
    return f"{key[0]} {key[1]} t{key[2]} {key[3]}"


def unstable_note(key, unstable, set_name):
    """(listed, spread in %) of a row in a set's calibration-unstable list (P5-10 AM3.3)."""
    info = (unstable or {}).get(set_name) or {}
    label = row_label(key)
    if label not in info.get("rows", []):
        return False, None
    value = (info.get("spread") or {}).get(label)
    return True, (rnd(100 * value, 3) if value is not None else None)


def note_text(listed, spread):
    return f"{UNSTABLE_LABEL}, last-step fork spread {spread} %" if listed else ""


def before_after(used, design, unstable=None):
    a, b = side_rows(used, "ab", "A"), side_rows(used, "ab", "B")
    aa_a, aa_b = side_rows(used, "aa", "A"), side_rows(used, "aa", "B")
    table = []
    for key in sorted(set(a) & set(b)):
        if key[0].startswith(CONTROLS):
            continue
        sa, sb = [r["score"] for r in a[key]], [r["score"] for r in b[key]]
        ma, mb = median(sa), median(sb)
        err = median([r["error"] for r in a[key]]) + median([r["error"] for r in b[key]])
        pairs = list(zip([r["score"] for r in aa_a.get(key, [])], [r["score"] for r in aa_b.get(key, [])]))
        aa_range = max(abs(y - x) for x, y in pairs) if pairs else None
        diff = mb - ma
        beyond = aa_range is not None and abs(diff) > err and abs(diff) > aa_range
        listed, spread = unstable_note(key, unstable, design["cells"]["ab"]["set"])
        table.append({"benchmark": key[0].rsplit(".", 2)[-2] + "." + key[0].rsplit(".", 1)[-1], "mode": key[1],
                      "threads": key[2], "params": key[3], "unit": a[key][0]["unit"],
                      "A": rnd(ma), "B": rnd(mb), "diff": rnd(diff), "diff_pct": rnd(100 * diff / ma if ma else None, 3),
                      "jmh_error": rnd(err), "aa_range": rnd(aa_range), "n": (len(sa), len(sb), len(pairs)),
                      "verdict": "beyond" if beyond else "within", "key": key,
                      "calibration_unstable": listed, "cal_spread_pct": spread})
    return table


def single(used, design, unstable=None):
    rows = {}
    for (c, _pair), (_label, per_run) in sorted(used.items()):
        if c != "one":
            continue
        for rows_of_run in per_run.values():
            for key, r in rows_of_run.items():
                rows.setdefault(key, []).append(r)
    reference = {design["namespace"] + n for n in design["reference_rows"]}
    table = []
    for key, rs in sorted(rows.items()):
        if key[0] == BASELINE or key[0].endswith("Controls.unconsumed"):
            continue
        scores = [r["score"] for r in rs]
        listed, spread = unstable_note(key, unstable, design["cells"]["one"]["set"])
        table.append({"key": key, "calibration_unstable": listed, "cal_spread_pct": spread,
                      "benchmark": key[0].rsplit(".", 2)[-2] + "." + key[0].rsplit(".", 1)[-1], "mode": key[1],
                      "threads": key[2], "params": key[3], "unit": rs[0]["unit"], "median": rnd(median(scores)),
                      "min": rnd(min(scores)), "max": rnd(max(scores)),
                      "error": rnd(median([r["error"] for r in rs])), "n": len(scores),
                      "reference": key[0] in reference})
    return table


def render(result, design):
    unstable = result.get("unstable") or {}
    lines = ["### Before and after P5-5 (Outbound, GoMuxFilter)", "",
             "| benchmark | params | threads | unit | A (before) | B (after) | B - A | % | JMH error | A/A range | "
             "verdict | note |", "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in before_after(result["used"], design, unstable):
        lines.append(f"| {r['benchmark']} | {r['params']} | {r['threads']} | {r['unit']} | {r['A']} | {r['B']} | "
                     f"{r['diff']} | {r['diff_pct']} | {r['jmh_error']} | {r['aa_range']} | {r['verdict']} | "
                     f"{note_text(r['calibration_unstable'], r['cal_spread_pct'])} |")
    lines += ["", "### Other benchmarks (one jar)", "",
              "| benchmark | mode | params | unit | median | min | max | JMH error | runs | note |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in single(result["used"], design, unstable):
        note = "; ".join(n for n in (design["reference_label"] if r["reference"] else "",
                                     note_text(r["calibration_unstable"], r["cal_spread_pct"])) if n)
        lines.append(f"| {r['benchmark']} | {r['mode']} | {r['params']} | {r['unit']} | {r['median']} | {r['min']} | "
                     f"{r['max']} | {r['error']} | {r['n']} | {note} |")
    lines += ["", "### Attempts", "", "| attempt | cell | pair | try | status | used | causes |",
              "|---|---|---|---|---|---|---|"]
    for a in result["attempts"]:
        lines.append(f"| {a['label']} | {a['cell']} | {a['pair']} | {a['try']} | {a['status']} | "
                     f"{'yes' if a['used'] else 'no'} | {'; '.join(a['causes']) or '-'} |")
    lines += ["", "### Calibration", "", "| attempt | set | step | try | result |", "|---|---|---|---|---|"]
    for r in result["calibration"]:
        lines.append(f"| {r['label']} | {r['set']} | {r['step']} | {r['try']} | {r['result']} |")
    lines += ["", "| set | outcome | step | calibration-unstable rows | from attempts |", "|---|---|---|---|---|"]
    for set_name in design["sets"]:
        info = unstable.get(set_name)
        if info:
            lines.append(f"| {set_name} | {info['outcome']} | {info['step']} | {len(info['rows'])} | "
                         f"{', '.join(info['attempts']) or '-'} |")
    return "\n".join(lines) + "\n"


def table_problems(text, result, design):
    """P5-10 AM3.3: in the results tables, every calibration-unstable row carries the label and its last-step spread,
    and no other row carries the label."""
    out = []
    unstable = result.get("unstable") or {}
    sections, current = {}, None
    for line in text.splitlines():
        if line.startswith("### "):
            current = line
        elif current and line.startswith("| ") and not line.startswith("|---"):
            sections.setdefault(current, []).append(line)
    tables = (("ab", "### Before and after P5-5", before_after(result["used"], design, unstable),
               lambda r: f"| {r['benchmark']} | {r['params']} | {r['threads']} | "),
              ("one", "### Other benchmarks", single(result["used"], design, unstable),
               lambda r: f"| {r['benchmark']} | {r['mode']} | {r['params']} | "))
    for cell, title, rows, prefix in tables:
        lines = [l for head, ls in sections.items() if head.startswith(title) for l in ls]
        for r in rows:
            found = [l for l in lines if l.startswith(prefix(r))]
            if len(found) != 1:
                out.append(f"tables: {title[4:]} has {len(found)} lines for {row_label(r['key'])}")
                continue
            if r["calibration_unstable"]:
                if UNSTABLE_LABEL not in found[0] or f"{r['cal_spread_pct']} %" not in found[0]:
                    out.append(f"tables: {row_label(r['key'])} is calibration-unstable and its line lacks the label "
                               f"or its last-step spread ({r['cal_spread_pct']} %)")
            elif UNSTABLE_LABEL in found[0]:
                out.append(f"tables: {row_label(r['key'])} is labelled {UNSTABLE_LABEL} and is not in the list")
    return out


def replace_block(text, rendered):
    if BEGIN not in text or END not in text:
        raise ValueError("README.md has no generated block")
    head, rest = text.split(BEGIN, 1)
    _old, tail = rest.split(END, 1)
    return head + BEGIN + "\n" + rendered + END + tail


def main(argv=None):
    parser = argparse.ArgumentParser(prog="check.py")
    parser.add_argument("--root", default=None)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve() if args.root else find_root()
    evidence = Evidence(HERE, root)
    result = evidence.run()
    rendered = render(result, evidence.design)
    evidence.problems += table_problems(rendered, result, evidence.design)
    readme = HERE / "README.md"
    if readme.is_file():
        new = replace_block(readme.read_text(), rendered)
        if args.write:
            readme.write_text(new)
        elif new != readme.read_text():
            evidence.problems.append("README.md's generated block differs from the rendering (run with --write)")
            evidence.problems += [f"README.md {t}" for t in table_problems(readme.read_text(), result,
                                                                           evidence.design)]
    for problem in evidence.problems:
        print("FAIL", problem)
    print(f"check.py: {len(result['attempts'])} counted attempts, {len(evidence.problems)} problems")
    return 1 if evidence.problems else 0


if __name__ == "__main__":
    sys.exit(main())
