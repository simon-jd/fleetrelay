#!/usr/bin/env python3
"""Recompute the verdicts of the P3-19 Java image readiness runs from the published raw files in this directory.

Run from the repository root: python3 -B docs/evidence/<this directory>/check.py [--current]

Lab proof runs (lab-run/ and lab-failover/, labels fx19-):
  lab-run        lab-run's evaluate() over raw/reliability.json, the selected image ids and the provenance
                 observations recorded in run.json (mismatches recomputed with labkit.provenance_mismatches);
  lab-failover   lab-failover's decide() over the input rebuilt from submissions.json, sessions-after.json,
                 sessions-at-kill.json, journals-before.json, journals-after.json and run.json.
Each attempt belongs to one cell, derived from the services recorded in run.json:
  lab-java          lab-run, all five lab services java          the last three counted attempts each pass or end
                                                                 with P3-20's signature (three in a row; amendment AM2)
  lab-go-simjava    lab-run, device-sim java, the rest go         the latest counted attempt passes
  fo-go-java        lab-failover, gateway-a go, gateway-b java, rest java   the latest counted attempt passes
  fo-java-go        lab-failover, gateway-a java, gateway-b go, rest java   the latest counted attempt passes
Every counted attempt was made with --build, carries the README's code fingerprint, and is listed in the README's
"Attempts" table with its verdict; a failed attempt needs a cause there. A counted attempt is accepted only when it
passed, was interrupted (lab_signatures.is_interrupted), failed with a host interference signature that the README
cause names as `host interference: FILE:LINE SIGNATURE`, or (lab-java only) failed with P3-20's signature and the
README cause starts with `P3-20:`. Any other failure, in particular the `devices: null` TypeError this package fixes,
is a problem. Attempts under superseded/ must be listed in the "Superseded attempts" table and do not count.

P3-20's signature (contract amendment AM2), recomputed from the attempt's raw files:
  run.json         verdict failed, failed step `lab`, lab exit 1;
  reliability.json exactly scenarios 1 to 4 of lab-run's SCENARIOS, in that order, all passed;
  evaluate()       finds only "lab script exited 1" and the four missing later scenarios (no provenance or runtime
                   image problem);
  reliability-failure.json  type TimeoutError, error "timed out";
  lab.log          the last traceback goes through reliability() at the `completed(api, cid)` line that precedes
                   record('postgres_sigkill_committed_command_recovery', ...) in scripts/verify-docker-lab.py, then
                   completed() (and its http() call; no other lab frame), and ends with `TimeoutError: timed out`.

Empty-cache build (empty-cache-build/): no BuildKit cache record matched the fresh cache id before the build and at
least one did after it (buildx-du-before.txt, buildx-du-after.txt), each of the four build logs names its image
and has no Maven wrapper checksum failure, and inspect.txt shows
Healthcheck null for control-api, dispatcher and stream-gateway and a marker test for device-sim.

Negative controls (negative-controls/):
  (a) nofix-build-*.log: the build stage without the unzip fix, empty cache, fails with the wrapper's checksum error;
  (b) lab-run/fx19-neg-*: the all-Java lab run with the device-sim healthcheck removed failed, the lab's
      raw/reliability-failure.json is the `devices: null` TypeError, and neg-image-healthcheck.txt shows the private
      device-sim image had no healthcheck.

--current additionally requires the README fingerprint to equal labkit.fingerprint() of the working tree (true only
on the package's final tree; the archive check above does not depend on later source changes).
Exit 0 when everything holds, 1 otherwise.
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
lab_run = load("lab_run", "lab-run")
failover = load("lab_failover", "lab-failover")

PREFIX = "fx19-"
NEG_PREFIX = "fx19-neg-"
SERVICES = ("control-api", "gateway-a", "gateway-b", "dispatcher", "device-sim")
CELLS = {"lab-java": 3, "lab-go-simjava": 1, "fo-go-java": 1, "fo-java-go": 1}
JAVA_IMAGES = ("control-api", "dispatcher", "stream-gateway", "device-sim")
CHECKSUM_ERROR = "Failed to validate Maven distribution SHA-256"
LAB_SCRIPT = ROOT / "scripts" / "verify-docker-lab.py"
P320_SCENARIO = "postgres_sigkill_committed_command_recovery"
problems = []


def problem(text):
    problems.append(text)


def jload(path):
    return json.loads(pathlib.Path(path).read_text())


def cell_of(run):
    s = run.get("services") or {}
    if run.get("runner") == "lab-run":
        if all(s.get(k) == "java" for k in SERVICES):
            return "lab-java"
        if s.get("device-sim") == "java" and all(s.get(k) == "go" for k in SERVICES if k != "device-sim"):
            return "lab-go-simjava"
    if run.get("runner") == "lab-failover" and s.get("control-api") == "java" and s.get("dispatcher") == "java" \
            and s.get("device-sim") == "java":
        pair = (s.get("gateway-a"), s.get("gateway-b"))
        if pair == ("go", "java"):
            return "fo-go-java"
        if pair == ("java", "go"):
            return "fo-java-go"
    return None


def ids_of(run):
    return {v["name"]: v["id"] for v in (run.get("images") or {}).values()}


def provenance(run):
    prov = run.get("provenance") or {}
    mismatches = labkit.provenance_mismatches(ids_of(run), prov.get("tags_at_start"), prov.get("tags_before_cleanup"),
                                              prov.get("containers"))
    if mismatches != (prov.get("mismatches") or []):
        problem(f"{run['runner']} {run['label']}: recorded provenance mismatches differ from the recomputed ones")
    return mismatches


def recompute(runner, d, run):
    """(problems, details) recomputed from the raw files of one attempt."""
    if runner == "lab-run":
        mismatches = provenance(run)
        rel = d / "raw" / "reliability.json"
        records = jload(rel) if rel.is_file() else None
        images = {service: v["name"] for service, v in (run.get("images") or {}).items()}
        found = lab_run.evaluate(run.get("lab_exit"), records, images, ids_of(run), mismatches)
        return found, {"scenarios_passed": sum(1 for r in records or [] if r.get("status") == "passed"),
                       "provenance_mismatches": len(mismatches)}
    if runner == "lab-failover":
        data = failover.rebuild(run, jload(d / "submissions.json"), jload(d / "sessions-after.json"),
                                jload(d / "sessions-at-kill.json"), jload(d / "journals-before.json"),
                                jload(d / "journals-after.json"))
        provenance(run)
        decision = failover.decide(data)
        recorded = run.get("decision") or {}
        if (recorded.get("kind1"), recorded.get("kind2")) != (decision["kind1"], decision["kind2"]):
            problem(f"lab-failover {run['label']}: recorded crossing counts {recorded.get('kind1')}/"
                    f"{recorded.get('kind2')} differ from the recomputed {decision['kind1']}/{decision['kind2']}")
        if len(data["submissions"]) != run.get("n"):
            problem(f"lab-failover {run['label']}: N={run.get('n')} but submissions.json holds {len(data['submissions'])}")
        return decision["problems"], {"n": run.get("n"), "kind1": decision["kind1"], "kind2": decision["kind2"],
                                      "killed": (run.get("kill") or {}).get("gateway"),
                                      "provenance_mismatches": len(data["provenance_mismatches"])}
    return [f"unknown runner {runner}"], {}


def scenario5_completed_line():
    """Line number of the completed(api, cid) call of scenario 5 in the frozen lab script."""
    lines = LAB_SCRIPT.read_text().splitlines()
    record = next(i for i, line in enumerate(lines) if f"record('{P320_SCENARIO}'" in line)
    call = max(i for i in range(record) if lines[i].strip() == "completed(api, cid)")
    return call + 1


def p320_signature(d, run, found):
    """Reasons the attempt does not carry P3-20's signature (empty list: it does)."""
    reasons = []
    failure = run.get("failure") or {}
    if run.get("verdict") != "failed" or failure.get("step") != "lab" or run.get("lab_exit") != 1:
        reasons.append(f"verdict {run.get('verdict')}, failed step {failure.get('step')}, lab exit {run.get('lab_exit')}")
    rel = d / "raw" / "reliability.json"
    records = jload(rel) if rel.is_file() else None
    names = [r.get("scenario") for r in records] if isinstance(records, list) else None
    if names != lab_run.SCENARIOS[:4] or any(r.get("status") != "passed" for r in records):
        reasons.append(f"reliability.json scenarios {names} are not scenarios 1 to 4 all passed")
    if lab_run.SCENARIOS[4] != P320_SCENARIO:
        reasons.append(f"lab-run's fifth scenario is {lab_run.SCENARIOS[4]}, not {P320_SCENARIO}")
    missing = sorted(lab_run.SCENARIOS[4:])
    expected = ["lab script exited 1", f"scenarios differ: missing {missing}, unexpected [], duplicated []"]
    if found != expected:
        reasons.append(f"evaluate() problems {found} are not exactly {expected}")
    ff = d / "raw" / "reliability-failure.json"
    rec = jload(ff) if ff.is_file() else {}
    if rec.get("type") != "TimeoutError" or rec.get("error") != "timed out":
        reasons.append(f"reliability-failure.json is {rec}, not TimeoutError 'timed out'")
    log = d / "lab.log"
    text = log.read_text(errors="replace") if log.is_file() else ""
    tb = text.rsplit("Traceback (most recent call last):", 1)
    frames = re.findall(r'File "[^"]*verify-docker-lab\.py", line (\d+), in (\w+)', tb[1]) if len(tb) == 2 else []
    tail = [line for line in (tb[1].splitlines() if len(tb) == 2 else []) if line.strip()]
    want = (str(scenario5_completed_line()), "reliability")
    after = [f[1] for f in frames[frames.index(want) + 1:]] if want in frames else []
    if after not in (["completed"], ["completed", "http"]) or not tail or tail[-1] != "TimeoutError: timed out":
        reasons.append(f"lab.log's last traceback {frames} does not go reliability:{want[0]} -> completed (-> http) "
                       f"and end with 'TimeoutError: timed out'")
    return reasons


