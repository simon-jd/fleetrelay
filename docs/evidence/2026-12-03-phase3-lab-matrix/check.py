#!/usr/bin/env python3
"""--summary-json runs the same checks with the same exit code (0 only when every check holds) and prints exactly one JSON
object on stdout, keys sorted; everything else goes to stderr. Schema fleetrelay-phase3-summary/1: schema, package
(P3-6), ok, problems, fingerprints and git_shas (sorted, distinct, of the counted attempts), attempts (every counted
attempt in start order: runner, label, cell, number, start, verdict, outcome), cells (per unit of the "latest attempt
passes" rule, named as the label without p3-6- and the number: go, java, cp-go-sim-java, cp-java-sim-go,
rm-<combination>, img-<service>, img-<service>-go: attempts, latest, latest_outcome, outcomes), superseded (runner,
label, start, verdict), and one key per README table with the README cell texts: images ("<label> <service>" ->
[name, id]), lab_matrix ("<label> <scenario>" -> status), backup_comparison (label -> yes/no), runtime_matrix (label ->
combination, race, classify, go_bin, java_jars), image_checks (label -> service, set, image, id, built, verdict),
recovery_times ("<label> <scenario>" -> field, seconds), environment (key -> the values the attempts recorded).

Recompute every verdict of the P3-6 Docker lab matrix from the raw files in this directory.

Run from the repository root: python3 -B docs/evidence/<this directory>/check.py [--summary-json]

Layout: lab-run/<label>/, runtime-matrix/<label>/ and service-image-check/<label>/ for every counted attempt, and superseded/<runner>/<label>/ for attempts made before a code change. Each lab-run and runtime-matrix directory is a java/scripts/lab-run publish copy. service-image-check directories hold the result.json that runner writes (metrics-body.txt when the service has /metrics).

Labels:
  lab-run              p3-6-<cell>-<n>                 cell in go, java, cp-go-sim-java, cp-java-sim-go
  runtime-matrix       p3-6-rm-<combination>-<n>       combination in none, all, control-api, dispatcher, stream-gateway, device-sim
  service-image-check  p3-6-img-<service>-<n>          Java images: control-api, dispatcher, stream-gateway, device-sim
                       p3-6-img-<service>-go-<n>       Go images: control-api, dispatcher, stream-gateway

For every counted lab-run attempt, from the raw files (run.json verdicts are not trusted):
  selection   the cell's --image-set and --service overrides, and the services map, exactly as the package table,
              in run.json and in the lab's own raw/reliability-images.json; the attempt was made with --build;
  files       the published copy holds the lab's records, image file, crash journal and log, dashboard, database
              dump and compose log, the run log, the host state and the cleanup log (LAB_FILES);
  images      every image the selection needs was rebuilt (exit 0, an id, a build log) and that id is the run's id;
              each service's image name is the one of its set (fleetrelay-lab-* for Go, fleetrelay-java-* for Java);
  scenarios   the eight scenario statuses in raw/reliability.json, each passed and present once; the seven-table
              before/after equality of logical_backup_restore; the runtime-map image ids equal the ids this attempt
              built. lab-run's evaluate() is applied to the same files and a problem it reports that this check did
              not recompute is itself a failure;
  provenance  mismatches recomputed with labkit.provenance_mismatches equal the recorded ones and are empty.
              labkit looks container ids up by image name only, so each service container is also checked here:
              control-api, dispatcher, gateway-a, gateway-b and the device-sim containers (device-1..4, device-crash)
              run the image name and id of the cell's set;
  ledger      one start line and, unless the verdict is still incomplete, one end line, with this attempt's start,
              fingerprint and exit code. Every counted attempt (all three runners) was made with the default ledger
              in this repository (ledger "default", worktree "<repo>") and ran in build/<runner>/<label>.

For every counted runtime-matrix attempt:
  race        result.json race is true; the combination equals the label; go-test.log is classified with
              runtime-matrix's classify() and a pass is that function's 0 (the PASS line); go-test.log also has the
              "ok  github.com/fleetrelay/fleetrelay/tests/integration" line and no "--- FAIL" or
              "WARNING: DATA RACE" (classify() trusts the recorded go_exit);
  bin         when the combination still launches a Go service, go_bin_dir is build/go-bin-race and go_build.race is
              true (combination all launches no Go service, so it has no Go bin directory). The publish copy records
              each bin/<service> link: a Go service points at build/go-bin-race/<service>, a Java service at this
              attempt's java-bin/<service> launcher;
  jars        every combination other than none records the boot jar the runner built for each of its Java services
              (path java/<module>/target/<module>.jar, SHA-256), the jar-build step and its log, and the published
              java-bin/<service> launcher runs that jar.

For every counted service-image-check attempt:
  verdict     recomputed from the recorded checks (every check ok, and the checks the runner records for that
              image are present): user, read-only root, and for an HTTP service readyz, the healthcheck command
              and metrics; a Java image also has epoll, the native library and gc. device-sim has still-running
              and journal instead of readyz;
  images      the checked image id, and the id of every other fleetrelay-* image the check started, equal the id
              the last passing lab attempt built for that image (that attempt's image_builds entry). The check
              records that it built nothing;
  metrics     service-image-check writes the observed body to metrics-body.txt and records a metrics check against
              the golden file. It does not record a separate Go-versus-Java comparison. When both the Go attempt
              and the Java attempt of a service publish metrics-body.txt, those bodies are compared byte for byte.

Rules of "Common to phase 3": attempt numbers are 1..n in start order per cell, combination and image check; the
latest counted attempt of each passes; every other counted attempt passed, was interrupted (lab_signatures), or is
host interference (the README names <file>:<line> <signature> and lab_signatures confirms that line); at most three
interrupted or host-interference attempts per cell, combination or image check; a failure without that cause fails;
every counted attempt carries the same fingerprint and the same git SHA; ledger lines match the run file.
Attempts under superseded/ are listed in the README's Superseded section with a reason and do not count.

The README tables (environment, attempts, images, lab matrix, backup comparison, runtime matrix, image checks, recovery
times, superseded) must match these derived values exactly, and the README must contain the full fingerprint and git
SHA. Environment: the machine line of every counted lab attempt's host-state.txt, the Docker and Compose versions of
its run.json, and the Go and Java versions of every runtime-matrix result.json, each one value.
Every recovery-time row must also appear verbatim in docs/java-port/phase3/P3-6.md, and so must the two blocks this
checker renders from the derived values (doc_blocks(), between <!-- NAME-start --> and <!-- NAME-end -->):
  results             the attempt counts and outcomes, git SHA and fingerprint, superseded count; per lab cell the
                      scenarios passed and the seven-table equality of the latest attempt; the runtime-matrix PASS
                      lines; the image checks passed and whether any built an image; how many image names more than
                      one passing lab attempt built and whether each rebuild got a new id;
  dispatcher-restart  for the PostgreSQL SIGKILL scenario of each cell's latest attempt, from raw/reliability.json and
                      raw/reliability-compose.log: recovery_seconds, PostgreSQL's crash-recovery line, the
                      dispatcher's leadership-lost line, a Java dispatcher's next Tomcat start line, the device's
                      acknowledgement of the scenario's command, the interval from leadership loss to
                      acknowledgement and the rest; and the comparisons of those values between the dispatchers.
                      Each of those cells must have exactly one of each line, in the order crash recovery <
                      leadership lost < acknowledgement, and a Java dispatcher's Tomcat start must fall after the
                      leadership loss (to the second) and no later than the acknowledgement; otherwise that is a
                      problem and the block draws no comparison.
Exit 0 when everything holds, 1 otherwise.
"""
import argparse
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
DOC = ROOT / "docs" / "java-port" / "phase3" / "P3-6.md"
sys.path.insert(0, str(SCRIPTS))


def load(name, filename):
    loader = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / filename))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


labkit = load("labkit", "labkit.py")
sigs = load("lab_signatures", "lab_signatures.py")
lab_run = load("lab_run", "lab-run")
matrix = load("runtime_matrix", "runtime-matrix")

