#!/usr/bin/env python3
"""Recompute every verdict of the P3-7 mixed-gateway runs from the raw files in this directory.

Run from the repository root: python3 -B docs/evidence/<this directory>/check.py

Layout: lab-run/<label>/ and lab-failover/<label>/ for every counted attempt, superseded/<runner>/<label>/ for
attempts made before a code change; each is a `java/scripts/lab-run publish` copy.

Cells (lab-run) and runs (lab-failover), with the image set of each service:

  cell / run            gateway-a  gateway-b  control-api, dispatcher, device-sim
  a-go                  go         java       java    (lab-run --image-set java --service gateway-a=go)
  a-java                java       go         java    (lab-run --image-set java --service gateway-b=go)
  fo-go-java-restjava   go         java       java
  fo-java-go-restjava   java       go         java
  fo-go-java-restgo     go         java       go
  fo-java-go-restgo     java       go         go

For every counted attempt, from the raw files only:
  images      the attempt was made with --build; every (image, set) pair the selection needs was rebuilt (exit 0, an
              id, a build log) and the rebuilt id is the run's id; each service's image name is the one of its set
              (fleetrelay-lab-* for Go, fleetrelay-java-* for Java); the two gateways run different images;
  provenance  the mismatches recomputed with labkit.provenance_mismatches equal the recorded ones and are empty,
              and every application container (control-api, gateway-a, gateway-b, dispatcher, device-1..4, and
              device-crash when it exists) is in the container list on the image and id of its service;
  lab-run     the eight scenario statuses of raw/reliability.json (all passed, each once), the seven-table
              before/after equality of logical_backup_restore, the runtime image ids of
              container_deployment_and_idempotency, and lab-run's evaluate() over the same files; the killed and
              surviving gateways (`from`/`to`) of gateway_sigkill_accepted_command_recovery;
  failover    the pass rule of P3-1, applied here to submissions.json (with the command rows and command_attempts
              rows the runner merged into it), sessions-after.json, sessions-at-kill.json, journals-before.json and
              journals-after.json: every one of the N submissions 2xx with a command id, every accepted command
              SUCCEEDED, both crossing counts recomputed (kind 1 tied to the killed gateway) with a sum of at least
              1, every device's newest session on the surviving gateway and started after the kill, no session on
              the killed gateway started after the kill, every command id in its device's journal `executed` map,
              the new `executed` keys only this run's commands, and each device's simulated_effects increase equal
              to its number of distinct newly executed commands; the default pace (250 ms, 20 accepted before the
              kill, 20 submissions after the last move); the killed gateway is the one that held lab-device-1's
              session at the kill. lab-failover's own decide() over the input rebuilt from the same files must
              agree (same problems found or not, same crossing counts), and so must the counts in run.json;
  direction   an attempt counts for its cell or run only when the killed gateway is gateway-a and the surviving one
              gateway-b; an attempt that otherwise passed but killed gateway-b is wrong-direction (kept and counted,
              neither a pass nor a failure that needs a cause, at most three per cell or run);
  ledger      the attempt's ledger lines (start, and end with the run's exit code) carry its start time and
              fingerprint;
  failures    a failed attempt's cause must be `host interference: <file>:<line> <signature>` in the README and
              java/scripts/lab_signatures.py must confirm that line of the failure record (any other failure is a
              service or harness defect: escalated, and the attempts superseded after the fix); an interrupted
              attempt is decided by lab_signatures.is_interrupted.
Then it compares the README with the attempts: the attempt table (runner, label, start, run.json verdict, derived
verdict, cause), the image table, the lab table (from, to, scenarios passed, tables equal), the failover table (N,
killed, kill time, surviving, kind 1, kind 2), the device-move table (session at the kill, first session on the
surviving gateway, seconds after the kill), the table of commands with more than one attempt and their target
gateways, the superseded table, the full fingerprint and git SHA, and the load averages of each attempt's
host-state.txt. It requires every row of the failover, device-move and multi-attempt tables to appear verbatim in
docs/java-port/phase3/P3-7.md, and so must the blocks it renders from the raw files (doc_blocks(), each between
<!-- NAME-start --> and <!-- NAME-end -->):
  attempts     the tree and the outcome of every counted and superseded attempt;
  results      the lab-cell and failover result tables of the latest counted attempts, with the sentences around them
               (submissions accepted and their status, the most attempts of one command);
  routing      where the commands accepted before the kill and after the last move were routed, the first targets of
               the commands accepted during the move, the gap between the two attempts of a command, the kind-1
               commands with their routing times;
  differences  the table of Go and Java gateway behaviour, whose observed column compares the latest failover
               attempts with the all-Go reference attempt of P3-1
               (docs/evidence/2026-12-02-phase3-harness/lab-failover/p3-1-failover-go-3), recomputed the same way.
A failover attempt that
reached the runner's decision must keep decision-input.json, which is compared with the separate raw files. Rules
of "Common to phase 3": the latest counted attempt of every cell and run passes; every other one passed, is
wrong-direction, was interrupted, or is host interference; at most three interrupted or host-interference attempts
per cell or run; every counted attempt carries the same fingerprint. Exit 0 when everything holds, 1 otherwise.
"""
import importlib.machinery
import importlib.util
import json
import pathlib
import re
import sys
import textwrap
import uuid

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SCRIPTS = ROOT / "java" / "scripts"
DOC = ROOT / "docs" / "java-port" / "phase3" / "P3-7.md"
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

PREFIX = "p3-7-"
GO, JAVA = "go", "java"
CELLS = {  # lab-run cells: (selection, image_set, overrides)
    "a-go": ({"control-api": JAVA, "gateway-a": GO, "gateway-b": JAVA, "dispatcher": JAVA, "device-sim": JAVA},
             JAVA, ["gateway-a=go"]),
    "a-java": ({"control-api": JAVA, "gateway-a": JAVA, "gateway-b": GO, "dispatcher": JAVA, "device-sim": JAVA},
               JAVA, ["gateway-b=go"]),
}
RUNS = {}  # lab-failover runs: selection
for a, b in ((GO, JAVA), (JAVA, GO)):
    for rest in (JAVA, GO):
        RUNS[f"fo-{a}-{b}-rest{rest}"] = {"control-api": rest, "gateway-a": a, "gateway-b": b, "dispatcher": rest,
                                          "device-sim": rest}
RUNNER_OF = {**{c: "lab-run" for c in CELLS}, **{r: "lab-failover" for r in RUNS}}
LABEL = re.compile(r"^" + re.escape(PREFIX) + r"(" + "|".join(map(re.escape, RUNNER_OF)) + r")-(\d+)$")
IMAGE_PREFIX = {GO: "fleetrelay-lab-", JAVA: "fleetrelay-java-"}
DEVICES = [f"lab-device-{n}" for n in range(1, 5)]
REQUIRED_CONTAINERS = ["control-api", "gateway-a", "gateway-b", "dispatcher"] + [f"device-{n}" for n in range(1, 5)]
SIGKILL = "gateway_sigkill_accepted_command_recovery"
PACE = {"interval_ms": 250, "move_timeout_s": 60, "terminal_timeout_s": 180}
BEFORE_KILL, AFTER_MOVE = 20, 20
DOC_TABLES = ("Failover runs", "Device moves", "Commands with more than one attempt")  # copied verbatim into P3-7.md
REFERENCE = ROOT / "docs" / "evidence" / "2026-12-02-phase3-harness" / "lab-failover" / "p3-1-failover-go-3"
IMPL = {GO: "Go", JAVA: "Java"}
NUMBER_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine"}
problems = []


