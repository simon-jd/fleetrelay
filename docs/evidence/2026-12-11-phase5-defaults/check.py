#!/usr/bin/env python3
"""Check of the phase-5 defaults (P5-12). Run from anywhere: python3 -B docs/evidence/<date>-phase5-defaults/check.py

1. The Dockerfile differs from before.Dockerfile only in the JVM_CACHE default, in options appended to the literal
   JAVA_TOOL_OPTIONS line and in comments, and these are the values of defaults.json. The decision table of P5-12.md
   prints them from the same file.
2. The four Java images of the counted lab run carry these options and the JVM accepted them.
3. Every run of CELLS has one counted attempt that passed, all of them on one code fingerprint.
4. Every decimal number in ADR-022 and P5-12.md names its source and matches it (marks.py).

java/scripts/evidence-complete checks that no attempt is missing and that the fingerprint is the tree's own.
"""
import pathlib
import re
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import marks  # noqa: E402

DOCKERFILE = "deploy/docker/java-service.Dockerfile"
DOCUMENTS = ("docs/adr/022-java-jvm-defaults.md", "docs/java-port/phase5/P5-12.md")
# service of the image -> its role in lab-run's run.json
IMAGES = {"control-api": "control-api", "dispatcher": "dispatcher", "stream-gateway": "gateway-a",
          "device-sim": "device-sim"}
ARCHIVE = {"none": "", "cds": " -XX:SharedArchiveFile=/app/cache/app.jsa", "aot": " -XX:AOTCache=/app/cache/app.aot"}
IMAGE_HEAP_BYTES = 128 * 1048576        # MaxRAMPercentage=50 of the lab's 256 MiB


def lab(rest, sim):
    return {"runner": "lab-run", "services": {"control-api": rest, "dispatcher": rest, "gateway-a": rest,
                                              "gateway-b": rest, "device-sim": sim}}


def failover(gateway_a, gateway_b, rest):
    return {"runner": "lab-failover", "services": {"gateway-a": gateway_a, "gateway-b": gateway_b,
                                                   "control-api": rest, "dispatcher": rest}}


# The label of an attempt is p5-12-st-<cell>-<n>. The lab cell is also the matrix's Java/Java cell.
CELLS = {"lab": lab("java", "java"), "matrix-go": lab("go", "go"), "matrix-go-simj": lab("go", "java"),
         "matrix-java-simg": lab("java", "go"),
         "fo-gj-rj": failover("go", "java", "java"), "fo-jg-rj": failover("java", "go", "java"),
         "fo-gj-rg": failover("go", "java", "go"), "fo-jg-rg": failover("java", "go", "go")}


def cell_of(label):
    found = re.fullmatch(r"p5-12-st-([a-z-]+)-\d+", label)
    return found.group(1) if found and found.group(1) in CELLS else None


def defaults_of(text):
    """(JVM_CACHE default, literal JAVA_TOOL_OPTIONS, the other lines without comments) of a Dockerfile."""
    cache = re.findall(r"^ARG JVM_CACHE=(\S+)$", text, re.M)
    options = re.findall(r'^ENV JAVA_TOOL_OPTIONS="([^"$]+)"$', text, re.M)
    if len(cache) != 1 or len(options) != 1:
        raise ValueError("expected one JVM_CACHE default and one literal JAVA_TOOL_OPTIONS line")
    rest = [x for x in text.splitlines() if not x.startswith(("#", "ARG JVM_CACHE=", f'ENV JAVA_TOOL_OPTIONS="{options[0]}"'))]
    return cache[0], options[0], rest


def check_dockerfile(before, after, defaults):
    old_cache, old_options, old_rest = defaults_of(before)
    new_cache, new_options, new_rest = defaults_of(after)
    problems = []
    if old_rest != new_rest:
        problems.append("Dockerfile: a line other than the two defaults and comments changed")
    if (old_cache, new_cache) != (defaults["jvm_cache"]["before"], defaults["jvm_cache"]["chosen"]):
        problems.append(f"Dockerfile: JVM_CACHE went from {old_cache} to {new_cache}, not as in defaults.json")
    heap = defaults["heap"]["option"]
    if new_options != old_options + (f" {heap}" if heap else ""):
        problems.append("Dockerfile: JAVA_TOOL_OPTIONS is not the old value plus the option of defaults.json")
    return problems


