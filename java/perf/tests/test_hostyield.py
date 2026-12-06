"""Host-yield checks, the host marker and the public summary."""
import io
import json
import os
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

import scriptload

hostyield = scriptload.load("perf_hostyield", os.path.join(scriptload.PERF, "hostyield"))
privcfg = scriptload.load("perf_privcfg_yield", os.path.join(scriptload.PERF, "privcfg.py"))


def synthetic(host_marker, log_dir=None):
    return {
        "host_marker": host_marker,
        "other_build_lock": "/x/other/lock",
        "gpu_lock": "/x/gpu.lock",
        "other_worker_dir": "/x/other/running",
        "other_container_prefix": "otherdev-",
        "accept_lock": "/x/accept.lock",
        "checkouts": ["/x/checkout"],
        "log_dir": log_dir or "/x/logs",
        "private_words": ["word-alpha"],
    }


class EvaluateTest(unittest.TestCase):
    def test_each_condition_true_and_false(self):
        # Fails when a busy lock, a json file or a matching container is reported as yielded.
        cfg = synthetic("/x/marker")

        def flock(path):
            return path != cfg["gpu_lock"]

        free = hostyield.evaluate(cfg, flock=lambda _path: True, listdir=lambda _path: [], docker_ps=lambda: [])
        self.assertTrue(free["other_build_lock_free"])
        self.assertTrue(free["gpu_lock_free"])
        self.assertTrue(free["other_worker_idle"])
        self.assertEqual(free["other_containers"], 0)
        self.assertTrue(hostyield.yielded(hostyield.summary_row("t", True, True, True, 0, "abc")))

        mixed = hostyield.evaluate(
            cfg, flock=flock, listdir=lambda _path: ["note.txt", "job.json"],
            docker_ps=lambda: ["plain", "otherdev-web"],
        )
        self.assertTrue(mixed["other_build_lock_free"])
        self.assertFalse(mixed["gpu_lock_free"])
        self.assertFalse(mixed["other_worker_idle"])
        self.assertEqual(mixed["other_containers"], 1)

        missing = hostyield.evaluate(
            cfg, flock=lambda _path: True,
            listdir=self._missing, docker_ps=lambda: ["other"],
        )
        self.assertTrue(missing["other_worker_idle"])
        self.assertEqual(missing["other_containers"], 0)

    def _missing(self, _path):
        raise FileNotFoundError(_path)

    def test_missing_lock_file_is_free_and_not_created(self):
        # Fails when a missing lock is created or counted as busy.
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        path = tmp / "absent.lock"
        self.assertTrue(hostyield.flock_nonblocking(str(path)))
        self.assertFalse(path.exists())


class MarkerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(self.tmp))
        self.path = self.tmp / "marker"
        self.cfg = synthetic(str(self.path), log_dir=str(self.tmp / "logs"))
        self.now = datetime(2026, 6, 1, 12, 34, 56, tzinfo=timezone.utc)

    def test_marker_lines_and_the_48_hour_window(self):
        # Fails when the marker is not three lines, or when a past or too-far until is accepted.
        text = hostyield.write_marker(self.cfg, "P4-4", "2026-06-01T18:00Z", now=self.now)
        self.assertEqual(text.splitlines(), [
            "wp=P4-4", "start=2026-06-01T12:34Z", "until=2026-06-01T18:00Z",
        ])
        self.assertEqual(self.path.read_text().splitlines(), text.splitlines())
        hostyield.write_marker(self.cfg, "P4-4", "2026-06-03T12:34Z", now=self.now)
        with self.assertRaises(hostyield.SetupError):
            hostyield.write_marker(self.cfg, "P4-4", "2026-06-01T12:33Z", now=self.now)
        with self.assertRaises(hostyield.SetupError):
            hostyield.write_marker(self.cfg, "P4-4", "2026-06-03T12:35Z", now=self.now)
        with self.assertRaises(hostyield.SetupError):
            hostyield.write_marker(self.cfg, "P4-4", "2026-06-01 18:00", now=self.now)

    def test_delete_refuses_another_wp(self):
        # Fails when a marker for another wp is deleted.
        hostyield.write_marker(self.cfg, "P4-4", "2026-06-01T18:00Z", now=self.now)
        before = self.path.read_text()
        with self.assertRaises(hostyield.SetupError):
            hostyield.delete_marker(self.cfg, "P4-5")
        self.assertEqual(self.path.read_text(), before)
        hostyield.delete_marker(self.cfg, "P4-4")
        self.assertFalse(self.path.exists())


