#!/usr/bin/env python3
"""Recompute the verdicts and the cause evidence of P3-20 (PostgreSQL SIGKILL and restart under full-lab load) from the
published raw files in this directory.

Run from the repository root: python3 -B docs/evidence/<this directory>/check.py [--current]

Lab proof runs (lab-run/, labels fx20-proof-): lab-run's evaluate() over raw/reliability.json, the selected image ids
and the provenance observations recorded in run.json (mismatches recomputed with labkit.provenance_mismatches). Cells,
from the services recorded in run.json:
  lab-java          all five lab services java              the last three counted attempts pass
  lab-go-simjava    device-sim java, the other services go  the latest counted attempt passes
Every counted attempt was made with --build, carries the README's code fingerprint and is listed in the README's
"Attempts" table with its verdict and exit code (run.json's exit_code); a failed attempt needs a cause there, and only
host interference (`host interference: FILE:LINE SIGNATURE`, java/scripts/lab_signatures.py) or an interrupted attempt
is accepted besides a pass. Attempts under superseded/ must be listed, with their exit code, in the "Superseded
attempts" table and do not count.

Cause (cause/), debugging runs made before the fix:
  cause/runs/<label>   published lab-run attempts. For each: the control-api start (its "control-api listening" line),
                       the PostgreSQL kill (the first pool error control-api logs after it: "marked as broken" or
                       "Failed to validate connection"), the seconds between them, the verdict, and the number of
                       `UnknownHostException` lines control-api logged (non-zero only where Hikari logged at DEBUG).
                       Every failed run fails at scenario 5's GET with the lab's TimeoutError (the traceback goes
                       through completed() at scenario 5); every failed run's kill came later after the start than
                       every passed run's, and the split lies within 1 s of the JDK's 30 s positive name cache.
                       The README's "Cause runs" table lists each run with these values.
  cause/watch/fx20-dbg-1   JSON thread dumps taken after PostgreSQL was ready again: in each, the pool's connection
                       creator sleeps in Hikari's backoff and at least one request waits for a connection in
                       ConcurrentBag.borrow; the DNS probe (getent hosts postgres inside control-api) shows the
                       name withdrawn and then back.
  cause/runs/fx20-dbg-* (DEBUG logs): a failed run logs `UnknownHostException: postgres` after PostgreSQL's restart,
                       the passed run none.
  cause/fix-runs/<label>  debugging runs with the fix: every run passes, at least one logged a failed lookup during the
                       outage (the trigger), and the README's "Fix runs" table lists each run's verdict, seconds,
                       UnknownHostException lines and the gap from PostgreSQL's third "ready to accept connections" to
                       control-api's first new connection after the kill.

Tests (it/), the outputs of the package's tests on the final tree and of their negative controls:
  it/positive          PgRestartUnderLoadIT: java and go each answer the GET after PostgreSQL's restart (200 within
                       3000 ms); failsafe-summary.txt shows the class passing.
  it/negative          the same test with mutation.patch (no GoDns call): java's GET times out (3 s), the class fails.
  it/store-positive    PoolCreatorWakeIT: the ping after the gate opens answers within its limit although the creator's
                       next dial was 2 x last_gap_ms away; PoolCreatorWakeTest passes (surefire-summary.txt).
  it/store-negative    the same with mutation.patch (no wake): the ping waits at least last_gap_ms (the backoff), the
                       class fails.
  it/store-unit-negative/<name>  PoolCreatorWakeTest with each mutation.patch: the named test fails.
  The README's "Tests" table lists each of these numbers.

--current additionally requires the README fingerprint to equal labkit.fingerprint() of the working tree.
Exit 0 when everything holds, 1 otherwise.
"""
import datetime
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

PREFIX = "fx20-proof-"
SERVICES = ("control-api", "gateway-a", "gateway-b", "dispatcher", "device-sim")
CELLS = {"lab-java": 3, "lab-go-simjava": 1}
LAB_SCRIPT = ROOT / "scripts" / "verify-docker-lab.py"
SCENARIO5 = "postgres_sigkill_committed_command_recovery"
POSITIVE_TTL = 30.0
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
    return None


def ids_of(run):
    return {v["name"]: v["id"] for v in (run.get("images") or {}).values()}


