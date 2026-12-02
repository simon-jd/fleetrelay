#!/usr/bin/env python3
"""Recompute the P3-12 evidence results from the text files in this directory.

    python3 -B docs/evidence/2026-12-02-phase3-gowire-cancel/check.py
"""
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOC = HERE.parents[1] / "java-port" / "phase3" / "P3-12.md"
GOWIRE = "java/fleetrelay-it/src/test/java/dev/fleetrelay/it/GoWire.java"
CLASS_TESTS = 26
WINDOW = "responseCompletingInTheInterruptedSendWindowIsClosed"
AWAIT = "abortCancelsTheExchangeWhileTheExchangeThreadIsHeldBeforeTheHeaders"
BODY = "abortClosesTheBodyWhileTheExchangeThreadIsHeldBeforeTheRead"
EOF_LINE = "at dev.fleetrelay.it.HarnessLifecycleTest.heldCall(HarnessLifecycleTest.java:218)"
MUTANTS = {
    # name: (lines the diff removes, lines it adds, tests whose four rows fail)
    "m1": (1, 0, {BODY}),
    "m2": (1, 0, {BODY}),
    "m3": (3, 0, {AWAIT}),
    "m23": (4, 0, {WINDOW, AWAIT, BODY}),
    "w": (4, 1, {WINDOW, AWAIT}),
}
EXPECTED = sorted([
    "README.md",
    "RegParent.java",
    "RstChild.java",
    "rst-failure-excerpt.txt",
    "rst-probe.txt",
    "base-copy.diff",
    "base-reproduction.txt",
    "check.py",
    "clean-verify.txt",
    "commands.txt",
    "fix-reproduction.txt",
    "focused-runs.txt",
    "host-state.txt",
    "original-failure-excerpt.txt",
    "window-control.txt",
    "mutant-runs.txt",
    *(f"mutant-{name}.diff" for name in MUTANTS),
])
RUN = re.compile(r"^(\d+) tests=(\d+) failures=(\d+) errors=(\d+) skipped=(\d+)$")
REPORT = re.compile(r"^(\S+) (surefire|failsafe) (\S+) tests=(\d+) failures=(\d+) errors=(\d+) skipped=(\d+)$")
TOTAL = re.compile(r"^reports=(\d+) tests=(\d+) failures=(\d+) errors=(\d+) skipped=(\d+)$")
ROW = re.compile(r"dev\.fleetrelay\.it\.HarnessLifecycleTest\.(\w+)\(Read, boolean\)\[([1-4])\]")
HOME = re.compile(r"/home/[a-z]")


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def text(name):
    return (HERE / name).read_text(encoding="utf-8")


def need(name, body, needles):
    for needle in needles:
        if needle not in body:
            fail(f"{name} missing {needle!r}")


def clean_verify():
    """Per-report lines of the strict clean verify; returns the totals line as written."""
    lines = text("clean-verify.txt").splitlines()
    if "Exit: 0" not in lines:
        fail("clean-verify.txt does not record exit 0")
    rows, totals = {}, []
    for line in lines:
        match = REPORT.fullmatch(line)
        if match:
            key = match.group(1, 2, 3)
            if key in rows:
                fail(f"clean-verify.txt repeats {key}")
            rows[key] = tuple(int(g) for g in match.groups()[3:])
        elif TOTAL.fullmatch(line):
            totals.append(line)
    if len(totals) != 1:
        fail(f"clean-verify.txt has {len(totals)} totals lines")
    reports, tests, failures, errors, skipped = (int(g) for g in TOTAL.fullmatch(totals[0]).groups())
    sums = tuple(sum(v[i] for v in rows.values()) for i in range(4))
    if (len(rows), *sums) != (reports, tests, failures, errors, skipped):
        fail(f"clean-verify.txt totals {totals[0]} != recomputed reports={len(rows)} {sums}")
    if failures or errors or skipped:
        fail(f"clean verify has failures, errors or skips: {totals[0]}")
    for key, want in ((("fleetrelay-it", "surefire", "dev.fleetrelay.it.HarnessLifecycleTest"), CLASS_TESTS),
                      (("fleetrelay-it", "surefire", "dev.fleetrelay.it.GoWireTest"), 6)):
        if rows.get(key, (None,))[0] != want:
            fail(f"clean verify: {key} is {rows.get(key)}, expected tests={want}")
    it = rows.get(("fleetrelay-it", "failsafe", "dev.fleetrelay.it.RealServicesDeliverCommandToSimulatorIT"))
    if not it or it[0] < 1:
        fail("clean verify did not run RealServicesDeliverCommandToSimulatorIT")
    return totals[0]


