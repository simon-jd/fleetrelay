"""lab-run as a process, with a stub docker on PATH: signals, failure records, cleanup and the host lock.

The stub records every docker call. Labels never start with p3-; output, ledger and lock paths are temporary.
"""
import fcntl
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import scriptload

SCRIPTS = pathlib.Path(scriptload.SCRIPTS)
STUB = r'''#!/usr/bin/env python3
import json, os, sys, time
log = os.environ["FRJ_STUB_LOG"]
mode = os.environ.get("FRJ_STUB_MODE", "")
args = sys.argv[1:]
with open(log, "a") as f:
    f.write(json.dumps(args) + "\n")
def done(text=""):
    sys.stdout.write(text)
    sys.exit(0)
def slow(tag):
    marker = log + "." + tag
    if os.path.exists(marker):
        return
    open(marker, "w").close()
    with open(log + ".pids", "a") as f:
        f.write(str(os.getpid()) + "\n")
    time.sleep(60)
if args[:1] == ["compose"]:
    if "version" in args:
        done("5.0.0\n")
    if "up" in args:
        if mode == "lab-sleeps":
            slow("up")
            done()
        sys.stderr.write("stub: compose up failed\n")
        sys.exit(1)
    if "down" in args:
        if mode == "cleanup-sleeps":
            slow("down")
        done()
    if "port" in args:
        done("127.0.0.1:1\n")
    done()
if args[:1] == ["version"]:
    done("29.0.0\n")
if args[:2] == ["image", "inspect"]:
    done("sha256:stub-" + args[-1].replace(":", "-") + "\n")
if args[:1] == ["inspect"]:
    done("[]")
done()
'''


class LabRunProcessTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        fake = self.tmp / "bin"
        fake.mkdir()
        (fake / "docker").write_text(STUB)
        (fake / "docker").chmod(0o755)
        self.log = self.tmp / "docker.log"
        self.out = self.tmp / "out"
        self.ledger = self.tmp / "ledger.jsonl"
        self.lock = self.tmp / "lab.lock"
        self.env = dict(os.environ, PATH=f"{fake}{os.pathsep}{os.environ['PATH']}", FRJ_STUB_LOG=str(self.log))
        self.env.pop("FRJ_LAB_LEDGER", None)
        self.env.pop("FRJ_LAB_LOCK", None)

    def tearDown(self):
        pids = self.log.with_name(self.log.name + ".pids")
        if pids.exists():
            for line in pids.read_text().split():
                try:
                    os.kill(int(line), signal.SIGKILL)
                except OSError:
                    pass
        self._tmp.cleanup()

    def start(self, mode, label="unit-proc", lock_timeout="30"):
        env = dict(self.env, FRJ_STUB_MODE=mode)
        return subprocess.Popen(
            [sys.executable, str(SCRIPTS / "lab-run"), "--label", label, "--image-set", "go", "--out", str(self.out),
             "--ledger", str(self.ledger), "--lock", str(self.lock), "--lock-timeout", lock_timeout],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)

    def wait_for(self, predicate, seconds=60):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        self.fail("condition not reached")

    def calls(self):
        return [json.loads(l) for l in self.log.read_text().splitlines()] if self.log.exists() else []

    def called(self, word):
        return any(word in c for c in self.calls())

    def record(self):
        return json.loads((self.out / "run.json").read_text())

    def events(self):
        return [json.loads(l)["event"] for l in self.ledger.read_text().splitlines()] if self.ledger.exists() else []

    def test_sigterm_during_the_lab_is_interrupted_with_an_end_line_and_cleans_up(self):
        proc = self.start("lab-sleeps")
        self.wait_for(lambda: self.called("up"))
        self.assertEqual(self.record()["verdict"], "incomplete")
        proc.send_signal(signal.SIGTERM)
        output = proc.communicate(timeout=60)[0].decode()
        self.assertEqual(proc.returncode, 2, output)
        record = self.record()
        self.assertEqual(record["verdict"], "interrupted")
        self.assertEqual(record["signal"], "SIGTERM")
        self.assertIsNone(record["failure"])
        self.assertEqual(self.events(), ["start", "end"])
        calls = self.calls()
        up = max(i for i, c in enumerate(calls) if "up" in c)
        downs = [i for i, c in enumerate(calls) if "down" in c and "-v" in c and "--remove-orphans" in c]
        self.assertTrue(downs and downs[-1] > up, calls)

    def test_sigterm_to_the_runner_and_its_children_together_is_interrupted(self):
        # A session's whole process tree receives the same SIGTERM (the lab command dies of it, too).
        import lab_signatures

        def descendants(pid):
            kids = {}
            for entry in os.listdir("/proc"):
                if entry.isdigit():
                    try:
                        ppid = int(pathlib.Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()[1])
                    except (OSError, IndexError, ValueError):
                        continue
                    kids.setdefault(ppid, []).append(int(entry))
            found, todo = [], [pid]
            while todo:
                for child in kids.get(todo.pop(), []):
                    found.append(child)
                    todo.append(child)
            return found

        proc = self.start("lab-sleeps")
        self.wait_for(lambda: self.called("up"))
        self.wait_for(lambda: descendants(proc.pid))
        for pid in [proc.pid] + descendants(proc.pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        output = proc.communicate(timeout=60)[0].decode()
        self.assertEqual(proc.returncode, 2, output)
        record = self.record()
        self.assertEqual(record["verdict"], "interrupted", record)
        self.assertEqual(record["exit_code"], 2)
        self.assertEqual(record["signal"], "SIGTERM")
        self.assertIsNone(record["failure"])
        self.assertEqual(self.events(), ["start", "end"])
        lines = [json.loads(l) for l in self.ledger.read_text().splitlines()]
        self.assertEqual((lines[-1]["verdict"], lines[-1]["exit_code"]), ("interrupted", 2))
        self.assertTrue(lab_signatures.is_interrupted(record, lines))

    def test_sigterm_after_a_failed_step_keeps_the_failure_and_appends_the_end_line(self):
        proc = self.start("cleanup-sleeps")
        self.wait_for(lambda: self.called("down"))
        record = self.record()
        self.assertEqual(record["verdict"], "failed")
        self.assertEqual(record["failure"]["step"], "lab")
        self.assertEqual(record["failure"]["output"], "lab.log")
        proc.send_signal(signal.SIGTERM)
        output = proc.communicate(timeout=60)[0].decode()
        self.assertEqual(proc.returncode, 2, output)
        record = self.record()
        self.assertEqual(record["verdict"], "failed")
        self.assertEqual(record["failure"]["step"], "lab")
        self.assertEqual(record["signal"], "SIGTERM")
        self.assertEqual(record["exit_code"], 2)
        self.assertEqual(self.events(), ["start", "end"])
        self.assertEqual(json.loads(self.ledger.read_text().splitlines()[-1])["exit_code"], 2)

    def test_sigkill_after_a_failed_step_leaves_the_failed_verdict_and_failure_record(self):
        proc = self.start("cleanup-sleeps")
        self.wait_for(lambda: self.called("down"))
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate(timeout=30)
        record = self.record()
        self.assertEqual(record["verdict"], "failed")
        self.assertEqual(record["failure"]["step"], "lab")
        self.assertIsNone(record["end"])
        self.assertEqual(self.events(), ["start"])

    def test_a_second_runner_waits_for_the_lock_and_gives_up(self):
        with open(self.lock, "a+") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            started = time.monotonic()
            proc = self.start("lab-sleeps", lock_timeout="1.5")
            output = proc.communicate(timeout=60)[0].decode()
            elapsed = time.monotonic() - started
        self.assertEqual(proc.returncode, 2, output)
        self.assertGreaterEqual(elapsed, 1.4)
        self.assertIn("still held", output)
        self.assertFalse((self.out / "run.json").exists())
        self.assertEqual(self.events(), [])
        self.assertFalse(self.called("up"))


if __name__ == "__main__":
    unittest.main()