def recompute(d, run):
    prov = run.get("provenance") or {}
    mismatches = labkit.provenance_mismatches(ids_of(run), prov.get("tags_at_start"), prov.get("tags_before_cleanup"),
                                              prov.get("containers"))
    if mismatches != (prov.get("mismatches") or []):
        problem(f"lab-run {run['label']}: recorded provenance mismatches differ from the recomputed ones")
    rel = d / "raw" / "reliability.json"
    records = jload(rel) if rel.is_file() else None
    images = {service: v["name"] for service, v in (run.get("images") or {}).items()}
    found = lab_run.evaluate(run.get("lab_exit"), records, images, ids_of(run), mismatches)
    return found, records


def scenario5_completed_line():
    """Line number of the completed(api, cid) call of scenario 5 in the frozen lab script."""
    lines = LAB_SCRIPT.read_text().splitlines()
    record = next(i for i, line in enumerate(lines) if f"record('{SCENARIO5}'" in line)
    call = max(i for i in range(record) if lines[i].strip() == "completed(api, cid)")
    return call + 1


def scenario5_timeout(d, run, found, records):
    """Reasons the attempt is not the scenario-5 GET timeout (empty list: it is)."""
    reasons = []
    failure = run.get("failure") or {}
    if run.get("verdict") != "failed" or failure.get("step") != "lab" or run.get("lab_exit") != 1:
        reasons.append(f"verdict {run.get('verdict')}, failed step {failure.get('step')}, lab exit {run.get('lab_exit')}")
    names = [r.get("scenario") for r in records] if isinstance(records, list) else None
    if names != lab_run.SCENARIOS[:4] or any(r.get("status") != "passed" for r in records):
        reasons.append(f"reliability.json scenarios {names} are not scenarios 1 to 4 all passed")
    if lab_run.SCENARIOS[4] != SCENARIO5:
        reasons.append(f"lab-run's fifth scenario is {lab_run.SCENARIOS[4]}, not {SCENARIO5}")
    expected = ["lab script exited 1",
                f"scenarios differ: missing {sorted(lab_run.SCENARIOS[4:])}, unexpected [], duplicated []"]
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
        heading = re.match(r"^#{2,3}\s+(.*)$", line)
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
    for top in ("lab-run", "superseded"):
        for d, run, lines in published(HERE / top):
            rel = d.relative_to(HERE)
            if run is None:
                problem(f"{rel}: no run.json")
                continue
            key = (run.get("runner"), run.get("label"), run.get("start"))
            if top == "superseded":
                seen_superseded.add(key)
                row = superseded_rows.get(key)
                if row is None:
                    problem(f"{rel}: superseded attempt missing from the README's superseded table")
                elif len(row) < 5 or row[3] != str(run.get("exit_code")) or not row[4]:
                    problem(f"{rel}: README superseded row {row} lacks run.json's exit_code "
                            f"{run.get('exit_code')} or a reason")
                continue
            seen_counted.add(key)
            label = run.get("label") or ""
            if run.get("runner") != "lab-run" or not label.startswith(PREFIX):
                problem(f"{rel}: {run.get('runner')} {label} is not a lab-run proof attempt ({PREFIX})")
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
                if len(row) < 6 or row[5] != str(run.get("exit_code")):
                    problem(f"{rel}: README exit {row[5] if len(row) > 5 else None} differs from run.json "
                            f"exit_code {run.get('exit_code')}")
            interrupted = sigs.is_interrupted(run, lines)
            found, records = ([], None) if interrupted else recompute(d, run)
            outcome = "interrupted" if interrupted else ("passed" if run.get("verdict") == "passed" else "failed")
            if outcome == "passed":
                residual = (run.get("cleanup") or {}).get("residual") or run.get("residual")
                if found or residual or run.get("failure") or run.get("exit_code") != 0:
                    problem(f"{rel}: recorded pass, but recomputed problems {found[:5]} residual {residual}")
            elif outcome == "failed":
                cause = row[6] if row and len(row) > 6 else ""
                if not found and run.get("exit_code") == 0:
                    problem(f"{rel}: recorded failure, but nothing failed in the recomputation")
                match = re.match(r"host interference: (\S+):(\d+) (\S+)$", cause or "")
                if not cause:
                    problem(f"{rel}: failed attempt without a cause in the README")
                elif match:
                    outcome = "host-interference"
                    if not sigs.line_has_signature(d, match.group(1), int(match.group(2)), match.group(3)):
                        problem(f"{rel}: README cause {cause!r} is not a signature line of the failure record")
                else:
                    problem(f"{rel}: failed for a reason other than host interference (README cause {cause!r}; "
                            f"recomputed {found[:5]})")
            by_cell.setdefault(cell, []).append((run.get("start"), outcome, rel))
            s5 = next((r for r in records or [] if r.get("scenario") == SCENARIO5), {})
            print(f"lab-run {label:24} {cell:15} {outcome:17} scenario 5 recovery "
                  f"{s5.get('recovery_seconds', float('nan')):.2f} s")
    for key in counted_rows:
        if key not in seen_counted:
            problem(f"README lists {key} but no such counted attempt is published")
    for key in superseded_rows:
        if key not in seen_superseded:
            problem(f"README lists superseded {key} but it is not under superseded/")
    for cell, need in CELLS.items():
        attempts = sorted(by_cell.get(cell, []))
        last = attempts[-need:]
        retried = [a for a in attempts if a[1] in ("host-interference", "interrupted")]
        if len(retried) > 3:
            problem(f"cell {cell}: {len(retried)} host interference or interrupted attempts (at most 3)")
        if len(last) < need or any(a[1] != "passed" for a in last):
            problem(f"cell {cell}: the last {need} counted attempt(s) {[(str(a[2]), a[1]) for a in last]} "
                    f"are not all passed")
    return want_fp, sum(len(v) for v in by_cell.values())