PREFIX = "p3-6-"
GO, JAVA = "go", "java"
LAB_SERVICES = ("control-api", "gateway-a", "gateway-b", "dispatcher", "device-sim")


def selection(image_set, device_sim):
    chosen = {service: image_set for service in LAB_SERVICES}
    chosen["device-sim"] = device_sim
    return chosen


CELLS = {
    "go": (selection(GO, GO), GO, []),
    "java": (selection(JAVA, JAVA), JAVA, []),
    "cp-go-sim-java": (selection(GO, JAVA), GO, ["device-sim=java"]),
    "cp-java-sim-go": (selection(JAVA, GO), JAVA, ["device-sim=go"]),
}
COMBINATIONS = ("none", "all", "control-api", "dispatcher", "stream-gateway", "device-sim")
# Java image checks, then the Go image checks (device-sim has no --go run).
IMAGE_CHECKS = (
    ("control-api", False),
    ("dispatcher", False),
    ("stream-gateway", False),
    ("device-sim", False),
    ("control-api", True),
    ("dispatcher", True),
    ("stream-gateway", True),
)
CELL_NAMES = "|".join(sorted(CELLS, key=len, reverse=True))
COMBO_NAMES = "|".join(sorted(COMBINATIONS, key=len, reverse=True))
LAB_LABEL = re.compile(rf"^{re.escape(PREFIX)}({CELL_NAMES})-(\d+)$")
RM_LABEL = re.compile(rf"^{re.escape(PREFIX)}rm-({COMBO_NAMES})-(\d+)$")
IMG_LABEL = re.compile(
    rf"^{re.escape(PREFIX)}img-(control-api|dispatcher|stream-gateway|device-sim)(-go)?-(\d+)$")
REQUIRED_CONTAINERS = ["control-api", "gateway-a", "gateway-b", "dispatcher",
                       "device-1", "device-2", "device-3", "device-4", "device-crash"]
GO_BIN = "build/go-bin-race"
GO_TEST_PACKAGE = "github.com/fleetrelay/fleetrelay/tests/integration"
GO_TEST_OK = re.compile(rf"^ok\s+{re.escape(GO_TEST_PACKAGE)}\s", re.M)
GO_TEST_FAILURES = ("--- FAIL", "WARNING: DATA RACE")
PG_SCENARIO = "postgres_sigkill_committed_command_recovery"
COMPOSE_LINE = re.compile(r"^([a-z0-9-]+?)-\d+\s+\| (.*)$")
LEADERSHIP_LOST = "dispatcher leadership lost; stopping"
PG_CRASH_RECOVERY = "database system was not properly shut down; automatic recovery in progress"
PG_TIME = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\.(\d+) UTC ")
TOMCAT_START = re.compile(r"^([A-Z][a-z]{2}) (\d{2}), (\d{4}) (\d{1,2}):(\d{2}):(\d{2}) (AM|PM) "
                          r"org\.apache\.coyote\.AbstractProtocol start$")
MONTHS = {name: number for number, name in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
# Package-doc blocks check.py renders from the raw files; P3-6.md holds each verbatim between <!-- NAME-start -->
# and <!-- NAME-end -->.
DOC_BLOCKS = ("results", "dispatcher-restart")
CELL_TITLES = {"go": "lab cell go (Go reference)", "java": "lab cell java (phase-3 item 2)",
               "cp-go-sim-java": "lab cell cp-go-sim-java", "cp-java-sim-go": "lab cell cp-java-sim-go"}
RECOVERY_FIELDS = ("recovery_seconds", "recovery_seconds_after_resume")
# What a published lab attempt that ran the lab holds (package scope 5): the lab's own records, its image file, crash
# journal and log, dashboard, database dump and compose log, the run log and the host state.
LAB_FILES = ("raw/reliability.json", "raw/reliability-images.json", "raw/crash-journal.json", "raw/crash-device.log",
             "raw/grafana-dashboard.json", "raw/database.dump", "raw/reliability-compose.log", "lab.log",
             "host-state.txt", "cleanup.log")
problems = []
QUIET = False


def problem(text):
    problems.append(text)


def emit(text):
    print(text, file=sys.stderr if QUIET else sys.stdout)


def jload(path):
    return json.loads(pathlib.Path(path).read_text())


def ids_of(run):
    return {v["name"]: v["id"] for v in (run.get("images") or {}).values() if isinstance(v, dict) and v.get("name")}


def image_ref(service, go):
    """The tag service-image-check inspects (fleetrelay-lab-* with --go, otherwise fleetrelay-java-*)."""
    return ("fleetrelay-lab-" if go else "fleetrelay-java-") + service + ":candidate"


def image_key(service, go):
    return f"{service}-go" if go else service


def java_services_of(combination):
    if combination == "none":
        return []
    if combination == "all":
        return list(matrix.JAR_MODULES)
    return [combination]


def container_service(service):
    return "device-sim" if str(service).startswith("device-") else service


def seconds_text(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return ""
    if isinstance(value, float):
        return format(value, ".6f")
    return str(value)


def recovery_of(record):
    for field in RECOVERY_FIELDS:
        if field in record:
            return field, seconds_text(record.get(field))
    return "", ""


def fmt(value):
    return "" if value is None else str(value)


# --- lab-run -----------------------------------------------------------------------------------------------------

def lab_result_problems(run, records, mismatches):
    """The pass conditions of lab-run's evaluate(), recomputed here, plus the build-id comparison.

    Messages that evaluate() itself produces are copied so a problem it reports is one this check already has.
    """
    images = {service: (value or {}).get("name") for service, value in (run.get("images") or {}).items()}
    ids = ids_of(run)
    built = {entry.get("image"): entry.get("id") for entry in run.get("image_builds") or []}
    found = []
    if run.get("lab_exit") != 0:
        found.append(f"lab script exited {run.get('lab_exit')}")
    if not isinstance(records, list):
        return found + ["reliability.json is missing or not a list"], {}
    names = [r.get("scenario") for r in records]
    statuses = {r.get("scenario"): r.get("status") for r in records}
    if sorted(names) != sorted(lab_run.SCENARIOS) or len(set(names)) != len(names):
        missing = sorted(set(lab_run.SCENARIOS) - set(names))
        extra = sorted(n for n in set(names) if n not in lab_run.SCENARIOS)
        duplicated = sorted(n for n in set(names) if names.count(n) > 1)
        found.append(f"scenarios differ: missing {missing}, unexpected {extra}, duplicated {duplicated}")
        found.append(f"scenarios {sorted(n for n in names if n)} are not the eight of the lab")
    for record in records:
        if record.get("status") != "passed":
            found.append(f"scenario {record.get('scenario')} status {record.get('status')!r}")
    backup = next((r for r in records if r.get("scenario") == "logical_backup_restore"), None)
    tables_equal = False
    if backup is not None:
        before, after = backup.get("before"), backup.get("after")
        if not isinstance(before, dict) or not isinstance(after, dict):
            found.append("logical_backup_restore has no before/after inventory")
        else:
            if sorted(before) != sorted(lab_run.TABLES) or sorted(after) != sorted(lab_run.TABLES):
                found.append(f"logical_backup_restore tables differ: before {sorted(before)}, after {sorted(after)}")
            if before != after:
                found.append("logical_backup_restore before and after differ")
            tables_equal = isinstance(before, dict) and isinstance(after, dict) and before == after and \
                sorted(before) == sorted(lab_run.TABLES)
    deployment = next((r for r in records if r.get("scenario") == "container_deployment_and_idempotency"), None)
    if deployment is not None:
        runtime = deployment.get("runtime") or {}
        if sorted(runtime) != sorted(lab_run.RUNTIME_KEYS):
            found.append(f"runtime map keys {sorted(runtime)} differ from {sorted(lab_run.RUNTIME_KEYS)}")
        for key, service in lab_run.RUNTIME_KEYS.items():
            expected = ids.get(images.get(service))
            actual = (runtime.get(key) or {}).get("image_id")
            if expected is None or actual != expected:
                found.append(f"runtime {key} ran image {actual}, expected {expected} ({images.get(service)})")
            build_id = built.get(images.get(service))
            if build_id is None or actual != build_id:
                found.append(f"runtime {key} image {actual} differs from the id the attempt built "
                             f"{build_id} ({images.get(service)})")
    for item in mismatches or []:
        found.append("provenance: " + json.dumps(item, sort_keys=True))
    # The lab records a recovery time for three scenarios (gateway SIGKILL, Redis pause, PostgreSQL SIGKILL).
    recovery = {r.get("scenario"): recovery_of(r) for r in records if recovery_of(r)[0]}
    pg = next((r for r in records if r.get("scenario") == PG_SCENARIO), None) or {}
    facts = {"statuses": statuses, "tables_equal": tables_equal, "recovery": recovery,
             "built": {image: ident for image, ident in built.items() if image and ident},
             "pg_command": pg.get("command_id")}
    return found, facts


# --- dispatcher restart in the PostgreSQL SIGKILL scenario (package doc, "Behaviour differences") ----------------

def stamp_of(date_time, fraction, pattern):
    """(epoch seconds, clock text HH:MM:SS[.fff]) of a UTC time; the clock text is cut from the log's own digits."""
    base = datetime.datetime.strptime(date_time, pattern).replace(tzinfo=datetime.timezone.utc)
    epoch = base.timestamp() + (int(fraction) / 10 ** len(fraction) if fraction else 0.0)
    clock = base.strftime("%H:%M:%S") + ("." + (fraction + "000")[:3] if fraction else "")
    return epoch, clock


def iso_stamp(text):
    """stamp_of 2026-12-03T16:50:18.493543454Z (any number of fraction digits), or None."""
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d+))?Z", str(text or ""))
    return stamp_of(match.group(1), match.group(2), "%Y-%m-%dT%H:%M:%S") if match else None


