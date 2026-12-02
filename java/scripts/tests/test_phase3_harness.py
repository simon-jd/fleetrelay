"""Unit tests for the phase-3 harness: labkit, lab-run, lab-failover, console-e2e, lab_signatures, evidence-complete,
publish, go-bin --race, runtime-matrix --race, service-image-check records and the carry-overs. No Docker; every lock,
ledger and output path is temporary."""
import copy
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import scriptload

harness = scriptload.load("harness", os.path.join(scriptload.SCRIPTS, "harness.py"))
labkit = scriptload.load("labkit", os.path.join(scriptload.SCRIPTS, "labkit.py"))
sigs = scriptload.load("lab_signatures", os.path.join(scriptload.SCRIPTS, "lab_signatures.py"))
lab_run = scriptload.script("lab-run")
failover = scriptload.script("lab-failover")
console = scriptload.script("console-e2e")
complete = scriptload.script("evidence-complete")
go_bin = scriptload.script("go-bin")
matrix = scriptload.script("runtime-matrix")
wsprobe_diff = scriptload.script("wsprobe-diff")
redis_diff = scriptload.script("gateway-redis-diff")
REPO = pathlib.Path(scriptload.REPO)
NAMES = ["frjtestacct", "frjtesthost"]


def git_repo(path):
    """A temporary repository with one commit (HEAD must resolve)."""
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=unit", "-c", "user.email=unit@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    return path


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


# --- labkit -----------------------------------------------------------------------------------------------------

class FingerprintTest(TempCase):
    def test_excludes_docs_and_root_readme_and_changes_with_any_other_file(self):
        root = git_repo(self.tmp / "repo")
        (root / "docs").mkdir()
        (root / "java").mkdir()
        (root / "docs/a.md").write_text("one\n")
        (root / "README.md").write_text("readme\n")
        (root / "java/README.md").write_text("module readme\n")
        (root / "java/A.java").write_text("class A {}\n")
        first = labkit.fingerprint(root)
        (root / "docs/a.md").write_text("two\n")
        (root / "README.md").write_text("changed\n")
        (root / "docs/new.json").write_text("{}\n")
        self.assertEqual(labkit.fingerprint(root), first)
        (root / "java/README.md").write_text("module readme changed\n")
        second = labkit.fingerprint(root)
        self.assertNotEqual(second, first)
        (root / "java/B.java").write_text("class B {}\n")
        self.assertNotEqual(labkit.fingerprint(root), second)
        self.assertNotIn("docs/a.md", labkit.fingerprint_paths(root))
        self.assertIn("java/README.md", labkit.fingerprint_paths(root))

    def test_ignored_and_deleted_files_do_not_count(self):
        root = git_repo(self.tmp / "repo")
        (root / ".gitignore").write_text("build/\n")
        (root / "a.txt").write_text("a\n")
        subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
        first = labkit.fingerprint(root)
        (root / "build").mkdir()
        (root / "build/x").write_text("ignored\n")
        self.assertEqual(labkit.fingerprint(root), first)
        (root / "a.txt").unlink()
        self.assertNotEqual(labkit.fingerprint(root), first)


class LedgerRulesTest(TempCase):
    def test_default_ledger_does_not_follow_a_changed_home(self):
        before = labkit.default_ledger()
        with mock.patch.dict(os.environ, {"HOME": str(self.tmp)}):
            self.assertEqual(labkit.default_ledger(), before)
            self.assertNotIn(str(self.tmp), str(labkit.default_ledger()))
        self.assertTrue(str(before).endswith(".local/state/frj-docker-lab/attempts.jsonl"))

    def test_p3_labels_refuse_another_ledger(self):
        with self.assertRaises(labkit.SetupError):
            labkit.resolve_ledger("p3-1-x", self.tmp / "l.jsonl", env={})
        with self.assertRaises(labkit.SetupError):
            labkit.resolve_ledger("p3-1-x", None, env={"FRJ_LAB_LEDGER": str(self.tmp / "l.jsonl")})
        self.assertEqual(labkit.resolve_ledger("p3-1-x", None, env={}), labkit.default_ledger())
        self.assertEqual(labkit.resolve_ledger("unit-x", self.tmp / "l.jsonl", env={}), self.tmp / "l.jsonl")
        self.assertEqual(labkit.resolve_ledger("unit-x", None, env={"FRJ_LAB_LEDGER": "/x/y"}), pathlib.Path("/x/y"))

    def test_p3_label_already_in_the_ledger_is_refused(self):
        ledger = self.tmp / "l.jsonl"
        labkit.ledger_start(ledger, {"event": "start", "runner": "lab-run", "label": "p3-1-a", "start": "t"})
        with self.assertRaises(labkit.SetupError):
            labkit.ledger_start(ledger, {"event": "start", "runner": "lab-failover", "label": "p3-1-a", "start": "u"})
        labkit.ledger_start(ledger, {"event": "start", "runner": "lab-run", "label": "unit-a", "start": "t"})
        labkit.ledger_start(ledger, {"event": "start", "runner": "lab-run", "label": "unit-a", "start": "u"})
        self.assertEqual(len(labkit.read_ledger(ledger)), 3)

    def test_p3_output_outside_build_runner_and_used_directories_are_refused(self):
        root = self.tmp
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "lab-run", "p3-1-a", self.tmp / "elsewhere")
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "lab-run", "p3-1-a", root / "build" / "lab-failover" / "p3-1-a")
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "lab-run", "p3-1-a", root / "build" / "lab-run")
        labkit.check_out_dir(root, "lab-run", "p3-1-a", root / "build" / "lab-run" / "p3-1-a")
        used = self.tmp / "used"
        used.mkdir()
        (used / "result.json").write_text("{}")
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "runtime-matrix", "unit-a", used)

    def test_p3_rules_through_the_runner_functions(self):
        args = lab_run.parser().parse_args(["--label", "p3-1-unit", "--image-set", "go", "--ledger",
                                            str(self.tmp / "l.jsonl"), "--lock", str(self.tmp / "lock")])
        self.assertEqual(lab_run.run(args, root=self.tmp), 2)
        with mock.patch.dict(os.environ, {"FRJ_LAB_LEDGER": str(self.tmp / "l.jsonl")}):
            args = lab_run.parser().parse_args(["--label", "p3-1-unit", "--image-set", "go"])
            self.assertEqual(lab_run.run(args, root=self.tmp), 2)
        args = lab_run.parser().parse_args(["--label", "p3-1-unit", "--image-set", "go", "--out", str(self.tmp / "o")])
        self.assertEqual(lab_run.run(args, root=self.tmp), 2)
        self.assertFalse((self.tmp / "o").exists())
        self.assertFalse((self.tmp / "l.jsonl").exists())


