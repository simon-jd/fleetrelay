#!/usr/bin/env python3
"""Check the startup measurement's evidence (P5-9) and recompute every published number from the raw records.

  python3 -B check.py [--root REPO] [--write]
  evaluate(evidence_dir, root=None) -> (problems, results)     (another script's entry: writes nothing)

Written on the merged P5-1 and P5-15 tools and P5-2's images files. The evidence directory is this file's
directory. Numbers come from runs/<label>/startup.json (startup timer, one object per repetition), the run's cgroup
samples (memory.current over the pre-idle window), window/image-sizes.json (image sizes, P5-9 AM1.12) and the
published images files (archive sizes). Exit 0 when every check holds and README.md's generated block equals the
rendering; --write rewrites the block. The measured parts are design.json's measurements. The parts the design
leaves out (its reductions: failover recovery, SIGTERM to exit, the start against a paused PostgreSQL) have no cell,
no row and no verdict; the rendering lists them with the reason. recommendation() applies the design's choice rule.
evaluate() runs the same checks (the README comparison included), turns any exception into a problem and returns
results whose values JSON serialises as they are: every attempt (counted, calibration, superseded, records) with its
status and causes, the provenance check.py verified and the window's segments, quiet samples, host-yield checks and
background load.

  I1  counted attempts match prereg.json (prereg SHA-256, cell, fingerprint, git commit and status outside docs/,
      parameters, variants' images files); calibration attempts match calibration/cal-prereg.json's fingerprint and
      git commit;
  I2  every attempt (calibration included) is published or recorded, and carries a cause when it is not valid;
  I3  raw records complete (every published attempt directory has its run.json); files committable;
  I4  the variants carry one application and differ only in the archive (make-prereg.py's i4_problems on the
      published images files), each repetition ran its own variant's images;
  I5  host marker (its until covers each segment, deleted after the window), host-yield checks (the last one before
      a segment yielded, or window/window.json states the background load), quiet-window summaries; every group
      lies inside one segment; an attempt with a hit is void, calibration attempts included (the ledger's result
      is compared with the summary, P5-9 AM3).

Archive use (P5-9 AM1.4): the calibration's classload runs (one per variant, P5-15 AM5.1 record on the three Java
services) show for every service whether the variant's archive was mapped and how many application classes came from
it; an archive variant with none is the Escalate "an archive is not used at run time"; the coverage table puts the
window's share next to P5-2's. The JDK default archive's unusable lines (the base image dumped it without the run's
--enable-native-access) never count against a variant; a native-access mismatch on an application archive is the
Escalate "an archive is not used at run time" in kind; other unusable lines are listed under the table (P5-9 AM1.10).
The recorder files that mismatch under the archive opened last: under a dynamic application archive above the static
JDK default archive it is the JDK archive's line, a note (P5-9 AM2).
"""
from __future__ import annotations

import argparse
import csv
import datetime
import gzip
import hashlib
import importlib.util
import io
import json
import math
import os
import pathlib
import re
import statistics
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
PREFIX = "p5-9-"
SHORT = {"plain-vs-cds": "cds", "plain-vs-aot": "aot", "aa": "aa"}
LONG = {v: k for k, v in SHORT.items()}
STARTUP_LABEL = re.compile(r"^p5-9-(cds|aot|aa)-(readyz|first-command|sigterm|silent-pg)(?:-(control-api|dispatcher|"
                           r"gateway-a))?-k(\d+)-t(\d+)$")
FAILOVER_LABEL = re.compile(r"^p5-9-(cds|aot|aa)-failover-t(\d+)-p(\d+)-([ab])$")
MEMORY_LABEL = re.compile(r"^p5-9-(cds|aot|aa)-memory-t(\d+)-p(\d+)-([ab])$")
CAL_LABEL = re.compile(r"^p5-9-cal-2-")
COUNTED_PREFIX = re.compile(r"^p5-9-(cds|aot|aa)-")
TRY_OF = re.compile(r"-t(\d+)(?=-|$)")
# The startup timer appends one manifest line per repetition (its compose project, label <attempt>-r<k>) next to the
# attempt's own line; such a line is covered by its attempt.
REPETITION_LABEL = re.compile(r"^(?P<attempt>.+)-r\d+$")
MAX_TRIES = 4
BEGIN, END = "<!-- BEGIN GENERATED -->", "<!-- END GENERATED -->"


def find_root():
    env = os.environ.get("P59_ROOT")
    if "--root" in sys.argv:
        env = sys.argv[sys.argv.index("--root") + 1]
    if env:
        return pathlib.Path(env).resolve()
    for candidate in HERE.parents:
        if (candidate / "java" / "perf" / "startup").is_file():
            return candidate
    raise SystemExit("cannot find the repository: give --root or P59_ROOT")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Problems(list):
    def need(self, ok, text):
        if not ok:
            self.append(text)
        return ok


def read_json(path):
    data = pathlib.Path(path).read_bytes()
    return json.loads(gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data)


def read_jsonl(path):
    path = pathlib.Path(path)
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.is_file() else []