def check_images(directory, dockerfile, defaults, lab_run):
    cache, options, _rest = defaults_of(dockerfile)
    heap = (defaults["heap"]["mib"] or 0) * 1048576 or IMAGE_HEAP_BYTES
    problems = []
    for service, role in IMAGES.items():
        inspect = (marks.read_json(directory / "images" / f"{service}.inspect.json") or [{}])[0]
        if inspect.get("Id") != lab_run["images"][role]["id"]:
            problems.append(f"images: {service} is not the image of the counted lab run")
            continue
        env = [x for x in inspect["Config"]["Env"] if x.startswith("JAVA_TOOL_OPTIONS=")]
        if env != [f"JAVA_TOOL_OPTIONS={options}{ARCHIVE[cache]}"]:
            problems.append(f"images: {service} carries {env}")
        flags = (directory / "images" / f"{service}.flags.txt").read_text()
        for name, want in (("MaxHeapSize", str(heap)), ("UseSerialGC", "true")):
            if not re.search(rf"^\s*\S+\s+{name}\s+=\s+{want}\s", flags, re.M):
                problems.append(f"images: {service} does not run with {name} = {want}")
    return problems


def check_runs(runs, defaults):
    """runs: {label: run.json} of the counted attempts."""
    problems, seen = [], {}
    for label, run in sorted(runs.items()):
        cell = cell_of(label)
        if cell is None:
            problems.append(f"runs: {label} is no cell of this proof")
            continue
        seen.setdefault(cell, []).append(label)
        want = CELLS[cell]
        if run.get("label") != label or run.get("runner") != want["runner"] or run.get("build") is not True:
            problems.append(f"runs: {label} is not a {want['runner']} --build record of this label")
        if any((run.get("services") or {}).get(k) != v for k, v in want["services"].items()):
            problems.append(f"runs: {label} ran other services than its cell")
        if run.get("verdict") != "passed" or run.get("exit_code") != 0:
            problems.append(f"runs: {label} did not pass")
        if want["runner"] == "lab-run" and {s.get("status") for s in run.get("scenarios") or [{}]} != {"passed"}:
            problems.append(f"runs: {label} has a scenario that did not pass")
        if run.get("fingerprint") != defaults.get("fingerprint"):
            problems.append(f"runs: {label} ran on another code fingerprint")
    for cell in CELLS:
        if len(seen.get(cell, [])) != 1:
            problems.append(f"runs: cell {cell} has {len(seen.get(cell, []))} counted attempts, expected 1")
    return problems


def counted(directory):
    return {p.parent.name: marks.read_json(p) for p in sorted((directory / "runs").glob("*/run.json"))}


def check(directory, root):
    defaults = marks.read_json(directory / "defaults.json")
    after = (root / DOCKERFILE).read_text()
    runs = counted(directory)
    problems = marks.file_problems(directory)
    problems += check_dockerfile((directory / "before.Dockerfile").read_text(), after, defaults)
    problems += check_runs(runs, defaults)
    for label in runs:
        if cell_of(label) == "lab":
            problems += check_images(directory, after, defaults, runs[label])
    data = marks.load(root, [name for name in marks.SOURCES if name != "p5-10"])
    texts = {name: (root / name).read_text(encoding="utf-8") for name in DOCUMENTS}
    for name, text in texts.items():
        problems += marks.check_text(name, text, data)
    for path in sorted((directory / "superseded").glob("*")):
        if path.name not in texts[DOCUMENTS[1]]:
            problems.append(f"superseded: {path.name} is not named in P5-12.md")
    return problems


def main():
    root = next(p for p in HERE.parents if (p / DOCKERFILE).is_file())
    problems = check(HERE, root)
    print("\n".join(problems) if problems else "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