class HostLockTest(TempCase):
    def test_second_holder_waits_and_gives_up_after_the_timeout(self):
        path = self.tmp / "lock"
        with labkit.host_lock(path, 1):
            started = time.monotonic()
            with self.assertRaises(labkit.SetupError):
                with labkit.host_lock(path, 0.6, poll_s=0.05):
                    pass
            self.assertGreaterEqual(time.monotonic() - started, 0.55)
        with labkit.host_lock(path, 0.1):
            pass


class RunAttemptTest(TempCase):
    def setUp(self):
        super().setUp()
        self.root = git_repo(self.tmp / "repo")
        (self.root / "a.txt").write_text("a\n")
        self.ledger = self.tmp / "ledger.jsonl"

    def attempt(self, label="unit-a"):
        return labkit.Attempt("lab-run", label, self.tmp / "out" / label, self.root, self.ledger)

    def test_pass_writes_incomplete_first_then_passed_and_two_ledger_lines(self):
        seen = {}

        def body(attempt):
            seen["during"] = json.loads(attempt.path.read_text())["verdict"]
            return 0

        a = self.attempt()
        self.assertEqual(labkit.run_attempt(a, body, lambda _a: [], self.tmp / "lock", 5), 0)
        self.assertEqual(seen["during"], "incomplete")
        record = json.loads(a.path.read_text())
        self.assertEqual(record["verdict"], "passed")
        self.assertEqual(record["fingerprint"], labkit.fingerprint(self.root))
        self.assertIn("git_sha", record)
        self.assertIn("git_status", record)
        lines = labkit.read_ledger(self.ledger)
        self.assertEqual([l["event"] for l in lines], ["start", "end"])
        self.assertEqual(lines[0]["start"], record["start"])
        self.assertEqual(lines[1]["exit_code"], 0)

    def test_failed_step_is_recorded_before_cleanup_and_residue_turns_a_pass_into_exit_2(self):
        observed = {}

        def body(attempt):
            with attempt.stage("lab", attempt.out / "lab.log"):
                raise labkit.CheckFailed("scenario failed")

        def cleanup(attempt):
            observed["at_cleanup"] = json.loads(attempt.path.read_text())
            return []

        a = self.attempt()
        self.assertEqual(labkit.run_attempt(a, body, cleanup, None), 1)
        self.assertEqual(observed["at_cleanup"]["verdict"], "failed")
        self.assertEqual(observed["at_cleanup"]["failure"]["step"], "lab")
        self.assertEqual(observed["at_cleanup"]["failure"]["output"], "lab.log")
        b = self.attempt("unit-b")
        self.assertEqual(labkit.run_attempt(b, lambda _a: 0, lambda _a: ["containers left: x"], None), 2)
        record = json.loads(b.path.read_text())
        self.assertEqual(record["failure"]["step"], "residual-check")
        self.assertEqual(record["verdict"], "error")


# --- lab-run ----------------------------------------------------------------------------------------------------

IDS = {"fleetrelay-lab-control-api:candidate": "sha256:api", "fleetrelay-lab-dispatcher:candidate": "sha256:disp",
       "fleetrelay-lab-stream-gateway:candidate": "sha256:gw", "fleetrelay-lab-device-sim:candidate": "sha256:sim"}
IMAGES = lab_run.selected_images(lab_run.parse_selection("go", []))


def reliability():
    inventory = {t: '{"rows":1,"md5":"x"}' for t in lab_run.TABLES}
    records = [{"scenario": name, "status": "passed"} for name in lab_run.SCENARIOS]
    records[0]["runtime"] = {"control-api": {"image_id": "sha256:api"}, "dispatcher": {"image_id": "sha256:disp"},
                             "gateway-a": {"image_id": "sha256:gw"}, "gateway-b": {"image_id": "sha256:gw"},
                             "device-1": {"image_id": "sha256:sim"}}
    records[6].update(before=dict(inventory), after=dict(inventory))
    return records


