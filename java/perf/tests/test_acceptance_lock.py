"""Acceptance-lock holders: the measurement's own flock is not a quiet-window hit."""
import fcntl
import os
import pathlib
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import scriptload

qw = scriptload.load("quietwatch_holders", os.path.join(scriptload.PERF, "quietwatch"))

_LOAD = r"""
import importlib.machinery
import importlib.util
import os
import sys
sys.dont_write_bytecode = True

def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, path)
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    loader.exec_module(mod)
    return mod
"""

_ANCESTOR_CHECK = _LOAD + r"""
qw = load("quietwatch_child", sys.argv[1])
path = sys.argv[2]
normal = qw.acceptance_lock_held(path, manifest=[])
blind = qw.acceptance_lock_held(path, manifest=[], processes=[], self_pid=0)
sys.stdout.write("normal %d\n" % (1 if normal else 0))
sys.stdout.write("blind %d\n" % (1 if blind else 0))
"""

_SIBLING_CHECK = _LOAD + r"""
qw = load("quietwatch_child", sys.argv[1])
path = sys.argv[2]
held = qw.acceptance_lock_held(path, manifest=[])
sys.stdout.write("1\n" if held else "0\n")
"""

_WAIT_CHECK = _LOAD + r"""
selftest = load("perf_selftest_child", sys.argv[1])
qw = selftest.quietwatch
path = sys.argv[2]
cfg = {"accept_lock": path, "checkouts": ["/x/checkout"]}

def sample():
    procs = qw.scan_processes("/", qw.samplers.parse_proc_stat)
    held = qw.acceptance_lock_held(path, manifest=[], processes=procs, self_pid=os.getpid())
    classified = qw.one_sample(
        cfg, [], "p4-1-",
        docker_ps=[], processes=[], ledger_lines=[],
        lock_held=held, uid=os.getuid(),
    )
    return qw.quiet.public_row("2026-01-01T00:00:00.000000Z", classified)

state = {"now": 0.0}

def clock():
    return state["now"]

def sleep(seconds):
    state["now"] += seconds

record = selftest.wait_for_quiet(
    1, sample, sleep=sleep, clock=clock, utc=lambda: "2026-01-01T00:00:00.000000Z",
)
last = record["samples"][-1]
sys.stdout.write("quiet\n" if record["quiet"] else "noisy\n")
sys.stdout.write("%s\n" % int(last.get("hits") or 0))
sys.stdout.write("%s\n" % len(record["samples"]))
sys.stdout.write("%s\n" % (1 if last.get("lock_held") else 0))
"""

_HOLDER = (
    "import fcntl, os, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDWR)\n"
    "fcntl.flock(fd, fcntl.LOCK_EX)\n"
    "sys.stdout.write('ready\\n')\n"
    "sys.stdout.flush()\n"
    "sys.stdin.read()\n"
)

LOCKS_TEXT = """\
1: POSIX  ADVISORY  READ  5433 08:02:7864448 128 128
2: FLOCK  ADVISORY  WRITE 2001 08:02:7864554 0 EOF
2: -> FLOCK  ADVISORY  WRITE 2002 08:02:7864554 0 EOF
3: OFDLCK ADVISORY  READ -1 08:02:7864554 0 EOF
4: FLOCK  ADVISORY  WRITE 1568 00:17:182 0 EOF
5: LEASE  ADVISORY  WRITE 400 103:03:63975955 0 EOF
6: FLOCK  ADVISORY  READ  300 103:03:63975955 0 EOF
7: FLOCK  ADVISORY  WRITE 301 103:03:63975955 0 EOF
8: FLOCK  ADVISORY  WRITE 999 103:0A:63975955 0 EOF
9: FLOCK  ADVISORY  WRITE 888 103:03:63975956 0 EOF
10: POSIX  ADVISORY  WRITE 777 103:03:63975955 0 0
garbage
11: FLOCK ADVISORY WRITE
"""


def proc(pid, ppid, starttime):
    return {"pid": pid, "ppid": ppid, "starttime": str(starttime)}


def runner(pid, starttime):
    return {"label": "p4-4-a", "project": "frj-p4-4-a", "pid": pid, "starttime": str(starttime)}