# ------------------------------------------------------------------------------------------------------------- cause

def seconds(stamp):
    """Seconds since midnight of an ISO-like UTC time (YYYY-MM-DD[T ]HH:MM:SS.fff...)."""
    m = re.search(r"(\d\d):(\d\d):(\d\d(?:\.\d+)?)", stamp)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def service_lines(log, service):
    out = []
    for line in log.splitlines():
        head, sep, rest = line.partition("| ")
        if sep and head.strip().startswith(service + "-"):
            out.append(rest)
    return out


def cause_run(d, run):
    log = (d / "raw" / "reliability-compose.log").read_text(errors="replace")
    api = service_lines(log, "control-api")
    pg = service_lines(log, "postgres")
    start = next((json.loads(line)["time"] for line in api if '"control-api listening"' in line), None)
    errors = [line for line in api if "marked as broken" in line or "Failed to validate connection" in line]
    kill = re.match(r"(\S+)", errors[0]).group(1) if errors else None
    restarts = [line for line in pg if "starting PostgreSQL" in line]
    unknown = sum(1 for line in api if "UnknownHostException: postgres" in line)
    found, records = recompute(d, run)
    return {"label": run.get("label"), "verdict": run.get("verdict"), "fingerprint": run.get("fingerprint"),
            "start": start, "kill": kill, "pg_restart": restarts[2][:23] if len(restarts) >= 3 else None,
            "delta": round(seconds(kill) - seconds(start), 1) if start and kill else None,
            "unknown_host": unknown, "found": found, "records": records}


