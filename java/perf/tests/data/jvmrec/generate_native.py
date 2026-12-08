#!/usr/bin/env python3
"""Regenerate the native-memory JFR fixtures of this directory with a local JDK 25 (not run by the tests).

Usage: python3 java/perf/tests/data/jvmrec/generate_native.py [--java PATH]

One run of NativeFixture.java (Serial GC, 2 CPUs, a 64 MiB heap) with the options java/perf/jvmrec.py appends for
the records native and nmt (the JFR repository moved from the container's /tmp to a temporary directory): the
program holds 16 MiB of ByteBuffer.allocateDirect buffers from about 1.2 s and 24 MiB of Unsafe.allocateMemory from
about 2.4 s. The repository's chunk is copied at 4.5 s while JFR is still writing it, as the collector reads a
container without jcmd: native-chunk.jfr.gz is that copy, unsealed, and native.print.json.gz the JSON
`jfr print --json` writes for the sealed copy's native-memory events. Check the output for host and account names
before committing.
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--java", default=shutil.which("java"))
    args = parser.parse_args()
    source = str(HERE / "NativeFixture.java")
    base = ["-XX:+UseSerialGC", "-Xms64m", "-Xmx64m", "-XX:ActiveProcessorCount=2",
            "--sun-misc-unsafe-memory-access=allow"]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = pathlib.Path(tmp)
        options = [o.replace(jvmrec.JFR_REPOSITORY, str(tmp / "frj-jfr"))
                   for o in jvmrec.options_for(["nmt", "native"])]
        proc = subprocess.Popen([args.java, *base, *options, source, "7"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            time.sleep(4.5)
            chunks = sorted((tmp / "frj-jfr").rglob("*.jfr"))
            data = chunks[-1].read_bytes()
        finally:
            proc.wait(timeout=60)
        (HERE / "native-chunk.jfr.gz").write_bytes(gzip.compress(data, compresslevel=9, mtime=0))
        sealed, _ = jvmrec.seal_chunk(data)
        (tmp / "sealed.jfr").write_bytes(sealed)
        document, _version = jvmrec.jfr_print(tmp / "sealed.jfr", events=jvmrec.NATIVE_EVENTS, java=args.java)
        text = json.dumps(document, indent=1, sort_keys=True).encode()
        (HERE / "native.print.json.gz").write_bytes(gzip.compress(text, compresslevel=9, mtime=0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