def problem(text):
    problems.append(text)


def jload(path):
    return json.loads(pathlib.Path(path).read_text())


def canonical(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        return str(value)


def ids_of(run):
    return {v["name"]: v["id"] for v in (run.get("images") or {}).values()}


def container_service(service):
    """Lab service of a compose service (device-1..4 and device-crash run the device-sim image)."""
    return "device-sim" if service.startswith("device-") else service


# --- images and provenance ---------------------------------------------------------------------------------------

def check_images(rel, run, selection):
    """Problems with --build, the rebuilt images, the image names of the sets and provenance."""
    found = []
    if not run.get("build"):
        found.append("made without --build")
    if run.get("services") != selection:
        found.append(f"services {run.get('services')} are not the table's {selection}")
    expected = lab_run.selected_images(selection)
    names = {s: ((run.get("images") or {}).get(s) or {}).get("name") for s in expected}
    if names != expected or set(run.get("images") or {}) != set(expected):
        found.append(f"images {names} are not the table's {expected}")
    for service, image_set in selection.items():
        if not (names.get(service) or "").startswith(IMAGE_PREFIX[image_set]):
            found.append(f"{service} image {names.get(service)} is not a {IMAGE_PREFIX[image_set]}* image")
    ids = ids_of(run)
    gateway_ids = [((run.get("images") or {}).get(g) or {}).get("id") for g in ("gateway-a", "gateway-b")]
    if gateway_ids[0] is None or gateway_ids[0] == gateway_ids[1]:
        found.append(f"gateway-a and gateway-b do not run two different images ({gateway_ids})")
    builds = {b.get("image"): b for b in run.get("image_builds") or []}
    if set(builds) != set(expected.values()):
        found.append(f"rebuilt images {sorted(builds)} differ from the selection's {sorted(set(expected.values()))}")
    for image, b in sorted(builds.items()):
        if b.get("exit_code") != 0 or not b.get("id"):
            found.append(f"build of {image} exit {b.get('exit_code')} id {b.get('id')}")
        if b.get("id") != ids.get(image):
            found.append(f"build id of {image} {b.get('id')} differs from the run's {ids.get(image)}")
    prov = run.get("provenance") or {}
    mismatches = labkit.provenance_mismatches(ids, prov.get("tags_at_start"), prov.get("tags_before_cleanup"),
                                              prov.get("containers"))
    if mismatches != (prov.get("mismatches") or []):
        problem(f"{rel}: recorded provenance mismatches differ from the recomputed ones")
    for m in mismatches:
        found.append("provenance: " + json.dumps(m, sort_keys=True))
    containers = {}
    for c in prov.get("containers") or []:
        containers.setdefault(c.get("service"), []).append(c)
    for service in REQUIRED_CONTAINERS:
        if service not in containers:
            found.append(f"no container of {service} in the provenance record")
    for service, rows in sorted(containers.items()):
        lab_service = container_service(service or "")
        if lab_service not in expected:
            continue
        want = (run.get("images") or {}).get(lab_service) or {}
        for c in rows:
            if c.get("image") != want.get("name") or c.get("id") != want.get("id"):
                found.append(f"container {c.get('container')} ({service}) ran {c.get('image')} {c.get('id')}, "
                             f"the table's set is {want.get('name')} {want.get('id')}")
    return found, mismatches


def check_build_logs(rel, d, run):
    for b in run.get("image_builds") or []:
        if not b.get("log") or not (d / b["log"]).is_file():
            problem(f"{rel}: build log of {b.get('image')} missing")


# --- lab-run -----------------------------------------------------------------------------------------------------

def lab_facts(d):
    path = d / "raw" / "reliability.json"
    records = jload(path) if path.is_file() else None
    if not isinstance(records, list):
        return None, {}
    statuses = {r.get("scenario"): r.get("status") for r in records}
    backup = next((r for r in records if r.get("scenario") == "logical_backup_restore"), {}) or {}
    before, after = backup.get("before"), backup.get("after")
    tables_equal = (isinstance(before, dict) and isinstance(after, dict) and sorted(before) == sorted(lab_run.TABLES)
                    and before == after)
    kill = next((r for r in records if r.get("scenario") == SIGKILL), {}) or {}
    return records, {"scenarios_passed": sum(1 for r in records if r.get("status") == "passed"),
                     "scenarios": len(records), "statuses": statuses, "tables_equal": bool(tables_equal),
                     "from": kill.get("from"), "to": kill.get("to"), "recovery_seconds": kill.get("recovery_seconds")}


def recompute_lab(rel, d, run, cell):
    selection, image_set, overrides = CELLS[cell]
    found, mismatches = check_images(rel, run, selection)
    if run.get("image_set") != image_set or sorted(run.get("overrides") or []) != overrides:
        found.append(f"lab-run selection --image-set {run.get('image_set')} --service {run.get('overrides')} is not "
                     f"--image-set {image_set} --service {overrides}")
    records, facts = lab_facts(d)
    if records is None:
        return found + ["raw/reliability.json is missing or not a list"], facts, False
    if sorted(facts["statuses"]) != sorted(lab_run.SCENARIOS) or len(records) != len(lab_run.SCENARIOS):
        found.append(f"scenarios {sorted(r.get('scenario') for r in records)} are not the eight of the lab")
    for name, status in sorted(facts["statuses"].items()):
        if status != "passed":
            found.append(f"scenario {name} status {status!r}")
    if not facts["tables_equal"]:
        found.append("logical_backup_restore: the seven tables differ before and after")
    images = {service: v["name"] for service, v in (run.get("images") or {}).items()}
    evaluated = lab_run.evaluate(run.get("lab_exit"), records, images, ids_of(run), mismatches)
    found += [p for p in evaluated if p not in found]
    recorded = {s.get("name"): s.get("status") for s in run.get("scenarios") or []} if isinstance(
        run.get("scenarios"), list) else None
    if recorded is not None and recorded != facts["statuses"]:
        problem(f"{rel}: run.json scenario statuses differ from raw/reliability.json")
    wrong = facts["from"] == "gateway-b" and facts["to"] == "gateway-a"
    if not wrong and (facts["from"], facts["to"]) != ("gateway-a", "gateway-b"):
        found.append(f"{SIGKILL} recorded from {facts['from']!r} to {facts['to']!r}")
    return found, facts, wrong


# --- lab-failover ------------------------------------------------------------------------------------------------

def sessions_of(sessions, device):
    return [s for s in sessions if s.get("device_id") == device]


def session_at(sessions, t):
    started = [s for s in sessions if s["started_epoch"] <= t]
    return max(started, key=lambda s: (s["started_epoch"], s["session_generation"])) if started else None


def first_on(sessions, gateway, after):
    later = sorted((s for s in sessions if s["gateway_id"] == gateway and s["started_epoch"] > after),
                   key=lambda s: s["started_epoch"])
    return later[0] if later else None


def executed(journal):
    return {canonical(k): v for k, v in ((journal or {}).get("executed") or {}).items()}


def failover_facts(d, run):
    subs = jload(d / "submissions.json")
    sessions = jload(d / "sessions-after.json")
    at_kill = jload(d / "sessions-at-kill.json") if (d / "sessions-at-kill.json").is_file() else {}
    before = jload(d / "journals-before.json")
    after = jload(d / "journals-after.json")
    return subs, sessions, at_kill, before, after


def recompute_failover(rel, d, run, name):
    """(problems, facts, wrong_direction) by the pass rule of P3-1, applied here to the raw files."""
    found, mismatches = check_images(rel, run, RUNS[name])
    for key, value in PACE.items():
        if run.get(key) != value:
            found.append(f"{key} {run.get(key)} is not the default {value}")
    kill = run.get("kill")
    if not kill:
        return found + ["no gateway was killed"], {}, False
    try:
        subs, sessions, at_kill, before, after = failover_facts(d, run)
    except (OSError, ValueError) as exc:
        return found + [f"raw file missing or unreadable: {exc}"], {}, False
    killed, surviving, kill_t = kill.get("gateway"), kill.get("surviving"), kill.get("epoch")
    if {killed, surviving} != {"gateway-a", "gateway-b"}:
        found.append(f"killed {killed!r}, surviving {surviving!r}")
        return found, {}, False
    if (at_kill.get("lab-device-1") or {}).get("gateway_id") != killed:
        found.append(f"killed {killed}, but lab-device-1's session at the kill was on "
                     f"{(at_kill.get('lab-device-1') or {}).get('gateway_id')}")
    # submissions and command rows
    if len(subs) != run.get("n"):
        found.append(f"N={run.get('n')} but submissions.json holds {len(subs)}")
    accepted = []
    for sub in subs:
        status = sub.get("status")
        if not (isinstance(status, int) and 200 <= status < 300 and sub.get("accepted") and sub.get("command_id")):
            found.append(f"submission {sub.get('seq')} to {sub.get('device')} not accepted: status {status} "
                         f"{sub.get('error') or ''}".strip())
        elif sub.get("device") not in DEVICES:
            found.append(f"submission {sub.get('seq')} to unknown device {sub.get('device')}")
        else:
            accepted.append(sub)
    ids = [canonical(s["command_id"]) for s in accepted]
    if len(set(ids)) != len(ids):
        found.append("a command id was returned for two submissions")
    for sub in accepted:
        if sub.get("terminal_status") != "SUCCEEDED":
            found.append(f"command {sub['command_id']} is {sub.get('terminal_status')}")
    before_kill = sum(1 for s in accepted if s["accept_epoch"] < kill_t)
    if before_kill != BEFORE_KILL:
        found.append(f"{before_kill} submissions accepted before the kill, not {BEFORE_KILL}")
    moved_epoch = (run.get("move") or {}).get("moved_epoch")
    if (run.get("move") or {}).get("timed_out") or moved_epoch is None:
        found.append("move phase timed out: a device did not reach the surviving gateway")
    else:
        after_move = sum(1 for s in subs if s["submit_epoch"] > moved_epoch)
        if after_move != AFTER_MOVE:
            found.append(f"{after_move} submissions after the last move, not {AFTER_MOVE}")
    # sessions: the kill took effect, every device moved
    for s in sessions:
        if s.get("gateway_id") == killed and s["started_epoch"] > kill_t:
            found.append(f"{s['device_id']} started session {s['session_generation']} on the killed {killed} "
                         "after the kill")
    moves = {}
    for device in DEVICES:
        own = sessions_of(sessions, device)
        newest = max(own, key=lambda s: s["session_generation"]) if own else None
        latest = max(own, key=lambda s: (s["started_epoch"], s["session_generation"])) if own else None
        if newest is None or newest["gateway_id"] != surviving or newest["started_epoch"] <= kill_t:
            found.append(f"{device} newest session is {newest and (newest['gateway_id'], newest['session_generation'])}, "
                         f"not a session on {surviving} started after the kill")
        elif newest is not latest:
            found.append(f"{device}: the highest session generation is not the latest-started session")
        was = at_kill.get(device) or {}
        first = first_on(own, surviving, kill_t)
        moves[device] = {"at_kill": was.get("gateway_id"), "at_kill_generation": was.get("session_generation"),
                         "first_on_surviving": first and first["started_at"],
                         "first_generation": first and first["session_generation"],
                         "seconds_after_kill": first and f"{first['started_epoch'] - kill_t:.3f}"}
        if was.get("gateway_id") == killed and first is None:
            found.append(f"{device} was on {killed} at the kill and has no later session on {surviving}")
    # crossings, kind 1 tied to the killed gateway
    kind1, kind2, multi = [], [], {}
    for sub in accepted:
        cid = canonical(sub["command_id"])
        own = sessions_of(sessions, sub["device"])
        first = first_on(own, surviving, kill_t)
        attempts = sorted(sub.get("attempts") or [], key=lambda a: a["attempt"])
        targets = [a.get("target_gateway_id") for a in attempts]
        if [a["attempt"] for a in attempts] != list(range(1, len(attempts) + 1)):
            found.append(f"command {cid}: attempt numbers {[a['attempt'] for a in attempts]}")
        if any(canonical(a.get("command_id")) != cid for a in attempts):
            found.append(f"command {cid}: an attempt row of another command")
        if not targets:
            found.append(f"command {cid} has no attempt")
        if len(targets) > 1:
            multi[cid] = {"device": sub["device"], "targets": targets}
        if sub["accept_epoch"] < kill_t:
            current = session_at(own, sub["accept_epoch"])
            if current is None or current["gateway_id"] != killed:
                continue
            killed_then_surviving = any(t == killed and surviving in targets[i + 1:] for i, t in enumerate(targets))
            finished_late = first is not None and (sub.get("updated_epoch") or 0) > first["started_epoch"]
            if killed_then_surviving or finished_late:
                kind1.append(cid)
        elif (at_kill.get(sub["device"]) or {}).get("gateway_id") == killed:
            if first is None or sub["accept_epoch"] < first["started_epoch"]:
                kind2.append(cid)
    if not kind1 and not kind2:
        found.append("no command crossed the failover")
    # exactly-once from the journals
    for device in DEVICES:
        mine = {canonical(s["command_id"]) for s in accepted if s["device"] == device}
        was, now = executed(before.get(device)), executed(after.get(device))
        for cid in sorted(mine - set(now)):
            found.append(f"command {cid} is not in the executed map of {device}")
        new = set(now) - set(was)
        for cid in sorted(new - mine):
            found.append(f"{device} executed {cid}, which is not one of this run's commands for it")
        for cid, entry in was.items():
            if now.get(cid) != entry:
                found.append(f"{device}: the executed entry of {cid} changed during the run")
        sequences = [v.get("sequence") for v in now.values()]
        if len(set(sequences)) != len(sequences):
            found.append(f"{device}: two executed entries share a device sequence")
        increase = ((after.get(device) or {}).get("simulated_effects", 0)
                    - (before.get(device) or {}).get("simulated_effects", 0))
        if increase != len(mine & new):
            found.append(f"{device} simulated_effects grew by {increase} for {len(mine & new)} distinct executed "
                         "commands")
    # lab-failover's own decision over the same files, and the counts in run.json
    data = failover.rebuild(run, subs, sessions, at_kill, before, after)
    decision = failover.decide(data)
    # decide() checks a subset of the rules above: it must not find a problem this check misses
    if decision["problems"] and not found:
        problem(f"{rel}: lab-failover's decide() finds {decision['problems'][:3]} but this check finds nothing")
    if (decision["kind1"], decision["kind2"]) != (len(kind1), len(kind2)) or \
            set(decision["kind1_ids"]) != set(kind1) or set(decision["kind2_ids"]) != set(kind2):
        problem(f"{rel}: crossing counts {len(kind1)}/{len(kind2)} differ from decide()'s "
                f"{decision['kind1']}/{decision['kind2']}")
    recorded = run.get("decision") or {}
    if (recorded.get("kind1"), recorded.get("kind2")) != (len(kind1), len(kind2)):
        problem(f"{rel}: run.json crossing counts {recorded.get('kind1')}/{recorded.get('kind2')} differ from the "
                f"recomputed {len(kind1)}/{len(kind2)}")
    per_command = {canonical(s["command_id"]): [a.get("target_gateway_id") for a in
                                                sorted(s.get("attempts") or [], key=lambda a: a["attempt"])]
                   for s in accepted}
    if run.get("attempts_per_command") is not None and \
            {canonical(k): v for k, v in run["attempts_per_command"].items()} != per_command:
        problem(f"{rel}: run.json attempts_per_command differs from submissions.json")
    facts = {"n": len(subs), "killed": killed, "surviving": surviving, "kill_at": kill.get("at"),
             "kind1": len(kind1), "kind2": len(kind2), "moves": moves, "multi": multi,
             "kind1_ids": sorted(kind1), "kind2_ids": sorted(kind2)}
    wrong = killed == "gateway-b"
    return found, facts, wrong


def check_decision_input(rel, d, run):
    """decision-input.json (the runner's own input) agrees with the separate raw files."""
    path = d / "decision-input.json"
    if not path.is_file():
        if run.get("decision") is not None or run.get("verdict") == "passed":
            problem(f"{rel}: decision-input.json missing, although the runner reached its decision")
        return
    di = jload(path)
    subs = jload(d / "submissions.json")
    for sub in subs:
        if not sub.get("accepted"):
            continue
        cid = canonical(sub["command_id"])
        row = (di.get("commands") or {}).get(cid) or {}
        if row.get("status") != sub.get("terminal_status") or row.get("updated_epoch") != sub.get("updated_epoch"):
            problem(f"{rel}: decision-input.json command row of {cid} differs from submissions.json")
        rows = [a.get("target_gateway_id") for a in (di.get("attempts") or {}).get(cid) or []]
        if rows != [a.get("target_gateway_id") for a in sub.get("attempts") or []]:
            problem(f"{rel}: decision-input.json attempts of {cid} differ from submissions.json")
    if di.get("kill") != run.get("kill"):
        problem(f"{rel}: decision-input.json kill differs from run.json")


# --- README and the attempt rules --------------------------------------------------------------------------------

def check_ledger(rel, run, lines):
    starts = [l for l in lines if l.get("event") == "start"]
    ends = [l for l in lines if l.get("event") == "end"]
    if len(starts) != 1 or starts[0].get("start") != run.get("start") or starts[0].get("fingerprint") != run.get(
            "fingerprint"):
        problem(f"{rel}: ledger.jsonl start line does not match the run")
    if run.get("verdict") != "incomplete":
        if len(ends) != 1 or ends[0].get("exit_code") != run.get("exit_code") or ends[0].get("start") != run.get(
                "start"):
            problem(f"{rel}: ledger.jsonl end line missing or not matching the run")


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


def table_lines(name):
    """The raw lines of a README table (header and separator excluded)."""
    text = (HERE / "README.md").read_text()
    lines, current = [], None
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.*)$", line)
        if heading:
            current = heading.group(1).strip()
            continue
        if current == name and line.startswith("|"):
            lines.append(line.strip())
    return lines[2:]