class LabRunDecisionTest(unittest.TestCase):
    def test_selection_and_build_jobs(self):
        sel = lab_run.parse_selection("go", ["gateway-b=java"])
        self.assertEqual(lab_run.selected_images(sel)["gateway-b"], "fleetrelay-java-stream-gateway:candidate")
        self.assertEqual(lab_run.selected_images(sel)["gateway-a"], "fleetrelay-lab-stream-gateway:candidate")
        self.assertIn(("stream-gateway", "java"), lab_run.build_jobs(sel))
        self.assertIn(("stream-gateway", "go"), lab_run.build_jobs(sel))
        with self.assertRaises(SystemExit):
            lab_run.parse_selection("go", ["gateway-c=java"])

    def test_passing_fixture(self):
        self.assertEqual(lab_run.evaluate(0, reliability(), IMAGES, IDS, []), [])

    def test_failures(self):
        records = reliability()
        cases = {
            "missing scenario": (0, records[:-1]),
            "failed scenario": (0, [dict(r, status="failed") if r["scenario"] == "redis_pause_and_recovery" else r
                                    for r in records]),
            "lab exit": (1, records),
        }
        table = copy.deepcopy(records)
        table[6]["after"] = dict(table[6]["after"], outbox='{"rows":2,"md5":"y"}')
        cases["table mismatch"] = (0, table)
        fewer = copy.deepcopy(records)
        del fewer[6]["before"]["outbox"], fewer[6]["after"]["outbox"]
        cases["six tables"] = (0, fewer)
        wrong = copy.deepcopy(records)
        wrong[0]["runtime"]["gateway-b"]["image_id"] = "sha256:other"
        cases["wrong runtime id"] = (0, wrong)
        duplicated = records + [records[1]]
        cases["duplicated scenario"] = (0, duplicated)
        for name, (code, recs) in cases.items():
            with self.subTest(name):
                self.assertTrue(lab_run.evaluate(code, recs, IMAGES, IDS, []), name)
        self.assertTrue(lab_run.evaluate(0, None, IMAGES, IDS, []))

    def test_container_running_an_unrecorded_image_id_fails(self):
        containers = [{"container": "frj-u-gateway-a-1", "image": "fleetrelay-lab-stream-gateway:candidate",
                       "id": "sha256:gw"},
                      {"container": "frj-u-device-crash-1", "image": "fleetrelay-lab-device-sim:candidate",
                       "id": "sha256:retagged"},
                      {"container": "frj-u-postgres-1", "image": "postgres:17.6-alpine", "id": "sha256:pg"}]
        problems = labkit.provenance_mismatches(IDS, dict(IDS), dict(IDS), containers)
        self.assertEqual(len(problems), 1)
        self.assertEqual(problems[0]["container"], "frj-u-device-crash-1")
        self.assertTrue(lab_run.evaluate(0, reliability(), IMAGES, IDS, problems))
        unknown = [{"container": "c", "image": "fleetrelay-lab-web:candidate", "id": "sha256:w"}]
        self.assertTrue(labkit.provenance_mismatches(IDS, dict(IDS), dict(IDS), unknown))
        retag = dict(IDS, **{"fleetrelay-lab-dispatcher:candidate": "sha256:new"})
        self.assertTrue(labkit.provenance_mismatches(IDS, dict(IDS), retag, []))
        self.assertTrue(labkit.provenance_mismatches(IDS, None, dict(IDS), []))
        self.assertEqual(labkit.provenance_mismatches(IDS, dict(IDS), dict(IDS), containers[:1]), [])


# --- lab-failover -----------------------------------------------------------------------------------------------

def failover_data():
    """A passing failover: gateway-a (devices 1 and 3) killed at t=100, devices 2 and 4 already on gateway-b."""
    sessions = []
    for n, gw in ((1, "gateway-a"), (2, "gateway-b"), (3, "gateway-a"), (4, "gateway-b")):
        sessions.append({"device_id": f"lab-device-{n}", "gateway_id": gw, "session_generation": 1,
                         "started_epoch": 10.0})
    sessions += [{"device_id": "lab-device-1", "gateway_id": "gateway-b", "session_generation": 2,
                  "started_epoch": 102.0},
                 {"device_id": "lab-device-3", "gateway_id": "gateway-b", "session_generation": 2,
                  "started_epoch": 103.0}]
    subs, commands, attempts = [], {}, {}
    plan = [  # (device, accept time, attempt targets, updated)
        ("lab-device-1", 99.0, ["gateway-a", "gateway-b"], 104.0),   # kind 1 by attempts
        ("lab-device-2", 99.2, ["gateway-b"], 99.5),                 # on the surviving gateway: never crosses
        ("lab-device-3", 99.4, ["gateway-b"], 105.0),                # kind 1 by finishing after the move
        ("lab-device-4", 99.6, ["gateway-b"], 99.8),
        ("lab-device-1", 101.0, ["gateway-b"], 104.5),               # kind 2: before device-1 moved
        ("lab-device-2", 101.5, ["gateway-b"], 101.7),               # after the kill, device never on the killed one
        ("lab-device-3", 104.0, ["gateway-b"], 104.2),               # after device-3 moved
    ]
    effects = {f"lab-device-{n}": 0 for n in range(1, 5)}
    executed = {f"lab-device-{n}": {} for n in range(1, 5)}
    for seq, (device, accepted, targets, updated) in enumerate(plan):
        cid = f"00000000-0000-0000-0000-{seq:012d}"
        subs.append({"seq": seq, "device": device, "status": 201, "accepted": True, "command_id": cid,
                     "accept_epoch": accepted})
        commands[cid] = {"status": "SUCCEEDED", "updated_epoch": updated, "created_epoch": accepted}
        attempts[cid] = [{"attempt": i + 1, "target_gateway_id": t} for i, t in enumerate(targets)]
        effects[device] += 1
        executed[device][cid] = {"result": "ACK_RESULT_SUCCEEDED"}
    before = {d: {"executed": {"old": {}}, "simulated_effects": 5} for d in effects}
    after = {d: {"executed": dict(executed[d], old={}), "simulated_effects": 5 + effects[d]} for d in effects}
    return {"n": len(subs), "submissions": subs, "commands": commands, "attempts": attempts, "sessions": sessions,
            "kill": {"epoch": 100.0, "gateway": "gateway-a", "surviving": "gateway-b"},
            "sessions_at_kill": {"lab-device-1": {"gateway_id": "gateway-a"}, "lab-device-2": {"gateway_id": "gateway-b"},
                                 "lab-device-3": {"gateway_id": "gateway-a"}, "lab-device-4": {"gateway_id": "gateway-b"}},
            "journals_before": before, "journals_after": after, "move": {"timed_out": False},
            "provenance_mismatches": []}