def compose_lines(path):
    """(line number, service, text) of every line of a docker compose log ("<service>-<n>   | <text>")."""
    rows = []
    for number, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        match = COMPOSE_LINE.match(line)
        if match:
            rows.append((number, match.group(1), match.group(2)))
    return rows


def json_event(text):
    if not text.startswith("{"):
        return {}
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def restart_facts(d, cell, facts):
    """Split the PostgreSQL SIGKILL scenario's recovery time at the dispatcher's leadership loss, from the compose log.

    Each event is (line number, epoch seconds, clock text) or None, with the number of matching lines. The lab pauses
    the dispatcher, kills PostgreSQL and lets it recover, then unpauses the dispatcher; the dispatcher then finds its
    leadership connection broken, logs LEADERSHIP_LOST and exits, and Docker restarts it. A Java dispatcher logs
    Tomcat's "AbstractProtocol start" when it serves again (local time of the container, which is UTC, to the second);
    the Go dispatcher logs nothing when it starts. The device logs "command acknowledged" with the command id."""
    dispatcher = CELLS[cell][0]["dispatcher"]
    field, seconds = (facts.get("recovery") or {}).get(PG_SCENARIO, ("", ""))
    result = {"dispatcher": dispatcher, "recovery": seconds if field == "recovery_seconds" else "",
              "pg": None, "lost": None, "tomcat": None, "ack": None,
              "count": {"pg": 0, "lost": 0, "ack": 0}}
    path = d / "raw" / "reliability-compose.log"
    if not path.is_file():
        return result
    rows = compose_lines(path)
    pg, lost, ack = [], [], []
    for number, service, text in rows:
        if service == "postgres" and PG_CRASH_RECOVERY in text:
            match = PG_TIME.match(text)
            if match:
                pg.append((number, *stamp_of(match.group(1), match.group(2), "%Y-%m-%d %H:%M:%S")))
        event = json_event(text)
        stamp = iso_stamp(event.get("time"))
        if stamp is None:
            continue
        if service == "dispatcher" and event.get("msg") == LEADERSHIP_LOST:
            lost.append((number, *stamp))
        if service.startswith("device-") and event.get("msg") == "command acknowledged" and \
                facts.get("pg_command") and event.get("command_id") == facts.get("pg_command"):
            ack.append((number, *stamp))
    result["count"] = {"pg": len(pg), "lost": len(lost), "ack": len(ack)}
    result["pg"] = pg[0] if len(pg) == 1 else None
    result["lost"] = lost[0] if len(lost) == 1 else None
    result["ack"] = ack[0] if len(ack) == 1 else None
    if dispatcher == JAVA and result["lost"]:
        for number, service, text in rows:
            if service != "dispatcher" or number <= result["lost"][0]:
                continue
            match = TOMCAT_START.match(text)
            if match and match.group(1) in MONTHS:
                hour = int(match.group(4)) % 12 + (12 if match.group(7) == "PM" else 0)
                when = (f"{match.group(3)}-{MONTHS[match.group(1)]:02d}-{match.group(2)} "
                        f"{hour:02d}:{match.group(5)}:{match.group(6)}")
                result["tomcat"] = (number, *stamp_of(when, None, "%Y-%m-%d %H:%M:%S"))
                break
    return result


def check_lab_images(rel, d, run, cell):
    """Selection, --build, rebuilt ids, image names, provenance and per-container images. Returns mismatches."""
    services, image_set, overrides = CELLS[cell]
    found = []
    if not run.get("build"):
        found.append("made without --build")
    if run.get("services") != services:
        found.append(f"services {run.get('services')} are not the cell's {services}")
    if run.get("image_set") != image_set or list(run.get("overrides") or []) != list(overrides):
        found.append(f"lab-run selection --image-set {run.get('image_set')} --service {list(run.get('overrides') or [])} "
                     f"is not --image-set {image_set} --service {list(overrides)}")
    expected = lab_run.selected_images(services)
    names = {service: ((run.get("images") or {}).get(service) or {}).get("name") for service in expected}
    if names != expected or set(run.get("images") or {}) != set(expected):
        found.append(f"images {names} are not the cell's {expected}")
    ids = ids_of(run)
    builds = {}
    for entry in run.get("image_builds") or []:
        builds.setdefault(entry.get("image"), entry)
    if set(builds) != set(expected.values()):
        found.append(f"rebuilt images {sorted(image for image in builds if image)} differ from the selection's "
                     f"{sorted(set(expected.values()))}")
    for image, entry in sorted(builds.items()):
        if entry.get("exit_code") != 0 or not entry.get("id"):
            found.append(f"build of {image} exit {entry.get('exit_code')} id {entry.get('id')}")
        if entry.get("id") != ids.get(image):
            found.append(f"build id of {image} {entry.get('id')} differs from the run's {ids.get(image)}")
        if not entry.get("log") or not (d / entry["log"]).is_file():
            found.append(f"build log of {image} missing ({entry.get('log')})")
    lab_record = d / "raw" / "reliability-images.json"
    if lab_record.is_file():
        record = jload(lab_record)
        if record.get("image_set") != image_set or list(record.get("overrides") or []) != list(overrides) or \
                record.get("images") != expected:
            found.append(f"the lab's raw/reliability-images.json selection {record.get('image_set')} "
                         f"{record.get('overrides')} {record.get('images')} is not the cell's")
    for name in LAB_FILES:
        if not (d / name).is_file():
            found.append(f"published copy lacks {name}")
    prov = run.get("provenance") or {}
    mismatches = labkit.provenance_mismatches(ids, prov.get("tags_at_start"), prov.get("tags_before_cleanup"),
                                              prov.get("containers"))
    if mismatches != (prov.get("mismatches") or []):
        problem(f"{rel}: recorded provenance mismatches differ from the recomputed ones")
    containers = {}
    for row in prov.get("containers") or []:
        containers.setdefault(row.get("service"), []).append(row)
    for service in REQUIRED_CONTAINERS:
        if service not in containers:
            found.append(f"no container of {service} in the provenance record")
    for service, rows in sorted(containers.items()):
        lab_service = container_service(service or "")
        if lab_service not in expected:
            continue
        want = (run.get("images") or {}).get(lab_service) or {}
        for row in rows:
            if row.get("image") != want.get("name") or row.get("id") != want.get("id"):
                found.append(f"container {row.get('container')} ({service}) ran {row.get('image')} {row.get('id')}, "
                             f"the cell's set is {want.get('name')} {want.get('id')}")
    return found, mismatches


