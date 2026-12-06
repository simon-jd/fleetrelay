"""Sampler parsers, service-pid discovery and the sampler process lifecycle."""
import gzip
import os
import pathlib
import signal
import subprocess
import tempfile
import time
import unittest

import scriptload

samplers = scriptload.load("perf_samplers", os.path.join(scriptload.PERF, "samplers.py"))
DATA = pathlib.Path(scriptload.PERF) / "tests" / "data"


class ParseSnapshotTest(unittest.TestCase):
    def test_cgroup_with_and_without_memory_peak(self):
        # Fails when memory.peak is required, or when a missing memory.peak is filled in.
        go_root = DATA / "go-init"
        java_root = DATA / "java-init"
        go_rows, go_procs = samplers.sample_cgroup(go_root, [{
            "service": "control-api", "name": "frj-go-control-api-1", "pid": 1101,
        }])
        java_rows, java_procs = samplers.sample_cgroup(java_root, [{
            "service": "control-api", "name": "frj-java-control-api-1", "pid": 2101,
        }])
        go = dict(zip(samplers.CGROUP_HEADER, go_rows[0]))
        java = dict(zip(samplers.CGROUP_HEADER, java_rows[0]))
        self.assertEqual(go["usage_usec"], "111111")
        self.assertEqual(go["nr_throttled"], "2")
        self.assertEqual(go["anon"], "65536")
        self.assertEqual(go["file"], "4096")
        self.assertEqual(go["memory_current"], "70000000")
        self.assertEqual(go["memory_peak"], "80000000")
        self.assertEqual(go["rss_kib"], "4096")
        self.assertEqual(go["rss_pid"], 1103)
        self.assertEqual(go_procs[0]["cmdline"], ["/usr/local/bin/fleetrelay", "control-api"])
        self.assertEqual(go_procs[0]["ppid"], 1101)
        self.assertEqual(go_procs[0]["rss_kib"], "4096")
        self.assertTrue(str(go_procs[0]["cgroup_dir"]).endswith("docker-go1.scope"))
        self.assertEqual(java["usage_usec"], "222222")
        self.assertEqual(java["memory_current"], "90000000")
        self.assertEqual(java["memory_peak"], "")
        self.assertEqual(java["rss_kib"], "5555")
        self.assertEqual(java["rss_pid"], 2103)
        self.assertEqual(java_procs[0]["cmdline"], ["java", "-jar", "/app/app.jar"])
        self.assertEqual(java_procs[0]["ppid"], 2101)
        self.assertEqual(java_procs[0]["rss_kib"], "5555")
        self.assertTrue(str(java_procs[0]["cgroup_dir"]).endswith("docker-java1.scope"))
        self.assertNotIn("nr_periods", samplers.parse_cpu_stat(
            (go_root / "sys/fs/cgroup/system.slice/docker-go1.scope/cpu.stat").read_text()))

    def test_find_service_pid_go_java_and_postgres(self):
        # Fails when docker-init is treated as the service, or when a non-init pid is replaced by a child.
        pid, words = samplers.find_service_pid(DATA / "go-init", 1101)
        self.assertEqual(pid, 1103)
        self.assertEqual(words[0], "/usr/local/bin/fleetrelay")
        pid, words = samplers.find_service_pid(DATA / "java-init", 2101)
        self.assertEqual(pid, 2103)
        self.assertEqual(words[:3], ["java", "-jar", "/app/app.jar"])
        pid, words = samplers.find_service_pid(DATA / "postgres-no-init", 3101)
        self.assertEqual(pid, 3101)
        self.assertEqual(words[0], "postgres")
        self.assertTrue(str(samplers.cgroup_dir(3101, DATA / "postgres-no-init")).endswith(
            "sys/fs/cgroup/system.slice/docker-pg1.scope"))
        pg_rows, _procs = samplers.sample_cgroup(DATA / "postgres-no-init", [{
            "service": "postgres", "name": "frj-pg-1", "pid": 3101,
        }])
        pg = dict(zip(samplers.CGROUP_HEADER, pg_rows[0]))
        self.assertEqual(pg["memory_peak"], "")
        self.assertEqual(pg["rss_kib"], "3333")
        self.assertEqual(pg["rss_pid"], 3101)

    def test_host_stat_and_loadavg(self):
        # Fails when the aggregate cpu line is kept or a loadavg field is dropped.
        cpus = samplers.parse_host_cpus((DATA / "host/proc/stat").read_text())
        self.assertEqual([row["cpu"] for row in cpus], ["cpu0", "cpu1"])
        self.assertEqual(cpus[1]["nice"], "1")
        self.assertEqual(cpus[1]["steal"], "0")
        load = samplers.parse_loadavg((DATA / "host/proc/loadavg").read_text())
        self.assertEqual(load, {
            "load1": "1.25", "load5": "0.90", "load15": "0.70", "running": "2", "total": "345",
        })

    def test_pg_activity_maps_addresses(self):
        # Fails when an unknown address is dropped or local is renamed.
        rows = samplers.parse_pg_activity(
            "10.0.0.2,3\nlocal,1\n10.9.9.9,2\n",
            {"10.0.0.2": "control-api"},
        )
        self.assertEqual(rows, [
            ("control-api", "10.0.0.2", "3"),
            ("local", "local", "1"),
            ("unknown", "10.9.9.9", "2"),
        ])

    def test_cpu_cores_over_an_uneven_window(self):
        # Fails when the average uses one interval instead of the whole window.
        rows = [
            {"container": "box", "mono_ns": 1_000, "usage_usec": 100},
            {"container": "box", "mono_ns": 1_000 + 10_000_000_000, "usage_usec": 100 + 10_000_000},
            {"container": "other", "mono_ns": 1_000, "usage_usec": 0},
            {"container": "other", "mono_ns": 1_000 + 30_000_000_000, "usage_usec": 30_000_000},
            {"container": "box", "mono_ns": 1_000 + 30_000_000_000, "usage_usec": 100 + 10_000_000},
        ]
        self.assertAlmostEqual(samplers.cpu_cores(rows, "box"), 1.0 / 3.0, places=6)
        # 0.5 CPU for 30s is the reading the self-test compares within 10 percent.
        half = samplers.cpu_cores([
            {"container": "box", "mono_ns": 0, "usage_usec": 0},
            {"container": "box", "mono_ns": 30_000_000_000, "usage_usec": 15_000_000},
        ], "box")
        self.assertLessEqual(abs(half - 0.5), 0.5 * 0.10)