class SummaryTest(unittest.TestCase):
    def test_summary_has_no_private_value(self):
        # Fails when a path, prefix or private word from the configuration is copied into the summary.
        cfg = synthetic("/x/marker")
        values = [
            "/x/other/lock", "/x/gpu.lock", "/x/other/running", "otherdev-",
            "/x/checkout", "/x/logs", "/x/marker", "/x/accept.lock", "word-alpha",
        ]
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        summary = tmp / "summary.jsonl"

        def log_dir(cfg_arg, wp):
            self.assertEqual(cfg_arg["log_dir"], "/x/logs")
            return tmp / wp

        original = privcfg.private_log_dir
        privcfg.private_log_dir = log_dir
        hostyield.privcfg.private_log_dir = log_dir
        try:
            row = hostyield.run_cycle(
                cfg, "P4-4", summary,
                flock=lambda _path: False,
                listdir=lambda _path: ["job.json"],
                docker_ps=lambda: ["otherdev-web", "kept"],
                utc="2026-01-01T00:00:00.000000Z",
            )
        finally:
            privcfg.private_log_dir = original
            hostyield.privcfg.private_log_dir = original
        text = summary.read_text()
        private = (tmp / "P4-4" / "hostyield.log").read_text()
        self.assertIn("/x/other/lock", private)
        self.assertIn("otherdev-", private)
        self.assertIn("/x/gpu.lock", private)
        self.assertIn("/x/other/running", private)
        for value in values:
            self.assertNotIn(value, text)
        self.assertNotIn("otherdev-web", text)
        loaded = json.loads(text)
        self.assertEqual(loaded["private_log_sha256"], hostyield.file_sha256(tmp / "P4-4" / "hostyield.log"))
        self.assertEqual(loaded["other_containers"], 1)
        self.assertFalse(loaded["other_build_lock_free"])
        self.assertEqual(set(loaded), set(row))
        self.assertEqual(set(loaded), {
            "utc", "other_build_lock_free", "gpu_lock_free", "other_worker_idle",
            "other_containers", "private_log_sha256",
        })

    def test_exit_3_after_max_hours(self):
        # Fails when the loop keeps going after max-hours or exits 0 while a check is still false.
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp))
        cfg = synthetic(str(tmp / "marker"), log_dir=str(tmp / "logs"))

        class Clock:
            def __init__(self):
                self.t = 0.0

            def __call__(self):
                return self.t

            def sleep(self, seconds):
                self.t += seconds

        clock = Clock()
        out = io.StringIO()
        code = hostyield.check_loop(
            cfg, "P4-4", tmp / "summary.jsonl",
            interval=300, max_hours=1 / 3600, once=False,
            flock=lambda _path: False, listdir=lambda _path: [], docker_ps=lambda: [],
            clock=clock, sleep=clock.sleep, utc_now=lambda: "2026-01-01T00:00:00.000000Z", out=out,
        )
        self.assertEqual(code, 3)
        self.assertIn("not yielded", out.getvalue())
        self.assertGreater(clock.t, 1)
        rows = [json.loads(line) for line in (tmp / "summary.jsonl").read_text().splitlines()]
        self.assertTrue(rows)
        self.assertFalse(hostyield.yielded(rows[-1]))


if __name__ == "__main__":
    unittest.main()