def diff_lines(name):
    diff = text(name).splitlines()
    if diff[:2] != [f"--- a/{GOWIRE}", f"+++ b/{GOWIRE}"]:
        fail(f"{name} does not patch GoWire.java")
    body = diff[2:]
    if any(line.startswith(("--- ", "+++ ")) for line in body):
        fail(f"{name} patches more than one file")
    removed = [line[1:] for line in body if line.startswith("-")]
    added = [line[1:] for line in body if line.startswith("+")]
    return removed, added


def base_copy():
    """The base copy writes HTTP.send out and adds the holds; every other base line, both catch blocks included,
    stays, and it adds no close or cancel of its own on the caller side."""
    removed, added = diff_lines("base-copy.diff")
    if removed != ["            var response = HTTP.send(request, HttpResponse.BodyHandlers.ofInputStream());"]:
        fail(f"base-copy.diff must remove exactly the HTTP.send line, removes {removed}")
    for needle in ("            var response = jdkSend(request);",
                   "            holdAt(Point.BODY, null);",
                   "        if (Thread.interrupted()) {",
                   "        return awaitSend(HTTP.sendAsync(request, HttpResponse.BodyHandlers.ofInputStream()));",
                   "        holdAt(Point.AWAIT, pending);",
                   "            return pending.get();",
                   "            holdAt(Point.INTERRUPTED, pending);",
                   "    static volatile Hold hold;"):
        if needle not in added:
            fail(f"base-copy.diff does not add {needle!r}")
    at = added.index("            holdAt(Point.INTERRUPTED, pending);")
    if added[at + 1:at + 3] != ["            pending.cancel(true);", "            throw ie;"]:
        fail("base-copy.diff: the INTERRUPTED hold is not right before cancel and rethrow")
    for line in added:
        if re.search(r"[Ii]nflight|closeQuietly|\.close\(\)|exchange\.cancel", line):
            fail(f"base-copy.diff adds a caller-side close or cancel: {line!r}")


def failing_rows(section):
    rows = set()
    for line in section.splitlines():
        if line.endswith(" ERROR") or "<<< ERROR!" in line or "<<< FAILURE!" in line and " -- in " not in line:
            match = ROW.search(line)
            if match is None:
                fail(f"unparsed failing row: {line}")
            rows.add((match.group(1), int(match.group(2))))
    return rows


def all_rows(tests):
    return {(test, row) for test in tests for row in (1, 2, 3, 4)}


def reproductions():
    base = text("base-reproduction.txt")
    need("base-reproduction.txt", base, ("Exit: 1", "Tests run: 12, Failures: 0, Errors: 12, Skipped: 0"))
    if failing_rows(base) != all_rows({WINDOW, AWAIT, BODY}):
        fail(f"base reproduction rows {sorted(failing_rows(base))}")
    if base.count("java.net.SocketTimeoutException: Read timed out") != 12 or base.count(EOF_LINE) != 12:
        fail("base reproduction: not every row times out at the EOF assertion")
    control = text("window-control.txt")
    need("window-control.txt", control, ("Exit: 0", "Tests run: 4, Failures: 0, Errors: 0, Skipped: 0",
                                         f"-Dtest=HarnessLifecycleTest#{WINDOW} "))
    if failing_rows(control):
        fail("window control has failing rows")
    fix = text("fix-reproduction.txt")
    need("fix-reproduction.txt", fix, ("Exit: 0", f"Tests run: {CLASS_TESTS}, Failures: 0, Errors: 0, Skipped: 0",
                                       "Tests run: 32, Failures: 0, Errors: 0, Skipped: 0", "BUILD SUCCESS"))
    if failing_rows(fix):
        fail("fix reproduction has failing rows")


