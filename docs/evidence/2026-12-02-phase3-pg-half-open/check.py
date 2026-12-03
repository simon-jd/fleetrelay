#!/usr/bin/env python3
"""Recompute and check the P3-3 evidence (docs/java-port/phase3/P3-3.md). Run as python3 -B from anywhere.

 1. Every TSV row of detection-times/ names a test method whose cases all passed in the copied reports, and every
    copied report belongs to a TSV class, an in-build negative control's class, or a class whose positive cases
    are required below. No case of a copied report was skipped.
 2. Every TSV row's UTC time, and every copied file's recorded modification time, lies inside the run's window
    (detection-times/run.txt); the copies themselves do not keep modification times once committed.
 3. The detection table of P3-3.md is exactly the bounded TSV rows, with the same values; each value is within its
    bound.
 4. While this directory is not committed, detection-times/sources.sha256 matches the working tree, so the numbers
    belong to the code being accepted. Once committed this check is skipped (later packages change those files).
 5. Each saved negative control failed on its named assertions and passed the others, on the same sources as the
    detection run (a mutation control is checked by its patch instead); each in-build negative control passed
    (it passes only when its positive case's assertion throws). The positive cases named below also passed.
 6. No file name or content holds the host name, the account name or a home-directory path.
 7. Every image row of the detection run and of each saved negative control is well-formed and inside that run's
    window. A class in IMAGES whose report was copied has at least one row per required tag, recorded no later than
    that report was written, and each tag has one image ID in the run. A saved control with no image row fails.
"""
import datetime as dt
import getpass
import hashlib
import pathlib
import re
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DOC = ROOT / "docs/java-port/phase3/P3-3.md"
DET = HERE / "detection-times"
NEG = HERE / "negative-controls"

