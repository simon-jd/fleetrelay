#!/usr/bin/env python3
"""Recompute every verdict of the P3-8 console e2e runs (Go reference and Java) from the raw files in this directory.

Run from the repository root: python3 -B docs/evidence/<this directory>/check.py

Layout: web-check.log (java/scripts/web-check), console-e2e/<label>/ for every counted attempt and
superseded/console-e2e/<label>/ for attempts made before a code change, each a `java/scripts/lab-run publish` copy.

For every counted attempt it recomputes, from the raw files only:
  - the console checks: console-e2e's judge() over checks.json (statuses, asset sizes, device list),
    index.served.html and index.built.html, and the recorded ok flags must equal the recomputed ones;
  - the scripts and stylesheets are the files, not nginx's SPA fallback: the recorded refs are the ones
    index.served.html references, no asset has the served index's size, and the web container's access log has the
    runner's GET of each, 200, with the recorded number of body bytes;
  - the probes: each probe log holds the line ws_terminal_status=SUCCEEDED, the recorded exit code is 0, and
    console-e2e's evaluate() over checks, probes and provenance reports no problem;
  - that the probes and the REST checks went through the console's nginx: the web container's access log in
    compose.log has GET / 200, GET /healthz 200, GET /api/v1/devices 200, and a GET /ws 101 upgrade from the Go
    probe (Go-http-client) and one from the Java probe (Java-http-client);
  - the image set: the attempt was made with --build; every image of the set was rebuilt (image_builds exit 0, an
    id, a build log), the rebuilt ids are the ids recorded for the run; the Go run uses fleetrelay-lab-<service>
    images, the Java run fleetrelay-java-<service> images (and the Java compose override), both the console image
    fleetrelay-lab-web; images.override.yml pins exactly those images;
  - provenance: the mismatches recomputed with labkit.provenance_mismatches equal the recorded ones and are empty,
    and every application container and the console (eight compose services) is in the container list on its
    recorded image and id;
  - the Java probe: the runner built the wsprobe jar (jar-build step, jar-build.log, a SHA-256 in run.json) and the
    published java-bin/wsprobe launcher runs exactly that jar; the Go probe binary's SHA-256 is recorded;
  - the attempt's ledger lines (start, and end with the run's exit code) carry its start time and fingerprint;
  - a failed attempt's cause: the README must name `host interference: <file>:<line> <signature>` and
    java/scripts/lab_signatures.py must confirm that line of the failure record; an interrupted attempt is decided
    by lab_signatures.is_interrupted.
Then it compares the README with the attempts: the attempt table (runner, label, start, verdict, cause), the image
table (label, service, image, id), the WebSocket message sequence table (for every probe log of a counted attempt, the
types in the order the probe received them), the superseded table, and the full fingerprint and git SHA of the counted attempts.
Against the Go reference (the latest counted go attempt), each probe of every other passed counted attempt must have
received the same messages: the same types in the same order, each with or without a device, and the same payload
shape (field names at every level, each value's JSON type, and the values of status, state and role; ids, times and
other values are not compared).
Rules of "Common to phase 3": labels p3-8-go-<n> / p3-8-java-<n>; the latest counted attempt of each run (go, java)
passes; every other counted attempt passed, was interrupted, or is host interference; at most three interrupted or
host-interference attempts per run; every counted attempt carries the same fingerprint. web-check.log ends with
`web-check: ok` after its lint, test and build steps. Exit 0 when everything holds, 1 otherwise.
"""
import importlib.machinery
import importlib.util
import json
import pathlib
import re
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SCRIPTS = ROOT / "java" / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name, filename):
    loader = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / filename))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


labkit = load("labkit", "labkit.py")
sigs = load("lab_signatures", "lab_signatures.py")
console = load("console_e2e", "console-e2e")

PREFIX = "p3-8-"
RUNNER = "console-e2e"
RUNS = ("go", "java")
LABEL = re.compile(r"^" + re.escape(PREFIX) + r"(go|java)-(\d+)$")
SERVICES = sorted(console.APP_IMAGE_OF) + ["web"]
IMAGE_PREFIX = {"go": "fleetrelay-lab-", "java": "fleetrelay-java-"}
PROBE_CLIENT = {"go": "Go-http-client/", "java": "Java-http-client/"}
TERMINAL = "ws_terminal_status=SUCCEEDED"
problems = []


def problem(text):
    problems.append(text)