def mutants():
    runs = text("mutant-runs.txt")
    sections = dict(re.findall(r"^== (\w+)\n(.*?)(?=^== |\Z)", runs, re.M | re.S))
    if sorted(sections) != sorted(MUTANTS):
        fail(f"mutant-runs.txt sections {sorted(sections)}")
    for name, (n_removed, n_added, tests) in MUTANTS.items():
        removed, added = diff_lines(f"mutant-{name}.diff")
        if (len(removed), len(added)) != (n_removed, n_added):
            fail(f"mutant-{name}.diff removes {len(removed)} and adds {len(added)} lines")
        section = sections[name]
        errors = 4 * len(tests)
        need(f"mutant {name}", section,
             ("Exit: 1", f"Tests run: {CLASS_TESTS}, Failures: 0, Errors: {errors}, Skipped: 0",
              "Causes: java.net.SocketTimeoutException: Read timed out", f"Location: {EOF_LINE}"))
        if failing_rows(section) != all_rows(tests):
            fail(f"mutant {name} rows {sorted(failing_rows(section))}, expected {sorted(all_rows(tests))}")


def rst():
    """The reset seen once by the test before awaitClientRead, and the probe that lands an abort in its gap."""
    excerpt = text("rst-failure-excerpt.txt")
    need("rst-failure-excerpt.txt", excerpt, (
        "hangingResponseIsClosedOnTimeoutOrInterrupt(Read, boolean)[4]", "java.net.SocketException: Connection reset",
        "HarnessLifecycleTest.java:118)", "Tests run: 26, Failures: 0, Errors: 1, Skipped: 0"))
    probe = text("rst-probe.txt")
    found = {}
    for variant, read, mode, _, body in re.findall(
            r"^== (base|fix) (ALL|JSON) (hold now|control now|hold await)(?: attempt (\d+))?\n(.*?)(?=^== |\Z)",
            probe, re.M | re.S):
        found.setdefault((variant, read, mode), []).append(body)
    want = {
        "hold now": "RESULT interrupted while the read registration was not applied: "
                    "PEER java.net.SocketException: Connection reset",
        "control now": "RESULT interrupted at once: PEER EOF",
        "hold await": "RESULT interrupted after the client read the response bytes: PEER EOF",
    }
    cases = [(v, r, m) for v in ("base", "fix") for r in ("ALL", "JSON") for m in want]
    if sorted(found) != sorted(cases):
        fail(f"rst-probe.txt cases {sorted(found)}")
    for case in cases:
        *setup_failures, last = found[case]
        for body in setup_failures:
            if "RESULT " in body or "eof in request headers" not in body:
                fail(f"rst-probe.txt {case}: an earlier attempt that is not a set-up failure")
        results = [line.removeprefix("  | ") for line in last.splitlines() if line.startswith("  | RESULT ")]
        if len(results) != 1 or not results[0].startswith(want[case[2]]):
            fail(f"rst-probe.txt {case}: {results}")
        need(f"rst-probe.txt {case}", last, ("Exit: 0", "failure=dev.fleetrelay.it.GoWire$RequestException: ",
                                              ": interrupted", "PARENT resumeReadEvent hit on thread "))
        if case[2] == "control now":
            need(f"rst-probe.txt {case}", last, ("PARENT control: nothing suspended",))
        else:
            need(f"rst-probe.txt {case}", last, ("PARENT suspended thread HttpClient-1-SelectorManager",))
        if case[2] == "hold await":
            need(f"rst-probe.txt {case}", last, ("CHILD unread bytes in the client socket 1 s after the write: 42",
                                                  "CHILD unread bytes reached 0 after "))
    return sum(len(v) for v in found.values())


