#!/usr/bin/env python3
"""P4-5 evidence check: open-loop latency, resources, memory per session, idle send-loop cost, CloseWatch cost,
start to /readyz, Go against Java.

Reads the outputs of the instruments as merged with the fix package P4-16 (prereg cells, pairs, verified_stack,
pre_idle, hold/hold.json, scrape/) and the window records the P4-5 window procedure writes.

Run from the evidence directory with `python3 -B check.py` (exit 0 when everything holds). `--render` writes
results.json and README.md from the raw files; without it, the recomputed results must equal results.json.
`evaluate(evidence)` (P4-5 AM3 item 1) returns (problems, results) without writing anything; the command line calls it.
results.json also holds `calibration` (AM3 item 2) and `attempts` (AM3 item 3: every attempt directory under
calibration/, runs/ and superseded/, one entry per try); check.py fails when a `p4-5-` attempt directory, ledger line
or window manifest line has no entry there (AM3 item 4).
Every number comes from the raw files: interval logs (checker.read_hlog / merge_window), the cgroup sampler,
conn.csv, summary.json, the service records, startup.json, and the quiet-window and host-yield summaries.

Layout: prereg.json, design.json, images.json, checker.py (java/loadgen/check), quiet.py (java/perf),
lab_signatures.py (java/scripts),
window/{events.jsonl, hostyield-*.jsonl, quiet-*.jsonl, cal-steps.jsonl, manifest.jsonl, window.json},
calibration/<label>/, runs/<label>/ (an idle-0 hold writes runs/<label>/hold/hold.json, P4-16),
superseded/<label>/ (attempts on other code or another preregistration), superseded/prereg/<SHA-256>.json (the
earlier prereg files, P4-5 AM4 item 1). An attempt that has a window manifest line but that the runner refused before
it created its attempt directory (lock timeout, unreadable prereg.json, unknown cell) is published as
<sub>/<label>/attempt-record.json {label, utc, side, cause, source}, written by the window procedure from the runner's
own output (AM4 item 3); it is a failed attempt.
Start to /readyz and first command: prereg.json `startup_groups` names, per group, the pair count, the first side and
the cell of each order (`AB`, `BA`); pair k's attempt runs the cell of its parity's order (P4-16: startup records no
pair index, its prereg parameters include the order).
Escalated pairs (P4-5 AM5 item 3): a scrape pair with exactly one try that failed, where every failed run failed only
through service events that are not a memory kill (runner verdict passed, instrument within, no OOM event, no exit on
the memory limit, no OOM kill in the container state, no lab_signatures host-interference signature), is a result,
not a problem; any other pair without a valid try stays a problem. The scrape cell then reports "not decided:
escalated, <n> of <N> <side> pairs valid" in place of every verdict, and results.json carries the descriptive figures
of every scrape run (per service and window the CPU samples and those at or above 0.95 CPU, per endpoint the
requests, errors and response times, and each service event's window and offset), which feed no verdict.
Publication rewrite (P4-5 AM7): the published design.json and prereg.json may differ from the preregistered files
only by the token <run-dir> at the start of `marker` values. publish-rewrites.jsonl records per file the count,
sha256_before and sha256_after; check.py takes sha256_before from the counted runs' recorded prereg digest and from
prereg.json's design_sha256 (item 3a), holds each file to sha256_after (3b) and the token to the start of `marker`
values (3c). With the private configuration named by FRJ_PERF_PRIVATE (its `rewrite_tokens`), it also checks that each
file with the token replaced back has sha256_before (item 4); `--require-private` makes that check mandatory, and
without the configuration it prints "private rewrite check skipped: ..." on standard error.
results.json `attempts` entries carry `used_sides`, the sides whose runs in that try feed the tables;
open and idle cells carry `memory_limits_mib`, and each fit `by_limit`, the descriptive fits within each
memory-limit group.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import math
import os
import re
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SIDES = ("go", "java")
SIDE_NAME = {"go": "Go", "java": "Java"}
VARIANT_SIDE = {"A": "go", "B": "java", "a": "go", "b": "java"}
GATEWAYS = ("gateway-a", "gateway-b")
APP = ("control-api", "dispatcher", "gateway-a", "gateway-b")
LIMIT_KEYS = ("cpuset", "nano_cpus", "memory", "pids_limit")
PCT = ("p50", "p90", "p99", "p99.9", "max")
SHORT = {"o100": "open-100", "o1000": "open-1000", "o5000": "open-5000", "sc": "scrape", "fc": "first-command"}
PAIR_RE = re.compile(r"^p4-5-(?P<short>o\d+|i\d+|sc)-(?:t(?P<try>\d+)-)?p(?P<k>\d+)-(?P<v>[ab])$")
STARTUP_RE = re.compile(r"^p4-5-(?:su-(?P<svc>[a-z-]+?)|fc)-k(?P<k>\d+)-t(?P<try>\d+)$")
CAL_RE = re.compile(r"^p4-5-cal-")
REP_RE = re.compile(r"^(?P<attempt>p4-5-.+)-r\d+$")
PREFIX = "p4-5-"
HOLD = Path("hold") / "hold.json"
RECORD = "attempt-record.json"
LAB_MIB = 256
STEP_MIB = 64
MIB = 1024 * 1024
STATUSES = ("used", "void", "failed", "after a valid try", "superseded", "calibration held", "calibration not held")
KIND_ORDER = {"calibration": 0, "counted": 1, "superseded": 2}
YIELD_GAP_S = 330
YIELD_MAX_S = 4 * 3600
MAX_TRIES = 4
IDLE_SKIP_S = 10
REPO_COPIES = {"checker.py": "java/loadgen/check/checker.py", "quiet.py": "java/perf/quiet.py",
               "lab_signatures.py": "java/scripts/lab_signatures.py"}
REWRITES = "publish-rewrites.jsonl"
REWRITE_TOKEN = "<run-dir>"
REWRITABLE = ("design.json", "prereg.json")
SATURATED_CPU = 0.95  # AM5 item 3: descriptive count of CPU samples at or above this
GZIP = b"\x1f\x8b"
MAGIC = (
    (b"PK\x03\x04", "zip"), (b"\xfd7zXZ\x00", "xz"), (b"BZh", "bzip2"), (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
)


class Problems(list):
    def add(self, text: str) -> None:
        self.append(text)


def load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_jsonl(path: Path) -> list:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def parse_utc(text: str) -> datetime:
    return datetime.fromisoformat(str(text).replace("Z", "+00:00")).astimezone(timezone.utc)


def archive_kind(data: bytes) -> str | None:
    for magic, name in MAGIC:
        if data.startswith(magic):
            return name
    if len(data) > 262 and data[257:262] == b"ustar":
        return "tar"
    return None


# ---------------------------------------------------------------------------------------------------- files

def check_files(evidence: Path, problems: Problems) -> None:
    for path in sorted(evidence.rglob("*")):
        rel = path.relative_to(evidence)
        if "__pycache__" in rel.parts:
            problems.add(f"{rel}: __pycache__ in the evidence")
            continue
        if path.is_symlink():
            problems.add(f"{rel}: symbolic link")
            continue
        if not path.is_file():
            continue
        data = path.read_bytes()
        kind = archive_kind(data)
        if kind:
            problems.add(f"{rel}: {kind} content")
        if data[:2] == GZIP:
            try:
                inner = gzip.decompress(data)
            except OSError as exc:
                problems.add(f"{rel}: unreadable gzip ({exc})")
                continue
            if inner[:2] == GZIP or archive_kind(inner):
                problems.add(f"{rel}: gzip holding compressed content")


def check_copies(evidence: Path, problems: Problems) -> None:
    root = next((p for p in evidence.parents if (p / "java" / "loadgen" / "check").is_dir()), None)
    if root is None:
        return
    for name, repo_path in REPO_COPIES.items():
        mine, theirs = evidence / name, root / repo_path
        if not mine.is_file():
            problems.add(f"{name}: missing")
        elif theirs.is_file() and mine.read_bytes() != theirs.read_bytes():
            problems.add(f"{name}: differs from {repo_path}")


# ---------------------------------------------------------------------------------------------------- prereg

def rewrite_records(evidence: Path, problems: Problems) -> dict:
    """The publication rewrite of the preregistration files (P4-5.md, Deviations): design.json and prereg.json were
    published with the private run directory's name, which the repository's public-text guard refuses, replaced by
    REWRITE_TOKEN. publish-rewrites.jsonl records per file the token count and the SHA-256 as preregistered
    (sha256_before, the digest every run and window event recorded) and as published (sha256_after). The published
    file must have sha256_after and exactly `count` tokens, and no other file of the evidence may hold the token."""
    path = evidence / REWRITES
    out: dict = {}
    for row in read_jsonl(path) if path.is_file() else []:
        name = row.get("file")
        if name not in REWRITABLE:
            problems.add(f"{REWRITES}: {name!r} is not a rewritable preregistration file")
        elif name in out:
            problems.add(f"{REWRITES}: {name} recorded twice")
        else:
            out[name] = row
    for name, row in out.items():
        target = evidence / name
        if not target.is_file():
            problems.add(f"{REWRITES}: {name} is not published")
            continue
        data = target.read_bytes()
        if hashlib.sha256(data).hexdigest() != row.get("sha256_after"):
            problems.add(f"{name}: SHA-256 differs from {REWRITES} sha256_after (edited after the publication rewrite)")
        if row.get("token") != REWRITE_TOKEN or not isinstance(row.get("count"), int) or row["count"] < 1 \
                or data.count(REWRITE_TOKEN.encode()) != row["count"]:
            problems.add(f"{name}: {data.count(REWRITE_TOKEN.encode())} rewrite tokens, {REWRITES} records {row.get('count')!r}")
        if not re.fullmatch(r"[0-9a-f]{64}", str(row.get("sha256_before"))):
            problems.add(f"{REWRITES}: {name} sha256_before is not a SHA-256")
        try:
            placed, misplaced = token_places(json.loads(data.decode("utf-8")))
        except ValueError as exc:
            problems.add(f"{name}: not JSON ({exc})")
            continue
        for where in misplaced:
            problems.add(f"{name}: the rewrite token at {where} is not at the start of a 'marker' value (AM7 item 3c)")
        if placed != row.get("count"):
            problems.add(f"{name}: {placed} rewrite tokens at the start of 'marker' values, {REWRITES} records "
                         f"{row.get('count')!r} (AM7 item 3c)")
    for item in sorted(evidence.rglob("*")):
        rel = item.relative_to(evidence)
        if str(rel) in (REWRITES, "check.py"):
            continue
        if item.is_file() and not item.is_symlink() and str(rel) not in out and REWRITE_TOKEN.encode() in item.read_bytes():
            problems.add(f"{rel}: holds the publication rewrite token but is not recorded in {REWRITES}")
    return out


def token_places(doc, path: str = "$") -> tuple[int, list]:
    """AM7 item 3(c): (occurrences of REWRITE_TOKEN at the start of a value of a key named `marker`, places of every
    other occurrence: in a key, in any other value, later in a marker value, or more than once in it)."""
    placed, misplaced = 0, []
    if isinstance(doc, dict):
        for key, value in doc.items():
            here = f"{path}.{key}"
            if REWRITE_TOKEN in str(key):
                misplaced.append(f"{here} (key)")
            if key == "marker" and isinstance(value, str) and value.startswith(REWRITE_TOKEN):
                placed += 1
                if REWRITE_TOKEN in value[len(REWRITE_TOKEN):]:
                    misplaced.append(here)
            else:
                p, m = token_places(value, here)
                placed, misplaced = placed + p, misplaced + m
    elif isinstance(doc, list):
        for i, value in enumerate(doc):
            p, m = token_places(value, f"{path}[{i}]")
            placed, misplaced = placed + p, misplaced + m
    elif isinstance(doc, str) and REWRITE_TOKEN in doc:
        misplaced.append(path)
    return placed, misplaced


def check_rewrite_before(evidence: Path, rewrites: dict, prereg: dict, problems: Problems) -> None:
    """AM7 item 3(a): sha256_before is not the rewrite record's own word. For prereg.json it must be the digest the
    counted runs recorded (runs/*/run.json prereg_sha256, one value); for design.json the design_sha256 the published
    prereg.json records (a key outside every marker value)."""
    if "prereg.json" in rewrites:
        recorded = {run.get("prereg_sha256") for _d, run in attempts(evidence, "runs") if not run.get("record")}
        if recorded != {rewrites["prereg.json"].get("sha256_before")}:
            problems.add(f"{REWRITES}: prereg.json sha256_before is not the digest the counted runs recorded "
                         f"({len(recorded)} distinct; AM7 item 3a)")
    if "design.json" in rewrites and prereg.get("design_sha256") != rewrites["design.json"].get("sha256_before"):
        problems.add(f"{REWRITES}: design.json sha256_before is not prereg.json's design_sha256 (AM7 item 3a)")


def private_rewrite_check(evidence: Path, rewrites: dict, config: str | None, require: bool,
                          problems: Problems) -> str:
    """AM7 item 4: with the private configuration (FRJ_PERF_PRIVATE; its `rewrite_tokens` maps the token to the
    replaced word, which no repository file holds), each rewritten file with the token replaced back must have its
    sha256_before. Returns a note; adds a problem when the check fails, or when `require` and it cannot run."""
    def skip(reason: str) -> str:
        if require:
            problems.add(f"private rewrite check required but not possible: {reason} (AM7 item 4)")
        return f"private rewrite check skipped: {reason}"
    if not rewrites:
        return skip("no publication rewrite recorded") if require else "private rewrite check: no rewrite recorded"
    if not config:
        return skip("FRJ_PERF_PRIVATE is not set")
    path = Path(config)
    if not path.is_file():
        return skip("the file FRJ_PERF_PRIVATE names does not exist")
    try:
        tokens = json.loads(path.read_text(encoding="utf-8")).get("rewrite_tokens")
    except (OSError, ValueError, AttributeError) as exc:
        problems.add(f"private rewrite check: the private configuration is unreadable ({type(exc).__name__}; AM7 item 4)")
        return "private rewrite check failed: unreadable configuration"
    word = tokens.get(REWRITE_TOKEN) if isinstance(tokens, dict) else None
    if not isinstance(word, str) or not word or REWRITE_TOKEN in word:
        return skip(f"the private configuration has no rewrite_tokens entry for {REWRITE_TOKEN}")
    checked, failed = [], []
    for name, row in sorted(rewrites.items()):
        target = evidence / name
        if not target.is_file():
            continue
        data = target.read_bytes()
        if word.encode() in data:
            problems.add(f"private rewrite check: {name} still holds the replaced word (AM7 item 4)")
        if hashlib.sha256(data.replace(REWRITE_TOKEN.encode(), word.encode())).hexdigest() != row.get("sha256_before"):
            failed.append(name)
            problems.add(f"private rewrite check: {name} with the token replaced back is not sha256_before "
                         f"(it differs from the preregistered file by more than the replaced word; AM7 item 4)")
        checked.append(name)
    if failed:
        return f"private rewrite check failed: {', '.join(failed)} replaced back differ from sha256_before"
    return f"private rewrite check: {', '.join(checked)} replaced back equal sha256_before"


def recorded_digest(evidence: Path, name: str, rewrites: dict) -> str:
    """The preregistered SHA-256 of a preregistration file: its own, or sha256_before of its publication rewrite."""
    return rewrites[name]["sha256_before"] if name in rewrites else sha256(evidence / name)


def check_prereg(evidence: Path, problems: Problems, rewrites: dict | None = None) -> tuple[dict, str]:
    rewrites = rewrites or {}
    prereg_path = evidence / "prereg.json"
    design_path = evidence / "design.json"
    prereg = read_json(prereg_path)
    digest = recorded_digest(evidence, "prereg.json", rewrites)
    if not design_path.is_file():
        problems.add("design.json: missing")
    else:
        if prereg.get("design_sha256") != recorded_digest(evidence, "design.json", rewrites):
            problems.add("design.json: SHA-256 differs from prereg.json design_sha256")
        if read_json(design_path) != prereg.get("design"):
            problems.add("design.json: rules differ from prereg.json design")
        events = read_jsonl(evidence / "window" / "events.jsonl")
        fixed = [e for e in events if e.get("event") == "design" and e.get("sha256") == prereg.get("design_sha256")]
        first_cal = min((parse_utc(r["start"]) for _d, r in attempts(evidence, "calibration")), default=None)
        if not fixed:
            problems.add("window/events.jsonl: no design event with design.json's SHA-256")
        elif first_cal is not None and parse_utc(fixed[0]["utc"]) >= first_cal:
            problems.add("design.json was recorded after the first calibration attempt started")
    for key in ("fingerprint", "image_ids", "cells", "design"):
        if key not in prereg:
            problems.add(f"prereg.json: {key} missing")
    return prereg, digest


def attempts(evidence: Path, sub: str) -> list[tuple[Path, dict]]:
    """(directory, run) per attempt directory with a run.json, or with only an attempt record (AM4 item 3), which is
    returned as a failed run that carries `record: True`."""
    base = evidence / sub
    if not base.is_dir():
        return []
    found = []
    for directory in sorted(p for p in base.iterdir() if p.is_dir()):
        run = directory / "run.json"
        if run.is_file():
            found.append((directory, read_json(run)))
        elif (directory / RECORD).is_file():
            found.append((directory, record_run(directory)))
    return found


def record_run(directory: Path) -> dict:
    doc = read_json(directory / RECORD)
    return {"label": doc.get("label"), "side": doc.get("side"), "verdict": "failed", "record": True,
            "failure": {"step": "refused before the attempt began", "error": doc.get("cause")},
            "start": doc.get("utc"), "end": doc.get("utc")}


def check_records(evidence: Path, problems: Problems) -> None:
    """AM4 item 3: an attempt record stands only for a manifest line whose attempt left no directory of its own."""
    manifest = {str(row.get("label")) for row in read_jsonl(evidence / "window" / "manifest.jsonl")}
    for path in sorted(evidence.glob(f"*/*/{RECORD}")):
        rel = path.relative_to(evidence)
        doc = read_json(path)
        if doc.get("label") != path.parent.name:
            problems.add(f"{rel}: label {doc.get('label')!r}")
        if doc.get("label") not in manifest:
            problems.add(f"{rel}: no window/manifest.jsonl line for {doc.get('label')}")
        if not doc.get("cause") or not doc.get("utc"):
            problems.add(f"{rel}: cause or utc missing")
        if (path.parent / "run.json").is_file():
            problems.add(f"{rel}: the attempt has a run.json; a record is only for attempts the runner left none")


def groups_of(prereg: dict) -> dict:
    """{group: {mode, pairs, first, cells: {order or None: prereg cell}}}: one group per loadgen cell, and one per
    start-to-readyz service or first command (prereg `startup_groups`, one cell per order)."""
    out = {}
    for cell, spec in (prereg.get("cells") or {}).items():
        params = spec.get("parameters") or {}
        if params.get("mode") in ("service", "first-command"):
            continue
        out[cell] = {"mode": params.get("mode"), "pairs": int(params.get("pairs") or 0),
                     "first": params.get("first", "A"), "cells": {None: cell}}
    for group, spec in (prereg.get("startup_groups") or {}).items():
        out[group] = {"mode": spec.get("mode"), "pairs": int(spec.get("pairs") or 0), "first": spec.get("first", "A"),
                      "cells": dict(spec.get("cells") or {})}
    return out


def expected_cell(group: dict, k: int) -> str | None:
    if None in group["cells"]:
        return group["cells"][None]
    return group["cells"].get("AB" if first_side(k, group["first"]) == "go" else "BA")


def cell_of(label: str) -> tuple[str | None, int | None, int, str | None]:
    """(cell, pair, try, variant) from a counted label; variant None for startup attempts."""
    m = PAIR_RE.match(label)
    if m:
        short = m.group("short")
        cell = SHORT.get(short) or (f"idle-{short[1:]}" if short.startswith("i") else None)
        return cell, int(m.group("k")), int(m.group("try") or 1), m.group("v").upper()
    m = STARTUP_RE.match(label)
    if m:
        cell = f"startup-{m.group('svc')}" if m.group("svc") else "first-command"
        return cell, int(m.group("k")), int(m.group("try")), None
    return None, None, 0, None


def check_run_against_prereg(directory: Path, label: str, run: dict, cell: str, prereg: dict, digest: str,
                             problems: Problems) -> None:
    spec = (prereg.get("cells") or {}).get(cell)
    if spec is None:
        problems.add(f"{label}: cell {cell} is not in prereg.json")
        return
    if run.get("prereg_sha256") != digest:
        problems.add(f"{label}: prereg_sha256 differs from prereg.json")
    if run.get("prereg_cell") != cell:
        problems.add(f"{label}: prereg_cell is {run.get('prereg_cell')!r}, label says {cell}")
    if run.get("fingerprint") != prereg.get("fingerprint"):
        problems.add(f"{label}: fingerprint differs from prereg.json")
    if run.get("image_ids") != prereg.get("image_ids"):
        problems.add(f"{label}: image ids differ from prereg.json (F18)")
    if run.get("parameters") != spec.get("parameters"):
        problems.add(f"{label}: parameters differ from prereg.json cell {cell}")
    if (run.get("overrides") or {}) != (spec.get("overrides") or {}):
        problems.add(f"{label}: overrides differ from prereg.json cell {cell}")
    limits = spec.get("limits") or {}
    if (spec.get("parameters") or {}).get("mode") in ("service", "first-command"):
        try:
            stacks = [(f"repetition {rep.get('repetition')}", rep.get("verified_stack"), None)
                      for rep in read_json(directory / "startup.json")]
        except (OSError, ValueError) as exc:
            problems.add(f"{label}: startup.json unreadable ({exc})")
            return
    else:
        stacks = [("", run.get("verified_stack"), APP)]
    for where, verified, services in stacks:
        if not isinstance(verified, dict):
            problems.add(f"{label}: {where + ' ' if where else ''}verified_stack missing (P4-16 M11)")
            continue
        for service in (services or [s for s in APP if s in verified]):
            check_verified(label, service, verified.get(service) or {}, limits.get(service) or {}, problems)


def check_verified(label: str, service: str, got: dict, want: dict, problems: Problems) -> None:
    """I4: the limits the run's containers really had (HostConfig and cgroup, read by verify_stack) are prereg.json's."""
    host, cgroup = got.get("HostConfig") or {}, got.get("cgroup") or {}
    if host.get("Memory") != want.get("memory") or cgroup.get("memory.max") != str(want.get("memory")):
        problems.add(f"{label}: {service} memory limit read {host.get('Memory')}/{cgroup.get('memory.max')}, prereg {want.get('memory')}")
    if host.get("NanoCpus") != want.get("nano_cpus"):
        problems.add(f"{label}: {service} NanoCpus read {host.get('NanoCpus')}, prereg {want.get('nano_cpus')}")
    if host.get("CpusetCpus") != want.get("cpuset") or cgroup.get("cpuset.cpus.effective") != want.get("cpuset"):
        problems.add(f"{label}: {service} cpuset read {host.get('CpusetCpus')}/{cgroup.get('cpuset.cpus.effective')}, prereg {want.get('cpuset')}")


# ---------------------------------------------------------------------------------------------------- run validity

def service_events(directory: Path) -> list[dict]:
    return read_jsonl(directory / "services" / "events.jsonl")


def failure_text(run: dict) -> str:
    """The run's verdict and recorded cause in words (perfkit's failure is {step, error, ...})."""
    cause = run.get("cause") or run.get("failure") or ""
    if isinstance(cause, dict):
        cause = ": ".join(str(cause[key]) for key in ("step", "error") if cause.get(key)) or json.dumps(cause, sort_keys=True)
    return f"verdict {run.get('verdict')}" + (f": {cause}" if cause else "")


def run_failure(directory: Path, run: dict, checker, mode: str) -> str | None:
    """None when the run is valid, else its cause. A failed run stays in the evidence and the denominator."""
    if run.get("verdict") != "passed":
        return failure_text(run)
    if mode in ("service", "first-command"):
        return None
    if run.get("instrument_verdict") != "within":
        return f"instrument_verdict {run.get('instrument_verdict')}"
    events = service_events(directory)
    if events:
        names = sorted({f"{e.get('service')} {e.get('action')}" for e in events})
        return "service events: " + ", ".join(names)
    state = directory / "services" / "state.json"
    if not state.is_file():
        return "services/state.json missing"
    for service, row in read_json(state).items():
        if row.get("restart_count") or row.get("oom_killed"):
            return f"{service} restarted or OOM-killed"
    if mode in ("open", "idle") and not (mode == "idle" and (directory / HOLD).is_file()):
        result = checker.check_result(directory / "loadgen")
        if result.problems or result.beyond_instrument:
            return "; ".join((result.problems + result.beyond_instrument)[:3])
    return None


# ---------------------------------------------------------------------------------------------------- raw readers

def cgroup_rows(directory: Path) -> dict[str, list[dict]]:
    path = directory / "samplers" / "cgroup.csv.gz"
    rows: dict[str, list[dict]] = {}
    lines = gzip.decompress(path.read_bytes()).decode("utf-8").splitlines()
    header = lines[0].split(",")
    for line in lines[1:]:
        row = dict(zip(header, line.split(",")))
        rows.setdefault(row["service"], []).append({
            "mono_ns": int(row["mono_ns"]),
            "usage_usec": int(row["usage_usec"]),
            "memory_current": int(row["memory_current"]),
            "memory_peak": int(row["memory_peak"]) if row.get("memory_peak") not in (None, "") else None,
            "rss_kib": int(row["rss_kib"]) if row.get("rss_kib") not in (None, "") else None,
        })
    for series in rows.values():
        series.sort(key=lambda r: r["mono_ns"])
    return rows


def usage_at(series: list[dict], t_ns: int) -> float:
    """CPU usage in microseconds at t_ns, linear between the bracketing rows. Outside the rows: refused."""
    for left, right in zip(series, series[1:]):
        if left["mono_ns"] <= t_ns <= right["mono_ns"]:
            span = right["mono_ns"] - left["mono_ns"]
            frac = 0.0 if span == 0 else (t_ns - left["mono_ns"]) / span
            return left["usage_usec"] + frac * (right["usage_usec"] - left["usage_usec"])
    raise ValueError(f"no cgroup rows bracket {t_ns}")


def cpu_seconds(series: list[dict], start_ns: int, end_ns: int) -> float:
    return (usage_at(series, end_ns) - usage_at(series, start_ns)) / 1e6


def rows_between(series: list[dict], start_ns: int, end_ns: int) -> list[dict]:
    return [r for r in series if start_ns <= r["mono_ns"] <= end_ns]


def last_row_at(series: list[dict], t_ns: int) -> dict:
    before = [r for r in series if r["mono_ns"] <= t_ns]
    if not before:
        raise ValueError(f"no cgroup row at or before {t_ns}")
    return before[-1]


def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else None


def address_services(directory: Path) -> dict[str, str]:
    doc = read_json(directory / "samplers" / "sampler-containers.json")
    return {row["address"]: row["service"] for row in doc.get("containers", []) if row.get("address")}


def sessions_per_gateway(directory: Path, t_ns: int) -> dict[str, int]:
    services = address_services(directory)
    last: dict[str, tuple[int, int]] = {}
    lines = (directory / "loadgen" / "conn.csv").read_text(encoding="utf-8").splitlines()
    for line in lines[1:]:
        t, gateway, count, _end = line.split(",")
        t = int(t)
        if t <= t_ns:
            service = services.get(gateway)
            if service is None:
                raise ValueError(f"conn.csv gateway {gateway} is not a sampled container")
            if service not in last or last[service][0] <= t:
                last[service] = (t, int(count))
    return {service: count for service, (_t, count) in last.items()}


# ---------------------------------------------------------------------------------------------------- per-run figures

def open_figures(directory: Path, run: dict, checker) -> dict:
    loadgen = directory / "loadgen"
    summary = read_json(loadgen / "summary.json")
    warmup = int(run["parameters"]["warmup_seconds"])
    out: dict = {"latency": {}, "counts": {}}
    for name in ("receipt", "ack"):
        intervals = checker.read_hlog(loadgen / f"{name}.hlog")
        for window in ("warmup", "steady"):
            got = checker.figures(checker.merge_window(intervals, warmup, steady=(window == "steady")))
            out["latency"][f"{name}.{window}"] = got
    for window in ("warmup", "steady"):
        counts = summary["windows"][window]["counts"]
        out["counts"][window] = {"submitted": counts["submitted"], "timeouts": counts["timeouts"],
                                 "receipt_less_failures": counts["receipt_less_failures"],
                                 "errors": dict(sorted((counts.get("errors") or {}).items()))}
    rows = cgroup_rows(directory)
    steady_from = int(summary["process_cpu"]["steady_from_ns"])
    steady_until = int(summary["process_cpu"]["steady_until_ns"])
    acks = out["latency"]["ack.steady"]["count"]
    pre = run.get("pre_idle")
    out["resources"] = {}
    for service in APP:
        series = rows.get(service) or []
        load = rows_between(series, steady_from, steady_until)
        entry = {
            "load_memory_mean": mean(r["memory_current"] for r in load),
            "load_memory_max": max((r["memory_current"] for r in load), default=None),
            "memory_peak_at_steady_end": last_row_at(series, steady_until)["memory_peak"] if series else None,
            "load_rss_kib_mean": mean(r["rss_kib"] for r in load if r["rss_kib"] is not None),
            "cpu_s_per_1000_acks": (cpu_seconds(series, steady_from, steady_until) / acks * 1000) if acks else None,
        }
        if isinstance(pre, dict):
            idle = rows_between(series, int(pre["from_ns"]) + IDLE_SKIP_S * 1_000_000_000, int(pre["until_ns"]))
            entry["idle_memory_mean"] = mean(r["memory_current"] for r in idle)
            entry["idle_rss_kib_mean"] = mean(r["rss_kib"] for r in idle if r["rss_kib"] is not None)
        else:
            entry["idle_memory_mean"] = entry["idle_rss_kib_mean"] = None
        out["resources"][service] = entry
    ack_p999 = out["latency"]["ack.steady"]["p99.9"] or 0
    out["ack_edge_bound"] = float(run["parameters"].get("rate") or 0) * ack_p999 / 1e6
    return out


def idle_figures(directory: Path, run: dict) -> dict:
    hold = directory / HOLD
    if hold.is_file():
        doc = read_json(hold)
        start, end = int(doc["hold_from_ns"]), int(doc["hold_until_ns"])
        per_gateway = {g: 0 for g in GATEWAYS}
    else:
        summary = read_json(directory / "loadgen" / "summary.json")
        start, end = int(summary["sessions_connected_ns"]), int(summary["sessions_closing_ns"])
        per_gateway = sessions_per_gateway(directory, end)
    rows = cgroup_rows(directory)
    seconds = (end - start) / 1e9
    out = {"hold_seconds": seconds, "sessions": sum(per_gateway.values()), "per_gateway": {}}
    for gateway in GATEWAYS:
        series = rows.get(gateway) or []
        out["per_gateway"][gateway] = {
            "sessions": per_gateway.get(gateway, 0),
            "memory_end": last_row_at(series, end)["memory_current"],
            "cpu_per_s": cpu_seconds(series, start, end) / seconds,
        }
    out["gateways_memory_end"] = sum(v["memory_end"] for v in out["per_gateway"].values())
    out["gateways_cpu_per_s"] = sum(v["cpu_per_s"] for v in out["per_gateway"].values())
    out["control_api_memory_end"] = last_row_at(rows.get("control-api") or [], end)["memory_current"]
    return out


def scrape_figures(directory: Path) -> dict:
    """P4-16 M9 layout: scrape/windows.json {control, scrape: {from_ns, until_ns}}, scrape/requests.csv.gz
    (endpoint, intended_ns, sent_ns, done_ns, status, bytes, error). CPU per second per service in each window, the
    scrape-minus-control difference, and per endpoint the requests, errors, the first error's offset into the scrape
    window and the median and maximum response time (done_ns - sent_ns) of the answered requests."""
    windows = read_json(directory / "scrape" / "windows.json")
    rows = cgroup_rows(directory)
    out = {}
    for service in ("dispatcher",) + GATEWAYS:
        series = rows.get(service) or []
        per = {}
        for name in ("control", "scrape"):
            w = windows[name]
            per[name] = cpu_seconds(series, int(w["from_ns"]), int(w["until_ns"])) / ((int(w["until_ns"]) - int(w["from_ns"])) / 1e9)
        per["delta_cpu_per_s"] = per["scrape"] - per["control"]
        out[service] = per
    endpoints, lags = scrape_requests(directory, windows)
    out["endpoints"] = endpoints
    out["requests"] = sum(e["requests"] for e in endpoints.values())
    out["errors"] = sum(e["errors"] for e in endpoints.values())
    lags.sort()
    out["sender_lag_p99_ms"] = lags[min(len(lags) - 1, math.ceil(0.99 * len(lags)) - 1)] / 1e6 if lags else None
    out["order"] = windows.get("order") or read_json(directory / "scrape" / "summary.json").get("order")
    return out


def scrape_requests(directory: Path, windows: dict) -> tuple[dict, list]:
    """Per endpoint {requests, answered, errors, first_error_s, response_ms_median, response_ms_max,
    response_ms_median_all}, and the sender lags. response_ms_median and _max are over the answered requests (status
    200, no error); response_ms_median_all is over every request sent, a timed-out one counted at its end."""
    lines = gzip.decompress((directory / "scrape" / "requests.csv.gz").read_bytes()).decode().splitlines()
    header = lines[0].split(",")
    scrape_from = int(windows["scrape"]["from_ns"])
    endpoints: dict = {}
    lags = []
    for line in lines[1:]:
        row = dict(zip(header, line.split(",")))
        e = endpoints.setdefault(row["endpoint"], {"requests": 0, "errors": 0, "first_error_s": None, "times": [],
                                                   "all_times": []})
        e["requests"] += 1
        sent = int(row["sent_ns"]) if row.get("sent_ns") else None
        if sent is not None:
            lags.append(sent - int(row["intended_ns"]))
            if row.get("done_ns"):
                e["all_times"].append((int(row["done_ns"]) - sent) / 1e6)
        if row.get("error") or row.get("status") != "200":
            e["errors"] += 1
            offset = (int(row["intended_ns"]) - scrape_from) / 1e9
            if e["first_error_s"] is None or offset < e["first_error_s"]:
                e["first_error_s"] = offset
        elif sent is not None and row.get("done_ns"):
            e["times"].append((int(row["done_ns"]) - sent) / 1e6)
    for name, e in endpoints.items():
        times, all_times = e.pop("times"), e.pop("all_times")
        e["answered"] = len(times)
        e["response_ms_median_all"] = statistics.median(all_times) if all_times else None
        e["response_ms_median"] = statistics.median(times) if times else None
        e["response_ms_max"] = max(times) if times else None
    return dict(sorted(endpoints.items())), lags


def cpu_samples(series: list[dict], from_ns: int, until_ns: int) -> dict:
    """AM5 item 3 (descriptive): CPU per sampling interval inside [from_ns, until_ns]; an interval whose usage
    counter went down (the container restarted) is counted as a reset and left out."""
    inside = rows_between(series, from_ns, until_ns)
    values, resets = [], 0
    for left, right in zip(inside, inside[1:]):
        span = right["mono_ns"] - left["mono_ns"]
        used = right["usage_usec"] - left["usage_usec"]
        if span <= 0:
            continue
        if used < 0:
            resets += 1
            continue
        values.append(used / 1e6 / (span / 1e9))
    return {"samples": len(values), "mean": mean(values), "max": max(values) if values else None,
            "at_or_above_0_95": sum(1 for v in values if v >= SATURATED_CPU), "counter_resets": resets}


def wall_minus_mono(directory: Path) -> int:
    """Wall-clock ns minus monotonic ns, from the first cgroup sample (it records both)."""
    lines = gzip.decompress((directory / "samplers" / "cgroup.csv.gz").read_bytes()).decode("utf-8").splitlines()
    row = dict(zip(lines[0].split(","), lines[1].split(",")))
    wall = parse_utc(row["utc"]) - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (wall // timedelta(microseconds=1)) * 1000 - int(row["mono_ns"])


def window_of(windows: dict, t_ns: int) -> str:
    for name in ("control", "scrape"):
        if int(windows[name]["from_ns"]) <= t_ns < int(windows[name]["until_ns"]):
            return name
    if int(windows["control"]["until_ns"]) <= t_ns < int(windows["scrape"]["from_ns"]) or \
            int(windows["scrape"]["until_ns"]) <= t_ns < int(windows["control"]["from_ns"]):
        return "between"
    return "outside"


def scrape_descriptive(directory: Path) -> dict:
    """AM5 item 3: the descriptive figures of one scrape run, failed or valid (no verdict uses them): per service and
    window the CPU samples, per endpoint requests, errors and response times, and each service event's window and
    offset in seconds from the start of the scrape window."""
    windows = read_json(directory / "scrape" / "windows.json")
    rows = cgroup_rows(directory)
    cpu = {service: {name: cpu_samples(rows.get(service) or [], int(windows[name]["from_ns"]), int(windows[name]["until_ns"]))
                     for name in ("control", "scrape")} for service in APP}
    shift = wall_minus_mono(directory)
    scrape_from = int(windows["scrape"]["from_ns"])
    events = []
    for e in service_events(directory):
        t = int(e["time_ns"]) - shift
        events.append({"service": e.get("service"), "action": e.get("action"), "exit_code": e.get("exit_code"),
                       "window": window_of(windows, t), "offset_s": (t - scrape_from) / 1e9})
    endpoints, _lags = scrape_requests(directory, windows)
    return {"cpu": cpu, "endpoints": endpoints, "service_events": events, "order": windows.get("order")}


def descriptive_runs(by_pair: dict, checker, mode: str) -> dict:
    out = {}
    for k, by_try in sorted(by_pair.items()):
        for r, group in sorted(by_try.items()):
            for side, (directory, run) in sorted(group["runs"].items()):
                label = str(run.get("label") or directory.name)
                entry = {"pair": k, "try": r, "side": side, "try_status": group.get("status") or "failed"}
                if (directory / "scrape" / "windows.json").is_file():
                    entry["run_failure"] = run_failure(directory, run, checker, mode)
                    entry.update(scrape_descriptive(directory))
                else:
                    entry["run_failure"] = "no scrape files"
                out[label] = entry
    return out


def startup_figures(directory: Path, run: dict, mode: str) -> dict[str, dict]:
    reps = read_json(directory / "startup.json")
    out = {}
    for rep in reps:
        if mode == "first-command":
            out[rep["side"]] = {"submit_to_succeeded_ms": rep["submit_to_succeeded_ms"],
                                "all_ready_to_succeeded_ms": rep["all_ready_to_succeeded_ms"]}
        else:
            out[rep["side"]] = {"started_at_to_ready_ms": rep["started_at_to_ready_ms"],
                                "start_call_to_ready_ms": rep["start_call_to_ready_ms"],
                                "ready_on_first_poll": bool(rep.get("ready_on_first_poll"))}
    return out


# ---------------------------------------------------------------------------------------------------- groups

def first_side(k: int, first: str) -> str:
    side = VARIANT_SIDE.get(first, first)
    return side if k % 2 == 0 else ("java" if side == "go" else "go")


def collect_groups(evidence: Path, prereg: dict, digest: str, checker, quiet, quiet_rows, problems: Problems,
                   signatures=None):
    """(used, tries, stray): used is {group: {k: used try}}; tries is {group: {k: {r: try}}}, every try of every
    preregistered pair with its status and cause (AM3 item 3); stray is [(dir, run, cause)] for counted-directory
    attempts that belong to no preregistered pair. A try is {try, runs: {side: (dir, run)}, status, cause}.
    AM5 item 3: a scrape pair with exactly one try, failed only through service events that are not a memory kill,
    is escalated: a result (escalated[group][k] = {kind, try, cause, valid_sides}), not a problem. AM6 item 3: a pair
    with exactly three tries, each failed only through memory kills on one side, is escalated by memory, likewise."""
    groups = groups_of(prereg)
    tries: dict = {}
    stray: list = []
    for directory, run in attempts(evidence, "runs"):
        label = str(run.get("label") or directory.name)
        if label != directory.name:
            problems.add(f"runs/{directory.name}: run.json label {label}")
        group_name, k, r, variant = cell_of(label)
        if group_name is None:
            problems.add(f"runs/{label}: not a counted P4-5 label")
            stray.append((directory, run, "not a counted P4-5 label"))
            continue
        group = groups.get(group_name)
        if group is None:
            stray.append((directory, run, f"group {group_name} is not in prereg.json"))
            problems.add(f"{label}: group {group_name} is not in prereg.json")
            continue
        if k is None or k >= group["pairs"]:
            problems.add(f"{label}: pair {k} outside the preregistered pairs")
            stray.append((directory, run, f"pair {k} outside the preregistered pairs of {group_name}"))
            continue
        if not run.get("record"):
            check_run_against_prereg(directory, label, run, expected_cell(group, k), prereg, digest, problems)
            if run.get("pair") not in (k, None) or (variant and run.get("variant") != variant):
                problems.add(f"{label}: run.json pair/variant {run.get('pair')}/{run.get('variant')} differ from the label")
        entry = tries.setdefault(group_name, {}).setdefault(k, {}).setdefault(r, {"runs": {}, "dirs": []})
        side = VARIANT_SIDE.get(variant) if variant else None
        if side and run.get("side") != side:
            problems.add(f"{label}: side {run.get('side')} but variant {variant}")
        entry["runs"][side or "startup"] = (directory, run)
    used: dict = {}
    escalated: dict = {}
    for group_name, group in groups.items():
        mode, n = group["mode"], group["pairs"]
        for k in range(n):
            by_try = tries.get(group_name, {}).get(k, {})
            if len(by_try) > MAX_TRIES:
                problems.add(f"{group_name} pair {k}: {len(by_try)} tries, at most {MAX_TRIES}")
            chosen = None
            for r in sorted(by_try):
                attempt_group = by_try[r]
                status, cause = group_failure(group_name, k, attempt_group, group, mode, checker, quiet, quiet_rows)
                if chosen is not None:
                    problems.add(f"{group_name} pair {k}: try {r} after the valid try {chosen['try']}")
                    attempt_group["status"] = "after a valid try"
                    attempt_group["cause"] = f"after the valid try {chosen['try']}" + (f"; {cause}" if cause else "")
                    continue
                if status is None:
                    attempt_group["status"], attempt_group["cause"] = "used", "first valid try"
                    chosen = {"try": r, **attempt_group}
                else:
                    attempt_group["status"], attempt_group["cause"] = status, cause
            if chosen is None:
                only = next(iter(by_try.items())) if len(by_try) == 1 else None
                found = None
                if mode == "scrape" and signatures is not None and only and only[1].get("status") == "failed":
                    found = escalated_try(k, only[1], group, checker, quiet, quiet_rows, signatures)
                if found:
                    only[1]["cause"] = f"{only[1]['cause']}; pair escalated (AM5 item 3)"
                    escalated.setdefault(group_name, {})[k] = {"kind": "service events", "try": only[0], **found}
                elif mode in ("open", "idle", "scrape") and signatures is not None and \
                        (found := memory_escalated_pair(k, by_try, group, checker, quiet, quiet_rows, signatures)):
                    for attempt_group in by_try.values():
                        attempt_group["cause"] = f"{attempt_group['cause']}; pair escalated by memory (AM6 item 3)"
                    escalated.setdefault(group_name, {})[k] = found
                else:
                    problems.add(f"{group_name} pair {k}: no valid try ({'; '.join(str(g.get('cause')) for g in by_try.values()) or 'not run'})")
            else:
                used.setdefault(group_name, {})[k] = chosen
    return used, tries, stray, escalated


def group_failure(group_name, k, attempt_group, group, mode, checker, quiet, quiet_rows) -> tuple[str | None, str | None]:
    """(None, None) for a valid try, else ("failed" or "void", cause). Void is the quiet-window rule only."""
    runs = attempt_group["runs"]
    first = first_side(k, group["first"])
    if mode in ("service", "first-command"):
        if "startup" not in runs:
            return "failed", "missing attempt"
        directory, run = runs["startup"]
        cause = run_failure(directory, run, checker, mode)
        if cause:
            return "failed", cause
        reps = read_json(directory / "startup.json")
        if [rep["side"] for rep in reps] != [first, "java" if first == "go" else "go"]:
            return "failed", f"repetition order {[rep['side'] for rep in reps]} is not pair {k}'s"
        spans = [(run["start"], run["end"])]
    else:
        if set(runs) != set(SIDES):
            return "failed", f"missing side ({', '.join(sorted(set(SIDES) - set(runs)))})"
        ordered = sorted(runs.items(), key=lambda item: parse_utc(item[1][1]["start"]))
        if ordered[0][0] != first:
            return "failed", f"order {ordered[0][0]} first, pair {k} starts with {first}"
        for side, (directory, run) in ordered:
            cause = run_failure(directory, run, checker, mode)
            if cause:
                return "failed", f"{side}: {cause}"
        ids = {json.dumps(run.get("image_ids"), sort_keys=True) for _d, run in runs.values()}
        if len(ids) != 1:
            return "failed", "image ids differ inside the group (F18)"
        spans = [(ordered[0][1][1]["start"], ordered[-1][1][1]["end"])]
    voided = quiet.voided_groups(quiet_rows, [{"name": "g", "start": spans[0][0], "end": spans[0][1]}])
    if voided:
        return "void", "quiet-window hit or gap in the pair span"
    return None, None


def escalation_cause(directory: Path, run: dict, signatures) -> str | None:
    """AM5 item 3, one run: the cause when the run failed only through service events that are not a memory kill
    (the runner passed it, the instrument was within, it has service events, none of them is a memory kill, the
    container state records no OOM kill, and its failure record holds no host-interference signature); else None."""
    if run.get("verdict") != "passed" or run.get("instrument_verdict") != "within":
        return None
    events = service_events(directory)
    if not events or memory_killed(directory):
        return None
    state = directory / "services" / "state.json"
    if not state.is_file() or any((row or {}).get("oom_killed") for row in read_json(state).values()):
        return None
    if signatures.find_signature(directory) is not None:
        return None
    return "service events: " + ", ".join(sorted({f"{e.get('service')} {e.get('action')}" for e in events}))


def escalated_try(k, attempt_group, group, checker, quiet, quiet_rows, signatures) -> dict | None:
    """AM5 item 3, one try of a scrape pair: {cause, valid_sides} when both sides ran in the pair's order on the same
    images, the try is not void, and every failed side failed only as escalation_cause says; else None."""
    runs = attempt_group["runs"]
    if set(runs) != set(SIDES):
        return None
    ordered = sorted(runs.items(), key=lambda item: parse_utc(item[1][1]["start"]))
    if ordered[0][0] != first_side(k, group["first"]):
        return None
    if len({json.dumps(run.get("image_ids"), sort_keys=True) for _d, run in runs.values()}) != 1:
        return None
    causes, valid = [], []
    for side, (directory, run) in ordered:
        if run_failure(directory, run, checker, group["mode"]) is None:
            valid.append(side)
            continue
        cause = escalation_cause(directory, run, signatures)
        if cause is None:
            return None
        causes.append(f"{side}: {cause}")
    if not causes:
        return None
    if quiet.voided_groups(quiet_rows, [{"name": "g", "start": ordered[0][1][1]["start"], "end": ordered[-1][1][1]["end"]}]):
        return None
    return {"cause": "; ".join(causes), "valid_sides": sorted(valid)}


MEMORY_TRIES = 3  # AM6 item 3: design.json repeat.escalate, "a memory kill in three tries of one pair"


def memory_kill_only(directory: Path, run: dict, signatures) -> set | None:
    """AM6 item 3, one run: the services killed when the run failed only through memory kills at its limit (docker
    `oom`, exit 137 or exit 3; the restart of a killed service is part of it): the runner passed it, the instrument was
    within, every service event and every restart or OOM flag in the container state belongs to a killed service, and
    no host-interference signature is in its failure record; else None."""
    if run.get("verdict") != "passed" or run.get("instrument_verdict") != "within":
        return None
    killed = memory_killed(directory)
    if not killed:
        return None
    for event in service_events(directory):
        if event.get("service") not in killed:
            return None
        if event.get("action") == "die" and event.get("exit_code") not in (137, 3):
            return None
        if event.get("action") not in ("oom", "die", "start"):
            return None
    state = directory / "services" / "state.json"
    if not state.is_file():
        return None
    for service, row in read_json(state).items():
        if ((row or {}).get("restart_count") or (row or {}).get("oom_killed")) and service not in killed:
            return None
    if signatures.find_signature(directory) is not None:
        return None
    return killed


def memory_escalated_pair(k, by_try: dict, group, checker, quiet, quiet_rows, signatures) -> dict | None:
    """AM6 item 3, one pair: {kind, tries, side, services, cause, valid_sides} when the pair has exactly three tries
    (1, 2, 3), each failed, each with both sides in the pair's order on the same images and outside every void group,
    and in each the same side failed only through memory kills (memory_kill_only) while the other side was valid."""
    if sorted(by_try) != list(range(1, MEMORY_TRIES + 1)):
        return None
    failed_side, services, causes = None, set(), []
    for r in sorted(by_try):
        attempt_group = by_try[r]
        if attempt_group.get("status") != "failed":
            return None
        runs = attempt_group["runs"]
        if set(runs) != set(SIDES):
            return None
        ordered = sorted(runs.items(), key=lambda item: parse_utc(item[1][1]["start"]))
        if ordered[0][0] != first_side(k, group["first"]):
            return None
        if len({json.dumps(run.get("image_ids"), sort_keys=True) for _d, run in runs.values()}) != 1:
            return None
        if quiet.voided_groups(quiet_rows, [{"name": "g", "start": ordered[0][1][1]["start"], "end": ordered[-1][1][1]["end"]}]):
            return None
        bad = [side for side, (d, run) in ordered if run_failure(d, run, checker, group["mode"]) is not None]
        if len(bad) != 1 or (failed_side is not None and bad[0] != failed_side):
            return None
        failed_side = bad[0]
        directory, run = runs[failed_side]
        killed = memory_kill_only(directory, run, signatures)
        if killed is None:
            return None
        services |= killed
        causes.append(f"try {r} {failed_side}: " + ", ".join(f"{svc} killed at its memory limit" for svc in sorted(killed)))
    return {"kind": "memory", "try": MEMORY_TRIES, "tries": list(range(1, MEMORY_TRIES + 1)), "side": failed_side,
            "services": sorted(services), "cause": "; ".join(causes),
            "valid_sides": [side for side in SIDES if side != failed_side]}


# ---------------------------------------------------------------------------------------------------- statistics

def decide(values: dict[str, list[float]]) -> dict:
    out = {}
    for side in SIDES:
        series = [v for v in values.get(side, []) if v is not None]
        out[side] = {"values": series,
                     "median": statistics.median(series) if series else None,
                     "range": (max(series) - min(series)) if series else None}
    if out["go"]["median"] is None or out["java"]["median"] is None:
        out["verdict"] = "no data"
        return out
    diff = out["java"]["median"] - out["go"]["median"]
    noise = max(out["go"]["range"], out["java"]["range"])
    out["difference"] = diff
    out["noise"] = noise
    out["verdict"] = "difference" if abs(diff) > noise else "within noise"
    return out


def with_totals(d: dict) -> dict:
    """Counts (design statistics.errors_timeouts): per side also the sum and the per-run maximum of the used tries."""
    for side in SIDES:
        values = d[side]["values"]
        d[side]["sum"] = sum(values) if values else None
        d[side]["max"] = max(values) if values else None
    return d


def ols(points: list[tuple[float, float]]) -> dict:
    n = len(points)
    if n < 2:
        return {"slope": None, "intercept": None, "residuals": []}
    mx = sum(x for x, _ in points) / n
    my = sum(y for _, y in points) / n
    sxx = sum((x - mx) ** 2 for x, _ in points)
    if sxx == 0:
        return {"slope": None, "intercept": None, "residuals": []}
    slope = sum((x - mx) * (y - my) for x, y in points) / sxx
    intercept = my - slope * mx
    return {"slope": slope, "intercept": intercept,
            "residuals": [[x, y - (intercept + slope * x)] for x, y in points]}


def results(evidence: Path, prereg: dict, used: dict, checker, calibration: dict, ledger: list,
            escalated: dict | None = None, tries: dict | None = None) -> dict:
    groups = groups_of(prereg)
    escalated, tries = escalated or {}, tries or {}
    out: dict = {"open": {}, "idle": {}, "fit": {}, "scrape": {}, "startup": {},
                 "calibration": calibration, "attempts": ledger}
    for cell in sorted(set(used) | set(escalated)):
        pairs = used.get(cell, {})
        mode = groups[cell]["mode"]
        per_pair = {}
        chosen_runs = {k: chosen["runs"] for k, chosen in pairs.items()}
        for k, info in (escalated.get(cell) or {}).items():
            # the valid side of an escalated pair: its run in the pair's first try (AM6 item 4, Go's fit)
            first = tries[cell][k][min(tries[cell][k])]["runs"]
            chosen_runs[k] = {side: first[side] for side in info.get("valid_sides", []) if side in first}
        for k, runs in sorted(chosen_runs.items()):
            if mode == "open":
                per_pair[k] = {side: open_figures(d, r, checker) for side, (d, r) in runs.items()}
            elif mode == "idle":
                per_pair[k] = {side: idle_figures(d, r) for side, (d, r) in runs.items()}
            elif mode == "scrape":
                per_pair[k] = {side: scrape_figures(d) for side, (d, r) in runs.items()}
            else:
                d, r = runs["startup"]
                per_pair[k] = startup_figures(d, r, mode)
        body = {"per_pair": {str(k): v for k, v in per_pair.items()}, "tables": tables(mode, per_pair)}
        if mode in ("open", "idle"):
            body["memory_limits_mib"] = memory_limits(chosen_runs)
        if mode == "service":
            # AM3 recommendation (G4): repetitions ready at the first poll (their time is an upper bound)
            body["first_poll"] = {side: {"ready_on_first_poll": sum(1 for sides in per_pair.values()
                                                                    if (sides.get(side) or {}).get("ready_on_first_poll")),
                                         "repetitions": sum(1 for sides in per_pair.values() if side in sides)}
                                  for side in SIDES}
        if mode == "scrape":
            body["descriptive"] = descriptive_runs(tries.get(cell, {}), checker, mode)
        memory_pairs = {k: v for k, v in (escalated.get(cell) or {}).items() if v.get("kind") == "memory"}
        if memory_pairs:
            body["descriptive_memory"] = memory_runs(tries.get(cell, {}), memory_pairs)
        if cell in escalated:
            # AM5 item 3, AM6 item 4: the decision rule needs every pair on both sides; with escalated pairs there is no verdict
            n = groups[cell]["pairs"]
            valid = {side: sum(1 for k in range(n) if k in pairs or side in escalated[cell].get(k, {}).get("valid_sides", []))
                     for side in SIDES}
            note = "not decided: escalated, " + ", ".join(f"{valid[side]} of {n} {SIDE_NAME[side]} pairs valid"
                                                          for side in SIDES if valid[side] < n)
            body["escalated"] = {str(k): v for k, v in sorted(escalated[cell].items())}
            body["valid_pairs"] = valid
            body["verdict"] = note
            for d in body["tables"].values():
                d.pop("difference", None)
                d.pop("noise", None)
                d["verdict"] = note
        out[{"open": "open", "idle": "idle", "scrape": "scrape"}.get(mode, "startup")][cell] = body
    idle_cells = sorted((c for c, g in groups.items() if g["mode"] == "idle"), key=level_key)
    n_idle = max((groups[c]["pairs"] for c in idle_cells), default=0)
    out["fit"] = memory_fit(out["idle"], idle_cells, n_idle)
    return json.loads(json.dumps(out, sort_keys=True))


LIMITED = ("control-api", "gateway-a", "gateway-b")


def memory_limits(chosen_runs: dict) -> dict:
    """Per side and service, the memory limits in MiB the used runs' containers had
    (verified_stack HostConfig.Memory, which check_run_against_prereg holds to prereg.json), sorted and distinct."""
    out = {side: {svc: set() for svc in LIMITED} for side in SIDES}
    for runs in chosen_runs.values():
        for side, (_d, run) in runs.items():
            if side not in SIDES:
                continue
            for svc in LIMITED:
                value = (((run.get("verified_stack") or {}).get(svc) or {}).get("HostConfig") or {}).get("Memory")
                if value:
                    out[side][svc].add(value / MIB)
    return {side: {svc: sorted(v) for svc, v in by_svc.items()} for side, by_svc in out.items()}


def limit_group(body: dict, side: str) -> str | None:
    """The memory-limit group of an idle cell on one side: "gateways <MiB>, control-api <MiB>", or None when the
    cell's used runs had more than one limit for a service."""
    lim = (body.get("memory_limits_mib") or {}).get(side) or {}
    gw = sorted(set(lim.get("gateway-a", [])) | set(lim.get("gateway-b", [])))
    ca = lim.get("control-api", [])
    if len(gw) != 1 or len(ca) != 1:
        return None
    return f"gateways {gw[0]:g} MiB, control-api {ca[0]:g} MiB"


def hold_end_ns(directory: Path) -> int | None:
    if (directory / HOLD).is_file():
        return int(read_json(directory / HOLD)["hold_until_ns"])
    path = directory / "loadgen" / "summary.json"
    if path.is_file() and read_json(path).get("sessions_closing_ns"):
        return int(read_json(path)["sessions_closing_ns"])
    return None


def memory_runs(by_pair: dict, memory_pairs: dict) -> dict:
    """AM6 item 4 (descriptive): every run of the failing side in the cell, for each service killed in an escalated
    pair: its memory limit, the largest sampled memory.current and memory.peak, memory.current at the end of the hold
    when the service was not killed, and the seconds from the run's start to each OOM kill."""
    sides = {v["side"] for v in memory_pairs.values()}
    services = sorted({svc for v in memory_pairs.values() for svc in v["services"]})
    out = {}
    for k, by_try in sorted(by_pair.items()):
        for r, group in sorted(by_try.items()):
            for side, (directory, run) in sorted(group["runs"].items()):
                if side not in sides or not (directory / "samplers" / "cgroup.csv.gz").is_file():
                    continue
                rows = cgroup_rows(directory)
                start_ns = ((parse_utc(run["start"]) - datetime(1970, 1, 1, tzinfo=timezone.utc)) // timedelta(microseconds=1)) * 1000
                end_ns = hold_end_ns(directory)
                entry = {"pair": k, "try": r, "side": side, "try_status": group.get("status") or "failed", "services": {}}
                for svc in services:
                    series_ = rows.get(svc) or []
                    kills = [(int(e["time_ns"]) - start_ns) / 1e9 for e in service_events(directory)
                             if e.get("service") == svc and e.get("action") == "oom"]
                    entry["services"][svc] = {
                        "limit": (((run.get("verified_stack") or {}).get(svc) or {}).get("HostConfig") or {}).get("Memory"),
                        "max_memory_current": max((x["memory_current"] for x in series_), default=None),
                        "max_memory_peak": max((x["memory_peak"] for x in series_ if x["memory_peak"] is not None), default=None),
                        "memory_current_at_hold_end": (last_row_at(series_, end_ns)["memory_current"]
                                                       if series_ and end_ns is not None and not kills else None),
                        "oom_s_from_start": kills,
                    }
                out[str(run.get("label") or directory.name)] = entry
    return out


def series(per_pair: dict, path) -> dict[str, list]:
    values = {side: [] for side in SIDES}
    for _k, sides in sorted(per_pair.items()):
        for side in SIDES:
            node = sides.get(side)
            for part in path:
                node = node.get(part) if isinstance(node, dict) else None
            values[side].append(node)
    return values


def tables(mode: str, per_pair: dict) -> dict:
    stats = {}
    if mode == "open":
        for name in ("receipt", "ack"):
            for window in ("warmup", "steady"):
                for p in PCT:
                    stats[f"{name}.{window}.{p}"] = decide(series(per_pair, ("latency", f"{name}.{window}", p)))
        for window in ("warmup", "steady"):
            for key in ("timeouts", "submitted", "receipt_less_failures"):
                stats[f"{key}.{window}"] = with_totals(decide(series(per_pair, ("counts", window, key))))
            # AM3 recommendation (G3): errors by kind per window and side; a kind a run did not report counts 0
            kinds = sorted({kind for sides in per_pair.values() for fig in sides.values()
                            for kind in fig["counts"][window]["errors"]})
            for kind in kinds:
                values = series(per_pair, ("counts", window, "errors", kind))
                stats[f"errors.{window}.{kind}"] = with_totals(decide({side: [0 if v is None else v for v in values[side]]
                                                                       for side in SIDES}))
        for service in APP:
            for key in ("idle_memory_mean", "idle_rss_kib_mean", "load_memory_mean", "load_memory_max",
                        "memory_peak_at_steady_end", "load_rss_kib_mean", "cpu_s_per_1000_acks"):
                stats[f"{service}.{key}"] = decide(series(per_pair, ("resources", service, key)))
    elif mode == "idle":
        stats["gateways_memory_end"] = decide(series(per_pair, ("gateways_memory_end",)))
        stats["gateways_cpu_per_s"] = decide(series(per_pair, ("gateways_cpu_per_s",)))
        stats["control_api_memory_end"] = decide(series(per_pair, ("control_api_memory_end",)))
        for gateway in GATEWAYS:
            stats[f"{gateway}.memory_end"] = decide(series(per_pair, ("per_gateway", gateway, "memory_end")))
            stats[f"{gateway}.cpu_per_s"] = decide(series(per_pair, ("per_gateway", gateway, "cpu_per_s")))
    elif mode == "scrape":
        for service in ("dispatcher",) + GATEWAYS:
            for key in ("control", "scrape", "delta_cpu_per_s"):
                stats[f"{service}.{key}"] = decide(series(per_pair, (service, key)))
        stats["errors"] = decide(series(per_pair, ("errors",)))
        endpoints = sorted({e for sides in per_pair.values() for fig in sides.values() for e in fig["endpoints"]})
        for endpoint in endpoints:
            stats[f"{endpoint}.errors"] = decide(series(per_pair, ("endpoints", endpoint, "errors")))
            stats[f"{endpoint}.response_ms_median"] = decide(series(per_pair, ("endpoints", endpoint, "response_ms_median")))
    elif mode == "service":
        for key in ("started_at_to_ready_ms", "start_call_to_ready_ms"):
            stats[key] = decide(series(per_pair, (key,)))
    else:
        for key in ("submit_to_succeeded_ms", "all_ready_to_succeeded_ms"):
            stats[key] = decide(series(per_pair, (key,)))
    return stats


def fit_points(cell_figs: list, target: str) -> list:
    points = []
    for fig in cell_figs:
        if target == "gateways":
            points.append((fig["sessions"], fig["gateways_memory_end"]))
        elif target == "control-api":
            points.append((fig["sessions"], fig["control_api_memory_end"]))
        else:
            g = fig["per_gateway"][target]
            points.append((g["sessions"], g["memory_end"]))
    return sorted(points)


def memory_fit(idle: dict, idle_cells: list | None = None, pairs_n: int | None = None) -> dict:
    """Per side and pair: OLS of gateway memory (summed, and each gateway) and control-api memory on sessions. The
    fit needs every preregistered idle count in every pair (AM6 item 4): a side with a pair that lacks a count (an
    escalated pair) is not decided, and its fits go to `descriptive` (every pair, on the counts it has)."""
    cells = idle_cells if idle_cells is not None else sorted(idle, key=level_key)
    pairs = [str(k) for k in range(pairs_n)] if pairs_n is not None else \
        sorted({k for cell in idle.values() for k in cell["per_pair"]}, key=int)
    complete = {side: all(((idle.get(c) or {}).get("per_pair", {}).get(k) or {}).get(side) is not None
                          for c in cells for k in pairs) for side in SIDES}
    out = {}
    for target in ("gateways", "gateway-a", "gateway-b", "control-api"):
        slopes = {side: [] for side in SIDES}
        intercepts = {side: [] for side in SIDES}
        fits, descriptive = {}, {}
        for k in pairs:
            for side in SIDES:
                figs = [fig for c in cells if (fig := ((idle.get(c) or {}).get("per_pair", {}).get(k) or {}).get(side)) is not None]
                fit = ols(fit_points(figs, target))
                if complete[side]:
                    fits.setdefault(k, {})[side] = fit
                    slopes[side].append(fit["slope"])
                    intercepts[side].append(fit["intercept"])
                else:
                    descriptive.setdefault(side, {})[k] = dict(fit, counts=[f["sessions"] for f in figs], points=len(figs))
        body = {"per_pair": fits, "slope": decide(slopes), "intercept": decide(intercepts),
                "by_limit": fits_by_limit(idle, cells, pairs, target)}
        if not all(complete.values()):
            note = "not decided: escalated, " + ", ".join(
                f"{SIDE_NAME[side]} fit needs every idle count in every pair" for side in SIDES if not complete[side])
            for key in ("slope", "intercept"):
                d = body[key]
                d.pop("difference", None)
                d.pop("noise", None)
                d["verdict"] = note
                for side in SIDES:
                    if not complete[side]:
                        d[side] = {"values": [], "median": None, "range": None, "not_decided": True}
            body["descriptive"] = descriptive
        out[target] = body
    return out


def fits_by_limit(idle: dict, cells: list, pairs: list, target: str) -> dict:
    """Descriptive, no verdict uses it: the idle counts ran at different memory limits (prereg overrides), and
    the Java images size the heap as a percentage of the container limit, so the preregistered fit mixes limits.
    Per limit group (of two idle counts or more) and side: the least squares of each pair that has every count of the
    group (the completeness rule of the preregistered fit), with the median and range over those pairs."""
    out: dict = {}
    for side in SIDES:
        groups: dict = {}
        for c in cells:
            label = limit_group(idle.get(c) or {}, side)
            if label is not None:
                groups.setdefault(label, []).append(c)
        for label, group_cells in groups.items():
            slopes, intercepts, counts = [], [], {}
            for k in pairs:
                figs = [fig for c in group_cells
                        if (fig := ((idle.get(c) or {}).get("per_pair", {}).get(k) or {}).get(side)) is not None]
                fit = ols(fit_points(figs, target)) if len(figs) == len(group_cells) >= 2 else {"slope": None}
                if fit["slope"] is None:
                    continue
                slopes.append(fit["slope"])
                intercepts.append(fit["intercept"])
                counts[k] = [f["sessions"] for f in figs]
            if not slopes:
                continue
            out.setdefault(label, {})[side] = {
                "cells": group_cells, "pairs": len(slopes), "counts": counts,
                "slope": {"values": slopes, "median": statistics.median(slopes), "range": max(slopes) - min(slopes)},
                "intercept": {"values": intercepts, "median": statistics.median(intercepts),
                              "range": max(intercepts) - min(intercepts)}}
    return out


# ---------------------------------------------------------------------------------------------------- window records

def check_hostyield(evidence: Path, problems: Problems) -> None:
    window = evidence / "window"
    files = sorted(window.glob("hostyield-*.jsonl"))
    if not files:
        problems.add("window: no hostyield summary")
    statement = (read_json(window / "window.json").get("background_load") if (window / "window.json").is_file() else None)
    for path in files:
        rows = read_jsonl(path)
        if not rows:
            problems.add(f"{path.name}: empty")
            continue
        times = [parse_utc(r["utc"]) for r in rows]
        for left, right in zip(times, times[1:]):
            if (right - left).total_seconds() > YIELD_GAP_S:
                problems.add(f"{path.name}: yield checks {left.isoformat()} and {right.isoformat()} more than 5 min 30 s apart")
        if (times[-1] - times[0]).total_seconds() > YIELD_MAX_S:
            problems.add(f"{path.name}: yield checks span more than 4 hours")
        last = rows[-1]
        yielded = (last.get("other_build_lock_free") is True and last.get("gpu_lock_free") is True
                   and last.get("other_worker_idle") is True and int(last.get("other_containers") or 0) == 0)
        if not yielded and not statement:
            problems.add(f"{path.name}: host not yielded at the last check and no background-load statement")


def check_window(evidence: Path, problems: Problems) -> None:
    """I5: every attempt started inside a segment (segment_start .. segment_end in window/events.jsonl); each segment
    has its own yield summary, whose last check precedes the segment's start, and its own quiet-window summary; the
    shared :candidate tags were the same after the window as before (P4-4 rule)."""
    window = evidence / "window"
    doc = read_json(window / "window.json") if (window / "window.json").is_file() else {}
    if doc.get("wp") != "P4-5":
        problems.add(f"window.json: wp {doc.get('wp')!r}")
    if not doc.get("marker_deleted"):
        problems.add("window.json: the host marker's deletion is not recorded")
    tags = doc.get("shared_tags") if isinstance(doc.get("shared_tags"), dict) else {}
    if not isinstance(tags.get("before"), dict) or tags.get("after") != tags.get("before"):
        problems.add("window.json: shared tags after differ from before (or are not recorded)")
    events = read_jsonl(window / "events.jsonl")
    segments = []
    open_seg = None
    for row in events:
        if row.get("event") == "segment_start":
            if open_seg is not None:
                problems.add(f"events: segment {open_seg[0]} has no segment_end before {row.get('segment')} starts")
            open_seg = (str(row.get("segment")), parse_utc(row["utc"]))
        elif row.get("event") == "segment_end":
            if open_seg is None or str(row.get("segment")) != open_seg[0]:
                problems.add(f"events: segment_end {row.get('segment')} without its segment_start")
                continue
            segments.append((open_seg[0], open_seg[1], parse_utc(row["utc"])))
            open_seg = None
    if open_seg is not None:
        problems.add(f"events: segment {open_seg[0]} has no segment_end")
    if not segments:
        problems.add("events: no segment")
    check_marker_events(events, segments, problems)
    for name, start, _end in segments:
        rows = read_jsonl(window / f"hostyield-{name}.jsonl")
        if not rows:
            problems.add(f"segment {name}: no window/hostyield-{name}.jsonl")
        elif parse_utc(rows[-1]["utc"]) > start:
            problems.add(f"segment {name}: the last yield check is after the segment started")
        if not (window / f"quiet-{name}.jsonl").is_file():
            problems.add(f"segment {name}: no window/quiet-{name}.jsonl")
    for sub in ("calibration", "runs"):
        for directory, run in attempts(evidence, sub):
            try:
                begun = parse_utc(run.get("start"))
            except (TypeError, ValueError):
                problems.add(f"{sub}/{directory.name}: no start time")
                continue
            if not any(a <= begun <= b for _n, a, b in segments):
                problems.add(f"{sub}/{directory.name}: started outside every segment of the window")


def check_marker_events(events: list, segments: list, problems: Problems) -> None:
    """Host marker rules (a), (d) from window/events.jsonl: every segment runs under a marker written before it starts,
    not deleted before it ends, whose `until` covers its end; the marker is deleted after the last segment and not
    written again; every recorded set of shared tags after a segment equals the set before the window."""
    timeline = [(parse_utc(r["utc"]), r) for r in events if r.get("event") in ("marker", "marker_deleted")]
    for name, start, end in segments:
        live = None
        for t, row in timeline:
            if t > end:
                break
            if row["event"] == "marker" and t <= start:
                live = row
            elif row["event"] == "marker_deleted" and (live is not None or t > start):
                live = None if t <= start else "deleted"
        if not isinstance(live, dict):
            problems.add(f"segment {name}: no host marker covers it (written before its start, kept to its end)")
            continue
        until = (live.get("value") or {}).get("until")
        try:
            if parse_utc(until) < end:
                problems.add(f"segment {name}: host marker until {until} is before the segment's end")
        except (TypeError, ValueError):
            problems.add(f"segment {name}: host marker until {until!r} is not a UTC time")
    if segments:
        last_end = max(end for _n, _s, end in segments)
        after = [row["event"] for t, row in timeline if t >= last_end]
        if "marker_deleted" not in after or after[-1] != "marker_deleted":
            problems.add("events: the host marker is not deleted after the last segment")
    before = next((r.get("value") for r in events if r.get("event") == "tags_before"), None)
    for r in events:
        if r.get("event") == "tags_after" and r.get("value") != before:
            problems.add(f"events: shared tags at {r.get('utc')} differ from the ones before the window")


def quiet_summary(evidence: Path, problems: Problems) -> list[dict]:
    rows = []
    files = sorted((evidence / "window").glob("quiet-*.jsonl"))
    if not files:
        problems.add("window: no quiet-window summary")
    for path in files:
        rows.extend(read_jsonl(path))
    return rows


def calibration_cause(directory: Path, run: dict) -> str | None:
    """None when a calibration attempt held its level, else why not, in words (memory kills named first)."""
    killed = memory_killed(directory)
    parts = []
    if run.get("verdict") != "passed":
        parts.append(failure_text(run))
    elif run.get("instrument_verdict") != "within":
        parts.append(f"instrument_verdict {run.get('instrument_verdict')}")
    timeouts = loadgen_timeouts(directory)
    if timeouts:
        parts.append(f"{timeouts} timeouts")
    if killed:
        parts.append(", ".join(f"{service} killed at or exited on its memory limit" for service in sorted(killed)))
    other = sorted({f"{e.get('service')} {e.get('action')}" for e in service_events(directory)
                    if e.get("service") not in killed})
    if other:
        parts.append("service events: " + ", ".join(other))
    return "; ".join(parts) or None


def loadgen_timeouts(directory: Path) -> int:
    """Timeouts over the load generator's windows (design: a calibration run holds only with none)."""
    path = directory / "loadgen" / "summary.json"
    if not path.is_file():
        return 0
    windows = read_json(path).get("windows") or {}
    return sum(int(((w or {}).get("counts") or {}).get("timeouts") or 0) for w in windows.values())


def step_limits(step: dict) -> tuple[int, int]:
    return int(step.get("gateway_mem_limit_mib") or LAB_MIB), int(step.get("control_api_mem_limit_mib") or LAB_MIB)


def check_calibration(evidence: Path, prereg: dict, problems: Problems) -> tuple[dict, list]:
    """Checks the memory steps (P4-5 AM1 item 2) and returns (results["calibration"], ledger entries) (AM3 items 2, 3)."""
    steps = read_jsonl(evidence / "window" / "cal-steps.jsonl")
    published = {run.get("label"): (d, run) for d, run in attempts(evidence, "calibration")}
    for directory, run in attempts(evidence, "calibration"):
        if run.get("label") != directory.name:
            problems.add(f"calibration/{directory.name}: run.json label {run.get('label')}")
    listed = {s.get("label") for s in steps}
    entries: list = []
    for label, (directory, run) in sorted(published.items(), key=lambda item: str(item[0])):
        if not CAL_RE.match(str(label)):
            problems.add(f"calibration/{label}: not a p4-5-cal- label")
        if label not in listed:
            problems.add(f"calibration/{label}: not in cal-steps.jsonl")
            cause = calibration_cause(directory, run)
            entries.append({"kind": "calibration", "group": None, "pair": None, "try": None, "side": run.get("side"),
                            "labels": [label], "status": "calibration not held" if cause else "calibration held",
                            "cause": "not in cal-steps.jsonl" + (f"; {cause}" if cause else "")})
    by_cell: dict = {}
    for step in steps:
        if step.get("label") not in published:
            problems.add(f"cal-steps: {step.get('label')} is not published")
            continue
        by_cell.setdefault(step["cell"], []).append(step)
    levels: dict = {}
    java_not_held: list = []
    for cell, rows in sorted(by_cell.items()):
        rows.sort(key=lambda s: (int(s["step"]), s["side"]))
        if step_limits(rows[0]) != (LAB_MIB, LAB_MIB):
            problems.add(f"cal {cell}: the first step is not at the lab's {LAB_MIB} MiB limits")
        check_rates(cell, rows, published, prereg, problems)
        previous = None
        ordered = []
        for step in rows:
            g, c = step_limits(step)
            if g > 1024 or c > 1024:
                problems.add(f"cal {cell} step {step['step']}: limit above 1024 MiB (escalate)")
            directory, run = published[step["label"]]
            killed = memory_killed(directory)
            cause = calibration_cause(directory, run)
            held = cause is None
            if bool(step.get("held")) != held:
                problems.add(f"cal {step['label']}: cal-steps says held={step.get('held')}, raw says {held}")
            if run.get("side") not in (None, step["side"]):
                problems.add(f"cal {step['label']}: run.json side {run.get('side')}, cal-steps says {step['side']}")
            if previous is not None and int(step["step"]) > int(previous["step"]):
                pg, pc = step_limits(previous)
                if g < pg or c < pc:
                    problems.add(f"cal {cell} step {step['step']}: a limit went down")
                prev_killed = set()
                for other in rows:
                    if other["step"] == previous["step"]:
                        prev_killed |= memory_killed(published[other["label"]][0])
                if g > pg and not (prev_killed & set(GATEWAYS)):
                    problems.add(f"cal {cell} step {step['step']}: gateway limit raised without a gateway memory kill")
                if c > pc and "control-api" not in prev_killed:
                    problems.add(f"cal {cell} step {step['step']}: control-api limit raised without a control-api memory kill")
                if g - pg not in (0, STEP_MIB) or c - pc not in (0, STEP_MIB):
                    problems.add(f"cal {cell} step {step['step']}: a step other than 64 MiB")
            previous = step
            row = {"step": int(step["step"]), "side": step["side"], "labels": [step["label"]], "rate": step.get("rate"),
                   "gateway_mem_limit_mib": g, "control_api_mem_limit_mib": c, "held": held,
                   "memory_killed": sorted(killed), "cause": cause}
            ordered.append(row)
            entries.append({"kind": "calibration", "group": cell, "pair": None, "try": int(step["step"]),
                            "side": step["side"], "labels": [step["label"]],
                            "status": "calibration held" if held else "calibration not held",
                            "cause": cause or f"held at gateways {g} MiB, control-api {c} MiB"})
            if step["side"] == "java" and c == LAB_MIB and "control-api" in killed:
                java_not_held.append({"level": cell, "labels": [step["label"]]})
        level = {"steps": ordered, "used": None, "smallest_held": {}}
        spec = (prereg.get("cells") or {}).get(cell)
        last = rows[-1]
        if spec is not None and isinstance(spec.get("overrides"), dict):
            want = {"gateway_mem_limit_mib": last.get("gateway_mem_limit_mib"),
                    "control_api_mem_limit_mib": last.get("control_api_mem_limit_mib")}
            want = {key: value for key, value in want.items() if value not in (None, LAB_MIB)}
            if spec["overrides"] != want:
                problems.add(f"cal {cell}: prereg overrides {spec['overrides']} are not the held step's {want}")
            if not all(s.get("held") for s in rows if s["step"] == last["step"]) or {s["side"] for s in rows if s["step"] == last["step"]} != set(SIDES):
                problems.add(f"cal {cell}: the last step did not hold on both sides")
        if spec is not None:
            limits = spec.get("limits") or {}
            try:
                gateways = {int(limits[g]["memory"]) // MIB for g in GATEWAYS}
                control = int(limits["control-api"]["memory"]) // MIB
            except (KeyError, TypeError, ValueError):
                problems.add(f"cal {cell}: prereg.json limits have no gateway or control-api memory")
            else:
                if len(gateways) != 1:
                    problems.add(f"cal {cell}: prereg.json gateway memory limits differ ({sorted(gateways)})")
                level["used"] = {"gateway_mem_limit_mib": min(gateways), "control_api_mem_limit_mib": control}
                if (min(gateways), control) != step_limits(last):
                    problems.add(f"cal {cell}: prereg.json limits {min(gateways)}/{control} MiB are not the last step's "
                                 f"{step_limits(last)[0]}/{step_limits(last)[1]} MiB")
        for side in SIDES:
            mine = [r for r in ordered if r["side"] == side]
            level["smallest_held"][side] = {}
            for key, services in (("gateway_mem_limit_mib", set(GATEWAYS)), ("control_api_mem_limit_mib", {"control-api"})):
                values = [r[key] for r in mine if r["held"]]
                if not values:
                    level["smallest_held"][side][key] = {"mib": None, "upper_bound": None}
                    continue
                smallest = min(values)
                tried_lower = any(r[key] == smallest - STEP_MIB and services & set(r["memory_killed"]) for r in mine)
                level["smallest_held"][side][key] = {"mib": smallest, "upper_bound": not tried_lower}
        levels[cell] = level
    return {"levels": levels, "java_control_api_not_held_at_lab": java_not_held}, entries


def check_rates(cell: str, rows: list, published: dict, prereg: dict, problems: Problems) -> None:
    """design.json calibration: an open level starts at its preregistered start rate; the rate changes only by
    halving, after a step in which a run did not hold on timeouts or sender lag with no memory kill; the counted cell
    runs at the rate of the step the level was taken at."""
    spec = (prereg.get("cells") or {}).get(cell) or {}
    params = spec.get("parameters") or {}
    if params.get("mode") != "open":
        return
    levels = ((prereg.get("design") or {}).get("calibration") or {}).get("open_levels") or {}
    start = (levels.get(str(params.get("sessions"))) or {}).get("start_rate")
    if start is None or float(rows[0].get("rate") or 0) != float(start):
        problems.add(f"cal {cell}: the first step's rate {rows[0].get('rate')} is not the start rate {start}")
    by_step: dict = {}
    for row in rows:
        by_step.setdefault(int(row["step"]), []).append(row)
    steps = sorted(by_step)
    for before, after in zip(steps, steps[1:]):
        rates = {float(r.get("rate") or 0) for r in by_step[before]}, {float(r.get("rate") or 0) for r in by_step[after]}
        if len(rates[0]) != 1 or len(rates[1]) != 1:
            problems.add(f"cal {cell} step {after}: more than one rate in a step")
            continue
        old, new = rates[0].pop(), rates[1].pop()
        if new == old:
            continue
        killed = set().union(*(memory_killed(published[r["label"]][0]) for r in by_step[before]))
        rate_failure = any(loadgen_timeouts(published[r["label"]][0]) or
                           published[r["label"]][1].get("instrument_verdict") == "beyond" for r in by_step[before])
        if new != old / 2 or killed or not rate_failure:
            problems.add(f"cal {cell} step {after}: rate {old} -> {new} is not a halving after a rate failure")
    last_rate = float(rows[-1].get("rate") or 0)
    if params.get("rate") is not None and float(params["rate"]) != last_rate:
        problems.add(f"cal {cell}: prereg.json rate {params['rate']} is not the rate the level held at ({last_rate})")


def memory_killed(directory: Path) -> set[str]:
    killed = set()
    for event in service_events(directory):
        if event.get("action") == "oom" or (event.get("action") == "die" and event.get("exit_code") in (137, 3)):
            killed.add(event.get("service"))
    return killed


# ---------------------------------------------------------------------------------------------------- attempts (AM3 items 3, 4)

def short(text) -> str:
    return str(text)[:12] if text else "none"


def superseded_entries(evidence: Path, prereg: dict, digest: str, problems: Problems) -> list:
    """One entry per superseded try: attempts on other code or under another preregistration (Common rules, AM4
    item 2). An earlier preregistration is published as superseded/prereg/<its SHA-256>.json (AM4 item 1)."""
    base = evidence / "superseded"
    files = {}
    for path in sorted((base / "prereg").glob("*")) if (base / "prereg").is_dir() else []:
        digest_of_file = sha256(path)
        if path.name != f"{digest_of_file}.json":
            problems.add(f"superseded/prereg/{path.name}: name is not the file's SHA-256 ({digest_of_file})")
        files[digest_of_file] = f"prereg/{path.name}"
    for path in sorted(base.glob("*.json")) if base.is_dir() else []:
        problems.add(f"superseded/{path.name}: an earlier preregistration belongs in superseded/prereg/<SHA-256>.json")
    grouped: dict = {}
    for directory, run in attempts(evidence, "superseded"):
        label = str(run.get("label") or directory.name)
        if label != directory.name:
            problems.add(f"superseded/{directory.name}: run.json label {label}")
        reasons = []
        if run.get("fingerprint") != prereg.get("fingerprint"):
            reasons.append(f"recorded on code {short(run.get('fingerprint'))}, preregistered code is {short(prereg.get('fingerprint'))}")
        if run.get("prereg_sha256") and run.get("prereg_sha256") != digest:
            reasons.append(f"belongs to preregistration {short(run.get('prereg_sha256'))}, not prereg.json")
        if not reasons:
            problems.add(f"superseded/{label}: recorded on the preregistered code under prereg.json; it is not superseded")
            reasons.append("not superseded (problem)")
        if CAL_RE.match(label):
            key = ("calibration " + label, None, None)
        else:
            cell, k, r, _variant = cell_of(label)
            key = (cell, k, r) if cell is not None else ("? " + label, None, None)
            if cell is None:
                problems.add(f"superseded/{label}: not a P4-5 label")
        entry = grouped.setdefault(key, {"kind": "superseded", "group": key[0], "pair": key[1], "try": key[2],
                                         "side": None, "labels": [], "status": "superseded", "causes": set(),
                                         "prereg_sha256": set()})
        entry["labels"].append(label)
        entry["causes"].update(reasons)
        entry["prereg_sha256"].add(run.get("prereg_sha256"))
    out = []
    for entry in grouped.values():
        prereg_ids = sorted(entry.pop("prereg_sha256"), key=str)
        entry["prereg_sha256"] = prereg_ids[0] if len(prereg_ids) == 1 else prereg_ids
        entry["prereg_file"] = files.get(entry["prereg_sha256"]) if isinstance(entry["prereg_sha256"], str) else None
        for prereg_id in prereg_ids:
            if prereg_id and prereg_id != digest and prereg_id not in files:
                problems.add(f"superseded {', '.join(sorted(entry['labels']))}: preregistration {prereg_id} is not "
                             f"published as superseded/prereg/{prereg_id}.json")
        entry["cause"] = "; ".join(sorted(entry.pop("causes")))
        entry["labels"].sort()
        out.append(entry)
    return out


def used_sides_of(group: dict, r: int, by_try: dict, escalated_pair: dict | None) -> list:
    """The sides whose runs in this try feed the tables: both sides of the used try (a
    start-to-readyz attempt holds both sides' repetitions), the valid sides of an escalated pair's first try (results:
    "the valid side of an escalated pair: its run in the pair's first try"), none otherwise."""
    if group.get("status") == "used":
        return list(SIDES)
    if escalated_pair is not None and r == min(by_try):
        return sorted(side for side in escalated_pair.get("valid_sides", []) if side in group["runs"])
    return []


def counted_entries(tries: dict, stray: list, escalated: dict | None = None) -> list:
    escalated = escalated or {}
    out = []
    for cell, pairs in tries.items():
        for k, by_try in pairs.items():
            for r, group in by_try.items():
                labels = sorted(str(run.get("label") or d.name) for d, run in group["runs"].values())
                out.append({"kind": "counted", "group": cell, "pair": k, "try": r, "side": None, "labels": labels,
                            "status": group.get("status") or "failed", "cause": group.get("cause") or "not decided",
                            "used_sides": used_sides_of(group, r, by_try, (escalated.get(cell) or {}).get(k))})
    for directory, run, cause in stray:
        out.append({"kind": "counted", "group": None, "pair": None, "try": None, "side": run.get("side"),
                    "labels": [str(run.get("label") or directory.name)], "status": "failed", "cause": cause,
                    "used_sides": []})
    return out


def sort_ledger(entries: list) -> list:
    for e in entries:
        e.setdefault("used_sides", [])
    return sorted(entries, key=lambda e: (KIND_ORDER[e["kind"]], str(e["group"]), -1 if e["pair"] is None else e["pair"],
                                          -1 if e["try"] is None else e["try"], str(e["side"]), e["labels"]))


def check_try_numbers(ledger: list, problems: Problems) -> None:
    """Counted and superseded tries of a pair are numbered 1..n, so a try missing from the evidence shows."""
    numbers: dict = {}
    for e in ledger:
        if e["kind"] in ("counted", "superseded") and e["pair"] is not None and e["try"] is not None \
                and not str(e["group"]).startswith(("?", "calibration")):
            numbers.setdefault((str(e["group"]), e["pair"]), set()).add(e["try"])
    for (cell, k), found in sorted(numbers.items()):
        if sorted(found) != list(range(1, len(found) + 1)):
            problems.add(f"{cell} pair {k}: tries {sorted(found)} are not 1..n (an attempt is missing from the evidence)")


def check_used_sides(res: dict, problems: Problems) -> None:
    """Every side of every pair in the per-pair figures comes from exactly one counted try whose ledger entry
    lists that side in used_sides, and every side a ledger entry lists is in the figures."""
    figures = set()
    for group in ("open", "idle", "scrape", "startup"):
        for cell, body in (res.get(group) or {}).items():
            for k, sides in (body.get("per_pair") or {}).items():
                figures |= {(cell, int(k), side) for side in sides if side in SIDES}
    listed: dict = {}
    for e in res.get("attempts") or []:
        if e["kind"] != "counted":
            if e.get("used_sides"):
                problems.add(f"results['attempts']: {e['labels']} is {e['kind']} but lists used sides {e['used_sides']}")
            continue
        for side in e.get("used_sides") or []:
            listed.setdefault((e["group"], e["pair"], side), []).append(e["try"])
    for key in sorted(figures | set(listed), key=str):
        tries_ = listed.get(key, [])
        if key not in figures:
            problems.add(f"results['attempts']: {key[0]} pair {key[1]} try {tries_} lists {key[2]} as used, the figures have no such side")
        elif len(tries_) != 1:
            problems.add(f"results['attempts']: {key[0]} pair {key[1]} {key[2]} figures come from {len(tries_)} tries with used_sides")


def check_attempt_ledger(evidence: Path, ledger: list, problems: Problems) -> None:
    """AM3 item 4: every p4-5- attempt directory, ledger line and manifest line has an entry in results["attempts"]."""
    listed = {label for entry in ledger for label in entry["labels"]}
    for entry in ledger:
        if entry["status"] not in STATUSES:
            problems.add(f"results['attempts']: {entry['labels']} has status {entry['status']!r}")

    def accounted(label: str) -> bool:
        m = REP_RE.match(label)
        return label in listed or bool(m and m.group("attempt") in listed)

    for sub in ("calibration", "runs", "superseded"):
        base = evidence / sub
        if not base.is_dir():
            continue
        for directory in sorted(p for p in base.iterdir() if p.is_dir()):
            if directory.name.startswith(PREFIX) and directory.name not in listed:
                problems.add(f"results['attempts']: {sub}/{directory.name} (attempt directory) is missing")
    for path in sorted(evidence.rglob("ledger.jsonl")):
        for row in read_jsonl(path):
            label = str(row.get("label") or "")
            if label.startswith(PREFIX) and not accounted(label):
                problems.add(f"results['attempts']: {label} (ledger line in {path.relative_to(evidence)}) is missing")
    manifest = evidence / "window" / "manifest.jsonl"
    if not manifest.is_file():
        problems.add("window/manifest.jsonl: missing")
    for row in read_jsonl(manifest):
        label = str(row.get("label") or "")
        if label.startswith(PREFIX) and not accounted(label):
            problems.add(f"results['attempts']: {label} (window/manifest.jsonl line) is missing")


# ---------------------------------------------------------------------------------------------------- main

def escalation_items(escalated: dict) -> str:
    """The amendment items a cell's escalated pairs come under: AM5 item 3 for service events, AM6 item 3 for memory."""
    items = {"service events": "AM5 item 3", "memory": "AM6 item 3"}
    return ", ".join(sorted({items[v["kind"]] for v in escalated.values()}))


def render_readme(res: dict) -> str:
    lines = ["# P4-5 open loop, resources, start to /readyz: Go against Java", "",
             "Generated by check.py --render from the raw files; check.py recomputes every number.", ""]
    for group in ("open", "idle", "scrape", "startup"):
        for cell, body in sorted(res.get(group, {}).items()):
            lines.append(f"## {cell}")
            lines.append("")
            lines.append("| statistic | Go median | Go range | Java median | Java range | Java - Go | verdict |")
            lines.append("|---|---|---|---|---|---|---|")
            for name, d in sorted(body["tables"].items()):
                lines.append(f"| {name} | {fmt(d['go']['median'])} | {fmt(d['go']['range'])} | {fmt(d['java']['median'])} | "
                             f"{fmt(d['java']['range'])} | {fmt(d.get('difference'))} | {d['verdict']} |")
            lines.append("")
            if "escalated" in body:
                lines.append(f"{cell}: {body['verdict']} ({escalation_items(body['escalated'])}). Escalated pairs: " + "; ".join(
                    f"pair {k} try {v['try']}: {v['cause']}" for k, v in sorted(body["escalated"].items(), key=lambda kv: int(kv[0]))))
                lines.append("")
            if "descriptive" in body:
                lines += render_descriptive(cell, body["descriptive"])
    for cell, body in sorted(res.get("startup", {}).items()):
        if "first_poll" in body:
            lines.append(f"- {cell}: ready at the first poll (time is an upper bound): " + ", ".join(
                f"{side} {v['ready_on_first_poll']} of {v['repetitions']}" for side, v in sorted(body["first_poll"].items())))
            lines.append("")
    cal = res.get("calibration") or {}
    lines += ["## Calibration (memory steps)", "",
              "| level | step | side | labels | rate | gateways MiB | control-api MiB | held | killed at memory limit | cause |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for cell, level in sorted((cal.get("levels") or {}).items()):
        for row in level["steps"]:
            lines.append(f"| {cell} | {row['step']} | {row['side']} | {', '.join(row['labels'])} | {fmt(row['rate'])} | "
                         f"{row['gateway_mem_limit_mib']} | {row['control_api_mem_limit_mib']} | {row['held']} | "
                         f"{', '.join(row['memory_killed']) or '-'} | {row['cause'] or '-'} |")
    lines += ["", "| level | used gateways MiB | used control-api MiB | side | smallest held gateways MiB | smallest held control-api MiB |",
              "|---|---|---|---|---|---|"]
    not_held = counted_not_held(res)
    for cell, level in sorted((cal.get("levels") or {}).items()):
        used = level.get("used") or {}
        for side in SIDES:
            small = level["smallest_held"].get(side) or {}
            def bound(key):
                if (cell, side, key) in not_held:
                    return not_held[(cell, side, key)]
                v = small.get(key) or {}
                return "-" if v.get("mib") is None else f"{'<= ' if v.get('upper_bound') else ''}{v['mib']}"
            lines.append(f"| {cell} | {fmt(used.get('gateway_mem_limit_mib'))} | {fmt(used.get('control_api_mem_limit_mib'))} | "
                         f"{side} | {bound('gateway_mem_limit_mib')} | {bound('control_api_mem_limit_mib')} |")
    lines.append("")
    lab = cal.get("java_control_api_not_held_at_lab") or []
    lines.append("Java control-api not held at the lab's 256 MiB: " +
                 ("; ".join(f"{row['level']} ({', '.join(row['labels'])})" for row in lab) if lab else "none"))
    lines += ["", "## Attempts", "", "| kind | group | pair | try | side | labels | status | used sides | cause |",
              "|---|---|---|---|---|---|---|---|---|"]
    for e in res.get("attempts") or []:
        lines.append(f"| {e['kind']} | {fmt(e['group'])} | {fmt(e['pair'])} | {fmt(e['try'])} | {fmt(e['side'])} | "
                     f"{', '.join(e['labels'])} | {e['status']} | {', '.join(e.get('used_sides') or []) or '-'} | {e['cause']}"
                     + (f" (superseded/{e['prereg_file']})" if e.get("prereg_file") else "") + " |")
    lines.append("")
    lines += fit_limit_lines(res)
    lines += fit_descriptive_lines(res)
    for cell, body in sorted(res.get("idle", {}).items(), key=lambda kv: level_key(kv[0])):
        if body.get("descriptive_memory"):
            lines += memory_runs_lines(cell, body["descriptive_memory"])
    lines.append("")
    for target, body in sorted(res.get("fit", {}).items()):
        lines.append(f"## memory per session: {target}")
        lines.append("")
        for key in ("slope", "intercept"):
            d = body[key]
            lines.append(f"- {key}: Go {fmt(d['go']['median'])} (range {fmt(d['go']['range'])}), Java {fmt(d['java']['median'])} "
                         f"(range {fmt(d['java']['range'])}): {d['verdict']}")
        lines.append("")
    return "\n".join(lines) + "\n"


def render_descriptive(cell: str, runs: dict) -> list:
    lines = [f"### {cell}: descriptive figures of failed and valid runs (no verdict uses them)", "",
             "| run | pair | try | side | run failure | service | window | samples | mean CPU | max CPU | samples >= 0.95 | counter resets |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for label, e in sorted(runs.items()):
        for service, by_window in sorted((e.get("cpu") or {}).items()):
            for window, c in sorted(by_window.items()):
                lines.append(f"| {label} | {e['pair']} | {e['try']} | {e['side']} | {e['run_failure'] or 'valid'} | {service} | "
                             f"{window} | {c['samples']} | {fmt(c['mean'])} | {fmt(c['max'])} | {c['at_or_above_0_95']} | "
                             f"{c['counter_resets']} |")
    lines += ["", "| run | endpoint | requests | answered | errors | first error s | median ms, all requests | "
              "median ms, answered only | max ms, answered only |", "|---|---|---|---|---|---|---|---|---|"]
    for label, e in sorted(runs.items()):
        for endpoint, d in sorted((e.get("endpoints") or {}).items()):
            lines.append(f"| {label} | {endpoint} | {d['requests']} | {d['answered']} | {d['errors']} | {fmt(d['first_error_s'])} | "
                         f"{fmt(d['response_ms_median_all'])} | {fmt(d['response_ms_median'])} | {fmt(d['response_ms_max'])} |")
    lines += ["", "| run | service | action | exit code | window | seconds from scrape start |", "|---|---|---|---|---|---|"]
    for label, e in sorted(runs.items()):
        for ev in e.get("service_events") or []:
            lines.append(f"| {label} | {ev['service']} | {ev['action']} | {fmt(ev['exit_code'])} | {ev['window']} | "
                         f"{fmt(ev['offset_s'])} |")
    lines.append("")
    return lines


# ---------------------------------------------------------------------------------------------------- P4-5.md blocks

DOC_BLOCKS = ("open-steady", "warmup", "errors", "resources", "fit", "limits", "idle-cpu", "closewatch", "startup")
DOC_REL = Path("docs") / "java-port" / "phase4" / "P4-5.md"


def doc_marks(name: str) -> tuple[str, str]:
    return f"<!-- p4-5:{name} begin -->", f"<!-- p4-5:{name} end -->"


def num(value, scale: float = 1.0) -> str:
    return "-" if value is None else fmt(value / scale)


def med_range(d: dict, side: str, scale: float = 1.0) -> str:
    return f"{num(d[side]['median'], scale)} ({num(d[side]['range'], scale)})"


def stat_cells(d: dict, scale: float = 1.0) -> str:
    return (f"{med_range(d, 'go', scale)} | {med_range(d, 'java', scale)} | {num(d.get('difference'), scale)} | "
            f"{d['verdict']}")


def level_key(cell: str) -> int:
    tail = cell.rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else 0


STAT_HEAD = "Go median (range) | Java median (range) | Java − Go | verdict"
MEMORY_STATS = {"idle_memory_mean": MIB, "load_memory_mean": MIB, "load_memory_max": MIB,
                "memory_peak_at_steady_end": MIB, "idle_rss_kib_mean": 1024, "load_rss_kib_mean": 1024,
                "cpu_s_per_1000_acks": 1}


def doc_blocks(res: dict) -> dict:
    """The result blocks of docs/java-port/phase4/P4-5.md (markdown, one per DOC_BLOCKS name), from results.json."""
    out = {}
    open_cells = sorted(res.get("open", {}), key=level_key)
    lines = ["Milliseconds; median and range over the used pairs.", "",
             f"| level | latency | percentile | {STAT_HEAD} |", "|---|---|---|---|---|---|---|"]
    for cell in open_cells:
        t = res["open"][cell]["tables"]
        for name in ("receipt", "ack"):
            for pct in PCT:
                lines.append(f"| {cell} | {name} | {pct} | {stat_cells(t[f'{name}.steady.{pct}'], 1000)} |")
    out["open-steady"] = lines
    lines = ["Milliseconds; first 60 s of intended send times against the steady window, medians over the used pairs; "
             "the verdict compares Java and Go in the first 60 s.", "",
             "| level | latency | percentile | Go first 60 s (range) | Go steady | Java first 60 s (range) | Java steady | "
             "Java − Go first 60 s | verdict |", "|---|---|---|---|---|---|---|---|---|"]
    for cell in open_cells:
        t = res["open"][cell]["tables"]
        for name in ("receipt", "ack"):
            for pct in PCT:
                w, st = t[f"{name}.warmup.{pct}"], t[f"{name}.steady.{pct}"]
                lines.append(f"| {cell} | {name} | {pct} | {med_range(w, 'go', 1000)} | {num(st['go']['median'], 1000)} | "
                             f"{med_range(w, 'java', 1000)} | {num(st['java']['median'], 1000)} | "
                             f"{num(w.get('difference'), 1000)} | {w['verdict']} |")
    out["warmup"] = lines
    lines = ["Counts per run; median (sum over the used pairs, largest run).", "",
             "| level | window | statistic | Go median (sum, max) | Java median (sum, max) | Java − Go | verdict |",
             "|---|---|---|---|---|---|---|"]
    for cell in open_cells:
        t = res["open"][cell]["tables"]
        for name, d in sorted(t.items()):
            parts = name.split(".")
            if parts[0] not in ("timeouts", "submitted", "receipt_less_failures", "errors"):
                continue
            window = parts[1] if parts[0] != "errors" else parts[1]
            stat = parts[0] if parts[0] != "errors" else "errors " + ".".join(parts[2:])
            lines.append(f"| {cell} | {window} | {stat} | {num(d['go']['median'])} ({num(d['go'].get('sum'))}, "
                         f"{num(d['go'].get('max'))}) | {num(d['java']['median'])} ({num(d['java'].get('sum'))}, "
                         f"{num(d['java'].get('max'))}) | {num(d.get('difference'))} | {d['verdict']} |")
    out["errors"] = lines
    lines = ["Memory in MiB (memory.current; RSS of the service's main process), CPU in seconds per 1,000 acknowledged "
             "commands in the steady window. Memory limits of the used runs (prereg.json, the same on both sides): " +
             "; ".join(f"{cell} {limits_text(res['open'][cell], 'go')}" for cell in open_cells) + ".", "",
             f"| level | service | statistic | {STAT_HEAD} |", "|---|---|---|---|---|---|---|"]
    for cell in open_cells:
        t = res["open"][cell]["tables"]
        for service in APP:
            for key, scale in MEMORY_STATS.items():
                d = t.get(f"{service}.{key}")
                if d is not None:
                    lines.append(f"| {cell} | {service} | {key} | {stat_cells(d, scale)} |")
    out["resources"] = lines
    lines = ["Least squares per side and pair of memory.current at the end of the 60 s hold against the sessions held; "
             "slope in KiB per session, intercept in MiB, median and range over the pairs; largest residual in MiB.", "",
             f"| memory of | coefficient | {STAT_HEAD} |", "|---|---|---|---|---|---|"]
    for target, body in sorted(res.get("fit", {}).items()):
        lines.append(f"| {target} | slope | {stat_cells(body['slope'], 1024)} |")
        lines.append(f"| {target} | intercept | {stat_cells(body['intercept'], MIB)} |")
        worst = {side: max((abs(r[1]) for fits in body["per_pair"].values() for r in (fits.get(side) or {}).get("residuals", [])),
                           default=None) for side in SIDES}
        lines.append(f"| {target} | largest residual | {num(worst['go'], MIB)} | {num(worst['java'], MIB)} | - | - |")
    lines += fit_limit_lines(res)
    lines += fit_descriptive_lines(res)
    for cell, body in sorted(res.get("idle", {}).items(), key=lambda kv: level_key(kv[0])):
        if body.get("descriptive_memory"):
            lines += memory_runs_lines(cell, body["descriptive_memory"])
    out["fit"] = lines
    cal = res.get("calibration") or {}
    not_held = counted_not_held(res)
    lines = ["| level | gateways MiB used | control-api MiB used | Go smallest held (gateways / control-api) | "
             "Java smallest held (gateways / control-api) |", "|---|---|---|---|---|"]
    for cell, level in sorted((cal.get("levels") or {}).items(), key=lambda kv: (kv[0].split("-")[0] != "open", level_key(kv[0]))):
        used = level.get("used") or {}
        cells = []
        for side in SIDES:
            small = level["smallest_held"].get(side) or {}
            def bound(key):
                if (cell, side, key) in not_held:
                    return not_held[(cell, side, key)]
                v = small.get(key) or {}
                return "-" if v.get("mib") is None else f"{'≤ ' if v.get('upper_bound') else ''}{v['mib']}"
            cells.append(f"{bound('gateway_mem_limit_mib')} / {bound('control_api_mem_limit_mib')}")
        lines.append(f"| {cell} | {num(used.get('gateway_mem_limit_mib'))} | {num(used.get('control_api_mem_limit_mib'))} | "
                     f"{cells[0]} | {cells[1]} |")
    lab = cal.get("java_control_api_not_held_at_lab") or []
    lines += ["", "Java control-api not held at the lab's 256 MiB in calibration: " +
              ("; ".join(f"{row['level']} ({', '.join(row['labels'])})" for row in lab) if lab else "none") + "."]
    for group in ("open", "idle", "scrape"):
        for cell, body in sorted((res.get(group) or {}).items()):
            runs = body.get("descriptive_memory") or {}
            for svc in sorted({svc for e in runs.values() for svc in e["services"]}):
                killed = sum(1 for e in runs.values() if e["services"][svc]["oom_s_from_start"])
                side = next(iter({e["side"] for e in runs.values()}))
                lines.append(f"In counted runs (AM6): {cell} {SIDE_NAME[side]} {svc} killed at its preregistered limit "
                             f"in {killed} of {len(runs)} runs.")
    out["limits"] = lines
    lines = ["Gateway CPU in seconds per second over the 60 s hold; memory in MiB at the end of the hold.", "",
             f"| idle sessions | statistic | {STAT_HEAD} |", "|---|---|---|---|---|---|"]
    for cell in sorted(res.get("idle", {}), key=level_key):
        t = res["idle"][cell]["tables"]
        for key, scale in (("gateways_cpu_per_s", 1), ("gateway-a.cpu_per_s", 1), ("gateway-b.cpu_per_s", 1),
                           ("gateways_memory_end", MIB), ("control_api_memory_end", MIB)):
            if key in t:
                lines.append(f"| {level_key(cell)} | {key} | {stat_cells(t[key], scale)} |")
    out["idle-cpu"] = lines
    lines = []
    for cell, body in sorted(res.get("scrape", {}).items()):
        t = body["tables"]
        if "verdict" in body:
            lines += [f"Verdict: {body['verdict']} (AM5 item 3); the per-pair figures below are from the used pairs only.", ""]
        lines += ["CPU in seconds per second per window (scrape minus control is the CloseWatch cost); errors per run.", "",
                  f"| statistic | {STAT_HEAD} |", "|---|---|---|---|---|"]
        for service in ("dispatcher",) + GATEWAYS:
            for key in ("control", "scrape", "delta_cpu_per_s"):
                lines.append(f"| {service} {key} | {stat_cells(t[f'{service}.{key}'])} |")
        lines.append(f"| errors | {stat_cells(t['errors'])} |")
        runs = body.get("descriptive") or {}
        if runs:
            lines += ["", "Descriptive figures of failed and valid runs (no verdict uses them): CPU samples in the scrape "
                      "window (one per sampling interval), errors over all six endpoints, dispatcher exits.", "",
                      "| run | side | status | dispatcher CPU mean / max | samples ≥ 0.95 CPU of all samples: dispatcher, "
                      "gateway-a, gateway-b | errors | dispatcher exits |", "|---|---|---|---|---|---|---|"]
            for label, e in sorted(runs.items()):
                cpu = e.get("cpu") or {}
                d = (cpu.get("dispatcher") or {}).get("scrape") or {}
                sat = ", ".join(f"{c.get('at_or_above_0_95', '-')}/{c.get('samples', '-')}"
                                for c in (((cpu.get(svc) or {}).get("scrape") or {}) for svc in ("dispatcher",) + GATEWAYS))
                errors = sum(x["errors"] for x in (e.get("endpoints") or {}).values())
                exits = sum(1 for ev in e.get("service_events") or [] if ev["service"] == "dispatcher" and ev["action"] == "die")
                lines.append(f"| {label} | {e['side']} | {'valid' if not e.get('run_failure') else 'failed'} | "
                             f"{num(d.get('mean'))} / {num(d.get('max'))} | {sat} | {errors} | {exits} |")
            lines += ["", "Per endpoint over all runs of a side: requests answered (status 200 inside the 1 s deadline) "
                      "of those sent; the median over the runs of each run's median response time, once over every "
                      "request sent (a timed-out request counted at its end, about 1,000 ms) and once over the answered "
                      "requests only.", "",
                      "| endpoint | side | answered of sent | errors | median of run medians, all requests, ms | "
                      "median of run medians, answered only, ms |", "|---|---|---|---|---|---|"]
            endpoints = sorted({name for e in runs.values() for name in (e.get("endpoints") or {})})
            for name in endpoints:
                for side in SIDES:
                    mine = [e["endpoints"][name] for e in runs.values() if e["side"] == side and name in (e.get("endpoints") or {})]
                    meds = [m["response_ms_median"] for m in mine if m["response_ms_median"] is not None]
                    alls = [m["response_ms_median_all"] for m in mine if m["response_ms_median_all"] is not None]
                    lines.append(f"| {name} | {SIDE_NAME[side]} | {sum(m['answered'] for m in mine)} of "
                                 f"{sum(m['requests'] for m in mine)} | {sum(m['errors'] for m in mine)} | "
                                 f"{num(statistics.median(alls)) if alls else '-'} | {num(statistics.median(meds)) if meds else '-'} |")
    out["closewatch"] = lines
    lines = ["Milliseconds; median and range over the used pairs.", "",
             f"| group | statistic | {STAT_HEAD} |", "|---|---|---|---|---|---|"]
    for cell, body in sorted(res.get("startup", {}).items()):
        for key, d in sorted(body["tables"].items()):
            lines.append(f"| {cell} | {key} | {stat_cells(d)} |")
    polls = [f"{cell}: " + ", ".join(f"{SIDE_NAME[side]} {v['ready_on_first_poll']} of {v['repetitions']}"
                                     for side, v in sorted(body["first_poll"].items()))
             for cell, body in sorted(res.get("startup", {}).items()) if "first_poll" in body]
    if polls:
        lines += ["", "Ready at the first poll (the time is then an upper bound): " + "; ".join(polls) + "."]
    out["startup"] = lines
    return {name: "\n".join([doc_marks(name)[0], *out[name], doc_marks(name)[1]]) for name in DOC_BLOCKS}


LIMIT_KEY = {"control-api": "control_api_mem_limit_mib", "gateway-a": "gateway_mem_limit_mib",
             "gateway-b": "gateway_mem_limit_mib"}


def counted_not_held(res: dict) -> dict:
    """AM6 item 5: {(cell, side, limit key): text} for a service killed at its limit in a pair escalated by memory;
    the smallest limit that held is then above the preregistered one in counted runs, whatever calibration found."""
    out = {}
    for group in ("open", "idle", "scrape"):
        for cell, body in (res.get(group) or {}).items():
            for info in (body.get("escalated") or {}).values():
                if info.get("kind") != "memory":
                    continue
                used = (((res.get("calibration") or {}).get("levels") or {}).get(cell) or {}).get("used") or {}
                for svc in info["services"]:
                    key = LIMIT_KEY.get(svc)
                    if key:
                        out[(cell, info["side"], key)] = f"> {used.get(key)} in counted runs (held once in calibration)"
    return out


def limits_text(body: dict, side: str) -> str:
    lim = (body.get("memory_limits_mib") or {}).get(side) or {}
    gw = sorted(set(lim.get("gateway-a", [])) | set(lim.get("gateway-b", [])))
    return (f"gateways {'/'.join(f'{v:g}' for v in gw) or '-'} MiB, "
            f"control-api {'/'.join(f'{v:g}' for v in lim.get('control-api', [])) or '-'} MiB")


def fit_limit_lines(res: dict) -> list:
    """The memory limits each idle count ran at, per side, and the fits within each limit group (descriptive)."""
    idle = res.get("idle") or {}
    lines = ["", "Memory limits of the used runs at each idle count (prereg.json overrides; the fit above mixes them, and "
             "the Java images size the heap as a percentage of the container limit):", "",
             "| idle sessions | Go limits | Java limits |", "|---|---|---|"]
    for cell in sorted(idle, key=level_key):
        lines.append(f"| {level_key(cell)} | {limits_text(idle[cell], 'go')} | {limits_text(idle[cell], 'java')} |")
    rows = []
    for target, body in sorted((res.get("fit") or {}).items()):
        for label, by_side in sorted((body.get("by_limit") or {}).items()):
            for side, d in sorted(by_side.items()):
                rows.append(f"| {target} | {label} | {SIDE_NAME[side]} | {', '.join(str(level_key(c)) for c in d['cells'])} | "
                            f"{', '.join(sorted(d['counts'], key=int))} | "
                            f"{num(d['slope']['median'], 1024)} ({num(d['slope']['range'], 1024)}) | "
                            f"{num(d['intercept']['median'], MIB)} ({num(d['intercept']['range'], MIB)}) |")
    if rows:
        lines += ["", "Descriptive figures (no verdict uses them): the same least squares within each memory-limit group, "
                  "per pair that has every idle count of the group, median (range) over those pairs; slope in KiB per "
                  "session, intercept in MiB. A fit on two counts has no residual.", "",
                  "| memory of | limits | side | idle counts | pairs | slope | intercept |", "|---|---|---|---|---|---|---|"] + rows
    return lines


def fit_descriptive_lines(res: dict) -> list:
    """AM6 item 4: the fits of a side that is not decided, per pair on the idle counts the pair has (descriptive)."""
    lines = []
    for target, body in sorted(res.get("fit", {}).items()):
        for side, fits in sorted((body.get("descriptive") or {}).items()):
            if not lines:
                lines = ["", "Descriptive figures (AM6 item 4; no verdict uses them): the per-pair fits of the side that is "
                         "not decided, on the idle counts each pair has (a pair escalated at one count has one point less).",
                         "", "| memory of | side | pair | counts | slope KiB per session | intercept MiB | largest residual MiB |",
                         "|---|---|---|---|---|---|---|"]
            for k, fit in sorted(fits.items(), key=lambda kv: int(kv[0])):
                worst = max((abs(r[1]) for r in fit.get("residuals") or []), default=None)
                lines.append(f"| {target} | {side} | {k} | {', '.join(str(c) for c in fit['counts'])} | "
                             f"{num(fit['slope'], 1024)} | {num(fit['intercept'], MIB)} | {num(worst, MIB)} |")
    return lines


def memory_runs_lines(cell: str, runs: dict) -> list:
    lines = ["", f"Descriptive figures (AM6 item 4): every {cell} run of the side whose pairs escalated by memory; MiB, "
             "seconds from the run's start to each OOM kill.", "",
             "| run | pair | try | try status | service | limit | largest memory.current | largest memory.peak | "
             "memory.current at hold end | OOM kill at s |", "|---|---|---|---|---|---|---|---|---|---|"]
    for label, e in sorted(runs.items()):
        for svc, v in sorted(e["services"].items()):
            lines.append(f"| {label} | {e['pair']} | {e['try']} | {e['try_status']} | {svc} | {num(v['limit'], MIB)} | "
                         f"{num(v['max_memory_current'], MIB)} | {num(v['max_memory_peak'], MIB)} | "
                         f"{num(v['memory_current_at_hold_end'], MIB)} | {', '.join(f'{t:.1f}' for t in v['oom_s_from_start']) or '-'} |")
    return lines


def doc_path(evidence: Path) -> Path | None:
    """P4-5.md when the evidence directory sits in the repository (docs/evidence/<dir>), else None (a fixture)."""
    if len(evidence.parents) >= 3 and evidence.parents[0].name == "evidence" and (evidence.parents[2] / "java").is_dir():
        return evidence.parents[2] / DOC_REL
    return None


def check_doc(evidence: Path, res: dict, problems: Problems) -> None:
    path = doc_path(evidence)
    if path is None:
        return
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    for name, block in doc_blocks(res).items():
        begin, end = doc_marks(name)
        i, j = text.find(begin), text.find(end)
        if i < 0 or j < 0 or text[i:j + len(end)] != block:
            problems.add(f"{DOC_REL}: block {name} differs from the rendered block (check.py --render)")


def render_doc(evidence: Path, res: dict) -> None:
    path = doc_path(evidence)
    if path is None or not path.is_file():
        return
    text = path.read_text(encoding="utf-8")
    for name, block in doc_blocks(res).items():
        begin, end = doc_marks(name)
        i, j = text.find(begin), text.find(end)
        if i >= 0 and j >= 0:
            text = text[:i] + block + text[j + len(end):]
    path.write_text(text, encoding="utf-8")


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e12:
            return str(int(value))
        return f"{value:.4g}"
    return str(value)


def evaluate(evidence, compare_published: bool = True, private: str | None = None, require_private: bool = False,
             notes: list | None = None) -> tuple[list, dict | None]:
    """AM3 item 1: (problems, results) from the evidence directory alone; writes nothing (no bytecode either).
    With compare_published, results.json and README.md must equal the recomputed ones. AM7 item 4: the private
    rewrite check reads the configuration `private` names (default: the FRJ_PERF_PRIVATE environment variable) and
    runs when it is there; with require_private its absence is a problem. Its note is appended to `notes`."""
    evidence = Path(evidence).resolve()
    problems = Problems()
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        checker = load_module("p45_checker", evidence / "checker.py")
        quiet = load_module("p45_quiet", evidence / "quiet.py")
        signatures = (load_module("p45_lab_signatures", evidence / "lab_signatures.py")
                      if (evidence / "lab_signatures.py").is_file() else None)
    finally:
        sys.dont_write_bytecode = saved
    check_files(evidence, problems)
    check_copies(evidence, problems)
    rewrites = rewrite_records(evidence, problems)
    prereg, digest = check_prereg(evidence, problems, rewrites)
    check_rewrite_before(evidence, rewrites, prereg, problems)
    note = private_rewrite_check(evidence, rewrites, private if private is not None else os.environ.get("FRJ_PERF_PRIVATE"),
                                 require_private, problems)
    if notes is not None:
        notes.append(note)
    check_hostyield(evidence, problems)
    check_window(evidence, problems)
    check_records(evidence, problems)
    quiet_rows = quiet_summary(evidence, problems)
    calibration, cal_entries = check_calibration(evidence, prereg, problems)
    if signatures is None:
        problems.add("lab_signatures.py: missing (AM5 item 3 classifies host interference with it)")
    used, tries, stray, escalated = collect_groups(evidence, prereg, digest, checker, quiet, quiet_rows, problems,
                                                   signatures)
    ledger = sort_ledger(cal_entries + counted_entries(tries, stray, escalated)
                         + superseded_entries(evidence, prereg, digest, problems))
    check_attempt_ledger(evidence, ledger, problems)
    check_try_numbers(ledger, problems)
    try:
        res = results(evidence, prereg, used, checker, calibration, ledger, escalated, tries)
    except (OSError, ValueError, KeyError) as exc:
        problems.add(f"results: {type(exc).__name__}: {exc}")
        res = None
    if res is not None:
        check_used_sides(res, problems)
    if res is not None and compare_published:
        target = evidence / "results.json"
        if not target.is_file():
            problems.add("results.json: missing (run check.py --render)")
        elif target.read_text(encoding="utf-8") != results_text(res):
            problems.add("results.json: differs from the numbers recomputed from the raw files")
        elif not (evidence / "README.md").is_file() or (evidence / "README.md").read_text(encoding="utf-8") != render_readme(res):
            problems.add("README.md: differs from the rendered results")
        check_doc(evidence, res, problems)
    return list(problems), res


def results_text(res: dict) -> str:
    return json.dumps(res, indent=1, sort_keys=True) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", default=str(HERE))
    parser.add_argument("--render", action="store_true")
    parser.add_argument("--require-private", action="store_true",
                        help="fail when the private rewrite check (AM7 item 4, FRJ_PERF_PRIVATE) cannot run")
    args = parser.parse_args(argv)
    evidence = Path(args.evidence).resolve()
    notes: list = []
    problems, res = evaluate(evidence, compare_published=not args.render, require_private=args.require_private,
                             notes=notes)
    for line in notes:
        print(line, file=sys.stderr)
    if res is not None and args.render:
        (evidence / "results.json").write_text(results_text(res), encoding="utf-8")
        (evidence / "README.md").write_text(render_readme(res), encoding="utf-8")
        render_doc(evidence, res)
    for line in problems:
        print(line)
    print(f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
