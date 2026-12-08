"""P5-15 AM2.1 and AM2.2: when the stack does not start, run.json records each application container's state
(setup_state) before cleanup; a JVM-record error names the service whose record failed. docker is a fake."""
import contextlib
import pathlib
import tempfile
import unittest

import scriptload
import test_jvmrec_collect
import test_measure

perfkit = scriptload.perfkit
jvmrec = test_jvmrec_collect.jvmrec


class FakeAttempt:
    def __init__(self):
        self.record = {}
        self.saved = 0
        self.failed = []
        self.out = pathlib.Path(tempfile.mkdtemp())

    def save(self):
        self.saved += 1

    @contextlib.contextmanager
    def stage(self, _name):
        yield

    def fail_step(self, step, exc, exit_code=2):
        self.failed.append((step, str(exc), exit_code))


def _infos(project):
    infos = test_measure._infos(project)
    infos["control-api"]["State"].update(Status="exited", ExitCode=3, OOMKilled=False,
                                         Health={"Status": "unhealthy"})
    infos["control-api"]["RestartCount"] = 2
    infos["gateway-a"]["State"].update(Status="running", ExitCode=0, OOMKilled=False, Health={"Status": "healthy"})
    infos["gateway-a"]["RestartCount"] = 0
    del infos["dispatcher"]
    return infos


class SetupStateTest(unittest.TestCase):
    def _capture(self, logs):
        calls = []

        def capture(argv):
            calls.append(argv)
            assert argv[:3] == ["docker", "logs", "--tail"], argv
            text = logs.get(argv[-1])
            return (0, text, "") if text is not None else (1, "", "no such container")
        return calls, capture

    def test_row_fields(self):
        info = {"State": {"Status": "exited", "ExitCode": 137, "OOMKilled": True}, "RestartCount": 1}
        self.assertEqual(perfkit.container_setup_state(info, "x\njava.lang.OutOfMemoryError: Java heap space\n"
                                                       "Exception java.lang.OutOfMemoryError\n"),
                         {"status": "exited", "health": None, "oom_killed": True, "exit_code": 137,
                          "restart_count": 1, "oom_lines": 2})
        self.assertEqual(tuple(perfkit.container_setup_state(info, None)), perfkit.SETUP_STATE_FIELDS)
        self.assertIsNone(perfkit.container_setup_state(info, None)["oom_lines"])

    def test_failed_compose_up_records_every_application_container(self):
        # Fails when a failed `compose up` raises before the containers are inspected, when a field is missing or
        # when the attempt no longer fails at setup.
        label = "lab-setup-state"
        project = perfkit.labkit.project_name(label)
        infos = _infos(project)
        cid = {service: info["Id"] for service, info in infos.items()}
        logs = {cid["control-api"]: "starting\njava.lang.OutOfMemoryError: Java heap space\n",
                cid["gateway-a"]: "ready\n"}
        calls, capture = self._capture(logs)
        events = []
        compose = test_measure._compose(events, test_measure._config_text())

        def failing_up(argv, env):
            if "up" in argv:
                events.append("up")
                return 1, "", "dependency failed to start: container control-api is unhealthy"
            return compose(argv, env)

        attempt = FakeAttempt()
        swap = test_measure._Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        try:
            with self.assertRaisesRegex(perfkit.SetupError, "compose up exited 1"):
                perfkit.up("java", label, root=pathlib.Path("/x/checkout"), images=test_measure._lab_images(),
                           attempt=attempt, run_compose=failing_up, inspect_project=lambda _p: infos,
                           capture=capture)
        finally:
            swap.restore()
        state = attempt.record["setup_state"]
        self.assertEqual(sorted(state), sorted(perfkit.APP_SERVICES))
        self.assertEqual(state["control-api"], {"status": "exited", "health": "unhealthy", "oom_killed": False,
                                                "exit_code": 3, "restart_count": 2, "oom_lines": 1})
        self.assertEqual(state["gateway-a"]["oom_lines"], 0)
        self.assertEqual(state["dispatcher"], {"error": "no container"})
        # gateway-b's log could not be read: its state is still recorded, oom_lines None with the reason.
        self.assertIsNone(state["gateway-b"]["oom_lines"])
        self.assertIn("docker logs exited 1", state["gateway-b"]["log_error"])
        self.assertGreaterEqual(attempt.saved, 1)
        self.assertEqual({argv[3] for argv in calls}, {str(perfkit.SETUP_STATE_LOG_TAIL)})
        self.assertNotIn("services", attempt.record)

    def test_a_failed_inspection_is_recorded_not_raised(self):
        attempt = FakeAttempt()

        def inspect(_project):
            raise perfkit.SetupError("docker ps failed: daemon gone")
        self.assertEqual(perfkit.record_setup_state(attempt, "frj-x", inspect, capture=lambda argv: (0, "", "")), {})
        self.assertEqual(attempt.record["setup_state_error"], "SetupError: docker ps failed: daemon gone")

    def test_readyz_timeout_records_the_state_too(self):
        label = "lab-setup-readyz"
        infos = test_measure._infos(perfkit.labkit.project_name(label))
        attempt = FakeAttempt()
        swap = test_measure._Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        try:
            with self.assertRaises(perfkit.SetupError):
                perfkit.up("go", label, root=pathlib.Path("/x/checkout"), images=test_measure._lab_images(),
                           attempt=attempt, run_compose=test_measure._compose([], test_measure._config_text()),
                           inspect_project=lambda _p: infos, http_get=lambda _url: 503, ready_timeout=0,
                           capture=lambda argv: (0, "", ""))
        finally:
            swap.restore()
        self.assertEqual(sorted(attempt.record["setup_state"]), sorted(perfkit.APP_SERVICES))

    def test_a_started_stack_records_no_setup_state(self):
        label = "lab-setup-ok"
        infos = test_measure._infos(perfkit.labkit.project_name(label))
        attempt = FakeAttempt()
        swap = test_measure._Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        try:
            perfkit.up("go", label, root=pathlib.Path("/x/checkout"), images=test_measure._lab_images(),
                       attempt=attempt, run_compose=test_measure._compose([], test_measure._config_text()),
                       inspect_project=lambda _p: infos, http_get=lambda _url: 200)
        finally:
            swap.restore()
        self.assertNotIn("setup_state", attempt.record)