def fmt(value):
    return "" if value is None else str(value)


def published():
    markers = {"ledger.jsonl", *labkit.RUN_FILES}
    for d in sorted(p for p in HERE.rglob("*") if p.is_dir() and not p.is_symlink()):
        names = {c.name for c in d.iterdir()}
        if not names & markers:
            continue
        run = next((jload(d / n) for n in labkit.RUN_FILES if n in names), None)
        yield d, run, sigs.read_ledger_copy(d), d.relative_to(HERE).parts[0] == "superseded"


def compare(rows, expected, what):
    """rows/expected: {key: tuple}; reports missing, extra and differing rows."""
    for key, value in expected.items():
        if key not in rows:
            problem(f"README {what} table lacks the row {key}")
        elif rows[key] != value:
            problem(f"README {what} row {key} is {rows[key]}, the raw files give {value}")
    for key in rows:
        if key not in expected:
            problem(f"README {what} row {key} matches no counted attempt")


def derive(text, attempt_rows, superseded_rows):
    """Recompute every published attempt. Returns the expected README rows and the counted attempts per cell."""
    out = {"seen": set(), "seen_superseded": set(), "images": {}, "lab": {}, "failover": {}, "moves": {},
           "multi": {}, "fingerprints": set(), "by_cell": {}, "attempts": [], "superseded": []}
    for d, run, lines, superseded in published():
        rel = d.relative_to(HERE)
        if run is None:
            problem(f"{rel}: no run.json")
            continue
        key = (run.get("runner"), run.get("label"), run.get("start"))
        if superseded:
            out["seen_superseded"].add(key)
            out["superseded"].append(run)
            if key not in superseded_rows:
                problem(f"{rel}: superseded attempt missing from the README's superseded table")
            elif superseded_rows[key][3] != run.get("verdict"):
                problem(f"{rel}: README superseded verdict {superseded_rows[key][3]} differs from run.json")
            continue
        out["seen"].add(key)
        label = run.get("label") or ""
        match = LABEL.match(label)
        if not match:
            problem(f"{rel}: label {label!r} is not {PREFIX}<cell or run>-<n>")
            continue
        cell, number = match.group(1), int(match.group(2))
        runner = RUNNER_OF[cell]
        if run.get("runner") != runner:
            problem(f"{rel}: runner {run.get('runner')} but label {label} is a {runner} attempt")
        if rel.parts[0] != runner or rel.name != label or len(rel.parts) != 2:
            problem(f"{rel}: published outside {runner}/{label}")
        out["fingerprints"].add(run.get("fingerprint"))
        for field in ("fingerprint", "git_sha"):
            if not run.get(field) or run[field] not in text:
                problem(f"{rel}: the README does not state the {field} {run.get(field)}")
        check_ledger(rel, run, lines)
        check_build_logs(rel, d, run)
        check_load(rel, d, text)
        for service, value in sorted((run.get("images") or {}).items()):
            out["images"][(label, service)] = (fmt(value.get("name")), fmt(value.get("id")))
        interrupted = sigs.is_interrupted(run, lines)
        wrong, facts = False, {}
        if interrupted:
            found = []
        elif runner == "lab-run":
            try:
                found, facts, wrong = recompute_lab(rel, d, run, cell)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                found = [f"raw files unreadable: {type(exc).__name__}: {exc}"]
            if facts:
                out["lab"][label] = (fmt(facts["from"]), fmt(facts["to"]),
                                     f"{facts['scenarios_passed']}/{len(lab_run.SCENARIOS)}",
                                     "yes" if facts["tables_equal"] else "no")
        else:
            try:
                check_decision_input(rel, d, run)
                found, facts, wrong = recompute_failover(rel, d, run, cell)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                found = [f"raw files unreadable: {type(exc).__name__}: {exc}"]
            if facts:
                out["failover"][label] = (fmt(facts["n"]), facts["killed"], fmt(facts["kill_at"]), facts["surviving"],
                                          fmt(facts["kind1"]), fmt(facts["kind2"]))
                for device, m in facts["moves"].items():
                    out["moves"][(label, device)] = (
                        fmt(m["at_kill"]) + (f" (gen {m['at_kill_generation']})" if m["at_kill"] else ""),
                        fmt(m["first_on_surviving"]) + (f" (gen {m['first_generation']})"
                                                        if m["first_on_surviving"] else ""),
                        fmt(m["seconds_after_kill"]))
                for cid, m in facts["multi"].items():
                    out["multi"][(label, cid)] = (m["device"], ", ".join(m["targets"]))
        recorded = run.get("verdict")
        if interrupted:
            outcome = "interrupted"
        elif recorded == "passed":
            residual = (run.get("cleanup") or {}).get("residual")
            if found or residual or run.get("failure") or run.get("exit_code") != 0:
                problem(f"{rel}: recorded pass, but recomputed problems {found[:5]} residual {residual}")
                outcome = "failed"
            else:
                outcome = "wrong-direction" if wrong else "passed"
        else:
            outcome = "failed"
            if not found and not run.get("failure"):
                problem(f"{rel}: recorded {recorded} without a failure record or a recomputed problem")
        row = attempt_rows.get(key)
        cause = row[5] if row else ""
        if outcome == "failed":
            m = re.match(r"host interference: (\S+):(\d+) (\S+)$", cause or "")
            if not m:
                problem(f"{rel}: failed attempt without a host-interference cause in the README ({cause!r}); any other "
                        "failure is a service or harness defect, escalated, and the attempts superseded after the fix")
            elif not sigs.line_has_signature(d, m.group(1), int(m.group(2)), m.group(3)):
                problem(f"{rel}: README cause {cause!r} is not a signature line of the failure record")
            else:
                outcome = "host interference"
        elif row is not None and cause:
            problem(f"{rel}: README gives the cause {cause!r} for a {outcome} attempt")
        if row is None:
            problem(f"{rel}: attempt missing from the README's attempt table")
        elif (row[3], row[4]) != (recorded, outcome):
            problem(f"{rel}: README verdicts {row[3]}/{row[4]} differ from run.json {recorded} / derived {outcome}")
        out["by_cell"].setdefault(cell, []).append((run.get("start"), number, outcome, rel))
        out["attempts"].append({"run": run, "outcome": outcome, "found": found, "dir": d, "rel": rel, "cell": cell,
                                "facts": facts})
        shown = {k: v for k, v in facts.items() if k not in ("moves", "multi", "statuses", "kind1_ids", "kind2_ids")}
        print(f"{label:30} {outcome:17} {json.dumps(shown, sort_keys=True)}")
    return out


