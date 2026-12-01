#!/usr/bin/env python3
"""Checks this evidence directory against itself and against the tables of the result document
(docs/java-port/phase2/P2-15.md). The current source tree is not read: sources.sha256 is checked separately with
sha256sum from the repository root. Exit 0 when every check passes.

    python3 -B docs/evidence/2026-11-30-redis-observer/check.py

What is recomputed or cross-checked, and what is only recorded, is listed in README.md.
"""
import datetime
import gzip
import os
import json
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
import zlib

E = pathlib.Path(__file__).resolve().parent
DOC = E.parent.parent / "java-port" / "phase2" / "P2-15.md"
problems = []
COUNTS = ("tests", "failures", "errors", "skipped")
CLASSIFICATION = "dev.fleetrelay.dispatcher.RedisObserverClassificationTest"
RECONNECT = "dev.fleetrelay.dispatcher.RedisReconnectIT"
CLASSIFICATION_TESTS = 16
FOCUSED_ARGV = ["java/scripts/mvn", "-B", "-pl", "dispatcher", "-am", "verify", "-Dtest=RedisObserverClassificationTest",
                "-Dsurefire.failIfNoSpecifiedTests=false", "-Dit.test=RedisReconnectIT",
                "-Dfailsafe.failIfNoSpecifiedTests=false"]


def check(cond, msg):
    if not cond:
        problems.append(msg)


def suites(path):
    root = ET.parse(path).getroot()
    return [root] if root.tag == "testsuite" else list(root.iter("testsuite"))


def totals(path, suite):
    found = suites(path)
    check([s.get("name") for s in found] == [suite], f"{path.name}: suites {[s.get('name') for s in found]}")
    t = {k: sum(int(s.get(k, 0) or 0) for s in found) for k in COUNTS}
    cases = [tc for s in found for tc in s.iter("testcase")]
    bad = sorted(tc.get("name") for tc in cases if tc.find("failure") is not None or tc.find("error") is not None)
    check(len(cases) == t["tests"], f"{path.name}: {len(cases)} testcase elements, tests={t['tests']}")
    check(len(bad) == t["failures"] + t["errors"], f"{path.name}: failed cases {bad} against the totals")
    check(sum(1 for tc in cases if tc.find("skipped") is not None) == t["skipped"], f"{path.name}: skipped cases")
    return t, sorted(tc.get("name") for tc in cases), bad


def rows(path):
    return [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]


def utc(text):
    return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")


