#!/usr/bin/env python3
"""P5-8 design and preregistration (virtual-thread pinning: the same release-21 gateway jar on Java 21 and Java 25,
JFR jdk.VirtualThreadPinned, Java only).

  make-prereg.py design --out DIR
      write DIR/design.json: every rule fixed before the first calibration attempt (variants, recording, the
      package's settings file and threshold, loads, calibration procedure, positive control, overhead cells, cells,
      statistics, decision rule, conclusion rules, repeat rule)
  make-prereg.py jfc --out DIR
      write DIR/pinning.jfc: P5-1's default settings file with jdk.VirtualThreadPinned at the design's threshold
      (stack traces on), and print its SHA-256. The file is this package's own settings file, committed with the
      evidence; runs name it by its repository-relative path.
  make-prereg.py prereg --evidence DIR --images-java21 PATH --images-java25 PATH --p56-prereg PATH
                        --cal-steps CAL.jsonl --pc PC.jsonl [--p57-rate R --p57-source TEXT] [--runs RUNSDIR]
      write DIR/prereg.json from design.json, the two variant images.json files (P5-2's images tool, variants
      java21 and java25), P5-6's prereg.json (level 1's rate), the calibration ledger and the positive control's
      ledger (the "pre" rows): the loads that calibration held, their limits, the cells, the code fingerprint and
      the image ids. Refuses to overwrite an existing prereg.json.
  make-prereg.py images [--built DIR] --images-java21 PATH --images-java25 PATH
      exit 0 when the two files are one java21/java25 pair of the same jar (the same check as prereg, run right after
      the builds so that a wrong pair costs no window), else 2 and the reasons
  make-prereg.py show-recording [--default]
      print the recording options appended to both gateways (--default: with P5-1's default settings file, the
      overhead cell's other side)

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
import os
import pathlib
import re
import subprocess
import sys

PACKAGE = "P5-8"
GATEWAYS = ("gateway-a", "gateway-b")
GATEWAY_IMAGE_SERVICE = "stream-gateway"
VARIANTS = {"java21": 21, "java25": 25}
VARIANT_A, VARIANT_B = "java21", "java25"
AA_VARIANT = "java21"
THRESHOLD = "0ms"
DEFAULT_SETTINGS = "java/perf/jvmrec-default.jfc"
SETTINGS_NAME = "pinning.jfc"
PINNED = "jdk.VirtualThreadPinned"
RECORDS = {"kinds": ["gc", "jfr"], "gc_filecount": 2, "gc_filesize_mib": 4, "jfr_maxsize_mib": 16}
MIN_COUNTED = 10_000
MIN_STEADY_SECONDS = 60
LEVELS = {
    # level: sessions, rate rule. Level 2 (5,000 sessions) was cut before calibration and is not run.
    "l1": {"sessions": 1000, "rate": "P5-6's preregistered rate (prereg.json cells.g1-vs-zgc.parameters.rate)"},
    "l3": {"sessions": 1000, "rate": "the highest total rate of the doubling search that both runtimes held"},
}
SEARCH_FACTOR = 2
SEARCH_MAX_STEPS = 3            # level 1's rate x 2, x 4, x 8 at most
CELL_PREFIXES = {
    # cell: (kind, A, B, label prefix, level)
    "l1": ("java-only", VARIANT_A, VARIANT_B, "p5-8-l1-", "l1"),
    "aa-l1": ("java-aa", AA_VARIANT, AA_VARIANT, "p5-8-aal1-", "l1"),
    "l3": ("java-only", VARIANT_A, VARIANT_B, "p5-8-l3-", "l3"),
    "aa-l3": ("java-aa", AA_VARIANT, AA_VARIANT, "p5-8-aal3-", "l3"),
}
OVERHEAD_CELLS = {
    # cell: (settings, threshold, label prefix); both on the Java 25 image set, level 1, A/A form, never judged
    "oh-default": ("default", "20ms", "p5-8-ohd-"),
    "oh-pinning": ("pinning", THRESHOLD, "p5-8-ohp-"),
}
PAIRS = 4                       # per compared cell and per A/A cell: two AB and two BA
MIN_USED_PAIRS = 3              # a level with fewer valid pairs in either of its two cells gets no verdict
OVERHEAD_PAIRS = 1
MAX_TRIES = 3                   # a pair's first run and at most two repeats
WINDOW_ORDER = ["oh-default", "oh-pinning", "aa-l1", "l1", "aa-l3", "l3"]
LAB_MIB = 256                   # the lab's own limit: the runner takes an override only for another value
START_MIB = 384                 # the limits that P5-6 held this load at
REDUCED = [
    "level 2 (5,000 sessions at level 1's total rate) is not run: it has the lowest rate per session, so it is the "
    "level least likely to pin, and it would add about three hours to the window",
    "four pairs per cell in place of five, in the compared cells and in the A/A cells",
    "one pair per overhead cell in place of three (two runs of each): a rough figure of the recording's cost",
    "calibration starts at the memory limits that P5-6 held this load at (384 MiB), not at the lab's 256 MiB: the "
    "smallest limit that holds is not a result of this package",
    "the level-3 search stops after three doublings in place of four",
    "a pair is repeated at most twice in place of three times, and a pair without a valid run is left out and listed",
]


def steady_seconds(rate):
    """The shortest steady window, in whole tens of seconds and at least MIN_STEADY_SECONDS, that holds at least
    MIN_COUNTED intended sends at that total rate."""
    if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate <= 0:
        raise ValueError(f"rate must be a positive number, got {rate!r}")
    seconds = math.ceil(round(MIN_COUNTED / rate, 9))
    return max(MIN_STEADY_SECONDS, int(math.ceil(seconds / 10.0) * 10))


def per_session(rate, sessions):
    return round(rate / sessions, 9)


DESIGN = {
    "package": PACKAGE,
    "schema": "p5-8-design-1",
    "amendments": "P5-8 AM1 (open points settled before calibration); each rule below that it settles cites its "
                  "item as \"P5-8 AM1.n\"",
    "variant_key": "image_set",
    "variants": {name: {"runtime_feature": feature, "images": f"images-{name}.json"}
                 for name, feature in VARIANTS.items()},
    "variant_rule": "the two images.json files are P5-2's images tool output for variants java21 and java25 from one "
                    "commit (one --base): they differ only in the stream-gateway record, which both gateways run; "
                    "control-api, the dispatcher and the device side run the same default Java 25 and Go images in "
                    "both variants; the gateway records carry equal app_sha256 and app_jar_sha256 (the same "
                    "release-21 jar) and runtime features 21 and 25",
    "A": VARIANT_A, "B": VARIANT_B, "aa_variant": AA_VARIANT,
    "reduced_before_calibration": REDUCED,
    "aa_rule": "one A/A cell per load level, Java 21 against Java 21 (the runtime with pinned events to expect, so "
               "the noise range of every pinned-event statistic is the noise of a runtime that pins); a level's "
               "difference is judged only against its own A/A cell; a level that is not run has no A/A cell (P5-8 AM1.1)",
    "records": dict(RECORDS, services=list(GATEWAYS), settings=SETTINGS_NAME,
                    note="GC log and JFR on both gateways in every cell; JFR with this package's settings file "
                         "(P5-1's default events, jdk.VirtualThreadPinned enabled with stack traces at the "
                         "threshold below); the recording options are one string appended to gateway-a and "
                         "gateway-b, equal in both variants; control-api and the dispatcher record nothing; P5-1's "
                         "default GC log size and JFR maxsize 16 MiB in the container's /tmp in every cell, "
                         "calibration included (P5-8 AM1.6)"),
    "threshold": THRESHOLD,
    "threshold_rule": "jdk.VirtualThreadPinned#threshold=0ms written without white space in pinning.jfc, so every "
                      "pin is recorded; its cost is the overhead cells' subject (P5-8 AM1.5)",
    "loads": {name: dict(value) for name, value in LEVELS.items()},
    "load_rule": "open loop only; each level's total arrival rate and rate per session are written in prereg.json; "
                 "level 2 is not run; level 3 is the contention level, more than one command per session in flight "
                 "on the stream path more often",
    "durations": {"pre_idle_seconds": 30, "warmup_seconds": 60, "timeout_ms": 10000,
                  "min_counted_commands": MIN_COUNTED,
                  "steady_rule": f"steady_seconds = ceil({MIN_COUNTED} / rate) rounded up to whole tens of seconds, "
                                 f"at least {MIN_STEADY_SECONDS} s; calibration runs the same durations as the "
                                 "counted runs of its level"},
    "calibration": {
        "labels": "p5-8-cal-<l1|l3s<k>>-<java21|java25>-s<step>-t<try>",
        "published_under": "calibration/",
        "start": {"gateway_mem_limit_mib": START_MIB, "control_api_mem_limit_mib": START_MIB,
                  "source": "the limits P5-6 calibrated for 1,000 sessions at level 1's rate"},
        "holds": "runner exit 0; loadgen summary not void and without failure; instrument_verdict within; zero "
                 "timeouts, zero receipt-less failures, zero errors; every session connected; no service event "
                 "and no restart or OOM kill in the container state; both gateways' GC log and JFR read out "
                 "complete (the GC log not rotated; the JFR record's retained span covers the steady window)",
        "consecutive": 2,
        "arm_order": "java21, java25, java21, java25 within a step (interleaved)",
        "step_held": "a step holds when each variant has two consecutive holding attempts at its rate and limits; "
                     "every attempt is kept",
        "phases": "l1 (level 1's sessions and rate), then the level-3 search l3s1, l3s2, l3s3 at level 1's rate times "
                  "2, 4, 8, each at 1,000 sessions; every phase starts at the limits the previous phase held at",
        "memory_step": "an attempt that does not hold because a gateway was killed at or exited on its memory "
                       "limit, did not become healthy at start-up, or rotated its GC log raises both gateways' "
                       "limit by 64 MiB in both variants and repeats the phase at the new limits; the same for "
                       "control-api's limit when control-api is the service; limits only rise; both variants are "
                       "compared at the limits found, which is a result (P5-8 AM1.2)",
        "bound_rule": "the memory step stops at ceiling_mib: a step that would raise a limit above it ends the "
                      "phase as not held; at level 1 that escalates (the Java 21 image, or the Java 25 image, does "
                      "not hold the load), and at a level-3 step it ends the search (P5-8 AM1.2, AM1.3)",
        "rate_failure": "timeouts, sender lag or instrument_verdict beyond without a memory event: one such attempt is "
                        "run again; the second one at the same step ends the phase as not held; in l1 that escalates "
                        "(the Java 21 image does not hold the load, or the Java 25 image does not); in a level-3 "
                        "step the search stops and level 3 is the last search step both variants held (no held "
                        "step: level 3 is dropped, recorded) (P5-8 AM1.2, AM1.3)",
        "search_cap": "the level-3 search stops before a rate above P5-7's highest held rate where P5-7 has "
                      "measured one (its value and source in prereg.json), and after three doublings; a step holds "
                      "when both variants hold it in two consecutive attempts each (P5-8 AM1.3)",
        "jfr_capacity": "an attempt whose JFR record lost events from the steady window (the retained span starts "
                        "after the steady window starts, or ends before its end) is treated as a rate failure: run "
                        "again once, and the second one at the same step ends the phase (P5-8 AM1.6)",
        "java21_readout": "the first held java21 attempt shows P5-1's GC-log and JFR read-out complete on the Java 21 "
                          "image (both gateways' records present, parsed, the GC log's collector line found)",
        "host_interference": "an attempt classified as host interference, or that failed for any other reason (an "
                             "interrupted run, an unreadable record), does not hold; the arm runs again at the same "
                             "step (its consecutive count starts again)",
        "max_attempts_per_arm_step": 4,
        "ceiling_mib": 1024,
        "escalate": "at level 1 only: a limit above ceiling_mib (1024 MiB) for any service, two rate or JFR failures at "
                    "one step, or four attempts of one variant at one step without two consecutive holds; the same "
                    "at a level-3 step ends the search",
    },
    "positive_control": {
        "command": "java/perf/pincontrol --image <the variant's stream-gateway tag> --settings <pinning.jfc> "
                   "--threshold 0ms --label <label>",
        "labels": "p5-8-cal-pc-<java21|java25>-<pre|post>[-t<try>]",
        "when": "pre: after calibration and before prereg.json; post: after the last counted run",
        "must_show": "on java21 pinned events in the monitor-park case and the class-init case; on java25 pinned "
                     "events in the class-init case; every case reports the event as enabled",
        "reported": "every other case's outcome, both monitor-entry settings (lab default and parallelism 2) with "
                    "their probe delays and carrier counts, and the run's expectations_hold",
        "binding": "each run's image id equals the counted runs' stream-gateway image id of its variant; its "
                   "settings SHA-256 equals prereg.json's settings SHA-256 and its threshold equals prereg.json's",
        "failure": "a positive control that does not show the required events escalates (the recording cannot "
                   "tell no pin from not recorded); a run that fails as an instrument (exit 1 or 2) is kept in the "
                   "ledger and repeated at most twice (P5-8 AM1.8)",
        "order": "post runs only after the last counted run, repetitions included, has ended; check.py checks the "
                 "order by the ledger's times (P5-8 AM1.8)",
    },
    "overhead": {
        "cells": {name: {"settings": settings, "threshold": threshold, "label_prefix": prefix}
                  for name, (settings, threshold, prefix) in OVERHEAD_CELLS.items()},
        "image_set": "java25 on both sides of both cells; level 1's sessions, rate and limits",
        "pairs": OVERHEAD_PAIRS,
        "order": "oh-default p0, oh-pinning p0 (two runs of each)",
        "statistics": "per cell, the median and range over its two runs of steady p99 and p99.9, gateway CPU "
                      "seconds per 1,000 commands, gateway memory mean, and the JFR record's bytes",
        "rule": "described side by side as the recording's own cost at the threshold; never judged as a variant "
                "pair (a variant pair carries the same recording options); run after preregistration and "
                "before the counted cells; prereg.json marks both cells descriptive (P5-8 AM1.4)",
    },
    "cells": {name: {"kind": kind, "A": a, "B": b, "label_prefix": prefix, "level": level}
              for name, (kind, a, b, prefix, level) in CELL_PREFIXES.items()},
    "window_order": WINDOW_ORDER,
    "pairs": PAIRS,
    "min_used_pairs": MIN_USED_PAIRS,
    "pair_order": "pair k runs A first when k is even and B first when k is odd (first = A)",
    "statistics": {
        "pinned": "per run, the jdk.VirtualThreadPinned events of both gateways whose start time falls in the steady "
                  "window: count, count per 1,000 acknowledged commands of the steady window (the acknowledgement "
                  "histogram's count), total duration ms, nearest-rank p99 duration ms (none without events), and "
                  "per gateway the same count (P5-8 AM1.7)",
        "frames": "per cell and variant, the first stack frame outside the JDK's parking and sleeping code of every "
                  "steady-window event (the positive control's rule), ranked by count over the used runs, each "
                  "marked as this repository's code (dev.fleetrelay.) or library or JDK code",
        "outside_window": "events outside the steady window (start-up, warm-up, shutdown) are counted per run and "
                          "reported, never in a compared statistic",
        "latency": "steady-window p99 and p99.9 of submission to acknowledgement from the CO-corrected ack.hlog "
                   "intervals (as P5-6)",
        "cpu_memory": "gateway CPU seconds per 1,000 acknowledged commands and memory as P5-6, context only",
    },
    "decision_rule": {
        "per_pair_value": "each statistic is one value per run; per variant the median over the used pairs",
        "noise": "for each statistic: the largest absolute per-pair difference (A minus B) over the used pairs of the "
                 "same level's A/A cell (as P5-6 AM1.3)",
        "pairs_needed": "a verdict needs at least min_used_pairs used pairs in the compared cell and in its A/A cell; "
                        "with fewer the table gives the figures and no verdict",
        "rule": "B median minus A median is a difference when its magnitude is strictly greater than the noise of "
                "the same statistic (equal is within noise); every table shows the noise next to the difference",
        "after_data": "the rule is not changed after seeing the data",
    },
    "conclusion_rules": [
        "zero pinned events at a level is reported only as \"no pinned event observed at this load and threshold\", "
        "next to the positive control's outcome on the same image, never as \"no pinning\"",
        "monitor-entry contention, which JEP 491 also removes, is not reported as a pinned event on Java 21 (the "
        "positive control's monitor-entry case shows what the recording sees: no event, the probe delayed), so a "
        "latency difference beyond the A/A range without a pinned-event difference is reported as such and "
        "attributed to the runtime as a whole, not to pinning",
        "monitor-entry contention, which JEP 491 also removes, is not reported as a pinned event on Java 21; the "
        "limit rests on the JDK's implementation notes rather than on this observation, and the doc gives the "
        "positive control's readings, so a latency difference beyond the A/A range without a pinned-event "
        "difference is reported as such and attributed to the runtime as a whole, not to pinning",
        "session setup and teardown (connect and disconnect churn) are not measured; control-api and the "
        "dispatcher run Java 25 in both variants; the closed-loop workload is not run",
        "a pin site in this repository's code that remains on Java 25 is a note for phase 6, not fixed here",
    ],
    "repeat": {
        "failed": "runner exit not 0, instrument_verdict not within, any service event, a restart or OOM kill in "
                  "the container state, an incomplete JVM record, a rotated GC log, or a JFR record whose retained "
                  "span does not cover the steady window: the run stays, the pair is repeated whole; timeouts, "
                  "receipt-less failures and errors in a counted run are results (reported per run), not a "
                  "failure (as P5-6 AM1.5); a run that was interrupted, or whose load-generator, sampler or JFR record "
                  "cannot be read, failed",
        "void": "quiet.voided_groups: a quiet-window hit, a sample gap longer than three intervals, or no sample in "
                "the pair's span; also a span whose first or last 30 seconds have no sample",
        "label": "<cell prefix>t<r>-p<k>-<a|b> through --only-pair k, r = 2, 3",
        "max_repeats_per_pair": MAX_TRIES - 1,
        "repeated": "every failed or void pair, whatever the cause, the overhead cells included; a pair that never "
                    "started runs as its first try",
        "used_try": "the first valid try of the pair; a try after a valid try is a check failure",
        "left_out": "a pair without a valid try after its last repeat, or that the window's end did not let start, is "
                    "left out of the medians and listed with its cause; it stops neither the window nor publication",
    },
    "shared_code": {"files": {"common.py": "P5-6's check.py (the shared counted-run bookkeeping)"},
                    "rule": "copied into this evidence directory at staging, never loaded by path from P5-6's "
                            "evidence directory; its SHA-256 is written in prereg.json's shared_code next to "
                            "design_sha256, and check.py refuses a copy whose SHA-256 differs (P5-8 AM1.9)"},
    "host": {"marker": "the host-marker rules (a) to (d) of Common to phase 5",
             "quiet_window": "java/perf/quietwatch with prefix p5-8- for every segment, the manifest exported",
             "summaries": "window/hostyield-<segment>.jsonl and window/quiet-<segment>.jsonl (neutral summaries)"},
}


# --- repository ---------------------------------------------------------------------------------------------------

def find_root(start=None):
    here = pathlib.Path(start or os.environ.get("P58_ROOT") or pathlib.Path.cwd()).resolve()
    for candidate in [here, *here.parents]:
        if (candidate / "java" / "perf" / "perfkit.py").is_file():
            return candidate
    raise SystemExit("run from inside the repository (or give --root)")


def _load(root, name, rel):
    """A repository module; its own directory is on sys.path, since labkit imports harness from there."""
    path = pathlib.Path(root) / rel
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def publish_images(built, target, rewrite):
    """The images tool's record for the evidence directory: the paths it holds are written as `lab-run publish`
    writes them (`rewrite`), and the class indexes it names are copied next to it, as they are."""
    built, target = pathlib.Path(built), pathlib.Path(target)
    raw = built.read_bytes()
    for record in json.loads(raw):
        index = record.get("app_class_index")
        if index:
            (target.parent / index["path"]).write_bytes((built.parent / index["path"]).read_bytes())
    target.write_bytes(rewrite(raw))


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


# --- settings file ------------------------------------------------------------------------------------------------

def pinning_jfc(default_text, threshold=THRESHOLD):
    """P5-1's default settings file with jdk.VirtualThreadPinned enabled, stack traces on and the threshold set.
    Refuses a default file without that event (the package's settings must differ from the default only there)."""
    if not re.fullmatch(r"(0|[1-9][0-9]{0,6})(ns|us|ms|s)", threshold):
        raise ValueError(f"threshold {threshold!r} must be digits and a unit without white space")
    block = re.search(r'(<event name="jdk\.VirtualThreadPinned">)(.*?)(</event>)', default_text, re.S)
    if not block:
        raise ValueError("the default settings file has no jdk.VirtualThreadPinned event")
    body = block.group(2)
    for key, value in (("enabled", "true"), ("stackTrace", "true"), ("threshold", threshold)):
        pattern = re.compile(rf'(<setting name="{key}"[^>]*>)[^<]*(</setting>)')
        if pattern.search(body):
            body = pattern.sub(lambda m, v=value: m.group(1) + v + m.group(2), body, count=1)
        else:
            indent = re.search(r"\n(\s*)<setting", body)
            pad = indent.group(1) if indent else "      "
            body = body.rstrip() + f'\n{pad}<setting name="{key}">{value}</setting>\n    '
    return default_text[:block.start(2)] + body + default_text[block.end(2):]


def recording_options(root, settings_rel, records=None):
    """The recording tokens of both gateways (jvmrec.options_for with the design's sizes and that settings file)."""
    records = records or RECORDS
    jvmrec = _load(root, "p58_jvmrec", "java/perf/jvmrec.py")
    tokens = jvmrec.options_for(records["kinds"], settings=pathlib.Path(root) / settings_rel,
                                gc_filecount=records["gc_filecount"], gc_filesize_mib=records["gc_filesize_mib"],
                                jfr_maxsize_mib=records["jfr_maxsize_mib"])
    return " ".join(tokens)


# --- inputs -------------------------------------------------------------------------------------------------------

def read_jsonl(path):
    text = pathlib.Path(path).read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def p56_rate(prereg):
    """Level 1's total rate: P5-6's preregistered rate (its G1-against-ZGC cell; the held one-CPU step agrees)."""
    cell = ((prereg.get("cells") or {}).get("g1-vs-zgc") or {}).get("parameters") or {}
    rate = cell.get("rate")
    held = ((prereg.get("calibration") or {}).get("1c") or {}).get("rate")
    if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate <= 0:
        raise ValueError(f"P5-6 prereg.json has no positive g1-vs-zgc rate: {rate!r}")
    if held is not None and held != rate:
        raise ValueError(f"P5-6 prereg.json: the cell's rate {rate} differs from the held step's {held}")
    if cell.get("sessions") not in (None, 1000):
        raise ValueError(f"P5-6 prereg.json's cell runs {cell.get('sessions')} sessions, not 1,000")
    return rate


def gateway_record(rows):
    found = [r for r in rows if r.get("service") == GATEWAY_IMAGE_SERVICE and r.get("side") == "java"]
    if len(found) != 1:
        raise ValueError(f"expected one Java stream-gateway record, found {len(found)}")
    return found[0]


def images_problems(rows_a, rows_b, variants_module=None):
    """[] when the two images.json files are one java21/java25 pair: the same commit and services, only the
    stream-gateway record differs, equal app_sha256 and app_jar_sha256, runtime features 21 and 25 (I4)."""
    out = []
    try:
        ga, gb = gateway_record(rows_a), gateway_record(rows_b)
    except ValueError as exc:
        return [str(exc)]
    for rec, name in ((ga, VARIANT_A), (gb, VARIANT_B)):
        if rec.get("variant") != name:
            out.append(f"{name}: the stream-gateway record's variant is {rec.get('variant')!r}")
        if (rec.get("runtime") or {}).get("feature") != VARIANTS[name]:
            out.append(f"{name}: runtime feature {(rec.get('runtime') or {}).get('feature')!r}, not {VARIANTS[name]}")
    for key in ("app_sha256", "app_jar_sha256"):
        if not ga.get(key) or ga.get(key) != gb.get(key):
            out.append(f"{key} differs between java21 and java25 (or is missing)")
    if variants_module is not None:
        try:
            changed = variants_module.check_images_variants(rows_a, rows_b, [GATEWAY_IMAGE_SERVICE])
            if changed != [f"{GATEWAY_IMAGE_SERVICE}/java"]:
                out.append(f"the image sets differ in {changed}, not only the stream-gateway")
        except Exception as exc:  # variants.VariantError
            out.append(f"image sets: {exc}")
    else:
        others_a = {(r["service"], r["side"]): (r.get("tag"), r.get("image_id")) for r in rows_a if r is not ga}
        others_b = {(r["service"], r["side"]): (r.get("tag"), r.get("image_id")) for r in rows_b if r is not gb}
        if others_a != others_b:
            out.append("the image sets differ outside the stream-gateway record")
    return out


def pc_rows(rows, when):
    """The last row per variant of the positive control's ledger at ``when`` (pre or post)."""
    last = {}
    for row in rows:
        if row.get("when") == when:
            last[row.get("variant")] = row
    return last


def pc_problems(row, variant, image_id, settings_sha256, threshold):
    """Why one positive-control run does not count (its ledger row: label, variant, when, exit_code, and the run's
    pincontrol object), [] when it shows what the design requires."""
    out = []
    pc = row.get("pincontrol") or {}
    if row.get("exit_code") != 0:
        out.append(f"{row.get('label')}: exit {row.get('exit_code')}")
    if pc.get("image_id") != image_id:
        out.append(f"{row.get('label')}: image id {pc.get('image_id')} is not the {variant} gateway's {image_id}")
    if (pc.get("settings") or {}).get("sha256") != settings_sha256:
        out.append(f"{row.get('label')}: settings SHA-256 differs from the package's settings file")
    if pc.get("threshold") != threshold:
        out.append(f"{row.get('label')}: threshold {pc.get('threshold')} is not {threshold}")
    if not (pc.get("settings") or {}).get("pinned_event_enabled"):
        out.append(f"{row.get('label')}: the pinned event is not enabled")
    cases = pc.get("cases") or {}
    required = ["class-init"] + (["monitor-park"] if VARIANTS[variant] < 24 else [])
    for case in required:
        if int((cases.get(case) or {}).get("events") or 0) <= 0:
            out.append(f"{row.get('label')}: no pinned event in {case} on {variant}")
    if VARIANTS.get(variant) != pc.get("java_major"):
        out.append(f"{row.get('label')}: runtime {pc.get('java_major')} is not {variant}")
    return out


def held_levels(rows):
    """The calibration ledger's level rows (cal.py writes one "level" row per decided level): {level: row} with row
    {level, status: held|dropped, rate, sessions, gateway_mem_limit_mib, control_api_mem_limit_mib, labels, reason}.
    Level 1 must be held."""
    levels = {}
    for row in rows:
        if row.get("kind") == "level":
            levels[row["level"]] = row
    if (levels.get("l1") or {}).get("status") != "held":
        raise ValueError("level 1 was not held in calibration")
    for name in LEVELS:
        if name not in levels:
            raise ValueError(f"calibration did not decide {name}")
    return levels


# --- prereg -------------------------------------------------------------------------------------------------------

def stack_of(run):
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


def variant_entry(images_rel, rows):
    return {"images": images_rel, "image_ids": {row["tag"]: row["image_id"] for row in rows}}


def level_overrides(level_row, recording):
    overrides = {"java_opts_append": {s: recording for s in GATEWAYS}}
    if level_row["gateway_mem_limit_mib"] != LAB_MIB:
        overrides["gateway_mem_limit_mib"] = level_row["gateway_mem_limit_mib"]
    if level_row.get("control_api_mem_limit_mib", LAB_MIB) != LAB_MIB:
        overrides["control_api_mem_limit_mib"] = level_row["control_api_mem_limit_mib"]
    return overrides


def level_parameters(level_row, pairs):
    """The cell's runner parameters. Every key is one the loadgen runner takes (its prereg cell parameters must
    round-trip through the runner), so the rate per session is written next to them in the cell, not among them."""
    d = DESIGN["durations"]
    rate, sessions = level_row["rate"], level_row["sessions"]
    return {"mode": "open", "sessions": sessions, "rate": rate,
            "warmup_seconds": d["warmup_seconds"], "steady_seconds": steady_seconds(rate),
            "timeout_ms": d["timeout_ms"], "pre_idle_seconds": d["pre_idle_seconds"], "pairs": pairs, "first": "A"}


def build_prereg(*, design, design_sha256, rows, pc_ledger, images, images_rel, settings_rel, settings_sha256,
                 recording, default_recording, rate1, p57, fingerprint, git_sha, git_status_outside_docs, runs,
                 created_utc, shared_code=None, variants_module=None):
    """prereg.json as a dict. ``images`` maps java21/java25 to their images.json rows; ``runs`` maps a calibration
    label to its run.json."""
    problems = images_problems(images[VARIANT_A], images[VARIANT_B], variants_module)
    if problems:
        raise ValueError("; ".join(problems))
    shared = dict(shared_code or {})
    missing = sorted(set(design["shared_code"]["files"]) - set(shared))
    if missing or any(not re.fullmatch(r"[0-9a-f]{64}", str(v)) for v in shared.values()):
        raise ValueError(f"shared code (P5-8 AM1.9): no SHA-256 for {', '.join(missing) or 'a file'}")
    levels = held_levels(rows)
    if levels["l1"]["rate"] != rate1 or levels["l1"]["sessions"] != LEVELS["l1"]["sessions"]:
        raise ValueError(f"level 1 held at {levels['l1']['rate']}/s and {levels['l1']['sessions']} sessions, not "
                         f"P5-6's {rate1}/s at 1,000")
    if levels["l3"]["status"] == "held":
        if levels["l3"]["rate"] <= rate1 or levels["l3"]["sessions"] != 1000:
            raise ValueError("level 3 must run 1,000 sessions above level 1's rate")
        if p57 and levels["l3"]["rate"] > p57["rate"]:
            raise ValueError(f"level 3's rate {levels['l3']['rate']} is above P5-7's highest held {p57['rate']}")
    gateway_ids = {name: gateway_record(images[name])["image_id"] for name in VARIANTS}
    pre = pc_rows(pc_ledger, "pre")
    for name in VARIANTS:
        if name not in pre:
            raise ValueError(f"no positive control before preregistration on {name}")
        problems = pc_problems(pre[name], name, gateway_ids[name], settings_sha256, THRESHOLD)
        if problems:
            raise ValueError("positive control (escalate): " + "; ".join(problems))
    cells = {}
    first_limits = None
    for name, (kind, a, b, _prefix, level) in CELL_PREFIXES.items():
        row = levels[level]
        if row["status"] != "held":
            continue
        stacks = {json.dumps(stack_of(runs[label]), sort_keys=True) for label in row["labels"]}
        if len(stacks) != 1:
            raise ValueError(f"{level}: the held attempts recorded different limits or cpusets")
        limits, cpusets = json.loads(stacks.pop())
        first_limits = first_limits or (limits, cpusets)
        cells[name] = {
            "kind": kind, "variant_key": "image_set",
            "variants": {"A": variant_entry(images_rel[a], images[a]), "B": variant_entry(images_rel[b], images[b])},
            "overrides": level_overrides(row, recording),
            "parameters": level_parameters(row, design["pairs"]),
            "limits": copy.deepcopy(limits), "cpusets": copy.deepcopy(cpusets), "level": level,
            "rate_per_session": per_session(row["rate"], row["sessions"]),
        }
    for name, (settings, threshold, _prefix) in OVERHEAD_CELLS.items():
        row = levels["l1"]
        cells[name] = {
            "kind": "java-aa", "variant_key": "image_set", "descriptive": True,
            "variants": {x: variant_entry(images_rel[VARIANT_B], images[VARIANT_B]) for x in ("A", "B")},
            "overrides": level_overrides(row, recording if settings == "pinning" else default_recording),
            "parameters": level_parameters(row, OVERHEAD_PAIRS),
            "limits": copy.deepcopy(cells["l1"]["limits"]), "cpusets": copy.deepcopy(cells["l1"]["cpusets"]),
            "level": "l1", "rate_per_session": per_session(row["rate"], row["sessions"]),
            "settings": settings, "threshold": threshold,
        }
    loads = {}
    for level, row in levels.items():
        loads[level] = {"status": row["status"], "sessions": row["sessions"], "rate": row.get("rate"),
                        "rate_per_session": per_session(row["rate"], row["sessions"]) if row.get("rate") else None,
                        "gateway_mem_limit_mib": row.get("gateway_mem_limit_mib"),
                        "control_api_mem_limit_mib": row.get("control_api_mem_limit_mib"),
                        "reason": row.get("reason")}
    return {
        "package": PACKAGE, "schema": "p5-8-prereg-1",
        "description": "P5-8 preregistration: the same release-21 stream-gateway jar on Java 21 and Java 25 "
                       "(variant key image_set, gateways only), jdk.VirtualThreadPinned recorded at 0 ms with "
                       "stack traces, open loop, Java only. Written after calibration and the positive control, "
                       "before the first counted run; never edited afterwards.",
        "created_utc": created_utc,
        "design": design, "design_sha256": design_sha256,
        "shared_code": {name: {"sha256": shared[name], "source": design["shared_code"]["files"][name]}
                        for name in sorted(shared)},
        "kind": "java-only", "device_side": "go",
        "fingerprint": fingerprint, "git_sha": git_sha, "git_status_outside_docs": git_status_outside_docs,
        "image_ids": None,
        "images": {name: {"path": images_rel[name], "gateway_image_id": gateway_ids[name],
                          "gateway_tag": gateway_record(images[name])["tag"],
                          "runtime": gateway_record(images[name])["runtime"],
                          "app_sha256": gateway_record(images[name])["app_sha256"],
                          "app_jar_sha256": gateway_record(images[name])["app_jar_sha256"]} for name in VARIANTS},
        "experiment_parameters": [],
        "cpuset_plan": "lab", "cpusets": copy.deepcopy(first_limits[1]), "limits": copy.deepcopy(first_limits[0]),
        "overrides": {}, "parameters": {},
        "recording": {"options": recording, "default_options": default_recording, "records": dict(RECORDS),
                      "services": list(GATEWAYS)},
        "settings": {"path": settings_rel, "sha256": settings_sha256, "threshold": THRESHOLD},
        "loads": loads, "p57": p57,
        "positive_control_pre": {name: pre[name]["label"] for name in VARIANTS},
        "cells": cells,
        "window_order": [name for name in WINDOW_ORDER if name in cells],
        "label_prefixes": {name: (CELL_PREFIXES[name][3] if name in CELL_PREFIXES else OVERHEAD_CELLS[name][2])
                           for name in cells},
        "conclusion_rules": list(DESIGN["conclusion_rules"]),
    }


def git_out(root, *args):
    proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True)
    return proc.stdout


