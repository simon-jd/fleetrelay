#!/usr/bin/env python3
"""Regenerate the JVM-record fixtures of this directory with a local JDK 25 (not run by the tests).

Usage: python3 java/perf/tests/data/jvmrec/generate.py [--java PATH]

For each collector (Serial, G1, generational ZGC) one run of JvmrecFixture.java with the options
java/perf/jvmrec.py appends for the gc and nmt records (paths moved from the container's /tmp to a temporary
directory), 600 ms of allocation (150 ms for ZGC), 2 CPUs and a 256 MiB heap: <collector>.gc.log.gz is the GC log and
<collector>.stdout.txt the program's output with the native-memory summary the JVM prints at exit. One more run with
the jfr record and pinned.jfc (a 0 ms pinning threshold) copies the repository's chunk while JFR is still writing
it, as the collector reads a container without jcmd: live-chunk.jfr.gz is that copy, unsealed, and
live-chunk.print.json.gz the JSON `jfr print --json` writes for the sealed copy (the events jvmrec reads). Files
are written gzip-compressed only where named .gz. Check the output for host and account names before committing.
"""
import argparse
import gzip
import json
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
import jvmrec  # noqa: E402

# collector: (selector, milliseconds of allocation); ZGC logs about eight times more lines per second.
COLLECTORS = {"serial": ("-XX:+UseSerialGC", 600), "g1": ("-XX:+UseG1GC", 600), "zgc": ("-XX:+UseZGC", 150)}


def moved(options, tmp):
    return [o.replace(jvmrec.GC_LOG, str(tmp / "frj-gc.log")).replace(jvmrec.JFR_REPOSITORY, str(tmp / "frj-jfr"))
            for o in options]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--java", default=shutil.which("java"))
    args = parser.parse_args()
    source = str(HERE / "JvmrecFixture.java")
    base = ["-Xms256m", "-Xmx256m", "-XX:ActiveProcessorCount=2", "-Xss512k"]
    for name, (selector, millis) in COLLECTORS.items():
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            command = [args.java, selector, *base, *moved(jvmrec.options_for(["gc", "nmt"]), tmp), source,
                       str(millis)]
            out = subprocess.run(command, capture_output=True, text=True, check=True)
            log = (tmp / "frj-gc.log").read_bytes()
            (HERE / f"{name}.gc.log.gz").write_bytes(gzip.compress(log, compresslevel=9, mtime=0))
            (HERE / f"{name}.stdout.txt").write_text(out.stdout)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        options = moved(jvmrec.options_for(["jfr"], settings=HERE / "pinned.jfc"), tmp)
        proc = subprocess.Popen([args.java, "-XX:+UseSerialGC", *base, *options, source, "3000"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(2.5)
            chunks = sorted((tmp / "frj-jfr").rglob("*.jfr"))
            data = chunks[-1].read_bytes()
        finally:
            proc.wait(timeout=60)
        (HERE / "live-chunk.jfr.gz").write_bytes(gzip.compress(data, compresslevel=9, mtime=0))
        sealed, _ = jvmrec.seal_chunk(data)
        (tmp / "sealed.jfr").write_bytes(sealed)
        document, _version = jvmrec.jfr_print(tmp / "sealed.jfr", java=args.java)
        text = json.dumps(document, indent=1, sort_keys=True).encode()
        (HERE / "live-chunk.print.json.gz").write_bytes(gzip.compress(text, compresslevel=9, mtime=0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