def check_load(rel, d, readme_text):
    """The README states the load averages of the attempt's host-state.txt."""
    path = d / "host-state.txt"
    m = re.search(r"load average: ([\d.]+), ([\d.]+), ([\d.]+)", path.read_text()) if path.is_file() else None
    if not m:
        problem(f"{rel}: host-state.txt has no load average")
        return
    want = f"{m.group(1)} {m.group(2)} {m.group(3)} before {d.name}"
    if want not in " ".join(readme_text.split()):
        problem(f"{rel}: the README does not state the load averages {want!r}")


# --- package-doc blocks ------------------------------------------------------------------------------------------

def tries(sub):
    return sorted(sub.get("attempts") or [], key=lambda a: a["attempt"])


def run_details(d, run, kind1_ids=(), kind2_ids=()):
    """The routing, session and timing facts of one failover attempt that the package doc states, from the raw files."""
    subs, sessions, at_kill, _before, _after = failover_facts(d, run)
    kill = run.get("kill") or {}
    killed, surviving, kill_t = kill["gateway"], kill["surviving"], kill["epoch"]
    accepted = [s for s in subs if s.get("accepted") and s.get("command_id")]
    by_id = {canonical(s["command_id"]): s for s in accepted}
    first = {device: first_on(sessions_of(sessions, device), surviving, kill_t) for device in DEVICES}
    last_move = max(f["started_epoch"] for f in first.values()) if all(first.values()) else None
    pre = [s for s in accepted if s["accept_epoch"] < kill_t]
    post = [s for s in accepted if last_move is not None and s["accept_epoch"] > last_move]
    multi = [tries(s) for s in accepted if len(tries(s)) > 1]
    early, single = [], []  # kind-2 commands first routed before their device's new session; kind-2 single attempts
    for cid in kind2_ids:
        sub = by_id[cid]
        attempts, new = tries(sub), first.get(sub["device"])
        if attempts and (new is None or attempts[0]["routed_epoch"] < new["started_epoch"]):
            early.append(attempts)
        if len(attempts) == 1:
            single.append((attempts[0], new))
    return {
        "label": run.get("label"), "killed": killed, "surviving": surviving, "kill_t": kill_t,
        "n": len(subs), "accepted": len(accepted), "statuses": sorted({s.get("status") for s in subs}, key=str),
        "pre": len(pre), "pre_first": sorted({tries(s)[0].get("target_gateway_id") for s in pre if tries(s)}, key=str),
        "post": len(post),
        "post_ok": last_move is not None and all(
            len(tries(s)) == 1 and tries(s)[0].get("target_gateway_id") == surviving
            and tries(s)[0].get("target_session_generation") == first[s["device"]]["session_generation"]
            for s in post),
        "post_generations": sorted({tries(s)[0].get("target_session_generation") for s in post if tries(s)}, key=str),
        "multi_targets": sorted({tuple(a.get("target_gateway_id") for a in t) for t in multi}, key=str),
        "gaps": [t[1]["routed_epoch"] - t[0]["routed_epoch"] for t in multi],
        "most_attempts": max((len(tries(s)) for s in accepted), default=0),
        "early": len(early), "early_first": sorted({t[0].get("target_gateway_id") for t in early}, key=str),
        "single": len(single),
        "single_ok": all(new is not None and a["routed_epoch"] >= new["started_epoch"]
                         and a.get("target_gateway_id") == surviving for a, new in single),
        "kind1": [{"id": cid, "device": by_id[cid]["device"], "tries": tries(by_id[cid])} for cid in kind1_ids],
        "at_kill": sorted({((at_kill.get(dev) or {}).get("gateway_id"), (at_kill.get(dev) or {}).get("session_generation"))
                           for dev in DEVICES}, key=str),
        "first_new": sorted({(f["gateway_id"], f["session_generation"]) if f else (None, None) for f in first.values()},
                            key=str),
        "killed_open": all(s.get("ended_epoch") is None for s in sessions if s.get("gateway_id") == killed),
        "moved_all": all(first.values()),
        "move_seconds": [f["started_epoch"] - kill_t for f in first.values() if f],
    }


