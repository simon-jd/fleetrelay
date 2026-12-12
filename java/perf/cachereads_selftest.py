"""The P7-1 self-test on the lab stack: one command, about 15 minutes.

    python3 -B java/perf/cachereads_selftest.py --images IMAGES.json --suffix UNIQUE \\
        --out docs/evidence/<UTC date>-phase7-cache-instrument

Run it from the repository root, on a tree that has the terminal-command cache of P7-2, after
`java/loadgen/selftest/run build` and `java/perf/images`. Two cells of one pair each, with the cache off (A) and on (B):
`reads` (no console) and `observers` (1,000 console sockets beside the reads). check() recomputes every figure from the
stored files and needs the known answers: without the cache every read is a scan, with it none is in the steady window.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
import cachereads  # noqa: E402
import jvmrec  # noqa: E402

SETTINGS = "java/perf/heap.jfc"
CACHE = "-Dfleetrelay.control-api.terminal-cache="
READS = {"mode": "reads", "sessions": 100, "rate": 200, "warmup_seconds": 10, "steady_seconds": 30, "read_ids": 1000,
         "pairs": 1, "first": "A"}
CELLS = {"reads": (READS, {}),
         # The memory limits phase 4 needed for 1,000 sessions, with room for the sockets.
         "observers": (dict(READS, sessions=1000, observers=1000, observer_rate=0.02),
                       {"gateway_mem_limit_mib": 512, "control_api_mem_limit_mib": 384})}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def preregistration(images):
    import hop_selftest_run
    document = hop_selftest_run.prereg(images, {})
    options = jvmrec.options_text(["jfr"], settings=ROOT / SETTINGS)
    for role, (parameters, limits) in CELLS.items():
        memory = {"control-api": limits.get("control_api_mem_limit_mib"),
                  "gateway-a": limits.get("gateway_mem_limit_mib"), "gateway-b": limits.get("gateway_mem_limit_mib")}
        document["cells"][role] = {
            "kind": "java-only", "parameters": parameters,
            "overrides": dict(limits, jvm_settings={"control-api": jvmrec.check_settings_file(SETTINGS, root=ROOT)}),
            "limits": {service: dict(entry, memory=memory[service] * 1024**2) if memory.get(service) else entry
                       for service, entry in document["limits"].items()},
            "variant_key": "java_opts_append.control-api",
            "variants": {"A": f"{options} {CACHE}false", "B": f"{options} {CACHE}true"}}
    return document


def attempts(evidence, role):
    """The published A and B attempts of a cell, as [(run.json, its directory)]."""
    runs = {run["variant"]: (run, path.parent) for path in sorted((evidence / "selftest" / role).glob("*/run.json"))
            for run in [read(path)]}
    if sorted(runs) != ["A", "B"]:
        raise ValueError(f"{role}: expected one attempt with the cache off and one with it on")
    return [runs["A"], runs["B"]]


def results(evidence):
    """{cell: {cache: figures}} from the stored files; ValueError when an attempt may not be used."""
    digest = hashlib.sha256((evidence / "prereg.json").read_bytes()).hexdigest()
    found = {}
    for role in CELLS:
        found[role] = {}
        for cache, (run, directory) in zip(("off", "on"), attempts(evidence, role)):
            name = f"{role} with the cache {cache}"
            if run.get("exit_code") != 0 or run.get("void") or run["prereg_sha256"] != digest:
                raise ValueError(f"{name}: the attempt failed or has another preregistration")
            result = cachereads.check_result(directory / "loadgen")
            if result.problems:
                raise ValueError(f"{name}: " + "; ".join(result.problems))
            figures = cachereads.figures(directory / "loadgen")
            if figures != read(directory / "loadgen" / "reads.json"):
                raise ValueError(f"{name}: reads.json differs from the raw files")
            figures["steady"]["heap_after_gc_bytes"] = cachereads.recorded_heap(
                directory / "jvm" / "control-api.jfr.gz", directory / "loadgen")
            found[role][cache] = dict(figures, beyond_instrument=result.beyond_instrument)
    return found


def known_answers(found):
    """The hit rates a reads cell must show: the warm-up reads each command for the first time once."""
    first = round(1 - READS["read_ids"] / (READS["rate"] * READS["warmup_seconds"]), 6)
    for cache, expected in (("off", (0.0, 0.0)), ("on", (first, 1.0))):
        got = tuple(found["reads"][cache][window]["hit_rate"] for window in ("warmup", "steady"))
        if got != expected:
            raise ValueError(f"reads with the cache {cache}: hit rates {got}, expected {expected}")


def check(evidence):
    found = results(Path(evidence))
    known_answers(found)
    if found != read(Path(evidence) / "results.json"):
        raise ValueError("results.json differs from the raw files")


def run(args):
    evidence = args.out.resolve()
    evidence.mkdir(parents=True, exist_ok=False)
    write(evidence / "prereg.json", preregistration(args.images))
    (evidence / "check.py").write_text(
        "from pathlib import Path\nimport sys\n"
        "directory = Path(__file__).resolve().parent\n"
        'sys.path.insert(0, str(directory.parents[2] / "java" / "perf"))\n'
        "from cachereads_selftest import check\ncheck(directory)\n")
    for role in CELLS:
        prefix = f"p7-1-st-{args.suffix}-{role}-"
        done = subprocess.run(["java/loadgen/selftest/run", "pairs", "--prereg", str(evidence / "prereg.json"),
                               "--cell", role, "--label-prefix", prefix, "--images", str(args.images),
                               "--image-set-a", "java", "--image-set-b", "java"], cwd=ROOT)
        for label in (prefix + "p0-a", prefix + "p0-b"):
            if (ROOT / "build" / "perf" / label).is_dir():
                subprocess.run(["java/scripts/lab-run", "publish", "--from",
                                str(ROOT / "build" / "perf" / label), "--to",
                                str(evidence / "selftest" / role / label)], cwd=ROOT, check=True)
        done.check_returncode()
    found = results(evidence)
    write(evidence / "results.json", found)
    known_answers(found)
    print(json.dumps(found, indent=2, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--images", type=Path, required=True, help="images.json, relative to the repository root")
    parser.add_argument("--suffix", required=True, help="part of the run labels, new for every try")
    parser.add_argument("--out", type=Path, required=True, help="evidence directory, must not exist")
    run(parser.parse_args())
