"""JVM records before teardown (P5-1 scope 3, invariant I2): which records an appended options string requests, and
jvmrec.collect reading them out of running containers with fake docker commands; a missing or truncated record
raises RecordError (the runner turns it into a failed attempt)."""
import datetime as dt
import gzip
import hashlib
import os
import pathlib
import tempfile
import unittest

import scriptload

jvmrec = scriptload.load("jvmrec", os.path.join(scriptload.PERF, "jvmrec.py"))
DATA = pathlib.Path(scriptload.TESTS) / "data" / "jvmrec"

NMT_TEXT = """Native Memory Tracking:

(Omitting categories weighting less than 1KB)

Total: reserved=1500000KB, committed=120000KB
-                 Java Heap (reserved=262144KB, committed=65536KB)
                            (mmap: reserved=262144KB, committed=65536KB)
-                     Class (reserved=1048576KB, committed=8000KB)
-                    Thread (reserved=20000KB, committed=1500KB)
-                      Code (reserved=50000KB, committed=9000KB)
-                        GC (reserved=900KB, committed=900KB)
-                  Internal (reserved=300KB, committed=300KB)
-                     Other (reserved=4096KB, committed=4096KB)
-                 Metaspace (reserved=65536KB, committed=40000KB)
"""


def gc_text():
    return gzip.decompress((DATA / "g1.gc.log.gz").read_bytes())


def chunk():
    return gzip.decompress((DATA / "live-chunk.jfr.gz").read_bytes())


class Docker:
    """Fake docker for collect(): exec answers by script or command, plus stop, inspect and logs; records the
    order of calls."""

    def __init__(self, container="cid-gw", gc=None, jfr=None, logs=None, exit_code=143, stop_code=0,
                 client_codes=None, client_stop_code=0):
        self.container = container
        self.client_codes = client_codes or {}
        self.client_stop_code = client_stop_code
        self.gc = gc_text() if gc is None else gc
        self.jfr = chunk() if jfr is None else jfr
        self.logs = (b"service log line\n" + NMT_TEXT.encode()) if logs is None else logs
        self.exit_code = exit_code
        self.stop_code = stop_code
        self.calls = []

    def __call__(self, command, timeout=120):
        self.calls.append(command)
        if command[:2] == ["docker", "stop"]:
            code = self.client_stop_code if command[-1] in self.client_codes else self.stop_code
            return code, b"", "" if code == 0 else "no such container"
        if command[:2] == ["docker", "inspect"]:
            return 0, f"{self.client_codes.get(command[-1], self.exit_code)} false\n".encode(), ""
        if command[:2] == ["docker", "logs"]:
            return 0, self.logs, ""
        assert command[:3] == ["docker", "exec", self.container], command
        rest = command[3:]
        if rest[:2] == ["sh", "-c"]:
            script = rest[2]
            if script.startswith("df "):
                return 0, b"Filesystem 1-blocks Used Available Capacity Mounted\ntmpfs 67108864 123456 0 1% /tmp\n", ""
            if script == jvmrec.gc_files_script():
                if not self.gc:
                    return 0, b"", ""
                return 0, f"{len(self.gc)} {jvmrec.GC_LOG}\n".encode(), ""
            if script.startswith("command -v jcmd"):
                return 0, b"", ""
            if script.startswith(f"find {jvmrec.JFR_REPOSITORY}"):
                if not self.jfr:
                    return 0, b"", ""
                return 0, f"{len(self.jfr)} {jvmrec.JFR_REPOSITORY}/2026_12_06/a.jfr\n".encode(), ""
            raise AssertionError(script)
        if rest[0] == "cat":
            if rest[1] == jvmrec.GC_LOG:
                return 0, self.gc, ""
            return 0, self.jfr, ""
        raise AssertionError(command)