class FailoverDecisionTest(unittest.TestCase):
    def test_passing_fixture_counts_both_kinds(self):
        decision = failover.decide(failover_data())
        self.assertEqual(decision["problems"], [])
        self.assertEqual(decision["kind1"], 2)
        self.assertEqual(decision["kind2"], 1)

    def mutate(self, fn):
        data = failover_data()
        fn(data)
        return failover.decide(data)

    def test_failing_fixtures(self):
        def rejected(d):
            d["submissions"].append({"seq": 9, "device": "lab-device-4", "status": 409, "accepted": False,
                                     "command_id": None, "accept_epoch": 106.0, "error": "conflict"})
            d["n"] += 1

        def no_crossing(d):
            # only commands of devices that were on the surviving gateway, and of device-3 after its move
            keep = [s for s in d["submissions"] if s["device"] in ("lab-device-2", "lab-device-4")
                    or s["accept_epoch"] > 103.5]
            d["submissions"] = keep
            d["n"] = len(keep)

        def move_timeout(d):
            d["sessions"] = [s for s in d["sessions"] if not (s["device_id"] == "lab-device-3"
                                                               and s["session_generation"] == 2)]
            d["move"] = {"timed_out": True}

        def twice(d):
            d["journals_after"]["lab-device-1"]["simulated_effects"] += 1

        def missing(d):
            cid = d["submissions"][0]["command_id"]
            del d["journals_after"]["lab-device-1"]["executed"][cid]

        def not_succeeded(d):
            d["commands"][d["submissions"][3]["command_id"]]["status"] = "EXPIRED"

        def stayed(d):
            d["sessions"].append({"device_id": "lab-device-3", "gateway_id": "gateway-a", "session_generation": 3,
                                  "started_epoch": 106.0})

        def provenance(d):
            d["provenance_mismatches"] = [{"container": "frj-u-gateway-b-1", "expected": "sha256:gw",
                                           "actual": "sha256:other"}]

        for name, fn in (("rejected submission", rejected), ("no crossing", no_crossing),
                         ("move timeout", move_timeout), ("effect counted twice", twice),
                         ("missing from executed", missing), ("not succeeded", not_succeeded),
                         ("session stayed on the killed gateway", stayed), ("other image id", provenance)):
            with self.subTest(name):
                decision = self.mutate(fn)
                self.assertTrue(decision["problems"], name)
        self.assertEqual(self.mutate(no_crossing)["kind1"] + self.mutate(no_crossing)["kind2"], 0)

    def test_rebuild_from_the_raw_files_gives_the_same_decision(self):
        data = failover_data()
        subs = []
        for sub in data["submissions"]:
            cid = sub["command_id"]
            subs.append(dict(sub, terminal_status=data["commands"][cid]["status"],
                             updated_epoch=data["commands"][cid]["updated_epoch"],
                             created_epoch=data["commands"][cid]["created_epoch"], attempts=data["attempts"][cid]))
        run = {"n": data["n"], "kill": data["kill"], "move": data["move"], "images": {}, "provenance": {
            "tags_at_start": {}, "tags_before_cleanup": {}, "containers": []}}
        rebuilt = failover.rebuild(run, subs, data["sessions"], data["sessions_at_kill"], data["journals_before"],
                                   data["journals_after"])
        self.assertEqual(failover.decide(rebuilt), failover.decide(data))
        run["provenance"]["containers"] = [{"container": "c", "image": "fleetrelay-lab-x:candidate", "id": "sha256:y"}]
        self.assertTrue(failover.decide(failover.rebuild(run, subs, data["sessions"], data["sessions_at_kill"],
                                                         data["journals_before"], data["journals_after"]))["problems"])

    def test_a_journal_not_written_yet_reads_as_empty_and_other_errors_fail(self):
        lab = failover.Lab("frj-unit", REPO, {})
        replies = {"missing": (1, "", "cat: can't open '/var/lib/fleetrelay/device-1.json': No such file or directory"),
                   "broken": (1, "", "service \"device-1\" is not running"),
                   "ok": (0, '{"executed": {"a": {}}, "simulated_effects": 1}', "")}
        for name, reply in replies.items():
            with self.subTest(name), mock.patch.object(failover.labkit, "capture", return_value=reply):
                if name == "broken":
                    with self.assertRaises(failover.labkit.SetupError):
                        lab.journal(1)
                    continue
                journal = lab.journal(1)
                self.assertEqual(journal["simulated_effects"], 0 if name == "missing" else 1)
                self.assertEqual(journal.get("missing", False), name == "missing")

    def test_device_on_the_surviving_gateway_does_not_count_as_kind_1(self):
        # Device 2 was on gateway-b (the survivor) before the kill. Its command finished late and was attempted on
        # gateway-a and then gateway-b; a rule not tied to the killed gateway would count it.
        data = failover_data()
        sub = next(s for s in data["submissions"] if s["device"] == "lab-device-2")
        data["commands"][sub["command_id"]]["updated_epoch"] = 110.0
        data["attempts"][sub["command_id"]] = [{"attempt": 1, "target_gateway_id": "gateway-a"},
                                               {"attempt": 2, "target_gateway_id": "gateway-b"}]
        crossed = failover.classify(data)
        self.assertNotIn(sub["command_id"], crossed["kind1"] + crossed["kind2"])
        self.assertEqual(len(crossed["kind1"]), 2)


# --- console-e2e ------------------------------------------------------------------------------------------------