def wrap(text):
    return textwrap.fill(text, width=118, break_long_words=False, break_on_hyphens=False)


def words(n):
    return NUMBER_WORDS.get(n, str(n))


def series(items):
    items = [str(i) for i in items]
    if not items:
        return "none"
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def span(values):
    if not values:
        return "none"
    low, high = f"{min(values):.2f}", f"{max(values):.2f}"
    return f"{low} s" if low == high else f"{low} to {high} s"


def gateway_impl(selection, gateway):
    return f"{gateway} ({IMPL[selection[gateway]]})" if gateway in selection else fmt(gateway)


def latest(out, cell):
    rows = sorted(out["by_cell"].get(cell, []))
    if not rows:
        return None
    return next((a for a in out["attempts"] if a["rel"] == rows[-1][3]), None)


def render_attempts(out):
    shas = sorted({a["run"].get("git_sha") or "" for a in out["attempts"]})
    fingerprints = sorted(f or "" for f in out["fingerprints"])
    n = len(out["attempts"])
    if len(shas) == 1 and len(fingerprints) == 1:
        text = (f"All {words(n)} counted attempts ran on one tree (git `{shas[0][:7]}`, code fingerprint "
                f"`{fingerprints[0][:8]}…`).")
    else:
        text = (f"The {words(n)} counted attempts ran on {words(len(fingerprints))} code fingerprints "
                f"(git {series(f'`{s[:7]}`' for s in shas)}).")
    if all(len(out["by_cell"].get(c, [])) == 1 and out["by_cell"][c][0][2] == "passed" for c in RUNNER_OF):
        text += f" Each of the {words(len(RUNNER_OF))} passed on its first counted attempt."
    else:
        text += " Outcomes in start order: " + "; ".join(
            f"{c} {series(a[2] for a in sorted(out['by_cell'].get(c, [])))}" for c in RUNNER_OF) + "."
    counts = {}
    for a in out["attempts"]:
        counts[a["outcome"]] = counts.get(a["outcome"], 0) + 1
    others = [f"{counts[o]} {o}" for o in ("failed", "host interference", "interrupted", "wrong-direction")
              if counts.get(o)]
    if out["superseded"]:
        others.append(f"{len(out['superseded'])} superseded")
    if others:
        text += f" Attempts other than passes: {series(others)}."
    else:
        text += " There were no failed, interrupted, wrong-direction or superseded attempts."
    return wrap(text)