def jload(path):
    return json.loads(pathlib.Path(path).read_text())


def ids_of(run):
    return {v["name"]: v["id"] for v in (run.get("images") or {}).values()}


def probe_stdout(d, name):
    path = d / f"probe-{name}.log"
    return path.read_text(errors="replace").split("\n--- stderr ---\n", 1)[0] if path.is_file() else ""


def message_types(stdout):
    """The WebSocket message types a probe printed, in order (its `ws type=<type> ...` lines)."""
    return [m.group(1) for m in re.finditer(r"^ws type=(\S+) ", stdout, re.M)]


def nginx_lines(d):
    """The web container's access log lines in compose.log."""
    path = d / "compose.log"
    if not path.is_file():
        return []
    return [line.split("|", 1)[1] for line in path.read_text(errors="replace").splitlines()
            if re.match(r"^web-1\s*\|", line)]


def check_nginx(rel, d):
    lines = nginx_lines(d)
    found = []

    def seen(method_path, status, client=None):
        pattern = re.compile(r'"' + re.escape(method_path) + r' HTTP/1\.1" ' + str(status) + r" ")
        return any(pattern.search(l) and (client is None or f'"{client}' in l) for l in lines)

    for method_path, status in (("GET /", 200), ("GET /healthz", 200), ("GET /api/v1/devices", 200)):
        if not seen(method_path, status, "Python-urllib/"):
            found.append(f"nginx access log lacks {method_path} {status} from the runner")
    for name, client in PROBE_CLIENT.items():
        if not seen("GET /ws", 101, client):
            found.append(f"nginx access log lacks the {name} probe's GET /ws 101 ({client})")
    for f in found:
        problem(f"{rel}: {f}")
    return not found


def check_assets(rel, d, checks, served):
    """The scripts and stylesheets: the recorded refs are the ones index.served.html references, and each is the file
    itself, not nginx's SPA fallback (try_files ... /index.html answers a missing /assets/* with 200 and the index):
    its size differs from the served index's, and the web container's access log has the runner's GET of that path,
    200, with that many body bytes."""
    found = []
    parser = console.Assets()
    parser.feed(served.decode(errors="replace"))
    assets = (checks.get("assets") or {}).get("assets") or []
    if [a.get("ref") for a in assets] != parser.refs:
        found.append(f"asset refs {[a.get('ref') for a in assets]} are not the ones index.served.html references "
                     f"{parser.refs}")
    lines = nginx_lines(d)
    for a in assets:
        ref, size = a.get("ref") or "", a.get("bytes")
        if size == len(served):
            found.append(f"asset {ref} has the served index's size ({size} bytes): the SPA fallback, not the file")
        pattern = re.compile(r'"GET ' + re.escape(ref) + r' HTTP/1\.1" 200 ' + str(size) + r' ')
        if not any(pattern.search(l) and '"Python-urllib/' in l for l in lines):
            found.append(f"nginx access log lacks the runner's GET {ref} 200 with {size} body bytes")
    for f in found:
        problem(f"{rel}: {f}")
    return not found