class SamplerProcessTest(unittest.TestCase):
    def test_duration_and_sigterm_keep_rows_and_overhead(self):
        # Fails when the CSV is not gzip level text, or when an interrupted sampler drops its overhead file.
        out_dir = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(out_dir))
        csv_path = out_dir / "host.csv.gz"
        proc = subprocess.Popen(
            [os.sys.executable, os.path.join(scriptload.PERF, "samplers.py"), "host",
             "--out", str(csv_path), "--root", str(DATA / "host"), "--interval", "0.05", "--duration", "0.25"],
        )
        self.addCleanup(lambda: proc.poll() is not None or proc.kill())
        code = proc.wait(timeout=10)
        self.assertEqual(code, 0)
        with gzip.open(csv_path, "rt") as handle:
            lines = handle.read().splitlines()
        self.assertTrue(lines[0].startswith("mono_ns,utc,"))
        self.assertGreaterEqual(len(lines), 2)
        overhead = pathlib.Path(str(csv_path) + ".overhead.json")
        body = __import__("json").loads(overhead.read_text())
        self.assertGreater(body["rows"], 0)
        self.assertGreater(body["wall_seconds"], 0)
        self.assertGreaterEqual(body["cpu_seconds"], 0)

        stopped = out_dir / "host-stop.csv.gz"
        proc = subprocess.Popen(
            [os.sys.executable, os.path.join(scriptload.PERF, "samplers.py"), "host",
             "--out", str(stopped), "--root", str(DATA / "host"), "--interval", "0.05"],
        )
        try:
            time.sleep(0.2)
            proc.send_signal(signal.SIGTERM)
            code = proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
        self.assertEqual(code, 0)
        self.assertTrue(pathlib.Path(str(stopped) + ".overhead.json").is_file())
        with gzip.open(stopped, "rt") as handle:
            self.assertIn("mono_ns", handle.readline())


class SamplerLifecycleTest(unittest.TestCase):
    def test_stop_sends_sigterm_then_sigkill(self):
        # Fails when a sampler is killed without SIGTERM, or when SIGKILL is skipped after the wait.
        proc = _Hang()
        attempt = _Attempt([{"kind": "host", "proc": proc, "log": None, "csv": "host.csv.gz"}])
        scriptload.perfkit.stop_samplers(attempt, timeout=0.1)
        self.assertEqual(proc.signals, [signal.SIGTERM, signal.SIGKILL])
        self.assertEqual(attempt.sampler_procs, [])

    def test_start_samplers_one_process_per_kind(self):
        # Fails when a kind is skipped or the sampler is not pinned to 28-31.
        commands = []

        class Started:
            pid = 7

            def poll(self):
                return None

        def popen(cmd, **_kwargs):
            commands.append(cmd)
            return Started()

        out = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(out))
        attempt = _Attempt([])

        def close_logs():
            for entry in attempt.sampler_procs:
                log = entry.get("log")
                if log is not None and not log.closed:
                    log.close()

        self.addCleanup(close_logs)
        scriptload.perfkit.start_samplers(
            attempt,
            {"postgres": {"container_id": "c1", "name": "pg", "address": "10.0.0.8", "pid": 5},
             "control-api": {"container_id": "c2", "name": "api", "address": "10.0.0.9", "pid": 6}},
            out, popen=popen,
        )
        kinds = [cmd[2] for cmd in commands]
        self.assertEqual(kinds, ["cgroup", "pgconn", "host"])
        for cmd in commands:
            self.assertIn("--cpus", cmd)
            self.assertEqual(cmd[cmd.index("--cpus") + 1], "28,29,30,31")
            self.assertNotIn("8080", cmd)
        self.assertEqual(len(attempt.sampler_procs), 3)
        for entry in attempt.record["samplers"]:
            self.assertFalse(os.path.isabs(entry["csv"]))
            self.assertNotIn("/home/", entry["csv"])


class _Hang:
    def __init__(self):
        self.pid = 99
        self.signals = []
        self.returncode = None

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)

    def wait(self, timeout=None):
        if signal.SIGKILL in self.signals:
            self.returncode = -9
            return self.returncode
        raise subprocess.TimeoutExpired("sampler", timeout)

    def kill(self):
        self.signals.append(signal.SIGKILL)
        self.returncode = -9


class _Attempt:
    def __init__(self, procs):
        self.sampler_procs = procs
        self.record = {}

    def save(self):
        return None


if __name__ == "__main__":
    unittest.main()
