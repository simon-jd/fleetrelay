"""P5-1 scope 6, the perf side of the header load and the failover timer: the measure callbacks perfkit.run_measurement
calls with the stack up (fake attempt, fake docker and HTTP; no Docker, no sockets to a service)."""
import contextlib
import json
import os
import pathlib
import shutil
import tempfile
import unittest

import scriptload

headerload = scriptload.load("headerload", os.path.join(scriptload.PERF, "headerload.py"))
failover = scriptload.load("failover", os.path.join(scriptload.PERF, "failover.py"))

LEASE = "0b7c2a3e-5f1d-4c7a-9e2b-1a2b3c4d5e6f"
KILL_US = 1_765_000_000_000_000


class _Attempt:
    def __init__(self):
        self.out = pathlib.Path(tempfile.mkdtemp(prefix="p51-callbacks-"))
        self.record = {}
        self.saved = 0

    def save(self):
        self.saved += 1


def _affinity(events, cpus=(20, 21, 22, 23, 24, 25, 26, 27)):
    @contextlib.contextmanager
    def pinned():
        events.append("pin")
        try:
            yield list(cpus)
        finally:
            events.append("unpin")
    return pinned


class LoadCpusTest(unittest.TestCase):
    def test_pins_the_block_and_puts_the_affinity_back(self):
        for module in (headerload, failover):
            current = {"cpus": {28, 29, 30, 31}}
            puts = []

            def put(wanted):
                puts.append(set(wanted))
                current["cpus"] = set(wanted)
            with module.load_cpus(get=lambda: set(current["cpus"]), put=put) as cpus:
                self.assertEqual(cpus, list(range(20, 28)))
            self.assertEqual(puts, [set(range(20, 28)), {28, 29, 30, 31}])
            self.assertEqual(current["cpus"], {28, 29, 30, 31})

    def test_puts_the_affinity_back_when_the_block_raises(self):
        current = {"cpus": {28, 29}}

        def put(wanted):
            current["cpus"] = set(wanted)
        with self.assertRaises(RuntimeError):
            with failover.load_cpus(get=lambda: set(current["cpus"]), put=put):
                raise RuntimeError("boom")
        self.assertEqual(current["cpus"], {28, 29})


class HeaderLoadMeasureTest(unittest.TestCase):
    def _result(self, ok=True):
        return {"tool": "headerload", "ok": ok, "connections": 10, "still_open": 10 if ok else 9,
                "records": [{"index": 0, "opened": True}]}

    def test_bad_parameters_are_refused_before_any_connection(self):
        never = lambda *a, **k: self.fail("connected")
        for kwargs in ({"service": "redis"}, {"connections": 0}, {"connections": True}, {"connections": 2.0},
                       {"mode": "half"}, {"hold_s": -1}, {"pace_s": -0.5}, {"path": "healthz"},
                       {"head_bytes": headerload.MAX_HEAD + 1}, {"head_bytes": 10}, {"hold_s": True},
                       {"connect_timeout": "5"}):
            args = dict({"service": "gateway-a", "connections": 10, "head_bytes": 8192}, **kwargs)
            with self.assertRaises(ValueError, msg=kwargs):
                headerload.measure(args.pop("service"), args.pop("connections"), args.pop("head_bytes"),
                                   runner=never, **args)

    def test_callback_uses_the_container_address_and_records_the_summary(self):
        calls, events = [], []

        def runner(host, port, connections, head_bytes, **kwargs):
            events.append("run")
            calls.append((host, port, connections, head_bytes, kwargs))
            return self._result()
        callback = headerload.measure("gateway-b", 10, 16384, mode="complete", hold_s=20, runner=runner,
                                      affinity=_affinity(events))
        attempt = _Attempt()
        self.addCleanup(shutil.rmtree, attempt.out)
        code = callback(attempt, {"gateway-b": {"address": "172.30.0.7", "container_id": "c-b"}})
        self.assertEqual(code, 0)
        self.assertEqual(events, ["pin", "run", "unpin"])
        self.assertEqual(calls, [("172.30.0.7", 8081, 10, 16384,
                                  {"mode": "complete", "hold_s": 20, "path": "/healthz", "pace_s": 0.0,
                                   "connect_timeout": 5.0})])
        written = json.loads((attempt.out / "headerload.json").read_text())
        self.assertEqual(written["records"], [{"index": 0, "opened": True}])
        summary = attempt.record["headerload"]
        self.assertNotIn("records", summary)
        self.assertEqual(summary["service"], "gateway-b")
        self.assertEqual(summary["file"], "headerload.json")
        self.assertEqual(summary["load_cpus"], list(range(20, 28)))
        self.assertGreaterEqual(attempt.saved, 1)

    def test_a_closed_connection_fails_the_attempt(self):
        callback = headerload.measure("control-api", 10, 8192, runner=lambda *a, **k: self._result(ok=False),
                                      affinity=_affinity([]))
        attempt = _Attempt()
        self.addCleanup(shutil.rmtree, attempt.out)
        self.assertEqual(callback(attempt, {"control-api": {"address": "172.30.0.5"}}), 1)
        self.assertFalse(attempt.record["headerload"]["ok"])

    def test_a_service_without_an_address_is_refused(self):
        callback = headerload.measure("dispatcher", 1, 8192, runner=lambda *a, **k: self.fail("connected"),
                                      affinity=_affinity([]))
        attempt = _Attempt()
        self.addCleanup(shutil.rmtree, attempt.out)
        with self.assertRaises(ValueError):
            callback(attempt, {"dispatcher": {"address": None}})


