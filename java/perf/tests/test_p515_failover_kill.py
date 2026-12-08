"""P5-15 AM7.2: the failover timer kills the gateway with SIGKILL, and the unit tests pin the argv
(`docker kill --signal KILL <container>`), so a change of signal or of the way the container is stopped fails here and
not only in the evidence check. Fake docker, fake load and clocks; no Docker."""
import contextlib
import json
import os
import pathlib
import shutil
import tempfile
import unittest

import scriptload

failover = scriptload.load("failover", os.path.join(scriptload.PERF, "failover.py"))

KILL_US = 1_765_000_000_000_000
RECORDS = {"control-api": {"address": "172.30.0.5", "container_id": "c-api"},
           "postgres": {"address": "172.30.0.2", "container_id": "c-pg"},
           "gateway-a": {"address": "172.30.0.8", "container_id": "c-a"},
           "gateway-b": {"address": "172.30.0.9", "container_id": "c-b"}}


class _Attempt:
    def __init__(self):
        self.out = pathlib.Path(tempfile.mkdtemp(prefix="p515-failover-kill-"))
        self.record = {}

    def save(self):
        pass


class _Load:
    rows = []
    errors = []

    def start(self):
        pass

    def stop(self):
        return []

    def first_success_after(self, _kill_us):
        return {}


@contextlib.contextmanager
def _pinned():
    yield [20, 21]


class FailoverKillArgvTest(unittest.TestCase):
    def _calls(self, gateway):
        calls = []

        def run(argv):
            calls.append(list(argv))
            if argv[:2] == ["docker", "inspect"]:
                return 0, json.dumps({"Status": "exited", "ExitCode": 137, "OOMKilled": False,
                                      "StartedAt": "2026-12-06T02:00:00Z", "FinishedAt": "2026-12-06T02:01:00Z",
                                      "Pid": 0}), ""
            return 0, "", ""
        clock = {"us": KILL_US}

        def wall_us():
            clock["us"] += 1
            return clock["us"]
        callback = failover.measure(gateway, warmup_s=30, settle_s=60, load=lambda base, sql: _Load(), run=run,
                                    wall_us=wall_us, sleep=lambda _s: None, affinity=_pinned)
        attempt = _Attempt()
        self.addCleanup(shutil.rmtree, attempt.out)
        callback(attempt, dict(RECORDS))
        return calls

    def test_the_kill_is_docker_kill_with_signal_kill(self):
        for gateway, container in (("gateway-a", "c-a"), ("gateway-b", "c-b")):
            with self.subTest(gateway=gateway):
                calls = self._calls(gateway)
                kills = [argv for argv in calls
                         if argv[:1] == ["docker"] and argv[1:2] in (["kill"], ["stop"], ["restart"], ["rm"])]
                self.assertEqual(kills, [["docker", "kill", "--signal", "KILL", container]])


if __name__ == "__main__":
    unittest.main()