def _readline(proc, timeout):
    selector = selectors.DefaultSelector()
    try:
        selector.register(proc.stdout, selectors.EVENT_READ)
        if not selector.select(timeout):
            return ""
        return proc.stdout.readline()
    finally:
        selector.close()


class _HeldLock:
    """Another process holds an exclusive flock until the block exits."""

    def __init__(self, path):
        self.path = path
        self.proc = None

    def __enter__(self):
        self.proc = subprocess.Popen(
            [sys.executable, "-c", _HOLDER, self.path],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            close_fds=True,
        )
        line = _readline(self.proc, 15)
        if line.strip() != "ready":
            err = ""
            if self.proc.poll() is not None and self.proc.stderr is not None:
                err = self.proc.stderr.read()
            self._stop()
            raise AssertionError("lock holder did not start: " + err)
        return self

    def __exit__(self, exc_type, exc, tb):
        self._stop()
        return False

    def _stop(self):
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        else:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        for stream in (proc.stdout, proc.stderr, proc.stdin):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass


def _run_child(script, args, timeout):
    proc = subprocess.run(
        [sys.executable, "-c", script, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        close_fds=True,
    )
    return proc


class LockHolderParserTest(unittest.TestCase):
    def test_holders_ignore_waiters_and_other_lock_types(self):
        # Fails when a waiter, a POSIX or OFDLCK line, or another inode is counted.
        same = qw.lock_holders(LOCKS_TEXT, 0x08, 0x02, 7864554)
        self.assertEqual(same, {2001})
        other = qw.lock_holders(LOCKS_TEXT, 0, 0x17, 182)
        self.assertEqual(other, {1568})

    def test_major_and_minor_are_hex(self):
        # Fails when device fields are read as decimal. 0x103 is 259, 0x03 is 3, 0x0A is 10.
        found = qw.lock_holders(LOCKS_TEXT, 0x103, 0x03, 63975955)
        self.assertEqual(found, {300, 301})
        self.assertEqual(qw.lock_holders(LOCKS_TEXT, 259, 3, 63975955), {300, 301})
        self.assertEqual(qw.lock_holders(LOCKS_TEXT, 0x103, 0x0A, 63975955), {999})
        self.assertEqual(qw.lock_holders(LOCKS_TEXT, 0x103, 0x03, 63975956), {888})
        self.assertEqual(qw.lock_holders("", 1, 2, 3), set())

    def test_read_proc_locks_reads_the_given_root(self):
        # Fails when the lock table is read from a path other than <root>/proc/locks.
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        proc = tmp / "proc"
        proc.mkdir()
        (proc / "locks").write_text("4: FLOCK  ADVISORY  WRITE 42 0b:0c:7 0 EOF\n")
        text = qw.read_proc_locks(tmp)
        self.assertEqual(qw.lock_holders(text, 0x0B, 0x0C, 7), {42})
        with self.assertRaises(OSError):
            qw.read_proc_locks(tmp / "missing")


class AcceptanceLockRuleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "lock")
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        os.close(fd)

    def _lines(self, pids, *, inode=None):
        st = os.stat(self.path)
        ino = st.st_ino if inode is None else inode
        major = os.major(st.st_dev)
        minor = os.minor(st.st_dev)
        lines = []
        for number, pid in enumerate(pids, 1):
            lines.append(
                f"{number}: FLOCK  ADVISORY  WRITE {pid} {major:x}:{minor:x}:{ino} 0 EOF"
            )
        return "\n".join(lines) + "\n"

    def _check(self, **kwargs):
        detail = {}
        with _HeldLock(self.path):
            result = qw.acceptance_lock_held(self.path, detail=detail, **kwargs)
        return result, detail

    def test_missing_file_is_not_held_and_is_not_created(self):
        # Fails when a missing lock file is created or counted as held.
        missing = os.path.join(self.tmp.name, "missing")
        self.assertFalse(os.path.exists(missing))
        self.assertFalse(qw.acceptance_lock_held(missing, locks_text=self._lines([1])))
        self.assertFalse(os.path.exists(missing))

    def test_free_lock_is_not_held(self):
        # Fails when a free lock is counted as held, or when the holder table is consulted first.
        text = self._lines([99])
        self.assertFalse(qw.acceptance_lock_held(
            self.path, locks_text=text, manifest=[], processes=[proc(99, 1, "1")], self_pid=0,
        ))

    def test_runner_holder_is_not_held(self):
        # Fails when a manifest runner (pid and start time) holding the lock is a hit.
        processes = [proc(20, 10, "20"), proc(10, 1, "10"), proc(1, 0, "1")]
        result, detail = self._check(
            locks_text=self._lines([20]),
            manifest=[runner(20, "20")],
            processes=processes,
            self_pid=0,
        )
        self.assertFalse(result)
        self.assertEqual(detail["lock_holders_own"], [20])
        self.assertEqual(detail["lock_holders_foreign"], [])

    def test_ancestor_of_runner_is_not_held(self):
        # Fails when an ancestor of a manifest runner is a hit. The holder is the grandparent.
        processes = [
            proc(20, 10, "20"),
            proc(10, 5, "10"),
            proc(5, 1, "5"),
            proc(1, 0, "1"),
            proc(7, 1, "7"),
        ]
        result, detail = self._check(
            locks_text=self._lines([5]),
            manifest=[runner(20, "20")],
            processes=processes,
            self_pid=7,
        )
        self.assertFalse(result)
        self.assertEqual(detail["lock_holders_own"], [5])
        self.assertEqual(detail["lock_holders_foreign"], [])

    def test_ancestor_of_self_with_empty_manifest_is_not_held(self):
        # Fails when an ancestor of the sampling process is a hit while the manifest is empty.
        processes = [
            proc(40, 10, "40"),
            proc(10, 5, "10"),
            proc(5, 1, "5"),
            proc(1, 0, "1"),
        ]
        result, detail = self._check(
            locks_text=self._lines([5]),
            manifest=[],
            processes=processes,
            self_pid=40,
        )
        self.assertFalse(result)
        self.assertEqual(detail["lock_holders_own"], [5])

    def test_child_of_runner_is_held(self):
        # Fails when a child of a runner holding the lock is ignored.
        processes = [
            proc(20, 10, "20"),
            proc(30, 20, "30"),
            proc(10, 1, "10"),
            proc(7, 1, "7"),
        ]
        result, detail = self._check(
            locks_text=self._lines([30]),
            manifest=[runner(20, "20")],
            processes=processes,
            self_pid=7,
        )
        self.assertTrue(result)
        self.assertEqual(detail["lock_holders_foreign"], [30])
        self.assertEqual(detail["lock_holders_own"], [])

    def test_sibling_of_runner_is_held(self):
        # Fails when a sibling of a runner holding the lock is ignored.
        processes = [
            proc(20, 10, "20"),
            proc(21, 10, "21"),
            proc(10, 1, "10"),
            proc(7, 1, "7"),
        ]
        result, _detail = self._check(
            locks_text=self._lines([21]),
            manifest=[runner(20, "20")],
            processes=processes,
            self_pid=7,
        )
        self.assertTrue(result)

    def test_reused_pid_is_held(self):
        # Fails when a reused pid with a different start time matches the runner.
        processes = [proc(20, 10, "999"), proc(10, 1, "10"), proc(1, 0, "1")]
        manifest = [runner(20, "20")]
        reused, _detail = self._check(
            locks_text=self._lines([20]),
            manifest=manifest,
            processes=processes,
            self_pid=0,
        )
        parent, _detail = self._check(
            locks_text=self._lines([10]),
            manifest=manifest,
            processes=processes,
            self_pid=0,
        )
        self.assertTrue(reused)
        self.assertTrue(parent)

    def test_own_and_foreign_holders_are_held(self):
        # Fails when one foreign holder is ignored because another holder is own.
        processes = [
            proc(20, 10, "20"),
            proc(30, 20, "30"),
            proc(10, 1, "10"),
        ]
        result, detail = self._check(
            locks_text=self._lines([20, 30]),
            manifest=[runner(20, "20")],
            processes=processes,
            self_pid=0,
        )
        self.assertTrue(result)
        self.assertEqual(detail["lock_holders_own"], [20])
        self.assertEqual(detail["lock_holders_foreign"], [30])

    def test_unreadable_lock_table_is_held(self):
        # Fails when an unreadable lock table is treated as free.
        with _HeldLock(self.path) as held:
            pid = held.proc.pid
            parsed = qw.samplers.parse_proc_stat(pathlib.Path(f"/proc/{pid}/stat").read_text())
            processes = [proc(pid, parsed["ppid"], parsed["starttime"])]
            result = qw.acceptance_lock_held(
                self.path,
                manifest=[runner(pid, parsed["starttime"])],
                processes=processes,
                self_pid=0,
                root=self.tmp.name,
            )
        self.assertTrue(result)

    def test_no_matching_holder_line_is_held(self):
        # Fails when a failed flock with no matching holder line is treated as free.
        with _HeldLock(self.path) as held:
            pid = held.proc.pid
            parsed = qw.samplers.parse_proc_stat(pathlib.Path(f"/proc/{pid}/stat").read_text())
            processes = [proc(pid, parsed["ppid"], parsed["starttime"])]
            st = os.stat(self.path)
            text = self._lines([pid], inode=st.st_ino + 1)
            result = qw.acceptance_lock_held(
                self.path,
                manifest=[runner(pid, parsed["starttime"])],
                processes=processes,
                self_pid=0,
                locks_text=text,
            )
        self.assertTrue(result)