class _Http:
    """control-api for one device: lease, submit, then the statuses the test lists for each command."""

    def __init__(self, statuses, submit_code=201):
        self.statuses = list(statuses)
        self.submit_code = submit_code
        self.calls = []

    def __call__(self, base, path, payload=None, auth=None, timeout=3):
        self.calls.append((base, path, payload, auth))
        if path == "/v1/leases/acquire":
            return 201, {"lease_id": LEASE}
        if path == "/v1/commands":
            return self.submit_code, ({"command_id": "cmd-1"} if self.submit_code < 300 else {"error": "x"})
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        return 200, {"status": status}


class CommandLoopTest(unittest.TestCase):
    def _loop(self, http, **kwargs):
        clock = {"t": 0.0, "us": KILL_US}

        def sleep(seconds):
            clock["t"] += seconds

        def wall_us():
            clock["us"] += 1000
            return clock["us"]
        sql = []
        loop = failover.CommandLoop("http://172.30.0.5:8080", ["lab-device-1"], http=http, sql=sql.append,
                                    wall_us=wall_us, sleep=sleep, monotonic=lambda: clock["t"], **kwargs)
        return loop, sql

    def test_lease_extends_it_with_the_closed_loop_sql(self):
        loop, sql = self._loop(_Http(["SUCCEEDED"]))
        self.assertEqual(loop.lease("lab-device-1"), LEASE)
        self.assertEqual(len(sql), 1)
        self.assertIn(f"lease_id='{LEASE}'", sql[0])
        self.assertIn("UPDATE control_leases", sql[0])

    def test_one_command_with_the_closed_loop_request(self):
        http = _Http(["PENDING", "DELIVERED", "SUCCEEDED"])
        loop, _sql = self._loop(http)
        row = loop.one("lab-device-1", LEASE)
        self.assertEqual(row["status"], "SUCCEEDED")
        self.assertEqual(row["command"], "cmd-1")
        self.assertIsNone(row["error"])
        self.assertGreater(row["observed_us"], row["submitted_us"])
        submit = [c for c in http.calls if c[1] == "/v1/commands"][0]
        self.assertEqual(submit[3], "lab-operator-only")
        body = submit[2]
        self.assertEqual((body["device_id"], body["lease_id"], body["command_type"], body["payload"],
                          body["delivery_policy"]),
                         ("lab-device-1", LEASE, "PAUSE_TASK", {"fixture": "docker-lab"}, "REQUIRE_ONLINE"))
        polls = [c[1] for c in http.calls if c[1].startswith("/v1/commands/")]
        self.assertEqual(polls, ["/v1/commands/cmd-1"] * 3)

    def test_failed_submit_and_timeout_are_recorded_rows(self):
        loop, _sql = self._loop(_Http(["SUCCEEDED"], submit_code=503))
        row = loop.one("lab-device-1", LEASE)
        self.assertEqual(row["error"], "submit: 503")
        self.assertIsNone(row["command"])
        loop, _sql = self._loop(_Http(["PENDING"]), command_timeout_s=1.0, poll_s=0.25)
        row = loop.one("lab-device-1", LEASE)
        self.assertEqual(row["error"], "timeout")
        self.assertIsNone(row["status"])

    def test_first_success_after_the_kill(self):
        loop, _sql = self._loop(_Http(["SUCCEEDED"]))
        loop.rows = [
            {"device": "d1", "status": "SUCCEEDED", "observed_us": KILL_US - 5},
            {"device": "d1", "status": "FAILED", "observed_us": KILL_US + 3},
            {"device": "d1", "status": "SUCCEEDED", "observed_us": KILL_US + 9},
            {"device": "d1", "status": "SUCCEEDED", "observed_us": KILL_US + 7},
            {"device": "d2", "status": None, "observed_us": None},
        ]
        self.assertEqual(loop.first_success_after(KILL_US), {"d1": KILL_US + 7})