def main():
    names = sorted(p.name for p in HERE.iterdir())
    if names != EXPECTED:
        fail(f"directory entries {names} != {EXPECTED}")
    for name in EXPECTED:
        path = HERE / name
        if path.is_symlink() or not path.is_file():
            fail(f"{name} is not a regular file")
        body = path.read_text(encoding="utf-8")
        if "\0" in body:
            fail(f"{name} contains a NUL")
        if HOME.search(body):
            fail(f"{name} contains a home path")
    readme = text("README.md")
    for name in EXPECTED:
        if name not in readme:
            fail(f"README does not name {name}")
    runs = text("focused-runs.txt").splitlines()
    if len(runs) != 30:
        fail(f"focused-runs.txt has {len(runs)} lines")
    for index, line in enumerate(runs, 1):
        match = RUN.fullmatch(line)
        if match is None:
            fail(f"bad focused line: {line}")
        number, tests, failures, errors, skipped = (int(g) for g in match.groups())
        if number != index or (tests, failures, errors, skipped) != (CLASS_TESTS, 0, 0, 0):
            fail(f"unexpected focused line: {line}")
    verify_total = clean_verify()
    base_copy()
    reproductions()
    mutants()
    attempts = rst()
    doc = DOC.read_text(encoding="utf-8")
    if HOME.search(doc):
        fail("package doc contains a home path")
    need("package doc", doc, (
        f"Every focused run is tests={CLASS_TESTS} failures=0 errors=0 skipped=0.",
        "SocketTimeoutException: Read timed out",
        "HarnessLifecycleTest.java:117",
        "HarnessLifecycleTest.java:218",
        "HarnessLifecycleTest.java:119",
        "Connection reset",
        "awaitClientRead",
        "Tests 12, failures 0, errors 12, skipped 0.",
        "9ae862c1a6995609e044fdd59d680669fcf67ddf952e25d32bac20d72f3fd454",
        "427edb36d86a57af60acc9b34e22014d8a588b9624e5a11c7b678ceaad864ccb",
        "network_failure",
        "concurrency",
        verify_total,
        *(f"| {name} |" for name in MUTANTS),
    ))
    need("README.md", readme, (verify_total,))
    original = text("original-failure-excerpt.txt")
    need("original-failure-excerpt.txt", original, (
        "hangingResponseIsClosedOnTimeoutOrInterrupt(Read, boolean)[2]", "HarnessLifecycleTest.java:117",
        "SocketTimeoutException: Read timed out", "Tests run: 14, Failures: 0, Errors: 1, Skipped: 0"))
    host = text("host-state.txt")
    need("host-state.txt", host, ("label: p3-12", "git_sha:", "git_dirty_files:"))
    sha = next(line.split("git_sha:", 1)[1].strip() for line in host.splitlines() if line.startswith("git_sha:"))
    dirty = next(line.split("git_dirty_files:", 1)[1].strip()
                 for line in host.splitlines() if line.startswith("git_dirty_files:"))
    if sha not in doc or f"git_dirty_files: {dirty}" not in doc:
        fail(f"package doc does not quote git_sha {sha} and git_dirty_files {dirty}")
    print(f"check.py: 30 focused runs, tests={CLASS_TESTS} failures=0 errors=0 skipped=0; base errors=12; "
          f"control passes; fix tests=32; mutants {', '.join(MUTANTS)} fail as listed; reset probe 12 cases "
          f"({attempts} attempts) as listed; clean verify {verify_total}")


if __name__ == "__main__":
    main()
