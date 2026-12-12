"""Compare the baseline and current default output writers on the identical captured command and CPU trace."""
import csv
import gzip
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

import jvmrec

BASE = "4cdf36378c1459d60499a95d9cbb5ebc9a939edd"
PACKAGE = Path("dev/fleetrelay/loadgen")
CLASSES = ("CommandTracker", "OpenLoopDriver", "DeviceSession", "Loadgen", "Config", "LatencyRecorder")
OUTPUTS = {"ack.hlog", "lag.hlog", "receipt.hlog", "lag.obs.hlog", "receipt.obs.hlog", "cpu.csv", "summary.json"}


def compare(evidence, attempt):
    root = Path(__file__).resolve().parents[2]
    module = root / "java/loadgen"
    java = Path(jvmrec.build_java()).resolve()
    # The jars are listed because only the javac launcher, which this host's JDK lacks, expands a wildcard.
    common = os.pathsep.join(map(str, [module / "target/classes", *sorted((module / "target/dependency").glob("*.jar"))]))
    harness = module / "src/test/java" / PACKAGE / "LegacyOutputReplay.java"
    dest = evidence / "legacy-replay"
    dest.mkdir()
    with gzip.open(attempt / "hops.csv.gz", "rt", newline="") as stream:
        stored = {r["command_id"]: r for r in csv.DictReader(stream)}
    trace = dest / "recorded.tsv"
    with gzip.open(attempt / "loadgen/per-command.csv.gz", "rt", newline="") as src, trace.open("w") as out:
        out.write("id\tintended_us\tsent_us\treceipt_us\tack_us\tstatus\n")
        for r in csv.DictReader(src):
            db = stored[r["command_id"]]
            out.write("\t".join((r["command_id"], r["intended_us"], r["sent_us"], r["receipt_us"],
                                 db["ack_status_us"], db["status"])) + "\n")
    cpu = attempt / "loadgen/cpu.csv"
    with tempfile.TemporaryDirectory() as tmp:
        builds = {}
        for name in ("baseline", "candidate"):
            classes = Path(tmp) / name
            classes.mkdir()
            sources = [harness]
            if name == "baseline":
                for cls in CLASSES:
                    source = classes / (cls + ".java")
                    rel = (module / "src/main/java" / PACKAGE / source.name).relative_to(root)
                    source.write_bytes(subprocess.check_output(["git", "-C", str(root), "show", f"{BASE}:{rel}"]))
                    sources.append(source)
            subprocess.run([str(java), "-m", "jdk.compiler/com.sun.tools.javac.Main", "-proc:none", "-classpath", common,
                            "-d", str(classes),
                            *map(str, sources)], check=True)
            output = Path(tmp) / (name + "-output")
            subprocess.run([str(java), "-Duser.timezone=UTC", "-Duser.language=en", "-cp", str(classes)+os.pathsep+common,
                            "dev.fleetrelay.loadgen.LegacyOutputReplay", str(trace), str(cpu), str(output)], check=True)
            if {p.name for p in output.iterdir()} != OUTPUTS:
                raise ValueError("unexpected replay output set")
            builds[name] = {p.name: p.read_bytes() for p in output.iterdir()}
        if builds["baseline"] != builds["candidate"]:
            raise ValueError("baseline bytes differ with per-command output disabled")
        for name, data in builds["baseline"].items():
            (dest / name).write_bytes(data)
        result = {"baseline": BASE, "attempt": attempt.name, "sha256": {
            name: hashlib.sha256(data).hexdigest() for name, data in sorted(builds["baseline"].items())}}
        (dest / "reference.json").write_text(json.dumps(result, indent=2) + "\n")