def check_cause(tables):
    rows = {r[0]: r for r in tables.get("Cause runs", [])}
    results = []
    for d, run, _ in published(HERE / "cause" / "runs"):
        rel = d.relative_to(HERE)
        r = cause_run(d, run)
        results.append(r)
        if r["delta"] is None or r["pg_restart"] is None:
            problem(f"{rel}: no control-api start, pool error after the kill or PostgreSQL restart in the compose log")
            continue
        if r["verdict"] == "failed":
            for reason in scenario5_timeout(d, run, r["found"], r["records"]):
                problem(f"{rel}: failed, but not at scenario 5's GET: {reason}")
        elif r["verdict"] != "passed" or r["found"]:
            problem(f"{rel}: verdict {r['verdict']} with recomputed problems {r['found'][:3]}")
        row = rows.get(r["label"])
        want = [r["verdict"], f"{r['delta']:.1f}", str(r["unknown_host"])]
        if row is None:
            problem(f"{rel}: missing from the README's cause table")
        elif [row[2], row[5], row[6]] != want:
            problem(f"{rel}: README cause row {row} differs from the recomputed verdict/seconds/UnknownHost {want}")
        print(f"cause {r['label']:20} {r['verdict']:7} start {r['start'][11:23]} kill {r['kill'][11:23]} "
              f"-> {r['delta']:5.1f} s  UnknownHostException lines {r['unknown_host']}")
    for label in rows:
        if label not in {r["label"] for r in results}:
            problem(f"README cause table lists {label}, which is not published under cause/runs")
    failed = [r["delta"] for r in results if r["verdict"] == "failed" and r["delta"] is not None]
    passed = [r["delta"] for r in results if r["verdict"] == "passed" and r["delta"] is not None]
    if not failed or not passed:
        problem("cause: need both failed and passed debugging runs")
    elif not max(passed) < min(failed):
        problem(f"cause: passed runs up to {max(passed)} s and failed runs from {min(failed)} s overlap")
    elif not (POSITIVE_TTL - 1 <= max(passed) and min(failed) <= POSITIVE_TTL + 1):
        problem(f"cause: the split ({max(passed)} s / {min(failed)} s) is not within 1 s of {POSITIVE_TTL} s")
    else:
        print(f"cause: every passed run's kill came <= {max(passed)} s after control-api started, every failed "
              f"run's >= {min(failed)} s ({len(passed)} passed, {len(failed)} failed)")
    for r in results:
        if r["label"].startswith("fx20-dbg-"):
            if (r["verdict"] == "failed") != (r["unknown_host"] > 0):
                problem(f"cause {r['label']}: verdict {r['verdict']} but {r['unknown_host']} UnknownHostException "
                        f"lines (DEBUG run: a failure needs them, a pass has none)")
    check_dumps()
    check_fix_runs(tables)
    check_proof_timing(tables)


def check_fix_runs(tables):
    """Debugging runs with the fix (tree d): all pass, at least one hit the trigger (a failed lookup logged)."""
    rows = {r[0]: r for r in tables.get("Fix runs", [])}
    seen, triggered = set(), 0
    for d, run, _ in published(HERE / "cause" / "fix-runs"):
        rel = d.relative_to(HERE)
        r = cause_run(d, run)
        seen.add(r["label"])
        log = (d / "raw" / "reliability-compose.log").read_text(errors="replace")
        api = service_lines(log, "control-api")
        ready = [line for line in service_lines(log, "postgres") if "ready to accept connections" in line]
        kill = seconds(r["kill"]) if r["kill"] else None
        first = next((line.split()[0] for line in api if "Established new connection" in line
                      and kill is not None and seconds(line.split()[0]) > kill), None)
        if len(ready) < 3 or first is None or r["delta"] is None:
            problem(f"{rel}: no PostgreSQL ready line after the restart, no new control-api connection or no kill")
            continue
        gap = round(seconds(first) - seconds(ready[2]), 2)
        if r["verdict"] != "passed" or r["found"]:
            problem(f"{rel}: with the fix the run did not pass ({r['verdict']}, {r['found'][:3]})")
        if r["unknown_host"] > 0:
            triggered += 1
        row = rows.get(r["label"])
        want = [r["verdict"], f"{r['delta']:.1f}", str(r["unknown_host"]), f"{gap:.2f}"]
        if row is None or [row[1], row[2], row[3], row[4]] != want:
            problem(f"{rel}: README fix-run row {row} differs from the recomputed {want}")
        print(f"fix   {r['label']:20} {r['verdict']:7} kill {r['delta']:5.1f} s after start, UnknownHostException "
              f"lines {r['unknown_host']}, first control-api connection {gap:.2f} s after PostgreSQL was ready")
    for label in rows:
        if label not in seen:
            problem(f"README fix-run table lists {label}, which is not published under cause/fix-runs")
    if not triggered:
        problem("cause/fix-runs: no run hit the trigger (no UnknownHostException logged), so none shows the fix")