def readme():
    return (HERE / "README.md").read_text()


def readme_tables(text):
    tables, current = {}, None
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.*)$", line)
        if heading:
            current = heading.group(1).strip()
            continue
        if current and line.startswith("|") and not re.match(r"^\|\s*-", line):
            cells = [c.strip().strip("`") for c in line.strip().strip("|").split("|")]
            tables.setdefault(current, []).append(cells)
    return {name: rows[1:] for name, rows in tables.items() if rows}


def readme_fingerprint(text):
    m = re.search(r"code fingerprint `([0-9a-f]{64})`", text)
    return m.group(1) if m else None


def published(base):
    markers = {"ledger.jsonl", *labkit.RUN_FILES}
    if not base.is_dir():
        return
    for d in sorted(p for p in base.rglob("*") if p.is_dir() and not p.is_symlink()):
        names = {c.name for c in d.iterdir()}
        if not names & markers:
            continue
        run = None
        for name in labkit.RUN_FILES:
            if name in names:
                run = jload(d / name)
                break
        yield d, run, sigs.read_ledger_copy(d)


def check_runs(text, tables):
    counted_rows = {(r[0], r[1], r[2]): r for r in tables.get("Attempts", [])}
    superseded_rows = {(r[0], r[1], r[2]): r for r in tables.get("Superseded attempts", [])}
    want_fp = readme_fingerprint(text)
    if not want_fp:
        problem("README states no code fingerprint (`code fingerprint `<64 hex>``)")
    seen_counted, seen_superseded, by_cell = set(), set(), {}
    for top in ("lab-run", "lab-failover", "superseded"):
        for d, run, lines in published(HERE / top):
            rel = d.relative_to(HERE)
            if run is None:
                problem(f"{rel}: no run.json")
                continue
            key = (run.get("runner"), run.get("label"), run.get("start"))
            if top == "superseded":
                seen_superseded.add(key)
                if key not in superseded_rows:
                    problem(f"{rel}: superseded attempt missing from the README's superseded table")
                continue
            seen_counted.add(key)
            runner, label = run.get("runner"), run.get("label") or ""
            if not label.startswith(PREFIX) or label.startswith(NEG_PREFIX):
                problem(f"{rel}: label {label} is not a lab proof label ({PREFIX}, not {NEG_PREFIX})")
            if run.get("fingerprint") != want_fp:
                problem(f"{rel}: fingerprint {run.get('fingerprint')} differs from the README's {want_fp}")
            if not run.get("build"):
                problem(f"{rel}: attempt was made without --build")
            cell = cell_of(run)
            if cell is None:
                problem(f"{rel}: services {run.get('services')} match no cell")
                continue
            row = counted_rows.get(key)
            if row is None:
                problem(f"{rel}: attempt missing from the README's attempt table")
            else:
                if row[3] != cell:
                    problem(f"{rel}: README cell {row[3]} differs from the recorded services ({cell})")
                if row[4] != run.get("verdict"):
                    problem(f"{rel}: README verdict {row[4]} differs from run.json {run.get('verdict')}")
            interrupted = sigs.is_interrupted(run, lines)
            found, details = ([], {}) if interrupted else recompute(runner, d, run)
            outcome = "interrupted" if interrupted else ("passed" if run.get("verdict") == "passed" else "failed")
            if outcome == "passed":
                residual = (run.get("cleanup") or {}).get("residual") or run.get("residual")
                if found or residual or run.get("failure") or run.get("exit_code") != 0:
                    problem(f"{rel}: recorded pass, but recomputed problems {found[:5]} residual {residual}")
            elif outcome == "failed":
                cause = row[5] if row and len(row) > 5 else ""
                if not found and run.get("exit_code") == 0:
                    problem(f"{rel}: recorded failure, but nothing failed in the recomputation")
                match = re.match(r"host interference: (\S+):(\d+) (\S+)$", cause or "")
                if not cause:
                    problem(f"{rel}: failed attempt without a cause in the README")
                elif match:
                    outcome = "host-interference"
                    if not sigs.line_has_signature(d, match.group(1), int(match.group(2)), match.group(3)):
                        problem(f"{rel}: README cause {cause!r} is not a signature line of the failure record")
                elif cause.startswith("P3-20:"):
                    outcome = "p3-20"
                    reasons = p320_signature(d, run, found) if cell == "lab-java" else [f"cell {cell} is not lab-java"]
                    for reason in reasons:
                        problem(f"{rel}: README cause names P3-20, but {reason}")
                else:
                    problem(f"{rel}: failed for a reason that is neither host interference nor P3-20's signature "
                            f"(README cause {cause!r}; recomputed {found[:5]})")
            by_cell.setdefault(cell, []).append((run.get("start"), outcome, rel))
            print(f"{runner:13} {label:28} {cell:15} {outcome:12} {json.dumps(details, sort_keys=True)}")
    for key in counted_rows:
        if key not in seen_counted:
            problem(f"README lists {key} but no such counted attempt is published")
    for key in superseded_rows:
        if key not in seen_superseded:
            problem(f"README lists superseded {key} but it is not under superseded/")
    for cell, need in CELLS.items():
        attempts = sorted(by_cell.get(cell, []))
        last = attempts[-need:]
        accepted = ("passed", "p3-20") if cell == "lab-java" else ("passed",)
        retried = [a for a in attempts if a[1] in ("host-interference", "interrupted")]
        if len(retried) > 3:
            problem(f"cell {cell}: {len(retried)} host interference or interrupted attempts (at most 3)")
        if len(last) < need or any(a[1] not in accepted for a in last):
            problem(f"cell {cell}: the last {need} counted attempt(s) {[(str(a[2]), a[1]) for a in last]} "
                    f"are not all {' or '.join(accepted)}")
    return want_fp, sum(len(v) for v in by_cell.values())