def sha256_file(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def parse_utc(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def p90(values):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    rank = max(1, -(-len(values) * 90 // 100))   # nearest rank
    return values[rank - 1]


def rnd(value):
    return None if value is None else round(value, 1)


def get(rep, dotted):
    value = rep
    for part in dotted.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value


# --- one attempt -----------------------------------------------------------------------------------------------------

def raw_json(path, expected):
    """Return a typed raw artifact or None for an interrupted/missing write."""
    try:
        value = read_json(path)
    except (FileNotFoundError, ValueError, EOFError, gzip.BadGzipFile):
        return None
    return value if isinstance(value, expected) else None


def startup_attempt(directory, run, cell):
    """(status, causes, {variant: [repetitions]}). status valid | failed."""
    causes = []
    reps = raw_json(directory / "startup.json", list)
    if reps is None:
        causes.append("missing or incomplete startup.json")
        reps = []
    by = {"A": [], "B": []}
    for rep in reps:
        if not isinstance(rep, dict):
            causes.append("invalid repetition record")
        elif rep.get("void"):
            causes.append(f"repetition {rep.get('repetition')} void: {rep.get('void_reason')}")
        elif rep.get("variant") in by:
            by[rep["variant"]].append(rep)
    want = cell["parameters"]["reps"]
    if not run.get("start") or not run.get("end"):
        causes.append("incomplete raw interval")
    if run.get("verdict") != "passed" or run.get("exit_code") != 0:
        causes.append(f"verdict {run.get('verdict')} exit {run.get('exit_code')}")
    if any(len(v) != want for v in by.values()):
        causes.append(f"repetitions per side {[len(by['A']), len(by['B'])]}, expected {want}")
    return ("failed" if causes else "valid"), causes, by


def side_figures(reps, stats):
    return {s: {"median": median([get(r, s) for r in reps]), "p90": p90([get(r, s) for r in reps]),
                "n": sum(get(r, s) is not None for r in reps)} for s in stats}


def memory_half_ok(run):
    """A memory half is usable when it passed and records a pre-idle window (from_ns, until_ns). pair_evidence
    also checks the samples inside it."""
    window = run.get("pre_idle") if isinstance(run.get("pre_idle"), dict) else {}
    lo, hi = window.get("from_ns"), window.get("until_ns")
    return (run.get("verdict") == "passed" and run.get("exit_code") == 0
            and type(lo) is int and type(hi) is int and lo <= hi)


def memory_attempt(halves, cell):
    """(status, causes, halves) of one AB/BA pair of a memory cell (the P5-9 contract's group, "an AB/BA pair": the
    pair is the try and the repeat unit); a half without a pre-idle window fails it."""
    ok = len(halves) == 2 and all(memory_half_ok(h) for h in halves)
    return ("valid" if ok else "failed"), ([] if ok else ["a half failed or has no pre-idle window"]), halves


def pair_evidence(cell_name, k, directories, runs, cell, services):
    """Each directory and its expected label are supplied by the schedule, never by another raw record."""
    halves, causes = [], []
    memory = cell_name.endswith(".memory")
    for label, directory in directories.items():
        run = runs.get(label)
        if run is None:
            causes.append(f"{label}: missing or incomplete run.json")
            continue
        if (run.get("label") != label or type(run.get("pair")) is not int or run["pair"] != k
                or run.get("variant") != label[-1].upper()):
            causes.append(f"{label}: run label, pair or variant differs from the scheduled half")
            continue
        if not run.get("start") or not run.get("end"):
            causes.append(f"{label}: incomplete raw interval")
        half = dict(run)
        if memory and memory_half_ok(run):
            window = run["pre_idle"]
            samples = cgroup_samples(directory)
            for service in services:
                if memory_mean_mib(samples, service, window["from_ns"], window["until_ns"]) is None:
                    causes.append(f"I3: {label} has no in-window cgroup sample for {service}")
            half["memory_samples"] = samples
        halves.append(half)
    judge = memory_attempt if memory else failover_attempt
    status, reasons, data = judge(halves, cell)
    return ("failed" if causes else status), causes + reasons, data


def failover_attempt(halves, cell):
    """(status, causes, halves) of one AB/BA pair of a failover cell: both halves passed with failover.complete."""
    ok = len(halves) == 2 and all(h.get("verdict") == "passed" and (h.get("failover") or {}).get("complete") is True
                                  for h in halves)
    return ("valid" if ok else "failed"), ([] if ok else ["a half failed or is incomplete"]), halves


# --- calibration -----------------------------------------------------------------------------------------------------

def reps_held(rows_at_r, stats):
    """Two consecutive attempts at one R hold when every side's median of every statistic differs by <= max(5 %,
    50 ms)."""
    if len(rows_at_r) < 2:
        return False
    a, b = rows_at_r[-2]["medians"], rows_at_r[-1]["medians"]
    for key in stats:
        for side in ("A", "B"):
            x, y = (a.get(side) or {}).get(key), (b.get(side) or {}).get(key)
            if x is None or y is None or abs(x - y) > max(0.05 * max(abs(x), abs(y)), 50.0):
                return False
    return True


def next_reps_action(design, rows, key):
    """The repetition calibration of one measurement key ("readyz.control-api", "first-command", ...)."""
    ladder = design["calibration"]["reps"]["ladder"]
    stats = design["measurements"][key.split(".")[0]]["statistics"]
    step, at_step, failed = 0, [], 0
    for row in rows:
        if row.get("kind") != "attempt" or row.get("measurement") != key:
            continue
        if row["reps"] != ladder[step]:
            return {"action": "error", "why": f"{row['label']} ran R={row['reps']}, the ladder is at {ladder[step]}"}
        if row["result"] in ("failed", "void"):
            failed += 1
            if failed >= 3:
                return {"action": "escalate", "why": f"{key}: three failed or void tries at R={ladder[step]}"}
            continue
        at_step.append(row)
        if reps_held(at_step, stats):
            return {"action": "held", "reps": ladder[step]}
        if len(at_step) >= 2:
            step, at_step, failed = step + 1, [], 0
            if step == len(ladder):
                return {"action": "escalate", "why": f"{key}: no stable median up to R={ladder[-1]}"}
    return {"action": "run", "reps": ladder[step]}


def reps_used(design, rows, key):
    """The labels of the two consecutive attempts whose medians held key's repetition count, or []."""
    mine = [r for r in rows if r.get("kind") == "attempt" and r.get("measurement") == key]
    for i in range(len(mine)):
        action = next_reps_action(design, mine[:i + 1], key)
        if action["action"] == "held":
            at = [r for r in mine[:i + 1] if r.get("reps") == action["reps"]
                  and r.get("result") not in ("failed", "void")]
            return [r.get("label") for r in at[-2:]]
        if action["action"] != "run":
            return []
    return []


# A calibration ledger row's result in the attempt list's words (results["attempts"] status): the rows that ended
# well are valid; failed, void and escalate stay as written.
CAL_STATUS = {"held": "valid", "ok": "valid", "used": "valid"}
CAL_KIND = {"r17": "cal-r17", "attempt": "cal-reps", "classload": "classload"}
# results["attempts"] category (the shared phase-5 interface, 2026-12-10T17:06Z addendum): escalate is a failure
CATEGORY = {"valid": "valid", "void": "void", "failed": "failed", "escalate": "failed", "superseded": "superseded",
            "record": "other"}


def cal_causes(row):
    """The causes a calibration ledger row records (`details` is the classload rows' older name)."""
    causes = row.get("causes")
    if causes is None:
        causes = row.get("details")
    return [str(c) for c in causes] if isinstance(causes, list) else []


def cal_quiet_problem(row, hit):
    """None when a calibration ledger row's result agrees with the quiet-window summary (P5-9 AM3.2), else the
    problem. r17: void exactly when the summary voids it; reps (kind attempt): failed when the attempt exited
    non-zero, else void exactly when the summary voids it, else ok; classload: void exactly when the summary voids
    it, unless the run escalated."""
    kind, result = row.get("kind"), row.get("result")
    if kind == "r17":
        ok = (result == "void") == hit
    elif kind == "attempt":
        ok = result == ("failed" if row.get("exit_code") != 0 else ("void" if hit else "ok"))
    elif kind == "classload":
        ok = (result == "void") == (hit and result != "escalate")
    else:
        return None
    if ok:
        return None
    return (f"I5: calibration {row.get('label')} recorded {result} (exit {row.get('exit_code')}), the quiet-window "
            f"summary {'voids' if hit else 'does not void'} it")


def git_status_outside_docs(status):
    """The lines of `git status --porcelain` (a string or a list of lines) whose path lies outside docs/ and is not
    README.md: the evidence and the phase doc are the only paths a window adds."""
    lines = status.splitlines() if isinstance(status, str) else list(status or [])
    return [line for line in lines if line.strip() and line[3:].split("/", 1)[0] not in ("docs", "README.md")]


# The R1-7 calibration step (the P5-9 contract's Scope 1): per comparison one plain-against-variant startup pair per
# attempt. "A calibration step counts as held only when at least two consecutive attempts at that step hold (P4-5
# AM6); every attempt is kept": the step holds when two attempts in a row (ledger order) hold; a failed attempt
# breaks the run; three failed attempts are the tooling fix package Scope 1 names. An attempt with a quiet-window
# hit is void and repeated (the contract's common rule): it is kept, says nothing about the tool, and neither holds,
# breaks the run nor counts as failed; a fourth void attempt of a comparison escalates (the host is not quiet;
# P5-9 AM3.1).
R17_COMPARISONS = ("plain-vs-cds", "plain-vs-aot")
R17_FAILED_MAX = 3
R17_VOID_MAX = 3


def r17_causes(run, reps, cell, code=0):
    """Why one R1-7 attempt does not hold (empty: it holds): the attempt passed (run.json verdict and exit code, and
    the subprocess's exit code when the driver has it), no repetition is void, each side has the cell's repetitions,
    and every repetition records its variant and the images file and image ids the calibration cell names for that
    variant (cal-prereg.json r17-<v>: A plain, B the variant)."""
    causes = []
    run = run if isinstance(run, dict) else {}
    if code != 0 or run.get("verdict") != "passed" or run.get("exit_code") != 0:
        causes.append(f"exit {code}, verdict {run.get('verdict')} exit {run.get('exit_code')}")
    by = {"A": [], "B": []}
    for rep in reps if isinstance(reps, list) else []:
        if not isinstance(rep, dict):
            causes.append("invalid repetition record")
        elif rep.get("void"):
            causes.append(f"repetition {rep.get('repetition')} void")
        elif rep.get("variant") not in by:
            causes.append(f"repetition {rep.get('repetition')} records variant {rep.get('variant')!r}")
        else:
            by[rep["variant"]].append(rep)
    want = cell["parameters"]["reps"]
    if any(len(v) != want for v in by.values()):
        causes.append(f"repetitions per side {[len(by['A']), len(by['B'])]}, expected {want}")
    for letter, found in by.items():
        variant = cell["variants"][letter]
        for rep in found:
            if rep.get("images") != variant["images"]:
                causes.append(f"repetition {rep.get('repetition')} ({letter}) names images {rep.get('images')!r}, "
                              f"not {variant['images']}")
            if rep.get("variant_image_ids") != variant["image_ids"]:
                causes.append(f"repetition {rep.get('repetition')} ({letter}) image ids differ from "
                              f"{variant['images']}")
    return causes


def r17_history(rows, comparison):
    """Replay one comparison in ledger order. A terminal step cannot be reopened."""
    held, failed, voids, count = [], 0, 0, 0
    terminal = None
    previous_end = None
    for row in rows:
        if row.get("kind") != "r17":
            continue
        if row.get("comparison") not in R17_COMPARISONS:
            return {"action": "escalate", "why": f"R1-7 unknown comparison for {row.get('label')}"}, []
        if row["comparison"] != comparison:
            continue
        if terminal is not None:
            return {"action": "escalate", "why": f"r17 {comparison}: {row.get('label')} after terminal {terminal}"}, []
        count += 1
        expected = f"p5-9-cal-2-r17-{SHORT[comparison]}-t{count}"
        if row.get("label") != expected or row.get("try", count) != count:
            return {"action": "escalate", "why": f"R1-7 {comparison}: expected {expected}, got {row.get('label')}"}, []
        if row.get("start_utc") and row.get("end_utc"):
            start, end = parse_utc(row["start_utc"]), parse_utc(row["end_utc"])
            if end < start or (previous_end is not None and start < previous_end):
                return {"action": "escalate", "why": f"R1-7 out-of-order interval for {expected}"}, []
            previous_end = end
        result = row.get("result")
        if result == "void":
            voids += 1
            if voids > R17_VOID_MAX:
                terminal = {"action": "escalate", "why": f"r17 {comparison}: {voids} void attempts (host not quiet)"}
        elif result == "held":
            if row.get("exit_code", 0) != 0:
                return {"action": "escalate", "why": f"r17 {row.get('label')}: held with exit {row['exit_code']}"}, []
            held.append(row.get("label"))
            if len(held) == 2:
                terminal = {"action": "held"}
        elif result == "failed":
            held.clear()
            failed += 1
            if failed >= R17_FAILED_MAX:
                terminal = {"action": "escalate", "why": f"r17 {comparison}: {failed} failed attempts (tooling fix package)"}
        else:
            return {"action": "escalate", "why": f"r17 {comparison}: unknown result {result!r}"}, []
    return terminal or {"action": "run", "try": count + 1}, held if terminal == {"action": "held"} else []


def successful_calibration_problems(row, directory, design, cal, cal_sha):
    """Look up each successful ledger entry in its own source directory (private or published)."""
    label = row["label"]
    run = raw_json(directory / "run.json", dict) or {}
    if (run.get("label") != label or row.get("exit_code") != 0
            or run.get("verdict") != "passed" or run.get("exit_code") != 0):
        return [f"I1: successful calibration {label} lacks its own passed run.json (exit {row.get('exit_code')})"]
    problems = []
    for key, field in (("fingerprint", "fingerprint"), ("git_sha", "git commit")):
        if run.get(key) != cal.get(key):
            problems.append(f"I1: calibration {label} {field} differs from calibration/cal-prereg.json's")
    try:
        within = (parse_utc(row["start_utc"]) <= parse_utc(run["start"]) <= parse_utc(run["end"])
                  <= parse_utc(row["end_utc"]))
    except (KeyError, TypeError, ValueError):
        within = False
    if not within:
        problems.append(f"I5: calibration {label} raw time outside ledger interval")
    if row.get("kind") == "classload":
        return problems
    if run.get("prereg_sha256") != cal_sha:
        problems.append(f"I1: calibration {label} names another calibration preregistration")
    r17 = row["kind"] == "r17"
    key = f"r17-{SHORT.get(row.get('comparison'))}" if r17 else f"reps.{row['measurement']}.r{row['reps']}"
    cell = cal.get("cells", {}).get(key)
    if not cell or run.get("prereg_cell") != key or run.get("parameters") != cell["parameters"]:
        return problems + [f"I1: calibration {label} did not run its calibration cell {key}"]
    reps = raw_json(directory / "startup.json", list) or []
    causes = r17_causes(run, reps, cell, row.get("exit_code"))
    if causes:
        prefix = f"r17 {label} is recorded held but" if r17 else f"{label} invalid startup repetitions:"
        problems.append(f"calibration: {prefix} {'; '.join(causes)}")
    elif not r17:
        stats = design["measurements"][row["measurement"].split(".")[0]]["statistics"]
        medians = {side: {s: median([get(rep, s) for rep in reps if rep["variant"] == side]) for s in stats}
                   for side in ("A", "B")}
        if row.get("medians") != medians:
            problems.append(f"calibration: {label} ledger medians differ from startup.json")
    return problems


def calibration_identity_problems(rows):
    seen, tries = set(), {}
    for row in rows:
        kind = row.get("kind")
        if kind not in CAL_KIND:
            continue
        label = row.get("label")
        if label in seen:
            yield label, f"calibration: duplicate attempt label {label}"
        seen.add(label)
        if kind == "r17":
            continue  # r17_history checks the comparison, ordinal and terminal state.
        key = row.get("variant" if kind == "classload" else "measurement", "")
        t = tries[kind, key] = tries.get((kind, key), 0) + 1
        expected = (f"p5-9-cal-2-classload-{key}-t{t}" if kind == "classload"
                    else f"p5-9-cal-2-reps-{key.replace('.', '-')}-r{row.get('reps')}-t{t}")
        if label != expected or row.get("try", t) != t:
            yield label, f"calibration: expected {expected}, got {label}"


def calibration_interval_problem(row, freeze):
    if row.get("kind") not in CAL_KIND:
        return None
    try:
        if parse_utc(row["start_utc"]) <= parse_utc(row["end_utc"]) < parse_utc(freeze):
            return None
    except (KeyError, TypeError, ValueError):
        pass
    return f"I1: calibration {row.get('label')} has no complete interval before preregistration"


def r17_held(rows):
    return {c for c in R17_COMPARISONS if next_r17_action(rows, c)["action"] == "held"}


def r17_used(rows, comparison):
    return r17_history(rows, comparison)[1]


def next_r17_action(rows, comparison):
    return r17_history(rows, comparison)[0]


# --- counted layout --------------------------------------------------------------------------------------------------

MEMORY_SERVICES = ("control-api", "dispatcher", "gateway-a", "gateway-b")
PAIR_MEASUREMENTS = ("failover", "memory")


def plan(design):
    """[(cell, attempt k)] in window order: per measurement and service, the aa, cds and aot attempts interleaved.
    A failover or memory cell is one pairs schedule; its attempt k is AB/BA pair k (the P5-9 contract's group), the
    cells in the order aa, cds, aot."""
    out = []
    for name in design["window_order"]:
        m = design["measurements"][name]
        for svc in (design["services"] if m["per_service"] else [None]):
            suffix = f".{name}" + (f".{svc}" if svc else "")
            if name in PAIR_MEASUREMENTS:
                out += [(f"{c}{suffix}", k) for c in ("aa", "plain-vs-cds", "plain-vs-aot") for k in range(m["pairs"])]
                continue
            for k in range(m["pairs"]):
                order = ("aa", "plain-vs-cds", "plain-vs-aot") if k % 2 == 0 else ("plain-vs-aot", "plain-vs-cds", "aa")
                out += [(f"{c}{suffix}", k) for c in order]
    return out


def label_of(cell, k, t):
    """A startup attempt's label; for a failover or memory cell the label prefix of try t (the pairs tool names the
    halves <prefix>p<k>-a and <prefix>p<k>-b)."""
    comp, name, *svc = cell.split(".")
    if name in PAIR_MEASUREMENTS:
        return f"{PREFIX}{SHORT[comp]}-{name}-t{t}-"
    return f"{PREFIX}{SHORT[comp]}-{name}" + (f"-{svc[0]}" if svc else "") + f"-k{k}-t{t}"


def pair_group(prefix, k):
    """The quiet-window group and ledger name of pair k under a label prefix, and its two half labels."""
    return f"{prefix}p{k}", [f"{prefix}p{k}-a", f"{prefix}p{k}-b"]


def next_counted_action(design, statuses):
    """The next counted run. A failover or memory cell's first try runs its whole pairs schedule (every pair under
    prefix t1); a pair without a valid try is then repeated on its own (`--only-pair k`, prefix t<try>), at most
    three repeats per pair (`pairs` lists the pair indices to run, None for all)."""
    for cell, k in plan(design):
        tries = statuses.get((cell, k), [])
        if "valid" in tries:
            continue
        if len(tries) >= MAX_TRIES:
            return {"action": "escalate", "why": f"{cell} attempt {k}: {MAX_TRIES} tries without a valid one"}
        action = {"action": "run", "cell": cell, "attempt": k, "try": len(tries) + 1,
                  "label": label_of(cell, k, len(tries) + 1)}
        if cell.split(".")[1] in PAIR_MEASUREMENTS:
            n = design["measurements"][cell.split(".")[1]]["pairs"]
            fresh = not any(statuses.get((cell, j)) for j in range(n))
            action["pairs"] = None if fresh else [k]
        return action
    return {"action": "done"}


# --- the evidence ----------------------------------------------------------------------------------------------------

# --- archive use (P5-9 AM1.4; the classload record of P5-15 AM5.1) ---------------------------------------------------

CLASSLOAD_LABEL = re.compile(r"^p5-9-cal-2-classload-(plain|cds|aot)-t(\d+)$")


def classload_rows(run, services):
    """{service: {mapped, total, archived, ratio, tags, errors}} from one classload run's run.json, or a problem
    string per service whose record is missing or incomplete."""
    rows, problems = {}, []
    records = run.get("jvm_records") or {}
    for svc in services:
        rec = (records.get(svc) or {}).get("classload")
        summary = (rec or {}).get("summary")
        if not rec or not isinstance(summary, dict) or not rec.get("tags"):
            problems.append(f"{svc}: no classload record with tags and a summary")
            continue
        app = summary.get("app")
        if not isinstance(app, dict) or not (rec.get("index") or {}).get("sha256"):
            problems.append(f"{svc}: the classload record has no application-class counts (no class index)")
            continue
        rows[svc] = {"mapped": bool(summary.get("app_archive_mapped")), "total": app.get("total"),
                     "archived": app.get("archived"), "ratio": app.get("ratio"), "tags": rec["tags"],
                     "index_sha256": rec["index"]["sha256"], "errors": list(summary.get("errors") or []),
                     "archives": [a for a in (summary.get("archives") or []) if isinstance(a, dict)]}
    return rows, problems


# The JDK's own archive in the base image was dumped without --enable-native-access, while the services run with
# --enable-native-access=ALL-UNNAMED, so the JVM lists this mismatch for that archive (it still maps and serves JDK
# classes). The application archives are trained with the run's option (P5-2's train stage), so the same line on one
# of them means the archive was made with other module options than the run uses. The rule is P5-9 AM1.10.
#
# The frozen recorder (java/perf/classload.py _archives) files a warning or error line under the archive opened
# last. A dynamic application archive (cds: /app/cache/app.jsa) is opened right after the JDK default archive it
# sits on, before the JVM checks the module properties, so the JDK default archive's mismatch line is filed under
# the dynamic archive (docs/java-port/phase5/P5-2.md, paragraph "Native access"). On a
# dynamic archive above a static JDK default archive that line is therefore the JDK archive's note; on an
# application archive that is itself the static layer (an AOT cache, a static application CDS archive) it stays the
# Escalate. P5-9 AM2.
NATIVE_ACCESS_MISMATCH = re.compile(r"Mismatched values for property jdk\.module\.enable\.native\.access")
# The texts of the other two lines of the JVM's module-property check block that writes the mismatch (P5-2's cds
# proof logs, lines 29-31: "An error has occurred while processing the shared archive file. ..." before it,
# "Disabling optimized module handling" after it). When the mismatch goes to the JDK default archive, every line with
# one of these texts filed under that dynamic archive goes with it, adjacent or not (P5-9 AM2.3); this only moves
# notes, never an Escalate.
MODULE_CHECK_BLOCK = re.compile(r"An error has occurred while processing the shared archive file|"
                                r"Disabling optimized module handling")


def _static_jdk_default(archives):
    """The static JDK default archive of a service's archives[] (the recorder's order), or None."""
    for archive in archives:
        if archive.get("jdk_default") and archive.get("layer") == "static":
            return archive
    return None


def archive_findings(variant, svc, archives):
    """(escalations, notes) from one service's archives[].unusable: lines on the JDK's default archive are notes
    only; a native-access mismatch on an application archive is an Escalate when that archive is the static layer,
    and the static JDK default archive's note when the application archive is a dynamic layer above it (the
    recorder files the line under the archive opened last, P5-9 AM2, and the two other lines of the same
    module-check block go with it); other lines on an application archive are notes (the archive's use is judged
    by its mapped state and class counts, AM1.4). P5-9 AM1.10, AM2."""
    escalations, notes = [], []
    jdk_static = _static_jdk_default(archives)
    for archive in archives:
        kind = "JDK default archive" if archive.get("jdk_default") else "application archive"
        lines = archive.get("unusable") or []
        jdk_block = (not archive.get("jdk_default") and archive.get("layer") == "dynamic" and jdk_static is not None
                     and any(NATIVE_ACCESS_MISMATCH.search(line) for line in lines))
        for line in lines:
            if jdk_block and (NATIVE_ACCESS_MISMATCH.search(line) or MODULE_CHECK_BLOCK.search(line)):
                notes.append(f"{variant}/{svc}: JDK default archive {jdk_static.get('path')}: {line} (filed "
                             f"under the dynamic archive {archive.get('path')} opened after it, P5-9 AM2)")
            elif not archive.get("jdk_default") and NATIVE_ACCESS_MISMATCH.search(line):
                escalations.append(f"{variant}/{svc}: the application archive {archive.get('path')} was dumped "
                                   f"with other native-access options than the run uses ({line})")
            else:
                notes.append(f"{variant}/{svc}: {kind} {archive.get('path')}: {line}")
    return escalations, notes


def classload_verdict(variant, rows):
    """(problems, escalations) for one variant's rows: the plain image must show no archive in use; an archive
    variant must show its archive mapped and at least one application class from it, for every service. An
    archive's unusable lines: see archive_findings (the JDK default archive's never count against a variant)."""
    problems, escalations = [], []
    for svc, row in sorted(rows.items()):
        escalations += archive_findings(variant, svc, row.get("archives") or [])[0]
        if row["errors"]:
            problems.append(f"{variant}/{svc}: the class-load log has {len(row['errors'])} parse errors "
                            f"(first: {row['errors'][0].get('reason')})")
        if variant == "plain":
            if row["mapped"] or row["archived"]:
                problems.append(f"{variant}/{svc}: the plain image shows an application archive in use "
                                f"(mapped {row['mapped']}, {row['archived']} classes)")
        elif not row["mapped"] or not row["archived"]:
            escalations.append(f"{variant}/{svc}: an archive is not used at run time (mapped {row['mapped']}, "
                               f"{row['archived']} application classes from the archive)")
    return problems, escalations


def covered(label, published):
    """A manifest label is covered when its attempt is published or recorded; a repetition's line
    (<attempt>-r<k>) is covered by its attempt."""
    if label in published:
        return True
    m = REPETITION_LABEL.match(label)
    return bool(m) and m.group("attempt") in published


class Evidence:
    def __init__(self, evidence, root):
        self.dir, self.root, self.problems = evidence, root, Problems()
        self.design = read_json(evidence / "design.json")
        self.prereg_path = evidence / "prereg.json"
        self.prereg = read_json(self.prereg_path)
        self.prereg_sha = sha256_file(self.prereg_path)
        self.events = read_jsonl(evidence / "window" / "events.jsonl")
        self.invalid_calibration = {}
        self.void_causes = {}
        self.cal_rows = read_jsonl(evidence / "window" / "cal-steps.jsonl")
        self.manifest = read_jsonl(evidence / "window" / "manifest.jsonl")
        self.dirs = {}
        for area in ("calibration", "runs", "superseded"):
            if (evidence / area).is_dir():
                for d in sorted(p for p in (evidence / area).iterdir() if p.is_dir()):
                    self.problems.need(d.name not in self.dirs, f"I2: duplicate published directory {d.name}")
                    self.dirs[d.name] = (area, d)
        self.runs = {label: run for label, (_, directory) in self.dirs.items()
                     if (run := raw_json(directory / "run.json", dict)) is not None}
        self.counted_rows = read_jsonl(evidence / "window" / "counted.jsonl")
        self.interrupted = set()
        for row in self.cal_rows + self.counted_rows:
            if (type(row.get("exit_code")) is int and row["exit_code"] != 0
                    and row.get("result", row.get("status")) in ("failed", "void") and row.get("label")):
                label = row["label"]
                self.interrupted.update([label, label + "-a", label + "-b"])
        records = evidence / "window" / "records"
        self.records = {p.stem: read_json(p) for p in sorted(records.glob("*.json"))} if records.is_dir() else {}
        cal_prereg = evidence / "calibration" / "cal-prereg.json"
        self.cal_prereg = read_json(cal_prereg) if cal_prereg.is_file() else None
        self.cal_prereg_sha = sha256_file(cal_prereg) if cal_prereg.is_file() else None
        own = evidence / "make-prereg.py"
        self.mp = load("p59_make_prereg", own if own.is_file() else HERE / "make-prereg.py")
        self.window = {}

    def check_prereg(self):
        need, p = self.problems.need, self.prereg
        need(p.get("design_sha256") == sha256_file(self.dir / "design.json"), "I1: design_sha256 differs")
        need(isinstance(p.get("git_sha"), str) and re.fullmatch(r"[0-9a-f]{40}", p["git_sha"]) is not None,
             "I1: prereg.json records no git_sha")
        need(isinstance(p.get("git_status_outside_docs"), list), "I1: prereg.json records no git_status_outside_docs")
        need(re.fullmatch(r"[0-9a-f]{64}", str(p.get("fingerprint"))) is not None,
             "I1: prereg.json records no valid fingerprint")
        need(set(p.get("images_sha256") or {}) == {"plain", "cds", "aot", "plainref"},
             "I1: prereg.json must name the four images digests")
        cal = self.cal_prereg or {}
        if self.cal_prereg is not None:
            need(cal.get("fingerprint") == p.get("fingerprint"),
                 "I1: calibration/cal-prereg.json and prereg.json record different fingerprints")
            need(cal.get("git_sha") == p.get("git_sha"),
                 "I1: calibration/cal-prereg.json and prereg.json record different git commits")
        for v, sha in (p.get("images_sha256") or {}).items():
            path = self.dir / "images" / f"{v}.json"
            need(path.is_file() and sha256_file(path) == sha, f"I1: images/{v}.json differs from prereg.json")
        files = {v: read_json(self.dir / "images" / f"{v}.json") for v in ("plain", "cds", "aot", "plainref")
                 if (self.dir / "images" / f"{v}.json").is_file()}
        if need(len(files) == 4, "I4: an images file is missing"):
            try:
                self.problems += [f"I4: {t}" for t in self.mp.i4_problems(files)]
            except SystemExit as exc:
                self.problems.append(f"I4: {exc}")
        for key in ("reductions", "choice"):
            need(p.get(key) == self.design.get(key), f"I1: prereg.json and design.json state different {key}")
        for event, value in (("design", p.get("design_sha256")), ("prereg", self.prereg_sha)):
            found = [e for e in self.events if e.get("event") == event]
            need(len(found) == 1 and found[0].get("value") == value, f"I1: {event} not recorded once")
        counted = [self.runs[l]["start"] for l, (a, _d) in self.dirs.items() if a == "runs" and self.runs.get(l, {}).get("start")]
        if counted:
            need(parse_utc(p["created_utc"]) < parse_utc(min(counted)), "I1: prereg.json written after a counted run")

    def check_run(self, label, run, cell_name, cell):
        need = self.problems.need
        need(run.get("prereg_sha256") == self.prereg_sha, f"I1: {label} prereg SHA-256 differs")
        need(run.get("prereg_cell") == cell_name, f"I1: {label} cell {run.get('prereg_cell')} is not {cell_name}")
        need(run.get("fingerprint") == self.prereg.get("fingerprint"), f"I1: {label} fingerprint differs")
        need(run.get("git_sha") == self.prereg.get("git_sha"), f"I1: {label} git commit differs from prereg.json's")
        need(isinstance(run.get("git_status"), str)
             and git_status_outside_docs(run["git_status"]) == self.prereg.get("git_status_outside_docs"),
             f"I1: {label} git status outside docs/ differs from prereg.json's")
        need(run.get("parameters") == cell.get("parameters"), f"I1: {label} parameters differ from {cell_name}'s")

    def check_reps_images(self, label, cell, by):
        need = self.problems.need
        for letter, reps in by.items():
            ids = cell["variants"][letter]["image_ids"]
            for rep in reps:
                need(rep.get("images") == cell["variants"][letter]["images"],
                     f"I4: {label} repetition {rep.get('repetition')} names another images file")
                need(rep.get("variant_image_ids") == ids, f"I4: {label} repetition {rep.get('repetition')} image ids differ "
                                                  f"from variant {letter}'s file")

    def segments(self):
        starts = {e["segment"]: parse_utc(e["utc"]) for e in self.events if e.get("event") == "segment_start"}
        ends = {e["segment"]: parse_utc(e["utc"]) for e in self.events if e.get("event") == "segment_end"}
        return {s: (starts[s], ends.get(s)) for s in starts}

    def background_load(self):
        """{segment: statement} of window/window.json (run.sh background-load writes it), or {}."""
        path = self.dir / "window" / "window.json"
        doc = read_json(path) if path.is_file() else {}
        found = doc.get("background_load") if isinstance(doc, dict) else None
        return {name: value for name, value in found.items() if isinstance(value, str) and value.strip()
                } if isinstance(found, dict) else {}

    def check_window(self, groups):
        """I5 as P5-6's check_window (docs/evidence/2026-12-08-phase5-gc/check.py); returns the voided group names
        and keeps the window's figures in self.window (results["window"])."""
        need = self.problems.need
        segments = self.segments()
        need(bool(segments), "I5: no segment")
        markers = [(parse_utc(e["utc"]), e) for e in self.events if e.get("event") in ("marker", "marker_deleted")]
        background = self.background_load()
        host_yield, quiet_figures = {}, {}
        for name, (start, end) in sorted(segments.items()):
            quiet_rows = read_jsonl(self.dir / "window" / f"quiet-{name}.jsonl")
            quiet_figures[name] = {"samples": len(quiet_rows),
                                   "hits": sum(int(r.get("hits") or 0) for r in quiet_rows)}
            if not need(end is not None, f"I5: segment {name} has no end"):
                continue
            state = [e for m, e in markers if m <= start][-1:] or [None]
            ok = state[0] is not None and state[0]["event"] == "marker" and state[0]["value"].get("wp") == "P5-9"
            need(ok, f"I5: no host marker before segment {name}")
            if ok:
                until = state[0]["value"].get("until")
                need(until is not None and parse_utc(until) >= end, f"I5: marker until ends before segment {name}")
            need(not any(start <= m <= end and e["event"] == "marker_deleted" for m, e in markers),
                 f"I5: marker deleted inside segment {name}")
            checks = read_jsonl(self.dir / "window" / f"hostyield-{name}.jsonl")
            yields = [y for y in checks if parse_utc(y["utc"]) <= start]
            if need(bool(yields), f"I5: no host-yield check before segment {name}"):
                last = yields[-1]
                yielded = all(last.get(k) for k in ("gpu_lock_free", "other_build_lock_free", "other_worker_idle")) \
                    and int(last.get("other_containers") or 0) == 0
                host_yield[name] = {"last_utc": last["utc"], "yielded": bool(yielded)}
                need(yielded or bool(background.get(name)), f"I5: host not yielded at the last check before {name} "
                                                            "and no background-load statement (run.sh background-load)")
                need((start - parse_utc(last["utc"])).total_seconds() <= 330,
                     f"I5: no host-yield check within 5 min 30 s before segment {name}")
            need((self.dir / "window" / f"quiet-{name}.jsonl").is_file(), f"I5: no quiet summary for {name}")
        if markers:
            need(markers[-1][1]["event"] == "marker_deleted", "I5: the marker was not deleted after the window")
        rows = [r for name in segments for r in read_jsonl(self.dir / "window" / f"quiet-{name}.jsonl")]
        quiet = load("p59_quiet", self.root / "java" / "perf" / "quiet.py")
        voided = set(quiet.voided_groups(rows, groups))
        for group in groups:
            lo, hi = parse_utc(group["start"]), parse_utc(group["end"])
            need(any(s <= lo and e is not None and hi <= e for s, e in segments.values()),
                 f"I5: group {group['name']} is not inside one segment")
        fmt = lambda t: None if t is None else t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        self.window = {
            "segments": [{"name": n, "start_utc": fmt(s), "end_utc": fmt(e)} for n, (s, e) in sorted(segments.items())],
            "quiet": quiet_figures, "voided_groups": sorted(voided), "host_yield": host_yield,
            "background_load": {n: (str(background[n]) if background.get(n) else None) for n in sorted(segments)}}
        return voided

    def check_attempts(self):
        need = self.problems.need
        records = self.dir / "window" / "records"
        recorded = {p.stem for p in records.glob("*.json")} if records.is_dir() else set()
        for row in self.manifest:
            if row.get("label", "").startswith(PREFIX):
                need(covered(row["label"], set(self.dirs) | recorded),
                     f"I2: manifest attempt {row['label']} is not published")
        for row in self.cal_rows:
            if row.get("label"):
                need(row["label"] in self.dirs or row["label"] in recorded,
                     f"I2: calibration attempt {row['label']} is not published")
                need(row.get("result") in CAL_STATUS or bool(cal_causes(row)),
                     f"I2: calibration attempt {row['label']} ({row.get('result')}) records no cause")
        cal_labels = {r.get("label") for r in self.cal_rows if r.get("label")}
        for label, (area, d) in sorted(self.dirs.items()):
            need(label in self.runs or label in self.interrupted, f"I3: {area}/{label} has no run.json")
            if (d / "partial").is_dir():
                receipt = raw_json(d / "result.json", dict) or {}
                rows = [r for r in self.counted_rows + self.cal_rows if r.get("label") == receipt.get("ledger_label")]
                need(len(rows) == 1 and label in self.interrupted and receipt.get("kind") == "interrupted-invocation"
                     and receipt.get("label") == label and label in (rows[0]["label"], rows[0]["label"] + "-a",
                                                                     rows[0]["label"] + "-b")
                     and all(receipt.get(key) == rows[0].get(key) for key in ("exit_code", "start_utc", "end_utc")),
                     f"I2: {label} partial publication receipt and ledger differ")
            if area == "superseded" and COUNTED_PREFIX.match(label) and label in self.runs:
                need(self.runs[label].get("prereg_sha256") != self.prereg_sha,
                     f"I2: superseded/{label} belongs to the current preregistration")
            if area == "calibration":
                need(label in cal_labels, f"I2: calibration/{label} has no calibration ledger row")

    def check_calibration(self):
        need = self.problems.need
        for key in [m if not self.design["measurements"][m]["per_service"] else f"{m}.{s}"
                    for m in self.design["calibration"]["reps"]["measurements"]
                    for s in (self.design["services"] if self.design["measurements"][m]["per_service"] else [None])]:
            action = next_reps_action(self.design, self.cal_rows, key)
            if need(action["action"] == "held", f"calibration: {key} did not hold ({action})"):
                need((self.prereg.get("held_reps") or {}).get(key) == action["reps"],
                     f"I1: prereg.json's repetitions for {key} are not the held count")
        need(r17_held(self.cal_rows) == set(R17_COMPARISONS),
             "calibration: the R1-7 steps did not both hold (two consecutive held attempts each)")
        for row in self.cal_rows:
            problem = calibration_interval_problem(row, self.prereg["created_utc"])
            if problem:
                self.problems.append(problem)
                self.invalid_calibration.setdefault(row.get("label"), []).append(problem)
        self.check_r17()
        self.check_classload()
        self.check_cal_provenance()

    def check_cal_provenance(self):
        """Every published calibration attempt ran the code calibration/cal-prereg.json records (fingerprint and git
        commit); the startup timer's attempts also name its SHA-256."""
        need, cal = self.problems.need, self.cal_prereg
        if cal is None:
            for row in self.cal_rows:
                if row.get("result") in CAL_STATUS:
                    self.invalid_calibration[row.get("label")] = ["missing calibration preregistration"]
            return
        ledger = {row.get("label"): row for row in self.cal_rows}
        for label, reason in calibration_identity_problems(self.cal_rows):
            self.problems.append(reason)
            self.invalid_calibration.setdefault(label, []).append(reason)
        for row in self.cal_rows:
            if row.get("result") not in CAL_STATUS:
                continue
            label = row.get("label", "")
            if self.area_of(label) != "calibration":
                reasons = [f"I1: successful calibration {label} lacks its own published directory"]
            else:
                reasons = successful_calibration_problems(row, self.dirs[label][1], self.design, cal, self.cal_prereg_sha)
            if reasons:
                self.problems.extend(reasons)
                self.invalid_calibration.setdefault(label, []).extend(reasons)
        for label, (area, _d) in sorted(self.dirs.items()):
            run = self.runs.get(label)
            if area != "calibration" or run is None or ledger.get(label, {}).get("result") in CAL_STATUS:
                continue
            for key, field in (("fingerprint", "fingerprint"), ("git_sha", "git commit")):
                if label in self.interrupted and key not in run:
                    continue
                reason = f"I1: calibration {label} {field} differs from calibration/cal-prereg.json's"
                if not need(run.get(key) == cal.get(key), reason):
                    self.invalid_calibration.setdefault(label, []).append(reason)
            row = ledger.get(label, {})
            startup = row.get("kind") in ("attempt", "r17")
            success = run.get("verdict") == "passed" or row.get("exit_code") == 0
            if "prereg_sha256" in run or (startup and success):
                if not need(run.get("prereg_sha256") == self.cal_prereg_sha,
                            f"I1: calibration {label} names another calibration preregistration"):
                    self.invalid_calibration.setdefault(label, []).append("missing or mismatched calibration preregistration")

    def check_r17(self):
        """Every R1-7 attempt the ledger records as held, recomputed from its published startup.json and run.json
        against calibration/cal-prereg.json's r17-<v> cell."""
        need = self.problems.need
        if not need(self.cal_prereg is not None, "calibration: calibration/cal-prereg.json is missing"):
            return
        cells = self.cal_prereg.get("cells") or {}
        for row in self.cal_rows:
            if row.get("kind") != "r17":
                continue
            if row.get("result") == "void":
                label = row["label"]
                cell = cells.get(f"r17-{SHORT.get(row.get('comparison'))}")
                directory = self.dirs.get(label)
                reps = []
                if directory:
                    d = directory[1]
                    source = d / "partial" if (d / "partial").is_dir() else d
                    reps = raw_json(source / "startup.json", list) or []
                reasons = r17_causes(self.runs.get(label), reps, cell, row.get("exit_code")) if cell else []
                raw = self.runs.get(label)
                if raw and (raw.get("label") != label or raw.get("prereg_cell") != f"r17-{SHORT.get(row.get('comparison'))}"):
                    reasons.append("raw calibration label or cell differs from invocation")
                recorded = cal_causes(row)
                self.void_causes[label] = reasons + ["quiet window"]
                need(recorded == self.void_causes[label],
                     f"I5: calibration {label} void causes differ from raw failure followed by quiet window")
            if row.get("result") != "held":
                continue
            label, cell = row.get("label"), cells.get(f"r17-{SHORT.get(row.get('comparison'))}")
            area_dir = self.dirs.get(label)
            need(cell is not None and area_dir is not None,
                 f"calibration: r17 {label} has no published directory or cal-prereg cell")

    def check_classload(self):
        """P5-9 AM1.4: the last valid classload run of each variant, recomputed from its run.json."""
        need = self.problems.need
        spec = self.design["calibration"]["classload"]
        self.coverage, self.escalations = {}, []
        for variant in ("plain", "cds", "aot"):
            ledger = [r for r in self.cal_rows if r.get("kind") == "classload" and r.get("variant") == variant]
            used = [r for r in ledger if r.get("result") == "used"]
            if not need(len(used) == 1, f"calibration: classload {variant} has {len(used)} used runs, expected 1"):
                continue
            label = used[0]["label"]
            m = CLASSLOAD_LABEL.match(label)
            need(m is not None and m.group(1) == variant, f"calibration: {label} is not a classload label of {variant}")
            run = self.runs.get(label)
            if not need(run is not None, f"calibration: {label} has no published run.json"):
                continue
            need(str(run.get("images") or "").endswith(f"images/{spec['images'][variant]}.json")
                 or run.get("images_sha256") == sha256_file(self.dir / "images" / f"{spec['images'][variant]}.json"),
                 f"calibration: {label} did not run images/{spec['images'][variant]}.json")
            appended = (run.get("overrides") or {}).get("java_opts_append") or {}
            need(set(appended) == set(spec["services"]), f"calibration: {label} records classload options on "
                                                         f"{sorted(appended)}, not {spec['services']}")
            rows, missing = classload_rows(run, spec["services"])
            self.problems += [f"calibration: {label} {t}" for t in missing]
            problems, escalations = classload_verdict(variant, rows)
            self.problems += [f"calibration: {t}" for t in problems]
            self.escalations += escalations
            self.coverage[variant] = rows
        for text in self.escalations:
            self.problems.append(f"escalate: {text}")

    def run(self):
        self.check_prereg()
        self.check_calibration()
        self.check_attempts()
        statuses, attempts, used, groups = {}, [], {}, []
        layout = []
        planned = set(plan(self.design))
        indexed = set()
        by_slot = {}
        ledger_path = self.dir / "window" / "counted.jsonl"
        self.problems.need(ledger_path.is_file(), "I2: missing window/counted.jsonl")
        calls = {}
        for call in read_jsonl(self.dir / "window/pair-calls.jsonl"):
            self.problems.need(call["label"] not in calls, f"I2: duplicate pair invocation {call['label']}")
            calls[call["label"]] = call
        for row in self.counted_rows:
            cell, k, t, name = row["cell"], row["attempt"], row["try"], row["label"]
            if not self.problems.need((cell, k) in planned and type(t) is int and 1 <= t <= MAX_TRIES,
                                      f"I2: {name} outside counted plan or repeat limit"):
                continue
            expected = label_of(cell, k, t)
            if cell.split(".")[1] in PAIR_MEASUREMENTS:
                expected, wanted = pair_group(expected, k)
            else:
                wanted = [expected]
            if not self.problems.need(name == expected and name not in indexed, f"I2: invalid or duplicate ledger label {name}"):
                continue
            indexed.add(name)
            previous = by_slot.setdefault((cell, k), [])
            self.problems.need(t == len(previous) + 1 and "valid" not in previous,
                               f"I2: {name} skips a try or follows a valid try")
            previous.append(row.get("status"))
            labels = [h for h in wanted if h in self.dirs and self.dirs[h][0] == "runs"]
            indexed.update(labels)
            lo, hi = parse_utc(row["start_utc"]), parse_utc(row["end_utc"])
            self.problems.need(parse_utc(self.prereg["created_utc"]) < lo <= hi, f"I1: {name} invalid counted interval")
            invocation = calls.pop(name, None)
            if "invocation" in row or invocation is not None:
                tool = "java/perf/failover.py" if cell.endswith(".failover") else "java/loadgen/selftest/run"
                argv = invocation.get("argv", []) if invocation else []
                flags = {"--only-pair": str(k), "--label-prefix": label_of(cell, k, t), "--cell": cell}
                matches = all(argv.count(flag) == 1 and argv[argv.index(flag)+1:argv.index(flag)+2] == [value]
                              for flag, value in flags.items())
                self.problems.need(row.get("invocation") == name and invocation is not None
                                   and invocation.get("cell") == cell and invocation.get("only_pair") == k
                                   and argv[:2] == [tool, "pairs"] and matches
                                   and invocation.get("exit_code") == row.get("exit_code")
                                   and parse_utc(invocation["start_utc"]) <= lo <= hi <= parse_utc(invocation["end_utc"]),
                                   f"I2: {name} pair invocation and ledger differ")
            raw = [self.runs.get(h, {}) for h in wanted]
            if len(wanted) == 2 and not labels:
                self.problems.need(invocation is not None and type(row.get("exit_code")) is int and row["exit_code"] != 0,
                                   f"I2: {name} has no started half or failed single-pair invocation")
            complete = all(r.get("start") and r.get("end") for r in raw)
            if complete:
                self.problems.need(min(parse_utc(r["start"]) for r in raw) == lo and
                                   max(parse_utc(r["end"]) for r in raw) == hi,
                                   f"I5: {name} counted ledger and raw time differ")
            else:
                for h, run in zip(wanted, raw):
                    for key in ("start", "end"):
                        if run.get(key):
                            self.problems.need(lo <= parse_utc(run[key]) <= hi, f"I5: {h} {key} outside counted interval")
                self.problems.need(row.get("status") == "failed", f"I5: {name} incomplete raw interval")
            groups.append({"name": name, "start": row["start_utc"], "end": row["end_utc"]})
            layout.append((cell, k, t, name, labels, row))
        for name in calls:
            self.problems.append(f"I2: {name} pair invocation has no counted ledger entry")
        for label, (area, _directory) in self.dirs.items():
            if area == "runs":
                self.problems.need(label in indexed, f"I2: runs/{label} has no matching counted ledger entry")
        cal_groups = []
        for row in self.cal_rows:
            if row.get("kind") not in CAL_KIND or not row.get("label"):
                continue
            if self.problems.need(bool(row.get("start_utc")) and bool(row.get("end_utc")),
                                  f"I5: calibration {row['label']} records no start and end"):
                run = self.runs.get(row["label"])
                if run is not None and row["label"] in self.interrupted and not run.get("end"):
                    if run.get("start"):
                        self.problems.need(parse_utc(row["start_utc"]) <= parse_utc(run["start"]) <= parse_utc(row["end_utc"]),
                                           f"I5: calibration {row['label']} raw start outside ledger interval")
                elif run is not None and row.get("result") not in CAL_STATUS:
                    if not self.problems.need(bool(run.get("start") and run.get("end")) and
                         parse_utc(row["start_utc"]) <= parse_utc(run["start"]) <= parse_utc(run["end"])
                         <= parse_utc(row["end_utc"]), f"I5: calibration {row['label']} raw time outside ledger interval"):
                        self.invalid_calibration.setdefault(row["label"], []).append("raw time outside ledger interval")
                cal_groups.append({"name": row["label"], "start": row["start_utc"], "end": row["end_utc"]})
        voided = self.check_window(groups + cal_groups)
        timed = {g["name"] for g in cal_groups}
        for row in self.cal_rows:
            if row.get("label") in timed:
                problem = cal_quiet_problem(row, row["label"] in voided)
                if problem:
                    self.problems.append(problem)
        for cell_name, k, t, name, labels, row in sorted(layout):
            cell = (self.prereg.get("cells") or {}).get(cell_name)
            if not self.problems.need(cell is not None, f"I1: {cell_name} is not preregistered"):
                continue
            before_provenance = len(self.problems)
            for label in labels:
                run = self.runs.get(label, {})
                if label not in self.interrupted or run.get("verdict") == "passed":
                    self.check_run(label, run, cell_name, cell)
                else:
                    # Partial writers may not have recorded provenance yet. Check every field present.
                    for key, expected in (("label", label), ("prereg_sha256", self.prereg_sha),
                                          ("prereg_cell", cell_name), ("fingerprint", self.prereg.get("fingerprint")),
                                          ("git_sha", self.prereg.get("git_sha")), ("parameters", cell.get("parameters"))):
                        self.problems.need(key not in run or run[key] == expected, f"I1: {label} partial {key} differs")
            if cell_name.split(".")[1] in PAIR_MEASUREMENTS:
                directories = {h: self.dirs[h][1] for h in labels}
                status, causes, data = pair_evidence(cell_name, k, directories, self.runs, cell,
                                                     self.design["measurements"]["memory"]["services"])
            elif name not in self.runs or not labels:
                status, causes, data = "failed", ["no published run"], {}
            else:
                status, causes, data = startup_attempt(self.dirs[name][1], self.runs[name], cell)
                self.check_reps_images(name, cell, data)
            if status == "valid" and len(self.problems) > before_provenance:
                status, causes = "failed", causes + list(self.problems[before_provenance:])
            if name in voided:
                status, causes = ("void" if status == "valid" else status), causes + ["quiet window"]
            code = row.get("exit_code")
            self.problems.need(type(code) is int, f"I2: {name} missing counted exit code")
            if code and cell_name.split(".")[1] not in PAIR_MEASUREMENTS:
                status = "failed"
            if status != "valid" and code:
                causes.append(f"exit {code}")
            matches = self.problems.need(row.get("status") == status,
                                         f"I2: {name} ledger {row.get('status')} but evidence {status}")
            if not matches and status == "valid":
                status, causes = "failed", causes + ["successful raw evidence conflicts with counted ledger"]
            elif not matches and row.get("status") == "valid":
                self.problems.extend(reason for reason in causes if reason not in self.problems)
            causes = list(dict.fromkeys(causes + list(row.get("causes") or [])))
            if name in self.records:
                record = self.records[name]
                causes.append(record.get("cause") or "no directory")
                if record.get("last_line"):
                    causes.append(f"last line: {record['last_line']}")
            statuses.setdefault((cell_name, k), []).append(status)
            first = status == "valid" and (cell_name, k) not in used
            if first:
                used[(cell_name, k)] = data
            attempts.append({"label": name, "kind": "counted", "cell": cell_name, "attempt": k, "pair": k, "try": t,
                             "status": status, "causes": causes, "used": first,
                             "area": "runs" if labels else (self.area_of(name) or "records")})
        action = next_counted_action(self.design, statuses)
        self.problems.need(action["action"] == "done", f"counted runs incomplete or escalated: {action}")
        images = load_image_files(self.dir)
        sizes_doc = load_image_sizes(self.dir)
        self.problems.extend(image_size_problems(images, sizes_doc))
        return {"attempts": self.other_attempts(attempts), "used": used, "action": action,
                "coverage": getattr(self, "coverage", {}),
                "p52": p52_coverage(self.root), "dirs": {label: d for label, (_area, d) in self.dirs.items()},
                "images": images, "image_sizes": sizes_doc, "window_apps": window_app_sha256(images),
                "p52_apps": p52_app_sha256(self.root), "provenance": self.provenance(), "window": self.window}

    def area_of(self, label):
        if label in self.dirs:
            return self.dirs[label][0]
        return "records" if label in self.records else None

    def other_attempts(self, counted):
        """Every attempt (results["attempts"]): the calibration ledger's rows (R1-7, repetitions, classload) in
        ledger order, the counted attempts, every superseded directory, a runs/ directory without run.json, and every
        record of window/records/ that no ledger row names. A status other than valid always carries a cause."""
        out, named = [], set()
        reps_keys = {r.get("measurement") for r in self.cal_rows if r.get("kind") == "attempt"
                     and isinstance(r.get("measurement"), str)
                     and r["measurement"].split(".")[0] in self.design["measurements"]}
        selections = [r17_used(self.cal_rows, comp) for comp in R17_COMPARISONS]
        selections.extend(reps_used(self.design, self.cal_rows, key) for key in reps_keys)
        used = {label for selected in selections if not any(l in self.invalid_calibration for l in selected)
                for label in selected}
        for row in self.cal_rows:
            kind = CAL_KIND.get(row.get("kind"))
            if kind is None or not row.get("label"):
                continue
            label, result = row["label"], row.get("result")
            status = CAL_STATUS.get(result, result)
            causes = self.void_causes.get(label, cal_causes(row))
            if status != "valid" and not causes:
                causes = [f"ledger result {result}, no cause recorded"]
            cell = (f"r17-{SHORT.get(row.get('comparison'))}" if kind == "cal-r17" else
                    f"reps.{row.get('measurement')}.r{row.get('reps')}" if kind == "cal-reps" else
                    f"classload.{row.get('variant')}")
            used_row = (label in used) if kind != "classload" else result == "used"
            if label in self.invalid_calibration:
                status, causes, used_row = "failed", causes + self.invalid_calibration[label], False
            out.append({"label": label, "kind": kind, "cell": cell, "attempt": None, "pair": None,
                        "try": row.get("try") if kind == "cal-reps" else _try_of(label), "status": status,
                        "causes": causes, "used": bool(used_row), "area": self.area_of(label)})
            named.add(label)
        out += counted
        named.update(a["label"] for a in counted)
        # a pair attempt's label is its group (<prefix>p<k>); its halves' directories are <group>-a and <group>-b
        named.update(f"{a['label']}-{half}" for a in counted for half in ("a", "b")
                     if a["cell"].split(".")[1] in PAIR_MEASUREMENTS and f"{a['label']}-{half}" in self.dirs)
        for label, (area, _d) in sorted(self.dirs.items()):
            if label in named:
                continue
            run = self.runs.get(label)
            if area == "superseded":
                if run is None:
                    causes = ["superseded directory without run.json"]
                elif COUNTED_PREFIX.match(label) and run.get("prereg_sha256") == self.prereg_sha:
                    out.append({"label": label, "kind": "record", "cell": run.get("prereg_cell"),
                                "attempt": None, "pair": None, "try": _try_of(label), "status": "record",
                                "causes": ["current preregistration in superseded/"], "used": False, "area": area})
                    continue
                elif COUNTED_PREFIX.match(label):
                    causes = [f"prereg_sha256 {run.get('prereg_sha256')} is not this prereg.json's {self.prereg_sha}"]
                else:
                    causes = ["not a calibration or counted attempt of this window"]
                out.append({"label": label, "kind": "superseded", "cell": run.get("prereg_cell") if run else None,
                            "attempt": None, "pair": None, "try": _try_of(label), "status": "superseded",
                            "causes": causes, "used": False, "area": "superseded"})
            elif run is None:
                out.append({"label": label, "kind": "counted" if area == "runs" else "record", "cell": None,
                            "attempt": None, "pair": None, "try": _try_of(label), "status": "failed",
                            "causes": [f"{area}/{label} has no run.json"], "used": False, "area": area})
            else:
                # a problem already (not a counted label, or a calibration directory without a ledger row)
                out.append({"label": label, "kind": "record", "cell": run.get("prereg_cell"), "attempt": None,
                            "pair": None, "try": _try_of(label), "status": "record",
                            "causes": [f"{area}/{label} is no attempt of the calibration ledger or the counted plan"],
                            "used": False, "area": area})
            named.add(label)
        for label, record in sorted(self.records.items()):
            if label in named:
                continue
            record = record if isinstance(record, dict) else {}
            causes = [str(record.get("cause") or "recorded without a cause")]
            if record.get("last_line"):
                causes.append(f"last line: {record['last_line']}")
            out.append({"label": label, "kind": "record", "cell": None, "attempt": None, "pair": None,
                        "try": _try_of(label), "status": "record", "causes": causes, "used": False,
                        "area": "records"})
        for a in out:
            a["category"] = CATEGORY.get(a["status"], "other")
        return out

    def provenance(self):
        """What check.py verified the attempts against (results["provenance"])."""
        p, cal = self.prereg, self.cal_prereg or {}
        return {"fingerprint": p.get("fingerprint"), "prereg_sha256": self.prereg_sha,
                "design_sha256": p.get("design_sha256"), "git_sha": p.get("git_sha"),
                "git_status": p.get("git_status_outside_docs"),
                "git_status_outside_docs": p.get("git_status_outside_docs"),
                "images_sha256": p.get("images_sha256"), "cal_prereg_sha256": self.cal_prereg_sha,
                "cal_prereg_fingerprint": cal.get("fingerprint"), "cal_prereg_git_sha": cal.get("git_sha")}


def _try_of(label):
    """The try number a label carries (-t<n>), or None."""
    found = TRY_OF.search(str(label))
    return int(found.group(1)) if found else None


def load_image_files(evidence):
    files = {}
    for variant in ("plain", "cds", "aot", "plainref"):
        path = pathlib.Path(evidence) / "images" / f"{variant}.json"
        if path.is_file():
            files[variant] = read_json(path)
    return files


def service_record(records, service):
    """The Java record of a measured service. gateway-a is the stream-gateway image."""
    image = IMAGE_SERVICE.get(service, service)
    found = [r for r in records or [] if r.get("service") == image and r.get("side") == "java"]
    return found[0] if found else None


def window_app_sha256(files):
    """{variant: {service: app_sha256}} of this window. Plain's digest is the plainref copy."""
    source = {"plain": (files or {}).get("plainref") or [], "cds": (files or {}).get("cds") or [],
              "aot": (files or {}).get("aot") or []}
    out = {}
    for variant, records in source.items():
        out[variant] = {}
        for svc in ("control-api", "dispatcher", "gateway-a"):
            out[variant][svc] = (service_record(records, svc) or {}).get("app_sha256")
    return out


def p52_app_sha256(root):
    """{variant: {service: app_sha256}} from P5-2's images records, or {} when that evidence is not in the tree."""
    found = sorted(pathlib.Path(root).glob("docs/evidence/*-phase5-image-variants/archive-coverage.json"))
    if not found:
        return {}
    base = found[-1].parent / "images"
    out = {}
    for variant in ("plain", "cds", "aot"):
        path = base / variant / "images.json"
        records = read_json(path) if path.is_file() else []
        out[variant] = {svc: (service_record(records, svc) or {}).get("app_sha256")
                        for svc in ("control-api", "dispatcher", "gateway-a")}
    return out


# --- tables ----------------------------------------------------------------------------------------------------------

MIB = 1048576
FAILOVER_STATS = ("reconnect_ms.p50", "reconnect_ms.max", "ack_ms.p50", "ack_ms.max", "devices")


def noise_verdict(diff, noise):
    """AM1.8: beyond only when the difference is strictly greater than the A/A noise; otherwise within."""
    if diff is None or noise is None or abs(diff) <= noise:
        return "within"
    return "beyond"


def shown(value):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    return value


def half_side(run):
    letter = run.get("variant")
    if letter in ("A", "B"):
        return letter
    label = str(run.get("label") or "")
    if label.endswith("-a"):
        return "A"
    if label.endswith("-b"):
        return "B"
    return None


def half_pair(run):
    if type(run.get("pair")) is int:
        return run["pair"]
    found = re.search(r"-p(\d+)-[ab]$", str(run.get("label") or ""))
    return int(found.group(1)) if found else None


def device_count(failover):
    """Affected devices when that list is present, else reconnect_ms.count."""
    affected = failover.get("affected")
    if isinstance(affected, list):
        return len(affected)
    count = (failover.get("reconnect_ms") or {}).get("count")
    return count if type(count) is int else None


def failover_value(run, stat):
    """One half's statistic, or None when failover.complete is not true (a failed try, not a figure)."""
    fo = run.get("failover") if isinstance(run.get("failover"), dict) else {}
    if fo.get("complete") is not True:
        return None
    if stat == "devices":
        return device_count(fo)
    return get(fo, stat)


def _pair_map(halves, value_of):
    out = {}
    for run in halves or []:
        if not isinstance(run, dict):
            continue
        side, pair = half_side(run), half_pair(run)
        if side is None or pair is None:
            continue
        out.setdefault(pair, {})[side] = value_of(run)
    return out


def _side_median(pairs, letter):
    return median(p.get(letter) for p in pairs.values())


def _noise(pairs):
    diffs = [abs(p["B"] - p["A"]) for p in pairs.values() if p.get("A") is not None and p.get("B") is not None]
    return max(diffs) if diffs else None


def compared_rows(design, used):
    rows = []
    for name, m in design["measurements"].items():
        if m.get("draft") or not m["compared"] or name in ("failover", "memory"):
            continue
        for svc in (design["services"] if m["per_service"] else [None]):
            suffix = f".{name}" + (f".{svc}" if svc else "")
            for stat in m["statistics"]:
                def side_figure(comp, letter, figure=median):
                    return [figure([get(r, stat) for r in by[letter]])
                            for (c, _k), by in sorted(used.items()) if c == f"{comp}{suffix}"]
                aa = list(zip(side_figure("aa", "A"), side_figure("aa", "B")))
                noise = max((abs(b - a) for a, b in aa if a is not None and b is not None), default=None)
                for comp in ("plain-vs-cds", "plain-vs-aot"):
                    a, b = median(side_figure(comp, "A")), median(side_figure(comp, "B"))
                    diff = None if a is None or b is None else b - a
                    verdict = noise_verdict(diff, noise)
                    # p90 (contract Scope 2): per used attempt and side the nearest-rank p90 of its repetitions, per
                    # cell the median of those p90s; reported beside the medians, never judged (AM1.8 judges medians)
                    rows.append({"measurement": name, "service": svc or "stack", "statistic": stat,
                                 "comparison": comp, "plain": rnd(a), "variant": rnd(b), "diff": rnd(diff),
                                 "noise": rnd(noise), "verdict": verdict,
                                 "plain_p90": rnd(median(side_figure(comp, "A", p90))),
                                 "variant_p90": rnd(median(side_figure(comp, "B", p90)))})
    return rows


def recommendation(design, compared, sizes):
    """design["choice"] applied to the compared rows and the image sizes: {recommended, why, noise_sum_ms, variants:
    {variant: {faster, slower, saved_ms, image_bytes, qualifies}}}. recommended is None while a row is missing."""
    ready_rows = [r for r in compared if (r["measurement"], r["statistic"]) == ("readyz", "started_at_to_ready_ms")]
    variants, noise = {}, {r["service"]: r["noise"] for r in ready_rows}
    complete = set(noise) == set(design["services"]) and None not in noise.values()
    for comp in ("plain-vs-cds", "plain-vs-aot"):
        variant = design["comparisons"][comp]["B"]
        ready = [r for r in ready_rows if r["comparison"] == comp]
        judged = ready + [r for r in compared if r["measurement"] == "first-command" and r["comparison"] == comp]
        complete = complete and bool(judged[len(ready):]) and all(r["diff"] is not None for r in judged)
        beyond = [r for r in judged if r["verdict"] == "beyond" and r["diff"] is not None]
        faster = sorted(r["service"] for r in beyond if r["measurement"] == "readyz" and r["diff"] < 0)
        slower = sorted({f"{r['measurement']}/{r['service']}" for r in beyond if r["diff"] > 0})
        images = [r["image_bytes"] for r in sizes if r["variant"] == variant]
        variants[variant] = {"faster": faster, "slower": slower,
                             "saved_ms": rnd(sum(-r["diff"] for r in ready if r["diff"] is not None)),
                             "image_bytes": None if not images or None in images else sum(images),
                             "qualifies": len(faster) >= 2 and not slower}
    out = {"variants": variants, "noise_sum_ms": rnd(sum(noise.values())) if complete else None}
    if not complete:
        return {**out, "recommended": None, "why": "a start-to-/readyz or first-command row is missing"}
    names = [v for v, row in variants.items() if row["qualifies"]]
    if not names:
        return {**out, "recommended": "plain", "why": "no archive variant qualifies"}
    if len(names) == 1:
        return {**out, "recommended": names[0], "why": "the only variant that qualifies"}
    a, b = names
    gap = variants[a]["saved_ms"] - variants[b]["saved_ms"]
    if abs(gap) > out["noise_sum_ms"]:
        return {**out, "recommended": a if gap > 0 else b, "why": "both qualify; the larger saving"}
    if None in (variants[a]["image_bytes"], variants[b]["image_bytes"]):
        return {**out, "recommended": None, "why": "both qualify with equal savings and an image size is missing"}
    smaller = min(names, key=lambda v: variants[v]["image_bytes"])
    return {**out, "recommended": smaller, "why": "both qualify; the savings differ by no more than the noise, and its "
                                                  "images are smaller"}


def logging_effects(rows):
    """P5-9 AM1.7: per service and comparison whose first-log-line difference is beyond the A/A noise while its
    start-to-/readyz difference is within, the label "logging effect" (the doc reports both rows)."""
    out = []
    by = {(r["measurement"], r["service"], r["comparison"], r["statistic"]): r for r in rows}
    for (name, svc, comp, stat), row in sorted(by.items()):
        if name != "readyz" or stat != "first_log_line_ms" or row["verdict"] != "beyond":
            continue
        ready = by.get((name, svc, comp, "started_at_to_ready_ms"))
        if ready is not None and ready["verdict"] == "within":
            out.append({"service": svc, "comparison": comp, "label": "logging effect",
                        "first_log_line_diff": row["diff"], "ready_diff": ready["diff"]})
    return out


def _halves(used, cell):
    found = []
    for (name, _k), data in sorted(used.items()):
        if name == cell and isinstance(data, list):
            found.extend(data)
    return found


def failover_rows(design, used):
    """Per comparison and side, the median over the pairs. A half with failover.complete other than true contributes
    nothing (it is a failed try, not a figure). No row when the design does not measure it."""
    if "failover" not in design["measurements"]:
        return []
    rows = []
    for stat in FAILOVER_STATS:
        aa = _pair_map(_halves(used, "aa.failover"), lambda run, stat=stat: failover_value(run, stat))
        noise = _noise(aa)
        for comp in ("aa", "plain-vs-cds", "plain-vs-aot"):
            pairs = aa if comp == "aa" else _pair_map(_halves(used, f"{comp}.failover"),
                                                      lambda run, stat=stat: failover_value(run, stat))
            a, b = _side_median(pairs, "A"), _side_median(pairs, "B")
            diff = None if a is None or b is None else b - a
            verdict = noise_verdict(diff, noise)
            names = design["comparisons"][comp]
            for letter, value in (("A", a), ("B", b)):
                rows.append({"comparison": comp, "side": letter, "variant": names[letter], "statistic": stat,
                             "median": rnd(value), "noise": rnd(noise), "verdict": verdict})
    return rows


def silent_rows(design, used):
    """One row per repetition. No median and no verdict (P5-9 AM1.2). No row when the design does not measure it."""
    if "silent-pg" not in design["measurements"]:
        return []
    rows = []
    for svc in design["services"]:
        for comp in ("plain-vs-cds", "plain-vs-aot", "aa"):
            cell = f"{comp}.silent-pg.{svc}"
            names = design["comparisons"][comp]
            for (_name, _k), by in sorted(used.items()):
                if _name != cell or not isinstance(by, dict):
                    continue
                for letter in ("A", "B"):
                    for rep in by.get(letter) or []:
                        silent = rep.get("silent_pg") if isinstance(rep.get("silent_pg"), dict) else {}
                        rows.append({"comparison": comp, "service": svc, "side": letter, "variant": names[letter],
                                     "repetition": rep.get("repetition"), "exited": silent.get("exited"),
                                     "start_to_exit_ms": silent.get("start_to_exit_ms"),
                                     "readyz_at_timeout": silent.get("readyz_at_timeout")})
    return rows


def image_bytes(record):
    value = (record or {}).get("size_bytes")
    return None if isinstance(value, bool) or not isinstance(value, int) else value


def archive_bytes(record):
    archive = (record or {}).get("archive")
    if not isinstance(archive, dict):
        return None
    value = archive.get("bytes")
    return None if isinstance(value, bool) or not isinstance(value, int) else value


# --- image sizes (P5-9 AM1.12) ----------------------------------------------------------------------------------------
SIZE_SETS = ("plain", "cds", "aot")


def load_image_sizes(evidence):
    """window/image-sizes.json, or None when the window has none."""
    path = pathlib.Path(evidence) / "window" / "image-sizes.json"
    return read_json(path) if path.is_file() else None


def byte_count(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def recorded_sizes(doc):
    """{image id: size_bytes} of window/image-sizes.json (the first byte count recorded for each id)."""
    sizes = {}
    entries = doc.get("images") if isinstance(doc, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, dict) and byte_count(entry.get("size_bytes")) is not None:
            sizes.setdefault(entry.get("image_id"), entry["size_bytes"])
    return sizes


def image_size_problems(files, doc):
    """P5-9 AM1.12: every image id of the plain, cds and aot images files has a recorded size; the file names no
    other image id; a variant record's size_bytes equals the recorded size of the same image id."""
    where = "AM1.12: window/image-sizes.json"
    if doc is None:
        return [f"{where} is missing"]
    entries = doc.get("images") if isinstance(doc, dict) else None
    if not isinstance(entries, list) or not entries:
        return [f"{where} lists no images"]
    problems = []
    if not isinstance(doc.get("docker_version"), str) or not doc["docker_version"]:
        problems.append(f"{where} records no docker version")
    named, labels = {}, set()
    for name in SIZE_SETS:
        for rec in (files or {}).get(name) or []:
            named.setdefault(rec.get("image_id"), []).append(f"{name}/{rec.get('service')}/{rec.get('side')}")
            labels.add((name, rec.get("service"), rec.get("side"), rec.get("image_id")))
    sizes = {}
    for entry in entries:
        entry = entry if isinstance(entry, dict) else {}
        image_id, size = entry.get("image_id"), byte_count(entry.get("size_bytes"))
        if size is None:
            problems.append(f"{where}: {image_id} has no size in bytes ({entry.get('size_bytes')!r})")
            continue
        if image_id in sizes and sizes[image_id] != size:
            problems.append(f"{where} records {image_id} with two sizes ({sizes[image_id]}, {size})")
        sizes.setdefault(image_id, size)
        if image_id not in named:
            problems.append(f"{where} names {image_id}, which none of the plain, cds and aot images files names")
        elif (entry.get("set"), entry.get("service"), entry.get("side"), image_id) not in labels:
            problems.append(f"{where}: {entry.get('set')}/{entry.get('service')}/{entry.get('side')} is not the "
                            f"images file's record of {image_id}")
    for image_id, records in named.items():
        if image_id not in sizes:
            problems.append(f"{where} has no size for {image_id} ({', '.join(records)})")
    for name in SIZE_SETS:
        for rec in (files or {}).get(name) or []:
            own, recorded = image_bytes(rec), sizes.get(rec.get("image_id"))
            if own is not None and recorded is not None and own != recorded:
                problems.append(f"{where}: the {name} record of {rec.get('service')}/{rec.get('side')} has "
                                f"size_bytes {own}, the recorded size of {rec.get('image_id')} is {recorded}")
    return problems


def size_rows(files, sizes_doc):
    """Per service and variant, the image's size from window/image-sizes.json (by the record's image id) and the
    images file's archive.bytes. Plain's archive is none. The image difference is omitted when either size is
    absent; the archive difference is the variant's bytes when plain records no archive."""
    files, sizes = files or {}, recorded_sizes(sizes_doc)
    rows = []
    for svc in ("control-api", "dispatcher", "gateway-a"):
        plain = service_record(files.get("plain") or [], svc)
        plain_image, plain_archive = sizes.get((plain or {}).get("image_id")), archive_bytes(plain)
        for variant in ("plain", "cds", "aot"):
            rec = service_record(files.get(variant) or [], svc)
            image, archive = sizes.get((rec or {}).get("image_id")), archive_bytes(rec)
            if variant == "plain":
                image_diff = archive_diff = None
            else:
                image_diff = None if image is None or plain_image is None else image - plain_image
                if archive is None:
                    archive_diff = None
                elif plain_archive is None:
                    archive_diff = archive
                else:
                    archive_diff = archive - plain_archive
            rows.append({"service": svc, "variant": variant, "image_bytes": image, "archive_bytes": archive,
                         "image_diff": image_diff, "archive_diff": archive_diff})
    return rows


def cgroup_samples(directory):
    """Cgroup sampler rows ({mono_ns, service, memory_current}) from a run directory, or [] when the file is absent."""
    directory = pathlib.Path(directory) if directory else None
    if directory is None:
        return []
    path = directory / "samplers" / "cgroup.csv.gz"
    if not path.is_file():
        path = directory / "samplers" / "cgroup.csv"
    if not path.is_file():
        return []
    raw = path.read_bytes()
    try:
        text = gzip.decompress(raw).decode() if raw[:2] == b"\x1f\x8b" else raw.decode()
    except (OSError, EOFError, UnicodeDecodeError):
        return []
    rows = []
    for row in csv.DictReader(io.StringIO(text)):
        try:
            rows.append({"mono_ns": int(row["mono_ns"]), "service": row["service"],
                         "memory_current": int(row["memory_current"])})
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def memory_mean_mib(samples, service, from_ns, until_ns):
    """Mean memory.current (MiB) of one service inside the pre-idle window [from_ns, until_ns], inclusive.

    A sample outside that window does not count. None when the window is missing or holds no sample of the service.
    """
    if type(from_ns) is not int or type(until_ns) is not int or from_ns > until_ns:
        return None
    values = [s["memory_current"] for s in samples or []
              if s.get("service") == service and type(s.get("mono_ns")) is int and type(s.get("memory_current")) is int
              and from_ns <= s["mono_ns"] <= until_ns]
    return None if not values else statistics.mean(values) / MIB


def memory_rows(design, used, samples_of):
    """AM1.6: per service, comparison and side, the median of the pairs' pre-idle means, the A/A noise and the
    verdict."""
    services = design["measurements"]["memory"]["services"]
    rows = []
    for svc in services:
        def value_of(run, svc=svc):
            window = run.get("pre_idle") if isinstance(run.get("pre_idle"), dict) else {}
            return memory_mean_mib(samples_of(run), svc, window.get("from_ns"), window.get("until_ns"))

        aa = _pair_map(_halves(used, "aa.memory"), value_of)
        def complete(pairs):
            return set(pairs) == set(range(design["measurements"]["memory"]["pairs"])) and all(
                p.get("A") is not None and p.get("B") is not None for p in pairs.values())

        noise = _noise(aa) if complete(aa) else None
        for comp in ("aa", "plain-vs-cds", "plain-vs-aot"):
            pairs = aa if comp == "aa" else _pair_map(_halves(used, f"{comp}.memory"), value_of)
            a, b = _side_median(pairs, "A"), _side_median(pairs, "B")
            if not complete(pairs):
                a = b = None
            diff = None if a is None or b is None else b - a
            verdict = noise_verdict(diff, noise) if diff is not None and noise is not None else "unavailable"
            names = design["comparisons"][comp]
            for letter, value in (("A", a), ("B", b)):
                rows.append({"comparison": comp, "service": svc, "side": letter, "variant": names[letter],
                             "median": rnd(value), "noise": rnd(noise), "verdict": verdict})
    return rows


IMAGE_SERVICE = {"control-api": "control-api", "dispatcher": "dispatcher", "gateway-a": "stream-gateway"}


P52_FAMILY = {"none": "plain", "cds": "cds", "aot": "aot"}


def p52_coverage(root):
    """{(image service, cache): {ratio, index_sha256}} from P5-2's archive-coverage.json (the newest phase-5
    image-variants evidence), or {} when it is not in the tree. P5-2 lists one row per container and family; the
    row taken is the family of that cache (plain for none, not java21, java25 or opts, which also have no cache) and,
    for the gateway image, the gateway-a container (the service this window measures)."""
    found = sorted(pathlib.Path(root).glob("docs/evidence/*-phase5-image-variants/archive-coverage.json"))
    if not found:
        return {}
    doc = read_json(found[-1])
    rows = doc.get("rows", doc) if isinstance(doc, dict) else doc
    out = {}
    for row in rows if isinstance(rows, list) else []:
        cache = row.get("cache")
        if "family" in row and row.get("family") != P52_FAMILY.get(cache):
            continue
        if row.get("service") == "stream-gateway" and row.get("container", "gateway-a") != "gateway-a":
            continue
        out.setdefault((row.get("service"), cache),
                       {"ratio": row.get("ratio"), "index_sha256": row.get("index_sha256")})
    return out


def sha_cell(value):
    return value if isinstance(value, str) and value else "-"


def share_text(row):
    """P5-2's share. When the class indexes differ, the cell says the share is another build's."""
    ratio = row["p52_ratio"]
    if row["same_app"] == "no" and ratio not in (None, "-", ""):
        return f"{ratio} (another build)"
    return "-" if ratio is None else ratio


def coverage_rows(result):
    rows = []
    window = result.get("window_apps") or {}
    apps = result.get("p52_apps") or {}
    for variant, by_service in sorted((result.get("coverage") or {}).items()):
        cache = "none" if variant == "plain" else variant
        for svc, row in sorted(by_service.items()):
            ref = (result.get("p52") or {}).get((IMAGE_SERVICE[svc], cache)) or {}
            same = "unknown" if not ref else ("yes" if ref.get("index_sha256") == row["index_sha256"] else "no")
            rows.append({"variant": variant, "service": svc, "mapped": "yes" if row["mapped"] else "no",
                         "archived": row["archived"], "total": row["total"], "ratio": row["ratio"],
                         "app_sha256": sha_cell((window.get(variant) or {}).get(svc)),
                         "p52_app_sha256": sha_cell((apps.get(variant) or {}).get(svc)),
                         "p52_ratio": ref.get("ratio", "-"), "same_app": same})
    return rows


def archive_notes(result):
    """The unusable lines that are notes only (archive_findings), per variant and service."""
    notes = []
    for variant, by_service in sorted((result.get("coverage") or {}).items()):
        for svc, row in sorted(by_service.items()):
            notes += archive_findings(variant, svc, row.get("archives") or [])[1]
    return notes


def measured_samples(run):
    return run["memory_samples"]


def render(design, result):
    lines = ["### Startup (median of the attempts' medians, ms; p90: median of the attempts' p90s, not judged)", "",
             "| measurement | service | statistic | comparison | plain | variant | variant - plain | A/A noise | verdict "
             "| plain p90 | variant p90 |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    compared = compared_rows(design, result["used"])
    for r in compared:
        lines.append(f"| {r['measurement']} | {r['service']} | {r['statistic']} | {r['comparison']} | {r['plain']} | "
                     f"{r['variant']} | {r['diff']} | {r['noise']} | {r['verdict']} | {shown(r['plain_p90'])} | "
                     f"{shown(r['variant_p90'])} |")
    effects = logging_effects(compared)
    if effects:
        lines += ["", "Logging effect (P5-9 AM1.7: the first-log-line difference is beyond the A/A noise, the "
                      "start-to-/readyz difference within):", ""]
        lines += [f"- {e['service']} {e['comparison']}: first log line {e['first_log_line_diff']} ms, /readyz "
                  f"{e['ready_diff']} ms" for e in effects]
    if design.get("choice"):
        sizes = size_rows(result.get("images"), result.get("image_sizes"))
        choice = recommendation(design, compared, sizes)
        lines += ["", "### Recommended image (the design's choice rule)", "",
                  "| variant | services with a shorter start to /readyz | rows that are longer | saving over the three "
                  "services (ms) | three images (bytes) | qualifies |", "|---|---|---|---|---|---|"]
        for variant, row in choice["variants"].items():
            lines.append(f"| {variant} | {', '.join(row['faster']) or '-'} | {', '.join(row['slower']) or '-'} | "
                         f"{shown(row['saved_ms'])} | {shown(row['image_bytes'])} | {shown(row['qualifies'])} |")
        lines += ["", f"Recommended: {shown(choice['recommended'])} ({choice['why']}). Sum of the three noise ranges: "
                      f"{shown(choice['noise_sum_ms'])} ms."]
    if "failover" in design["measurements"]:
        lines += ["", "### Gateway failover (median over the pairs)", "",
                  "| comparison | side | variant | statistic | median | A/A noise | verdict |",
                  "|---|---|---|---|---|---|---|"]
    for r in failover_rows(design, result["used"]):
        lines.append(f"| {r['comparison']} | {r['side']} | {r['variant']} | {r['statistic']} | {shown(r['median'])} | "
                     f"{shown(r['noise'])} | {r['verdict']} |")
    lines += ["", "### Memory (mean memory.current over the pre-idle window, MiB)", "",
              "| comparison | service | side | variant | median | A/A noise | verdict |",
              "|---|---|---|---|---|---|---|"]
    for r in memory_rows(design, result["used"], measured_samples):
        lines.append(f"| {r['comparison']} | {r['service']} | {r['side']} | {r['variant']} | {shown(r['median'])} | "
                     f"{shown(r['noise'])} | {r['verdict']} |")
    if "silent-pg" in design["measurements"]:
        lines += ["", "### Silent PostgreSQL (each repetition; no median, no verdict)", "",
                  "| comparison | service | side | variant | repetition | exited | start_to_exit_ms | "
                  "readyz_at_timeout |", "|---|---|---|---|---|---|---|---|"]
    for r in silent_rows(design, result["used"]):
        lines.append("| " + " | ".join(str(shown(r[key])) for key in (
            "comparison", "service", "side", "variant", "repetition", "exited", "start_to_exit_ms",
            "readyz_at_timeout")) + " |")
    lines += ["", "### Image and archive sizes (bytes)", "",
              "| service | variant | image bytes | archive bytes | image - plain | archive - plain |",
              "|---|---|---|---|---|---|"]
    sizes_doc = result.get("image_sizes")
    for r in size_rows(result.get("images"), sizes_doc):
        lines.append(f"| {r['service']} | {r['variant']} | {shown(r['image_bytes'])} | {shown(r['archive_bytes'])} | "
                     f"{shown(r['image_diff'])} | {shown(r['archive_diff'])} |")
    version = sizes_doc.get("docker_version") if isinstance(sizes_doc, dict) else None
    lines += ["", f"Image bytes: `docker image inspect` (docker {shown(version)}) of every image id of the plain, cds",
              "and aot images files, recorded in window/image-sizes.json before the counted runs. Archive bytes: the",
              "images files' archive.bytes. The sizes are a cost figure next to the timed rows; the decision rule",
              "applies to the timed rows only."]
    lines += ["", "### Archive use (descriptive class-load runs before the preregistration)", "",
              "| variant | service | archive mapped | app classes from archive | app classes | share | "
              "window app_sha256 | P5-2 app_sha256 | P5-2 share | same application as P5-2 |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in coverage_rows(result):
        lines.append(f"| {r['variant']} | {r['service']} | {r['mapped']} | {r['archived']} | {r['total']} | "
                     f"{r['ratio']} | {r['app_sha256']} | {r['p52_app_sha256']} | {share_text(r)} | {r['same_app']} |")
    notes = archive_notes(result)
    if notes:
        lines += ["", "Archive lines the JVM marked unusable (not counted against a variant):", ""]
        lines += [f"- {n}" for n in notes]
    missing = not_measured(design)
    if missing:
        lines += ["", "### Not measured (decided before the first calibration attempt)", ""]
        lines += [f"- {name}: {why}" for name, why in missing.items()]
    window = result.get("window") or {}
    lines += ["", "### Window", "", "| segment | start | end | quiet samples | quiet hits | last host-yield check (UTC) | "
              "yielded at the last check | background load |", "|---|---|---|---|---|---|---|---|"]
    for seg in window.get("segments") or []:
        name = seg["name"]
        quiet = (window.get("quiet") or {}).get(name) or {}
        hy = (window.get("host_yield") or {}).get(name) or {}
        lines.append(f"| {name} | {shown(seg['start_utc'])} | {shown(seg['end_utc'])} | {shown(quiet.get('samples'))} | "
                     f"{shown(quiet.get('hits'))} | {shown(hy.get('last_utc'))} | {shown(hy.get('yielded'))} | "
                     f"{shown((window.get('background_load') or {}).get(name))} |")
    lines += ["", f"Groups voided by the quiet-window summary: {len(window.get('voided_groups') or [])}."]
    lines += ["", "### Attempts", "", "| attempt | kind | cell | k | try | status | used | causes |",
              "|---|---|---|---|---|---|---|---|"]
    for a in result["attempts"]:
        lines.append(f"| {a['label']} | {a['kind']} | {shown(a['cell'])} | {shown(a['pair'])} | {shown(a['try'])} | "
                     f"{a['status']} | {'yes' if a['used'] else 'no'} | {'; '.join(a['causes']) or '-'} |")
    return "\n".join(lines) + "\n"


def not_measured(design):
    """{part: reason} of the parts the reduced design leaves out (design.json reductions), or {}."""
    return dict(sorted(((design.get("reductions") or {}).get("not_measured") or {}).items()))


def repo_root(evidence):
    """The repository holding an evidence directory (the first parent with the startup timer), or None."""
    for candidate in pathlib.Path(evidence).resolve().parents:
        if (candidate / "java" / "perf" / "startup").is_file():
            return candidate
    return None


def finite_results(row, problems, path="results"):
    """Replace non-finite numbers with null and keep a reason in their enclosing result row."""
    def value(item, key):
        if isinstance(item, dict):
            return finite_results(item, problems, f"{path}.{key}")
        if isinstance(item, (list, tuple)):
            return [value(child, f"{key}[{index}]") for index, child in enumerate(item)]
        if isinstance(item, float) and not math.isfinite(item):
            reasons[str(key)] = "non-finite number"
            problems.append(f"{path}.{key}: non-finite number")
            return None
        return item

    reasons = {}
    result = {key: value(item, key) for key, item in row.items()}
    if reasons:
        result["nonfinite_reasons"] = reasons
    return result


def public_results(ev, result):
    """results of evaluate(): JSON-serialisable values only (string keys, no tuple, Path, datetime or set)."""
    compared = compared_rows(ev.design, result["used"])
    sizes = size_rows(result.get("images"), result.get("image_sizes"))
    return {
        "attempts": result["attempts"], "provenance": result["provenance"], "window": result["window"],
        "action": result["action"], "compared": compared, "logging_effects": logging_effects(compared),
        "failover": failover_rows(ev.design, result["used"]),
        "memory": memory_rows(ev.design, result["used"], measured_samples),
        "silent_pg": silent_rows(ev.design, result["used"]), "not_measured": not_measured(ev.design),
        "sizes": sizes, "recommendation": recommendation(ev.design, compared, sizes),
        "docker_version": (result.get("image_sizes") or {}).get("docker_version")
        if isinstance(result.get("image_sizes"), dict) else None,
        "coverage": coverage_rows(result), "archive_notes": archive_notes(result),
        "escalations": list(getattr(ev, "escalations", [])),
        "attempt_counts": attempt_counts(result["attempts"]),
    }


def attempt_counts(attempts):
    """{kind: {status: n}} over every attempt."""
    out = {}
    for a in attempts:
        by = out.setdefault(a["kind"], {})
        by[a["status"]] = by.get(a["status"], 0) + 1
    return out


def readme_block(text, block):
    """README.md's text with the generated block replaced, or None when a marker is missing."""
    if BEGIN not in text or END not in text.split(BEGIN, 1)[1]:
        return None
    head, rest = text.split(BEGIN, 1)
    return head + BEGIN + "\n" + block + END + rest.split(END, 1)[1]


def evaluate(evidence, root=None):
    """(problems, results) of one evidence directory, without writing anything. root: the repository (None: the
    first parent of the evidence directory holding the startup timer). Every exception, SystemExit included, is a
    problem; results is {} when the evidence could not be read."""
    problems, results, ev, merged = Problems(), {}, None, False
    try:
        evidence = pathlib.Path(evidence).resolve()
        root = pathlib.Path(root).resolve() if root is not None else repo_root(evidence)
        if root is None:
            return ["check: no repository above the evidence directory (pass root)"], {}
        ev = Evidence(evidence, root)
        result = ev.run()
        problems += ev.problems
        merged = True
        built = finite_results(public_results(ev, result), problems)
        try:
            json.dumps(built, allow_nan=False)
            results = built
        except (TypeError, ValueError) as exc:
            problems.append(f"check: the results are not plain JSON: {exc}")
        readme = evidence / "README.md"
        if problems.need(readme.is_file(), "README.md is missing"):
            text = readme.read_text()
            new = readme_block(text, render(ev.design, result))
            if problems.need(new is not None, "README.md has no generated block markers"):
                problems.need(new == text, "README.md's generated block differs from the rendering (run with --write)")
    except SystemExit as exc:
        if ev is not None and not merged:
            problems += ev.problems
        problems.append(f"check: stopped: {exc}")
    except Exception as exc:  # noqa: BLE001 - every failure is a problem of the evidence
        if ev is not None and not merged:
            problems += ev.problems
        problems.append(f"check: {type(exc).__name__}: {exc}")
    return list(problems), results


def main(argv=None):
    parser = argparse.ArgumentParser(prog="check.py")
    parser.add_argument("--root", default=None)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    root = pathlib.Path(args.root).resolve() if args.root else find_root()
    problems, results = evaluate(HERE, root)
    if args.write and problems == ["README.md's generated block differs from the rendering (run with --write)"]:
        ev = Evidence(HERE, root)
        result = ev.run()
        readme = HERE / "README.md"
        new = readme_block(readme.read_text(), render(ev.design, result)) if readme.is_file() else None
        if new is None:
            print("FAIL README.md is missing or has no generated block markers")
            return 1
        readme.write_text(new)
        problems, results = evaluate(HERE, root)
    for p in problems:
        print("FAIL", p)
    counts = results.get("attempt_counts") or {}
    print(f"check.py: {sum(counts.get('counted', {}).values())} counted attempts, "
          f"{sum(sum(v.values()) for v in counts.values())} attempts in all, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
