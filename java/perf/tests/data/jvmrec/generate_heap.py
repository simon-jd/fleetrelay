#!/usr/bin/env python3
"""Regenerate the heap-after-GC JFR fixtures of this directory with a local JDK 25 (not run by the tests).

Usage: python3 java/perf/tests/data/jvmrec/generate_heap.py [--java PATH]

Three runs of HeapFixture.java (2 CPUs, a 128 MiB heap), one per collector: Serial, G1 and ZGC (generational, the only
ZGC mode of JDK 24 and later). Each records jdk.GCHeapSummary, jdk.MetaspaceSummary and jdk.GarbageCollection with
settings=none to a file and writes `jfr print --json` of those events to heap-<collector>.print.json.gz. The program
calls System.gc() six times and retains about 2 MiB more after each call; times are written in UTC. Check the output
for host and account names before committing.
"""
import argparse
import gzip
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
import jvmrec  # noqa: E402

COLLECTORS = {"serial": "-XX:+UseSerialGC", "g1": "-XX:+UseG1GC", "zgc": "-XX:+UseZGC"}
EVENTS = ("jdk.GCHeapSummary", "jdk.MetaspaceSummary", "jdk.GarbageCollection")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--java", default=shutil.which("java"))
    args = parser.parse_args()
    # Event times in UTC, as the evidence records them.
    os.environ["TZ"] = "UTC"
    source = str(HERE / "HeapFixture.java")
    for name, flag in COLLECTORS.items():
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "heap.jfr"
            settings = ",".join(f"+{event}#enabled=true" for event in EVENTS)
            subprocess.run([args.java, flag, "-Xms128m", "-Xmx128m", "-XX:ActiveProcessorCount=2",
                            f"-XX:StartFlightRecording:settings=none,filename={out},{settings}", source],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=120)
            document, _version = jvmrec.jfr_print(out, events=EVENTS, java=args.java)
            text = json.dumps(document, indent=1, sort_keys=True).encode()
            (HERE / f"heap-{name}.print.json.gz").write_bytes(gzip.compress(text, compresslevel=9, mtime=0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