def check_proof_timing(tables):
    """The README's proof-run timing table: seconds from control-api's start to the first pool error after the kill."""
    rows = {r[0]: r[1] for r in tables.get("Proof run timing", [])}
    seen = set()
    for d, run, _ in published(HERE / "lab-run"):
        if cell_of(run) != "lab-java":
            continue
        r = cause_run(d, run)
        seen.add(r["label"])
        if r["delta"] is None or rows.get(r["label"]) != f"{r['delta']:.1f}":
            problem(f"lab-run/{d.name}: README timing {rows.get(r['label'])} differs from the recomputed {r['delta']}")
    for label in rows:
        if label not in seen:
            problem(f"README timing table lists {label}, which is not a published all-Java proof run")


def check_dumps():
    w = HERE / "cause" / "watch" / "fx20-dbg-1"
    watch = (w / "watch.log").read_text()
    ready = re.search(r"(\d\d:\d\d:\d\d\.\d+) postgres ready", watch)
    if not ready:
        problem("cause/watch/fx20-dbg-1/watch.log: no 'postgres ready' line")
        return
    for n in (1, 2, 3):
        dump = jload(w / f"td{n}.json")["threadDump"]
        threads = [t for c in dump["threadContainers"] for t in c["threads"]]
        stacks = [" ".join(t.get("stack", [])) for t in threads]
        sleeping = [s for s in stacks if "HikariPool$PoolEntryCreator.call" in s and "UtilityElf.quietlySleep" in s]
        waiting = [s for s in stacks if "ConcurrentBag.borrow" in s
                   and ("PostgresStore.ping" in s or "PostgresStore.lambda$getCommand" in s)]
        creating = [s for s in stacks if "PoolEntryCreator" in s and "quietlySleep" not in s]
        at = dump["time"]
        if seconds(at) <= seconds(ready.group(1)):
            problem(f"td{n}.json taken at {at}, not after PostgreSQL was ready ({ready.group(1)})")
        if len(sleeping) != 1 or creating or not waiting:
            problem(f"td{n}.json: creator sleeping {len(sleeping)}, creator elsewhere {len(creating)}, "
                    f"requests waiting for a connection {len(waiting)}")
        else:
            print(f"cause dump td{n} at {at[11:23]} (PostgreSQL ready {ready.group(1)}): connection creator in "
                  f"Hikari's backoff sleep, {len(waiting)} request(s) waiting in ConcurrentBag.borrow")
    dns = (w / "dns-probe.txt").read_text().splitlines()
    if not dns or "rc=2" not in dns[0] or not any(" postgres rc=0" in line for line in dns[1:]):
        problem("cause/watch/fx20-dbg-1/dns-probe.txt: the name is not first withdrawn (rc=2) and then back")
    else:
        print(f"cause probe: the name is withdrawn (rc=2) and back ({len(dns)} DNS samples)")


# ------------------------------------------------------------------------------------------------------------- tests
def tsv(path):
    lines = path.read_text().splitlines()
    head = lines[0].split("\t")
    return [dict(zip(head, line.split("\t"))) for line in lines[1:] if line]


