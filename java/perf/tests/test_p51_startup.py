"""P5-1 in the startup timer: p5-/p6-/p7- labels and --prereg (scope 1, 1b), SIGTERM-to-exit and the start against a
silent PostgreSQL (scope 6), with fake docker commands. Phase-4 modes and labels keep their rules (I1)."""
import json
import os
import unittest

import scriptload

startup = scriptload.load("perf_startup", os.path.join(scriptload.PERF, "startup"))

SINCE = 1_765_000_000_000_000_000


def _event(cid, time_ns, exit_code):
    return json.dumps({"status": "die", "id": cid, "Type": "container", "Action": "die",
                       "Actor": {"ID": cid, "Attributes": {"exitCode": str(exit_code), "name": "frj-x"}},
                       "time": time_ns // 1_000_000_000, "timeNano": time_ns})


class LabelTest(unittest.TestCase):
    def test_counted_later_phase_labels_need_prereg(self):
        for label in ("p5-9-su-p0", "p6-1-x", "p7-3-start", "p5-x"):
            self.assertTrue(startup.prereg_required(label), label)
            with self.assertRaises(startup.SetupError) as raised:
                startup.execute("service", "control-api", label, 1, "AB", "/x/checkout", images="x.json")
            self.assertIn("needs --prereg", str(raised.exception))
        for label in ("p5-9-cal-su", "p5-1-st-sigterm", "p6-2-st-x", "p7-1-cal-y"):
            self.assertFalse(startup.prereg_required(label), label)

    def test_phase_4_labels_keep_their_rule(self):
        self.assertTrue(startup.prereg_required("p4-5-su-x"))
        self.assertFalse(startup.prereg_required("p4-5-cal-su"))
        for label in ("p4-1-st", "p4-4-gj", "p4-16-r2-su", "lab-startup"):
            self.assertFalse(startup.prereg_required(label), label)

    def test_counted_label_with_prereg_still_needs_the_manifest(self):
        import tempfile
        import pathlib
        directory = pathlib.Path(tempfile.mkdtemp())
        prereg = directory / "prereg.json"
        prereg.write_text("{}")
        with self.assertRaises(startup.SetupError) as raised:
            startup.execute("sigterm", "control-api", "p5-9-su-p0", 1, "AB", directory, images="x.json",
                            prereg=str(prereg), env={})
        self.assertIn("FRJ_PERF_MANIFEST", str(raised.exception))


class ParameterTest(unittest.TestCase):
    def test_phase_4_parameters_are_unchanged(self):
        self.assertEqual(startup.prereg_parameters("service", "gateway-a", 4, "AB"),
                         {"mode": "service", "service": "gateway-a", "reps": 4, "order": "AB"})
        self.assertEqual(startup.prereg_parameters("first-command", None, 2, "BA"),
                         {"mode": "first-command", "service": None, "reps": 2, "order": "BA"})

    def test_new_modes_add_their_timeout(self):
        self.assertEqual(startup.prereg_parameters("sigterm", "gateway-a", 2, "AB", stop_grace_s=10),
                         {"mode": "sigterm", "service": "gateway-a", "reps": 2, "order": "AB", "stop_grace_s": 10})
        self.assertEqual(startup.prereg_parameters("silent-pg", "control-api", 2, "BA", exit_timeout_s=300)[
            "exit_timeout_s"], 300)

    def test_bad_mode_parameters_are_refused_before_anything(self):
        for mode, kwargs in (("service", {"stop_grace_s": 10}), ("sigterm", {"exit_timeout_s": 10}),
                             ("sigterm", {"stop_grace_s": 0}), ("silent-pg", {"exit_timeout_s": 901}),
                             ("silent-pg", {"exit_timeout_s": True})):
            with self.assertRaises(startup.SetupError, msg=(mode, kwargs)):
                startup.execute(mode, "control-api", "lab-p51", 1, "AB", "/x/checkout", images="x.json",
                                set_affinity=lambda *_: self.fail("pinned"), **kwargs)
        for mode in ("sigterm", "silent-pg"):
            with self.assertRaises(startup.SetupError):
                startup.execute(mode, None, "lab-p51", 1, "AB", "/x/checkout", images="x.json")
            self.assertEqual(startup.main([mode, "--label", "lab-p51", "--images", "x.json"]), 2)


class DieEventTest(unittest.TestCase):
    def test_first_die_at_or_after_since(self):
        calls = []

        def run(argv):
            calls.append(argv)
            return 0, "\n".join([_event("c1", SINCE - 5_000_000, 0), "", _event("c1", SINCE + 2_500_000, 143),
                                 _event("c1", SINCE + 9_000_000, 1)]) + "\n", ""
        event = startup.die_event("c1", SINCE, run=run, wall_ns=lambda: SINCE + 10_000_000)
        self.assertEqual(event, {"time_ns": SINCE + 2_500_000, "exit_code": 143})
        argv = calls[0]
        self.assertEqual(argv[:2], ["docker", "events"])
        self.assertIn("container=c1", argv)
        self.assertIn("event=die", argv)
        self.assertEqual(argv[argv.index("--since") + 1], str(SINCE // 1_000_000_000 - 1))

    def test_no_event_or_failed_command_is_refused(self):
        with self.assertRaises(startup.SetupError):
            startup.die_event("c1", SINCE, run=lambda argv: (0, _event("c1", SINCE - 1, 0), ""))
        with self.assertRaises(startup.SetupError):
            startup.die_event("c1", SINCE, run=lambda argv: (1, "", "daemon"))


class StopTimingTest(unittest.TestCase):
    def _stop(self, exit_code, stop_code=0):
        calls = []
        clock = iter([100.0, 100.75])

        def run(argv):
            calls.append(argv)
            return stop_code, "", "" if stop_code == 0 else "boom"

        def events(cid, since, wall_ns=None):
            self.assertEqual(since, SINCE)
            return {"time_ns": SINCE + 640_000_000, "exit_code": exit_code}
        inspect = lambda cid: {"State": {"ExitCode": exit_code, "OOMKilled": False,
                                         "FinishedAt": "2026-12-06T02:00:00.5Z"}}
        timing = startup.stop_timing("c1", grace_s=10, run=run, inspect=inspect, wall_ns=lambda: SINCE,
                                     clock=lambda: next(clock), events=events)
        return timing, calls

    def test_sigterm_to_die(self):
        timing, calls = self._stop(143)
        self.assertEqual(calls, [["docker", "stop", "-t", "10", "c1"]])
        self.assertAlmostEqual(timing["stop_to_die_ms"], 640.0)
        self.assertAlmostEqual(timing["stop_call_return_ms"], 750.0)
        self.assertEqual(timing["exit_code"], 143)
        self.assertFalse(timing["killed_after_grace"])
        self.assertEqual(timing["stop_grace_s"], 10)

    def test_sigkill_after_grace_is_flagged(self):
        timing, _calls = self._stop(137)
        self.assertTrue(timing["killed_after_grace"])

    def test_failed_stop_is_refused(self):
        with self.assertRaises(startup.SetupError):
            self._stop(0, stop_code=1)


class SilentStartTest(unittest.TestCase):
    def _fixture(self, states, start_code=0, unpause_code=0, clock_step=1.0):
        calls = []
        states = list(states)
        now = {"t": 0.0}

        def run(argv):
            calls.append(argv[:2] + argv[-1:])
            if argv[1] == "start":
                return start_code, "", "" if start_code == 0 else "start failed"
            if argv[1] == "unpause":
                return unpause_code, "", ""
            return 0, "", ""

        def inspect(cid):
            status = states.pop(0) if len(states) > 1 else states[0]
            restarts = 0
            if status.startswith("running+"):  # running again after Docker restarted it (restart policy)
                status, restarts = "running", int(status.split("+")[1])
            info = {"State": {"Status": status, "ExitCode": 1 if status == "exited" else 0, "OOMKilled": False,
                              "StartedAt": "2026-12-06T02:00:00.100Z", "FinishedAt": "2026-12-06T02:00:10.600Z"},
                    "RestartCount": restarts,
                    "NetworkSettings": {"Networks": {"frj-x_default": {"IPAddress": "10.1.0.9"}}}}
            return info

        def clock():
            now["t"] += clock_step
            return now["t"]

        def events(cid, since, wall_ns=None):
            return {"time_ns": SINCE + 10_400_000_000, "exit_code": 1}
        return calls, run, inspect, clock, events

    def test_exit_against_a_paused_postgres(self):
        calls, run, inspect, clock, events = self._fixture(["running", "running", "exited"])
        paused = []
        timing, _info = startup.silent_start_timing(
            "svc", "pg", "frj-x", 8080, timeout_s=300, paused=paused, run=run, inspect=inspect,
            wall_ns=lambda: SINCE, clock=clock, sleep=lambda _s: None, events=events)
        self.assertEqual([c[1] for c in calls], ["pause", "start", "unpause"])
        self.assertEqual(calls[0][-1], "pg")
        self.assertEqual(paused, [])
        self.assertTrue(timing["exited"])
        self.assertAlmostEqual(timing["start_to_exit_ms"], 10_400.0)
        self.assertAlmostEqual(timing["started_at_to_finished_at_ms"], 10_500.0)
        self.assertEqual(timing["exit_code"], 1)
        self.assertFalse(timing["restarted"])
        self.assertEqual(timing["exit_timeout_s"], 300)

    def test_exit_followed_by_a_restart_is_an_exit(self):
        # The lab's restart policy (unless-stopped) restarts an exited service at once; fails when that exit is
        # missed (the poll then sees only "running" or "restarting"), or when the restarted run's StartedAt is
        # taken for the exited run's.
        for states in (["running", "running+1"], ["running", "restarting"]):
            calls, run, inspect, clock, events = self._fixture(states)
            timing, _info = startup.silent_start_timing(
                "svc", "pg", "frj-x", 8080, timeout_s=300, paused=[], run=run, inspect=inspect,
                wall_ns=lambda: SINCE, clock=clock, sleep=lambda _s: None, events=events)
            self.assertTrue(timing["exited"], states)
            self.assertTrue(timing["restarted"], states)
            self.assertAlmostEqual(timing["start_to_exit_ms"], 10_400.0)
            self.assertEqual(timing["exit_code"], 1)
            self.assertIsNone(timing["started_at_to_finished_at_ms"])

    def test_service_still_running_at_the_timeout_is_recorded(self):
        calls, run, inspect, clock, events = self._fixture(["running"], clock_step=50.0)
        paused = []
        timing, _info = startup.silent_start_timing(
            "svc", "pg", "frj-x", 8081, timeout_s=120, paused=paused, run=run, inspect=inspect,
            wall_ns=lambda: SINCE, clock=clock, sleep=lambda _s: None, events=events,
            get=lambda url: 503 if url == "http://10.1.0.9:8081/readyz" else self.fail(url))
        self.assertFalse(timing["exited"])
        self.assertIsNone(timing["start_to_exit_ms"])
        self.assertEqual(timing["readyz_at_timeout"], 503)
        self.assertEqual(paused, [])

    def test_postgres_is_unpaused_when_the_start_fails(self):
        calls, run, inspect, clock, events = self._fixture(["created"], start_code=1)
        paused = []
        with self.assertRaises(startup.SetupError):
            startup.silent_start_timing("svc", "pg", "frj-x", 8080, timeout_s=300, paused=paused, run=run,
                                        inspect=inspect, wall_ns=lambda: SINCE, clock=clock,
                                        sleep=lambda _s: None, events=events)
        self.assertEqual([c[1] for c in calls], ["pause", "start", "unpause"])
        self.assertEqual(paused, [])

    def test_a_failed_unpause_leaves_it_for_cleanup(self):
        calls, run, inspect, clock, events = self._fixture(["exited"], unpause_code=1)
        paused = []
        startup.silent_start_timing("svc", "pg", "frj-x", 8080, timeout_s=300, paused=paused, run=run,
                                    inspect=inspect, wall_ns=lambda: SINCE, clock=clock, sleep=lambda _s: None,
                                    events=events)
        self.assertEqual(paused, ["pg"])
        tried = []
        problems = startup.unpause_all(paused, run=lambda argv: (tried.append(argv), (1, "", "busy"))[1])
        self.assertEqual(tried, [["docker", "unpause", "pg"]])
        self.assertEqual(len(problems), 1)
        self.assertEqual(paused, ["pg"])
        self.assertEqual(startup.unpause_all(paused, run=lambda argv: (0, "", "")), [])
        self.assertEqual(paused, [])


class HostConfigTest(unittest.TestCase):
    def test_exited_container_is_checked_by_host_config(self):
        expected = {"cpuset": "0-1", "nano_cpus": 1_000_000_000, "memory": 268435456, "pids_limit": 128,
                    "image_id": "sha256:j"}
        info = {"HostConfig": {"CpusetCpus": "0-1", "NanoCpus": 1_000_000_000, "Memory": 268435456,
                               "PidsLimit": 128}, "Image": "sha256:j"}
        seen = startup.check_host_config("control-api", info, expected, {})
        self.assertIsNone(seen["cgroup"])
        info["HostConfig"]["Memory"] = 1
        with self.assertRaises(startup.CheckFailed):
            startup.check_host_config("control-api", info, expected, {})


if __name__ == "__main__":
    unittest.main()