def original_failure():
    d = E / "original-failure"
    report = (d / "failsafe-report.txt").read_text()
    for needle in ("Tests run: 3, Failures: 1, Errors: 0, Skipped: 0",
                   "RedisReconnectIT.restartsKeepASingleConnection",
                   "java.lang.AssertionError: Redis observer failed",
                   "Caused by: io.lettuce.core.RedisException: io.netty.channel.StacklessClosedChannelException",
                   "at dev.fleetrelay.dispatcher.Probe.clients(",
                   "at dev.fleetrelay.dispatcher.RedisReconnectIT$Samples.poll(",
                   "Caused by: io.netty.channel.StacklessClosedChannelException",
                   "at io.netty.channel.AbstractChannel$AbstractUnsafe.write("):
        check(needle in report, f"failsafe-report.txt lacks {needle!r}")
    summary = json.loads((d / "fixed-series-summary.json").read_text())
    t0 = summary["t0_ns"]
    for name in ("restart3-events.jsonl", "observer-around-stops.jsonl"):
        for r in rows(d / name):
            check(r["offset_ms"] == round((r["ns"] - t0) / 1e6, 1), f"{name}: seq {r['seq']} offset")
    r3 = rows(d / "restart3-events.jsonl")
    seqs = [r["seq"] for r in r3]
    check(seqs == list(range(seqs[0], seqs[-1] + 1)), "restart3-events.jsonl: rows are not contiguous")
    check(seqs[-1] == summary["events"] == summary["last_event"]["seq"]
          and r3[-1]["event"] == summary["last_event"]["event"], "restart3-events.jsonl does not end the series")
    by = {(r["event"], r["offset_ms"]): r for r in r3}
    check(("list", 16335.0) in by, "restart 3: no observer reply at +16335.0 ms")
    check(("list-start", 16435.2) in by, "restart 3: no CLIENT LIST start at +16435.2 ms")
    close = by.get(("route", 16435.3))
    check(close is not None and close["data"][0].startswith("close-pair 3 "), "restart 3: no route close at +16435.3 ms")
    stopped = [r for r in r3 if r["event"] == "stopped"]
    started = [r for r in r3 if r["event"] == "started"]
    check(len(stopped) == 1 and stopped[0]["data"][0] == 3 and stopped[0]["offset_ms"] == 16640.1, "restart 3 stop")
    check(len(started) == 1 and started[0]["data"][0] == 3 and started[0]["offset_ms"] == 18898.7, "restart 3 start")
    last_start = by.get(("list-start", 16435.2), {"seq": 0})["seq"]
    # The +16335.0 reply is the last one before the stop: no observer event lies between it and the next start.
    reply_seq = by.get(("list", 16335.0), {"seq": last_start})["seq"]
    between = [r["seq"] for r in r3
               if reply_seq < r["seq"] < last_start and r["event"] in ("list", "unavailable", "list-start")]
    check(reply_seq < last_start and not between,
          f"restart 3: observer events between the last reply and the next start: {between}")
    after = [r["seq"] for r in r3 if r["seq"] > last_start and r["event"] in ("list", "unavailable", "list-start")]
    check(not after, f"restart 3: observer events after +16435.2 ms: {after}")
    obs = rows(d / "observer-around-stops.jsonl")
    check([r["seq"] for r in obs] == sorted(r["seq"] for r in obs), "observer-around-stops.jsonl: rows out of order")
    # A row that appears in both excerpts must be the same row, and every restart 3 observer row is in both.
    r3_by_seq = {r["seq"]: r for r in r3}
    check({r["seq"] for r in obs if r["restart"] == 3} <= set(r3_by_seq),
          "restart 3 observer rows missing from restart3-events.jsonl")
    for r in obs:
        twin = r3_by_seq.get(r["seq"])
        if twin is not None:
            check({k: v for k, v in r.items() if k != "restart"} == twin, f"seq {r['seq']} differs between excerpts")
    for i in (1, 2):
        lap = [r for r in obs if r["restart"] == i]
        polls = [r for r in lap if r["event"] in ("list-start", "list", "unavailable")]
        texts = {r["data"][1] for r in polls if r["event"] == "unavailable"}
        check(texts == {"RedisConnectionException"}, f"restart {i}: unavailable texts {texts}")
        check(polls[0]["event"] == "list" and polls[-1]["event"] == "list"
              and sum(1 for r in polls if r["event"] == "list") == 2, f"restart {i}: reply bounds")
        # Between the two replies, every CLIENT LIST start but the last is answered by exactly one outage row, and the
        # last one by the second reply.
        inner = [r["event"] for r in polls[1:-1]]
        check(inner == ["list-start", "unavailable"] * (len(inner) // 2) + ["list-start"],
              f"restart {i}: poll sequence {inner}")
    lap3 = [r for r in obs if r["restart"] == 3]
    check([r["event"] for r in lap3] == ["list", "list-start", "stopped", "start-invoked", "started"],
          f"restart 3 observer rows: {[r['event'] for r in lap3]}")
    unavailable = [r for r in obs if r["event"] == "unavailable"]
    oe = summary["observer_events"]
    check(len(unavailable) == oe["unavailable"],
          f"{len(unavailable)} outage rows in the excerpt, {oe['unavailable']} in the series")
    # Every CLIENT LIST start of the series ended in a reply or an outage row, except the last one, which stopped the
    # observer.
    check(oe["list-start"] == oe["list"] + oe["unavailable"] + 1,
          f"series counts: list-start {oe['list-start']}, list {oe['list']}, unavailable {oe['unavailable']}")
    check(sorted({r["data"][1] for r in unavailable}) == summary["unavailable_texts"] == ["RedisConnectionException"],
          "series unavailable texts")
    return (f"original failure: restart 3 CLIENT LIST at +16435.2 ms, route close at +16435.3 ms, no observer event "
            f"after; restarts 1 and 2: {len(unavailable)} RedisConnectionException outages")


# A copy of lines 108-137 of RedisReconnectIT.java, the file that sources.sha256 pins: every mutation hunk must apply
# to it at its stated line.
CANDIDATE_FIRST_LINE = 108
CANDIDATE = """        /**
         * The {@code unavailable} event text when an observer command failed because Redis was unavailable, or null
         * when the observer must fail. A connect failure or a command timeout counts. A command can also race the real
         * shutdown after it obtains a connected handle: Lettuce then reports a "disconnected" message, or a
         * RedisException caused by the closed channel (netty's StacklessClosedChannelException, a subclass of
         * ClosedChannelException). Any other exception fails the observer.
         */
        static String unavailability(Throwable e) {
            if (e instanceof io.lettuce.core.RedisConnectionException
                    || e instanceof io.lettuce.core.RedisCommandTimeoutException) {
                return e.getClass().getSimpleName();
            }
            if (!(e instanceof io.lettuce.core.RedisException)) {
                return null;
            }
            if (e.getMessage() != null && e.getMessage().contains("disconnected")) {
                return e.getMessage();
            }
            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());
            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {
                if (cause instanceof java.nio.channels.ClosedChannelException) {
                    return e.getClass().getSimpleName() + "(" + cause.getClass().getSimpleName() + ")";
                }
            }
            return null;
        }

        void wake() {
            java.util.concurrent.locks.LockSupport.unpark(worker);
        }
""".splitlines()
# The change each mutation makes to that text: the old block, which occurs once, and its replacement.
BLOCKS = {
    "remove-branch": ("            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n",
        ""),
    "exact-class": ("if (cause instanceof java.nio.channels.ClosedChannelException) {",
        "if (cause.getClass() == java.nio.channels.ClosedChannelException.class) {"),
    "accept-any-redis": ("            }\n            return null;\n        }\n\n        void wake() {",
        "            }\n            return e.getClass().getSimpleName();\n        }\n\n        void wake() {"),
    "no-redis-guard": ("            if (!(e instanceof io.lettuce.core.RedisException)) {\n                return null;\n            }\n",
        ""),
    "no-cycle-guard": ("cause != null && seen.add(cause); cause = cause.getCause()",
        "cause != null; cause = cause.getCause()"),
    "root-cause-only": ("            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n",
        "            Throwable root = null;\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                root = cause;\n            }\n            if (root instanceof java.nio.channels.ClosedChannelException) {\n                return e.getClass().getSimpleName() + \"(\" + root.getClass().getSimpleName() + \")\";\n            }\n"),
    "walk-suppressed": ("                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n",
        "                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n            for (Throwable s : e.getSuppressed()) {\n                if (s instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + s.getClass().getSimpleName() + \")\";\n                }\n            }\n"),
    "name-contains-closed": ("if (cause instanceof java.nio.channels.ClosedChannelException) {",
        "if (cause.getClass().getSimpleName().contains(\"Closed\")) {"),
    "disconnected-first": ("        static String unavailability(Throwable e) {\n            if (e instanceof io.lettuce.core.RedisConnectionException\n",
        "        static String unavailability(Throwable e) {\n            if (e instanceof io.lettuce.core.RedisException && e.getMessage() != null\n                    && e.getMessage().contains(\"disconnected\")) {\n                return e.getMessage();\n            }\n            if (e instanceof io.lettuce.core.RedisConnectionException\n"),
    "walk-before-disconnected": ("            if (e.getMessage() != null && e.getMessage().contains(\"disconnected\")) {\n                return e.getMessage();\n            }\n            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n",
        "            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n            if (e.getMessage() != null && e.getMessage().contains(\"disconnected\")) {\n                return e.getMessage();\n            }\n"),
    "depth-two": ("cause != null && seen.add(cause); cause = cause.getCause()",
        "cause != null && seen.add(cause) && seen.size() <= 2; cause = cause.getCause()"),
    "class-keyed-cycle-guard": ("            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n",
        "            var seen = new java.util.HashSet<Class<?>>();\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause.getClass()); cause = cause.getCause()) {\n"),
    "disconnected-before-guard": ("            if (!(e instanceof io.lettuce.core.RedisException)) {\n                return null;\n            }\n            if (e.getMessage() != null && e.getMessage().contains(\"disconnected\")) {\n                return e.getMessage();\n            }\n",
        "            if (e.getMessage() != null && e.getMessage().contains(\"disconnected\")) {\n                return e.getMessage();\n            }\n            if (!(e instanceof io.lettuce.core.RedisException)) {\n                return null;\n            }\n"),
    "exact-redis-class": ("            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());\n",
        "            if (e.getClass() != io.lettuce.core.RedisException.class) {\n                return null;\n            }\n            var seen = java.util.Collections.newSetFromMap(new java.util.IdentityHashMap<Throwable, Boolean>());\n"),
    "constant-disconnected-text": ("                return e.getMessage();",
        "                return \"Connection disconnected\";"),
    "fixed-four-levels": ("cause != null && seen.add(cause); cause = cause.getCause()",
        "cause != null && seen.add(cause) && seen.size() <= 4; cause = cause.getCause()"),
    "reset-tolerant": ("if (cause instanceof java.nio.channels.ClosedChannelException) {",
        "if (cause instanceof java.nio.channels.ClosedChannelException || cause instanceof java.net.SocketException) {"),
    "direct-or-root": ("            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n",
        "            Throwable root = null;\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                root = cause;\n            }\n            for (Throwable cause : new Throwable[] {e.getCause(), root}) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n"),
    "direct-subclass-only": ("if (cause instanceof java.nio.channels.ClosedChannelException) {",
        "if (cause.getClass() == java.nio.channels.ClosedChannelException.class\n                        || cause.getClass().getSuperclass() == java.nio.channels.ClosedChannelException.class) {"),
    "first-two-or-root": ("            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n",
        "            Throwable root = null;\n            for (Throwable cause = e.getCause(); cause != null && seen.add(cause); cause = cause.getCause()) {\n                root = cause;\n            }\n            Throwable second = e.getCause() == null ? null : e.getCause().getCause();\n            for (Throwable cause : new Throwable[] {e.getCause(), second, root}) {\n                if (cause instanceof java.nio.channels.ClosedChannelException) {\n                    return e.getClass().getSimpleName() + \"(\" + cause.getClass().getSimpleName() + \")\";\n                }\n            }\n"),
}
FAILED = {
    "none": [],
    "remove-branch": ["closedChannelCauseIsUnavailable", "closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable",
                      "closedChannelOneLevelDeeperIsUnavailable", "closedChannelWithItsOwnCauseIsUnavailable",
                      "nettySubclassAsLettuceReportsItIsUnavailable", "nettySubclassOneLevelDeeperIsUnavailable",
                      "subclassesAtAnyDepthAreUnavailable"],
    "exact-class": ["closedChannelWithItsOwnCauseIsUnavailable", "nettySubclassAsLettuceReportsItIsUnavailable",
                    "nettySubclassOneLevelDeeperIsUnavailable", "subclassesAtAnyDepthAreUnavailable"],
    "accept-any-redis": ["causeCycleEnds", "closedChannelOnlyInSuppressedFailsTheObserver", "errReplyFailsTheObserver",
                         "existingFormsStayUnavailableWithTheirOldText", "otherClosedExceptionFailsTheObserver",
                         "otherConnectionFailuresFailTheObserver", "unrelatedCauseFailsTheObserver"],
    "no-redis-guard": ["nonRedisExceptionFailsTheObserver"],
    "no-cycle-guard": ["causeCycleEnds"],
    "root-cause-only": ["closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable",
                        "closedChannelWithItsOwnCauseIsUnavailable"],
    "walk-suppressed": ["closedChannelOnlyInSuppressedFailsTheObserver"],
    "name-contains-closed": ["otherClosedExceptionFailsTheObserver", "unrelatedCauseFailsTheObserver"],
    "disconnected-first": ["overlappingFormsKeepTheirOldText"],
    "walk-before-disconnected": ["overlappingFormsKeepTheirOldText"],
    "depth-two": ["closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable"],
    "class-keyed-cycle-guard": ["closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable"],
    "disconnected-before-guard": ["nonRedisExceptionFailsTheObserver"],
    "exact-redis-class": ["closedChannelCauseIsUnavailable"],
    "constant-disconnected-text": ["existingFormsStayUnavailableWithTheirOldText"],
    "fixed-four-levels": ["closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable"],
    "reset-tolerant": ["unrelatedCauseFailsTheObserver"],
    "direct-or-root": ["closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable"],
    "first-two-or-root": ["closedChannelDeepInAChainWithRepeatedWrappersIsUnavailable"],
    "direct-subclass-only": ["subclassesAtAnyDepthAreUnavailable"],
}


def mutations():
    d = E / "mutations"
    results = json.loads((d / "results.json").read_text())
    check([r["copy"] for r in results] == list(FAILED), f"mutation set {[r['copy'] for r in results]}")
    previous_end = None
    for r in results:
        t, names, bad = totals(d / f"{r['copy']}.xml", CLASSIFICATION)
        check({k: r[k] for k in COUNTS} == t, f"mutations/{r['copy']}: totals {t} against results.json")
        check(r["failed_tests"] == bad == FAILED.get(r["copy"]), f"mutations/{r['copy']}: failed tests {bad}")
        check(t["tests"] == CLASSIFICATION_TESTS and t["errors"] == 0 and t["skipped"] == 0,
              f"mutations/{r['copy']}: {t}")
        check(r["maven_exit"] == (0 if r["copy"] == "none" else 1), f"mutations/{r['copy']}: exit {r['maven_exit']}")
        # The copies ran one after another.
        start, end = utc(r["start_utc"]), utc(r["end_utc"])
        check(start <= end and (previous_end is None or previous_end <= start), f"mutations/{r['copy']}: run times")
        previous_end = end
        if r["copy"] == "none":
            check({n for b in FAILED.values() for n in b} <= set(names), "mutations/none: unknown test names")
            continue
        lines = (d / f"{r['copy']}.diff").read_text().splitlines()
        removed = [ln[1:] for ln in lines if ln.startswith("-") and not ln.startswith("---")]
        added = [ln[1:] for ln in lines if ln.startswith("+") and not ln.startswith("+++")]
        heads = [ln for ln in lines if ln.startswith("@@")]
        check(len(heads) == 1, f"mutations/{r['copy']}.diff: not one hunk")
        check(lines[:2] == ["--- candidate/java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/RedisReconnectIT.java",
                            "+++ mutated/java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/RedisReconnectIT.java"],
              f"mutations/{r['copy']}.diff: headers")
        # The hunk's old side must be the candidate's text at the stated line, and its new side must differ. The old
        # side must not be empty: a "-N,0" hunk inserts after line N, which the comparison below does not model.
        m = re.match(r"^@@ -(\d+),(\d+) \+(\d+),(\d+) @@", heads[0]) if len(heads) == 1 else None
        body = lines[3:]
        before = [ln[1:] for ln in body if ln[:1] in (" ", "-")]
        after = [ln[1:] for ln in body if ln[:1] in (" ", "+")]
        at = int(m.group(1)) - CANDIDATE_FIRST_LINE if m else -1
        applies = (m is not None and 0 <= at and len(before) > 0 and CANDIDATE[at:at + len(before)] == before
                   and int(m.group(2)) == len(before) and int(m.group(4)) == len(after) and before != after
                   and m.group(3) == m.group(1) and all(ln[:1] in (" ", "-", "+") for ln in body))
        check(applies, f"mutations/{r['copy']}.diff: does not apply to the candidate method")
        # Applied, the hunk must make exactly the mutation's change, at the place where its old block is.
        text = "\n".join(CANDIDATE) + "\n"
        old, new = BLOCKS.get(r["copy"], ("\0", ""))
        mutated = "\n".join(CANDIDATE[:at] + after + CANDIDATE[at + len(before):]) + "\n" if applies else None
        check(text.count(old) == 1 and mutated == text.replace(old, new) and bool(removed or added),
              f"mutations/{r['copy']}.diff: not the {r['copy']} mutation")
    return "mutations: " + ", ".join(f"{r['copy']} {r['failures']}/{r['tests']} failed" for r in results)


def maven_modules(log, name="log"):
    """Per-module Surefire/Failsafe results; each must equal the sum of its per-class lines."""
    plugin = re.compile(r"^\[INFO\] --- (surefire|failsafe):[^ ]+ \(([^)]+)\) @ (\S+) ---$")
    result = re.compile(r"^\[(?:INFO|WARNING|ERROR)\] Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)$")
    per_class = re.compile(r"^\[(?:INFO|WARNING|ERROR)\] Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+), "
                           r"Time elapsed: .* -- in \S+$")
    cur, mods, classes = None, [], []
    for ln in log.splitlines():
        m = plugin.match(ln)
        if m:
            cur, classes = (m.group(3), m.group(1), m.group(2)), []
            continue
        m = per_class.match(ln)
        if m and cur:
            classes.append(tuple(map(int, m.groups())))
            continue
        m = result.match(ln)
        if m and cur:
            counts = tuple(map(int, m.groups()))
            check(tuple(map(sum, zip(*classes))) == counts if classes else counts == (0, 0, 0, 0),
                  f"{name}: {cur[0]} {cur[1]} summary {counts} is not the sum of its {len(classes)} class lines")
            mods.append({"module": cur[0], "plugin": cur[1], "execution": cur[2], **dict(zip(COUNTS, counts))})
            cur = None
    return mods


def class_line(log, cls):
    """(tests, failures, errors, skipped, seconds) of the one per-class result line of cls in a Maven log."""
    found = re.findall(r"^\[(?:INFO|WARNING|ERROR)\] Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+), "
                       r"Time elapsed: ([0-9.]+) s -- in " + re.escape(cls) + "$", log, re.M)
    return [tuple(map(int, f[:4])) + (float(f[4]),) for f in found]


def classification_in(log, name):
    lines = class_line(log, CLASSIFICATION)
    check(len(lines) == 1 and lines[0][:4] == (CLASSIFICATION_TESTS, 0, 0, 0),
          f"{name}: RedisObserverClassificationTest lines {lines}")
    sf = [m for m in maven_modules(log, name) if m["module"] == "dispatcher" and m["plugin"] == "surefire"]
    check(len(sf) == 1 and sf[0]["tests"] >= CLASSIFICATION_TESTS, f"{name}: dispatcher Surefire result {sf}")
    return sf


def runs():
    d = E / "runs"
    focused = json.loads((d / "focused.json").read_text())
    clean = json.loads((d / "clean-verify.json").read_text())
    check([r["run"] for r in focused] == [f"focused-{i:02d}" for i in range(1, 11)], "focused run list")
    want = ["autoReconnectWithoutClosingTheOldConnectionExceedsOne",
            "frozenCommandsDeferInsideTheTimeoutAndPublishAfterThaw", "restartsKeepASingleConnection"]
    previous = utc(clean["log_written_utc"])
    for r in focused:
        t, names, bad = totals(d / f"{r['run']}.xml", RECONNECT)
        check({k: r[k] for k in COUNTS} == t, f"{r['run']}: totals against focused.json")
        check(t == {"tests": 3, "failures": 0, "errors": 0, "skipped": 0}, f"{r['run']}: {t}")
        check(names == want == r["testcases"], f"{r['run']}: test cases {names}")
        xml_time = float(suites(d / f"{r['run']}.xml")[0].get("time"))
        check(xml_time == r["time_s"], f"{r['run']}: time")
        check(r["exit"] == 0 and r["argv"] == FOCUSED_ARGV, f"{r['run']}: argv")
        # The focused runs followed the clean verify, one after another.
        check(previous < utc(r["log_written_utc"]), f"{r['run']}: log time")
        previous = utc(r["log_written_utc"])
        log = gzip.open(d / f"{r['run']}.maven.log.gz", "rt").read()
        check("[INFO] BUILD SUCCESS" in log, f"{r['run']}: no BUILD SUCCESS in the log")
        fs = [m for m in maven_modules(log, r["run"]) if m["module"] == "dispatcher" and m["plugin"] == "failsafe"]
        check(len(fs) == 1 and {k: fs[0][k] for k in COUNTS} == t, f"{r['run']}: log Failsafe result {fs}")
        # Maven prints the suite time rounded to hundredths; it must be this run's report.
        it = class_line(log, RECONNECT)
        check(len(it) == 1 and it[0][:4] == (3, 0, 0, 0) and abs(it[0][4] - xml_time) <= 0.006,
              f"{r['run']}: log RedisReconnectIT line {it} against the report time {xml_time}")
        sf = classification_in(log, r["run"])
        check(len(sf) == 1 and sf[0]["tests"] == CLASSIFICATION_TESTS, f"{r['run']}: only the classification test")
    log = gzip.open(d / "clean-verify.maven.log.gz", "rt").read()
    mods = maven_modules(log, "clean verify")
    check(mods == clean["modules"], "clean verify: module results differ from the committed log")
    tot = {k: sum(m[k] for m in mods) for k in COUNTS}
    check(tot == clean["total"], f"clean verify: module sum {tot} against total {clean['total']}")
    check(tot["failures"] == tot["errors"] == tot["skipped"] == 0, f"clean verify: {tot}")
    check(tot["tests"] >= clean["floor"], f"clean verify: {tot['tests']} tests below the floor {clean['floor']}")
    check(clean["report_totals_after_acceptance"] == tot, "clean verify: module sum against the report totals")
    tail = [ln for ln in log.splitlines() if re.match(r"^\[INFO\] (BUILD SUCCESS|BUILD FAILURE|Total time:)", ln)]
    check(tail == clean["maven"] and "[INFO] BUILD SUCCESS" in tail, f"clean verify: Maven status {tail}")
    check(clean["exit"] == 0 and clean["argv"] == ["java/scripts/mvn", "-B", "clean", "verify"], "clean verify: argv")
    rc = [m for m in mods if m["module"] == "dispatcher" and m["plugin"] == "failsafe"]
    check(len(rc) == 1, "clean verify: one dispatcher Failsafe result")
    classification_in(log, "clean verify")
    check(len(class_line(log, RECONNECT)) == 1 and class_line(log, RECONNECT)[0][:4] == (3, 0, 0, 0),
          "clean verify: RedisReconnectIT line")
    return (f"runs: clean verify {tot['tests']} tests, 0 failures/errors/skips (floor {clean['floor']}); "
            f"10 focused runs, 3/3 each")


def public():
    """Only regular files and readable directories, no __pycache__; no absolute home path in any file, raw or
    decompressed; gzip data only in *.gz files, with a bare header."""
    home = re.compile(r"/home/[A-Za-z0-9_]")
    n = 0
    for p in sorted(E.rglob("*")):
        rel = p.relative_to(E)
        name = str(rel)
        if p.is_symlink() or not (p.is_file() or p.is_dir()):
            check(False, f"{name}: not a regular file or directory")
            continue
        if "__pycache__" in rel.parts:
            check(False, f"{name}: __pycache__ in the evidence directory")
            continue
        if p.is_dir():
            # rglob silently skips a directory it cannot list, so such a directory is itself a failed check.
            check(os.access(p, os.R_OK | os.X_OK), f"{name}: unreadable directory")
            continue
        raw = p.read_bytes()
        texts = [raw.decode("latin-1")]
        if raw[:2] == b"\x1f\x8b" or p.suffix == ".gz":
            # Gzip only as *.gz, deflate, no optional header fields (flags 0), no time.
            check(p.suffix == ".gz" and raw[:4] == b"\x1f\x8b\x08\x00" and raw[4:8] == b"\0\0\0\0",
                  f"{name}: not a *.gz file with a bare gzip header")
            try:
                # One member only, so that the header checked above is the only header.
                d = zlib.decompressobj(31)
                texts.append(d.decompress(raw).decode(errors="replace"))
                check(d.eof and not d.unused_data, f"{name}: not exactly one gzip member")
            except zlib.error as e:
                check(False, f"{name}: unreadable gzip data: {e}")
            if p.name.endswith(".maven.log.gz") and len(texts) == 2:
                # The logs replace the build root, the home directory and the account name, and hold no host name.
                check("<host>" not in texts[1], f"{name}: host name marker")
                check("\ufffd" not in texts[1], f"{name}: replaced bytes")
        check(not any(home.search(t) for t in texts), f"{name}: absolute home path")
        n += 1
    check(n > 0, "public: no files")
    return f"public: {n} files without absolute home paths"


def table(text, heading):
    """The Markdown table rows of the section with this heading, as lists of cells."""
    m = re.search(r"^## " + re.escape(heading) + r"\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    check(m is not None, f"P2-15.md: no section {heading!r}")
    out = []
    for ln in (m.group(1) if m else "").splitlines():
        if ln.startswith("|") and not re.match(r"^\|[-:| ]+\|$", ln):
            out.append([c.strip() for c in ln.strip().strip("|").split("|")])
    return out[1:]


def document():
    """The numbers in P2-15.md's tables against this directory."""
    if not DOC.exists():
        check(False, f"{DOC} is missing")
        return "document: missing"
    text = DOC.read_text()
    none = json.loads((E / "mutations/results.json").read_text())[0]
    _, names, _ = totals(E / "mutations/none.xml", CLASSIFICATION)
    tests = [re.sub(r"^`(\w+)`$", r"\1", r[0]) for r in table(text, "Tests")]
    check(sorted(tests) == names and none["copy"] == "none", f"P2-15.md Tests table {sorted(tests)} against {names}")
    # The offsets of the Cause table are the ones checked against the restart 3 rows above.
    offsets = [cells[0] for cells in table(text, "Cause")]
    check(offsets == ["16335.0", "16435.2", "16435.3", "16640.1", "18898.7"], f"P2-15.md Cause table {offsets}")
    results = {r["copy"]: r for r in json.loads((E / "mutations/results.json").read_text())}
    seen = []
    for cells in table(text, "Mutations"):
        copy = "none" if cells[0] == "Unmutated" else cells[0].strip("`")
        seen.append(copy)
        r = results.get(copy, {})
        m = re.match(r"^(\d+) of (\d+)\b", cells[3])
        check(r and cells[2] == str(r["maven_exit"]) and m is not None
              and (int(m.group(1)), int(m.group(2))) == (r["failures"] + r["errors"], r["tests"]),
              f"P2-15.md Mutations row {cells}")
        # A row that names the failed tests names exactly the failed tests.
        named = re.findall(r"`([a-z]\w+)`", cells[3])
        check(not named or sorted(named) == r.get("failed_tests"), f"P2-15.md Mutations row {copy}: names {named}")
    check(seen == list(results), f"P2-15.md Mutations rows {seen}")
    clean = json.loads((E / "runs/clean-verify.json").read_text())
    ttime = next(ln.split("Total time:")[1].strip() for ln in clean["maven"] if "Total time:" in ln)
    disp = {m["plugin"]: m for m in clean["modules"] if m["module"] == "dispatcher"}
    want = [[f"All modules (BUILD SUCCESS, {ttime})"] + [str(clean["total"][k]) for k in COUNTS],
            ["dispatcher, Surefire"] + [str(disp["surefire"][k]) for k in COUNTS],
            ["dispatcher, Failsafe"] + [str(disp["failsafe"][k]) for k in COUNTS]]
    runs_tables = re.search(r"^## Runs\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    body = runs_tables.group(1) if runs_tables else ""
    got = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in body.splitlines()
           if ln.startswith("| All modules") or ln.startswith("| dispatcher, ")]
    check(got == want, f"P2-15.md clean verify rows {got}")
    check(f"floor for this revision is {clean['floor']} tests" in body, "P2-15.md floor sentence")
    focused = json.loads((E / "runs/focused.json").read_text())
    frows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in body.splitlines() if ln.startswith("| [")]
    wantf = [[f"[{r['run'][-2:]}](../../evidence/2026-11-30-redis-observer/runs/{r['run']}.xml)"]
             + [str(r[k]) for k in COUNTS] + [f"{r['time_s']:.1f}"] for r in focused]
    check(frows == wantf, "P2-15.md focused run rows")
    first = table(text, "Commands")[0] if table(text, "Commands") else []
    total = clean["total"]
    check(first == ["`java/scripts/mvn -B clean verify`", str(clean["exit"]),
                    f"BUILD SUCCESS in {ttime}. {total['tests']} tests, {total['failures']} failures, "
                    f"{total['errors']} errors, {total['skipped']} skipped."],
          f"P2-15.md Commands row {first}")
    # Every link of either document that resolves into this directory names a file here: inline links, with or without
    # angle brackets, a fragment or a title, and reference definitions, whatever relative path they take.
    link = re.compile(r"\]\(\s*<?([^)\s>#]*)[^)]*\)|^ {0,3}\[[^\]]+\]:\s*<?([^\s>#]*)", re.M)
    for doc in (DOC, E / "README.md"):
        for inline, ref in link.findall(doc.read_text()):
            target = inline or ref
            if not target or re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", target):
                continue
            path = (doc.parent / target).resolve()
            if path == E or E in path.parents:
                check(path.is_file(), f"{doc.name}: link to missing {target}")
    return f"document: {len(tests)} tests, {len(seen)} mutation rows, {len(frows)} focused rows match"


def main():
    for section in (original_failure, mutations, runs, public, document):
        try:
            print(section())
        except Exception as e:  # a missing or unreadable file is a failed check, not a crash
            check(False, f"{section.__name__}: {type(e).__name__}: {e}")
            print(f"{section.__name__}: stopped")
    if problems:
        print("FAIL")
        for p in problems:
            print(" -", p)
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