IN_BUILD = {
    "StoreHalfOpenIT": ["withoutBoundsAFrozenReadStaysBlocked", "withoutTheWatchdogAFrozenWriteStaysBlocked",
                        "withAbortAloneAFrozenTlsWriteStaysBlocked",
                        "withTheTokenOnSocketFactoryArgTheOpenFailsClosed"],
    "StoreLoginBoundTest": ["withTheDriverExecutorAThreadStaysBehind"],
    "StoreLoginOptionsTest": ["withoutTheClampALongUrlDoesNotEndAtTheCap"],
    "OpenCancelIT": ["anExtraSocketMakesTheLiveEofWaitTimeOut", "inlineCloseLeavesHikariWorkers"],
    "DispatcherStartupSignalIT": ["withoutTheStartupContextTheSilentLoginMissesTheDeadline",
                                  "withoutCreatorInterruptTheFillMissesTheDeadline"],
}
# None means every case in the copied report. These are the positive cases of the classes above.
POSITIVE = {
    "StoreShutdownTest": None,
    "OpenCancelIT": ["firstPingCancelEndsPeersWhileTheJvmIsAlive"],
    "DispatcherStartupSignalIT": None,
    "StoreLoginOptionsTest": None,
}
# name -> (report file, {method: expected failure message fragment}, [methods that must pass])
NEGATIVE = {
    "control-api-bounds-off": ("control-api.ControlApiProcessIT.xml",
                               {"halfOpenPostgresRecovers": "[java recovered after heal (ms)]",
                                "halfOpenHoleLongerThanTheBound": "[java recovered after heal (ms)]"},
                               ["halfOpenReadyzDuringTheHole"]),
    "dispatcher-leader-read-off": ("dispatcher.LeadershipHalfOpenIT.xml",
                                   {"acquisitionFreezeExitsWithinTheReadBound":
                                    "[exit within PT5S of the TRY_LOCK freeze"},
                                   ["frozenPathEndsLeadershipAndASuccessorTakesOver"]),
    "dispatcher-bounds-off": ("dispatcher.DispatcherLoginTimeoutIT.xml",
                              {"silentLoginsEndAtTheBoundAndLeakNothing": "held socket not closed in time",
                               "startupAgainstASilentAddressExitsAtTheLoginBoundAndStartsOnceReachable":
                               "[exit within PT15S of the first accept"},
                              []),
    "dispatcher-bounds-off/hole": ("dispatcher.DispatcherPostgresHalfOpenIT.xml",
                                   {"holeThenHealOldStayDead": "not delivered by "}, []),
    "dispatcher-driver-executor": ("dispatcher.DispatcherLoginTimeoutIT.xml",
                                   {"silentLoginsEndAtTheBoundAndLeakNothing": '"PostgreSQL JDBC" threads'}, []),
    "dispatcher-check-context-removed": ("dispatcher.LeadershipHalfOpenIT.xml",
                                         {"frozenPathEndsLeadershipAndASuccessorTakesOver":
                                          'java: ["dispatcher leadership lost; stopping" after the freeze'}, []),
    "control-api-no-watchdog": ("control-api.HungStoreReplyIT.xml",
                                {"lockWaitFailsAtTheBoundWhileOtherRequestsSucceed":
                                 "first acquire did not reply at its watchdog deadline"}, []),
    "control-api-expire-all": ("control-api.HungStoreReplyIT.xml",
                               {"lockWaitFailsAtTheBoundWhileOtherRequestsSucceed":
                                "[independently blocked acquire survives]"}, []),
}
# Controls run on a scratch copy with a patch applied: the patch may change only these files.
MUTATIONS = {
    "dispatcher-check-context-removed": [
        "java/dispatcher/src/main/java/dev/fleetrelay/dispatcher/DispatcherLoop.java"],
    "control-api-bounds-off": [
        "java/control-api/src/main/java/dev/fleetrelay/controlapi/ControlApiMain.java"],
    "control-api-no-watchdog": [
        "java/fleetrelay-store/src/main/java/dev/fleetrelay/store/StoreDeadline.java"],
    "control-api-expire-all": [
        "java/fleetrelay-store/src/main/java/dev/fleetrelay/store/StoreDeadline.java"],
}
# Tags a copied report must record when the class starts containers. PostgresFixture and TlsPostgres both use
# postgres:17.6-alpine; RedisFixture and PrivateRedis both use redis:8.2-alpine.
IMAGES = {
    # PostgresTestSupport (shared PostgresFixture) and TlsPostgres: both postgres:17.6-alpine, no Redis.
    "StoreHalfOpenIT": {"postgres:17.6-alpine"},
    # PostgresFixture only.
    "StoreShutdownTest": {"postgres:17.6-alpine"},
    # PostgresFixture only.
    "OpenCancelIT": {"postgres:17.6-alpine"},
    # PostgresFixture and RedisFixture.
    "HungStoreReplyIT": {"postgres:17.6-alpine", "redis:8.2-alpine"},
    # PostgresFixture and RedisFixture (some cases use only one of them).
    "ControlApiProcessIT": {"postgres:17.6-alpine", "redis:8.2-alpine"},
    # PrivateDb (PostgresFixture) and PrivateRedis.
    "LeadershipHalfOpenIT": {"postgres:17.6-alpine", "redis:8.2-alpine"},
    # PrivateDb (PostgresFixture) and PrivateRedis.
    "DispatcherPostgresHalfOpenIT": {"postgres:17.6-alpine", "redis:8.2-alpine"},
    # PrivateDb (PostgresFixture) and PrivateRedis.
    "DispatcherLoginTimeoutIT": {"postgres:17.6-alpine", "redis:8.2-alpine"},
    # PrivateDb (PostgresFixture) only; this class starts no Redis.
    "DispatcherStartupSignalIT": {"postgres:17.6-alpine"},
}
IMAGE_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
IMAGE_TAG = re.compile(r"^[A-Za-z0-9_./:-]+$")
CLASS_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IMAGE_MODULES = {"fleetrelay-store", "dispatcher", "control-api"}

problems = []


def fail(msg):
    problems.append(msg)


def kv(path):
    out = {}
    lists = {}
    for line in path.read_text().splitlines():
        parts = line.split("\t")
        if parts[0] in ("report", "tsv", "image"):
            lists.setdefault(parts[0], []).append(parts[1:])
        else:
            out[parts[0]] = "\t".join(parts[1:])
    return out, lists


def method(name):
    return re.split(r"[(\[]", name, maxsplit=1)[0]


def cases(xml):
    root = ET.parse(xml).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    out = {}
    for s in suites:
        if s.find("properties") is not None:
            fail(f"{xml.name}: properties element kept")
        for c in s.findall("testcase"):
            bad = [ch for ch in c if ch.tag in ("failure", "error", "skipped")]
            msg = bad[0].get("message", "") if bad else ""
            if len(bad) > 1:
                fail(f"{xml.name}: multiple outcomes for {c.get('name')}")
            if bad and bad[0].tag == "skipped":
                fail(f"{xml.name}: {c.get('name')} was skipped")
            if bad and bad[0].tag == "failure" and bad[0].get("type") not in (
                    "java.lang.AssertionError", "org.opentest4j.AssertionFailedError"):
                fail(f"{xml.name}: unexpected failure type {bad[0].get('type')}")
            out.setdefault(method(c.get("name")), []).append((c.get("name"), bad[0].tag if bad else "pass", msg))
    return out


