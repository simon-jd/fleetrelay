"""Group signals after a child may have been reaped go through its pidfd, not a reusable number.

No Docker. Ledgers, locks and output directories are temporary. Labels do not start with p3-.
"""
import contextlib
import errno
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import scriptload

harness = scriptload.load("harness", os.path.join(scriptload.SCRIPTS, "harness.py"))
labkit = scriptload.load("labkit", os.path.join(scriptload.SCRIPTS, "labkit.py"))
matrix = scriptload.script("runtime-matrix")

# /proc/<pid>/stat field 5 is the process group (field 3 of the tokens after comm).
_EMPTY = "numeric group signal reached an id with no live member"
_NUMBER = "numeric group signal was used while the leader pidfd could address the group"
_LIVE = "a live member was not signalled by number"
_GRACE = 0.4

_ALONE = """
import os, pathlib, signal, sys
pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))
os.kill(os.getppid(), signal.SIGTERM)
os.kill(os.getpid(), signal.SIGTERM)
"""

_DESCENDANT = """
import os, pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
    os._exit(0)
pathlib.Path(sys.argv[1]).write_text("%s %s" % (os.getpid(), child))
os.kill(os.getppid(), signal.SIGTERM)
time.sleep(60)
"""

_ORPHAN = """
import os, pathlib, signal, sys, time
child = os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
    os._exit(0)
pathlib.Path(sys.argv[1]).write_text("%s %s" % (os.getpid(), child))
os.kill(os.getppid(), signal.SIGTERM)
os.kill(os.getpid(), signal.SIGTERM)
time.sleep(60)
"""

_LIVE_LEADER = """
import os, pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = os.fork()
if child == 0:
    time.sleep(60)
    os._exit(0)
pathlib.Path(sys.argv[1]).write_text("%s %s" % (os.getpid(), child))
time.sleep(60)
"""

_GO_ALONE = """#!/usr/bin/env python3
import os, pathlib
pathlib.Path(os.environ["FRJ_P317_PID"]).write_text(str(os.getpid()))
raise SystemExit(0)
"""

_GO_ORPHAN = """#!/usr/bin/env python3
import os, pathlib, signal, time
child = os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    time.sleep(60)
    os._exit(0)
pathlib.Path(os.environ["FRJ_P317_PID"]).write_text("%s %s" % (os.getpid(), child))
raise SystemExit(0)
"""

_GO_LIVE_LEADER = """#!/usr/bin/env python3
import os, pathlib, signal, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
child = os.fork()
if child == 0:
    time.sleep(60)
    os._exit(0)
pathlib.Path(os.environ["FRJ_P317_PID"]).write_text("%s %s" % (os.getpid(), child))
time.sleep(60)
"""


class _Stop(BaseException):
    """Stands in for SystemExit from terminate_on_signals."""


def live_members(pgid):
    """Live processes whose /proc/<pid>/stat field 5 is pgid. Zombies are not live."""
    found = []
    if pgid is None:
        return found
    for name in os.listdir("/proc"):
        if not name.isdecimal():
            continue
        try:
            text = pathlib.Path("/proc", name, "stat").read_text()
            fields = text.rsplit(")", 1)[1].split()
            if int(fields[2]) != pgid or fields[0] in ("Z", "X"):
                continue
        except (OSError, IndexError, ValueError):
            continue
        found.append(int(name))
    return found


def running(pid):
    try:
        text = pathlib.Path("/proc", str(pid), "stat").read_text()
    except OSError:
        return False
    return text.rsplit(")", 1)[1].split()[0] not in ("Z", "X")


def fd_count():
    return len(os.listdir("/proc/self/fd"))


def git_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=unit", "-c", "user.email=unit@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    return path


def kill_recorded(pids):
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


@contextlib.contextmanager
def recording(pgid_fn, einval=False):
    """Record every numeric group signal and every pidfd group signal, with the live members at the call."""
    numeric = []
    handled = []
    real_killpg = os.killpg
    real_send = signal.pidfd_send_signal
    flag = harness._PIDFD_SIGNAL_PROCESS_GROUP

    def killpg(pgid, sig):
        numeric.append({"pgid": int(pgid), "sig": sig, "members": live_members(int(pgid)), "at": time.monotonic()})
        return real_killpg(pgid, sig)

    def send(fd, sig, info=None, flags=0):
        if flags & flag:
            pgid = pgid_fn()
            handled.append({"sig": sig, "members": live_members(pgid), "at": time.monotonic()})
            if einval:
                raise OSError(errno.EINVAL, "unsupported group signal")
        return real_send(fd, sig, info, flags)

    with mock.patch("os.killpg", killpg), mock.patch("signal.pidfd_send_signal", send):
        yield numeric, handled