def recompute_lab(rel, d, run, cell):
    found, mismatches = check_lab_images(rel, d, run, cell)
    path = d / "raw" / "reliability.json"
    try:
        records = jload(path) if path.is_file() else None
    except (OSError, ValueError) as exc:
        return found + [f"raw/reliability.json unreadable: {exc}"], {}
    own, facts = lab_result_problems(run, records, mismatches)
    found.extend(own)
    if isinstance(records, list):
        evaluated = lab_run.evaluate(run.get("lab_exit"), records,
                                     {service: value["name"] for service, value in (run.get("images") or {}).items()
                                      if isinstance(value, dict) and value.get("name")},
                                     ids_of(run), mismatches)
        missed = [item for item in evaluated if item not in found]
        if missed:
            problem(f"{rel}: lab-run evaluate() reports a problem this check did not recompute: {missed[0]}")
            found.extend(missed)
        recorded = {row.get("name"): row.get("status") for row in run.get("scenarios") or []} \
            if isinstance(run.get("scenarios"), list) else None
        if recorded is not None and recorded != facts.get("statuses"):
            problem(f"{rel}: run.json scenario statuses differ from raw/reliability.json")
    return found, facts


# --- runtime-matrix ----------------------------------------------------------------------------------------------

def recompute_matrix(rel, d, run, combination):
    found = []
    if run.get("combination") != combination:
        found.append(f"combination {run.get('combination')!r} does not match the label {combination}")
    if run.get("race") is not True:
        found.append("race is not true")
    log_path = d / "go-test.log"
    if not log_path.is_file():
        found.append("go-test.log missing")
        log = ""
    else:
        log = log_path.read_text(errors="replace")
    code = matrix.classify(log, run.get("go_exit"), bool(run.get("started")))
    if code != 0:
        found.append(f"go test classified {code}")
    # classify() trusts the recorded go_exit; the log must also end the way a passing go test run ends.
    if not GO_TEST_OK.search(log):
        found.append(f"go-test.log has no line 'ok  {GO_TEST_PACKAGE}'")
    for marker in GO_TEST_FAILURES:
        if marker in log:
            found.append(f"go-test.log contains {marker!r}")
    java_services = java_services_of(combination)
    go_services = [service for service in matrix.JAR_MODULES if service not in java_services]
    if go_services:
        if run.get("go_bin_dir") != GO_BIN:
            found.append(f"go_bin_dir {run.get('go_bin_dir')!r} is not the race-built {GO_BIN}")
        if not (run.get("go_build") or {}).get("race"):
            found.append("go_build.race is not true")
    elif run.get("go_bin_dir"):
        found.append(f"combination all records go_bin_dir {run.get('go_bin_dir')!r}")
    # The runner's bin/<service> links, recorded by the publish copy (links are never copied): a Go service points
    # at the race-built binary, a Java service at this attempt's java-bin/<service> launcher.
    links = {str(row.get("path"))[len("bin/"):]: str(row.get("target") or "")
             for row in ((run.get("published") or {}).get("skipped") or [])
             if str(row.get("path") or "").startswith("bin/") and row.get("kind") == "symlink"}
    out_dir = str(run.get("out") or "")
    for service in matrix.JAR_MODULES:
        target = links.get(service)
        want = (f"<repo>/{out_dir}/java-bin/{service}" if service in java_services
                else f"<repo>/{GO_BIN}/{service}")
        if target != want:
            found.append(f"bin/{service} points at {target!r}, not {want}")
    jars = run.get("jars") if isinstance(run.get("jars"), list) else None
    if combination == "none":
        if jars:
            found.append(f"combination none records jars {jars}")
    else:
        if not (d / "jar-build.log").is_file():
            found.append("jar-build.log missing")
        steps = [step.get("step") for step in run.get("steps") or [] if isinstance(step, dict)]
        if "jar-build" not in steps:
            found.append("jar-build step missing")
        by_service = {}
        for jar in jars or []:
            if isinstance(jar, dict):
                by_service.setdefault(jar.get("service"), jar)
        if jars is None or set(by_service) != set(java_services):
            found.append(f"jars {sorted(str(name) for name in by_service)} are not {java_services}")
        for service in java_services:
            jar = by_service.get(service) or {}
            module = matrix.JAR_MODULES[service]
            path = f"java/{module}/target/{module}.jar"
            sha = jar.get("sha256") or ""
            if jar.get("path") != path:
                found.append(f"jar {service} path {jar.get('path')!r} is not {path}")
            if not re.fullmatch(r"[0-9a-f]{64}", sha):
                found.append(f"jar {service} sha256 {sha!r} is not 64 hex digits")
            # The jar itself is never published; the launcher the run started is, and it must name that jar.
            launcher = d / "java-bin" / service
            text = launcher.read_text(errors="replace") if launcher.is_file() else ""
            if f'JAR="<repo>/{path}"' not in text:
                found.append(f"java-bin/{service} launcher does not run <repo>/{path}")
    jar_names = ",".join(java_services)
    return found, {"classify": "PASS" if code == 0 else f"classified {code}",
                   "bin": fmt(run.get("go_bin_dir")), "jars": jar_names}


# --- service-image-check -----------------------------------------------------------------------------------------

def required_check_names(service, go):
    names = ["user", "read-only", "runtime-user"]
    if service == "device-sim":
        names += ["still-running", "journal"]
    else:
        names += ["readyz", "healthcheck-command", "metrics"]
    if not go:
        names += ["epoll", "native-library", "gc"]
    return names


def recompute_image(rel, d, run, service, go, built_ids):
    found = []
    if run.get("service") != service or bool(run.get("go")) != go:
        found.append(f"result service {run.get('service')!r} go {run.get('go')!r} is not {service} go={go}")
    want_name = image_ref(service, go)
    image = run.get("image") or {}
    if image.get("name") != want_name:
        found.append(f"checked image {image.get('name')!r} is not {want_name}")
    if run.get("built_any_image") is not False or run.get("built_images"):
        found.append(f"the check built an image {run.get('built_images')!r}")
    checks = run.get("checks") if isinstance(run.get("checks"), list) else None
    if not checks:
        found.append("no checks recorded in result.json")
        checks = []
    present = {row.get("name") for row in checks if isinstance(row, dict)}
    missing = [name for name in required_check_names(service, go) if name not in present]
    if missing:
        found.append(f"recorded checks lack {missing}")
    for row in checks:
        if isinstance(row, dict) and row.get("ok") is not True:
            found.append(f"check {row.get('name')} failed")
    observed = [("checked", image)]
    for row in run.get("other_images") or []:
        if isinstance(row, dict) and str(row.get("name") or "").startswith("fleetrelay-"):
            observed.append((row.get("role") or "dependency", row))
    if service == "stream-gateway" and not any(
            row.get("name") == image_ref("control-api", True) for _, row in observed):
        found.append("stream-gateway check did not record the Go control-api image it starts")
    for role, row in observed:
        name, ident = row.get("name"), row.get("id")
        expected, built_end = built_ids.get(name, (None, None))
        if expected is None:
            found.append(f"{role} image {name} was not built by a passing lab attempt")
        elif ident != expected:
            found.append(f"{role} image {name} id {ident} differs from the last passing lab cell's {expected}")
        elif not str(run.get("start") or "") > str(built_end or ""):
            found.append(f"{role} image {name}: the check started {run.get('start')} before the lab attempt that "
                         f"built it ended {built_end}")
    if service != "device-sim":
        # Recompute the runner's metrics check: the published body equals the golden file byte for byte.
        body, golden = d / "metrics-body.txt", SCRIPTS / "goldens" / f"metrics-{service}.txt"
        if not body.is_file():
            found.append("metrics-body.txt missing")
        elif not golden.is_file() or body.read_bytes() != golden.read_bytes():
            found.append(f"metrics-body.txt differs from java/scripts/goldens/{golden.name}")
    return found, {"name": image.get("name"), "id": image.get("id")}


