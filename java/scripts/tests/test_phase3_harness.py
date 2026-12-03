"""Unit tests for the phase-3 harness: labkit, lab-run, lab-failover, console-e2e, lab_signatures, evidence-complete,
publish, go-bin --race, runtime-matrix --race, service-image-check records and the carry-overs. No Docker; every lock,
ledger and output path is temporary."""
import argparse
import contextlib
import copy
import ctypes
import errno
import fcntl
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

    def _codes(self, attempt, returned):
        record = json.loads(attempt.path.read_text())
        ends = [line for line in labkit.read_ledger(self.ledger) if line["event"] == "end"
                and line["label"] == attempt.label]
        self.assertEqual(len(ends), 1)
        self.assertEqual(returned, record["exit_code"])
        self.assertEqual(returned, ends[0]["exit_code"])
        return record

    def test_signal_after_finalization_starts_keeps_one_outcome_and_one_cleanup(self):
        fsync = os.fsync
        for point in ("end-fsync", "lock-release"):
            with self.subTest(point=point):
                attempt = self.attempt(point)
                cleanup = mock.Mock(return_value=[])
                delivered = []

                def send():
                    delivered.append(point)
                    signal.raise_signal(signal.SIGTERM)

                def sync(fd):
                    if point == "end-fsync" and not delivered and self.ledger.exists():
                        if any(line.get("label") == point and line["event"] == "end"
                               for line in labkit.read_ledger(self.ledger)):
                            send()
                    fsync(fd)

                @contextlib.contextmanager
                def lock(path, timeout):
                    yield
                    if point == "lock-release":
                        send()

                with mock.patch.object(os, "fsync", sync), mock.patch.object(labkit, "host_lock", lock):
                    code = labkit.run_attempt(attempt, lambda _: 0, cleanup, self.tmp / "lock")
                self.assertEqual(delivered, [point])
                self.assertEqual(code, 0)
                self.assertEqual(self._codes(attempt, code)["verdict"], "passed")
                self.assertEqual([r["event"] for r in labkit.read_ledger(self.ledger) if r["label"] == point],
                                 ["start", "end"])
                cleanup.assert_called_once_with(attempt)

    def test_signal_while_saving_first_failure_ends_before_locked_cleanup(self):
        attempt = self.attempt("unit-failure-save")
        lock = self.tmp / "host.lock"
        sent = []
        fsync = os.fsync
        snapshots = []

        def body(attempt):
            with attempt.stage("checks", attempt.out / "check.log"):
                raise labkit.CheckFailed("check failed")

        def sync(fd):
            if attempt.record["failure"] and not sent:
                sent.append(True)
                signal.raise_signal(signal.SIGTERM)
            fsync(fd)

        def cleanup(attempt):
            with lock.open("a+") as challenger:
                try:
                    fcntl.flock(challenger, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    locked = False
                except BlockingIOError:
                    locked = True
            record = json.loads(attempt.path.read_text())
            events = [line["event"] for line in labkit.read_ledger(self.ledger)]
            snapshots.append((locked, events, record["verdict"], record["signal"], record["failure"]["step"]))
            return ["test volume remains"]

        with mock.patch.object(os, "fsync", sync):
            code = labkit.run_attempt(attempt, body, cleanup, lock)
        self.assertEqual(sent, [True])
        self.assertEqual(snapshots, [(True, ["start", "end"], "failed", "SIGTERM", "checks")])
        self.assertEqual(code, 2)
        record = self._codes(attempt, code)
        self.assertEqual(record["residual"], ["test volume remains"])
        self.assertEqual(record["failure"]["error"], "check failed")

    def test_direct_failure_registration_defers_signal_while_resolving_output(self):
        attempt = self.attempt("unit-direct-failure")
        resolve = attempt.relative_output
        cleanup = mock.Mock(return_value=[])

        def interrupted_path(path):
            signal.raise_signal(signal.SIGTERM)
            return resolve(path)

        def body(attempt):
            attempt.fail_step("probe-go", "go probe exit 1", attempt.out / "probe-go.log")
            self.fail("the pending interruption did not stop the body")

        with mock.patch.object(attempt, "relative_output", interrupted_path):
            code = labkit.run_attempt(attempt, body, cleanup, self.tmp / "lock")
        record = self._codes(attempt, code)
        self.assertEqual((code, record["verdict"], record["failure"]["output"]), (2, "failed", "probe-go.log"))
        self.assertFalse(sigs.is_interrupted(record, labkit.read_ledger(self.ledger)))
        cleanup.assert_called_once_with(attempt)

    def test_a_signal_during_cleanup_exits_with_the_recorded_code(self):
        state = {"n": 0}

        def cleanup(attempt):
            state["n"] += 1
            if state["n"] == 1:
                raise labkit.Interrupted(signal.SIGTERM)
            return []

        a = self.attempt("unit-signal-cleanup")
        returned = labkit.run_attempt(a, lambda _attempt: 0, cleanup, None)
        record = self._codes(a, returned)
        self.assertEqual(returned, 2)
        self.assertEqual(record["verdict"], "interrupted")
        self.assertIsNone(record["failure"])
        self.assertEqual(record["signal"], "SIGTERM")

    def test_residue_after_a_failed_step_exits_2_and_keeps_the_failure(self):
        def body(attempt):
            with attempt.stage("lab", attempt.out / "lab.log"):
                raise labkit.CheckFailed("scenario failed")

        a = self.attempt("unit-residue")
        returned = labkit.run_attempt(a, body, lambda _attempt: ["containers left: x"], None)
        record = self._codes(a, returned)
        self.assertEqual(returned, 2)
        self.assertEqual(record["verdict"], "failed")
        self.assertEqual(record["failure"]["step"], "lab")
        self.assertEqual(record["failure"]["output"], "lab.log")
        self.assertEqual(record["residual"], ["containers left: x"])

    def test_a_signal_after_a_failed_step_exits_2_and_keeps_the_failure(self):
        state = {"n": 0}

        def body(attempt):
            with attempt.stage("lab", attempt.out / "lab.log"):
                raise labkit.CheckFailed("scenario failed")

        def cleanup(attempt):
            state["n"] += 1
            if state["n"] == 1:
                raise labkit.Interrupted(signal.SIGTERM)
            return []

        a = self.attempt("unit-failed-signal")
        returned = labkit.run_attempt(a, body, cleanup, None)
        record = self._codes(a, returned)
        self.assertEqual(returned, 2)
        self.assertEqual(record["verdict"], "failed")
        self.assertEqual(record["failure"]["step"], "lab")
        self.assertEqual(record["failure"]["output"], "lab.log")
        self.assertEqual(record["signal"], "SIGTERM")

    def test_residue_after_a_signal_in_cleanup_keeps_the_ledger_append_only(self):
        state = {"n": 0}

        def body(attempt):
            raise labkit.CheckFailed("scenario failed")

        def cleanup(attempt):
            state["n"] += 1
            if state["n"] == 1:
                raise labkit.Interrupted(signal.SIGTERM)
            state["ledger_at_cleanup"] = self.ledger.read_bytes()
            return ["containers left: x"]

        a = self.attempt("unit-residue-signal")
        returned = labkit.run_attempt(a, body, cleanup, None)
        record = self._codes(a, returned)
        self.assertEqual(returned, 2)
        self.assertEqual(record["verdict"], "failed")
        self.assertEqual(record["failure"]["step"], "setup")
        self.assertEqual(record["signal"], "SIGTERM")
        self.assertEqual(record["residual"], ["containers left: x"])
        # The end line was appended at the signal, before the residue was known; nothing rewrote it afterwards.
        self.assertEqual(self.ledger.read_bytes(), state["ledger_at_cleanup"])

    def test_stage_saves_the_step_before_the_body_runs(self):
        a = self.attempt("unit-stage")
        a.begin()
        with a.stage("lab", a.out / "lab.log"):
            saved = json.loads(a.path.read_text())
        self.assertEqual(saved["steps"][-1]["step"], "lab")
        self.assertEqual(saved["verdict"], "incomplete")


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


class WaitForResultTest(unittest.TestCase):
    def wait(self, script, signals, timeout=20):
        attempt = mock.Mock(signals=list(signals))
        proc = subprocess.Popen([sys.executable, "-c", script])
        try:
            return labkit.wait_for_result(proc, proc.wait, timeout, attempt)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    def test_without_a_timeout_it_waits_for_the_child(self):
        self.assertEqual(self.wait("import time; time.sleep(.5); raise SystemExit(3)", [], timeout=None), 3)

    def test_a_child_that_ended_on_its_own_keeps_its_result_despite_a_pending_signal(self):
        self.assertEqual(self.wait("raise SystemExit(1)", ["SIGTERM"]), 1)

    def test_a_child_stopped_by_a_signal_without_one_at_the_runner_is_a_result(self):
        self.assertEqual(self.wait("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", []), -signal.SIGTERM)

    def test_a_child_stopped_by_a_signal_the_runner_also_holds_is_an_interruption(self):
        for script in ("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", "raise SystemExit(143)"):
            with self.subTest(script):
                with self.assertRaises(labkit.Interrupted):
                    self.wait(script, ["SIGTERM"])

    def test_signal_classification(self):
        for code, expected in ((-15, True), (-9, True), (143, True), (130, True), (129, True), (137, False),
                               (0, False), (1, False), (2, False), (124, False), (None, False)):
            with self.subTest(code):
                self.assertIs(labkit.ended_by_signal(code), expected)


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


class BuildIdTest(TempCase):
    """--build ties resolve_ids to the ids build_images recorded. lab-failover and console-e2e call this function."""

    NAME = "fleetrelay-lab-control-api:candidate"

    def setUp(self):
        super().setUp()
        self.root = git_repo(self.tmp / "repo")
        self.out = self.tmp / "out"
        self.ledger = self.tmp / "ledger.jsonl"
        self.lk = lab_run.labkit

    def attempt(self, build):
        return self.lk.Attempt("lab-run", "unit-build", self.out, self.root, self.ledger, extra={"build": build})

    BUILT = "sha256:" + "a" * 64
    OTHER = "sha256:" + "b" * 64

    def run_build(self, inspected, selected, export=True):
        def build(command, log, cwd, **kwargs):
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text("build ok\n")
            target = pathlib.Path(command[command.index("--output") + 1])
            target.mkdir()
            raw = target / "build-control-api-candidate.log"
            lines = [f"#4 exporting manifest list {self.BUILT} done"] if export else []
            lines.append(f"#4 naming to docker.io/library/{self.NAME} done")
            raw.write_text("\n".join(lines) + "\n")
            (target / "image-builds.json").write_text(json.dumps([
                {"image": self.NAME, "exit_code": 0, "log": str(raw), "inspect": {"Id": inspected}}]))
            return 0

        def body(attempt):
            lab_run.build_images(attempt, self.root, [("control-api", "go")], attempt.out)
            attempt.record["ids"] = lab_run.resolve_ids(attempt, [self.NAME])
            return 0

        label = "unit-" + str(len(self.lk.read_ledger(self.ledger)))
        attempt = self.lk.Attempt("lab-run", label, self.tmp / label, self.root, self.ledger, extra={"build": True})
        with mock.patch.object(self.lk, "capture", return_value=(0, selected, "")), \
                mock.patch.object(self.lk, "run_logged", build):
            code = self.lk.run_attempt(attempt, body, lambda _: [])
        record = json.loads(attempt.path.read_text())
        self.assertEqual(code, record["exit_code"])
        self.assertEqual(code, self.lk.read_ledger(self.ledger)[-1]["exit_code"])
        return attempt, record

    def test_equal_ids_pass_and_a_retag_fails_with_both_ids(self):
        attempt, record = self.run_build(self.BUILT, self.OTHER)
        self.assertEqual(record["exit_code"], 2)
        failure = record["failure"]
        self.assertEqual(failure["step"], "select-images")
        self.assertEqual(failure["output"], "select-images.log")
        log = (attempt.out / failure["output"]).read_text()
        for value in (self.BUILT, self.OTHER, self.NAME):
            self.assertIn(value, failure["error"])
            self.assertIn(value, log)
        self.assertIn("exit=0", log)

        _, record = self.run_build(self.BUILT, self.BUILT)
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["verdict"], "passed")
        self.assertEqual(record["ids"][self.NAME], self.BUILT)
        self.assertEqual(record["image_builds"][0]["id"], self.BUILT)

    def test_retag_before_builder_inspect_fails_with_export_and_inspected_ids(self):
        attempt, record = self.run_build(self.OTHER, self.OTHER)
        self.assertEqual(record["exit_code"], 2)
        failure = record["failure"]
        self.assertEqual(failure["step"], "build go control-api")
        for ident in (self.BUILT, self.OTHER):
            self.assertIn(ident, failure["error"])
            self.assertIn(ident, (attempt.out / failure["output"]).read_text())
        self.assertNotIn("select-images", [step["step"] for step in record["steps"]])

    def test_builder_report_without_a_completed_export_fails(self):
        _, record = self.run_build(self.BUILT, self.BUILT, export=False)
        self.assertEqual(record["exit_code"], 2)
        self.assertIn("no completed image export", record["failure"]["error"])

    def test_inspect_daemon_error_is_in_the_failed_step_output(self):
        attempt = self.attempt(False)
        def body(attempt):
            lab_run.resolve_ids(attempt, [self.NAME])
            return 0

        reply = (1, "", "Cannot connect to the Docker daemon")
        with mock.patch.object(self.lk, "capture", return_value=reply):
            self.assertEqual(self.lk.run_attempt(attempt, body, lambda _: []), 2)
        failure = json.loads(attempt.path.read_text())["failure"]
        self.assertEqual(failure["output"], "select-images.log")
        log = (attempt.out / failure["output"]).read_text()
        for value in (self.NAME, "exit=1", reply[2]):
            self.assertIn(value, log)
        signature = sigs.find_signature(attempt.out)
        self.assertEqual(signature["signature"], "docker-daemon-unreachable")
        self.assertEqual(signature["file"], failure["output"])

    def test_without_build_a_different_id_is_accepted(self):
        def body(attempt):
            attempt.record["image_builds"] = [{"image": self.NAME, "id": "sha256:built"}]
            ids = lab_run.resolve_ids(attempt, [self.NAME])
            self.assertEqual(ids[self.NAME], "sha256:retagged")
            return 0

        with mock.patch.object(self.lk, "image_id", lambda _name, output=None: "sha256:retagged"):
            attempt = self.attempt(False)
            self.assertEqual(self.lk.run_attempt(attempt, body, lambda _a: [], None), 0)

    def test_build_requires_an_id_for_each_selected_image(self):
        def missing(attempt):
            attempt.record["image_builds"] = [{"image": self.NAME, "id": None}]
            lab_run.resolve_ids(attempt, [self.NAME])
            return 0

        with mock.patch.object(self.lk, "image_id", return_value="sha256:other"):
            attempt = self.attempt(True)
            self.assertEqual(self.lk.run_attempt(attempt, missing, lambda _: []), 2)
        self.assertIn(self.NAME, attempt.record["failure"]["error"])

    def test_web_build_matches_selected_tag_to_docker_iidfile(self):
        for ident, selected, expected in (("sha256:built", "sha256:built", 0),
                                          ("sha256:built", "sha256:other", 2),
                                          (None, "sha256:other", 2)):
            with self.subTest(ident=ident, selected=selected):
                out = self.tmp / f"web-{ident}-{selected}"
                attempt = console.labkit.Attempt("console-e2e", "unit-web", out, self.root, self.ledger,
                                                 extra={"build": True})

                def build(command, log, root, **kwargs):
                    iidfile = pathlib.Path(command[command.index("--iidfile") + 1])
                    iidfile.parent.mkdir(parents=True)
                    if ident:
                        iidfile.write_text(ident + "\n")
                    return 0

                def body(attempt):
                    console.build_web_image(attempt, self.root, out)
                    console.lab_run.resolve_ids(attempt, [console.WEB_IMAGE])
                    return 0

                with mock.patch.object(console.labkit, "run_logged", build), \
                        mock.patch.object(console.labkit, "image_id", return_value=selected):
                    code = console.labkit.run_attempt(attempt, body, lambda _: [])
                self.assertEqual(code, expected)
                self.assertEqual(attempt.record["image_builds"][0]["id"], ident)
                if expected:
                    self.assertIn(console.WEB_IMAGE, attempt.record["failure"]["error"])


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
            # Only the flag. The sessions still moved, so the newest-session check does not also fire.
            d["move"] = {"timed_out": True}

        def twice(d):
            d["journals_after"]["lab-device-1"]["simulated_effects"] += 1

        def missing(d):
            # Drop the command from the executed map and lower simulated_effects by the same one, so the
            # effects check does not also fire.
            cid = d["submissions"][0]["command_id"]
            del d["journals_after"]["lab-device-1"]["executed"][cid]
            d["journals_after"]["lab-device-1"]["simulated_effects"] -= 1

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
                if name == "move timeout":
                    self.assertEqual(decision["problems"],
                                     ["move phase timed out: a device did not reach the surviving gateway"])
                if name == "missing from executed":
                    self.assertEqual(len(decision["problems"]), 1)
                    self.assertIn("executed map", decision["problems"][0])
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