def main(argv=None):
    parser = argparse.ArgumentParser(prog="make-prereg.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("design").add_argument("--out", required=True)
    sub.add_parser("jfc").add_argument("--out", required=True)
    p = sub.add_parser("prereg")
    p.add_argument("--evidence", required=True)
    p.add_argument("--images-java21", required=True)
    p.add_argument("--images-java25", required=True)
    p.add_argument("--p56-prereg", required=True)
    p.add_argument("--cal-steps", required=True)
    p.add_argument("--pc", required=True)
    p.add_argument("--p57-rate", type=float, default=None)
    p.add_argument("--p57-source", default=None)
    p.add_argument("--runs", default="build/perf")
    i = sub.add_parser("images")
    i.add_argument("--built", default=None, metavar="DIR", help="first write both files from the builds' records, "
                   "DIR/images-java21/images.json and DIR/images-java25/images.json, without this host's paths")
    i.add_argument("--images-java21", required=True)
    i.add_argument("--images-java25", required=True)
    s = sub.add_parser("show-recording")
    s.add_argument("--default", action="store_true")
    s.add_argument("--settings", default=None, help="the package's settings file (repository-relative)")
    args = parser.parse_args(argv)
    root = find_root(args.root)
    if args.cmd in ("design", "jfc"):
        out = pathlib.Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        target = out / ("design.json" if args.cmd == "design" else SETTINGS_NAME)
        if target.exists():
            print(f"{target} exists: it is fixed", file=sys.stderr)
            return 2
        if args.cmd == "design":
            labkit = _load(root, "p58_labkit", "java/scripts/labkit.py")
            code = {"fingerprint": labkit.fingerprint(root), "git_sha": labkit.git_head(root)}
            text = json.dumps(dict(DESIGN, calibration_code=code), indent=2, sort_keys=True) + "\n"
        else:
            text = pinning_jfc((root / DEFAULT_SETTINGS).read_text(encoding="utf-8"))
        target.write_text(text, encoding="utf-8")
        print(sha256_bytes(target.read_bytes()))
        return 0
    if args.cmd == "show-recording":
        if args.default:
            print(recording_options(root, DEFAULT_SETTINGS))
        elif args.settings:
            print(recording_options(root, args.settings))
        else:
            print("show-recording needs --settings or --default", file=sys.stderr)
            return 2
        return 0
    if args.cmd == "images":
        if args.built:
            labkit = _load(root, "p58_labkit", "java/scripts/labkit.py")
            for name, target in ((VARIANT_A, args.images_java21), (VARIANT_B, args.images_java25)):
                publish_images(pathlib.Path(args.built) / f"images-{name}" / "images.json", target,
                               lambda raw: labkit.rewrite_text(raw, root)[0])
        rows = [json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
                for path in (args.images_java21, args.images_java25)]
        problems = images_problems(*rows, _load(root, "p58_variants", "java/perf/variants.py"))
        for problem in problems:
            print(f"images: {problem}", file=sys.stderr)
        return 2 if problems else 0
    evidence = pathlib.Path(args.evidence)
    target = evidence / "prereg.json"
    if target.exists():
        print(f"{target} exists: prereg.json is never edited", file=sys.stderr)
        return 2
    design_bytes = (evidence / "design.json").read_bytes()
    design = json.loads(design_bytes)
    labkit = _load(root, "p58_labkit", "java/scripts/labkit.py")
    code = {"fingerprint": labkit.fingerprint(root), "git_sha": labkit.git_head(root)}
    if design != dict(json.loads(json.dumps(DESIGN)), calibration_code=code):
        print("design.json differs from this script's design", file=sys.stderr)
        return 2
    shared_code = {}
    for name in DESIGN["shared_code"]["files"]:
        path = evidence / name
        if not path.is_file():
            print(f"{path} is missing: shared code is copied into the evidence directory (P5-8 AM1.9)",
                  file=sys.stderr)
            return 2
        shared_code[name] = sha256_bytes(path.read_bytes())
    settings_path = evidence / SETTINGS_NAME
    settings_rel = settings_path.resolve().relative_to(root).as_posix()
    images, images_rel = {}, {}
    for name, value in ((VARIANT_A, args.images_java21), (VARIANT_B, args.images_java25)):
        path = pathlib.Path(value).resolve()
        images[name] = json.loads(path.read_text(encoding="utf-8"))
        images_rel[name] = path.relative_to(root).as_posix()
    rows = read_jsonl(args.cal_steps)
    runs_dir = pathlib.Path(args.runs)
    runs_dir = runs_dir if runs_dir.is_absolute() else root / runs_dir
    runs = {}
    for row in rows:
        for label in row.get("labels") or []:
            path = runs_dir / label / "run.json"
            if path.is_file():
                runs[label] = json.loads(path.read_text(encoding="utf-8"))
    p57 = ({"rate": args.p57_rate, "source": args.p57_source} if args.p57_rate is not None else None)
    variants_module = _load(root, "p58_variants", "java/perf/variants.py")
    status = [line for line in git_out(root, "status", "--porcelain").splitlines()
              if line[3:].split("/", 1)[0] not in ("docs", "README.md") and line[3:] != "README.md"]
    try:
        doc = build_prereg(
            design=design, design_sha256=sha256_bytes(design_bytes), rows=rows, pc_ledger=read_jsonl(args.pc),
            images=images, images_rel=images_rel, settings_rel=settings_rel,
            settings_sha256=sha256_bytes(settings_path.read_bytes()),
            recording=recording_options(root, settings_rel),
            default_recording=recording_options(root, DEFAULT_SETTINGS),
            rate1=p56_rate(json.loads(pathlib.Path(args.p56_prereg).read_text(encoding="utf-8"))), p57=p57,
            fingerprint=code["fingerprint"], git_sha=code["git_sha"],
            git_status_outside_docs=status, runs=runs,
            created_utc=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            shared_code=shared_code, variants_module=variants_module)
    except (KeyError, ValueError) as exc:
        print(f"no preregistration: {exc}", file=sys.stderr)
        return 2
    target.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(sha256_bytes(target.read_bytes()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