def metrics_problems(bodies):
    """Go and Java metrics-body.txt of one service, when both are published."""
    found = []
    for service, pair in sorted(bodies.items()):
        go_path, java_path = pair.get(True), pair.get(False)
        if go_path is None:
            continue
        if java_path is None or not java_path.is_file():
            found.append(f"{go_path.relative_to(HERE)}: Go /metrics body has no Java metrics-body.txt to compare")
            continue
        if not go_path.is_file():
            found.append(f"{go_path.relative_to(HERE)}: metrics-body.txt missing")
            continue
        if go_path.read_bytes() != java_path.read_bytes():
            found.append(f"{go_path.relative_to(HERE)}: Go and Java /metrics bodies differ "
                         f"({java_path.relative_to(HERE)})")
    return found


# --- ledger, README ----------------------------------------------------------------------------------------------

def check_ledger(rel, run, lines):
    starts = [line for line in lines if line.get("event") == "start"]
    ends = [line for line in lines if line.get("event") == "end"]
    if len(starts) != 1 or starts[0].get("start") != run.get("start") or \
            starts[0].get("fingerprint") != run.get("fingerprint"):
        problem(f"{rel}: ledger.jsonl start line does not match the run")
    if run.get("verdict") != "incomplete":
        if len(ends) != 1 or ends[0].get("start") != run.get("start"):
            problem(f"{rel}: ledger.jsonl end line missing or not matching the run")
        elif ends[0].get("exit_code") != run.get("exit_code"):
            problem(f"{rel}: ledger.jsonl end exit_code {ends[0].get('exit_code')} "
                    f"does not match the run {run.get('exit_code')}")


def classify_outcome(rel, d, run, row, found, interrupted):
    recorded = run.get("verdict")
    if interrupted:
        outcome = "interrupted"
    elif recorded == "passed":
        residual = (run.get("cleanup") or {}).get("residual")
        if found or residual or run.get("failure") or run.get("exit_code") != 0:
            problem(f"{rel}: recorded pass, but recomputed problems {found[:6]} residual {residual}")
            outcome = "failed"
        else:
            outcome = "passed"
    else:
        outcome = "failed"
        if not found and not run.get("failure"):
            problem(f"{rel}: recorded {recorded} without a failure record or a recomputed problem")
    cause = row[5] if row and len(row) > 5 else ""
    if outcome == "failed":
        match = re.match(r"host interference: (\S+):(\d+) (\S+)$", cause or "")
        if not match:
            problem(f"{rel}: failed attempt without a host-interference cause in the README ({cause!r})")
        elif not sigs.line_has_signature(d, match.group(1), int(match.group(2)), match.group(3)):
            problem(f"{rel}: README cause {cause!r} is not a signature line of the failure record")
        else:
            outcome = "host interference"
    elif row is not None and cause:
        problem(f"{rel}: README gives the cause {cause!r} for a {outcome} attempt")
    if row is None:
        problem(f"{rel}: attempt missing from the README's attempt table")
    elif (row[3], row[4]) != (fmt(recorded), outcome):
        problem(f"{rel}: README verdicts {row[3]}/{row[4]} differ from the run file {recorded} / derived {outcome}")
    return outcome


def readme_tables():
    path = HERE / "README.md"
    text = path.read_text() if path.is_file() else ""
    if not path.is_file():
        problem("README.md: missing")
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
    path = HERE / "README.md"
    if not path.is_file():
        return []
    lines, current = [], None
    for line in path.read_text().splitlines():
        heading = re.match(r"^##\s+(.*)$", line)
        if heading:
            current = heading.group(1).strip()
            continue
        if current == name and line.startswith("|"):
            lines.append(line.strip())
    return lines[2:]


def published():
    markers = {"ledger.jsonl", *labkit.RUN_FILES}
    for directory in sorted(path for path in HERE.rglob("*") if path.is_dir() and not path.is_symlink()):
        names = {child.name for child in directory.iterdir()}
        if not names & markers:
            continue
        run = next((jload(directory / name) for name in labkit.RUN_FILES if name in names), None)
        yield directory, run, sigs.read_ledger_copy(directory), directory.relative_to(HERE).parts[0] == "superseded"


def compare(rows, expected, what):
    for key, value in expected.items():
        if key not in rows:
            problem(f"README.md: {what} table lacks the row {key}")
        elif rows[key] != value:
            problem(f"README.md: {what} row {key} is {rows[key]}, the raw files give {value}")
    for key in rows:
        if key not in expected:
            problem(f"README.md: {what} row {key} matches no counted attempt")


def environment(values, directory, run, kind):
    """Machine and tool versions as the counted attempts recorded them (host-state.txt, run.json, result.json)."""
    def add(key, value):
        values.setdefault(key, set()).add(fmt(value).strip())
    if kind == "cell":
        state = directory / "host-state.txt"
        lines = state.read_text(errors="replace").splitlines() if state.is_file() else []
        add("machine", next((line.split(":", 1)[1] for line in lines if line.startswith("machine:")), ""))
        add("docker", (run.get("versions") or {}).get("docker"))
        add("compose", (run.get("versions") or {}).get("compose"))
    elif kind == "combination":
        add("go", run.get("go_version"))
        add("java", run.get("java_version"))