def bare(calls):
    return [call for call in calls if not call["members"]]


class GroupSignalTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.root = git_repo(self.tmp / "repo")
        self.ledger = self.tmp / "ledger.jsonl"
        self.pids = []

    def tearDown(self):
        kill_recorded(self.pids)
        self._tmp.cleanup()

    def kill_on_cleanup(self, ready):
        """Also when a test stops before it read the pids its children wrote."""
        self.addCleanup(lambda: kill_recorded(self.pids_from(ready)))

    def pids_from(self, ready):
        if not ready.is_file() or not ready.read_text().strip():
            return []
        pids = [int(part) for part in ready.read_text().split()]
        self.pids.extend(pids)
        return pids

    def run_logged(self, script, label, einval=False, grace=None):
        ready = self.tmp / (label + ".pid")
        self.kill_on_cleanup(ready)
        log = self.tmp / (label + ".log")
        out = self.tmp / "out" / label

        def pgid():
            pids = self.pids_from(ready)
            return pids[0] if pids else None

        def body(attempt):
            with attempt.stage("lab", log):
                with attempt.defer_signals():
                    labkit.run_logged([sys.executable, "-c", script, str(ready)], log, self.root, attempt=attempt)
                    self.fail("run_logged returned; the attempt was not interrupted")

        attempt = labkit.Attempt("lab-run", label, out, self.root, self.ledger)
        real_stop = labkit.stop_group

        def stop_group(*args, **kwargs):
            if grace is not None:
                kwargs["grace"] = grace
            return real_stop(*args, **kwargs)

        before = fd_count()
        with recording(pgid, einval=einval) as (numeric, handled), mock.patch.object(labkit, "stop_group", stop_group):
            code = labkit.run_attempt(attempt, body, lambda _attempt: [], None)
        self.assertEqual(fd_count(), before, "a pidfd was left open")
        pids = self.pids_from(ready)
        record = {}
        if attempt.path.is_file():
            record = json.loads(attempt.path.read_text())
        return code, record, numeric, handled, pids

    def assert_interrupted(self, code, record, label):
        self.assertEqual(code, 2)
        self.assertEqual(record.get("verdict"), "interrupted")
        self.assertEqual(record.get("signal"), "SIGTERM")
        self.assertIsNone(record.get("failure"))
        self.assertEqual(record.get("exit_code"), 2)
        lines = [line for line in labkit.read_ledger(self.ledger) if line["label"] == label and line["event"] == "end"]
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["verdict"], lines[0]["exit_code"], lines[0]["signal"]), ("interrupted", 2, "SIGTERM"))

    def test_reaped_child_alone_is_interrupted_without_a_numeric_group_signal(self):
        # The child is alone in its session, dies of SIGTERM, and the attempt already holds SIGTERM.
        code, record, numeric, handled, _pids = self.run_logged(_ALONE, "unit-reaped")
        self.assert_interrupted(code, record, "unit-reaped")
        self.assertEqual(bare(numeric), [], _EMPTY)
        self.assertTrue(handled, "no group signal was attempted through the leader pidfd")

    def test_descendant_that_ignores_term_is_killed_after_the_grace_period(self):
        code, record, numeric, handled, pids = self.run_logged(_DESCENDANT, "unit-desc", grace=_GRACE)
        self.assert_interrupted(code, record, "unit-desc")
        self.assertGreaterEqual(len(pids), 2)
        deadline = time.monotonic() + 5
        while running(pids[1]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(running(pids[1]), "the descendant that ignored TERM was still running")
        events = sorted(handled + numeric, key=lambda row: row["at"])
        term = next(row for row in events if row["sig"] == signal.SIGTERM)
        kill = next(row for row in events if row["sig"] == signal.SIGKILL)
        self.assertGreaterEqual(kill["at"] - term["at"], _GRACE - 0.05)
        self.assertIn(pids[1], term["members"])
        self.assertEqual(numeric, [], _NUMBER)

    def test_einval_skips_a_reaped_empty_group_and_signals_a_live_member(self):
        code, record, empty_numeric, _handled, _pids = self.run_logged(_ALONE, "unit-einval-empty", einval=True)
        self.assert_interrupted(code, record, "unit-einval-empty")
        self.assertEqual(bare(empty_numeric), [], _EMPTY)
        code, record, live_numeric, _handled, pids = self.run_logged(_ORPHAN, "unit-einval-live", einval=True)
        self.assert_interrupted(code, record, "unit-einval-live")
        self.assertGreaterEqual(len(pids), 2)
        deadline = time.monotonic() + 5
        while running(pids[1]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(running(pids[1]), "the live member was not stopped on the fallback")
        self.assertTrue(any(call["members"] for call in live_numeric), _LIVE)
        self.assertEqual(bare(live_numeric), [], _EMPTY)

    def test_reaped_leader_descendant_is_stopped_through_the_pidfd(self):
        # The leader dies of SIGTERM and is reaped by wait_for_result before stop_group runs; its
        # descendant ignores TERM. The pidfd still names the original group, so KILL reaches it.
        code, record, numeric, handled, pids = self.run_logged(_ORPHAN, "unit-reaped-desc", grace=_GRACE)
        self.assert_interrupted(code, record, "unit-reaped-desc")
        self.assertGreaterEqual(len(pids), 2)
        deadline = time.monotonic() + 5
        while running(pids[1]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(running(pids[1]), "the descendant of the reaped leader was still running")
        self.assertEqual(numeric, [], _NUMBER)
        term = [row for row in handled if row["sig"] == signal.SIGTERM]
        self.assertTrue(term and pids[1] in term[0]["members"], "TERM did not see the descendant in the group")
        self.assertTrue(any(row["sig"] == signal.SIGKILL for row in handled))

    def test_pidfd_open_failure_skips_an_empty_group_and_signals_a_live_member(self):
        failure = OSError(errno.ENOSYS, "pidfd_open unavailable")
        with mock.patch.object(os, "pidfd_open", side_effect=failure):
            code, record, empty_numeric, empty_handled, _pids = self.run_logged(_ALONE, "unit-nofd-empty")
            self.assert_interrupted(code, record, "unit-nofd-empty")
            self.assertEqual(empty_handled, [], "a pidfd signal was sent without a pidfd")
            self.assertEqual(bare(empty_numeric), [], _EMPTY)
            code, record, live_numeric, _handled, pids = self.run_logged(_ORPHAN, "unit-nofd-live", grace=_GRACE)
        self.assert_interrupted(code, record, "unit-nofd-live")
        self.assertGreaterEqual(len(pids), 2)
        deadline = time.monotonic() + 5
        while running(pids[1]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(running(pids[1]), "the live member was not stopped without a pidfd")
        self.assertTrue(any(call["members"] for call in live_numeric), _LIVE)
        self.assertEqual(bare(live_numeric), [], _EMPTY)

    def test_fallback_skips_a_number_held_by_a_different_session_leader(self):
        # A reuser that called setsid has pid, process group and session all equal to the number, so the
        # /proc scan alone would take it for a member of the child's group. The leader's start time does not.
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.pids.append(other.pid)
        try:
            start = harness._start_ticks(other.pid)
            self.assertIsNotNone(start)
            with recording(lambda: other.pid) as (numeric, _handled):
                harness.signal_child_group(None, other.pid, other.pid, signal.SIGTERM, "not-" + start)
                harness.signal_child_group(None, other.pid, other.pid, signal.SIGTERM, None)
            self.assertEqual(numeric, [], "a number held by another process was signalled as the child's group")
            self.assertIsNone(other.poll())
            with recording(lambda: other.pid) as (numeric, _handled):
                harness.signal_child_group(None, other.pid, other.pid, signal.SIGTERM, start)
            self.assertEqual([call["pgid"] for call in numeric], [other.pid], _LIVE)
            self.assertEqual(other.wait(timeout=5), -signal.SIGTERM)
        finally:
            if other.poll() is None:
                other.kill()
                other.wait(timeout=5)

    def test_timeout_on_the_fallback_stops_a_live_leader_and_its_descendant(self):
        # The leader is not reaped when the timeout fires, so /proc/<number> is the leader itself and only
        # the start time child_group recorded lets the numeric TERM and KILL through.
        real_stop = labkit.stop_group
        for case, einval, open_failure in (("einval", True, None),
                                           ("nofd", False, OSError(errno.ENOSYS, "pidfd_open unavailable"))):
            with self.subTest(case=case):
                ready = self.tmp / ("timeout-" + case + ".pid")
                self.kill_on_cleanup(ready)
                patches = contextlib.ExitStack()
                with patches:
                    if open_failure is not None:
                        patches.enter_context(mock.patch.object(os, "pidfd_open", side_effect=open_failure))
                    patches.enter_context(mock.patch.object(labkit, "stop_group",
                                                            lambda proc, group, grace=10.0: real_stop(proc, group,
                                                                                                      _GRACE)))
                    numeric, _handled = patches.enter_context(recording(lambda: None, einval=einval))
                    before = fd_count()
                    code = labkit.run_logged([sys.executable, "-c", _LIVE_LEADER, str(ready)],
                                             self.tmp / ("timeout-" + case + ".log"), self.root, timeout=1.5)
                    self.assertEqual(fd_count(), before, "a pidfd was left open")
                self.assertEqual(code, 124)
                pids = self.pids_from(ready)
                self.assertEqual(len(pids), 2, "the leader did not start its descendant before the timeout")
                deadline = time.monotonic() + 5
                while any(running(pid) for pid in pids) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual([pid for pid in pids if running(pid)], [], "the timed-out group was still running")
                self.assertEqual([(call["pgid"], call["sig"]) for call in numeric],
                                 [(pids[0], signal.SIGTERM), (pids[0], signal.SIGKILL)], _LIVE)
                self.assertEqual(sorted(numeric[0]["members"]), sorted(pids))

    def test_signal_while_the_pin_opens_still_stops_the_group(self):
        # A real SIGTERM lands inside child_group, after Popen has returned and before run_logged's wait.
        pinned = []
        real_child_group = labkit.harness.child_group
        real_ticks = labkit.harness._start_ticks

        def child_group(pid):
            pinned.append(int(pid))
            return real_child_group(pid)

        def start_ticks(pid):
            if pinned and int(pid) == pinned[0] and len(pinned) == 1:
                pinned.append("signalled")
                os.kill(os.getpid(), signal.SIGTERM)
            return real_ticks(pid)

        log = self.tmp / "window.log"

        def body(attempt):
            with attempt.stage("lab", log):
                labkit.run_logged([sys.executable, "-c", "import time; time.sleep(30)"], log, self.root,
                                  timeout=5, attempt=attempt)
            self.fail("run_logged returned; the attempt was not interrupted")

        attempt = labkit.Attempt("lab-run", "unit-window", self.tmp / "out" / "unit-window", self.root, self.ledger)
        before = fd_count()
        with mock.patch.object(labkit.harness, "child_group", child_group), \
                mock.patch.object(labkit.harness, "_start_ticks", start_ticks), \
                recording(lambda: pinned[0] if pinned else None) as (numeric, handled):
            code = labkit.run_attempt(attempt, body, lambda _attempt: [], None)
        self.assertEqual(fd_count(), before, "a pidfd was left open")
        self.assertIn("signalled", pinned, "the signal was not delivered while the pin was opening")
        self.pids.append(pinned[0])
        self.assert_interrupted(code, json.loads(attempt.path.read_text()), "unit-window")
        self.assertFalse(running(pinned[0]), "the child was left running after an interruption during the pin")
        term = [row for row in handled if row["sig"] == signal.SIGTERM]
        self.assertTrue(term and pinned[0] in term[0]["members"], "TERM did not reach the live child's group")
        self.assertEqual(numeric, [], _NUMBER)

    def _fake_go(self, name, body):
        path = self.tmp / name
        path.mkdir()
        go = path / "go"
        go.write_text(body)
        go.chmod(0o755)
        return path

    def run_go(self, body, label, einval=False, timeout_s=30, raises=None):
        ready = self.tmp / (label + ".pid")
        self.kill_on_cleanup(ready)
        fake = self._fake_go(label + "-bin", body)
        saved = os.environ.get("PATH"), os.environ.get("FRJ_P317_PID")
        os.environ["PATH"] = str(fake) + os.pathsep + os.environ["PATH"]
        os.environ["FRJ_P317_PID"] = str(ready)

        def pgid():
            pids = self.pids_from(ready)
            return pids[0] if pids else None

        before = fd_count()
        try:
            with recording(pgid, einval=einval) as (numeric, handled):
                if raises is None:
                    code = matrix.run_go_test(self.root, self.root / "bin", "dsn", "127.0.0.1:1",
                                              self.tmp / (label + ".log"), timeout_s=timeout_s)
                else:
                    # The pidfd check below still runs when run_go_test is expected to raise.
                    with self.assertRaises(raises):
                        matrix.run_go_test(self.root, self.root / "bin", "dsn", "127.0.0.1:1",
                                           self.tmp / (label + ".log"), timeout_s=timeout_s)
                    code = None
        finally:
            if saved[0] is None:
                os.environ.pop("PATH", None)
            else:
                os.environ["PATH"] = saved[0]
            if saved[1] is None:
                os.environ.pop("FRJ_P317_PID", None)
            else:
                os.environ["FRJ_P317_PID"] = saved[1]
        self.assertEqual(fd_count(), before, "a pidfd was left open")
        return code, numeric, handled, self.pids_from(ready)

    def test_run_go_test_reaped_leader_is_not_signalled_by_number(self):
        code, numeric, handled, _pids = self.run_go(_GO_ALONE, "unit-go-reaped")
        self.assertEqual(code, 0)
        self.assertEqual(bare(numeric), [], _EMPTY)
        self.assertTrue(handled, "no group signal was attempted through the leader pidfd")

    def test_run_go_test_descendant_is_stopped_through_the_pidfd(self):
        code, numeric, handled, pids = self.run_go(_GO_ORPHAN, "unit-go-desc")
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(pids), 2)
        deadline = time.monotonic() + 5
        while running(pids[1]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(running(pids[1]), "the descendant was still running")
        self.assertEqual(numeric, [], _NUMBER)
        term = [row for row in handled if row["sig"] == signal.SIGTERM]
        self.assertTrue(term and pids[1] in term[0]["members"], "TERM did not see the descendant in the group")
        self.assertTrue(any(row["sig"] == signal.SIGKILL for row in handled))

    def test_run_go_test_einval_skips_an_empty_group_and_signals_a_live_member(self):
        code, empty_numeric, _handled, _pids = self.run_go(_GO_ALONE, "unit-go-einval-empty", einval=True)
        self.assertEqual(code, 0)
        self.assertEqual(bare(empty_numeric), [], _EMPTY)
        code, live_numeric, _handled, pids = self.run_go(_GO_ORPHAN, "unit-go-einval-live", einval=True)
        self.assertEqual(code, 0)
        self.assertGreaterEqual(len(pids), 2)
        deadline = time.monotonic() + 5
        while running(pids[1]) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(running(pids[1]), "the live member was not stopped on the fallback")
        self.assertTrue(any(call["members"] for call in live_numeric), _LIVE)
        self.assertEqual(bare(live_numeric), [], _EMPTY)

    def test_run_go_test_timeout_on_the_fallback_kills_a_live_leader_and_its_descendant(self):
        code, numeric, _handled, pids = self.run_go(_GO_LIVE_LEADER, "unit-go-timeout", einval=True, timeout_s=1.5)
        self.assertEqual(code, -signal.SIGKILL)
        self.assertEqual(len(pids), 2, "the leader did not start its descendant before the timeout")
        deadline = time.monotonic() + 5
        while any(running(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual([pid for pid in pids if running(pid)], [], "the timed-out group was still running")
        self.assertTrue(numeric, _LIVE)
        self.assertEqual((numeric[0]["pgid"], numeric[0]["sig"]), (pids[0], signal.SIGKILL), _LIVE)
        self.assertEqual(sorted(numeric[0]["members"]), sorted(pids))
        self.assertEqual(bare(numeric), [], _EMPTY)

    def test_run_go_test_signal_while_the_pin_opens_still_stops_the_group(self):
        # The exception is raised inside child_group only after the fake go test has forked its
        # descendant, so the re-pin has to stop a group with two live members.
        pinned = []
        ready = self.tmp / "unit-go-window.pid"
        real_child_group = matrix.harness.child_group
        real_ticks = matrix.harness._start_ticks

        def child_group(pid):
            pinned.append(int(pid))
            return real_child_group(pid)

        def start_ticks(pid):
            if pinned and int(pid) == pinned[0] and len(pinned) == 1:
                pinned.append("signalled")
                deadline = time.monotonic() + 5
                while (not ready.is_file() or len(ready.read_text().split()) < 2) and time.monotonic() < deadline:
                    time.sleep(0.02)
                raise _Stop()
            return real_ticks(pid)

        with mock.patch.object(matrix.harness, "child_group", child_group), \
                mock.patch.object(matrix.harness, "_start_ticks", start_ticks):
            _code, numeric, handled, pids = self.run_go(_GO_LIVE_LEADER, "unit-go-window", timeout_s=30,
                                                        raises=_Stop)
        self.assertIn("signalled", pinned, "the exception was not raised while the pin was opening")
        self.assertEqual(len(pids), 2, "the leader did not start its descendant before the exception")
        self.assertEqual(pids[0], pinned[0])
        deadline = time.monotonic() + 5
        while any(running(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual([pid for pid in pids if running(pid)], [],
                         "the go test was left running after an exception during the pin")
        term = [row for row in handled if row["sig"] == signal.SIGTERM]
        self.assertTrue(term and sorted(pids) == sorted(term[0]["members"]),
                        "TERM did not reach the leader and its descendant through the pidfd")
        self.assertEqual(numeric, [], _NUMBER)

if __name__ == "__main__":
    unittest.main()