class RecordErrorNamesTheServiceTest(unittest.TestCase):
    def setUp(self):
        self.out = pathlib.Path(tempfile.mkdtemp())
        self.containers = {"gateway-a": {"container_id": "cid-gw", "name": "frj-x-gateway-a-1",
                                         "started_at": test_jvmrec_collect.started_before_chunk()}}

    def test_gc_log_without_its_head(self):
        # AM2.2: a GC log whose 'Using <collector>' line was rotated away fails with the service's name.
        text = b"\n".join(line for line in test_jvmrec_collect.gc_text().splitlines() if b"Using " not in line)
        docker = test_jvmrec_collect.Docker(gc=text)
        with self.assertRaisesRegex(jvmrec.RecordError, r"^gateway-a: gc log: no 'Using <collector>' line"):
            jvmrec.collect(self.out, {"gateway-a": ["gc"]}, self.containers, run=docker)

    def test_jfr_and_nmt_errors(self):
        with self.assertRaisesRegex(jvmrec.RecordError, r"^gateway-a: jfr: "):
            jvmrec.collect(self.out, {"gateway-a": ["jfr"]}, self.containers,
                           run=test_jvmrec_collect.Docker(jfr=b""))
        with self.assertRaisesRegex(jvmrec.RecordError, r"^gateway-a: nmt: no native-memory summary"):
            jvmrec.collect(self.out, {"gateway-a": ["nmt"]}, self.containers,
                           run=test_jvmrec_collect.Docker(logs=b"started\n", exit_code=137))

    def test_the_service_is_named_once(self):
        with self.assertRaises(jvmrec.RecordError) as raised:
            jvmrec.collect(self.out, {"control-api": ["gc"]}, self.containers, run=test_jvmrec_collect.Docker())
        self.assertEqual(str(raised.exception), "control-api: no container to read records from")


if __name__ == "__main__":
    unittest.main()