def derive(text, attempt_rows, superseded_rows):
    """Recompute every published attempt. Returns the README rows and the summary inputs."""
    out = {"seen": set(), "seen_superseded": set(), "images": {}, "lab": {}, "backup": {}, "runtime": {},
           "image_rows": {}, "recovery": {}, "fingerprints": set(), "git_shas": set(), "by_group": {},
           "attempts": [], "superseded": [], "lab_facts": {}, "passed_builds": [], "environment": {},
           "restarts": {}}
    pending_images = []
    metric_bodies = {}
    for directory, run, lines, superseded in published():
        rel = directory.relative_to(HERE)
        if run is None:
            problem(f"{rel}: no run.json or result.json")
            continue
        key = (run.get("runner"), run.get("label"), run.get("start"))
        if superseded:
            out["seen_superseded"].add(key)
            out["superseded"].append(run)
            row = superseded_rows.get(key)
            if row is None:
                problem(f"{rel}: superseded attempt missing from the README's superseded table")
            else:
                if row[3] != fmt(run.get("verdict")):
                    problem(f"{rel}: README superseded verdict {row[3]} differs from the run file")
                if len(row) < 5 or not row[4]:
                    problem(f"{rel}: superseded attempt has no reason in the README")
            continue
        out["seen"].add(key)
        label = run.get("label") or ""
        runner = run.get("runner")
        lab_match, rm_match, img_match = LAB_LABEL.match(label), RM_LABEL.match(label), IMG_LABEL.match(label)
        if lab_match and runner == "lab-run":
            kind, name, number = "cell", lab_match.group(1), int(lab_match.group(2))
        elif rm_match and runner == "runtime-matrix":
            kind, name, number = "combination", rm_match.group(1), int(rm_match.group(2))
        elif img_match and runner == "service-image-check":
            service, go_flag, number = img_match.group(1), bool(img_match.group(2)), int(img_match.group(3))
            kind, name = "image check", image_key(service, go_flag)
        else:
            problem(f"{rel}: label {label!r} is not a {PREFIX} lab, runtime-matrix or service-image-check attempt")
            continue
        if rel.parts[0] != runner or rel.name != label or len(rel.parts) != 2:
            problem(f"{rel}: published outside {runner}/{label}")
        if run.get("out") != f"build/{runner}/{label}":
            problem(f"{rel}: the attempt ran in {run.get('out')!r}, not the runner's build/{runner}/{label}")
        if run.get("ledger") != "default" or run.get("worktree") != "<repo>":
            problem(f"{rel}: made with the ledger {run.get('ledger')!r} in {run.get('worktree')!r}, not the default "
                    f"ledger in this repository")
        for field in ("fingerprint", "git_sha"):
            if not run.get(field) or str(run.get(field)) not in text:
                problem(f"{rel}: the README does not state the {field} {run.get(field)}")
        if run.get("fingerprint"):
            out["fingerprints"].add(run.get("fingerprint"))
        if run.get("git_sha"):
            out["git_shas"].add(run.get("git_sha"))
        check_ledger(rel, run, lines)
        interrupted = sigs.is_interrupted(run, lines)
        found, facts = [], {}
        if not interrupted and kind == "cell":
            try:
                found, facts = recompute_lab(rel, directory, run, name)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                found = [f"raw files unreadable: {type(exc).__name__}: {exc}"]
        elif not interrupted and kind == "combination":
            try:
                found, facts = recompute_matrix(rel, directory, run, name)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                found = [f"raw files unreadable: {type(exc).__name__}: {exc}"]
        row = attempt_rows.get(key)
        outcome = classify_outcome(rel, directory, run, row, found, interrupted)
        environment(out["environment"], directory, run, kind)
        if kind == "cell" and facts:
            out["lab_facts"][label] = facts
            out["restarts"][label] = restart_facts(directory, name, facts)
            for service, value in sorted((run.get("images") or {}).items()):
                out["images"][(label, service)] = (fmt(value.get("name")), fmt(value.get("id")))
            for scenario, status in sorted((facts.get("statuses") or {}).items()):
                out["lab"][(label, scenario)] = (fmt(status),)
            if "tables_equal" in facts:
                out["backup"][label] = ("yes" if facts["tables_equal"] else "no",)
            for scenario, (field, seconds) in sorted((facts.get("recovery") or {}).items()):
                out["recovery"][(label, scenario)] = (field, seconds)
            if outcome == "passed":
                out["passed_builds"].append((run.get("start") or "", run.get("end") or "", facts.get("built") or {}))
        elif kind == "combination" and facts:
            out["runtime"][label] = (name, "true" if run.get("race") is True else "false", facts["classify"],
                                     facts["bin"], facts["jars"])
        elif kind == "image check":
            pending_images.append((directory, run, rel, service, go_flag, label, outcome, found, interrupted))
        group = (kind, name)
        out["by_group"].setdefault(group, []).append((run.get("start") or "", number, outcome, rel, label))
        out["attempts"].append({"run": run, "outcome": outcome, "found": found, "group": group, "number": number})
        shown = {k: v for k, v in (facts or {}).items() if k not in ("statuses", "recovery", "built", "pg_command")}
        emit(f"{label:32} {outcome:18} {json.dumps(shown, sort_keys=True)}")
    built_ids = {}  # image name -> (id, end of the last passing lab attempt that built it)
    for _, end, builds in sorted(out["passed_builds"]):
        built_ids.update({name: (ident, end) for name, ident in builds.items()})
    for directory, run, rel, service, go_flag, label, outcome, found, interrupted in pending_images:
        extra = []
        image_facts = {}
        if not interrupted:
            try:
                extra, image_facts = recompute_image(rel, directory, run, service, go_flag, built_ids)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                extra = [f"raw files unreadable: {type(exc).__name__}: {exc}"]
            if extra:
                # The outcome was classified before the lab build ids were known. Reclassify with the image problems.
                if outcome == "passed":
                    problem(f"{rel}: recorded pass, but recomputed problems {extra[:6]}")
                    outcome = "failed"
                    for attempt in out["attempts"]:
                        if attempt["run"].get("label") == label:
                            attempt["outcome"] = outcome
                            attempt["found"] = extra
                    group = ("image check", image_key(service, go_flag))
                    out["by_group"][group] = [(*item[:2], outcome if item[4] == label else item[2], *item[3:])
                                              for item in out["by_group"][group]]
                # A failed, host-interference or interrupted check needs no passing record: its outcome and cause
                # were already decided from the run file and the failure record.
        if image_facts:
            out["images"][(label, service)] = (fmt(image_facts.get("name")), fmt(image_facts.get("id")))
            for row in run.get("other_images") or []:
                if isinstance(row, dict) and str(row.get("name") or "").startswith("fleetrelay-"):
                    role = row.get("role") or "dependency"
                    out["images"][(label, role)] = (fmt(row.get("name")), fmt(row.get("id")))
            out["image_rows"][label] = (service, "go" if go_flag else "java", fmt(image_facts.get("name")),
                                        fmt(image_facts.get("id")),
                                        "yes" if run.get("built_any_image") or run.get("built_images") else "no",
                                        outcome)
        if go_flag and service != "device-sim":
            metric_bodies.setdefault(service, {})[True] = directory / "metrics-body.txt"
        elif not go_flag and service != "device-sim":
            metric_bodies.setdefault(service, {})[False] = directory / "metrics-body.txt"
        if not interrupted:
            emit(f"{label:32} {outcome:18} {json.dumps(image_facts, sort_keys=True)}")
    for item in metrics_problems(metric_bodies):
        problem(item)
    out["summary"] = build_summary(out)
    return out


def unit_of(kind, name):
    """The unit the "latest attempt passes" rule applies to: the label without p3-6- and the attempt number."""
    return {"cell": name, "combination": f"rm-{name}", "image check": f"img-{name}"}[kind]


def expected_groups():
    return [("cell", name) for name in CELLS] + [("combination", name) for name in COMBINATIONS] + \
        [("image check", image_key(service, go)) for service, go in IMAGE_CHECKS]


def build_summary(out):
    """The --summary-json object (schema fleetrelay-phase3-summary/1), taken only from values derive() computed.

    main() adds ok and problems after the remaining checks."""
    def start_order(attempt):
        return attempt["run"].get("start") or "", attempt["run"].get("label") or ""

    cells = {}
    for kind, name in expected_groups():
        items = sorted(out["by_group"].get((kind, name), []))
        outcomes = {}
        for item in items:
            outcomes[item[2]] = outcomes.get(item[2], 0) + 1
        cells[unit_of(kind, name)] = {"attempts": len(items), "latest": items[-1][4] if items else None,
                                      "latest_outcome": items[-1][2] if items else None, "outcomes": outcomes}
    return {
        "schema": "fleetrelay-phase3-summary/1",
        "package": "P3-6",
        "fingerprints": sorted(out["fingerprints"]),
        "git_shas": sorted(out["git_shas"]),
        "attempts": [{"runner": a["run"].get("runner"), "label": a["run"].get("label"),
                      "cell": unit_of(*a["group"]), "number": a["number"], "start": a["run"].get("start"),
                      "verdict": a["run"].get("verdict"), "outcome": a["outcome"]}
                     for a in sorted(out["attempts"], key=start_order)],
        "cells": cells,
        "superseded": [{"runner": r.get("runner"), "label": r.get("label"), "start": r.get("start"),
                        "verdict": r.get("verdict")} for r in sorted(out["superseded"], key=lambda r: r.get("start") or "")],
        # One key per README table; values are the README cell texts (without the code backticks).
        "images": {f"{label} {service}": list(value) for (label, service), value in out["images"].items()},
        "lab_matrix": {f"{label} {scenario}": value[0] for (label, scenario), value in out["lab"].items()},
        "backup_comparison": {label: value[0] for label, value in out["backup"].items()},
        "runtime_matrix": {label: dict(zip(("combination", "race", "classify", "go_bin", "java_jars"), value))
                           for label, value in out["runtime"].items()},
        "image_checks": {label: dict(zip(("service", "set", "image", "id", "built", "verdict"), value))
                         for label, value in out["image_rows"].items()},
        "recovery_times": {f"{label} {scenario}": {"field": value[0], "seconds": value[1]}
                           for (label, scenario), value in out["recovery"].items()},
        "environment": {key: sorted(values) for key, values in out["environment"].items()},
    }