def tsv_rows():
    rows = []
    for f in sorted(DET.glob("*.tsv")):
        cls = f.name.split(".", 1)[1].removeprefix("P3-3-").removesuffix(".tsv")
        lines = f.read_text().splitlines()
        head = lines[0].split("\t")
        for line in lines[1:]:
            r = dict(zip(head, line.split("\t")))
            r["class"] = cls
            r.setdefault("binary", "java")
            r["value"] = r.get("value", r.get("value_ms"))
            r["bound"] = r.get("bound", r.get("bound_ms"))
            rows.append(r)
    return rows


def parse_utc(text):
    return dt.datetime.fromisoformat(text[:-1] + "+00:00")


def check_image_rows(label, start, end, rows, reports):
    """rows are [utc, module, class, container, tag, image]. reports maps a class to its report mtime."""
    by_tag = {}
    parsed = []
    for row in rows:
        if len(row) != 6:
            fail(f"{label}: image row has {len(row)} fields")
            continue
        utc, module, cls, container, tag, image = row
        well = (IMAGE_UTC.fullmatch(utc) and module in IMAGE_MODULES and CLASS_NAME.fullmatch(cls)
                and re.fullmatch(r"[0-9a-f]{64}", container) and IMAGE_TAG.fullmatch(tag)
                and re.fullmatch(r"sha256:[0-9a-f]{64}", image))
        if not well:
            fail(f"{label}: malformed image row for {cls} {tag}")
            continue
        if not start[:19] <= utc[:19] <= end[:19]:
            fail(f"{label}: image row at {utc} outside {start}..{end}")
            continue
        by_tag.setdefault(tag, set()).add(image)
        parsed.append((parse_utc(utc), cls, tag))
    for tag, ids in sorted(by_tag.items()):
        if len(ids) != 1:
            fail(f"{label}: tag {tag} has image IDs {sorted(ids)}")
    for cls, mtime in reports.items():
        if cls not in IMAGES:
            continue
        limit = parse_utc(mtime)
        got = {tag for stamp, row_cls, tag in parsed if row_cls == cls and stamp <= limit}
        missing = IMAGES[cls] - got
        if missing:
            fail(f"{label}: {cls} missing image rows for {sorted(missing)}")


def check_detection():
    run, lists = kv(DET / "run.txt")
    start, end = run["start"], run["end"]
    reports = {}
    report_times = {}
    for name, mtime in lists.get("report", []):
        cls = name.split(".")[1]
        reports[cls] = cases(DET / name)
        report_times[cls] = mtime
        if not start[:19] <= mtime[:19] <= end[:19]:
            fail(f"{name}: modified {mtime}, outside {start}..{end}")
    check_image_rows("detection", start, end, lists.get("image", []), report_times)
    for name, mtime in lists.get("tsv", []):
        if not start[:19] <= mtime[:19] <= end[:19]:
            fail(f"{name}: modified {mtime}, outside {start}..{end}")
    rows = tsv_rows()
    if not rows:
        fail("no detection rows")
    tsv_classes = {r["class"] for r in rows}
    for cls in reports:
        if cls not in tsv_classes and cls not in IN_BUILD and cls not in POSITIVE:
            fail(f"report of {cls} belongs to no TSV class")
    for r in rows:
        if not start[:19] <= r["utc"][:19] <= end[:19]:
            fail(f"{r['class']} {r['test']} {r['quantity']}: measured {r['utc']}, outside the run")
        got = reports.get(r["class"], {}).get(method(r["test"]))
        if not got:
            fail(f"{r['class']} {r['test']}: no test case in the reports")
        elif any(c[1] != "pass" for c in got):
            fail(f"{r['class']} {r['test']}: a case did not pass")
    for cls, methods in IN_BUILD.items():
        for m in methods:
            got = reports.get(cls, {}).get(m)
            if not got or any(c[1] != "pass" for c in got):
                fail(f"in-build negative control {cls}.{m} did not pass")
    for cls, methods in POSITIVE.items():
        got = reports.get(cls, {})
        wanted = list(got) if methods is None else methods
        if not wanted:
            fail(f"positive cases of {cls}: no report")
            continue
        for m in wanted:
            cs = got.get(m)
            if not cs or any(c[1] != "pass" for c in cs):
                fail(f"positive case {cls}.{m} did not pass")
    bounded = [r for r in rows if r["bound"] not in ("-", None)]
    for r in bounded:
        if int(r["value"]) > int(r["bound"]):
            fail(f"{r['class']} {r['test']} {r['quantity']}: {r['value']} above {r['bound']}")
    doc = DOC.read_text()
    m = re.search(r"<!-- detection-times -->\n(.*?)<!-- /detection-times -->", doc, re.S)
    if not m:
        fail("P3-3.md: no detection-times table")
        return run, bounded
    table = set()
    for line in m.group(1).splitlines():
        cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
        if len(cells) == 6 and cells[4].isdigit():
            table.add(tuple(cells))
    want = {(r["class"], r["test"], r["binary"], r["quantity"], r["value"], r["bound"]) for r in bounded}
    for row in sorted(want - table):
        fail(f"P3-3.md detection table misses {row}")
    for row in sorted(table - want):
        fail(f"P3-3.md detection table has {row}, not in the TSVs")
    return run, bounded


