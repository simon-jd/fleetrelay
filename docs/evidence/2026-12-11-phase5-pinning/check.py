#!/usr/bin/env python3
"""Check the P5-8 evidence (virtual-thread pinning: the same release-21 gateway jar on Java 21 and Java 25) and
recompute every published figure. The evidence-level run checks I1 to I6 (counted runs against prereg.json, every
attempt published once, figures and records, the two image sets, the exclusive window) and I7 (the positive
control), replays the calibration ledger against the procedure, and treats a JFR record whose retained span misses
the steady window as a failed run. The counted-run bookkeeping shared with P5-6 is loaded as `common`
(common.py next to this file once staged, else P58_COMMON).

  python3 -B check.py              every check; recompute and compare with results.json and the rendered blocks
  python3 -B check.py --write      recompute and write results.json and README.md (only when every check passes)
  python3 -B check.py --render     --write, and also the result blocks of docs/java-port/phase5/P5-8.md
  evaluate(evidence_dir, root=None, doc_path=None) -> (problems, results)   (another script's entry; writes nothing)

results.json holds, besides the tables: every attempt (counted halves, calibration, positive control, superseded,
records) with its kind, status and causes (never empty when not valid); attempt_counts; parameters (loads, cells,
threshold, settings SHA-256) and the measured rate per session; frames per level and runtime (counted level cells
and the held calibration recordings, top frame and first frame of this repository); provenance (fingerprint, git
commit, prereg and design SHA-256, gateway image ids, settings and shared-code SHA-256); window (segments, quiet
samples and hits, voided groups, host-yield checks, background load). A try's status is decided after the
quiet-window summary (P5-6's order): a void try followed by a valid one is a repeat, not a problem.

Layout (as P5-6, plus): pinning.jfc (the package's settings file); images-java21.json and images-java25.json (the
two variant image sets); window/pc.jsonl (one row per positive-control run: label, variant, when, exit_code, and the
run's pincontrol object) with calibration/<label>/ holding each run's own output; derived/<label>/<gateway>.pinned
.json.gz (`jfr print --json --events jdk.VirtualThreadPinned,jdk.JavaThreadStatistics` of the gateway's JFR record,
bound to it by SHA-256).

Invariants (contract P5-8): I1 to I6 as P5-6 with prefix p5-8-; I4 the two variants run the same jar (images.json
app_sha256 and app_jar_sha256 equal) and differ only in the gateway's runtime; I7 the positive control ran on both
images with the package's settings file and threshold, before preregistration and after the counted runs, and
showed the required events.
"""
from __future__ import annotations

import gzip
import functools
import importlib.machinery
import importlib.util
import json
import math
import os
import pathlib
import re
import subprocess
import sys
import zlib

HERE = pathlib.Path(__file__).resolve().parent
PACKAGE_PREFIX = "p5-8-"
GATEWAYS = ("gateway-a", "gateway-b")
COUNTED_LABEL = re.compile(r"^(p5-8-[a-z0-9]+-)(?:t(\d+)-)?p(\d+)-([ab])$")
CAL_LABEL = re.compile(r"^p5-8-cal-(l1|l3s\d)-(java21|java25)-s(\d+)-t(\d+)$")
PC_LABEL = re.compile(r"^p5-8-cal-pc-(java21|java25)-(pre|post)(?:-t(\d+))?$")
OWN_CODE = "dev.fleetrelay."
ZERO_SENTENCE = "no pinned event observed at this load and threshold"
ENTRY_SENTENCE = ("monitor-entry contention, which JEP 491 also removes, is not reported as a pinned event on "
                  "Java 21")
OBSERVATION_MARK = "shows what the recording sees: no event, the probe delayed"
JDK_NOTES_MARK = "rests on the JDK's implementation notes rather than on this observation"
HEARTBEAT = "jdk.JavaThreadStatistics"
PINNED = "jdk.VirtualThreadPinned"
HEARTBEAT_SLACK_NS = 1_500_000_000   # JFR flushes about once a second
QUIET_EDGE_SECONDS = 30              # a pair's span must have a quiet-window sample this near to either end
# what reading a run's raw records can raise when one is missing, cut short or malformed: that run failed
RECORD_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, EOFError, zlib.error)


def _load_path(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))  # also for a script without .py
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _common_path():
    if sys.argv[1:2] == ["--evaluate"]:
        return pathlib.Path(sys.argv[2]) / "common.py"
    staged = HERE / "common.py"
    if staged.is_file():
        return staged
    env = os.environ.get("P58_COMMON")
    if env:
        return pathlib.Path(env)
    raise SystemExit("common.py (P5-6's check.py) is missing next to this file; P58_COMMON names it elsewhere")


sys.dont_write_bytecode = True


class DeferredModule:
    """Import a tool on first use. Importing evaluate itself requires no evidence or repository."""
    def __init__(self, loader):
        self.load = functools.cache(loader)

    def __getattr__(self, name):
        return getattr(self.load(), name)


def load_common():
    if os.environ.get("P58_ROOT") and not os.environ.get("P56_ROOT"):
        os.environ["P56_ROOT"] = os.environ["P58_ROOT"]
    module = _load_path("p58_common", _common_path())
    original = module.record_problems

    def gateway_record_problems(directory, run, services=GATEWAYS):
        """Only the two gateways record GC logs and JFR."""
        return original(directory, run, services=services)

    module.record_problems = gateway_record_problems
    return module


common = DeferredModule(load_common)
prereg_tool = DeferredModule(lambda: _load_path("p58_make_prereg", HERE / "make-prereg.py"))
pincontrol = DeferredModule(lambda: _load_path("p58_pincontrol", common.ROOT / "java/perf/pincontrol"))


# --- pinned events ------------------------------------------------------------------------------------------------

def events_of(doc):
    events = ((doc or {}).get("recording") or {}).get("events")
    if not isinstance(events, list):
        raise ValueError("not the JSON of jfr print --json")
    return events


def retained_span(doc):
    """(first, last) heartbeat start times of the derived document, in epoch ns; ValueError without heartbeats."""
    beats = [pincontrol.epoch_ns(e["values"]["startTime"]) for e in events_of(doc) if e.get("type") == HEARTBEAT]
    if not beats:
        raise ValueError(f"no {HEARTBEAT} event: the recording's retained span is unknown")
    return min(beats), max(beats)


def span_problem(doc, start_wall_ns, end_wall_ns):
    """None when the record's retained span covers the steady window (no chunk dropped at its start, flushed to its
    end), else the reason (design calibration.jfr_capacity and repeat.failed)."""
    try:
        first, last = retained_span(doc)
    except ValueError as exc:
        return str(exc)
    if first > start_wall_ns + HEARTBEAT_SLACK_NS:
        return "JFR record lost events: its retained span starts after the steady window starts"
    if last < end_wall_ns - HEARTBEAT_SLACK_NS:
        return "JFR record ends before the steady window ends"
    return None


def nearest_rank(values, q):
    values = sorted(values)
    if not values:
        return None
    return values[max(0, math.ceil(q * len(values)) - 1)]


def pinned_figures(doc, start_wall_ns, end_wall_ns):
    """The steady window's pinned events of one gateway record: count, durations, top frames, reasons; and the
    count outside the window."""
    inside, outside = [], 0
    for event in events_of(doc):
        if event.get("type") != PINNED:
            continue
        start = pincontrol.epoch_ns((event.get("values") or {}).get("startTime"))
        if start_wall_ns <= start <= end_wall_ns:
            inside.append(event)
        else:
            outside += 1
    durations = [pincontrol.duration_ms((e.get("values") or {}).get("duration")) for e in inside]
    frames, own = {}, {}
    for event in inside:
        frame = pincontrol.top_frame(event) or "(no stack trace)"
        frames[frame] = frames.get(frame, 0) + 1
        mine = first_own_frame(event) or NO_OWN_FRAME
        own[mine] = own.get(mine, 0) + 1
    reasons = {}
    for event in inside:
        reason = (event.get("values") or {}).get("pinnedReason") or "(not recorded)"
        reasons[reason] = reasons.get(reason, 0) + 1
    return {"events": len(inside), "outside_window": outside,
            "total_ms": round(sum(durations), 6),
            "p99_ms": None if not durations else round(nearest_rank(durations, 0.99), 6),
            "durations_ms": sorted(round(d, 6) for d in durations), "top_frames": frames, "own_frames": own,
            "reasons": reasons}


NO_OWN_FRAME = "(no frame of this repository)"


def first_own_frame(event):
    """The first stack frame in this repository's code (dev.fleetrelay.), or None: a library or JDK top frame can
    hide the synchronized site of ours that holds the monitor (P5-8 gap P5-8-3)."""
    frames = ((event.get("values") or {}).get("stackTrace") or {}).get("frames") or []
    for frame in frames:
        name = pincontrol._frame_name(frame)
        if name.startswith(OWN_CODE):
            return name
    return None


def combine(per_gateway, acks):
    """Both gateways' figures as one run's pinned statistics (events per 1,000 acknowledged commands)."""
    durations = sorted(d for g in per_gateway.values() for d in g["durations_ms"])
    events = sum(g["events"] for g in per_gateway.values())
    frames, own = {}, {}
    for g in per_gateway.values():
        for frame, n in g["top_frames"].items():
            frames[frame] = frames.get(frame, 0) + n
        for frame, n in (g.get("own_frames") or {}).items():
            own[frame] = own.get(frame, 0) + n
    return {"events": events, "per_1000": round(events / acks * 1000, 6) if acks else None,
            "total_ms": round(sum(durations), 6), "p99_ms": nearest_rank(durations, 0.99),
            "outside_window": sum(g["outside_window"] for g in per_gateway.values()),
            "top_frames": frames, "own_frames": own, "by_gateway": {k: v["events"] for k, v in per_gateway.items()}}


def frame_owner(frame):
    if frame.startswith(OWN_CODE):
        return "this repository"
    if frame.startswith(("java.", "javax.", "jdk.", "sun.")):
        return "JDK"
    return "library"