def check_groups(out):
    for kind, name in expected_groups():
        attempts = sorted(out["by_group"].get((kind, name), []))
        if not attempts:
            problem(f"README.md: {kind} {name}: no counted attempt")
            continue
        numbers = [item[1] for item in attempts]
        if numbers != list(range(1, len(attempts) + 1)):
            problem(f"README.md: {kind} {name}: attempt numbers {numbers} are not 1..n in start order")
        if attempts[-1][2] != "passed":
            problem(f"README.md: {kind} {name}: the latest counted attempt {attempts[-1][3]} is {attempts[-1][2]}")
        blocked = sum(1 for item in attempts if item[2] in ("interrupted", "host interference"))
        if blocked > 3:
            problem(f"README.md: {kind} {name}: more than three interrupted or host-interference attempts")


# --- package-doc blocks ------------------------------------------------------------------------------------------

def group_items(out, kind, name):
    return sorted(out["by_group"].get((kind, name), []))


def attempt_list(out, kind, names, prefix, suffix=""):
    """p3-6-<prefix>{a,b}<suffix>-1 when every unit has exactly attempt 1, else every label (with its outcome)."""
    groups = [group_items(out, kind, name) for name in names]
    if all(len(items) == 1 and items[0][1] == 1 for items in groups):
        inner = names[0] if len(names) == 1 else "{" + ",".join(names) + "}"
        return f"{PREFIX}{prefix}{inner}{suffix}-1"
    return ", ".join(item[4] if item[2] == "passed" else f"{item[4]} ({item[2]})"
                     for items in groups for item in items) or "none"


def latest_label(out, kind, name):
    items = group_items(out, kind, name)
    return items[-1][4] if items else None


def relation(java, go):
    if not java or not go:
        return "there is nothing to compare"
    if min(java) > max(go):
        return "every Java-dispatcher value is larger than every Go-dispatcher value"
    if max(java) < min(go):
        return "every Java-dispatcher value is smaller than every Go-dispatcher value"
    return "the Java-dispatcher and the Go-dispatcher values overlap"


def render_results(out):
    attempts = out["attempts"]
    counts = {}
    for attempt in attempts:
        counts[attempt["outcome"]] = counts.get(attempt["outcome"], 0) + 1
    units = expected_groups()
    latest_passed = sum(1 for kind, name in units
                        if group_items(out, kind, name) and group_items(out, kind, name)[-1][2] == "passed")
    if attempts and counts == {"passed": len(attempts)} and all(a["number"] == 1 for a in attempts):
        lead = (f"All {len(attempts)} counted attempts passed on their first attempt; no attempt failed, was "
                f"interrupted or was host interference")
    else:
        lead = (f"{len(attempts)} counted attempts: "
                + ", ".join(f"{value} {key}" for key, value in sorted(counts.items()))
                + f"; the latest attempt passed in {latest_passed} of the {len(units)} cells, combinations and "
                  f"image checks")
    shas = ", ".join(f"`{value}`" for value in sorted(out["git_shas"])) or "none"
    fingerprints = ", ".join(f"`{value}`" for value in sorted(out["fingerprints"])) or "none"
    superseded = len(out["superseded"])
    lines = [
        f"{lead}. They were made on git SHA {shas} with code fingerprint {fingerprints}. "
        + ("No attempt was superseded." if not superseded else
           f"{superseded} superseded attempt(s) are listed in the evidence README and are not counted."),
        "",
        "| what | attempts | result | evidence |",
        "|---|---|---|---|",
    ]
    base = f"../../evidence/{HERE.name}"
    for cell in CELLS:
        label = latest_label(out, "cell", cell)
        facts = out["lab_facts"].get(label) or {}
        statuses = facts.get("statuses") or {}
        passed = sum(1 for status in statuses.values() if status == "passed")
        tables = "seven tables equal" if facts.get("tables_equal") else "seven tables not equal"
        lines.append(f"| {CELL_TITLES[cell]} | {attempt_list(out, 'cell', [cell], '')} | "
                     f"{passed}/{len(statuses)} scenarios passed, {tables} | "
                     f"[lab-run/{label}]({base}/lab-run/{label}/run.json) |")
    pass_lines = sum(1 for name in COMBINATIONS
                     if (out["runtime"].get(latest_label(out, "combination", name)) or ("", "", ""))[2] == "PASS")
    lines.append(f"| runtime matrix, race-built Go services | {attempt_list(out, 'combination', list(COMBINATIONS), 'rm-')}"
                 f" | {pass_lines}/{len(COMBINATIONS)} PASS lines | [runtime-matrix/]({base}/runtime-matrix/) |")
    for title, go in (("Java image checks", False), ("Go image checks", True)):
        services = [service for service, flag in IMAGE_CHECKS if flag == go]
        rows = [out["image_rows"].get(latest_label(out, "image check", image_key(service, go))) or ()
                for service in services]
        passed = sum(1 for row in rows if len(row) == 6 and row[5] == "passed")
        built = sum(1 for row in rows if len(row) == 6 and row[4] == "yes")
        built_text = "no image built" if not built else f"{built} built an image"
        lines.append(f"| {title} | {attempt_list(out, 'image check', services, 'img-', '-go' if go else '')} | "
                     f"{passed}/{len(services)} passed, {built_text} | "
                     f"[service-image-check/]({base}/service-image-check/) |")
    by_name = {}
    for _, _, builds in sorted(out["passed_builds"]):
        for name, ident in builds.items():
            by_name.setdefault(name, []).append(ident)
    rebuilt = {name: ids for name, ids in by_name.items() if len(ids) > 1}
    same = sorted(name for name, ids in rebuilt.items() if len(set(ids)) != len(ids))
    lines += ["", f"{len(rebuilt)} image names were built by more than one passing lab attempt; "
              + ("every rebuild of a name got a new id." if not same else
                 f"{len(same)} of them got an id again that an earlier build had: {', '.join(same)}.")]
    return "\n".join(lines)


def event_text(event, count, missing="not found"):
    if event:
        return f"{event[2]} [{event[0]}]"
    return f"{missing} ({count} lines)" if count else missing


def restart_issues(facts):
    """Why a cell's events cannot be split: a missing value, or events out of order. Empty when the split holds."""
    issues = []
    if not facts["recovery"]:
        issues.append("no recovery_seconds")
    for name in ("pg", "lost", "ack"):
        if not facts[name]:
            issues.append(f"not exactly one {name} line ({facts['count'][name]} found)")
    if facts["pg"] and facts["lost"] and not facts["pg"][1] < facts["lost"][1]:
        issues.append("the leadership loss is not after the crash recovery start")
    if facts["lost"] and facts["ack"] and not facts["lost"][1] < facts["ack"][1]:
        issues.append("the acknowledgement is not after the leadership loss")
    if facts["dispatcher"] == JAVA:
        tomcat = facts["tomcat"]
        if not tomcat:
            issues.append("no Tomcat start after the leadership loss")
        elif facts["lost"] and facts["ack"] and \
                not facts["lost"][1] - 1 < tomcat[1] <= facts["ack"][1]:
            issues.append(f"the Tomcat start {tomcat[2]} [{tomcat[0]}] is not between the leadership loss and the "
                          "acknowledgement (to the second)")
    return issues