class ConsoleTest(TempCase):
    def test_override_pins_every_application_image_and_the_console(self):
        go = console.images_for("go")
        java = console.images_for("java")
        self.assertEqual(go["web"], "fleetrelay-lab-web:candidate")
        self.assertEqual(java["web"], "fleetrelay-lab-web:candidate")
        self.assertEqual(go["device-sim-floor-3"], "fleetrelay-lab-device-sim:candidate")
        self.assertEqual(java["gateway-b"], "fleetrelay-java-stream-gateway:candidate")
        self.assertTrue(all(v.startswith("fleetrelay-") for v in java.values()))
        text = console.override_text(java)
        for service in console.APP_IMAGE_OF:
            self.assertIn(f"  {service}:\n    image: {java[service]}\n", text)

    def test_published_ports_and_busy_port(self):
        config = {"services": {"web": {"ports": [{"published": "13000", "target": 80}]},
                               "otel-collector": {"ports": []},
                               "gateway-a": {"ports": [{"published": "18081"}, {"published": "19090"}]}}}
        self.assertEqual(console.published_ports(config), [13000, 18081, 19090])
        held = socket.socket()
        held.bind(("0.0.0.0", 0))
        held.listen(1)
        try:
            self.assertFalse(console.port_free(held.getsockname()[1]))
        finally:
            held.close()

    def test_evaluate(self):
        ok = {"index": {"ok": True}, "assets": {"ok": True}, "healthz": {"ok": True}, "devices": {"ok": True}}
        probes = {"go": {"exit_code": 0, "stdout": "ws_terminal_status=SUCCEEDED\n"},
                  "java": {"exit_code": 0, "stdout": "x\nws_terminal_status=SUCCEEDED\n"}}
        self.assertEqual(console.evaluate(ok, probes, []), [])
        self.assertTrue(console.evaluate(dict(ok, healthz={"ok": False, "detail": "502"}), probes, []))
        self.assertTrue(console.evaluate(ok, dict(probes, java={"exit_code": 1, "stdout": ""}), []))
        self.assertTrue(console.evaluate(ok, dict(probes, go={"exit_code": 0, "stdout": "ws_terminal_status=FAILED"}), []))
        self.assertTrue(console.evaluate(ok, {"go": probes["go"]}, []))
        self.assertTrue(console.evaluate(ok, probes, [{"container": "web", "expected": "a", "actual": "b"}]))

    def test_judge_recomputes_each_check_from_the_raw_values(self):
        raw = {"index": {"status": 200, "bytes": 5, "built_read_exit": 0},
               "assets": {"assets": [{"ref": "/a.js", "status": 200, "bytes": 10}]},
               "healthz": {"status": 200}, "devices": {"status": 200, "online": console.FLOOR_DEVICES}}
        judged = console.judge(raw, b"<html", b"<html")
        self.assertTrue(all(v["ok"] for v in judged.values()), judged)
        self.assertFalse(console.judge(raw, b"<html", b"<HTML")["index"]["ok"])
        self.assertFalse(console.judge(raw, b"<html", None)["index"]["ok"])
        self.assertFalse(console.judge(dict(raw, assets={"assets": []}), b"x", b"x")["assets"]["ok"])
        self.assertFalse(console.judge(dict(raw, assets={"assets": [{"status": 404, "bytes": 3}]}), b"x", b"x")
                         ["assets"]["ok"])
        self.assertFalse(console.judge(dict(raw, devices={"status": 200, "online": ["vacuum-floor-1"]}), b"x", b"x")
                         ["devices"]["ok"])
        self.assertFalse(console.judge(dict(raw, healthz={"status": 502}), b"x", b"x")["healthz"]["ok"])
        self.assertEqual(console.probe_result("ws_terminal_status=SUCCEEDED\n\n--- stderr ---\nnoise", 0)["stdout"],
                         "ws_terminal_status=SUCCEEDED\n")

    def test_asset_parser_finds_scripts_and_stylesheets(self):
        parser = console.Assets()
        parser.feed('<script type="module" src="/assets/index-1.js"></script><link rel="stylesheet" '
                    'href="/assets/index-2.css"><link rel="icon" href="/favicon.svg">')
        self.assertEqual(parser.refs, ["/assets/index-1.js", "/assets/index-2.css"])


# --- lab_signatures ---------------------------------------------------------------------------------------------

class SignaturesTest(TempCase):
    def attempt(self, failure, files=None):
        d = self.tmp / f"a{len(list(self.tmp.iterdir()))}"
        d.mkdir()
        record = {"runner": "lab-run", "label": "u", "verdict": "failed" if failure else "passed", "failure": failure}
        (d / "run.json").write_text(json.dumps(record, indent=2))
        for name, text in (files or {}).items():
            (d / name).parent.mkdir(parents=True, exist_ok=True)
            (d / name).write_text(text)
        return d

    def test_every_signature_is_found_in_a_failure_record(self):
        samples = {
            "host-port-in-use": "Error: bind: address already in use",
            "host-port-allocated": "Bind for 0.0.0.0:13000 failed: port is already allocated",
            "docker-daemon-unreachable": "Cannot connect to the Docker daemon at unix:///var/run/docker.sock",
            "disk-full": "write /var/lib/docker/x: no space left on device",
            "image-pull-denied": "pull access denied for fleetrelay-x",
            "registry-rate-limit": "toomanyrequests: You have reached your pull rate limit",
            "registry-manifest-unknown": "manifest unknown",
            "registry-resolve-failed": "failed to resolve reference \"docker.io/library/redis:8.2-alpine\"",
            "registry-unreachable": "error pulling image configuration: download failed",
            "runner-host-port-in-use": "host port in use: [13000]",
        }
        self.assertEqual(set(samples), {name for name, _ in sigs.SIGNATURES})
        for name, line in samples.items():
            with self.subTest(name):
                d = self.attempt({"step": "lab", "error": "lab exited 1", "output": "lab.log"},
                                 {"lab.log": f"starting\n{line}\nmore\n"})
                found = sigs.find_signature(d)
                self.assertEqual(found["signature"], name)
                self.assertEqual((found["file"], found["line"]), ("lab.log", 2))
                self.assertTrue(sigs.line_has_signature(d, "lab.log", 2, name))
                in_error = self.attempt({"step": "host-ports", "error": line, "output": None})
                hit = sigs.find_signature(in_error)
                self.assertEqual(hit["signature"], name)
                self.assertTrue(sigs.line_has_signature(in_error, "run.json", hit["line"], name))

    def test_lab_failure_json_counts_and_other_files_do_not(self):
        d = self.attempt({"step": "lab", "error": "exit 1", "output": "lab.log"},
                         {"lab.log": "Traceback\nAssertionError\n",
                          "raw/reliability-failure.json": '{"error": "Bind failed: port is already allocated"}\n'})
        self.assertEqual(sigs.find_signature(d)["file"], "raw/reliability-failure.json")
        quiet = self.attempt({"step": "lab", "error": "exit 1", "output": "lab.log"},
                             {"lab.log": "AssertionError: command did not succeed\n",
                              "raw/reliability-compose.log": "redis | bind: address already in use\n"})
        self.assertIsNone(sigs.find_signature(quiet))
        self.assertFalse(sigs.line_has_signature(quiet, "raw/reliability-compose.log", 1, "host-port-in-use"))
        ordinary = self.attempt({"step": "checks", "error": "scenario redis_pause_and_recovery status 'failed'",
                                 "output": "lab.log"}, {"lab.log": "AssertionError: (409, 'conflict')\n"})
        self.assertIsNone(sigs.find_signature(ordinary))
        self.assertIsNone(sigs.find_signature(self.attempt(None, {"lab.log": "address already in use\n"})))

    def test_interrupted_rules(self):
        end = [{"event": "start"}, {"event": "end"}]
        start = [{"event": "start"}]
        self.assertTrue(sigs.is_interrupted({"verdict": "interrupted", "failure": None}, end))
        self.assertTrue(sigs.is_interrupted({"verdict": "incomplete", "failure": None}, start))
        self.assertFalse(sigs.is_interrupted({"verdict": "incomplete", "failure": None}, end))
        self.assertFalse(sigs.is_interrupted({"verdict": "interrupted", "failure": {"step": "lab"}}, end))
        self.assertFalse(sigs.is_interrupted({"verdict": "incomplete", "failure": {"step": "lab"}}, start))
        self.assertFalse(sigs.is_interrupted({"verdict": "failed", "failure": {"step": "lab"}}, end))