def ranked_frames(figure_list, top=10, key="top_frames"):
    total = {}
    for figure in figure_list:
        for frame, n in (figure["pinned"].get(key) or {}).items():
            total[frame] = total.get(frame, 0) + n
    ranked = sorted(total.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
    return [{"frame": f, "count": n, "owner": frame_owner(f)} for f, n in ranked]


def frame_blocks(groups):
    """{group: {runs, top, first_own}} over each group's run figures: the top frame (first outside the JDK's
    parking code) and the first frame of this repository, each ranked by count."""
    return {name: {"runs": len(figs), "top": ranked_frames(figs), "first_own": ranked_frames(figs, key="own_frames")}
            for name, figs in sorted(groups.items())}


def counted_frame_groups(used, figures, cells):
    """{"<level cell>/<variant>": [figures]} of the used runs of the counted level cells (l1, l2, l3), each side
    under its own variant: the A/A and overhead cells are left out (P5-8 gap P5-8-3)."""
    out = {}
    for cell in ("l1", "l2", "l3"):
        variants = (cells.get(cell) or {}).get("variants") or {}
        for _pair, labels in sorted((used.get(cell) or {}).items()):
            for letter, label in sorted(labels.items()):
                if label in figures:
                    out.setdefault(f"{cell}/{variant_name(variants.get(letter))}", []).append(figures[label])
    return out


class UnreadableRecord(Exception):
    """publish.py could not print a run's JFR record: that run failed (the status in the window says the same)."""


def derived_pinned(evidence, label, gateway, run, directory):
    """The derived pinned-event document of one gateway record, bound to the stored record by SHA-256."""
    path = evidence / "derived" / label / f"{gateway}.pinned.json.gz"
    doc = json.loads(common.gunzip_one(path))
    item = run["jvm_records"][gateway]["jfr"]
    bound = doc.get("record") or {}
    if bound.get("sha256") != item["sha256"] or bound.get("gzip_sha256") != item["gzip_sha256"]:
        raise ValueError(f"{path.name}: not made from the stored record")
    if common.sha256_file(directory / run.get("jvm_records_dir", "jvm") / item["file"]) != item["gzip_sha256"]:
        raise ValueError(f"{path.name}: stored record changed")
    if doc.get("error"):
        raise UnreadableRecord(f"{gateway}: {doc['error']}")
    return doc.get("document") or doc


def gateway_recordings(evidence, directory, run, label, start, end):
    shift = common.wall_minus_mono(directory)
    per_gateway, problems = {}, []
    for gateway in GATEWAYS:
        doc = derived_pinned(evidence, label, gateway, run, directory)
        problem = span_problem(doc, start + shift, end + shift)
        if problem:
            problems.append(f"{gateway}: {problem}")
        per_gateway[gateway] = pinned_figures(doc, start + shift, end + shift)
    return per_gateway, problems


def raw_figures(directory, run):
    """The figures that need only the run's own files (no derived document): latency, context, the steady window.
    status.py calls this on the unpublished run, so a run whose sampler or histogram cannot be read is repeated
    inside the window. Raises one of RECORD_ERRORS for such a run."""
    warmup = int(run["parameters"]["warmup_seconds"])
    intervals = common.checker.read_hlog(directory / "loadgen" / "ack.hlog")
    ack = common.checker.figures(common.checker.merge_window(intervals, warmup, steady=True))
    if not ack["count"]:
        raise ValueError("no acknowledged command in the steady window")
    start, end = common.steady_bounds(directory)
    rows = common.cgroup_rows(directory)
    context = {}
    for gateway in GATEWAYS:
        series = rows.get(gateway) or []
        load = common.rows_between(series, start, end)
        context[gateway] = {
            "cpu_s_per_1000": round((common.value_at(series, end, "usage_usec")
                                     - common.value_at(series, start, "usage_usec")) / 1e6 / ack["count"] * 1000, 6),
            "memory_current_mean_mib": round(common.mean(r["memory_current"] for r in load) / common.MIB, 3)
            if load else None,
            "jfr_bytes": ((run.get("jvm_records") or {}).get(gateway, {}).get("jfr") or {}).get("bytes")}
    steady_s = (end - start) / 1e9
    sessions = (run.get("parameters") or {}).get("sessions")
    # the rate each session actually sent: acknowledged commands per second of the steady window, per session
    rate = (round(ack["count"] / steady_s / sessions, 6)
            if ack["count"] and steady_s > 0 and isinstance(sessions, int) and sessions > 0 else None)
    return {"latency": {"ack": ack}, "context": context, "bounds": (start, end),
            "load": {"steady_seconds": round(steady_s, 3), "sessions": sessions, "acked_per_session_per_s": rate}}


def run_figures(evidence, directory, run, label, raw=None):
    raw = dict(raw_figures(directory, run) if raw is None else raw)
    start, end = raw.pop("bounds")
    per_gateway, problems = gateway_recordings(evidence, directory, run, label, start, end)
    return dict(raw, pinned=combine(per_gateway, raw["latency"]["ack"]["count"]), per_gateway=per_gateway,
                record_problems=problems)


STATISTICS = [
    ("ack p99 ms", lambda f: f["latency"]["ack"]["p99"] / 1000.0),
    ("ack p99.9 ms", lambda f: f["latency"]["ack"]["p99.9"] / 1000.0),
    ("pinned events per 1000", lambda f: f["pinned"]["per_1000"]),
    ("pinned total ms", lambda f: f["pinned"]["total_ms"]),
    ("pinned p99 ms", lambda f: f["pinned"]["p99_ms"]),
]
OVERHEAD_STATISTICS = [
    ("ack p99 ms", lambda f: f["latency"]["ack"]["p99"] / 1000.0),
    ("ack p99.9 ms", lambda f: f["latency"]["ack"]["p99.9"] / 1000.0),
    ("gateway-a CPU s per 1000", lambda f: f["context"]["gateway-a"]["cpu_s_per_1000"]),
    ("gateway-a memory.current mean MiB", lambda f: f["context"]["gateway-a"]["memory_current_mean_mib"]),
    ("gateway-a JFR bytes", lambda f: f["context"]["gateway-a"]["jfr_bytes"]),
]


# --- invariants specific to P5-8 ----------------------------------------------------------------------------------

def images_problems(evidence, prereg):
    """I4: the two image sets are one java21/java25 pair of the same jar, and prereg.json names them."""
    out = []
    rows = {}
    for name in prereg_tool.VARIANTS:
        path = evidence / f"images-{name}.json"
        if not path.is_file():
            return [f"I4: {path.name} missing"]
        rows[name] = common.read_json(path)
        recorded = (prereg.get("images") or {}).get(name) or {}
        gateway = prereg_tool.gateway_record(rows[name])
        if recorded.get("gateway_image_id") != gateway["image_id"]:
            out.append(f"I4: prereg.json's {name} gateway image id differs from {path.name}")
    variants = _load_path("p58_variants", common.ROOT / "java/perf/variants.py")
    out += [f"I4: {p}" for p in prereg_tool.images_problems(rows["java21"], rows["java25"], variants)]
    return out


def pc_ledger_problems(rows, prereg, counted_last_end_utc=None):
    """I7: for each variant a positive control before preregistration (its label the one prereg.json names) and one
    after the last counted run, each showing the required events with the package's settings and threshold, on the
    gateway image the counted runs used. Earlier failed tries stay in the ledger (they do not count)."""
    out = []
    settings = prereg.get("settings") or {}
    for when in ("pre", "post"):
        last = prereg_tool.pc_rows(rows, when)
        for name in prereg_tool.VARIANTS:
            row = last.get(name)
            if row is None:
                out.append(f"I7: no positive control {when} on {name}")
                continue
            if not PC_LABEL.match(row.get("label", "")):
                out.append(f"I7: {row.get('label')}: not a positive-control label")
            image_id = ((prereg.get("images") or {}).get(name) or {}).get("gateway_image_id")
            out += [f"I7: {p}" for p in prereg_tool.pc_problems(row, name, image_id, settings.get("sha256"),
                                                               settings.get("threshold"))]
            if when == "pre" and (prereg.get("positive_control_pre") or {}).get(name) != row.get("label"):
                out.append(f"I7: prereg.json does not name {row.get('label')} as the {name} control before it")
            if when == "post" and counted_last_end_utc and str(row.get("start_utc", "")) < counted_last_end_utc:
                out.append(f"I7: {row.get('label')} started before the last counted run ended")
    return out


# results["attempts"] category (the shared phase-5 interface, 2026-12-10T17:06Z addendum)
CATEGORY = {"valid": "valid", "void": "void", "failed": "failed", "superseded": "superseded", "record": "other"}
PC_RETRIES = 2   # P5-8 AM1.8: an instrument failure (exit 1 or 2) of the positive control is retried at most twice


def pc_retry_problems(rows):
    """I7 / P5-8 AM1.8: per variant and time (pre, post) at most three runs, and every run before the last one ended
    in an instrument failure (exit 1 or 2): the only retry the amendment allows."""
    out, by = [], {}
    for row in rows:
        by.setdefault((row.get("variant"), row.get("when")), []).append(row)
    for (variant, when), runs in sorted(by.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        if len(runs) > PC_RETRIES + 1:
            out.append(f"I7: the {variant} positive control {when} ran {len(runs)} times (P5-8 AM1.8: at most "
                       f"{PC_RETRIES} retries)")
        for row in runs[:-1]:
            if row.get("exit_code") not in (1, 2):
                out.append(f"I7: {row.get('label')} was repeated after exit {row.get('exit_code')} (P5-8 AM1.8 repeats "
                           "only an instrument failure, exit 1 or 2)")
    return out


def pc_attempts(rows, prereg):
    """The positive-control ledger as attempts: the last run per variant and time is used when it shows what the
    design requires; every other run carries its causes (its exit code, or what it did not show)."""
    settings = prereg.get("settings") or {}
    last = {(when, name): row.get("label") for when in ("pre", "post")
            for name, row in prereg_tool.pc_rows(rows, when).items()}
    out = []
    for row in rows:
        image_id = ((prereg.get("images") or {}).get(row.get("variant")) or {}).get("gateway_image_id")
        try:
            causes = prereg_tool.pc_problems(row, row.get("variant"), image_id, settings.get("sha256"),
                                             settings.get("threshold"))
        except (KeyError, TypeError, ValueError) as exc:
            causes = [f"{row.get('label')}: {exc}"]
        is_last = last.get((row.get("when"), row.get("variant"))) == row.get("label")
        if not causes and not is_last:
            causes = [f"{row.get('label')}: a later run of the same control replaced it"]
        out.append({"label": row.get("label"), "kind": "positive-control", "area": "calibration",
                    "cell": f"pc-{row.get('variant')}-{row.get('when')}", "pair": None, "try": None,
                    "status": "valid" if not causes else "failed", "causes": causes,
                    "used": is_last and not causes, "labels": {}})
    return out


def cal_attempts(rows, dirs, records):
    """The calibration ledger's attempt rows as attempts: held is valid and used when a held level names it;
    every other row carries its kind and cause."""
    named = {label for row in rows if row.get("kind") == "level" for label in (row.get("labels") or [])}
    out = []
    for row in rows:
        if row.get("kind") == "level" or not row.get("label"):
            continue
        label = row["label"]
        held = bool(row.get("held"))
        causes = [] if held else [f"{row.get('kind')}: {row.get('cause') or 'no cause recorded'}"]
        area = (dirs.get(label) or ("records" if label in records else None,))[0]
        out.append({"label": label, "kind": "calibration", "area": area or "records", "cell": row.get("phase"),
                    "pair": None, "try": row.get("try"), "status": "valid" if held else "failed", "causes": causes,
                    "used": held and label in named, "labels": {}})
    return out


def attempt_counts(attempts):
    """{kind: {status: n}} over the published attempt list (a counted pair's two halves count once each)."""
    out = {}
    for row in attempts:
        by = out.setdefault(row.get("kind") or row.get("area"), {})
        by[row["status"]] = by.get(row["status"], 0) + 1
    return out


def measured_rates(used, figures, cells):
    """{cell: {A, B, preregistered}}: per side the median over the used runs of the acknowledged commands per
    second and session in the steady window, beside the cell's preregistered rate per session."""
    out = {}
    for cell, spec in sorted(cells.items()):
        sides = {}
        for letter in ("A", "B"):
            values = [((figures.get(pair.get(letter)) or {}).get("load") or {}).get("acked_per_session_per_s")
                      for pair in (used.get(cell) or {}).values()]
            values = [v for v in values if v is not None]
            sides[letter] = {"median": common.rnd(common.median(values)) if values else None, "runs": len(values)}
        out[cell] = {"A": sides["A"], "B": sides["B"], "preregistered": spec.get("rate_per_session")}
    return out


def parameters_of(prereg):
    """What the counted runs were preregistered with (results["parameters"])."""
    cells = prereg.get("cells") or {}
    settings = prereg.get("settings") or {}
    return {"loads": prereg.get("loads"), "p57": prereg.get("p57"), "threshold": settings.get("threshold"),
            "settings_sha256": settings.get("sha256"),
            "cells": {name: {"level": cell.get("level"), "parameters": cell.get("parameters"),
                             "rate_per_session": cell.get("rate_per_session")} for name, cell in sorted(cells.items())}}


def render_attempt_counts(counts):
    lines = ["<!-- p5-8:attempt-counts begin -->", "| kind | status | attempts |", "|---|---|---|"]
    for kind in sorted(counts):
        for status in sorted(counts[kind]):
            lines.append(f"| {kind} | {status} | {counts[kind][status]} |")
    total = sum(n for by in counts.values() for n in by.values())
    lines += ["", f"{total} attempts in all (a counted pair's two halves count once each).",
              "<!-- p5-8:attempt-counts end -->"]
    return "\n".join(lines)


def render_loads(parameters, rates):
    lines = ["<!-- p5-8:loads begin -->",
             "| level | status | sessions | rate (commands/s) | rate per session | memory limits (gateway, control-api MiB) "
             "| reason |", "|---|---|---|---|---|---|---|"]
    for level, row in sorted((parameters.get("loads") or {}).items()):
        lines.append(f"| {level} | {row.get('status')} | {row.get('sessions')} | {row.get('rate')} | "
                     f"{row.get('rate_per_session')} | {row.get('gateway_mem_limit_mib')}, "
                     f"{row.get('control_api_mem_limit_mib')} | {row.get('reason') or ''} |")
    p57 = parameters.get("p57")
    lines += ["", "P5-7's highest held rate (the level-3 cap): "
              + (f"{p57.get('rate')} ({p57.get('source')})" if isinstance(p57, dict) else "none given") + ".",
              "", "Measured per session (acknowledged commands per second in the steady window, median over the used "
              "runs):", "", "| cell | preregistered per session | A | B |", "|---|---|---|---|"]
    for cell, row in sorted(rates.items()):
        lines.append(f"| {cell} | {row['preregistered']} | {row['A']['median']} ({row['A']['runs']} runs) | "
                     f"{row['B']['median']} ({row['B']['runs']} runs) |")
    lines.append("<!-- p5-8:loads end -->")
    return "\n".join(lines)


def window_figures(evidence, segments, voided, window_doc):
    """results["window"]: segments, quiet samples and hits, voided groups, the last host-yield check before each
    segment, and each segment's background-load statement (null when none)."""
    fmt = lambda t: None if t is None else t.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    found = window_doc.get("background_load") if isinstance(window_doc, dict) else None
    background = found if isinstance(found, dict) else {}
    quiet, host = {}, {}
    for name, (start, _end) in sorted(segments.items()):
        rows = common.read_jsonl(evidence / "window" / f"quiet-{name}.jsonl")
        quiet[name] = {"samples": len(rows), "hits": sum(int(r.get("hits") or 0) for r in rows)}
        before = [r for r in common.read_jsonl(evidence / "window" / f"hostyield-{name}.jsonl")
                  if common.parse_utc(r["utc"]) <= start]
        if before:
            last = before[-1]
            ok = all(last.get(k) for k in ("gpu_lock_free", "other_build_lock_free", "other_worker_idle")) \
                and int(last.get("other_containers") or 0) == 0
            host[name] = {"last_utc": last["utc"], "yielded": bool(ok)}
    return {"segments": [{"name": n, "start_utc": fmt(s), "end_utc": fmt(e)} for n, (s, e) in sorted(segments.items())],
            "quiet": quiet, "voided_groups": sorted(voided), "host_yield": host,
            "background_load": {n: (str(background[n]) if background.get(n) else None) for n in sorted(segments)}}


def monitor_entry_form(rows):
    """A when both Java 21 positive controls, before and after the counted runs, show the lab-default monitor-entry
    case with no pinned event and a probe delay of at least 90 ms. Any other reading selects B."""
    for when in ("pre", "post"):
        row = prereg_tool.pc_rows(rows, when).get("java21")
        case = (((row or {}).get("pincontrol") or {}).get("cases") or {}).get("monitor-entry") or {}
        try:
            events = int(case.get("events") or 0)
            delay = float(case.get("probe_delay_ms") or 0)
        except (TypeError, ValueError):
            return "B"
        if events != 0 or case.get("probe_delayed") is not True or delay < 90:
            return "B"
    return "A"


def monitor_entry_sentence(rules, form):
    """The conclusion rule of the selected form. Both forms are in prereg.json; one of them is what the doc uses."""
    mark = OBSERVATION_MARK if form == "A" else JDK_NOTES_MARK
    found = [rule for rule in rules or [] if mark in rule]
    return found[0] if len(found) == 1 else ""


def conclusion_problems(text, zero_levels, form=None):
    """The package doc's conclusion rules: never "no pinning" (outside the rule's own quotation), the zero-event
    sentence for every level and variant whose median is zero, and the monitor-entry limit sentence. With no form,
    the sentence is the observation's opening clause. Form A also requires that observation and refuses the JDK-notes
    sentence; form B requires the JDK-notes sentence and refuses the observation."""
    out = []
    quoted = re.compile(r"\bnever\b.*[\"“]no pinning[\"”]", re.I)
    for number, line in enumerate(text.splitlines(), 1):
        if re.search(r"\bno pinning\b", line, re.I) and not quoted.search(line):
            out.append(f"P5-8.md:{number}: \"no pinning\" outside the conclusion rule's quotation")
    lowered = " ".join(text.split()).lower()
    for level, variant in zero_levels:
        if ZERO_SENTENCE not in lowered:
            out.append(f"P5-8.md: {level} {variant} has no pinned event and the doc lacks \"{ZERO_SENTENCE}\"")
    observation = OBSERVATION_MARK.lower() in lowered
    notes = JDK_NOTES_MARK.lower() in lowered
    if form == "B":
        if not notes:
            out.append("P5-8.md: the monitor-entry limit sentence is missing")
        if observation:
            out.append("P5-8.md: the monitor-entry sentence is the observation form, and this positive control "
                       "selects the JDK notes")
    elif form == "A":
        if ENTRY_SENTENCE.lower() not in lowered or not observation:
            out.append("P5-8.md: the monitor-entry limit sentence is missing")
        if notes:
            out.append("P5-8.md: the monitor-entry sentence rests on the JDK's implementation notes, and this "
                       "positive control selects the observation")
    elif ENTRY_SENTENCE.lower() not in lowered:
        out.append("P5-8.md: the monitor-entry limit sentence is missing")
    return out


def unfinished(run):
    """True for a half whose runner was interrupted: no directory, no readable run.json, or no end time in it."""
    return not run or not run.get("start") or not run.get("end")


def counted_problems(directory, run, sessions):
    """Why a counted run failed, [] when it held. JVM records are the two gateways (record_problems). A record that
    cannot be read (a cut-off summary.json, a missing sampler file) is a cause, never a crash."""
    if unfinished(run):
        return [f"the run was interrupted (verdict {(run or {}).get('verdict')})"]
    try:
        return common.attempt_problems(directory, run, sessions, counted=True)
    except RECORD_ERRORS as exc:
        return [f"a record cannot be read: {type(exc).__name__}: {exc}"]


def classify(directory, run, sessions):
    """(kind, killed, cause) of a calibration attempt: P5-6's classification, with an interrupted run and an
    unreadable record as "unclassified" (the attempt runs again) in place of a crash."""
    if unfinished(run):
        return "unclassified", [], f"the run was interrupted (verdict {(run or {}).get('verdict')})"
    try:
        return common.classify(directory, run, sessions)
    except RECORD_ERRORS as exc:
        return "unclassified", [], f"a record cannot be read: {type(exc).__name__}: {exc}"


def voided_groups(summary_rows, groups):
    """quiet.voided_groups, and every group whose first or last QUIET_EDGE_SECONDS hold no sample: a monitor that
    died inside the pair leaves no gap between the samples it did take."""
    voided = set(common.quiet.voided_groups(summary_rows, groups))
    moments = sorted(common.parse_utc(row["utc"]) for row in summary_rows or [])
    for group in groups:
        start, end = common.parse_utc(group["start"]), common.parse_utc(group["end"])
        inside = [moment for moment in moments if start <= moment <= end]
        if not inside or (inside[0] - start).total_seconds() > QUIET_EDGE_SECONDS \
                or (end - inside[-1]).total_seconds() > QUIET_EDGE_SECONDS:
            voided.add(group["name"])
    return voided


# --- calibration procedure ----------------------------------------------------------------------------------------

def phases(rate1, cap):
    """The calibration phases in order: (name, sessions, rate)."""
    out = [("l1", 1000, rate1)]
    for k in range(1, prereg_tool.SEARCH_MAX_STEPS + 1):
        rate = rate1 * prereg_tool.SEARCH_FACTOR ** k
        if cap is not None and rate > cap:
            break
        out.append((f"l3s{k}", 1000, rate))
    return out


def next_action(rows, rate1, cap=None):
    """The next calibration action from the ledger rows (attempt rows: phase, variant, step, try, held, kind,
    killed, gateway_mem_limit_mib, control_api_mem_limit_mib; level rows: kind "level"):
    {"action": "run", phase, variant, step, attempt, sessions, rate, limits...}, {"action": "level", ...} (a level
    decided: write the row, then ask again), {"action": "done"} or {"action": "escalate", "reason"}.

    A phase that does not hold escalates at level 1 and ends the search at level 3. It does not hold after a memory
    step above the ceiling, after two rate or JFR failures at one step (the first one may be a passing disturbance),
    or after the last allowed attempt of a variant without two consecutive holds. Every other failed attempt (host
    interference, an interrupted run, an unreadable record) is run again."""
    cal = prereg_tool.DESIGN["calibration"]
    attempts = [r for r in rows if r.get("kind") != "level"]
    decided = {r["level"]: r for r in rows if r.get("kind") == "level"}
    limits = {"gateway_mem_limit_mib": prereg_tool.START_MIB, "control_api_mem_limit_mib": prereg_tool.START_MIB}
    held_search = []
    for name, sessions, rate in phases(rate1, cap):
        level = "l3" if name.startswith("l3") else name
        if level in decided and level != "l3":
            limits = {k: decided[level][k] for k in limits}
            continue
        if level == "l3" and "l3" in decided:
            return {"action": "done"}

        def not_held(reason):
            if level == "l1":
                return {"action": "escalate", "reason": f"level 1 does not hold: {reason}"}
            return _search_end(limits, reason, held_search)

        mine = [r for r in attempts if r["phase"] == name]
        step = max([r["step"] for r in mine], default=0)
        at = [r for r in mine if r["step"] == step]
        if at:
            limits = {k: at[0][k] for k in limits}
        memory = [r for r in at if not r["held"] and r["kind"] == "memory"]
        if memory:
            last = memory[-1]
            new = dict(limits)
            for key in sorted({"control_api_mem_limit_mib" if service == "control-api" else "gateway_mem_limit_mib"
                               for service in last["killed"]}):
                new[key] += 64
            if max(new.values()) > cal["ceiling_mib"]:
                return not_held(f"{last['label']}: memory ceiling ({cal['ceiling_mib']} MiB)")
            return _run(name, sessions, rate, new, step + 1, attempts)
        over = [r for r in at if not r["held"] and r["kind"] in ("rate", "jfr")]
        if len(over) >= 2:
            last = over[-1]
            return not_held(f"{last['label']}: second {last['kind']} failure at this step ({last.get('cause')})")
        labels = {}
        for variant in prereg_tool.VARIANTS:
            tries = sorted((r for r in at if r["variant"] == variant), key=lambda r: r["try"])
            if len(tries) >= 2 and tries[-1]["held"] and tries[-2]["held"]:
                labels[variant] = [tries[-2]["label"], tries[-1]["label"]]
            elif len(tries) >= cal["max_attempts_per_arm_step"]:
                return not_held(f"{name} step {step}: {variant} ran {len(tries)} times without two consecutive holds "
                                f"(last: {tries[-1]['kind']}: {tries[-1].get('cause')})")
        if len(labels) < len(prereg_tool.VARIANTS):
            return _run(name, sessions, rate, limits, step, attempts)
        held_labels = [label for pair in labels.values() for label in pair]
        if level == "l3":
            held_search.append({"rate": rate, "limits": dict(limits), "labels": held_labels})
            continue
        return dict(_level_row(level, "held", sessions, rate, limits, held_labels, None), action="level")
    if "l3" not in decided:
        return _search_end(limits, "the search reached its cap", held_search)
    return {"action": "done"}


def _level_row(level, status, sessions, rate, limits, labels, reason):
    return {"kind": "level", "level": level, "status": status, "sessions": sessions, "rate": rate,
            "labels": labels, "reason": reason, **limits}


def _search_end(limits, reason, held_search):
    """Level 3's row: the highest search step both variants held, or dropped when none did."""
    if not held_search:
        return dict(_level_row("l3", "dropped", 1000, None, limits, [], f"no rate above level 1 held ({reason})"),
                    action="level")
    best = held_search[-1]
    return dict(_level_row("l3", "held", 1000, best["rate"], best["limits"], best["labels"],
                           f"highest held search rate ({reason})"), action="level")


def _run(phase, sessions, rate, limits, step, attempts):
    """The next attempt of a step: variants interleaved, the variant with fewer tries at the step first."""
    at = [r for r in attempts if r["phase"] == phase and r["step"] == step]
    counts = {v: len([r for r in at if r["variant"] == v]) for v in prereg_tool.VARIANTS}
    held_pair = {v: (lambda t: len(t) >= 2 and t[-1]["held"] and t[-2]["held"])(
        sorted((r for r in at if r["variant"] == v), key=lambda r: r["try"])) for v in prereg_tool.VARIANTS}
    candidates = [v for v in prereg_tool.VARIANTS if not held_pair[v]]
    variant = min(candidates, key=lambda v: (counts[v], list(prereg_tool.VARIANTS).index(v)))
    attempt = counts[variant] + 1
    return {"action": "run", "phase": phase, "variant": variant, "step": step, "attempt": attempt,
            "sessions": sessions, "rate": rate, **limits,
            "label": f"p5-8-cal-{phase}-{variant}-s{step}-t{attempt}"}


# --- tables -------------------------------------------------------------------------------------------------------

def level_table(used, figures, cell, aa_cell, getters=STATISTICS, min_pairs=1):
    """The compared cell's medians against its A/A cell's noise. With fewer than min_pairs used pairs in either cell
    the figures stay and no statistic gets a verdict."""
    rows = []
    enough = min(len(used.get(cell) or {}), len(used.get(aa_cell) or {})) >= min_pairs
    for stat, getter in getters:
        a = common.per_arm_values(used, figures, cell, "A", getter)
        b = common.per_arm_values(used, figures, cell, "B", getter)
        ma, mb, nz = common.median(a), common.median(b), common.noise(used, figures, aa_cell, getter)
        diff = None if ma is None or mb is None else mb - ma
        rows.append({"statistic": stat, "A": common.rnd(ma), "A_range": common.rnd(common.spread(a)),
                     "B": common.rnd(mb), "B_range": common.rnd(common.spread(b)), "B_minus_A": common.rnd(diff),
                     "noise": common.rnd(nz), "verdict": common.verdict(diff, nz) if enough else "no verdict"})
    return rows


def overhead_table(used, figures):
    """The two overhead cells side by side: medians and ranges over all runs of each cell, no verdict."""
    rows = []
    for stat, getter in OVERHEAD_STATISTICS:
        row = {"statistic": stat}
        for cell in prereg_tool.OVERHEAD_CELLS:
            values = [getter(figures[label]) for pair in (used.get(cell) or {}).values() for label in pair.values()
                      if label in figures]
            values = [v for v in values if v is not None]
            row[cell] = {"median": common.rnd(common.median(values)), "range": common.rnd(common.spread(values)),
                         "runs": len(values)}
        rows.append(row)
    return rows


def zero_levels(tables):
    out = []
    for cell, doc in tables.items():
        for row in doc["rows"]:
            if row["statistic"] == "pinned events per 1000":
                for letter in ("A", "B"):
                    if row[letter] == 0:
                        out.append((cell, doc[letter]))
    return out


def shared_code_problems(evidence, prereg):
    """P5-8 AM1.9: every shared file named by the design sits in the evidence directory with the SHA-256 that
    prereg.json recorded."""
    out = []
    recorded = prereg.get("shared_code") or {}
    for name in prereg["design"]["shared_code"]["files"]:
        path = pathlib.Path(evidence) / name
        if name not in recorded:
            out.append(f"{name}: no SHA-256 in prereg.json's shared_code")
        elif not path.is_file():
            out.append(f"{name}: missing from the evidence directory")
        elif common.sha256_file(path) != recorded[name]["sha256"]:
            out.append(f"{name}: SHA-256 differs from prereg.json's shared_code")
    return out


def render_level(cell, doc):
    counts = doc.get("pairs") or {}
    number = (f" ({counts['used']} of {counts['planned']}; {doc['aa']}: {counts['aa_used']} of "
              f"{counts['aa_planned']})") if counts else ""
    lines = [f"<!-- p5-8:{cell} begin -->",
             f"A = {doc['A']}, B = {doc['B']}; medians over the used pairs{number}, range in "
             f"parentheses; noise = the largest per-pair difference of {doc['aa']}, and B − A is a difference only when "
             "its magnitude is strictly greater."
             + ("" if counts.get("enough", True) else f" Fewer than {counts.get('needed')} used pairs in one of the two "
                "cells: no verdict."), "",
             "| statistic | A median (range) | B median (range) | B − A | noise | verdict |",
             "|---|---|---|---|---|---|"]
    for r in doc["rows"]:
        lines.append(f"| {r['statistic']} | {r['A']} ({r['A_range']}) | {r['B']} ({r['B_range']}) | {r['B_minus_A']} "
                     f"| {r['noise']} | {r['verdict']} |")
    for letter in ("A", "B"):
        zero = [r for r in doc["rows"] if r["statistic"] == "pinned events per 1000" and r[letter] == 0]
        if zero:
            lines += ["", f"{doc[letter]}: {ZERO_SENTENCE} (the positive control on the same image recorded pinned "
                          "events with the same settings file and threshold)."]
    lines.append(f"<!-- p5-8:{cell} end -->")
    return "\n".join(lines)


def render_overhead(rows):
    names = list(prereg_tool.OVERHEAD_CELLS)
    lines = ["<!-- p5-8:overhead begin -->",
             "The recording's own cost at the threshold, Java 25 image set, level 1: the cells are described side by "
             "side and never judged as a variant pair.", "",
             "| statistic | " + " | ".join(f"{n} median (range, runs)" for n in names) + " |",
             "|---" * (len(names) + 1) + "|"]
    for r in rows:
        lines.append(f"| {r['statistic']} | " + " | ".join(
            f"{r[n]['median']} ({r[n]['range']}, {r[n]['runs']})" for n in names) + " |")
    lines.append("<!-- p5-8:overhead end -->")
    return "\n".join(lines)


def phase_doc():
    """The phase doc whose result blocks --render replaces. P58_DOC names another file."""
    named = os.environ.get("P58_DOC")
    if named:
        return pathlib.Path(named)
    return common.ROOT / "docs" / "java-port" / "phase5" / "P5-8.md"


def record_names(evidence):
    base = pathlib.Path(evidence) / "window" / "records"
    if not base.is_dir():
        return {}
    return {path.stem: path for path in sorted(base.glob("*.json"))}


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


def json_ready(doc):
    return json.loads(json.dumps(doc))


def variant_name(entry):
    images = str((entry or {}).get("images") or "")
    for name in ("java21", "java25"):
        if name in images:
            return name
    return images or "?"


def render_absent(cell, doc=None):
    text = (doc or {}).get("reason") or f"{cell} was not run."
    return f"<!-- p5-8:{cell} begin -->\n{text}\n<!-- p5-8:{cell} end -->"


def render_pairs(pairs):
    """Planned and used pairs per cell, and every pair left out with its cause."""
    lines = ["<!-- p5-8:pairs begin -->", "| cell | planned pairs | used | left out (cause) |", "|---|---|---|---|"]
    for cell, row in sorted(pairs.items()):
        left = "; ".join(f"p{item['pair']} after {item['tries']} tries: {item['cause']}" for item in row["left_out"])
        lines.append(f"| {cell} | {row['planned']} | {row['used']} | {left.replace('|', '/') or '-'} |")
    lines.append("<!-- p5-8:pairs end -->")
    return "\n".join(lines)


def render_positive(rows):
    """One short table of the positive-control ledger, including both monitor-entry settings."""
    lines = ["<!-- p5-8:positive-control begin -->",
             "| variant | when | label | case | events | probe delayed | delay ms | carriers |",
             "|---|---|---|---|---|---|---|---|"]
    order = ("class-init", "monitor-park", "monitor-entry", "monitor-entry-p2")
    for row in rows:
        cases = row.get("cases") or {}
        names = [name for name in order if name in cases] + [name for name in sorted(cases) if name not in order]
        for name in names:
            case = cases.get(name) or {}
            carriers = case.get("carriers") or {}
            peak = "" if not isinstance(carriers, dict) else carriers.get("carriers_peak", "")
            lines.append(f"| {row.get('variant')} | {row.get('when')} | {row.get('label')} | {name} | "
                         f"{case.get('events', '')} | {case.get('probe_delayed', '')} | "
                         f"{case.get('probe_delay_ms', '')} | {peak} |")
    lines.append("<!-- p5-8:positive-control end -->")
    return "\n".join(lines)


def render_calibration_block(rows):
    lines = ["<!-- p5-8:calibration begin -->",
             "| level | status | sessions | rate | reason |",
             "|---|---|---|---|---|"]
    for row in rows:
        if row.get("kind") != "level" and "level" not in row:
            continue
        lines.append(f"| {row.get('level')} | {row.get('status')} | {row.get('sessions')} | {row.get('rate')} | "
                     f"{row.get('reason') or ''} |")
    lines.append("<!-- p5-8:calibration end -->")
    return "\n".join(lines)


def render_frames(frames):
    """Per level and runtime: the counted level cells' used runs (A/A and overhead cells left out), then the held
    calibration attempts' recordings; each with the top frame (first outside the JDK's parking and sleeping code) and
    the first frame of this repository's code."""
    lines = ["<!-- p5-8:frames begin -->",
             "Per level and runtime, ranked by count: the top frame is the first stack frame outside the JDK's parking "
             "and sleeping code; the first own frame is the first frame of this repository's code in the same stack "
             "(a library or JDK top frame can hide the synchronized site of ours that holds the monitor).", ""]
    for source, title in (("counted", "Counted level cells, used runs"),
                          ("calibration", "Calibration recordings (held attempts)")):
        groups = (frames or {}).get(source) or {}
        lines += [f"{title}:", ""]
        if not groups:
            lines += ["(none)", ""]
            continue
        lines += ["| level/runtime | runs | rank | top frame | count | owner | first own frame | count |",
                  "|---|---|---|---|---|---|---|---|"]
        for name, block in sorted(groups.items()):
            top, own = block.get("top") or [], block.get("first_own") or []
            for rank in range(max(len(top), len(own), 1)):
                t = top[rank] if rank < len(top) else None
                o = own[rank] if rank < len(own) else None
                lines.append(f"| {name} | {block.get('runs')} | {rank + 1} | "
                             + (f"`{t['frame']}` | {t['count']} | {t['owner']}" if t else "(none) | 0 | ")
                             + " | " + (f"`{o['frame']}` | {o['count']}" if o else "(none) | 0") + " |")
        lines.append("")
    lines.append("<!-- p5-8:frames end -->")
    return "\n".join(lines)


def render_readme(prereg_sha, doc):
    form = (doc.get("monitor_entry") or {}).get("form")
    lines = ["# P5-8 evidence: virtual-thread pinning", "",
             f"prereg.json SHA-256 `{prereg_sha}`; `python3 -B check.py` recomputes every figure below.", "",
             f"Monitor-entry sentence: form {form}.", "",
             f"Attempts in the denominator: {len(doc['attempts'])}.", "",
             "| label | kind | area | status | used | causes |",
             "|---|---|---|---|---|---|"]
    for attempt in doc["attempts"]:
        causes = "; ".join(attempt.get("causes") or []).replace("|", "/") or "-"
        lines.append(f"| {attempt['label']} | {attempt.get('kind')} | {attempt['area']} | {attempt['status']} | "
                     f"{attempt['used']} | {causes} |")
    window = doc.get("window") or {}
    lines += ["", "| segment | start | end | quiet samples | quiet hits | last host-yield check (UTC) | yielded | background load |",
              "|---|---|---|---|---|---|---|---|"]
    for seg in window.get("segments") or []:
        name = seg["name"]
        quiet = (window.get("quiet") or {}).get(name) or {}
        host = (window.get("host_yield") or {}).get(name) or {}
        lines.append(f"| {name} | {seg['start_utc']} | {seg['end_utc']} | {quiet.get('samples')} | {quiet.get('hits')} "
                     f"| {host.get('last_utc')} | {host.get('yielded')} | "
                     f"{(window.get('background_load') or {}).get(name) or '-'} |")
    zeros = ", ".join(f"{level} {variant}" for level, variant in doc.get("zero_levels") or []) or "(none)"
    lines += ["", f"Zero pinned events: {zeros}.", ""]
    return "\n".join(lines)


def replace_blocks(text, rendered):
    out = text
    for match in re.finditer(r"(<!-- p5-8:([a-z0-9-]+) begin -->.*?<!-- p5-8:\2 end -->)", rendered, re.S):
        block, name = match.group(1), match.group(2)
        pattern = re.compile(rf"<!-- p5-8:{re.escape(name)} begin -->.*?<!-- p5-8:{re.escape(name)} end -->", re.S)
        out = pattern.sub(lambda _match, replacement=block: replacement, out)
    return out


def project_case(case):
    if not isinstance(case, dict):
        return {"events": 0}
    item = {"events": int(case.get("events") or 0)}
    if "probe_delay_ms" in case:
        item["probe_delay_ms"] = case.get("probe_delay_ms")
    if "probe_delayed" in case:
        item["probe_delayed"] = case.get("probe_delayed")
    if "carriers" in case:
        item["carriers"] = case.get("carriers")
    return item


def project_pc(row):
    pc = row.get("pincontrol") or {}
    cases = {name: project_case(case) for name, case in sorted((pc.get("cases") or {}).items())}
    return {"label": row.get("label"), "variant": row.get("variant"), "when": row.get("when"),
            "exit_code": row.get("exit_code"), "start_utc": row.get("start_utc"), "image_id": pc.get("image_id"),
            "java_major": pc.get("java_major"), "expectations_hold": pc.get("expectations_hold"), "cases": cases}

def _replay_problem(row, action):
    """None when the ledger row is the procedure's next action, else one problem naming the label."""
    name = row.get("label") or ("level " + str(row.get("level")))
    if action.get("action") == "escalate":
        return f"calibration: {name}: the procedure escalates ({action.get('reason')})"
    if row.get("kind") == "level":
        if action.get("action") != "level":
            return f"calibration: {name} is not the level the procedure gives ({action.get('action')})"
        keys = ("level", "status", "sessions", "rate", "labels", "reason", "gateway_mem_limit_mib",
                "control_api_mem_limit_mib")
        bad = [key for key in keys if row.get(key) != action.get(key)]
        if not bad:
            return None
        if "rate" in bad:
            return f"calibration: level {row.get('level')} rate differs from the procedure"
        if any(key.endswith("_mib") for key in bad):
            return f"calibration: level {row.get('level')} memory limit differs from the procedure"
        return f"calibration: level {row.get('level')} differs from the procedure ({', '.join(bad)})"
    if action.get("action") != "run":
        return f"calibration: {name} is not the run the procedure gives ({action.get('action')})"
    keys = ("phase", "variant", "step", "label", "sessions", "rate", "gateway_mem_limit_mib",
            "control_api_mem_limit_mib")
    bad = [key for key in keys if row.get(key) != action.get(key)]
    if row.get("try") != action.get("attempt"):
        bad.append("try")
    if not bad:
        return None
    if any(key.endswith("_mib") for key in bad):
        return f"calibration: {row.get('label')} memory limit differs from the procedure"
    return f"calibration: {row.get('label')} differs from the procedure ({', '.join(bad)})"


def _parameters_for(design, level_row, pairs):
    """level_parameters reads the module design's durations. The published design.json is that design."""
    durations = prereg_tool.DESIGN["durations"]
    saved = dict(durations)
    published = (design or {}).get("durations") or {}
    try:
        for key in saved:
            if key in published:
                durations[key] = published[key]
        return prereg_tool.level_parameters(level_row, pairs)
    finally:
        durations.update(saved)


def _loads_from(levels):
    """The loads object build_prereg writes from the level rows."""
    loads = {}
    for level, row in levels.items():
        rate = row.get("rate")
        loads[level] = {
            "status": row["status"], "sessions": row["sessions"], "rate": rate,
            "rate_per_session": prereg_tool.per_session(rate, row["sessions"]) if rate else None,
            "gateway_mem_limit_mib": row.get("gateway_mem_limit_mib"),
            "control_api_mem_limit_mib": row.get("control_api_mem_limit_mib"),
            "reason": row.get("reason")}
    return loads


class Evidence:
    """The published directory: I1 to I7, the figures, and the rendered blocks."""

    def __init__(self, evidence, doc_path=None):
        self.dir = pathlib.Path(evidence)
        self.doc_path = pathlib.Path(doc_path) if doc_path is not None else phase_doc()
        self.window = {}
        self.problems = common.Problems()
        self.design = self._read(self.dir / "design.json", "I1: design.json is missing")
        self.prereg_path = self.dir / "prereg.json"
        self.prereg = self._read(self.prereg_path, "I1: prereg.json is missing")
        self.prereg_sha = common.sha256_file(self.prereg_path) if self.prereg_path.is_file() else ""
        self.events = common.read_jsonl(self.dir / "window" / "events.jsonl")
        self.cal_rows = common.read_jsonl(self.dir / "window" / "cal-steps.jsonl")
        self.pc_rows = common.read_jsonl(self.dir / "window" / "pc.jsonl")
        self.manifest = common.read_jsonl(self.dir / "window" / "manifest.jsonl")
        self.dirs = common.published_dirs(self.dir)
        self.records = record_names(self.dir)
        self.runs = {}
        for label, (_area, directory) in self.dirs.items():
            path = directory / "run.json"
            if path.is_file():
                try:
                    self.runs[label] = common.read_json(path)
                except ValueError as exc:
                    self.runs[label] = {"verdict": f"unreadable run.json ({exc})"}
        self.doc_problems = []
        self.rendered = ""
        self.readme = ""
        self.doc = {}

    def _read(self, path, problem):
        if not path.is_file():
            self.problems.append(problem)
            return {}
        try:
            return common.read_json(path)
        except json.JSONDecodeError as exc:
            self.problems.append(problem.replace(" is missing", f" is not JSON ({exc})"))
            return {}

    def check_prereg(self):
        need, prereg = self.problems.need, self.prereg
        for field, width in (("git_sha", 40), ("fingerprint", 64)):
            need(re.fullmatch(f"[0-9a-f]{{{width}}}", str(prereg.get(field))) is not None,
                 f"I6: prereg.json has no valid {field}")
        need(isinstance(prereg.get("git_status_outside_docs"), list),
             "I6: prereg.json records no git status outside docs")
        need(self.design.get("calibration_code") == {k: prereg.get(k) for k in ("fingerprint", "git_sha")},
             "I6: prereg.json differs from the code frozen before calibration")
        need(prereg.get("design") == self.design, "I1: prereg.json's design differs from design.json")
        design_path = self.dir / "design.json"
        if design_path.is_file() and self.design:
            need(prereg.get("design_sha256") == common.sha256_file(design_path), "I1: design_sha256 differs")
        design_events = [event for event in self.events if event.get("event") == "design"]
        prereg_events = [event for event in self.events if event.get("event") == "prereg"]
        need(len(design_events) == 1 and design_events[0].get("value") == prereg.get("design_sha256"),
             "I1: the design is not recorded once in window/events.jsonl")
        need(len(prereg_events) == 1 and prereg_events[0].get("value") == self.prereg_sha,
             "I1: prereg.json is not recorded once in window/events.jsonl")
        counted = [self.runs[label]["start"] for label, (area, _directory) in self.dirs.items()
                   if area == "runs" and COUNTED_LABEL.match(label) and self.runs.get(label, {}).get("start")]
        if counted and prereg.get("created_utc"):
            need(common.parse_utc(prereg["created_utc"]) < common.parse_utc(min(counted)),
                 "I1: prereg.json was written after the first counted run")
        if counted and prereg_events:
            need(common.parse_utc(prereg_events[0]["utc"]) < common.parse_utc(min(counted)),
                 "I1: prereg.json was recorded after the first counted run")
        try:
            shared = shared_code_problems(self.dir, prereg)
        except (KeyError, TypeError) as exc:
            shared = [f"shared code: {exc}"]
        self.problems.extend(f"I1: {text}" for text in shared)

    def check_counted_run(self, label, run, cell_name, letter, used=True):
        """I1 and I6 of one half. A failed or interrupted half (used=False) is never in a figure, and its run.json
        stops where the run stopped (no limits, for example): only its preregistration and code are checked."""
        need = self.problems.need
        cell = (self.prereg.get("cells") or {}).get(cell_name) or {}
        if run.get("prereg_sha256") != self.prereg_sha:
            self.problems.append(f"I1: {label} prereg SHA-256 differs")
            if (self.dirs.get(label) or [""])[0] == "runs":
                self.problems.append(f"I2: {label} records another preregistration and is not in superseded/")
        if run.get("fingerprint") != self.prereg.get("fingerprint"):
            self.problems.append(f"I6: {label} fingerprint differs from prereg.json")
        if run.get("git_sha") != self.prereg.get("git_sha"):
            self.problems.append(f"I6: {label} git commit differs from prereg.json's")
        if not used:
            return
        need(run.get("prereg_cell") == cell_name, f"I1: {label} cell {run.get('prereg_cell')} is not {cell_name}")
        need(run.get("variant") == letter, f"I1: {label} variant {run.get('variant')} is not {letter}")
        status = run.get("git_status")
        if not isinstance(status, str) or [
                line for line in status.splitlines() if line and line[3:].split("/", 1)[0] not in ("docs", "README.md")
        ] != self.prereg.get("git_status_outside_docs"):
            self.problems.append(f"I6: {label} git status outside docs differs from prereg.json's")
        if not cell:
            return
        need(run.get("parameters") == cell.get("parameters"), f"I1: {label} parameters differ from the cell")
        need(run.get("overrides") == cell.get("overrides"), f"I1: {label} overrides differ from the cell")
        need(run.get("limits") == cell.get("limits"), f"I1: {label} limits differ from the cell")
        need(run.get("cpusets") == cell.get("cpusets"), f"I1: {label} cpusets differ from the cell")
        entry = (cell.get("variants") or {}).get(letter) or {}
        need(run.get("images") == entry.get("images"), f"I1: {label} images differ from the cell")
        need(run.get("image_ids") == entry.get("image_ids"), f"I1: {label} image ids differ from the cell")
        need(run.get("kind") in (None, cell.get("kind")), f"I1: {label} kind differs from the cell")

    def check_attempts(self):
        places = {}
        for label, (area, _directory) in self.dirs.items():
            if label.startswith(PACKAGE_PREFIX):
                places.setdefault(label, []).append(area)
        for label in self.records:
            if label.startswith(PACKAGE_PREFIX):
                places.setdefault(label, []).append("records")
        manifest = [row.get("label", "") for row in self.manifest
                    if str(row.get("label", "")).startswith(PACKAGE_PREFIX)]
        # the positive control runs outside the run package: its ledger is window/pc.jsonl, not the manifest
        known = set(manifest) | {str(row.get("label", "")) for row in self.pc_rows}
        for label in manifest:
            where = places.get(label) or []
            if not where:
                self.problems.append(f"I2: manifest attempt {label} is not published")
            elif len(where) != 1:
                self.problems.append(f"I2: {label} is published in more than one place ({', '.join(where)})")
        for label, where in sorted(places.items()):
            if label not in known:
                self.problems.append(f"I2: {label} is published but not in the window manifest")
            elif len(where) != 1:
                self.problems.append(f"I2: {label} is published in more than one place ({', '.join(where)})")

    def check_calibration(self):
        """The calibration ledger is the procedure, and prereg.json follows it."""
        self._replay_calibration()
        self._check_calibration_published()
        self._check_calibration_times()
        self._check_conclusion_rules()
        self._check_loads_and_cells()

    def _replay_calibration(self):
        loads = self.prereg.get("loads") if isinstance(self.prereg.get("loads"), dict) else {}
        level1 = loads.get("l1") if isinstance(loads.get("l1"), dict) else {}
        rate1 = level1.get("rate")
        if rate1 is None:
            self.problems.append("calibration: prereg.json has no loads.l1.rate")
            return
        p57 = self.prereg.get("p57")
        cap = p57.get("rate") if isinstance(p57, dict) else None
        seen = []
        for row in self.cal_rows:
            name = row.get("label") or row.get("level")
            try:
                action = next_action(seen, rate1, cap)
            except (KeyError, TypeError, ValueError) as exc:
                self.problems.append(f"calibration: {name}: {exc}")
                seen.append(row)
                continue
            problem = _replay_problem(row, action)
            if problem:
                self.problems.append(problem)
            seen.append(row)
        try:
            action = next_action(seen, rate1, cap)
        except (KeyError, TypeError, ValueError) as exc:
            self.problems.append(f"calibration: ledger: {exc}")
            return
        if action.get("action") == "escalate":
            self.problems.append(f"calibration: the procedure escalates ({action.get('reason')})")
        elif action.get("action") != "done":
            self.problems.append(f"calibration: the ledger is not done ({action.get('action')})")

    def _check_calibration_published(self):
        attempts = [row for row in self.cal_rows if row.get("kind") != "level"]
        known = set()
        for row in attempts:
            label = row.get("label")
            if not label:
                self.problems.append("calibration: an attempt row has no label")
                continue
            known.add(label)
            places = []
            found = self.dirs.get(label)
            if found:
                places.append(found[0])
                if found[0] == "calibration":
                    run = self.runs.get(label) or {}
                    for key in ("fingerprint", "git_sha"):
                        if not run.get(key) or run[key] != (self.design.get("calibration_code") or {}).get(key):
                            self.problems.append(f"I6: calibration {label} {key} differs from design.json")
            if label in self.records:
                places.append("records")
            if not places and str(row.get("cause") or "").startswith("no attempt directory"):
                continue  # the runner refused before it wrote anything: this ledger row is the attempt's record
            if places not in (["calibration"], ["records"]):
                where = ", ".join(places) or "nowhere"
                self.problems.append(f"calibration: {label} is not published exactly once ({where})")
        for label, (area, _directory) in self.dirs.items():
            if area == "calibration" and CAL_LABEL.match(label) and label not in known:
                self.problems.append(f"calibration: {label} has no attempt row")

    def _check_calibration_times(self):
        attempts = [row for row in self.cal_rows if row.get("kind") != "level" and row.get("label")]
        design_events = [event for event in self.events if event.get("event") == "design" and event.get("utc")]
        starts = [row for row in attempts if row.get("start_utc")]
        if design_events and starts:
            first = min(starts, key=lambda row: row["start_utc"])
            try:
                recorded_late = common.parse_utc(design_events[0]["utc"]) >= common.parse_utc(first["start_utc"])
            except (TypeError, ValueError) as exc:
                self.problems.append(f"I1: {first.get('label')} calibration time: {exc}")
            else:
                if recorded_late:
                    self.problems.append(f"I1: {first['label']}: the design was recorded after the first "
                                         "calibration attempt")
        created = self.prereg.get("created_utc")
        if not created:
            return
        for row in attempts:
            end = row.get("end_utc")
            if not end:
                continue
            try:
                late = common.parse_utc(end) >= common.parse_utc(created)
            except (TypeError, ValueError) as exc:
                self.problems.append(f"I1: {row.get('label')} calibration time: {exc}")
                continue
            if late:
                self.problems.append(f"I1: {row.get('label')} ended after prereg.json was written")

    def _check_conclusion_rules(self):
        rules = self.prereg.get("conclusion_rules")
        design_rules = (self.design or {}).get("conclusion_rules")
        if rules != prereg_tool.DESIGN["conclusion_rules"] or rules != design_rules:
            self.problems.append("I1: conclusion_rules differ from the design")
        usable = rules if isinstance(rules, list) else []
        for form in ("A", "B"):
            if monitor_entry_sentence(usable, form) == "":
                self.problems.append("I1: conclusion_rules do not hold the monitor-entry form "
                                     f"{form} sentence exactly once")
        if self.prereg.get("experiment_parameters") != []:
            self.problems.append("I1: experiment_parameters is not []")

    def _check_loads_and_cells(self):
        try:
            levels = prereg_tool.held_levels(self.cal_rows)
        except (ValueError, KeyError, TypeError) as exc:
            self.problems.append(f"calibration: {exc}")
            return
        if self.prereg.get("loads") != _loads_from(levels):
            self.problems.append("I1: loads differ from the calibration ledger")
        expected = {name for name, spec in prereg_tool.CELL_PREFIXES.items() if levels[spec[4]]["status"] == "held"}
        expected.update(prereg_tool.OVERHEAD_CELLS)
        cells = self.prereg.get("cells") or {}
        if set(cells) != expected:
            self.problems.append("I1: cells are not the held levels plus the two overhead cells")
        recording = self.prereg.get("recording") or {}
        design_pairs = (self.design or {}).get("pairs", prereg_tool.DESIGN["pairs"])
        for name in sorted(set(cells) & expected):
            self._check_cell(name, cells[name], levels, recording, design_pairs)

    def _check_cell(self, name, cell, levels, recording, design_pairs):
        if name in prereg_tool.OVERHEAD_CELLS:
            level_name, pairs = "l1", prereg_tool.OVERHEAD_PAIRS
            options = recording.get("default_options") if name == "oh-default" else recording.get("options")
        else:
            level_name, pairs = prereg_tool.CELL_PREFIXES[name][4], design_pairs
            options = recording.get("options")
        row = levels[level_name]
        if cell.get("parameters") != _parameters_for(self.design, row, pairs):
            self.problems.append(f"I1: {name} parameters differ from its level row")
        if cell.get("overrides") != prereg_tool.level_overrides(row, options):
            self.problems.append(f"I1: {name} overrides differ from its level row")
        if cell.get("level") != level_name:
            self.problems.append(f"I1: {name} level differs from its level row")
        rate = row.get("rate")
        per = prereg_tool.per_session(rate, row["sessions"]) if rate else None
        if cell.get("rate_per_session") != per:
            self.problems.append(f"I1: {name} rate_per_session differs from its level row")


    def counted(self):
        """{cell: {pair: {try: {letter: label}}}} from runs/."""
        prefixes = {value: key for key, value in (self.prereg.get("label_prefixes") or {}).items()}
        out = {}
        for label, (area, _directory) in self.dirs.items():
            if area != "runs":
                continue
            matched = COUNTED_LABEL.match(label)
            if not matched or matched.group(1) not in prefixes:
                self.problems.append(f"I1: {label} names no preregistered cell")
                continue
            cell = prefixes[matched.group(1)]
            attempt = int(matched.group(2) or 1)
            out.setdefault(cell, {}).setdefault(int(matched.group(3)), {}).setdefault(attempt, {})[
                matched.group(4).upper()] = label
        return out

    def segments(self):
        starts, ends = {}, {}
        for event in self.events:
            if event.get("event") == "segment_start" and event.get("segment"):
                starts[event["segment"]] = common.parse_utc(event["utc"])
            elif event.get("event") == "segment_end" and event.get("segment"):
                ends[event["segment"]] = common.parse_utc(event["utc"])
        return {name: (starts[name], ends.get(name)) for name in starts}

    def check_window(self, groups):
        need = self.problems.need
        segments = self.segments()
        need(bool(segments), "I5: no segment in window/events.jsonl")
        window_path = self.dir / "window" / "window.json"
        window = common.read_json(window_path) if window_path.is_file() else {}
        markers = [(common.parse_utc(event["utc"]), event) for event in self.events
                   if event.get("event") in ("marker", "marker_deleted")]
        for name, (start, end) in sorted(segments.items()):
            if not need(end is not None, f"I5: segment {name} has no end"):
                continue
            state = None
            for moment, event in markers:
                if moment <= start:
                    state = event
            marker_ok = (state is not None and state["event"] == "marker"
                         and (state.get("value") or {}).get("wp") == "P5-8")
            need(marker_ok, f"I5: no host marker written before segment {name}")
            if state is not None and state["event"] == "marker":
                until = (state.get("value") or {}).get("until")
                need(until is not None and common.parse_utc(until) >= end,
                     f"I5: marker until ends before segment {name}")
            inside = any(start <= moment <= end and event["event"] == "marker_deleted"
                         for moment, event in markers)
            need(not inside, f"I5: marker deleted inside segment {name}")
            yields = common.read_jsonl(self.dir / "window" / f"hostyield-{name}.jsonl")
            before = [row for row in yields if common.parse_utc(row["utc"]) <= start]
            if need(bool(before), f"I5: no host-yield check before segment {name}"):
                last = before[-1]
                yielded = all(last.get(key) for key in ("gpu_lock_free", "other_build_lock_free", "other_worker_idle"))
                yielded = yielded and int(last.get("other_containers") or 0) == 0
                background = (window.get("background_load") or {}).get(name)
                need(yielded or (isinstance(background, str) and background.strip()),
                     f"I5: host not yielded at the last check before {name} and no "
                                                  "background-load statement")
                need((start - common.parse_utc(last["utc"])).total_seconds() <= 330,
                     f"I5: the last host-yield check is more than 5 min 30 s before segment {name}")
            need((self.dir / "window" / f"quiet-{name}.jsonl").is_file(), f"I5: no quiet summary for {name}")
        if markers:
            need(markers[-1][1]["event"] == "marker_deleted", "I5: the marker was not deleted after the window")
        summary_rows = []
        for name in segments:
            summary_rows += common.read_jsonl(self.dir / "window" / f"quiet-{name}.jsonl")
        voided = voided_groups(summary_rows, groups)
        self.outside = {}   # label or group name: the problem it is if its try is used
        for group in groups:
            start, end = common.parse_utc(group["start"]), common.parse_utc(group["end"])
            covered = any(seg_start <= start and seg_end is not None and end <= seg_end
                          for seg_start, seg_end in segments.values())
            if not covered:
                self.outside[group["name"]] = f"I5: group {group['name']} is not inside one segment"
        bounds = None
        if window.get("start") and window.get("end"):
            bounds = common.parse_utc(window["start"]), common.parse_utc(window["end"])
        for label, (area, _directory) in self.dirs.items():
            if area != "runs":
                continue
            run = self.runs.get(label) or {}
            if unfinished(run):
                continue  # an interrupted half is a failed try, never used
            start, end = common.parse_utc(run["start"]), common.parse_utc(run["end"])
            in_window = bounds is None or (bounds[0] <= start and end <= bounds[1])
            in_segment = any(seg_start <= start and seg_end is not None and end <= seg_end
                             for seg_start, seg_end in segments.values())
            if not in_window or not in_segment:
                self.outside[label] = f"I5: {label} is outside the exclusive window"
        self.window = window_figures(self.dir, segments, voided, window)
        return voided

    def _half_status(self, label, cell_name, letter, sessions):
        """(status, causes, figure or None) of one half. A failed half only carries causes: nothing it lacks can stop
        the publication. For a half that held, an unreadable raw record or a span miss fails it (status.py repeats it
        for the same reason), and a derived document that is missing or not made from the stored record is I3."""
        if label is None:
            return "failed", [f"half {letter} was never started"], None
        directory = self.dirs[label][1]
        run = self.runs.get(label) or {}
        for text in common.integrity_problems(directory, run, GATEWAYS) if not unfinished(run) else []:
            self.problems.append(f"I3: {label} {text}")
        problems = counted_problems(directory, run, sessions)
        raw = None
        if not problems:
            try:
                raw = raw_figures(directory, run)
            except RECORD_ERRORS as exc:
                problems = [f"a record cannot be read: {type(exc).__name__}: {exc}"]
        self.check_counted_run(label, run, cell_name, letter, used=not problems)
        if problems:
            return "failed", [f"{label}: " + "; ".join(problems)], None
        try:
            figure = run_figures(self.dir, directory, run, label, raw)
        except UnreadableRecord as exc:
            return "failed", [f"{label}: {exc}"], None
        except RECORD_ERRORS as exc:
            self.problems.append(f"I3: {label}: {exc}")
            return "failed", [f"{label}: {exc}"], None
        if figure["record_problems"]:
            return "failed", [f"{label}: " + "; ".join(figure["record_problems"])], None
        return "valid", [], figure

    def _file_problems(self):
        """I3 for every stored file, except a file that an interrupted run left cut short (its try is failed)."""
        for text in common.file_problems(self.dir):
            parts = text.split("/", 2)
            cut = (len(parts) == 3 and parts[1] in self.runs and unfinished(self.runs[parts[1]])
                   and not re.search(r"symbolic link| is a binary|only gzip is allowed", text))
            if not cut:
                self.problems.append(f"I3: {text}")

    def build(self):
        self._file_problems()
        self.check_prereg()
        self.check_calibration()
        self.check_attempts()
        if self.prereg.get("images"):
            self.problems.extend(images_problems(self.dir, self.prereg))
        else:
            self.problems.append("I4: prereg.json names no image sets")
        layout = self.counted()
        cells = self.prereg.get("cells") or {}
        groups, attempts, tries_of = [], [], {}
        saved, used, pair_counts = {}, {}, {}
        max_tries = int(((self.design or {}).get("repeat") or {}).get("max_repeats_per_pair",
                                                                      prereg_tool.MAX_TRIES - 1)) + 1
        perfkit = _load_path("p58_perfkit", common.ROOT / "java/perf/perfkit.py")
        # 1. the layout and the quiet-window groups (one AB/BA pair try each), then the window: a try's status is
        #    known only once the summary says whether it is void (P5-6's order; P5-8 gap P5-8-1). A pair without any
        #    directory never started; it is left out with that cause.
        for cell_name in sorted(set(cells) | set(layout)):
            pairs = layout.get(cell_name) or {}
            n = ((cells.get(cell_name) or {}).get("parameters") or {}).get("pairs")
            if n is None:
                self.problems.append(f"I1: {cell_name} has no pair count")
                continue
            extra = sorted(set(pairs) - set(range(n)))
            self.problems.need(not extra, f"I1: {cell_name} pairs {extra} are not in 0..{n - 1}")
            pair_counts[cell_name] = {"planned": n, "used": 0, "left_out": []}
            for k in range(n):
                tries = pairs.get(k) or {}
                self.problems.need(sorted(tries) == list(range(1, len(tries) + 1)),
                                   f"I2: {cell_name} pair {k} tries not 1..n")
                self.problems.need(len(tries) <= max_tries,
                                   f"repeat: {cell_name} pair {k} has more than {max_tries - 1} repeats")
                for attempt, halves in sorted(tries.items()):
                    order = ["A", "B"] if k % 2 == 0 else ["B", "A"]
                    runs = [self.runs.get(halves.get(letter)) or {} for letter in order]
                    if unfinished(runs[0]) or unfinished(runs[1]):
                        continue
                    self.problems.need(common.parse_utc(runs[0]["end"]) <= common.parse_utc(runs[1]["start"]),
                                       f"I1: {cell_name} pair {k} try {attempt} ran out of order")
                    groups.append({"name": f"{cell_name}/p{k}/t{attempt}", "start": runs[0]["start"],
                                   "end": runs[1]["end"]})
                tries_of[(cell_name, k)] = sorted(tries.items())
        voided = self.check_window(groups)
        # 2. per try: its status (failed, valid, void), then the first valid try is the used one. A pair without a
        #    valid try is left out of the figures and listed with its cause; it does not stop the publication.
        for (cell_name, k), complete in sorted(tries_of.items()):
            sessions = ((cells.get(cell_name) or {}).get("parameters") or {}).get("sessions")
            chosen, last_cause = None, "never started"
            for attempt, halves in complete:
                name = f"{cell_name}/p{k}/t{attempt}"
                status, causes, figures = "valid", [], {}
                for letter in ("A", "B"):
                    half_status, half_causes, figure = self._half_status(halves.get(letter), cell_name, letter, sessions)
                    causes.extend(half_causes)
                    if half_status != "valid":
                        status = "failed"
                    elif figure is not None:
                        figures[halves[letter]] = figure
                if status == "valid":
                    try:
                        perfkit.check_pair(self.runs[halves["A"]], self.runs[halves["B"]],
                                           perfkit.cell_view(self.prereg, cell_name))
                    except (perfkit.CheckFailed, perfkit.SetupError, ValueError) as exc:
                        self.problems.append(f"I4: {cell_name} pair {k} try {attempt}: {exc}")
                if name in voided:
                    # a failed try keeps its status; either way the cause says the summary voids its group (P5-6)
                    status = "void" if status == "valid" else status
                    causes = causes + ["quiet window"]
                if status == "valid":
                    self.problems.extend(self.outside[key] for key in (name, halves["A"], halves["B"])
                                         if key in self.outside)
                if chosen is not None:
                    self.problems.append(f"repeat: {cell_name} pair {k} try {attempt} ran after a valid try")
                row = {"cell": cell_name, "pair": k, "try": attempt, "status": status, "causes": causes,
                       "labels": {letter: halves[letter] for letter in ("A", "B") if letter in halves},
                       "used": False, "area": "runs", "kind": "counted"}
                if status == "valid" and chosen is None:
                    chosen = attempt
                    row["used"] = True
                    saved.update(figures)
                    used.setdefault(cell_name, {})[str(k)] = {letter: halves[letter] for letter in ("A", "B")}
                last_cause = "; ".join(causes)
                attempts.append(row)
            if chosen is None:
                pair_counts[cell_name]["left_out"].append({"pair": k, "tries": len(complete), "cause": last_cause})
            else:
                pair_counts[cell_name]["used"] += 1
        # 3. every other attempt, each with its causes: calibration, positive control, superseded, records
        seen = {label for row in attempts for label in row["labels"].values()}
        for row in cal_attempts(self.cal_rows, self.dirs, self.records) + pc_attempts(self.pc_rows, self.prereg):
            if row["label"] in seen:
                continue
            attempts.append(row)
            seen.add(row["label"])
        for label, (area, _directory) in sorted(self.dirs.items()):
            if label in seen or not label.startswith(PACKAGE_PREFIX):
                continue
            run = self.runs.get(label)
            if area == "superseded":
                causes = [f"prereg_sha256 {(run or {}).get('prereg_sha256')} is not this prereg.json's "
                          f"{self.prereg_sha}"] if run else ["superseded directory without run.json"]
                status = "superseded"
            else:
                causes = [f"{area}/{label} is no row of the calibration, positive-control or counted ledgers"]
                status = "record"
            attempts.append({"label": label, "area": area, "kind": "superseded" if area == "superseded" else "record",
                             "cell": None, "pair": None, "try": None, "status": status, "causes": causes,
                             "labels": {}, "used": False})
            seen.add(label)
        ledger_by_label = {row["label"]: row for row in attempts if row.get("label")}
        for label, path in sorted(self.records.items()):
            if not label.startswith(PACKAGE_PREFIX):
                continue
            try:
                record = common.read_json(path)
            except (OSError, ValueError) as exc:
                record = {"cause": f"unreadable record ({exc})"}
            record = record if isinstance(record, dict) else {}
            causes = [str(record.get("cause") or "recorded without a cause")]
            if record.get("last_line"):
                causes.append(f"last line: {record['last_line']}")
            if label in ledger_by_label:
                ledger_by_label[label]["area"] = "records"
                ledger_by_label[label]["causes"].extend(causes)
                continue
            if label in seen:
                continue
            attempts.append({"label": label, "area": "records", "kind": "record", "cell": None, "pair": None,
                             "try": None, "status": "record", "causes": causes, "labels": {}, "used": False})
            seen.add(label)
        self.problems.extend(pc_retry_problems(self.pc_rows))
        published = []
        for row in attempts:
            if row.get("label"):
                published.append(row)
                continue
            for letter in sorted(row["labels"]):
                published.append({"label": row["labels"][letter], "area": "runs", "kind": "counted",
                                  "cell": row["cell"], "pair": row["pair"], "try": row["try"], "side": letter,
                                  "status": row["status"], "causes": row["causes"], "used": row["used"]})
        for row in published:
            row["category"] = CATEGORY.get(row["status"], "other")
            if row["status"] != "valid" and not row["causes"]:
                self.problems.append(f"I2: {row['label']} ({row['status']}) carries no cause")
        ends = []
        for label, (area, _directory) in self.dirs.items():
            end = (self.runs.get(label) or {}).get("end")
            if area == "runs" and COUNTED_LABEL.match(label) and end:
                ends.append(end)
        last_end = max(ends) if ends else None
        self.problems.extend(pc_ledger_problems(self.pc_rows, self.prereg, last_end))
        levels, zero_input = {}, {}
        needed = (self.design or {}).get("min_used_pairs", prereg_tool.MIN_USED_PAIRS)
        for cell in ("l1", "l2", "l3"):
            aa = f"aa-{cell}"
            if cell not in cells:
                levels[cell] = {"ran": False}
                continue
            if cell not in used or aa not in used:
                empty = cell if cell not in used else aa
                levels[cell] = {"ran": False, "reason": f"{cell} has no figures: cell {empty} has no valid pair."}
                continue
            counts = {"planned": pair_counts[cell]["planned"], "used": pair_counts[cell]["used"],
                      "aa_planned": pair_counts[aa]["planned"], "aa_used": pair_counts[aa]["used"], "needed": needed}
            counts["enough"] = min(counts["used"], counts["aa_used"]) >= needed
            try:
                rows = level_table(used, saved, cell, aa, min_pairs=needed)
            except (TypeError, ZeroDivisionError, KeyError, ValueError) as exc:
                self.problems.append(f"I3: {cell} table: {exc}")
                levels[cell] = {"ran": False}
                continue
            spec = cells.get(cell) or {}
            doc = {"ran": True, "A": variant_name((spec.get("variants") or {}).get("A")),
                   "B": variant_name((spec.get("variants") or {}).get("B")), "aa": aa, "rows": rows,
                   "pairs": counts}
            levels[cell] = doc
            zero_input[cell] = doc
        try:
            overhead = overhead_table(used, saved)
        except (TypeError, ZeroDivisionError, KeyError, ValueError) as exc:
            self.problems.append(f"I3: overhead table: {exc}")
            overhead = []
        zero = [list(item) for item in zero_levels(zero_input)]
        form = monitor_entry_form(self.pc_rows)
        sentence = monitor_entry_sentence(self.prereg.get("conclusion_rules") or [], form)
        frames = {"counted": frame_blocks(counted_frame_groups(used, saved, cells)),
                  "calibration": frame_blocks(self.calibration_frame_groups())}
        if self.doc_path.is_file():
            self.doc_problems = conclusion_problems(self.doc_path.read_text(encoding="utf-8"), zero, form)
        positive = [project_pc(row) for row in self.pc_rows]
        published = sorted(published, key=lambda row: (row["area"], row["label"]))
        counts = attempt_counts(published)
        parameters = parameters_of(self.prereg)
        rates = measured_rates(used, saved, cells)
        doc = {"attempts": published, "attempt_counts": counts, "pairs": pair_counts,
               "calibration": self.cal_rows, "positive_control": positive, "levels": levels, "overhead": overhead,
               "frames": frames, "zero_levels": zero, "monitor_entry": {"form": form, "sentence": sentence},
               "figures": saved, "used": used, "parameters": parameters, "measured_rates": rates,
               "provenance": self.provenance(), "window": self.window}
        blocks = [render_attempt_counts(counts), render_loads(parameters, rates), render_positive(positive),
                  render_calibration_block(self.cal_rows), render_overhead(overhead), render_pairs(pair_counts)]
        for cell in ("l1", "l2", "l3"):
            blocks.append(render_level(cell, levels[cell]) if levels[cell].get("ran")
                          else render_absent(cell, levels[cell]))
        blocks.append(render_frames(frames))
        self.doc = finite_results(doc, self.problems)
        self.rendered = "\n\n".join(blocks)
        self.readme = render_readme(self.prereg_sha, self.doc)
        return self.doc

    def calibration_frame_groups(self):
        """{"<level>/<variant>": [figures]} of the held calibration attempts whose run records the gateways' JFR
        (the calibration recordings' frames, the contract's load reach); a figure that cannot be read is I3."""
        out = {}
        for row in self.cal_rows:
            label = row.get("label")
            if row.get("kind") == "level" or not row.get("held") or not label:
                continue
            area = self.dirs.get(label)
            run = self.runs.get(label) or {}
            if not area or area[0] != "calibration":
                self.problems.append(f"I3: held calibration {label} has no recording directory")
                continue
            try:
                start, end = common.steady_bounds(area[1])
                per_gateway, span = gateway_recordings(self.dir, area[1], run, label, start, end)
                self.problems.extend(f"I3: calibration {label} frames: {item}" for item in span)
                figure = {"pinned": combine(per_gateway, 0)}
            except (UnreadableRecord, *RECORD_ERRORS) as exc:
                self.problems.append(f"I3: calibration {label} frames: {exc}")
                continue
            level = "l3" if str(row.get("phase", "")).startswith("l3") else row.get("phase")
            out.setdefault(f"{level}/{row.get('variant')}", []).append(figure)
        return out

    def provenance(self):
        """What check.py verified the counted runs against (results["provenance"])."""
        p = self.prereg
        image_ids = {name: entry.get("gateway_image_id") for name, entry in sorted((p.get("images") or {}).items())}
        return {"fingerprint": p.get("fingerprint"), "prereg_sha256": self.prereg_sha,
                "design_sha256": p.get("design_sha256"), "git_sha": p.get("git_sha"),
                "git_status_outside_docs": p.get("git_status_outside_docs"),
                "git_status": p.get("git_status_outside_docs"), "image_ids": image_ids, "images": image_ids,
                "settings_sha256": (p.get("settings") or {}).get("sha256"),
                "shared_code": {name: (entry or {}).get("sha256")
                                for name, entry in sorted((p.get("shared_code") or {}).items())}}


def compare_stored(evidence):
    """Check mode: stored results, the README and the phase-doc blocks match the recomputation."""
    need = evidence.problems.need
    stored_path = evidence.dir / "results.json"
    if need(stored_path.is_file(), "results.json is missing (run --write)"):
        try:
            stored = common.read_json(stored_path)
        except json.JSONDecodeError as exc:
            evidence.problems.append(f"results.json is not JSON ({exc})")
            stored = None
        if stored is not None and stored != json_ready(evidence.doc):
            evidence.problems.append("I3: results.json differs from the recomputation")
    readme_path = evidence.dir / "README.md"
    need(readme_path.is_file() and readme_path.read_text(encoding="utf-8") == evidence.readme,
         "README.md differs from the rendering")
    doc_path = evidence.doc_path
    if doc_path.is_file():
        text = doc_path.read_text(encoding="utf-8")
        need(replace_blocks(text, evidence.rendered) == text, "P5-8.md result blocks differ from the rendering")
        for name in re.findall(r"<!-- p5-8:([a-z0-9-]+) begin -->", evidence.rendered):
            need(f"<!-- p5-8:{name} begin -->" in text, f"P5-8.md has no {name} block")


def evaluate(evidence, root=None, doc_path=None):
    """Recompute the evidence without writing files. The frozen common checker resolves its root from
    the process arguments on import, so load it in a child with the requested root."""
    try:
        evidence = pathlib.Path(evidence).resolve()
        if root is None:
            root = next((parent for parent in evidence.parents if (parent / "java/perf/perfkit.py").is_file()), None)
        if root is None or not (pathlib.Path(root) / "java/perf/perfkit.py").is_file():
            return ["check: no repository found for this evidence (pass root)"], {}
        root = pathlib.Path(root).resolve()
        doc = pathlib.Path(doc_path).resolve() if doc_path is not None else root / "docs/java-port/phase5/P5-8.md"
        module = evidence / "common.py"
        if not module.is_file():
            return ["I3: common.py is missing from the evidence"], {}
        env = dict(os.environ, P58_COMMON=str(module), P56_ROOT=str(root), P58_ROOT=str(root))
        proc = subprocess.run([sys.executable, "-I", "-B", __file__, "--evaluate", str(evidence), str(doc),
                               "--root", str(root)], capture_output=True, text=True, env=env)
        if proc.returncode:
            return [f"check: evaluation exited {proc.returncode}: {proc.stderr.strip()}"], {}
        problems, results = json.loads(proc.stdout)
        return problems, results
    except (Exception, SystemExit) as exc:
        return [f"check: {type(exc).__name__}: {exc}"], {}


def evaluate_local(evidence, doc_path):
    problems, results = [], {}
    try:
        ev = Evidence(evidence, doc_path)
        try:
            ev.build()
            ev.problems.extend(ev.doc_problems)
            compare_stored(ev)
            if not ev.doc_path.is_file():
                ev.problems.append("P5-8.md is missing")
            results = json.loads(json.dumps(ev.doc, allow_nan=False))
        finally:
            problems += list(ev.problems)
    except SystemExit as exc:
        problems.append(f"check: stopped: {exc}")
        results = {}
    except Exception as exc:  # noqa: BLE001 - every failure is a problem of the evidence
        problems.append(f"check: {type(exc).__name__}: {exc}")
        results = {}
    return problems, results


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--evaluate"]:
        print(json.dumps(evaluate_local(argv[1], argv[2]), allow_nan=False))
        return 0
    if "--write" in argv or "--render" in argv:
        evidence = Evidence(HERE)
        evidence.build()
        doc_path = evidence.doc_path
        if evidence.problems:
            for problem in evidence.problems:
                print(problem)
            print(f"{len(evidence.problems)} problem(s): nothing written")
            return 1
        (HERE / "results.json").write_text(json.dumps(evidence.doc, indent=2, sort_keys=True, allow_nan=False)
                                          + "\n", encoding="utf-8")
        (HERE / "README.md").write_text(evidence.readme, encoding="utf-8")
        if "--render" in argv and doc_path.is_file():
            doc_path.write_text(replace_blocks(doc_path.read_text(encoding="utf-8"), evidence.rendered),
                                encoding="utf-8")
        for problem in evidence.doc_problems:
            print(f"to edit in the document: {problem}")   # the check below stays red until its text is right
        print("written")
        return 0
    problems, _results = evaluate(HERE, common.ROOT, phase_doc())
    for problem in problems:
        print(problem)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