def check_it(tables):
    it = HERE / "it"
    rows = {r[0]: r[1:] for r in tables.get("Tests", [])}
    found = {}

    def gets(d, impl):
        return [r for r in tsv(d / "P3-20-PgRestartUnderLoadIT.tsv")
                if r["implementation"] == impl and r["event"] == "command_get"]

    for name, want_ok in (("positive", True), ("negative", False)):
        d = it / name
        summary = (d / "failsafe-summary.txt").read_text()
        impls = ("java", "go") if want_ok else ("java",)
        for impl in impls:
            g = gets(d, impl)
            if len(g) != 1:
                problem(f"it/{name}: {len(g)} {impl} command_get rows")
                continue
            ok = g[0]["outcome"] == "200" and int(g[0]["latency_ms"]) < 3000
            if ok != want_ok:
                problem(f"it/{name}: {impl} command_get {g[0]['outcome']} {g[0]['latency_ms']} ms")
            found[f"{name} {impl} command_get"] = f"{g[0]['outcome']} {g[0]['latency_ms']}"
        passed = "PgRestartUnderLoadIT" in summary and "FAILURE" not in summary
        if passed != want_ok:
            problem(f"it/{name}/failsafe-summary.txt: PgRestartUnderLoadIT {'failed' if passed is False else 'passed'}")
    for name, want_ok in (("store-positive", True), ("store-negative", False)):
        d = it / name
        r = tsv(d / "P3-20-PoolCreatorWakeIT.tsv")
        if len(r) != 1:
            problem(f"it/{name}: {len(r)} rows")
            continue
        r = r[0]
        gap, ping, limit = int(r["last_gap_ms"]), int(r["ping_ms"]), int(r["limit_ms"])
        if gap < 900:
            problem(f"it/{name}: the creator was not in a long backoff (last gap {gap} ms)")
        if (ping < limit) != want_ok or (not want_ok and ping < gap):
            problem(f"it/{name}: ping {ping} ms against limit {limit} ms, last gap {gap} ms")
        summary = (d / "summary.txt").read_text()
        passed = "PoolCreatorWakeIT" in summary and "FAILURE" not in summary
        if passed != want_ok:
            problem(f"it/{name}/summary.txt: PoolCreatorWakeIT {'failed' if not passed else 'passed'}")
        found[f"{name} ping"] = f"{ping} (last gap {gap}, limit {limit})"
    for name, want_ok in (("store-positive", True), ("store-waiters-negative", False)):
        d = it / name
        path = d / "P3-20-PoolCreatorWakeIT-waiters.tsv"
        if not path.is_file():
            problem(f"it/{name}: no {path.name}")
            continue
        lines = path.read_text().splitlines()
        head = lines[0].split("\t")
        r = [dict(zip(head, line.split("\t"))) for line in lines[1:] if line and not line.startswith("#")]
        meta = {}
        for line in lines:
            if line.startswith("# "):
                words = line[2:].split()
                meta.update(zip(words[0::2], words[1::2]))
        late = [x for x in r if x["arrived"] == "after_open"]
        if len(r) < 2 or len(late) != 1 or r[-1] is not late[0] or "peak_held" not in meta:
            problem(f"it/{name}: waiters TSV is not {len(r)} borrows ending with one after the gate opened")
            continue
        served = [int(x["served_ms_after_open"]) for x in r]
        limit = int(r[0]["limit_ms"])
        peak = int(meta["peak_held"])
        ok = all(v < limit for v in served) and peak == len(r)
        if ok != want_ok:
            problem(f"it/{name}: borrows served {served} ms after the gate opened, {peak} held at once, "
                    f"limit {limit} ms")
        summary = (d / "summary.txt").read_text()
        passed = "PoolCreatorWakeIT" in summary and "FAILURE" not in summary
        if passed != want_ok:
            problem(f"it/{name}/summary.txt: PoolCreatorWakeIT {'failed' if not passed else 'passed'}")
        if not want_ok and "everyWaitingBorrowGetsItsOwnDialWhenPostgresReturns" not in summary:
            problem(f"it/{name}/summary.txt: the multi-waiter test is not the one that failed")
        found[f"{name} waiters"] = f"{'/'.join(map(str, served))} (peak {peak}, limit {limit})"
    unit = it / "store-unit-negative"
    for d in sorted(p for p in unit.iterdir() if p.is_dir()) if unit.is_dir() else []:
        summary = (d / "summary.txt").read_text()
        if not (d / "mutation.patch").is_file():
            problem(f"it/store-unit-negative/{d.name}: no mutation.patch")
        failed = re.findall(r"PoolCreatorWakeTest\.(?!java:)(\w+):\d+", summary)
        if not failed:
            problem(f"it/store-unit-negative/{d.name}: no PoolCreatorWakeTest failure")
        found[f"unit {d.name}"] = ",".join(sorted(set(failed)))
    for key, value in found.items():
        if key not in rows:
            problem(f"README's Tests table lacks {key!r} ({value})")
        elif rows[key][0] != value:
            problem(f"README's Tests table says {key!r} = {rows[key][0]!r}, recomputed {value!r}")
        else:
            print(f"test {key}: {value}")
    for key in rows:
        if key not in found:
            problem(f"README's Tests table lists {key!r}, which is not recomputed")


def main(argv):
    text = readme()
    tables = readme_tables(text)
    fp, n = check_runs(text, tables)
    check_cause(tables)
    check_it(tables)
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