def render_restarts(out):
    lines = [
        f"Scenario `{PG_SCENARIO}`, latest attempt of each cell. Times are UTC from that attempt's "
        "`raw/reliability-compose.log`, with the log line number in brackets; the Java dispatcher's Tomcat line has "
        "second resolution. \"Lost to acknowledged\" runs from the dispatcher's "
        f"`{LEADERSHIP_LOST}` line to the device's `command acknowledged` line for the scenario's command; \"rest\" "
        "is `recovery_seconds` minus that interval.",
        "",
        "| Label | Dispatcher | recovery_seconds | PostgreSQL crash recovery starts | Leadership lost | "
        "Tomcat starts again | Command acknowledged | Lost to acknowledged (s) | Rest (s) |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    values = {side: {"recovery": [], "interval": [], "rest": []} for side in (GO, JAVA)}
    single_lost, named = [], {GO: [], JAVA: []}
    complete = True
    for cell in CELLS:
        label = latest_label(out, "cell", cell)
        facts = out["restarts"].get(label)
        if not facts:
            lines.append(f"| {label} | | | | | | | | |")
            complete = False
            continue
        for issue in restart_issues(facts):
            problem(f"{label}: dispatcher restart split: {issue}")
            complete = False
        dispatcher = facts["dispatcher"]
        interval = rest = ""
        if facts["lost"] and facts["ack"]:
            span = facts["ack"][1] - facts["lost"][1]
            interval = f"{span:.3f}"
            values[dispatcher]["interval"].append(span)
            if facts["recovery"]:
                rest = f"{float(facts['recovery']) - span:.3f}"
                values[dispatcher]["rest"].append(float(facts["recovery"]) - span)
        if facts["recovery"]:
            values[dispatcher]["recovery"].append(float(facts["recovery"]))
            named[dispatcher].append(f"{facts['recovery']} ({label})")
        single_lost.append(facts["count"]["lost"] == 1)
        tomcat = event_text(facts["tomcat"], 0) if dispatcher == JAVA else "not logged"
        lines.append(f"| {label} | {'Java' if dispatcher == JAVA else 'Go'} | {facts['recovery']} | "
                     f"{event_text(facts['pg'], facts['count']['pg'])} | "
                     f"{event_text(facts['lost'], facts['count']['lost'])} | {tomcat} | "
                     f"{event_text(facts['ack'], facts['count']['ack'])} | {interval} | {rest} |")
    java_intervals = ", ".join(f"{v:.3f}" for v in values[JAVA]["interval"]) or "none"
    go_intervals = ", ".join(f"{v:.3f}" for v in values[GO]["interval"]) or "none"
    recovery_relation = relation(values[JAVA]["recovery"], values[GO]["recovery"])
    interval_relation = relation(values[JAVA]["interval"], values[GO]["interval"])
    rests = values[GO]["rest"] + values[JAVA]["rest"]
    if not complete:
        lines += ["", "- The events above are incomplete or out of order, so the dispatchers are not compared."]
        return "\n".join(lines)
    lines += [
        "",
        "- Leadership-lost lines: " + ("exactly one in every cell's compose log." if all(single_lost) and single_lost
                                       else "not exactly one in every cell's compose log."),
        f"- `recovery_seconds`: Java dispatcher {', '.join(named[JAVA]) or 'none'}; Go dispatcher "
        f"{', '.join(named[GO]) or 'none'}. {recovery_relation[0].upper() + recovery_relation[1:]}.",
        f"- Lost to acknowledged: Java dispatcher {java_intervals}; Go dispatcher {go_intervals}. "
        f"{interval_relation[0].upper() + interval_relation[1:]}.",
        "- Rest: " + (f"{min(rests):.3f} to {max(rests):.3f} s across the {len(rests)} cells." if rests else "none."),
    ]
    larger = "every Java-dispatcher value is larger than every Go-dispatcher value"
    if recovery_relation == larger and interval_relation == larger and \
            values[JAVA]["rest"] and values[GO]["rest"] and max(values[JAVA]["rest"]) <= max(values[GO]["rest"]):
        lines.append("- The Java-dispatcher cells' longer `recovery_seconds` lies in the interval from the leadership "
                     "loss to the acknowledgement, which holds the dispatcher's restart: no Java-dispatcher rest is "
                     "longer than the longest Go-dispatcher rest.")
    else:
        lines.append("- The split does not place the difference between the dispatchers in the interval from the "
                     "leadership loss to the acknowledgement alone.")
    return "\n".join(lines)


def doc_blocks(out):
    return {"results": render_results(out), "dispatcher-restart": render_restarts(out)}


def doc_block(doc, name):
    start, end = f"<!-- {name}-start -->", f"<!-- {name}-end -->"
    if doc.count(start) != 1 or doc.count(end) != 1 or doc.index(start) > doc.index(end):
        return None
    return doc[doc.index(start) + len(start):doc.index(end)].strip()


def check_doc(doc, out):
    for line in table_lines("Recovery times"):
        if line not in doc:
            problem(f"{DOC.name}: lacks the README Recovery times row {line!r}")
    for name, want in doc_blocks(out).items():
        have = doc_block(doc, name)
        if have is None:
            problem(f"{DOC.name}: no single <!-- {name}-start --> ... <!-- {name}-end --> block")
        elif have != want.strip():
            first = next((i for i, (a, b) in enumerate(zip(have.splitlines(), want.splitlines())) if a != b),
                         min(len(have.splitlines()), len(want.splitlines())))
            got = (have.splitlines() + [""])[first]
            expected = (want.splitlines() + [""])[first]
            problem(f"{DOC.name}: the {name} block differs from the raw files at its line {first + 1}: "
                    f"{got!r}, the raw files give {expected!r}")


def main(argv=None):
    global QUIET
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--summary-json", action="store_true",
                        help="print the summary JSON object instead of the per-attempt lines")
    args = parser.parse_args(argv)
    QUIET = args.summary_json
    problems.clear()
    text, tables = readme_tables()
    attempt_rows = {(row[0], row[1], row[2]): row for row in tables.get("Attempts", []) if len(row) >= 6}
    superseded_rows = {(row[0], row[1], row[2]): row for row in tables.get("Superseded attempts", []) if len(row) >= 5}
    out = derive(text, attempt_rows, superseded_rows)
    for key in attempt_rows:
        if key not in out["seen"]:
            problem(f"README.md: lists {key} but no such counted attempt is published")
    for key in superseded_rows:
        if key not in out["seen_superseded"]:
            problem(f"README.md: lists superseded {key} but it is not under superseded/")
    compare({(row[0], row[1]): (row[2], row[3]) for row in tables.get("Images", []) if len(row) >= 4},
            out["images"], "image")
    compare({(row[0], row[1]): (row[2],) for row in tables.get("Lab matrix", []) if len(row) >= 3},
            out["lab"], "lab matrix")
    compare({row[0]: (row[1],) for row in tables.get("Backup comparison", []) if len(row) >= 2},
            out["backup"], "backup")
    compare({row[0]: tuple(row[1:6]) for row in tables.get("Runtime matrix", []) if len(row) >= 6},
            out["runtime"], "runtime matrix")
    compare({row[0]: tuple(row[1:7]) for row in tables.get("Image checks", []) if len(row) >= 7},
            out["image_rows"], "image check")
    compare({(row[0], row[1]): (row[2], row[3]) for row in tables.get("Recovery times", []) if len(row) >= 4},
            out["recovery"], "recovery")
    for key, values in sorted(out["environment"].items()):
        if len(values) != 1:
            problem(f"README.md: the counted attempts record {len(values)} different {key} values {sorted(values)}")
    compare({row[0]: (row[1],) for row in tables.get("Environment", []) if len(row) >= 2},
            {key: (next(iter(values)),) for key, values in out["environment"].items() if len(values) == 1},
            "environment")
    doc = DOC.read_text() if DOC.is_file() else ""
    if not DOC.is_file():
        problem(f"{DOC.name}: missing")
    check_doc(doc, out)
    if len(out["fingerprints"]) != 1:
        problem(f"README.md: counted attempts carry {len(out['fingerprints'])} different fingerprints")
    if len(out["git_shas"]) != 1:
        problem(f"README.md: counted attempts carry {len(out['git_shas'])} different git SHAs")
    check_groups(out)
    stream = sys.stderr if args.summary_json else sys.stdout
    for item in problems:
        print("PROBLEM:", item, file=stream)
    counted = sum(len(value) for value in out["by_group"].values())
    print(f"check.py: {counted} counted attempt(s), {len(problems)} problem(s)", file=stream)
    if args.summary_json:
        summary = dict(out["summary"], ok=not problems, problems=list(problems))
        json.dump(summary, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