class FailoverTopologyTest(TempCase):
    def test_up_omits_the_fault_profile_and_down_keeps_it(self):
        self.assertIs(failover.labkit, failover.lab_run.labkit)
        root = git_repo(self.tmp / "repo")
        out = self.tmp / "out"
        ledger = self.tmp / "ledger.jsonl"
        commands = []

        def run_logged(command, log, cwd, env=None, timeout=None, input_bytes=None):
            pathlib.Path(log).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(log).write_text("stub\n")
            commands.append([str(c) for c in command])
            return 1 if "up" in command else 0

        args = failover.parser().parse_args([
            "--label", "unit-up", "--gateway-a", "go", "--gateway-b", "go", "--rest", "go",
            "--out", str(out), "--ledger", str(ledger), "--lock", str(self.tmp / "lock"), "--lock-timeout", "5",
        ])
        with mock.patch.object(failover.labkit, "run_logged", run_logged), \
                mock.patch.object(failover.labkit, "capture", lambda *a, **k: (0, "", "")), \
                mock.patch.object(failover.labkit, "image_id", lambda _name, output=None: "sha256:test"):
            code = failover.run(args, root=root)
        self.assertEqual(code, 1)
        ups = [c for c in commands if "up" in c]
        downs = [c for c in commands if "down" in c]
        self.assertEqual(len(ups), 1)
        self.assertNotIn("--profile", ups[0])
        self.assertNotIn("fault", ups[0])
        self.assertEqual(ups[0][-3:], ["up", "-d", "--wait"])
        self.assertEqual(len(downs), 1)
        self.assertEqual(downs[0][downs[0].index("--profile") + 1], "fault")
        self.assertIn("down", downs[0])
        self.assertIn("-v", downs[0])
        self.assertIn("--remove-orphans", downs[0])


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

    def test_a_published_copy_the_ledger_does_not_hold_fails(self):
        ghost = {"runner": "lab-run", "label": "p3-1-ghost", "start": "t9", "fingerprint": self.FP,
                 "verdict": "passed"}
        self.publish(ghost)
        problems, _ = self.check()
        self.assertTrue(any("is not in the ledger" in problem for problem in problems))
        self.tearDown()
        self.setUp()
        self.publish(dict(ghost, label="p3-1-old-ghost"), superseded=True)
        problems, _ = self.check()
        self.assertTrue(any("is not in the ledger" in problem and "superseded" in problem for problem in problems))

    def test_a_counted_copy_whose_fingerprint_differs_from_the_ledger_fails(self):
        record = self.attempt("lab-run", "p3-1-go-1", "t1")
        self.ledger[0]["fingerprint"] = "a" * 64
        self.ledger[1]["fingerprint"] = "a" * 64
        self.publish(record)
        problems, _ = self.check()
        self.assertTrue(any("ledger start line" in problem for problem in problems))
        self.assertTrue(any("a" * 64 in problem and self.FP in problem for problem in problems))

    def test_a_counted_copy_whose_ledger_exit_code_or_end_differs_fails(self):
        record = self.attempt("lab-run", "p3-1-go-1", "t1")
        self.ledger[1]["exit_code"] = 0
        self.ledger[1]["end"] = "2026-12-02T00:00:01.000000Z"
        changed = dict(self.ledger[1], exit_code=1, end="2026-12-02T00:00:09.000000Z")
        self.publish(record, lines=[self.ledger[0], changed])
        problems, _ = self.check()
        self.assertTrue(any("exit_code" in problem and "1" in problem for problem in problems))
        self.assertTrue(any(" end " in problem and "2026-12-02T00:00:09.000000Z" in problem for problem in problems))

    def test_a_rewritten_ledger_path_is_not_a_difference(self):
        record = self.attempt("lab-run", "p3-1-go-1", "t1")
        self.ledger[0]["out"] = "/var/lib/frj/build/lab-run/p3-1-go-1"
        self.ledger[0]["worktree"] = "/var/lib/frj"
        self.ledger[1]["out"] = self.ledger[0]["out"]
        self.ledger[1]["worktree"] = self.ledger[0]["worktree"]
        self.ledger[1]["exit_code"] = 0
        self.ledger[1]["end"] = "2026-12-02T00:00:01.000000Z"
        copy_lines = []
        for line in self.ledger:
            copied = dict(line, out="<repo>/build/lab-run/p3-1-go-1", worktree="<repo>")
            copy_lines.append(copied)
        self.publish(record, lines=copy_lines)
        problems, _ = self.check()
        self.assertEqual(problems, [])

    def test_ledger_compares_all_nonpath_fields_and_json_types(self):
        record = self.attempt("lab-run", "p3-1-go-1", "t1")
        end = self.ledger[-1]
        end.update(exit_code=0, verdict="passed", signal=None)
        for field, value in (("exit_code", False), ("verdict", "failed"), ("signal", "SIGTERM"), ("extra", None)):
            with self.subTest(field=field):
                self.publish(record, lines=[self.ledger[0], dict(end, **{field: value})])
                problems, _ = self.check()
                self.assertTrue(any(f"line 2 {field} " in p for p in problems), problems)
        no_signal = dict(end)
        del no_signal["signal"]
        self.publish(record, lines=[self.ledger[0], no_signal])
        self.assertTrue(any("line 2 signal " in p for p in self.check()[0]))

    def test_orphan_line_extra_line_and_duplicate_locations_are_reported(self):
        record = self.attempt("lab-run", "p3-1-go-1", "t1")
        self.publish(record, lines=[*self.ledger, self.ledger[-1]])
        self.assertTrue(any("3 line(s), the ledger has 2" in p for p in self.check()[0]))
        self.publish(record)
        self.publish(record, superseded=True)
        self.assertTrue(any("multiple published copies" in p and "superseded/" in p for p in self.check()[0]))
        ghost = dict(record, label="p3-1-ghost")
        self.publish(ghost, drop_run=True, lines=[dict(ghost, event="start")])
        self.assertTrue(any("p3-1-ghost" in p and "is not in the ledger" in p for p in self.check()[0]))

    def test_the_command_rejects_a_copy_the_ledger_does_not_hold(self):
        root = git_repo(self.tmp / "cmdrepo")
        evidence = root / "docs" / "evidence" / "x"
        directory = evidence / "lab-run" / "unit-ghost"
        directory.mkdir(parents=True)
        current = labkit.fingerprint(root)
        record = {"runner": "lab-run", "label": "unit-ghost", "start": "t", "fingerprint": current,
                  "verdict": "passed"}
        (directory / "run.json").write_text(json.dumps(record))
        (directory / "ledger.jsonl").write_text("")
        ledger = self.tmp / "cmd-ledger.jsonl"
        ledger.write_text("")
        self.assertEqual(complete.run("unit-", evidence, str(ledger), root=root, env={}), 1)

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

    def test_build_jars_records_the_command_path_and_sha256(self):
        root = self.tmp
        services = ["control-api", "dispatcher"]
        seen = {}

        def run_logged(command, log_path, cwd, timeout=None):
            seen["command"] = list(command)
            for service in services:
                jar = root / "java" / service / "target" / f"{service}.jar"
                jar.parent.mkdir(parents=True, exist_ok=True)
                jar.write_bytes(b"jar-" + service.encode())
            return 0

        with mock.patch.object(matrix.labkit, "run_logged", run_logged):
            jars = matrix.build_jars(root, services, root / "jar-build.log")
        self.assertEqual(seen["command"], [
            str(root / "java" / "scripts" / "mvn"), "-B", "-q", "-DskipTests", "package",
            "-pl", "control-api,dispatcher", "-am"])
        self.assertEqual([jar["path"] for jar in jars], [
            "java/control-api/target/control-api.jar", "java/dispatcher/target/dispatcher.jar"])
        for jar in jars:
            self.assertEqual(jar["sha256"], matrix.labkit.sha256_file(root / jar["path"]))

    def test_build_jars_failed_build_and_missing_jar_exit_2(self):
        root = git_repo(self.tmp / "repo")
        out = self.tmp / "attempt"
        ledger = self.tmp / "ledger.jsonl"

        def run(args, logged):
            with mock.patch.object(matrix.harness, "cleanup", lambda label: None), \
                    mock.patch.object(matrix.labkit, "capture", lambda *a, **k: (0, "", "")), \
                    mock.patch.object(matrix.labkit, "run_logged", logged):
                return matrix.run(args, root=root)

        args = argparse.Namespace(java="control-api", label="unit-jars", race=False, out=str(out), ledger=str(ledger))
        self.assertEqual(run(args, lambda *a, **k: 1), 2)
        record = json.loads((out / "result.json").read_text())
        self.assertEqual(record["exit_code"], 2)
        self.assertEqual(record["failure"]["step"], "jar-build")
        out2 = self.tmp / "attempt-missing"
        ledger2 = self.tmp / "ledger-missing.jsonl"
        args.out, args.ledger = str(out2), str(ledger2)
        self.assertEqual(run(args, lambda *a, **k: 0), 2)
        record = json.loads((out2 / "result.json").read_text())
        self.assertEqual(record["exit_code"], 2)
        self.assertIn("missing", record["failure"]["error"])

    def test_go_bin_rebuilds_an_existing_binary_and_records_build_info(self):
        root = git_repo(self.tmp / "repo-go")
        calls = []

        def run(command, cwd=None, env=None, capture_output=False, text=False):
            calls.append(list(command))
            if command[:2] == ["go", "version"]:
                return subprocess.CompletedProcess(command, 0, "go version go1.25.0 linux/amd64\n", "")
            if command[0] == "git":
                return subprocess.CompletedProcess(command, 0, "0123456789abcdef\n", "")
            if command[:2] == ["go", "build"]:
                out = pathlib.Path(command[command.index("-o") + 1])
                out.mkdir(parents=True, exist_ok=True)
                for name in go_bin.BINARIES:
                    path = out / name
                    path.write_text("#!/bin/sh\n")
                    path.chmod(0o755)
                return subprocess.CompletedProcess(command, 0, "", "")
            raise AssertionError(command)

        out = root / "build" / "go-bin"
        out.mkdir(parents=True)
        old = out / "control-api"
        old.write_text("old")
        old.chmod(0o755)
        with mock.patch.object(go_bin.subprocess, "run", run), mock.patch.object(go_bin.harness, "REPO", root):
            self.assertEqual(go_bin.main([]), 0)
        builds = [c for c in calls if c[:2] == ["go", "build"]]
        self.assertEqual(builds, [["go", "build", "-o", str(out) + "/", "./cmd/...", "./tests/e2e/wsprobe"]])
        self.assertEqual(old.read_text(), "#!/bin/sh\n")
        info = json.loads((out / "build-info.json").read_text())
        self.assertEqual(info["go_version"], "go version go1.25.0 linux/amd64")
        self.assertEqual(info["git_sha"], "0123456789abcdef")
        self.assertFalse(info["race"])
        calls.clear()
        with mock.patch.object(go_bin.subprocess, "run", run), mock.patch.object(go_bin.harness, "REPO", root):
            self.assertEqual(go_bin.main(["--race"]), 0)
        race_out = root / "build" / "go-bin-race"
        build = next(c for c in calls if c[:2] == ["go", "build"])
        self.assertIn("-race", build)
        self.assertEqual(build[build.index("-o") + 1], str(race_out) + "/")
        info = json.loads((race_out / "build-info.json").read_text())
        self.assertTrue(info["race"])
        self.assertEqual(info["go_version"], "go version go1.25.0 linux/amd64")
        self.assertEqual(info["git_sha"], "0123456789abcdef")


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

    @contextlib.contextmanager
    def fake_pidfds(self, identity, deliver, group_probe=None):
        pinned = {}

        def pin(pid):
            fd = os.open(os.devnull, os.O_RDONLY)
            pinned[fd] = (pid, identity(pid))
            return fd

        def send(fd, sig, info=None, flags=0):
            pid, original = pinned[fd]
            if flags:
                self.assertEqual((sig, info, flags), (0, None, harness._PIDFD_SIGNAL_PROCESS_GROUP))
                return group_probe(original)
            if original != identity(pid):
                raise ProcessLookupError
            deliver(pid, sig)

        with mock.patch.object(harness, "_in_group", return_value=False), \
                mock.patch.object(os, "pidfd_open", pin), mock.patch.object(harness, "_pidfd_running", return_value=True), \
                mock.patch.object(signal, "pidfd_send_signal", send):
            yield

    def test_frstack_verifies_saved_identity_after_opening_root_handle(self):
        frstack = scriptload.script("frstack")
        for replace in (False, True):
            with self.subTest(replace=replace):
                identities = {100: "original"}
                events = []

                def on_open(pid):
                    if replace:
                        identities[pid] = "replacement"
                    return identities[pid]

                def deliver(pid, sig):
                    events.append((identities[pid], sig))
                    if sig == signal.SIGTERM:
                        del identities[pid]

                with self.fake_pidfds(on_open, deliver), mock.patch.object(frstack, "harness", harness), \
                        mock.patch.object(frstack, "proc_starttime", identities.get), \
                        mock.patch.object(harness, "_start_ticks", identities.get), \
                        mock.patch.object(harness, "_running", side_effect=lambda p: p in identities), \
                        mock.patch.object(harness, "descendants", return_value=[]):
                    frstack._stop_matching({"device-sim": 100}, {"device-sim": "original"})
                if replace:
                    self.assertEqual(events, [])
                    self.assertEqual(identities, {100: "replacement"})
                else:
                    self.assertEqual(events, [("original", signal.SIGTERM)])
                    self.assertEqual(identities, {})

    def test_group_membership_after_term_requires_the_original_group(self):
        for mode in ("orphan", "reused group", "older kernel with live leader", "older kernel without witness"):
            with self.subTest(mode=mode):
                identities = {100: "leader"}
                signals = []

                def deliver(pid, sig):
                    signals.append((pid, sig))
                    if sig == signal.SIGTERM:
                        identities[303] = "late member"
                    if sig == signal.SIGKILL or mode != "older kernel with live leader":
                        del identities[pid]

                def group_probe(original):
                    self.assertEqual(original, "leader")
                    if mode == "reused group":
                        raise ProcessLookupError
                    if mode.startswith("older kernel"):
                        raise OSError(errno.EINVAL, "unsupported group probe")

                with self.fake_pidfds(identities.get, deliver, group_probe), \
                        mock.patch.object(harness, "_start_ticks", identities.get), \
                        mock.patch.object(harness, "_running", side_effect=lambda p: p in identities), \
                        mock.patch.object(harness, "descendants", return_value=[]), \
                        mock.patch.object(harness, "_in_group", return_value=True), \
                        mock.patch.object(harness, "_group_members", side_effect=lambda _: list(identities)), \
                        mock.patch.object(os, "getsid", return_value=100):
                    if mode == "older kernel without witness":
                        with self.assertRaisesRegex(RuntimeError, "confirm the identity"):
                            harness.stop_pid(100, grace=0)
                    else:
                        harness.stop_pid(100, grace=0)
                self.assertEqual(signals[0], (100, signal.SIGTERM))
                if mode in ("reused group", "older kernel without witness"):
                    self.assertEqual(signals, [(100, signal.SIGTERM)])
                    self.assertIn(303, identities)
                else:
                    self.assertIn((303, signal.SIGKILL), signals)
                    self.assertEqual(identities, {})

    def test_orphan_forked_on_term_is_gone_when_stop_returns(self):
        # Adopt only this fixture's orphans for the duration of the test so they can be waited for.
        prctl = ctypes.CDLL(None).prctl
        previous = ctypes.c_int()
        self.assertEqual(prctl(37, ctypes.byref(previous), 0, 0, 0), 0)  # PR_GET_CHILD_SUBREAPER
        self.assertEqual(prctl(36, 1, 0, 0, 0), 0)  # PR_SET_CHILD_SUBREAPER
        self.addCleanup(prctl, 36, previous.value, 0, 0, 0)
        worker = """
import os, pathlib, signal, sys
out = pathlib.Path(sys.argv[1])
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if os.fork() == 0:
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    signal.signal(signal.SIGTERM, signal.SIG_DFL)
    (out / "ready").write_text(str(os.getpid()))
    signal.sigwait({signal.SIGTERM})
    if os.fork() != 0:
        os._exit(0)
    (out / "late").write_text(str(os.getpid()))
signal.pause()
"""
        leader = subprocess.Popen([sys.executable, "-c", worker, str(self.tmp)], start_new_session=True)
        try:
            ready = self.tmp / "ready"
            deadline = time.monotonic() + 5
            while not (ready.exists() and ready.read_text()):
                self.assertLess(time.monotonic(), deadline)
                time.sleep(.01)
            harness.stop_pid(leader.pid, grace=.5)
            late = int((self.tmp / "late").read_text())
            self.assertEqual(os.getpgid(late), leader.pid)
            self.assertFalse(harness._running(late))
            self.assertFalse(harness._running(leader.pid))
        finally:
            try:
                os.killpg(leader.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            leader.wait(timeout=5)
            while True:
                try:
                    os.waitpid(-leader.pid, 0)
                except ChildProcessError:
                    break

    def test_child_forked_after_escalation_scan_is_reaped(self):
        prctl = ctypes.CDLL(None).prctl
        previous = ctypes.c_int()
        self.assertEqual(prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(prctl, 36, previous.value, 0, 0, 0)
        worker = """
import os, pathlib, signal, sys
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
print("ready", flush=True)
signal.sigwait({signal.SIGTERM})
sys.stdin.buffer.read(1)
if os.fork():
    os._exit(0)
print(os.getpid(), flush=True)
signal.pause()
"""
        scan = harness._group_members
        late = []
        with subprocess.Popen([sys.executable, "-c", worker], start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as leader:
            def line():
                import select
                self.assertTrue(select.select([leader.stdout], [], [], 5)[0], "fixture handshake timed out")
                return leader.stdout.readline().strip()

            def scan_then_fork(group):
                members = scan(group)
                if term_sent and not late:
                    leader.stdin.write(b"x")
                    leader.stdin.flush()
                    late.append(int(line()))
                    leader.wait(timeout=5)
                return members

            term_sent = []
            deliver = signal.pidfd_send_signal

            def send(fd, sig, *args):
                deliver(fd, sig, *args)
                if sig == signal.SIGTERM:
                    term_sent.append(True)

            try:
                self.assertEqual(line(), b"ready")
                with mock.patch.object(harness, "_group_members", scan_then_fork), \
                        mock.patch.object(signal, "pidfd_send_signal", send):
                    harness.stop_pid(leader.pid, grace=0)
                self.assertEqual(len(late), 1)
                self.assertFalse(harness._running(late[0]))
            finally:
                try:
                    os.killpg(leader.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                leader.wait(timeout=5)
                while True:
                    try:
                        os.waitpid(-leader.pid, 0)
                    except ChildProcessError:
                        break

    def test_member_that_forks_and_exits_before_it_is_pinned_is_followed(self):
        # Three generations: on TERM the leader L forks C and exits. The group scan lists C; before C is pinned it
        # forks D and exits. Seeing C (even exited, unpinned) must lead to another scan, which finds D.
        prctl = ctypes.CDLL(None).prctl
        previous = ctypes.c_int()
        self.assertEqual(prctl(37, ctypes.byref(previous), 0, 0, 0), 0)
        self.assertEqual(prctl(36, 1, 0, 0, 0), 0)
        self.addCleanup(prctl, 36, previous.value, 0, 0, 0)
        worker = """
import os, signal, sys
signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
print("ready", flush=True)
signal.sigwait({signal.SIGTERM})
if os.fork():
    os._exit(0)
print(os.getpid(), flush=True)
sys.stdin.buffer.read(1)
if os.fork():
    os._exit(0)
print(os.getpid(), flush=True)
signal.pause()
"""
        real_scan = harness._group_members
        state = {"term": False, "c": None, "d": None}
        with subprocess.Popen([sys.executable, "-c", worker], start_new_session=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as leader:
            def line():
                import select
                self.assertTrue(select.select([leader.stdout], [], [], 5)[0], "fixture handshake timed out")
                return leader.stdout.readline().strip()

            def exited(pid):
                try:
                    return pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] in "ZX"
                except OSError:
                    return True

            def scan(group):
                if state["term"] and state["c"] is None:
                    leader.wait(timeout=5)
                    state["c"] = int(line())
                    members = real_scan(group)
                    leader.stdin.write(b"x")
                    leader.stdin.flush()
                    state["d"] = int(line())
                    deadline = time.monotonic() + 5
                    while not exited(state["c"]):
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.01)
                    self.assertNotIn(state["d"], members)
                    return members
                return real_scan(group)

            deliver = signal.pidfd_send_signal

            def send(fd, sig, *args):
                deliver(fd, sig, *args)
                if sig == signal.SIGTERM:
                    state["term"] = True

            try:
                self.assertEqual(line(), b"ready")
                with mock.patch.object(harness, "_group_members", scan), \
                        mock.patch.object(signal, "pidfd_send_signal", send):
                    harness.stop_pid(leader.pid, grace=1)
                self.assertIsNotNone(state["d"])
                self.assertFalse(harness._running(state["d"]))
            finally:
                try:
                    os.killpg(leader.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                leader.wait(timeout=5)
                while True:
                    try:
                        os.waitpid(-leader.pid, 0)
                    except ChildProcessError:
                        break

    def test_child_replaced_before_its_pidfd_is_opened_is_excluded(self):
        identities = {100: "leader", 202: "child"}
        events = []

        def descendants(pid):
            return [202] if pid == 100 and identities.get(202) == "child" else []

        def identity_on_open(pid):
            if pid == 202:
                identities[pid] = "replacement"
            return identities.get(pid)

        def send(pid, sig):
            events.append((pid, sig))
            if sig == signal.SIGKILL:
                identities.pop(pid)

        with self.fake_pidfds(identity_on_open, send), mock.patch.object(os, "kill", send), \
                mock.patch.object(os, "killpg"), mock.patch.object(harness, "_start_ticks", identities.get), \
                mock.patch.object(harness, "_running", side_effect=lambda pid: pid in identities), \
                mock.patch.object(harness, "descendants", side_effect=descendants):
            harness.stop_pid(100, grace=0)
        self.assertEqual(events, [(100, signal.SIGTERM), (100, signal.SIGKILL)])
        self.assertEqual(identities, {202: "replacement"})

    def test_process_replaced_between_two_escalation_signals_is_untouched(self):
        identities = {100: "leader", 202: "child", 303: "sibling"}
        events = []

        def send(pid, sig):
            if sig == signal.SIGKILL:
                events.append((pid, identities.pop(pid)))
                if pid == 100:
                    identities[202] = "replacement"

        with self.fake_pidfds(identities.get, send), mock.patch.object(os, "kill", send), \
                mock.patch.object(os, "killpg"), mock.patch.object(harness, "_start_ticks", identities.get), \
                mock.patch.object(harness, "_running", side_effect=lambda pid: pid in identities), \
                mock.patch.object(harness, "descendants", side_effect=lambda pid: [202, 303] if pid == 100 else []):
            harness.stop_pid(100, grace=0)
        self.assertEqual(events, [(100, "leader"), (303, "sibling")])
        self.assertEqual(identities, {202: "replacement"})

    def test_stop_pid_sigkill_skips_a_pid_that_exited_or_was_reused(self):
        killed = []
        dead = set()
        phase = {"term": False}

        def kill(pid, sig):
            killed.append((pid, sig))
            if sig == signal.SIGKILL:
                dead.add(pid)

            if sig == signal.SIGTERM and pid == 300:
                phase["term"] = True

        def running(pid):
            if pid in dead:
                return False
            if not phase["term"]:
                return pid in (100, 200, 300)
            return pid in (100, 300)

        def start_ticks(pid):
            if pid == 300 and phase["term"]:
                return "999"
            return {100: "10", 200: "20", 300: "30"}[pid]

        with self.fake_pidfds(start_ticks, kill), mock.patch.object(harness.os, "kill", kill), \
                mock.patch.object(harness.os, "killpg"), \
                mock.patch.object(harness, "_running", running), \
                mock.patch.object(harness, "_start_ticks", start_ticks), \
                mock.patch.object(harness, "descendants", lambda pid: [200, 300]):
            harness.stop_pid(100, grace=0)
        self.assertCountEqual([pid for pid, sig in killed if sig == signal.SIGTERM], [100, 200, 300])
        self.assertEqual([pid for pid, sig in killed if sig == signal.SIGKILL], [100])

    def test_stop_pid_only_rescans_known_survivors_of_a_reused_root(self):
        sent = []
        gone = set()
        scans = []

        def descendants(pid):
            if sent:
                scans.append(pid)
            if pid == 100:
                return [202, 204] if not sent else [303]
            return []

        def ticks(pid):
            if pid == 204 and not sent:
                return None
            return "replacement" if pid == 100 and sent else str(pid)

        def kill(pid, sig):
            sent.append((pid, sig))
            if sig == signal.SIGKILL:
                gone.add(pid)

        with self.fake_pidfds(ticks, kill), mock.patch.object(harness.os, "kill", kill), mock.patch.object(harness.os, "killpg") as group, \
                mock.patch.object(harness, "descendants", descendants), \
                mock.patch.object(harness, "_start_ticks", ticks), \
                mock.patch.object(harness, "_running", side_effect=lambda pid: pid not in gone):
            harness.stop_pid(100, grace=0)
        self.assertEqual(scans, [202])
        self.assertEqual([pid for pid, sig in sent if sig == signal.SIGKILL], [202])
        self.assertEqual([p for p, sig in sent if sig == signal.SIGTERM], [100, 202])
        group.assert_not_called()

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

    def test_a_failed_probe_is_recorded_at_the_probe_step(self):
        self.assertIs(console.labkit, console.lab_run.labkit)
        self.check_console_probe()

    def test_console_signal_while_recording_the_go_probe_keeps_its_failure(self):
        self.check_console_probe(interrupt="record")

    def test_signal_on_return_from_failed_child_preserves_probe_log(self):
        self.check_console_probe(interrupt="return")

    def test_failed_http_check_survives_signal_in_next_probe(self):
        self.check_console_probe(interrupt="running", health=503)

    def test_failed_http_check_precedes_a_failed_probe(self):
        self.check_console_probe(health=503)

    def test_console_signal_to_runner_and_go_probe_together_is_interrupted(self):
        # The session's whole process tree receives SIGTERM: the probe dies of the same signal as the runner.
        root = git_repo(self.tmp / "repo")
        for path, data in (("java/wsprobe/target/wsprobe.jar", b"jar"), ("build/go-bin/wsprobe", b"go")):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_bytes(data)
        html = '<html><script src="/app.js"></script></html>'
        devices = json.dumps({"devices": [{"device_id": name, "state": "ONLINE"}
                                          for name in console.FLOOR_DEVICES]}).encode()

        def fetch(url, token=None, timeout=5):
            if url.endswith("/app.js"):
                return 200, b"js"
            if url.endswith("/healthz"):
                return 200, b"ok"
            if "/api/v1/devices" in url:
                return 200, devices
            return 200, html.encode()

        real_capture = console.labkit.capture
        child = ("import os, signal, time; time.sleep(.3); os.kill(os.getppid(), signal.SIGTERM); "
                 "os.kill(os.getpid(), signal.SIGTERM); time.sleep(30)")
        started = []

        def capture(command, cwd=None, timeout=120, env=None, attempt=None):
            cmd = [str(c) for c in command]
            if "config" in cmd:
                return 0, '{"services": {}}', ""
            if any(arg.endswith("/index.html") for arg in cmd):
                return 0, html, ""
            if cmd and cmd[0].endswith("build/go-bin/wsprobe"):
                started.append(True)
                return real_capture([sys.executable, "-c", child], cwd=cwd, timeout=20, env=env, attempt=attempt)
            if cmd and "java-bin/wsprobe" in cmd[0]:
                return 0, "ws_terminal_status=SUCCEEDED\n", ""
            return 0, "", ""

        def run_logged(command, log, cwd, env=None, timeout=None, input_bytes=None):
            pathlib.Path(log).parent.mkdir(parents=True, exist_ok=True)
            pathlib.Path(log).write_text("ok\n")
            return 0

        out, ledger = self.tmp / "tree-signal", self.tmp / "tree-signal.jsonl"
        args = console.parser().parse_args([
            "--label", "unit-probe", "--image-set", "go", "--out", str(out), "--ledger", str(ledger),
            "--lock", str(self.tmp / "lock"), "--lock-timeout", "5",
        ])
        watch = mock.Mock(tags=dict.fromkeys(console.images_for("go").values(), "sha256:img"), seen_at="fixture")
        watch.start.return_value = watch
        with mock.patch.object(console.labkit, "TopologyWatch", return_value=watch), \
                mock.patch.object(console, "fetch", fetch), \
                mock.patch.object(console.labkit, "capture", capture), \
                mock.patch.object(console.labkit, "run_logged", run_logged), \
                mock.patch.object(console.labkit, "image_id", lambda _name, output=None: "sha256:img"):
            code = console.run(args, root=root)
        record = json.loads((out / "run.json").read_text())
        lines = labkit.read_ledger(ledger)
        self.assertEqual(started, [True])
        self.assertEqual([line["event"] for line in lines], ["start", "end"])
        self.assertEqual([code, record["exit_code"], lines[-1]["exit_code"]], [2, 2, 2])
        self.assertEqual([record["verdict"], lines[-1]["verdict"]], ["interrupted", "interrupted"])
        self.assertIsNone(record["failure"])
        self.assertEqual(record["signal"], "SIGTERM")
        self.assertTrue(sigs.is_interrupted(record, lines))

    def check_console_probe(self, interrupt=None, health=200):
        root = git_repo(self.tmp / "repo")
        jar = root / "java" / "wsprobe" / "target" / "wsprobe.jar"
        jar.parent.mkdir(parents=True)
        jar.write_bytes(b"jar")
        go_probe = root / "build" / "go-bin" / "wsprobe"
        go_probe.parent.mkdir(parents=True)
        go_probe.write_bytes(b"go")
        html = '<html><script src="/app.js"></script></html>'
        devices = json.dumps({"devices": [{"device_id": name, "state": "ONLINE"}
                                          for name in console.FLOOR_DEVICES]}).encode()

        def fetch(url, token=None, timeout=5):
            if url.endswith("/app.js"):
                return 200, b"js"
            if url.endswith("/healthz"):
                return health, b"ok"
            if "/api/v1/devices" in url:
                return 200, devices
            return 200, html.encode()

        cases = {
            "go exits non-zero": ((1, "ws_terminal_status=FAILED\n", ""), (0, "ws_terminal_status=SUCCEEDED\n", ""),
                                  "probe-go", "probe-go.log"),
            "go exits non-zero with marker": ((1, "ws_terminal_status=SUCCEEDED\n", ""), (0, "ws_terminal_status=SUCCEEDED\n", ""),
                                              "probe-go", "probe-go.log"),
            "java lacks the succeeded line": ((0, "ws_terminal_status=SUCCEEDED\n", ""), (0, "no status\n", ""),
                                              "probe-java", "probe-java.log"),
        }
        if interrupt or health != 200:
            cases = {"go exits non-zero with marker": cases["go exits non-zero with marker"]}
        for name, (go_reply, java_reply, step, output) in cases.items():
            with self.subTest(name):
                out = self.tmp / name.replace(" ", "-")
                ledger = self.tmp / (name.replace(" ", "-") + ".jsonl")

                real_capture = console.labkit.capture

                def capture(command, cwd=None, timeout=120, env=None, attempt=None):
                    cmd = [str(c) for c in command]
                    if "config" in cmd:
                        return 0, '{"services": {}}', ""
                    if any(arg.endswith("/index.html") for arg in cmd):
                        return 0, html, ""
                    if cmd and cmd[0].endswith("build/go-bin/wsprobe"):
                        if interrupt == "return":
                            result = real_capture([sys.executable, "-c",
                                                   "print('ws_terminal_status=SUCCEEDED'); raise SystemExit(1)"],
                                                  cwd=cwd, timeout=timeout, env=env, attempt=attempt)
                            delivered.append(True)
                            signal.raise_signal(signal.SIGTERM)
                            return result
                        if interrupt == "running":
                            self.assertFalse(json.loads((out / "checks.json").read_text())["healthz"]["ok"])
                            delivered.append(True)
                            return real_capture([sys.executable, "-c",
                                                 "import os,signal,time; os.kill(os.getppid(), signal.SIGTERM); time.sleep(30)"],
                                                cwd=cwd, timeout=5, env=env, attempt=attempt)
                        return go_reply
                    if cmd and "java-bin/wsprobe" in cmd[0]:
                        return java_reply
                    return 0, "", ""

                def run_logged(command, log, cwd, env=None, timeout=None, input_bytes=None):
                    pathlib.Path(log).parent.mkdir(parents=True, exist_ok=True)
                    pathlib.Path(log).write_text("ok\n")
                    return 0

                args = console.parser().parse_args([
                    "--label", "unit-probe", "--image-set", "go", "--out", str(out), "--ledger", str(ledger),
                    "--lock", str(self.tmp / "lock"), "--lock-timeout", "5",
                ])
                watch = mock.Mock(tags=dict.fromkeys(console.images_for("go").values(), "sha256:img"),
                                  seen_at="fixture")
                watch.start.return_value = watch
                resolve = console.labkit.Attempt.relative_output
                delivered = []

                def resolve_probe(attempt, path):
                    if interrupt == "record" and not delivered and pathlib.Path(path).name == "probe-go.log":
                        delivered.append(True)
                        signal.raise_signal(signal.SIGTERM)
                    return resolve(attempt, path)

                with mock.patch.object(console.labkit.Attempt, "relative_output", resolve_probe), \
                        mock.patch.object(console.labkit, "TopologyWatch", return_value=watch), \
                        mock.patch.object(console, "fetch", fetch), \
                        mock.patch.object(console.labkit, "capture", capture), \
                        mock.patch.object(console.labkit, "run_logged", run_logged), \
                        mock.patch.object(console.labkit, "image_id", lambda _name, output=None: "sha256:img"):
                    code = console.run(args, root=root)
                record = json.loads((out / "run.json").read_text())
                if health != 200:
                    step, output = "checks", "checks.json"
                    self.assertEqual(record["failure"]["error"], "healthz: GET /healthz 503")
                    self.assertFalse(record["checks"]["healthz"]["ok"])
                else:
                    self.assertIn(step.removeprefix("probe-"), record["failure"]["error"])
                    if name == "go exits non-zero with marker":
                        self.assertEqual(record["failure"]["error"], "go probe exit 1")
                    self.assertTrue(all(check["ok"] for check in record["checks"].values()))
                self.assertEqual(record["failure"]["step"], step)
                self.assertEqual(record["failure"]["output"], output)

                if interrupt:
                    self.assertEqual(delivered, [True])
                    lines = labkit.read_ledger(ledger)
                    self.assertEqual([line["event"] for line in lines], ["start", "end"])
                    self.assertEqual([code, record["exit_code"], lines[-1]["exit_code"]], [2, 2, 2])
                    self.assertEqual([record["verdict"], lines[-1]["verdict"]], ["failed", "failed"])
                    self.assertEqual(record["signal"], "SIGTERM")
                    self.assertTrue((out / output).is_file())
                    self.assertFalse(sigs.is_interrupted(record, lines))
                    if interrupt == "return":
                        self.assertEqual((out / output).read_text().strip(), "ws_terminal_status=SUCCEEDED")
                    if interrupt == "running":
                        self.assertNotIn("go", record["probes"])
                    continue
                self.assertEqual(code, 1)
                self.assertTrue(record["provenance"]["ok"])
                for probe, (exit_code, stdout, _) in (("go", go_reply), ("java", java_reply)):
                    self.assertEqual(record["probes"][probe], {"exit_code": exit_code, "log": f"probe-{probe}.log",
                                     "terminal_succeeded": "ws_terminal_status=SUCCEEDED" in stdout})
                checker = scriptload.repo_script("docs/evidence/2026-12-02-phase3-harness/check.py")
                problems, _ = checker.recompute("console-e2e", out, record)
                expected = [record["failure"]["error"]]
                if health != 200:
                    expected.append("go probe exit 1")
                self.assertEqual(problems, expected)
                self.assertEqual(record["problems"], expected)


if __name__ == "__main__":
    unittest.main()
