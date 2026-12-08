#!/usr/bin/env python3
"""Rebuild pincontrol.jar from PinControl.java and rewrite fixture.json (not run by the tests).

Usage: python3 java/perf/pincontrol-fixture/generate.py --jdk JDK_HOME

JDK_HOME is a JDK 21 or later with bin/javac, bin/jar and the ct.sym that `--release 21` needs. The classes are
compiled with `javac --release 21` (class file version 65, so a Java 21 runtime loads them) and packed with
`jar --date` at a fixed time, so a rebuild with the same javac gives the same bytes. fixture.json records the SHA-256
of the source and of the jar, the javac version and the release; the tests compare both digests with the committed
files and check the class file version inside the jar.
"""
import argparse
import hashlib
import json
import pathlib
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SOURCE = HERE / "PinControl.java"
JAR = HERE / "pincontrol.jar"
MANIFEST = HERE / "fixture.json"
RELEASE = 21
JAR_DATE = "2026-12-07T00:00:00Z"
MAIN_CLASS = "PinControl"


def sha256(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--jdk", required=True, help="JDK home with bin/javac and bin/jar")
    args = parser.parse_args(argv)
    javac = pathlib.Path(args.jdk) / "bin" / "javac"
    jar = pathlib.Path(args.jdk) / "bin" / "jar"
    version = subprocess.run([str(javac), "-version"], capture_output=True, text=True, check=True)
    javac_version = (version.stdout or version.stderr).strip()
    with tempfile.TemporaryDirectory() as tmp:
        classes = pathlib.Path(tmp) / "classes"
        subprocess.run([str(javac), "--release", str(RELEASE), "-encoding", "UTF-8", "-d", str(classes), str(SOURCE)],
                       check=True)
        out = pathlib.Path(tmp) / "pincontrol.jar"
        subprocess.run([str(jar), "--create", "--file", str(out), "--date", JAR_DATE, "--main-class", MAIN_CLASS,
                        "-C", str(classes), "."], check=True)
        JAR.write_bytes(out.read_bytes())
    manifest = {
        "source": {"file": SOURCE.name, "sha256": sha256(SOURCE)},
        "jar": {"file": JAR.name, "sha256": sha256(JAR), "main_class": MAIN_CLASS, "date": JAR_DATE},
        "release": RELEASE,
        "class_file_major": 44 + RELEASE,
        "javac": javac_version,
    }
    MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(json.dumps(manifest, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