# --- publish ----------------------------------------------------------------------------------------------------

class PublishTest(TempCase):
    def setUp(self):
        super().setUp()
        self.repo = self.tmp / "home" / "someone" / "wt"
        (self.repo / "build" / "go-bin").mkdir(parents=True)
        self.binary = self.repo / "build" / "go-bin" / "control-api"
        self.binary.write_bytes(b"\x7fELF\x02\x01\x01" + b"\0" * 64)
        self.binary.chmod(0o755)
        self.ledger = self.tmp / "ledger.jsonl"

    def attempt(self, label="unit-m"):
        src = self.repo / "build" / "runtime-matrix" / label
        (src / "bin").mkdir(parents=True)
        (src / "java-bin").mkdir()
        (src / "bin" / "control-api").symlink_to(self.binary)
        (src / "bin" / "outside").symlink_to("/usr/bin/env")
        (src / "java-bin" / "dispatcher").write_text(f'#!/bin/sh\nJAR="{self.repo}/java/dispatcher/target/d.jar"\n')
        (src / "java-bin" / "dispatcher").chmod(0o755)
        (src / "app.jar").write_bytes(b"PK\x03\x04jar")
        (src / "go-test.log").write_text(f"ok {self.repo}/tests/integration\nfrom /home/other/x\n")
        (src / "database.dump").write_bytes(b"PGDMP\0\x01binary")
        record = {"runner": "runtime-matrix", "label": label, "start": "2026-12-02T00:00:00.000000Z",
                  "verdict": "passed", "out": f"build/runtime-matrix/{label}"}
        (src / "result.json").write_text(json.dumps(record))
        labkit.ledger_start(self.ledger, {"event": "start", "runner": "runtime-matrix", "label": label,
                                          "start": record["start"], "worktree": str(self.repo)})
        labkit.ledger_end(self.ledger, {"event": "end", "runner": "runtime-matrix", "label": label,
                                        "start": record["start"], "worktree": str(self.repo)})
        return src

    def test_publish_skips_links_binaries_and_jars_and_rewrites_paths(self):
        src = self.attempt()
        dest = self.repo / "docs" / "evidence" / "2099-01-01-phase3-x" / "runtime-matrix" / "unit-m"
        code, report = labkit.publish(src, dest, self.repo, self.ledger, names=NAMES)
        self.assertEqual(code, 0, report)
        files = [p for p in dest.rglob("*")]
        self.assertFalse([p for p in files if p.is_symlink()])
        self.assertFalse((dest / "bin" / "control-api").exists())
        self.assertFalse((dest / "app.jar").exists())
        self.assertTrue((dest / "java-bin" / "dispatcher").is_file())
        self.assertIn('JAR="<repo>/java/dispatcher/target/d.jar"', (dest / "java-bin" / "dispatcher").read_text())
        log = (dest / "go-test.log").read_text()
        self.assertIn("<repo>/tests/integration", log)
        self.assertIn("from ~/x", log)
        self.assertEqual((dest / "database.dump").read_bytes(), b"PGDMP\0\x01binary")
        record = json.loads((dest / "result.json").read_text())
        skipped = {s["path"]: s for s in record["published"]["skipped"]}
        self.assertEqual(skipped["bin/control-api"]["target"], "<repo>/build/go-bin/control-api")
        self.assertEqual(skipped["bin/control-api"]["sha256"], labkit.sha256_file(self.binary))
        self.assertEqual(skipped["bin/control-api"]["size"], self.binary.stat().st_size)
        self.assertEqual(skipped["bin/outside"]["kind"], "symlink")
        self.assertEqual(skipped["app.jar"]["kind"], "jar")
        self.assertEqual(record["published"]["rewrites"]["go-test.log"], 2)
        lines = [json.loads(l) for l in (dest / "ledger.jsonl").read_text().splitlines()]
        self.assertEqual([l["event"] for l in lines], ["start", "end"])
        self.assertEqual(lines[0]["worktree"], "<repo>")
        self.assertFalse((self.repo / "build" / ".publish").exists() and any((self.repo / "build" / ".publish").iterdir()))

    def test_local_names_in_content_or_paths_refuse_and_leave_the_evidence_as_it_was(self):
        src = self.attempt()
        dest = self.repo / "docs" / "evidence" / "2099-01-01-phase3-x" / "runtime-matrix" / "unit-m"
        self.assertEqual(labkit.publish(src, dest, self.repo, self.ledger, names=NAMES)[0], 0)
        before = sorted(str(p.relative_to(dest)) for p in dest.rglob("*"))
        (src / "core.bin").write_bytes(b"\0\x01 frjTestAcct \x02")
        code, report = labkit.publish(src, dest, self.repo, self.ledger, names=NAMES)
        self.assertEqual(code, 1, report)
        self.assertEqual(sorted(str(p.relative_to(dest)) for p in dest.rglob("*")), before)
        (src / "core.bin").unlink()
        (src / "frjtesthost-notes.txt").write_text("plain\n")
        self.assertEqual(labkit.publish(src, dest, self.repo, self.ledger, names=NAMES)[0], 1)
        self.assertEqual(sorted(str(p.relative_to(dest)) for p in dest.rglob("*")), before)

    def test_publishing_again_replaces_the_copy(self):
        src = self.attempt()
        dest = self.tmp / "evidence" / "runtime-matrix" / "unit-m"
        self.assertEqual(labkit.publish(src, dest, self.repo, self.ledger, names=NAMES)[0], 0)
        (src / "late.txt").write_text("written after the first copy\n")
        (src / "go-test.log").unlink()
        self.assertEqual(labkit.publish(src, dest, self.repo, self.ledger, names=NAMES)[0], 0)
        self.assertTrue((dest / "late.txt").is_file())
        self.assertFalse((dest / "go-test.log").exists())
        self.assertEqual(sorted(p.name for p in dest.parent.iterdir()), ["unit-m"])

    def test_local_names_are_the_host_and_account(self):
        import pwd
        self.assertIn(socket.gethostname(), labkit.local_names())
        self.assertIn(pwd.getpwuid(os.getuid()).pw_name, labkit.local_names())