def render_results(out, details):
    base = f"../../evidence/{HERE.name}"
    lines = []
    labs = [(cell, latest(out, cell)) for cell in CELLS]
    if labs:
        scenarios = len(lab_run.SCENARIOS)
        good = all(a and a["facts"] and a["facts"]["scenarios_passed"] == scenarios == a["facts"]["scenarios"]
                   and a["facts"]["tables_equal"] for _, a in labs)
        lines += [f"Lab cells (all {words(scenarios)} scenarios passed and the seven tables were equal before and "
                  "after the logical backup):" if good else "Lab cells:", "",
                  "| cell | attempt | killed (`from`) | surviving (`to`) | scenarios passed | seven tables equal | "
                  "`recovery_seconds` of the SIGKILL scenario |", "|---|---|---|---|---|---|---|"]
        for cell, a in labs:
            facts, selection = (a or {}).get("facts") or {}, CELLS[cell][0]
            if not a or not facts:
                lines.append(f"| {cell} | no counted attempt with raw files |  |  |  |  |  |")
                continue
            seconds = facts.get("recovery_seconds")
            lines.append(f"| {cell} | [`{a['run'].get('label')}`]({base}/{a['rel'].as_posix()}/raw/reliability.json) | "
                         f"{gateway_impl(selection, facts.get('from'))} | {gateway_impl(selection, facts.get('to'))} | "
                         f"{facts['scenarios_passed']}/{scenarios} | {'yes' if facts['tables_equal'] else 'no'} | "
                         f"{'' if seconds is None else f'{seconds:.2f} s'} |")
        lines.append("")
    runs = [(name, latest(out, name)) for name in RUNS]
    if runs:
        ds = [details[name] for name, _ in runs if details.get(name)]
        ns = sorted({x["n"] for x in ds})
        statuses = series(sorted({c for x in ds for c in x["statuses"]}, key=str))
        if ds and len(ns) == 1 and all(x["accepted"] == x["n"] for x in ds):
            text = f"Failover runs: in every run all {ns[0]} submissions were accepted with {statuses}"
        else:
            accepted = series(f"{x['accepted']} of {x['n']}" for x in ds)
            text = f"Failover runs: the runs accepted {accepted} submissions (statuses {statuses})"
        unclean = [a["run"].get("label") if a else name for name, a in runs if not a or a["found"] or not a["facts"]]
        if unclean or len(ds) != len(runs):
            text += f". check.py finds problems in {series(unclean)}."
        else:
            text += (", every command ended `SUCCEEDED`, and every command id is in its device's `executed` map. Each "
                     "device's `simulated_effects` grew by exactly its number of newly executed commands.")
        pairs = sorted({(x["killed"], x["surviving"]) for x in ds})
        if ds and all(x["moved_all"] for x in ds):
            text += (f" All {words(len(DEVICES))} devices moved from {pairs[0][0]} to {pairs[0][1]}." if len(pairs) == 1
                     else f" All {words(len(DEVICES))} devices moved to the surviving gateway in every run.")
        else:
            text += " Not every device moved to the surviving gateway."
        lines += [wrap(text), "", "| run | attempt | killed | surviving | kind 1 | kind 2 | commands with more than one "
                  "attempt |", "|---|---|---|---|---|---|---|"]
        for name, a in runs:
            facts, selection = (a or {}).get("facts") or {}, RUNS[name]
            if not a or not facts:
                lines.append(f"| {name} | no counted attempt with raw files |  |  |  |  |  |")
                continue
            lines.append(f"| {name} | [`{a['run'].get('label')}`]({base}/{a['rel'].as_posix()}/run.json) | "
                         f"{gateway_impl(selection, facts['killed'])} | {gateway_impl(selection, facts['surviving'])} | "
                         f"{facts['kind1']} | {facts['kind2']} | {len(facts['multi'])} |")
        most = max((x["most_attempts"] for x in ds), default=0)
        lines += ["", wrap(("No command had more than two attempts." if most <= 2 else
                            f"At most {words(most)} attempts per command.")
                           + " The attempt list with verdicts and the image ids of every container are in the evidence "
                             "README.")]
    return "\n".join(lines)