def payload_shape(value):
    """What the console reads of a payload: the field names (recursively, in any order), each value's JSON type, and
    the values of the status and role fields it renders; ids, times and other values are left out."""
    if isinstance(value, dict):
        return {k: (v if k in ("status", "state", "role") and isinstance(v, str) else payload_shape(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [payload_shape(v) for v in value]
    return "null" if value is None else type(value).__name__


def message_shapes(stdout):
    """(type, device given, payload shape) of every `ws type=<type> device=<id> payload=<json>` line, in order."""
    shapes = []
    for m in re.finditer(r"^ws type=(\S+) device=(\S*) payload=(.*)$", stdout, re.M):
        try:
            payload = payload_shape(json.loads(m.group(3)))
        except ValueError:
            payload = "unparsable payload"
        shapes.append((m.group(1), bool(m.group(2)), payload))
    return shapes


def check_images(rel, d, run, image_set):
    """--build, rebuilt ids, image names of the set, override file and provenance. Returns the recomputed mismatches."""
    expected = console.images_for(image_set)
    if not run.get("build"):
        problem(f"{rel}: made without --build")
    names = {service: (run.get("images") or {}).get(service, {}).get("name") for service in SERVICES}
    if names != expected or set(run.get("images") or {}) != set(SERVICES):
        problem(f"{rel}: images {names} are not the {image_set} set {expected}")
    for service, name in expected.items():
        want = console.WEB_IMAGE if service == "web" else None
        if want is None and not name.startswith(IMAGE_PREFIX[image_set]):
            problem(f"{rel}: {service} image {name} is not a {IMAGE_PREFIX[image_set]}* image")
    java_override = console.JAVA_OVERRIDE in (run.get("compose_files") or [])
    if java_override != (image_set == "java"):
        problem(f"{rel}: compose files {run.get('compose_files')} do not match the {image_set} set")
    override = d / "images.override.yml"
    if not override.is_file() or override.read_text() != console.override_text(expected):
        problem(f"{rel}: images.override.yml does not pin exactly the {image_set} images")
    ids = ids_of(run)
    builds = {b.get("image"): b for b in run.get("image_builds") or []}
    if set(builds) != set(expected.values()):
        problem(f"{rel}: rebuilt images {sorted(builds)} differ from the set's {sorted(set(expected.values()))}")
    for image, b in sorted(builds.items()):
        if b.get("exit_code") != 0 or not b.get("id"):
            problem(f"{rel}: build of {image} exit {b.get('exit_code')} id {b.get('id')}")
        if b.get("id") != ids.get(image):
            problem(f"{rel}: build id of {image} {b.get('id')} differs from the run's {ids.get(image)}")
        if not b.get("log") or not (d / b["log"]).is_file():
            problem(f"{rel}: build log of {image} missing")
    prov = run.get("provenance") or {}
    mismatches = labkit.provenance_mismatches(ids, prov.get("tags_at_start"), prov.get("tags_before_cleanup"),
                                              prov.get("containers"))
    if mismatches != (prov.get("mismatches") or []):
        problem(f"{rel}: recorded provenance mismatches differ from the recomputed ones")
    containers = {c.get("service"): c for c in prov.get("containers") or []}
    for service in SERVICES:
        c = containers.get(service)
        want = (run.get("images") or {}).get(service) or {}
        if c is None:
            problem(f"{rel}: no container of {service} in the provenance record")
        elif c.get("image") != want.get("name") or c.get("id") != want.get("id"):
            problem(f"{rel}: container {c.get('container')} ran {c.get('image')} {c.get('id')}, "
                    f"recorded {want.get('name')} {want.get('id')}")
    return mismatches


def check_probe_binaries(rel, d, run):
    steps = [s.get("step") for s in run.get("steps") or []]
    jars = run.get("jars") or []
    jar = jars[0] if len(jars) == 1 else {}
    if jar.get("path") != "java/wsprobe/target/wsprobe.jar" or not re.fullmatch(r"[0-9a-f]{64}", jar.get("sha256") or ""):
        problem(f"{rel}: wsprobe jar record {jars}")
    if "jar-build" not in steps or not (d / "jar-build.log").is_file():
        problem(f"{rel}: the runner's jar build (step and jar-build.log) is missing")
    elif "probe-java" in steps and steps.index("jar-build") > steps.index("probe-java"):
        problem(f"{rel}: the Java probe ran before the jar build")
    launcher = d / "java-bin" / "wsprobe"
    text = launcher.read_text(errors="replace") if launcher.is_file() else ""
    jar_line = re.search(r'^JAR="([^"]*)"$', text, re.M)
    if not jar_line or jar_line.group(1) != "<repo>/" + (jar.get("path") or ""):
        problem(f"{rel}: java-bin/wsprobe does not launch <repo>/{jar.get('path')}")
    go_probe = run.get("go_probe") or {}
    if go_probe.get("path") != "build/go-bin/wsprobe" or not re.fullmatch(r"[0-9a-f]{64}", go_probe.get("sha256") or ""):
        problem(f"{rel}: Go probe record {go_probe}")


def check_ledger(rel, run, lines):
    starts = [l for l in lines if l.get("event") == "start"]
    ends = [l for l in lines if l.get("event") == "end"]
    if len(starts) != 1 or starts[0].get("start") != run.get("start") or starts[0].get("fingerprint") != run.get("fingerprint"):
        problem(f"{rel}: ledger.jsonl start line does not match the run")
    if run.get("verdict") != "incomplete":
        if len(ends) != 1 or ends[0].get("exit_code") != run.get("exit_code") or ends[0].get("start") != run.get("start"):
            problem(f"{rel}: ledger.jsonl end line missing or not matching the run")


def recompute(rel, d, run, image_set):
    """(problems, details) recomputed from the raw files of one attempt."""
    found = []
    mismatches = check_images(rel, d, run, image_set)
    check_probe_binaries(rel, d, run)
    checks = jload(d / "checks.json") if (d / "checks.json").is_file() else None
    if checks is None:
        return ["checks.json missing"], {}
    raw = {name: {k: v for k, v in value.items() if k not in ("ok", "detail", "equal_to_built")}
           for name, value in checks.items()}
    built = (d / "index.built.html").read_bytes() if checks["index"].get("built_read_exit") == 0 else None
    served = (d / "index.served.html").read_bytes() if (d / "index.served.html").is_file() else b""
    judged = console.judge(raw, served, built)
    if {k: v.get("ok") for k, v in judged.items()} != {k: v.get("ok") for k, v in checks.items()}:
        problem(f"{rel}: recorded check results differ from the recomputed ones")
    if (run.get("checks") or {}) and {k: v.get("ok") for k, v in run["checks"].items()} != {k: v.get("ok") for k, v in judged.items()}:
        problem(f"{rel}: run.json check results differ from the recomputed ones")
    if not check_assets(rel, d, checks, served):
        found.append("console assets not shown to be the referenced files")
    probes = {}
    for name in RUNS:
        if (d / f"probe-{name}.log").is_file():
            stdout = probe_stdout(d, name)
            code = ((run.get("probes") or {}).get(name) or {}).get("exit_code")
            probes[name] = {"exit_code": code, "stdout": stdout}
            if TERMINAL not in stdout.splitlines():
                found.append(f"{name} probe log lacks the line {TERMINAL}")
    found += console.evaluate(judged, probes, mismatches)
    if not check_nginx(rel, d):
        found.append("nginx access log incomplete")
    details = {"probes": {n: p["exit_code"] for n, p in probes.items()},
               "online": (checks.get("devices") or {}).get("online")}
    return found, details


def readme_tables():
    text = (HERE / "README.md").read_text()
    tables, current = {}, None
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.*)$", line)
        if heading:
            current = heading.group(1).strip()
            continue
        if current and line.startswith("|") and not re.match(r"^\|\s*-", line):
            cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
            tables.setdefault(current, []).append(cells)
    return text, {name: rows[1:] for name, rows in tables.items() if rows}


def check_web_check():
    path = HERE / "web-check.log"
    if not path.is_file():
        problem("web-check.log missing")
        return
    lines = [l for l in path.read_text(errors="replace").splitlines() if l.strip()]
    text = "\n".join(lines)
    for step in ("> eslint . --max-warnings=0", "> vitest run", "> tsc -b && vite build"):
        if step not in text:
            problem(f"web-check.log lacks the step {step!r}")
    if not lines or lines[-1].strip() != "web-check: ok":
        problem("web-check.log does not end with 'web-check: ok'")


def published():
    markers = {"ledger.jsonl", *labkit.RUN_FILES}
    for d in sorted(p for p in HERE.rglob("*") if p.is_dir() and not p.is_symlink()):
        names = {c.name for c in d.iterdir()}
        if not names & markers:
            continue
        run = next((jload(d / n) for n in labkit.RUN_FILES if n in names), None)
        yield d, run, sigs.read_ledger_copy(d), d.relative_to(HERE).parts[0] == "superseded"


def check_against_go(by_run, shapes_of):
    """Each probe of every passed counted attempt received what it received from the Go reference (the latest counted
    go attempt): the same message types in the same order, each with or without a device, with the same payload
    shape (message_shapes)."""
    go = sorted(by_run.get("go", []))
    if not go or go[-1][2] != "passed":
        return
    reference = go[-1][3]
    for name in RUNS:
        if not shapes_of[reference].get(name):
            problem(f"{reference}: the Go reference has no {name} probe messages to compare with")
    for run_name in RUNS:
        for _, _, outcome, rel in sorted(by_run.get(run_name, [])):
            if outcome != "passed" or rel == reference:
                continue
            for name in RUNS:
                want, got = shapes_of[reference].get(name) or [], shapes_of[rel].get(name) or []
                if [s[0] for s in got] != [s[0] for s in want]:
                    problem(f"{rel}: the {name} probe's message types {[s[0] for s in got]} differ from the Go "
                            f"reference {reference}'s {[s[0] for s in want]}")
                elif got != want:
                    at = next(i for i, (g, w) in enumerate(zip(got, want)) if g != w)
                    problem(f"{rel}: the {name} probe's message {at + 1} ({got[at][0]}) differs in shape from the Go "
                            f"reference {reference}'s: {got[at]!r} against {want[at]!r}")


def main(summary=None):
    check_web_check()
    text, tables = readme_tables()
    counted_rows = {(r[0], r[1], r[2]): r for r in tables.get("Attempts", []) if len(r) >= 5}
    superseded_rows = {(r[0], r[1], r[2]): r for r in tables.get("Superseded attempts", []) if len(r) >= 5}
    image_rows = {(r[0], r[1]): (r[2], r[3]) for r in tables.get("Images", []) if len(r) >= 4}
    sequence_rows = {(r[0], r[1]): r[2] for r in tables.get("WebSocket message sequences", []) if len(r) >= 3}
    seen_keys, seen_superseded, seen_images, seen_sequences = set(), set(), set(), set()
    fingerprints, by_run, shapes_of = set(), {}, {}
    summary_attempts, images, message_sequences, superseded_runs = [], {}, {}, []
    for d, run, lines, superseded in published():
        rel = d.relative_to(HERE)
        if run is None:
            problem(f"{rel}: no run.json")
            continue
        key = (run.get("runner"), run.get("label"), run.get("start"))
        if superseded:
            seen_superseded.add(key)
            superseded_runs.append({k: run.get(k) for k in ("runner", "label", "start", "verdict")})
            if key not in superseded_rows:
                problem(f"{rel}: superseded attempt missing from the README's superseded table")
            elif superseded_rows[key][3] != run.get("verdict"):
                problem(f"{rel}: README superseded verdict {superseded_rows[key][3]} differs from run.json")
            continue
        seen_keys.add(key)
        label = run.get("label") or ""
        match = LABEL.match(label)
        if run.get("runner") != RUNNER:
            problem(f"{rel}: runner {run.get('runner')} is not {RUNNER}")
        if not match:
            problem(f"{rel}: label {label} is not {PREFIX}go-<n> or {PREFIX}java-<n>")
            continue
        image_set = match.group(1)
        if run.get("image_set") != image_set:
            problem(f"{rel}: label {label} but image set {run.get('image_set')}")
        if rel.parts[0] != RUNNER or rel.name != label:
            problem(f"{rel}: published outside {RUNNER}/{label}")
        fingerprints.add(run.get("fingerprint"))
        for field in ("fingerprint", "git_sha"):
            if not run.get(field) or run[field] not in text:
                problem(f"{rel}: the README does not state the {field} {run.get(field)}")
        check_ledger(rel, run, lines)
        row = counted_rows.get(key)
        if row is None:
            problem(f"{rel}: attempt missing from the README's attempt table")
        elif row[3] != run.get("verdict"):
            problem(f"{rel}: README verdict {row[3]} differs from run.json {run.get('verdict')}")
        for service, value in (run.get("images") or {}).items():
            seen_images.add((label, service))
            if image_rows.get((label, service)) != (value.get("name"), value.get("id")):
                problem(f"{rel}: README image row for {service} {image_rows.get((label, service))} differs from "
                        f"run.json {(value.get('name'), value.get('id'))}")
        interrupted = sigs.is_interrupted(run, lines)
        found, details = ([], {}) if interrupted else recompute(rel, d, run, image_set)
        sequences = {name: message_types(probe_stdout(d, name)) for name in RUNS if (d / f"probe-{name}.log").is_file()}
        for name, types in sequences.items():
            seen_sequences.add((label, name))
            if sequence_rows.get((label, name)) != ", ".join(types):
                problem(f"{rel}: README message sequence of the {name} probe {sequence_rows.get((label, name))!r} "
                        f"differs from the log's {', '.join(types)!r}")
        outcome = "interrupted" if interrupted else ("passed" if run.get("verdict") == "passed" else "failed")
        if outcome == "passed":
            residual = (run.get("cleanup") or {}).get("residual")
            if found or residual or run.get("failure") or run.get("exit_code") != 0 or run.get("problems"):
                problem(f"{rel}: recorded pass, but recomputed problems {found[:5]} residual {residual}")
        elif outcome == "failed":
            if not found and not run.get("failure"):
                problem(f"{rel}: recorded {run.get('verdict')} without a failure record or a recomputed problem")
            cause = row[4] if row else ""
            m = re.match(r"host interference: (\S+):(\d+) (\S+)$", cause or "")
            if not m:
                problem(f"{rel}: failed attempt without a host-interference cause in the README ({cause!r}); "
                        "any other failure is escalated and its attempts superseded")
            elif not sigs.line_has_signature(d, m.group(1), int(m.group(2)), m.group(3)):
                problem(f"{rel}: README cause {cause!r} is not a signature line of the failure record")
            else:
                outcome = "host-interference"
        by_run.setdefault(image_set, []).append((run.get("start"), int(match.group(2)), outcome, rel))
        shapes_of[rel] = {name: message_shapes(probe_stdout(d, name)) for name in sequences}
        summary_attempts.append({"runner": run.get("runner"), "label": label, "cell": image_set,
                         "number": int(match.group(2)), "start": run.get("start"), "verdict": run.get("verdict"),
                         "outcome": outcome.replace("host-interference", "host interference"),
                         "git_sha": run.get("git_sha")})
        for service, value in (run.get("images") or {}).items():
            images[f"{label} {service}"] = [value.get("name"), value.get("id")]
        for name, types in sequences.items():
            message_sequences[f"{label} {name}"] = ", ".join(types)
        print(f"{label:16} {outcome:17} {json.dumps(details, sort_keys=True)}")
    for key in counted_rows:
        if key not in seen_keys:
            problem(f"README lists {key} but no such counted attempt is published")
    for key in superseded_rows:
        if key not in seen_superseded:
            problem(f"README lists superseded {key} but it is not under superseded/")
    for key in image_rows:
        if key not in seen_images:
            problem(f"README image row {key} matches no counted attempt")
    for key in sequence_rows:
        if key not in seen_sequences:
            problem(f"README message sequence row {key} matches no counted attempt's probe log")
    if len(fingerprints) > 1:
        problem(f"counted attempts carry {len(fingerprints)} different fingerprints")
    for name in RUNS:
        attempts = sorted(by_run.get(name, []))
        if not attempts:
            problem(f"run {name}: no counted attempt")
            continue
        if [a[1] for a in attempts] != sorted(a[1] for a in attempts):
            problem(f"run {name}: attempt numbers are not in start order")
        if attempts[-1][2] != "passed":
            problem(f"run {name}: the latest counted attempt {attempts[-1][3]} is {attempts[-1][2]}")
        if sum(1 for a in attempts if a[2] in ("interrupted", "host-interference")) > 3:
            problem(f"run {name}: more than three interrupted or host-interference attempts")
    check_against_go(by_run, shapes_of)
    for p in problems:
        print("PROBLEM:", p)
    print(f"check.py: {sum(len(v) for v in by_run.values())} counted attempt(s), {len(problems)} problem(s)")
    if summary is not None:
        cells = {}
        for name, rows in by_run.items():
            rows = sorted(rows)
            counts = {}
            for r in rows:
                o = r[2].replace("host-interference", "host interference")
                counts[o] = counts.get(o, 0) + 1
            cells[name] = {"attempts": len(rows), "latest": rows[-1][3].name,
                           "latest_outcome": rows[-1][2].replace("host-interference", "host interference"),
                           "outcomes": counts}
        summary_attempts.sort(key=lambda a: a["start"] or "")
        summary.update({
            "schema": "fleetrelay-phase3-summary/1", "package": "P3-8", "ok": not problems,
            "problems": list(problems), "fingerprints": sorted(f for f in fingerprints if f),
            "git_shas": sorted({a.pop("git_sha") for a in summary_attempts} - {None}),
            "attempts": summary_attempts, "cells": cells,
            "superseded": sorted(superseded_runs, key=lambda r: r.get("start") or ""),
            "images": images, "message_sequences": message_sequences,
        })
    return 1 if problems else 0


def summary_main():
    real, summary = sys.stdout, {}
    sys.stdout = sys.stderr
    try:
        code = main(summary)
    finally:
        sys.stdout = real
    json.dump(summary, real, sort_keys=True)
    real.write("\n")
    return code


if __name__ == "__main__":
    if sys.argv[1:] == ["--summary-json"]:
        sys.exit(summary_main())
    if sys.argv[1:]:
        print("usage: check.py [--summary-json]", file=sys.stderr)
        sys.exit(2)
    sys.exit(main())