class AcceptanceLockKernelTest(unittest.TestCase):
    def setUp(self):
        if not os.path.exists("/proc/locks"):
            self.skipTest("/proc/locks is absent")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "lock")
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        os.close(fd)
        self.quietwatch = os.path.join(scriptload.PERF, "quietwatch")
        self.selftest_path = os.path.join(scriptload.PERF, "selftest")

    def _hold_in_parent(self):
        fd = os.open(self.path, os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        self.addCleanup(fcntl.flock, fd, fcntl.LOCK_UN)
        return fd

    def test_ancestor_process_is_not_held(self):
        # Fails when the caller's ancestor holding the lock is a hit, or when the
        # non-blocking flock succeeding is what made the result look free.
        self._hold_in_parent()
        proc = _run_child(_ANCESTOR_CHECK, [self.quietwatch, self.path], 60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(lines, ["normal 0", "blind 1"])

    def test_sibling_process_is_held(self):
        # Fails when a sibling process holding the lock is ignored.
        with _HeldLock(self.path):
            proc = _run_child(_SIBLING_CHECK, [self.quietwatch, self.path], 60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip(), "1")

    def test_wait_for_quiet_ends_when_ancestor_holds_the_lock(self):
        # Fails when the quiet wait does not end while only an ancestor holds the lock.
        selftest = scriptload.load(
            "perf_selftest_lockholders", self.selftest_path,
        )
        self._hold_in_parent()
        proc = _run_child(_WAIT_CHECK, [self.selftest_path, self.path], 180)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = [line for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(lines[0], "quiet", proc.stdout + proc.stderr)
        self.assertEqual(lines[1], "0")
        self.assertEqual(int(lines[2]), selftest.QUIET_CLEAR_SAMPLES)
        self.assertEqual(lines[3], "0")

    def test_noise_hold_runs_in_a_child(self):
        # Fails when the noise lock is held by the caller instead of a child process.
        selftest = scriptload.load("perf_selftest_lockholders", self.selftest_path)
        errors = []
        found = []

        def run():
            try:
                selftest.hold_file_lock(self.path, 2)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=run)
        thread.start()
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and thread.is_alive():
                text = pathlib.Path("/proc/locks").read_text()
                st = os.stat(self.path)
                holders = qw.lock_holders(text, os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
                for pid in holders:
                    try:
                        stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
                    except OSError:
                        continue
                    parsed = qw.samplers.parse_proc_stat(stat)
                    found.append((pid, parsed["ppid"]))
                if found:
                    break
                time.sleep(0.02)
        finally:
            thread.join(timeout=10)
            if thread.is_alive():
                for pid, _ppid in found:
                    if pid <= 1 or pid == os.getpid():
                        continue
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(found)
        self.assertTrue(any(pid != os.getpid() and ppid == os.getpid() for pid, ppid in found))


if __name__ == "__main__":
    unittest.main()
