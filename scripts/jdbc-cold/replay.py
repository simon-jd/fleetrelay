#!/usr/bin/env python3
"""Replay the existing two-store socket test on a pinned revision without editing that checkout."""
import argparse
import os
from pathlib import Path
import platform
import subprocess
import tempfile


def instrument(path, count, reorder):
    source = path.read_text()
    start = source.index("@Test\n    void twoStoresConnectingAtOnceTrackTheirOwnSockets()")
    end = source.index("\n    }", start)
    body = source[start:end]
    for before, after in [
        ("@Test", f"@org.junit.jupiter.api.RepeatedTest({count})"),
        ("List<Thread> borrowers", "ColdProbe probe = new ColdProbe();\n        List<Thread> borrowers"),
        ("borrowers.add(", "int slot = borrowers.size();\n                borrowers.add("),
        ("s.dataSource().getConnection()", "probe.borrow(s, slot)"),
        ("go.countDown();", "probe.start();\n        go.countDown();\n        probe.observe(a, b, borrowers);"),
        ("assertThat(failures)", "probe.report(failures.size());\n        assertThat(failures)"),
    ]:
        if body.count(before) != 1:
            raise RuntimeError(f"review test change before instrumenting {before}")
        body = body.replace(before, after)
    if reorder:
        body = body.replace("ColdProbe probe =", "ReorderProbe gate = new ReorderProbe(a);\n        ColdProbe probe =")
        body = body.replace("probe.report(", "gate.report();\n        probe.report(")
        (path.parent / "ReorderProbe.java").write_bytes(Path(__file__).with_name("ReorderProbe.java").read_bytes())
    path.write_text(source[:start] + body + source[end:])
    (path.parent / "ColdProbe.java").write_bytes(Path(__file__).with_name("ColdProbe.java").read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision")
    parser.add_argument("mode", choices=["default", "platform"])
    parser.add_argument("--rounds", type=int, default=200)
    parser.add_argument("--warmup", type=int, default=8)
    parser.add_argument("--cooldown", type=int, default=4)
    parser.add_argument("--reorder", action="store_true", help="inject out-of-order Hikari callbacks in pool A")
    args = parser.parse_args()
    if args.rounds < 1 or args.warmup < 0 or args.cooldown < 0:
        parser.error("use positive measured counts and nonnegative warmup/cooldown counts")
    total = args.warmup + args.rounds + args.cooldown
    repo = Path(__file__).resolve().parents[2]
    revision = subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", args.revision + "^{commit}"], cwd=repo, text=True
    ).strip()
    print("JDBC_REPLAY", revision, args.mode, args.rounds, args.warmup, args.cooldown,
          platform.system(), platform.release(), platform.machine(),
          flush=True)
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        sources = subprocess.check_output(["git", "archive", revision, "api", "java", "migrations"], cwd=repo)
        subprocess.run(["tar", "-xf", "-"], input=sources, cwd=root, check=True)
        module = root / "java/fleetrelay-store"
        instrument(module / "src/test/java/dev/fleetrelay/store/StoreHalfOpenIT.java", total, args.reorder)
        klass = "StoreHalfOpenPlatformIT" if args.mode == "platform" else "StoreHalfOpenIT"
        command = ["java/scripts/mvn", "-B", "-pl", "fleetrelay-store", "-am",
                   "-Dtest=" + klass + "#twoStoresConnectingAtOnceTrackTheirOwnSockets",
                   "-Dfleetrelay.migrations.dir=" + str(root / "migrations"), "-Dsurefire.failIfNoSpecifiedTests=false"]
        if args.mode == "platform":
            command.append("-Dfleetrelay.threads=platform")
        command.append("test")
        env = dict(os.environ, FLEETRELAY_REQUIRE_INTEGRATION="1")
        result = subprocess.run(command, cwd=root, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        rows = []
        for line in result.stdout.splitlines():
            if line.startswith("JDBC_ROUND "):
                rows.append(line)
            if line.startswith(("JDBC_", "[ERROR]")) or "Tests run:" in line or "Connection is not available" in line:
                print(line)
        if len(rows) != total:
            print(result.stdout[-1800:])
            raise SystemExit(f"expected {total} total rounds, got {len(rows)}")
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