def sources_digest():
    lines = []
    for module in ["java/fleetrelay-store", "java/dispatcher", "java/control-api"]:
        for p in sorted((ROOT / module / "src").rglob("*")):
            if p.is_file():
                lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(ROOT)}")
    return "\n".join(lines) + "\n"


def check_sources(run):
    recorded = (DET / "sources.sha256").read_text()
    if hashlib.sha256(recorded.encode()).hexdigest() != run["sources_sha256"]:
        fail("sources.sha256 does not match its digest in run.txt")
    status = subprocess.run(["git", "status", "--porcelain", "--", str(HERE)], cwd=ROOT, capture_output=True,
                            text=True)
    if status.returncode != 0:
        print("(4) skipped: not a git checkout")
        return
    if not status.stdout.strip():
        print("(4) skipped: the evidence is committed")
        return
    if sources_digest() != recorded:
        fail("the working tree's sources differ from the detection run's (rerun the evidence)")
    else:
        print("(4) sources match the detection run")


def check_negative(run):
    checked_images = set()
    for name, (report, failing, passing) in NEGATIVE.items():
        d = NEG / name.split("/")[0]
        if not (d / "run.txt").exists():
            fail(f"negative control {name}: missing")
            continue
        info, nlists = kv(d / "run.txt")
        if d.name not in checked_images:
            checked_images.add(d.name)
            rows = nlists.get("image", [])
            if not rows:
                fail(f"negative control {d.name}: no image rows")
            else:
                times = {rname.split(".")[1]: mtime for rname, mtime in nlists.get("report", [])}
                check_image_rows(f"negative control {d.name}", info["start"], info["end"], rows, times)
        for rname, mtime in nlists.get("report", []):
            if not info["start"][:19] <= mtime[:19] <= info["end"][:19]:
                fail(f"negative control {name}: {rname} written {mtime}, outside its run")
        if info.get("exit") != "1":
            fail(f"negative control {name}: expected a test failure exit (1)")
        if name in MUTATIONS:
            patch = d / info.get("mutation", "-")
            text = patch.read_text().splitlines() if patch.is_file() else []
            touched = [line[6:] for line in text if line.startswith("+++ b/")]
            if not touched or any(t not in MUTATIONS[name] for t in touched):
                fail(f"negative control {name}: mutation patch missing or touching {touched}")
        elif info.get("sources_sha256") != run["sources_sha256"]:
            fail(f"negative control {name}: other sources than the detection run")
        got = cases(d / report)
        if set(got) != set(failing) | set(passing):
            fail(f"negative control {name}: unexpected testcase set {sorted(got)}")
        for m, fragment in failing.items():
            cs = got.get(m, [])
            if not cs or not all(outcome == "failure" and fragment in msg.lstrip().split("\n", 1)[0]
                                 for _, outcome, msg in cs):
                fail(f"negative control {name}: {m} must fail its '{fragment}' assertion")
        for m in passing:
            cs = got.get(m)
            if not cs or any(c[1] != "pass" for c in cs):
                fail(f"negative control {name}: {m} should pass")


def check_names():
    names = {socket.gethostname().lower(), getpass.getuser().lower()} - {""}
    home = re.compile(rb"/home/(?!other/)[a-z_][a-z0-9_-]*")
    for p in HERE.rglob("*"):
        rel = str(p.relative_to(HERE)).lower()
        if any(n in rel for n in names):
            fail(f"{p.relative_to(HERE)}: host or account name in the path")
        if p.is_symlink():
            fail(f"{p.relative_to(HERE)}: symbolic link")
        if p.is_file():
            data = p.read_bytes().lower()
            if any(n.encode() in data for n in names):
                fail(f"{p.relative_to(HERE)}: host or account name in the content")
            if home.search(p.read_bytes()):
                fail(f"{p.relative_to(HERE)}: home-directory path")


def main():
    run, bounded = check_detection()
    print(f"(1-3) {len(bounded)} bounded detection rows checked")
    check_sources(run)
    check_negative(run)
    print(f"(5) {len(NEGATIVE)} saved negative-control checks, {sum(map(len, IN_BUILD.values()))} in-build")
    check_names()
    for p in problems:
        print("FAIL:", p)
    print("check.py:", "FAIL" if problems else "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