class _Load:
    """A CommandLoop stand-in: records start/stop and the order around the kill."""

    def __init__(self, events, errors=(), alive=(), first=None):
        self.events = events
        self.errors = list(errors)
        self.alive = list(alive)
        self.rows = [{"device": "lab-device-1", "status": "SUCCEEDED"}]
        self.first = first or {}

    def start(self):
        self.events.append("load start")

    def stop(self):
        self.events.append("load stop")
        return list(self.alive)

    def first_success_after(self, kill_us):
        return dict(self.first)


class FailoverMeasureTest(unittest.TestCase):
    RECORDS = {"control-api": {"address": "172.30.0.5", "container_id": "c-api"},
               "postgres": {"address": "172.30.0.2", "container_id": "c-pg"},
               "gateway-a": {"address": "172.30.0.8", "container_id": "c-a"},
               "gateway-b": {"address": "172.30.0.9", "container_id": "c-b"}}

    def _sessions(self):
        rows = [("lab-device-1", "gateway-a", 1, KILL_US - 10_000_000, ""),
                ("lab-device-1", "gateway-b", 2, KILL_US + 1_500_000, ""),
                ("lab-device-2", "gateway-b", 1, KILL_US - 9_000_000, "")]
        return "".join("|".join(str(v) for v in row) + "\n" for row in rows)

    def _run(self, events, kill_code=0, acks=None):
        acks = acks if acks is not None else f"lab-device-1|cmd-9|{KILL_US + 2_000_000}|gateway-b\n"

        def run(argv):
            if argv[:2] == ["docker", "kill"]:
                events.append("kill " + argv[-1])
                return kill_code, "", "" if kill_code == 0 else "no such container"
            if argv[:2] == ["docker", "inspect"]:
                return 0, json.dumps({"Status": "exited", "ExitCode": 137, "OOMKilled": False,
                                      "StartedAt": "2026-12-06T02:00:00Z",
                                      "FinishedAt": "2026-12-06T02:01:00.5Z", "Pid": 0}), ""
            if argv[:3] == ["docker", "exec", "c-pg"] and "psql" in argv:
                sql = argv[-1]
                if "UPDATE control_leases" in sql:
                    return 0, "UPDATE 1\n", ""
                if "FROM device_sessions" in sql:
                    return 0, self._sessions(), ""
                if "FROM commands" in sql:
                    return 0, acks, ""
            return 1, "", f"unexpected {argv}"
        return run

    def _callback(self, events, load, **kwargs):
        clock = {"us": KILL_US - 1}

        def wall_us():
            clock["us"] += 1
            return clock["us"]
        made = []

        def factory(base, sql):
            made.append(base)
            sql("UPDATE control_leases SET expires_at=now() WHERE lease_id='x'")
            return load
        callback = failover.measure("gateway-a", warmup_s=30, settle_s=60, load=factory,
                                    run=self._run(events, **kwargs), wall_us=wall_us,
                                    sleep=lambda s: events.append(f"sleep {s}"), affinity=_affinity(events))
        return callback, made

    def test_kill_under_load_and_the_tables(self):
        events = []
        load = _Load(events, first={"lab-device-1": KILL_US + 2_100_000})
        callback, made = self._callback(events, load)
        attempt = _Attempt()
        self.addCleanup(shutil.rmtree, attempt.out)
        code = callback(attempt, dict(self.RECORDS))
        self.assertEqual(code, 0, attempt.record.get("failover"))
        self.assertEqual(made, ["http://172.30.0.5:8080"])
        self.assertEqual(events, ["pin", "load start", "unpin", "sleep 30", "kill c-a", "sleep 60", "load stop"])
        summary = attempt.record["failover"]
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["affected"], ["lab-device-1"])
        self.assertEqual(summary["kill_us"], KILL_US)
        self.assertEqual(summary["reconnect_ms"]["max"], 1500.0)
        self.assertEqual(summary["ack_ms"]["max"], 2000.0)
        self.assertEqual(summary["client_ack_ms"]["max"], 2100.0)
        self.assertEqual(summary["killed_state"]["ExitCode"], 137)
        self.assertEqual(summary["load_cpus"], list(range(20, 28)))
        self.assertEqual(summary["gateway"], "gateway-a")
        self.assertNotIn("devices", summary)
        written = json.loads((attempt.out / "failover.json").read_text())
        self.assertEqual(len(written["sessions"]), 3)
        self.assertEqual(written["devices"][0]["ack_command"], "cmd-9")

    def test_incomplete_recovery_or_load_errors_fail_the_attempt(self):
        for load_kwargs, acks in (({}, ""), ({"errors": ["lab-device-1: RuntimeError: lease"]}, None),
                                  ({"alive": ["failover-lab-device-1"]}, None)):
            events = []
            callback, _made = self._callback(events, _Load(events, **load_kwargs), acks=acks)
            attempt = _Attempt()
            self.addCleanup(shutil.rmtree, attempt.out)
            self.assertEqual(callback(attempt, dict(self.RECORDS)), 1, load_kwargs)

    def test_a_failed_kill_stops_the_load_and_raises(self):
        events = []
        callback, _made = self._callback(events, _Load(events), kill_code=1)
        attempt = _Attempt()
        self.addCleanup(shutil.rmtree, attempt.out)
        with self.assertRaises(RuntimeError):
            callback(attempt, dict(self.RECORDS))
        self.assertEqual(events[-1], "load stop")
        self.assertNotIn("failover", attempt.record)

    def test_bad_parameters_and_missing_containers_are_refused(self):
        for kwargs in ({"gateway": "gateway-c"}, {"warmup_s": 0}, {"settle_s": True}, {"settle_s": "60"}):
            args = dict({"gateway": "gateway-b"}, **kwargs)
            with self.assertRaises(ValueError, msg=kwargs):
                failover.measure(args.pop("gateway"), **args)
        events = []
        callback, made = self._callback(events, _Load(events))
        records = dict(self.RECORDS)
        del records["postgres"]
        attempt = _Attempt()
        self.addCleanup(shutil.rmtree, attempt.out)
        with self.assertRaises(RuntimeError):
            callback(attempt, records)
        self.assertEqual(made, [])
        self.assertEqual(events, [])


class ContainerStateTest(unittest.TestCase):
    def test_state_fields_or_the_error(self):
        state = failover.container_state("c", run=lambda argv: (0, '{"Status": "exited", "ExitCode": 137}', ""))
        self.assertEqual(state["ExitCode"], 137)
        self.assertIsNone(state["FinishedAt"])
        self.assertIn("error", failover.container_state("c", run=lambda argv: (1, "", "gone")))
        self.assertIn("error", failover.container_state("c", run=lambda argv: (0, "nope", "")))


if __name__ == "__main__":
    unittest.main()