# --- evidence-complete ------------------------------------------------------------------------------------------

class EvidenceCompleteTest(TempCase):
    FP = "f" * 64

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "wt"
        self.evidence = self.root / "docs" / "evidence" / "2099-01-01-phase3-x"
        self.evidence.mkdir(parents=True)
        self.ledger = []

    def attempt(self, runner, label, start, fingerprint=None, ended=True, verdict="passed", build=True):
        record = {"runner": runner, "label": label, "start": start, "fingerprint": fingerprint or self.FP,
                  "verdict": verdict if ended else "incomplete"}
        line = {"event": "start", "runner": runner, "label": label, "start": start, "worktree": str(self.root),
                "fingerprint": record["fingerprint"]}
        self.ledger.append(line)
        if ended:
            self.ledger.append(dict(line, event="end"))
        if build:
            d = self.root / "build" / runner / label
            d.mkdir(parents=True, exist_ok=True)
            (d / labkit.RESULT_FILE[runner]).write_text(json.dumps(record))
        return record

    def publish(self, record, superseded=False, lines=None, drop_run=False):
        base = self.evidence / "superseded" if superseded else self.evidence
        d = base / record["runner"] / record["label"]
        d.mkdir(parents=True, exist_ok=True)
        if not drop_run:
            (d / labkit.RESULT_FILE[record["runner"]]).write_text(json.dumps(record))
        mine = [l for l in self.ledger if (l["runner"], l["label"], l["start"]) ==
                (record["runner"], record["label"], record["start"])]
        (d / "ledger.jsonl").write_text("".join(json.dumps(l) + "\n" for l in (mine if lines is None else lines)))
        return d

    def check(self, current=None):
        return complete.check("p3-1-", self.evidence, self.root, self.ledger, current or self.FP, str(self.root))

    def test_complete_evidence_passes_with_superseded_and_older_unprefixed_attempts(self):
        self.publish(self.attempt("lab-run", "p3-1-go-1", "t1"))
        self.publish(self.attempt("runtime-matrix", "p3-1-race-1", "t2"))
        self.publish(self.attempt("lab-run", "p3-1-old-1", "t0", fingerprint="e" * 64), superseded=True)
        self.attempt("lab-run", "debug-1", "t3", fingerprint="d" * 64)
        problems, matched = self.check()
        self.assertEqual(problems, [])
        self.assertEqual(len(matched), 3)

    def test_failures(self):
        cases = {}

        def missing():
            self.publish(self.attempt("lab-run", "p3-1-go-1", "t1"))
            self.attempt("lab-failover", "p3-1-fo-1", "t2")

        def ledger_only():
            self.publish(self.attempt("lab-run", "p3-1-go-1", "t1"))
            self.attempt("console-e2e", "p3-1-e2e-1", "t2", build=False)

        def fingerprint():
            self.publish(self.attempt("lab-run", "p3-1-go-1", "t1", fingerprint="e" * 64))

        def no_run_json():
            self.publish(self.attempt("lab-run", "p3-1-go-1", "t1"), drop_run=True)

        def copied_early():
            record = self.attempt("lab-run", "p3-1-go-1", "t1")
            early = dict(record, verdict="incomplete")
            self.publish(early, lines=[self.ledger[0]])

        def unprefixed_current():
            self.publish(self.attempt("lab-run", "p3-1-go-1", "t1"))
            self.attempt("lab-run", "hidden-1", "t5")

        def unprefixed_ledger_current():
            self.publish(self.attempt("lab-run", "p3-1-go-1", "t1"))
            self.attempt("lab-run", "hidden-2", "t6", build=False)

        cases.update(missing=missing, ledger_only=ledger_only, fingerprint=fingerprint, no_run_json=no_run_json,
                     copied_early=copied_early, unprefixed_current=unprefixed_current,
                     unprefixed_ledger_current=unprefixed_ledger_current)
        for name, setup in cases.items():
            with self.subTest(name):
                self.tearDown()
                self.setUp()
                setup()
                problems, _ = self.check()
                self.assertTrue(problems, name)

    def test_p3_prefix_refuses_another_ledger_and_a_missing_ledger_is_exit_2(self):
        ledger = self.tmp / "l.jsonl"
        ledger.write_text("")
        self.assertEqual(complete.run("p3-1-", self.evidence, str(ledger), root=self.root, env={}), 2)
        self.assertEqual(complete.run("p3-1-", self.evidence, None, root=self.root,
                                      env={"FRJ_LAB_LEDGER": str(ledger)}), 2)
        self.assertEqual(complete.run("unit-", self.evidence, str(self.tmp / "missing.jsonl"), root=self.root,
                                      env={}), 2)