def started_before_chunk():
    start_ns = jvmrec.chunk_header(chunk())[1]
    stamp = dt.datetime.fromtimestamp(start_ns / 1e9 - 2, dt.timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z"


class RequestedTest(unittest.TestCase):
    def test_options_for_round_trips_through_requested(self):
        # Fails when the runner would not collect a record whose options the cell appended.
        for kinds in (["gc"], ["jfr"], ["nmt"], ["gc", "jfr", "nmt"], ["gc", "nmt"]):
            text = jvmrec.options_text(kinds)
            self.assertEqual(jvmrec.requested("-Dfrj.x=1 " + text + " -Xss512k"), kinds)

    def test_other_options_request_nothing(self):
        # Fails when a phase-4 option string, another GC log path or a partial NMT set would start a collection.
        self.assertEqual(jvmrec.requested("-Dfrj.selftest=appended"), [])
        self.assertEqual(jvmrec.requested("-Xlog:gc*:file=/tmp/other.log"), [])
        self.assertEqual(jvmrec.requested("-XX:NativeMemoryTracking=summary"), [])
        self.assertEqual(jvmrec.requested("-XX:StartFlightRecording:name=mine,settings=none"), [])
        self.assertEqual(jvmrec.requested(""), [])
        self.assertEqual(jvmrec.plan_for({"control-api": "-Dfrj.a=1",
                                          "gateway-a": jvmrec.options_text(["gc", "nmt"])}),
                         {"gateway-a": ["gc", "nmt"]})
        self.assertEqual(jvmrec.plan_for(None), {})

    def test_docker_time(self):
        stamp = jvmrec.docker_time("2026-12-06T02:03:04.123456789Z")
        self.assertEqual(stamp, dt.datetime(2026, 12, 6, 2, 3, 4, 123456, tzinfo=dt.timezone.utc))
        self.assertIsNone(jvmrec.docker_time("0001-01-01T00:00:00Z"))
        self.assertIsNone(jvmrec.docker_time("not a time"))


class CollectTest(unittest.TestCase):
    def setUp(self):
        self.out = pathlib.Path(tempfile.mkdtemp())
        self.containers = {"gateway-a": {"container_id": "cid-gw", "name": "frj-x-gateway-a-1",
                                         "started_at": started_before_chunk()}}

    def test_all_three_records_are_read_stored_and_hashed(self):
        # Fails when a record is not stored gzip-compressed with the SHA-256 of its raw bytes, when the NMT stop
        # happens before the GC log and JFR are read, or when the stop is not a SIGTERM docker stop.
        docker = Docker()
        entries = jvmrec.collect(self.out, {"gateway-a": ["gc", "jfr", "nmt"]}, self.containers, run=docker)
        entry = entries["gateway-a"]
        self.assertEqual(entry["records"], ["gc", "jfr", "nmt"])
        self.assertEqual(entry["tmpfs_used_bytes"], 123456)
        self.assertEqual(entry["container"], "frj-x-gateway-a-1")
        raw = gzip.decompress((self.out / "gateway-a-gc.log.gz").read_bytes())
        self.assertEqual(raw, docker.gc)
        self.assertEqual(entry["gc"]["sha256"], hashlib.sha256(docker.gc).hexdigest())
        self.assertEqual(entry["gc"]["files"], [{"path": jvmrec.GC_LOG, "bytes": len(docker.gc)}])
        jfr = gzip.decompress((self.out / "gateway-a.jfr.gz").read_bytes())
        self.assertEqual(entry["jfr"]["bytes"], len(jfr))
        self.assertEqual(entry["jfr"]["method"], "repository chunks")
        self.assertLess(entry["jfr"]["first_chunk_after_start_s"], 60)
        self.assertEqual(entry["nmt"]["exit_code"], 143)
        self.assertEqual(entry["nmt"]["stop"], "SIGTERM")
        self.assertEqual(entry["nmt"]["summary"]["named"]["java_heap"]["committed"], 65536 * 1024)
        self.assertEqual(entry["nmt"]["summary"]["named"]["nio_direct"]["committed"], 4096 * 1024)
        self.assertTrue(gzip.decompress((self.out / "gateway-a-nmt.txt.gz").read_bytes()).startswith(
            b"Native Memory Tracking:"))
        kinds = [c[1] if c[1] != "exec" else c[4] if c[3:5] == ["sh", "-c"] else c[3] for c in docker.calls]
        stop_at = kinds.index("stop")
        self.assertEqual(docker.calls[stop_at][2:4], ["-t", str(jvmrec.STOP_GRACE_S)])
        self.assertTrue(all(c[1] == "exec" for c in docker.calls[:stop_at]))
        self.assertEqual(kinds[stop_at:], ["stop", "inspect", "logs"])

    def test_bounds_follow_the_appended_sizes(self):
        # R1-3: fails when run.json records the default /tmp bounds for a cell that appended other rotation sizes.
        docker = Docker()
        appended = jvmrec.options_text(["gc", "jfr"], gc_filecount=4, gc_filesize_mib=8, jfr_maxsize_mib=48)
        entries = jvmrec.collect(self.out, {"gateway-a": ["gc", "jfr"]}, self.containers, run=docker,
                                 appended={"gateway-a": "-XX:+UseG1GC " + appended})
        self.assertEqual(entries["gateway-a"]["bounds"], {"gc": 5 * 8 * 1024 * 1024, "jfr": 48 * 1024 * 1024})
        # Without the appended options (a direct call), the default sizes' bounds.
        entries = jvmrec.collect(self.out, {"gateway-a": ["gc", "jfr"]}, self.containers, run=Docker())
        self.assertEqual(entries["gateway-a"]["bounds"], jvmrec.bounds(["gc", "jfr"]))

    def test_bounds_for_reads_the_tokens(self):
        self.assertEqual(jvmrec.bounds_for(jvmrec.options_text(["gc", "jfr", "nmt"])), jvmrec.bounds(["gc", "jfr"]))
        self.assertEqual(jvmrec.bounds_for(jvmrec.options_text(["jfr"], jfr_maxsize_mib=1)), {"jfr": 1024 * 1024})
        self.assertEqual(jvmrec.bounds_for(jvmrec.options_text(["gc"], gc_filecount=1, gc_filesize_mib=64)),
                         {"gc": 2 * 64 * 1024 * 1024})
        self.assertEqual(jvmrec.bounds_for(jvmrec.options_text(["nmt"])), {})
        self.assertEqual(jvmrec.bounds_for("-Dfrj.x=1"), {})

    def test_missing_gc_log_raises(self):
        # I2: a requested GC log that is not there fails the attempt.
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["gc"]}, self.containers, run=Docker(gc=b""))

    def test_missing_jfr_raises(self):
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["jfr"]}, self.containers, run=Docker(jfr=b""))

    def test_truncated_jfr_raises(self):
        # The copy is shorter than the size the container listed.
        docker = Docker()
        whole = docker.jfr

        def short(command, timeout=120):
            if command[3:4] == ["cat"] and command[4] != jvmrec.GC_LOG:
                docker.calls.append(command)
                return 0, whole[:100], ""
            return docker(command, timeout)
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["jfr"]}, self.containers, run=short)

    def test_nmt_without_summary_raises(self):
        # A JVM killed after the grace period prints no summary: the record is missing.
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["nmt"]}, self.containers,
                           run=Docker(logs=b"started\n", exit_code=137))

    def test_failed_stop_raises(self):
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["nmt"]}, self.containers, run=Docker(stop_code=1))

    def test_service_without_container_raises(self):
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"control-api": ["gc"]}, self.containers, run=Docker())

    def _with_devices(self):
        containers = dict(self.containers)
        for n in (1, 2):
            containers[f"device-{n}"] = {"container_id": f"cid-d{n}", "name": f"frj-x-device-{n}-1"}
        return containers

    def test_clients_are_stopped_after_the_reads_and_before_the_nmt_stop(self):
        # Fails when the device simulators are not stopped first (a gateway with open Connect streams does not exit
        # within the grace period and prints no summary), when they are stopped before the GC log and JFR are read,
        # or when the nmt entry does not record which clients were stopped and how they exited.
        docker = Docker(client_codes={"cid-d1": 0, "cid-d2": 0})
        entries = jvmrec.collect(self.out, {"gateway-a": ["gc", "jfr", "nmt"]}, self._with_devices(), run=docker,
                                 clients=["device-1", "device-2"])
        stops = [c[-1] for c in docker.calls if c[:2] == ["docker", "stop"]]
        self.assertEqual(stops, ["cid-d1", "cid-d2", "cid-gw"])
        first_stop = next(i for i, c in enumerate(docker.calls) if c[:2] == ["docker", "stop"])
        self.assertTrue(all(c[1] == "exec" for c in docker.calls[:first_stop]))
        self.assertEqual([c[2:4] for c in docker.calls if c[:2] == ["docker", "stop"]],
                         [["-t", str(jvmrec.STOP_GRACE_S)]] * 3)
        rows = entries["gateway-a"]["nmt"]["clients_stopped_first"]
        self.assertEqual([(r["service"], r["container"], r["exit_code"]) for r in rows],
                         [("device-1", "frj-x-device-1-1", 0), ("device-2", "frj-x-device-2-1", 0)])
        self.assertTrue(all(r["stop_seconds"] >= 0 for r in rows))

    def test_clients_are_not_stopped_without_nmt(self):
        # Fails when a cell without an NMT record would stop the device simulators (its stack must stay whole).
        docker = Docker(client_codes={"cid-d1": 0, "cid-d2": 0})
        entries = jvmrec.collect(self.out, {"gateway-a": ["gc", "jfr"]}, self._with_devices(), run=docker,
                                 clients=["device-1", "device-2"])
        self.assertFalse([c for c in docker.calls if c[:2] == ["docker", "stop"]])
        self.assertNotIn("nmt", entries["gateway-a"])

    def test_a_client_exit_code_is_recorded_as_is(self):
        docker = Docker(client_codes={"cid-d1": 137, "cid-d2": 0})
        entries = jvmrec.collect(self.out, {"gateway-a": ["nmt"]}, self._with_devices(), run=docker,
                                 clients=["device-1", "device-2"])
        self.assertEqual([r["exit_code"] for r in entries["gateway-a"]["nmt"]["clients_stopped_first"]], [137, 0])

    def test_a_failed_client_stop_raises(self):
        docker = Docker(client_codes={"cid-d1": 0, "cid-d2": 0}, client_stop_code=1)
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["nmt"]}, self._with_devices(), run=docker,
                           clients=["device-1", "device-2"])
        self.assertNotIn(["docker", "stop", "-t", str(jvmrec.STOP_GRACE_S), "cid-gw"], docker.calls)

    def test_a_client_without_container_raises(self):
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["nmt"]}, self.containers, run=Docker(),
                           clients=["device-1"])

    def test_without_clients_the_record_is_an_empty_list(self):
        entries = jvmrec.collect(self.out, {"gateway-a": ["nmt"]}, self.containers, run=Docker())
        self.assertEqual(entries["gateway-a"]["nmt"]["clients_stopped_first"], [])

    def test_jfr_whose_start_was_dropped_raises(self):
        # The first chunk starts long after the container: maxsize dropped the older chunks.
        start_ns = jvmrec.chunk_header(chunk())[1]
        early = dt.datetime.fromtimestamp(start_ns / 1e9 - 600, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        containers = {"gateway-a": dict(self.containers["gateway-a"], started_at=early)}
        with self.assertRaises(jvmrec.RecordError):
            jvmrec.collect(self.out, {"gateway-a": ["jfr"]}, containers, run=Docker())


if __name__ == "__main__":
    unittest.main()