def render_routing(ds):
    killed = sorted({x["killed"] for x in ds})
    surviving = sorted({x["surviving"] for x in ds})
    k, s = series(killed), series(surviving)
    text = []
    pre = sorted({x["pre"] for x in ds})
    pre_first = sorted({g for x in ds for g in x["pre_first"]}, key=str)
    if len(pre) == 1 and pre_first == killed:
        text.append(f"In every run, the {pre[0]} commands accepted before the kill were first routed to {k}.")
    else:
        text.append(f"The commands accepted before the kill ({series(x['pre'] for x in ds)} per run) were first routed "
                    f"to {series(pre_first)}.")
    post = [x["post"] for x in ds]
    each = f"Each of the {post[0]} commands" if len(set(post)) == 1 else f"Each of the {series(post)} commands (per run)"
    if all(x["post_ok"] for x in ds):
        generations = sorted({g for x in ds for g in x["post_generations"]}, key=str)
        text.append(f"{each} accepted after the last device moved was routed once, to {s} with session generation "
                    f"{series(generations)}.")
    else:
        text.append(f"Not every command accepted after the last device moved was routed once to {s} with the "
                    "generation of its device's new session.")
    if sum(x["early"] for x in ds):
        early_first = sorted({g for x in ds for g in x["early_first"]}, key=str)
        if early_first == killed:
            text.append(f"A command accepted between the kill and its device's move that the dispatcher routed before "
                        f"the move went to {k} first, because {k}'s alive key had not yet expired.")
        else:
            text.append(f"The commands accepted between the kill and their device's move that the dispatcher routed "
                        f"before the move went first to {series(early_first)}.")
    gaps = [g for x in ds for g in x["gaps"]]
    targets = sorted({t for x in ds for t in x["multi_targets"]}, key=str)
    if gaps and len(killed) == len(surviving) == 1 and targets == [(killed[0], surviving[0])]:
        text.append(f"Every command with two attempts was routed to {k} first and again to {s} {span(gaps)} after its "
                    "first attempt: the 3 s ACK deadline plus the next 1 s dispatcher retry scan (inventory §7).")
    elif gaps:
        text.append(f"The commands with more than one attempt were routed to "
                    f"{series(' then '.join(map(str, t)) for t in targets)}, {span(gaps)} between the first two attempts.")
    kind1 = [(x["label"], c, x["kill_t"]) for x in ds for c in x["kind1"]]
    if not kind1:
        text.append("No run had a kind-1 command.")
    for label, c, kill_t in kind1:
        one = c["tries"][0]
        dt = one["routed_epoch"] - kill_t
        sentence = (f"In `{label}` the kind-1 command (`{c['id'][:8]}-…`, {c['device']}) was routed to "
                    f"{one.get('target_gateway_id')} {abs(dt):.3f} s {'before' if dt < 0 else 'after'} the kill")
        if len(c["tries"]) > 1:
            two = c["tries"][1]
            sentence += (f" and routed again to {two.get('target_gateway_id')} "
                         f"{two['routed_epoch'] - one['routed_epoch']:.2f} s later.")
        else:
            sentence += " and not routed again."
        text.append(sentence)
    if sum(x["single"] for x in ds):
        if all(x["single_ok"] for x in ds):
            text.append(f"The other kind-2 commands with a single attempt were routed only after their device's new "
                        f"session, so they went straight to {s}.")
        else:
            text.append(f"Not every kind-2 command with a single attempt was routed after its device's new session "
                        f"to {s}.")
    return wrap(" ".join(text))


def generations(xs):
    at = sorted({p for x in xs for p in x["at_kill"]}, key=str)
    new = sorted({p for x in xs for p in x["first_new"]}, key=str)
    return at, new


def generation_text(at, new):
    return (f"generation {series(g for _, g in at)} on {series(sorted({w for w, _ in at}, key=str))} and generation "
            f"{series(g for _, g in new)} on {series(sorted({w for w, _ in new}, key=str))}")


def render_differences(ds, ref, clean):
    k = series(sorted({x["killed"] for x in ds}))
    s = series(sorted({x["surviving"] for x in ds}))
    runs = f"all {words(len(ds))} runs"
    at, new = generations(ds)
    session = f"{'every device had' if len(at) == len(new) == 1 else 'the devices had'} {generation_text(at, new)}, in {runs}"
    if ref is None:
        session += "; the all-Go reference run is missing"
    elif generations([ref]) == (at, new):
        session += ", as in the all-Go run"
    else:
        session += f"; the all-Go run had {generation_text(*generations([ref]))}"
    if all(x["post_ok"] for x in ds):
        presence = (f"the runner does not dump Redis; the dispatcher routes by this key, and every command accepted "
                    f"after the last move was routed once to {s} generation "
                    f"{series(sorted({g for x in ds for g in x['post_generations']}, key=str))}, whichever "
                    f"implementation {s} ran")
    else:
        presence = (f"the runner does not dump Redis; not every command accepted after the last move was routed once "
                    f"to {s}")
    gaps = [g for x in ds for g in x["gaps"]]
    reroute = (f"second attempt {span(gaps)} after the first in the mixed runs, "
               f"{'the all-Go reference run is missing' if ref is None else span(ref['gaps']) + ' in the all-Go run'}; "
               + ("each command executed once" if clean else "check.py finds problems in the mixed runs"))
    ended = (f"`ended_at` still empty for every {k} session at the end of every run" if all(x["killed_open"] for x in ds)
             else f"`ended_at` set on a {k} session in {series(x['label'] for x in ds if not x['killed_open'])}")
    ended += ("; the all-Go reference run is missing" if ref is None else
              ", as in the all-Go run" if ref["killed_open"] else "; in the all-Go run it was set")
    if all(x["moved_all"] for x in ds):
        reconnect = (f"every device had its first {s} session {span([v for x in ds for v in x['move_seconds']])} after "
                     f"the kill (all-Go run: {'missing' if ref is None else span(ref['move_seconds'])}). These are "
                     "single observations, not performance results.")
    else:
        reconnect = f"not every device had a session on {s} after the kill"
    rows = [
        ("session generation", "the device's next session after the move gets the next generation (`device_sessions`)",
         "same", session),
        ("presence keys", "`relay:presence:{device_id}` overwritten on connect with the surviving gateway's id and "
         "instance", "same bytes (inventory §5)", presence),
        ("re-routing of a command sent to the killed gateway",
         "not a gateway behaviour: the killed gateway never acknowledges the command, and after the 3 s ACK deadline "
         "the dispatcher's 1 s retry scan routes it again by the device's presence, now on the surviving gateway "
         "(inventory §7)", "same", reroute),
        ("pending-entry retirement after failover",
         "when an entry of the gateway's own stream cannot be routed to one of its sessions, the gateway reads the "
         "command (`GET /v1/commands/{id}`) and, if its status is terminal, acknowledges and deletes the entry "
         "(`routeMessage` in `cmd/stream-gateway/main.go`, inventory §5.2); after a failover this retires the killed "
         "gateway's entries once that gateway runs again",
         "same (`DeliveryLoop.retireIfTerminal`)",
         "not exercised: `lab-failover` does not start the killed gateway again, so nothing reads its stream, and "
         "`lab-run` keeps the dispatcher paused from before the kill until `lab-device-1` has its new session, so its "
         "command is not routed to the killed gateway; see Residual risks for what covers it"),
        ("sessions of the killed gateway", "`ended_at` stays empty (the process died without closing them)", "same",
         ended),
        ("reconnect to the surviving gateway", "not a gateway behaviour: the device simulator waits its first 1 s "
         "backoff and dials the next address of `GATEWAY_GRPC_ADDR` (`gateway-a:9090,gateway-b:9090`)", "same",
         reconnect),
    ]
    lines = ["| area | Go gateway | Java gateway | observed in the mixed runs |", "|---|---|---|---|"]
    lines += [f"| {a} | {b} | {c} | {d} |" for a, b, c, d in rows]
    return "\n".join(lines)