# --- runtime-matrix --race, go-bin, service-image-check ---------------------------------------------------------

class RaceBuildTest(TempCase):
    def test_go_bin_race_command_and_directory(self):
        self.assertEqual(go_bin.build_argv("/o", race=True),
                         ["go", "build", "-race", "-o", "/o/", "./cmd/...", "./tests/e2e/wsprobe"])
        self.assertEqual(go_bin.default_out(pathlib.Path("/r"), True), pathlib.Path("/r/build/go-bin-race"))
        self.assertEqual(go_bin.default_out(pathlib.Path("/r"), False), pathlib.Path("/r/build/go-bin"))

    def test_go_bin_always_builds(self):
        source = (REPO / "java/scripts/go-bin").read_text()
        self.assertNotIn("if built(out):\n            return 0", source)

    def test_runtime_matrix_race_links_the_race_binaries(self):
        root = self.tmp
        calls = []

        def run(command, cwd):
            calls.append(command)
            out = pathlib.Path(command[command.index("--out") + 1])
            out.mkdir(parents=True, exist_ok=True)
            for name in harness.LAUNCHERS:
                (out / name).write_text("#!/bin/sh\n")
            return subprocess.CompletedProcess(command, 0)

        bin_dir = matrix.prepare_bin(root, "unit-race", [], run=run, race=True, out=root / "attempt")
        self.assertIn("--race", calls[0])
        self.assertEqual((bin_dir / "control-api").resolve(), (root / "build/go-bin-race/control-api").resolve())

    def test_runtime_matrix_records_the_attempt_and_refuses_a_used_directory(self):
        out = self.tmp / "out"
        ledger = self.tmp / "ledger.jsonl"
        original = matrix.prepare_bin, matrix.harness.cleanup
        matrix.harness.cleanup = lambda label: None

        def boom(*_a, **_k):
            raise matrix.SetupError("no binaries in a unit test")

        matrix.prepare_bin = boom
        try:
            code = matrix.main(["--java", "none", "--race", "--label", "unit-rm", "--out", str(out),
                                "--ledger", str(ledger)])
            again = matrix.main(["--java", "none", "--label", "unit-rm", "--out", str(out), "--ledger", str(ledger)])
        finally:
            matrix.prepare_bin, matrix.harness.cleanup = original
        self.assertEqual((code, again), (2, 2))
        record = json.loads((out / "result.json").read_text())
        for key in ("fingerprint", "git_sha", "git_status", "start", "end", "label", "runner"):
            self.assertIn(key, record)
        self.assertTrue(record["race"])
        self.assertEqual(record["failure"]["step"], "prepare-bin")
        self.assertEqual([l["event"] for l in labkit.read_ledger(ledger)], ["start", "end"])


# --- carry-overs ------------------------------------------------------------------------------------------------

class CarryOverTest(TempCase):
    def test_signal_tree_reaches_a_child_that_survives_its_parent(self):
        ready = self.tmp / "child.pid"
        script = (
            "import os, signal, sys, time\n"
            "pid = os.fork()\n"
            "if pid == 0:\n"
            "    os.setsid()\n"
            "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            f"    open({str(ready)!r}, 'w').write(str(os.getpid()))\n"
            "    time.sleep(60)\n"
            "    os._exit(0)\n"
            "time.sleep(60)\n"
        )
        parent = subprocess.Popen([sys.executable, "-c", script], start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not (ready.exists() and ready.read_text()):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            child = int(ready.read_text())
            self.assertIn(child, harness.descendants(parent.pid))
            harness.stop_pid(parent.pid, grace=0.3)
            parent.wait(timeout=5)
            deadline = time.monotonic() + 5
            while harness._running(child) and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(harness._running(child), "the child that left the process group survived")
        finally:
            for pid in (parent.pid,):
                try:
                    os.killpg(pid, signal.SIGKILL)
                except OSError:
                    pass

    def test_gateway_redis_diff_writes_monitor_under_its_own_build_directory(self):
        self.assertEqual(redis_diff.monitor_path("lbl", self.tmp),
                         self.tmp / "build" / "gateway-redis-diff" / "lbl" / "monitor.txt")
        self.assertNotIn('"hybrid"', (REPO / "java/scripts/gateway-redis-diff").read_text())

    def test_wsprobe_diff_listen_failure_is_a_setup_error(self):
        class FailingSocket:
            def __init__(self, *a, **k):
                pass

            def setsockopt(self, *a):
                pass

            def bind(self, *a):
                pass

            def listen(self, *a):
                raise OSError(98, "listen refused")

            def close(self):
                pass

        with mock.patch.object(wsprobe_diff.socket, "socket", FailingSocket):
            with self.assertRaises(wsprobe_diff.ListenFailed):
                wsprobe_diff.bind_listen(0)

        def no_socket(*a, **k):
            raise OSError(24, "too many open files")

        with mock.patch.object(wsprobe_diff.socket, "socket", no_socket):
            with self.assertRaises(wsprobe_diff.ListenFailed):
                wsprobe_diff.bind_listen(0)


if __name__ == "__main__":
    unittest.main()