def check_empty_cache():
    d = HERE / "empty-cache-build"
    cache_id = (d / "cache-id.txt").read_text().split()[-1] if (d / "cache-id.txt").is_file() else ""
    if not re.fullmatch(r"fx19-m2-[0-9TZ]+-\d+", cache_id):
        problem(f"empty-cache-build/cache-id.txt: unexpected cache id {cache_id!r}")
    counts = {}
    for name in ("before", "after"):
        f = d / f"buildx-du-{name}.txt"
        m = re.search(r"^records matching (\S+): (\d+)$", f.read_text(), re.M) if f.is_file() else None
        if not m or m.group(1) != cache_id:
            problem(f"empty-cache-build/buildx-du-{name}.txt: no count of records matching {cache_id}")
        else:
            counts[name] = int(m.group(2))
    if counts.get("before") != 0 or not counts.get("after"):
        problem(f"cache id {cache_id}: BuildKit cache records before/after the build {counts}; expected 0 before and "
                f"at least 1 after")
    for s in JAVA_IMAGES:
        log = d / f"build-{s}.log"
        text = log.read_text(errors="replace") if log.is_file() else ""
        if CHECKSUM_ERROR in text or not re.search(r"naming to \S*fleetrelay-java-%s:fx19-empty\S* done" % re.escape(s),
                                                   text):
            problem(f"{log.relative_to(HERE)}: no successful build of fleetrelay-java-{s}:fx19-empty")
    inspect = d / "inspect.txt"
    health = {}
    for line in (inspect.read_text().splitlines() if inspect.is_file() else []):
        name, _, value = line.partition(" ")
        health[name] = value.strip()
    for s in ("control-api", "dispatcher", "stream-gateway"):
        if health.get(s) != "null":
            problem(f"empty-cache-build/inspect.txt: {s} Healthcheck {health.get(s)!r}, expected null")
    dev = health.get("device-sim", "null")
    if dev == "null" or "/tmp/" not in dev:
        problem(f"empty-cache-build/inspect.txt: device-sim Healthcheck {dev!r} does not test a marker under /tmp")
    print(f"empty-cache build: cache id {cache_id}, healthchecks {health}")