def doc_blocks(out):
    details, clean = {}, True
    for name in RUNS:
        a = latest(out, name)
        if not a or not a["facts"]:
            clean = False
            continue
        clean = clean and not a["found"]
        try:
            details[name] = run_details(a["dir"], a["run"], a["facts"]["kind1_ids"], a["facts"]["kind2_ids"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problem(f"{a['rel']}: cannot derive the document's routing facts: {type(exc).__name__}: {exc}")
            clean = False
    try:
        ref = run_details(REFERENCE, jload(REFERENCE / "run.json"))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        problem(f"the all-Go reference attempt {REFERENCE.relative_to(ROOT)} is unreadable: {type(exc).__name__}: {exc}")
        ref = None
    ds = [details[name] for name in RUNS if name in details]
    blocks = {"attempts": render_attempts(out), "results": render_results(out, details)}
    if ds:
        blocks["routing"] = render_routing(ds)
        blocks["differences"] = render_differences(ds, ref, clean and len(ds) == len(RUNS))
    return blocks


def doc_block(doc, name):
    start, end = f"<!-- {name}-start -->", f"<!-- {name}-end -->"
    if doc.count(start) != 1 or doc.count(end) != 1 or doc.index(start) > doc.index(end):
        return None
    return doc[doc.index(start) + len(start):doc.index(end)].strip()


def check_doc(doc, out):
    for name in DOC_TABLES:
        for line in table_lines(name):
            if line not in doc:
                problem(f"{DOC.name} lacks the README {name} row {line!r}")
    try:
        blocks = doc_blocks(out)
    except Exception as exc:  # a renderer that cannot run is a failed check, not a crash
        problem(f"{DOC.name}: cannot render the document blocks: {type(exc).__name__}: {exc}")
        return
    for name, want in blocks.items():
        have = doc_block(doc, name)
        if have is None:
            problem(f"{DOC.name}: no single <!-- {name}-start --> ... <!-- {name}-end --> block")
        elif have != want.strip():
            have_lines, want_lines = have.splitlines(), want.strip().splitlines()
            first = next((i for i, (a, b) in enumerate(zip(have_lines, want_lines)) if a != b),
                         min(len(have_lines), len(want_lines)))
            problem(f"{DOC.name}: the {name} block differs from the raw files at its line {first + 1}: "
                    f"{(have_lines + [''])[first]!r}, the raw files give {(want_lines + [''])[first]!r}")


def collect():
    """Recompute every published attempt and compare the README tables with them; returns derive()'s result."""
    text, tables = readme_tables()
    attempt_rows = {(r[0], r[1], r[2]): r for r in tables.get("Attempts", []) if len(r) >= 6}
    superseded_rows = {(r[0], r[1], r[2]): r for r in tables.get("Superseded attempts", []) if len(r) >= 5}
    out = derive(text, attempt_rows, superseded_rows)
    for key in attempt_rows:
        if key not in out["seen"]:
            problem(f"README lists {key} but no such counted attempt is published")
    for key in superseded_rows:
        if key not in out["seen_superseded"]:
            problem(f"README lists superseded {key} but it is not under superseded/")
    compare({(r[0], r[1]): (r[2], r[3]) for r in tables.get("Images", []) if len(r) >= 4}, out["images"], "image")
    compare({r[0]: tuple(r[1:5]) for r in tables.get("Lab cells", []) if len(r) >= 5}, out["lab"], "lab")
    compare({r[0]: tuple(r[1:7]) for r in tables.get("Failover runs", []) if len(r) >= 7}, out["failover"], "failover")
    compare({(r[0], r[1]): tuple(r[2:5]) for r in tables.get("Device moves", []) if len(r) >= 5}, out["moves"],
            "device-move")
    compare({(r[0], r[1]): tuple(r[2:4]) for r in tables.get("Commands with more than one attempt", []) if len(r) >= 4},
            out["multi"], "multi-attempt")
    return out


def main(summary=None):
    out = collect()
    check_doc(DOC.read_text() if DOC.is_file() else "", out)
    if len(out["fingerprints"]) > 1:
        problem(f"counted attempts carry {len(out['fingerprints'])} different fingerprints")
    for cell in RUNNER_OF:
        attempts = sorted(out["by_cell"].get(cell, []))
        if not attempts:
            problem(f"{cell}: no counted attempt")
            continue
        if [a[1] for a in attempts] != list(range(1, len(attempts) + 1)):
            problem(f"{cell}: attempt numbers {[a[1] for a in attempts]} are not 1..n in start order")
        if attempts[-1][2] != "passed":
            problem(f"{cell}: the latest counted attempt {attempts[-1][3]} is {attempts[-1][2]}")
        if sum(1 for a in attempts if a[2] in ("interrupted", "host interference")) > 3:
            problem(f"{cell}: more than three interrupted or host-interference attempts")
        if sum(1 for a in attempts if a[2] == "wrong-direction") > 3:
            problem(f"{cell}: more than three wrong-direction attempts")
    for p in problems:
        print("PROBLEM:", p)
    print(f"check.py: {sum(len(v) for v in out['by_cell'].values())} counted attempt(s), {len(problems)} problem(s)")
    if summary is not None:
        fill_summary(summary, out)
    return 1 if problems else 0


def fill_summary(summary, out):
    """The machine-readable summary that --summary-json prints (schema fleetrelay-phase3-summary/1)."""
    attempts = []
    for a in sorted(out["attempts"], key=lambda a: a["run"].get("start") or ""):
        run = a["run"]
        m = LABEL.match(run.get("label") or "")
        attempts.append({"runner": run.get("runner"), "label": run.get("label"),
                         "cell": m.group(1) if m else None, "number": int(m.group(2)) if m else None,
                         "start": run.get("start"), "verdict": run.get("verdict"), "outcome": a["outcome"]})
    cells = {}
    for cell, rows in out["by_cell"].items():
        rows = sorted(rows)
        counts = {}
        for r in rows:
            counts[r[2]] = counts.get(r[2], 0) + 1
        cells[cell] = {"attempts": len(rows), "latest": rows[-1][3].name, "latest_outcome": rows[-1][2],
                       "outcomes": counts}
    moves, multi = {}, {}
    for (label, device), v in out["moves"].items():
        moves.setdefault(label, {})[device] = dict(zip(("at_kill", "first_on_surviving", "seconds_after_kill"), v))
    for (label, cid), v in out["multi"].items():
        multi.setdefault(label, {})[cid] = dict(zip(("device", "targets"), v))
    summary.update({
        "schema": "fleetrelay-phase3-summary/1", "package": "P3-7", "ok": not problems, "problems": list(problems),
        "fingerprints": sorted(f for f in out["fingerprints"] if f),
        "git_shas": sorted({a["run"].get("git_sha") for a in out["attempts"] if a["run"].get("git_sha")}),
        "attempts": attempts, "cells": cells,
        "superseded": [{k: r.get(k) for k in ("runner", "label", "start", "verdict")}
                       for r in sorted(out["superseded"], key=lambda r: r.get("start") or "")],
        "images": {f"{label} {service}": list(v) for (label, service), v in out["images"].items()},
        "lab": {k: dict(zip(("from", "to", "scenarios", "tables_equal"), v)) for k, v in out["lab"].items()},
        "failover": {k: dict(zip(("n", "killed", "kill_at", "surviving", "kind1", "kind2"), v))
                     for k, v in out["failover"].items()},
        "device_moves": moves, "multi_attempt_commands": multi,
    })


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