def check_negative_controls():
    d = HERE / "negative-controls"
    logs = sorted(d.glob("nofix-build-*.log"))
    if not logs:
        problem("negative-controls: no nofix-build-*.log")
    for log in logs:
        if CHECKSUM_ERROR not in log.read_text(errors="replace"):
            problem(f"{log.relative_to(HERE)}: no wrapper checksum error")
    neg = list(published(d / "lab-run"))
    if not neg:
        problem("negative-controls/lab-run: no fx19-neg- attempt")
    for a, run, _ in neg:
        rel = a.relative_to(HERE)
        if not (run.get("label") or "").startswith(NEG_PREFIX) or cell_of(run) != "lab-java":
            problem(f"{rel}: not an all-Java fx19-neg- lab run")
        fail = a / "raw" / "reliability-failure.json"
        rec = jload(fail) if fail.is_file() else {}
        if run.get("verdict") == "passed" or rec.get("type") != "TypeError" or "NoneType" not in rec.get("error", ""):
            problem(f"{rel}: expected a failed run with the lab's devices-null TypeError, got verdict "
                    f"{run.get('verdict')} and failure {rec}")
        print(f"negative control {run.get('label')}: verdict {run.get('verdict')}, lab failure {rec}")
    hc = d / "neg-image-healthcheck.txt"
    if not hc.is_file() or hc.read_text().split()[-1:] != ["null"]:
        problem("negative-controls/neg-image-healthcheck.txt does not show a null Healthcheck")


def main(argv):
    text = readme()
    fp, n = check_runs(text, readme_tables(text))
    check_empty_cache()
    check_negative_controls()
    if "--current" in argv:
        current = labkit.fingerprint(ROOT)
        if current != fp:
            problem(f"--current: working tree fingerprint {current} differs from the README's {fp}")
        else:
            print(f"--current: working tree fingerprint equals the README's ({fp[:16]}...)")
    for p in problems:
        print("PROBLEM:", p)
    print(f"check.py: {n} counted attempt(s), {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
