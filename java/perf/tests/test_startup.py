"""The /readyz poller against a stub server. 503 and connection refused are not ready."""
import json
import os
import pathlib
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

import scriptload

startup = scriptload.load("perf_startup", os.path.join(scriptload.PERF, "startup"))
FORBIDDEN = {8080, 8081, 8083, 9090, 3001}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_GET(self):
        if time.monotonic() < self.server.ready_at:
            self.send_response(503)
        else:
            self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, fmt, *args):
        return


class PollerTest(unittest.TestCase):
    def test_stub_delay_is_within_one_poll_and_503_is_not_ready(self):
        # Fails when a 503 is treated as ready, or when the reported delay is not the server's delay.
        delay = 0.25
        interval = 0.01
        tolerance = 0.15
        server = HTTPServer(("127.0.0.1", 0), _Handler)
        self.addCleanup(server.server_close)
        port = server.server_address[1]
        self.assertNotIn(port, FORBIDDEN)
        server.ready_at = time.monotonic() + delay
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{port}/readyz"
        result = startup.poll_until_ready(url, interval_s=interval, timeout_s=2)
        self.assertGreaterEqual(result["elapsed_s"], delay - 0.05)
        self.assertLess(result["elapsed_s"], delay + interval + tolerance)
        self.assertGreater(result["polls"], 1)
        self.assertTrue(any(entry["status"] == 503 for entry in result["log"]))
        self.assertEqual(result["log"][-1]["status"], 200)
        self.assertTrue(all(entry["status"] != 200 for entry in result["log"][:-1]))

    def test_connection_refused_is_not_ready(self):
        # Fails when a connection error is reported as ready.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        self.assertNotIn(port, FORBIDDEN)
        with self.assertRaises(startup.NotReady) as raised:
            startup.poll_until_ready(
                f"http://127.0.0.1:{port}/readyz", interval_s=0.01, timeout_s=0.12, request_timeout=0.05,
            )
        self.assertGreaterEqual(raised.exception.polls, 1)
        self.assertTrue(all(entry["status"] != 200 for entry in raised.exception.log))
        self.assertTrue(any(entry["error"] for entry in raised.exception.log))


class FirstLogLineTest(unittest.TestCase):
    def _ms(self, out, err):
        def capture(command, timeout=None, attempt=None):
            self.assertEqual(command[:3], ["docker", "logs", "--timestamps"])
            return 0, out, err

        started = startup.parse_docker_time("2026-01-02T00:00:00.000000000Z")
        return startup.first_log_line_ms("box1", started, None, capture=capture)

    def test_stderr_only_is_the_first_line(self):
        # Fails when the first log line ignores the stderr stream.
        ms = self._ms("", "2026-01-02T00:00:00.250000000Z listening\n")
        self.assertAlmostEqual(ms, 250.0, places=3)

    def test_earlier_stderr_wins_over_stdout(self):
        # Fails when the first log line is stdout even if stderr started earlier.
        ms = self._ms(
            "2026-01-02T00:00:03.000000000Z stdout\n",
            "2026-01-02T00:00:01.000000000Z stderr\n",
        )
        self.assertAlmostEqual(ms, 1000.0, places=3)

    def test_earlier_stdout_wins_over_stderr(self):
        # Fails when the first log line is always taken from stderr.
        ms = self._ms(
            "2026-01-02T00:00:00.100000000Z stdout\n",
            "2026-01-02T00:00:00.400000000Z stderr\n",
        )
        self.assertAlmostEqual(ms, 100.0, places=3)


class _StartProc:
    def __init__(self, code):
        self.code = code
        self.returncode = None
        self.reaped = False

    def poll(self):
        return self.returncode

    def communicate(self, timeout=None):
        self.reaped = True
        self.returncode = self.code
        err = "" if self.code == 0 else "start failed"
        return "", err

    def kill(self):
        if self.returncode is None:
            self.returncode = -9
        self.reaped = True


class _ExitedProc:
    """A start CLI that has already exited non-zero before the address exists."""

    def __init__(self):
        self.returncode = 1
        self.reaped = False

    def poll(self):
        return 1

    def communicate(self, timeout=None):
        self.reaped = True
        self.returncode = 1
        return "", "boom"

    def kill(self):
        self.reaped = True


class MeasureStartTest(unittest.TestCase):
    def _inspect(self, state):
        def inspect(cid):
            self.assertEqual(cid, "box1")
            state["n"] += 1
            if state["n"] < 3:
                return {
                    "State": {"StartedAt": "0001-01-01T00:00:00Z"},
                    "NetworkSettings": {"Networks": {}},
                }
            return {
                "Image": "sha256:abc",
                "State": {"StartedAt": "2026-01-01T00:00:00.000000000Z"},
                "NetworkSettings": {
                    "Networks": {"frj-p4-1-sample_default": {"IPAddress": "10.0.0.8"}},
                },
            }
        return inspect

    def _measure(self, proc, statuses):
        # Fails when the address wait sleeps longer than 5 ms.
        self.assertLessEqual(startup.ADDRESS_WAIT_S, 0.005)
        state = {"n": 0}
        order = []
        calls = []
        polling = {"on": False}
        argv_seen = []

        def popen(argv, **kwargs):
            order.append("popen")
            argv_seen.append(list(argv))
            return proc

        def inspect(cid):
            order.append("inspect")
            return self._inspect(state)(cid)

        def get(url):
            polling["on"] = True
            self.assertFalse(proc.reaped)
            self.assertIsNone(proc.poll())
            order.append("get")
            calls.append(url)
            return statuses[len(calls) - 1]

        def sleep(seconds):
            if not polling["on"]:
                self.assertLessEqual(seconds, 0.005)
            order.append(("sleep", seconds))
            time.sleep(seconds)

        timing, log, info, started_at = startup.measure_started_service(
            "box1", "frj-p4-1-sample", 9,
            popen=popen, inspect=inspect, get=get, sleep=sleep, timeout_s=2,
        )
        return timing, log, info, started_at, state, order, calls, argv_seen

    def _assert_fields(self, timing):
        for key in (
            "address_known_ms", "first_poll_ms", "docker_start_return_ms", "ready_on_first_poll",
            "started_at_to_ready_ms", "start_call_to_ready_ms", "polls",
        ):
            self.assertIn(key, timing)
        self.assertEqual(set(timing["address_known_ms"]), {"from_started_at", "from_start_call"})
        self.assertEqual(set(timing["first_poll_ms"]), {"from_started_at", "from_start_call"})
        for clock in ("from_started_at", "from_start_call"):
            self.assertIsInstance(timing["address_known_ms"][clock], float)
            self.assertIsInstance(timing["first_poll_ms"][clock], float)
        self.assertIsInstance(timing["docker_start_return_ms"], float)
        self.assertIsInstance(timing["ready_on_first_poll"], bool)
        self.assertLessEqual(
            timing["address_known_ms"]["from_start_call"],
            timing["first_poll_ms"]["from_start_call"],
        )

    def test_poll_starts_before_popen_finishes(self):
        # Fails when polling waits for docker start, or when the new fields are absent.
        proc = _StartProc(0)
        timing, log, info, started_at, state, order, calls, argv_seen = self._measure(proc, [503, 200])
        self.assertEqual(argv_seen, [["docker", "start", "box1"]])
        self.assertGreaterEqual(state["n"], 3)
        self.assertEqual(order[0], "popen")
        self.assertLess(order.index("inspect"), order.index("get"))
        self.assertEqual(calls, ["http://10.0.0.8:9/readyz", "http://10.0.0.8:9/readyz"])
        self.assertTrue(proc.reaped)
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(timing["ready_on_first_poll"])
        self.assertEqual(timing["polls"], 2)
        self.assertEqual(log[0]["status"], 503)
        self.assertEqual(log[-1]["status"], 200)
        self.assertEqual(timing["address"], "10.0.0.8")
        self.assertIsNotNone(started_at)
        self.assertEqual(info["Image"], "sha256:abc")
        self._assert_fields(timing)
        self.assertLess(timing["first_poll_ms"]["from_start_call"], timing["docker_start_return_ms"])
        address_sleeps = [item for item in order if item[0] == "sleep" and item[1] <= 0.005]
        self.assertGreaterEqual(len(address_sleeps), 2)

    def test_created_address_waits_for_a_real_start_time(self):
        # Fails when a created container's address is polled before State.StartedAt is real,
        # or when that poll waits until docker start has exited.
        proc = _StartProc(0)
        state = {"n": 0}
        calls = []

        def popen(argv, **kwargs):
            return proc

        def inspect(cid):
            state["n"] += 1
            networks = {"frj-p4-1-sample_default": {"IPAddress": "10.0.0.8"}}
            if state["n"] < 3:
                return {
                    "State": {"StartedAt": "0001-01-01T00:00:00Z", "Running": False},
                    "NetworkSettings": {"Networks": networks},
                }
            return {
                "Image": "sha256:abc",
                "State": {"StartedAt": "2026-01-01T00:00:00.000000000Z", "Running": True},
                "NetworkSettings": {"Networks": networks},
            }

        def get(url):
            self.assertGreaterEqual(state["n"], 3)
            self.assertFalse(proc.reaped)
            self.assertIsNone(proc.poll())
            calls.append(url)
            return 200

        timing, _log, _info, started_at = startup.measure_started_service(
            "box1", "frj-p4-1-sample", 9,
            popen=popen, inspect=inspect, get=get, timeout_s=2,
        )
        self.assertEqual(calls, ["http://10.0.0.8:9/readyz"])
        self.assertIsNotNone(started_at)
        self.assertTrue(proc.reaped)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(timing["ready_on_first_poll"])
        self._assert_fields(timing)
        self.assertLess(timing["first_poll_ms"]["from_start_call"], timing["docker_start_return_ms"])

    def test_ready_on_first_poll_when_the_first_status_is_200(self):
        # Fails when a first 200 is not recorded as an upper bound.
        proc = _StartProc(0)
        timing, _log, _info, _started, _state, _order, calls, _argv = self._measure(proc, [200])
        self.assertEqual(calls, ["http://10.0.0.8:9/readyz"])
        self.assertTrue(timing["ready_on_first_poll"])
        self.assertEqual(timing["polls"], 1)
        self.assertTrue(proc.reaped)
        self._assert_fields(timing)

    def test_nonzero_start_after_poll_fails(self):
        # Fails when a non-zero docker start is ignored once /readyz has returned 200.
        proc = _StartProc(1)
        state = {"n": 0}
        calls = []

        def popen(argv, **kwargs):
            return proc

        def get(url):
            self.assertFalse(proc.reaped)
            self.assertIsNone(proc.poll())
            calls.append(url)
            return 200

        with self.assertRaises(startup.SetupError) as raised:
            startup.measure_started_service(
                "box1", "frj-p4-1-sample", 9,
                popen=popen, inspect=self._inspect(state), get=get, timeout_s=2,
            )
        self.assertIn("docker start", str(raised.exception))
        self.assertTrue(calls)
        self.assertGreaterEqual(state["n"], 3)
        self.assertTrue(proc.reaped)
        self.assertEqual(proc.returncode, 1)

    def test_nonzero_start_before_address_fails(self):
        # Fails when a start CLI that has already exited non-zero is polled anyway.
        proc = _ExitedProc()
        state = {"n": 0}
        calls = []

        def popen(argv, **kwargs):
            return proc

        def get(url):
            calls.append(url)
            return 200

        with self.assertRaises(startup.SetupError) as raised:
            startup.measure_started_service(
                "box1", "frj-p4-1-sample", 9,
                popen=popen, inspect=self._inspect(state), get=get, timeout_s=2,
            )
        self.assertIn("docker start", str(raised.exception))
        self.assertEqual(calls, [])
        self.assertEqual(state["n"], 0)
        self.assertTrue(proc.reaped)


class ServiceCreateArgvTest(unittest.TestCase):
    def test_repetition_creates_with_up_no_start(self):
        # Fails when the repetition builds a create invocation, or omits --no-start / --no-recreate.
        import pathlib
        argv = startup.service_create_argv("frj-p4-1-sample", pathlib.Path("/repo"), "control-api")
        self.assertEqual(argv[:4], ["docker", "compose", "-p", "frj-p4-1-sample"])
        self.assertIn("up", argv)
        self.assertIn("--no-start", argv)
        self.assertIn("--no-deps", argv)
        self.assertIn("--no-recreate", argv)
        self.assertEqual(argv[-1], "control-api")
        self.assertNotIn("create", argv)
        self.assertNotRegex(" ".join(argv), r"create.*--no-deps")


def _git_root():
    root = pathlib.Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@invalid"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "--allow-empty", "-q", "-m", "init"], check=True)
    return root


def _startup_images(path):
    rows = []
    for service in ("control-api", "dispatcher", "stream-gateway", "device-sim"):
        for side in ("go", "java"):
            rows.append({
                "service": service, "side": side,
                "tag": f"{service}-{side}", "image_id": f"sha256:{service}-{side}",
            })
    path.write_text(json.dumps(rows))
    return path


class StartupImagesAndPinTest(unittest.TestCase):
    def test_images_are_required_and_the_flag_is_required(self):
        # Fails when execute starts without images.json, or when --images is optional.
        pins = []
        with self.assertRaises(startup.SetupError) as raised:
            startup.execute(
                "service", "control-api", "lab-startup", 1, "AB", "/x/checkout", images=None,
                set_affinity=lambda _pid, cpus: pins.append(set(cpus)),
            )
        self.assertIn("images.json is required", str(raised.exception))
        self.assertEqual(pins, [])
        with self.assertRaises(SystemExit) as raised:
            startup.main(["service", "--service", "control-api", "--label", "lab-startup"])
        self.assertEqual(raised.exception.code, 2)

    def test_execute_pins_before_compose_and_records_runner_cpus(self):
        # Fails when the setter is not {28, 29, 30, 31}, or when it runs after compose.
        root = _git_root()
        self.addCleanup(lambda: shutil.rmtree(root))
        images = _startup_images(root / "images.json")
        events = []

        def merged(*_args, **_kwargs):
            events.append("compose")
            raise startup.SetupError("stop before containers")

        def save(_root, label, path):
            events.append(("host-state", pathlib.Path(path).name))
            pathlib.Path(path).write_text(f"label: {label}\nutc: t\ngit_sha: abc\nmachine: test\n")
            return 0

        saved = (
            startup.perfkit.merged_config,
            startup.labkit.run_logged,
            startup.labkit.residual_problems,
        )
        startup.perfkit.merged_config = merged
        startup.labkit.run_logged = lambda *args, **kwargs: 0
        startup.labkit.residual_problems = lambda _project: []
        try:
            code = startup.execute(
                "service", "control-api", "lab-startup", 1, "AB", root, images=str(images),
                lock=root / "lab.lock",
                env={"FRJ_LAB_LEDGER": str(root / "ledger.jsonl")},
                set_affinity=lambda _pid, cpus: events.append(("pin", set(cpus))),
                get_affinity=lambda _pid: set(startup.perfkit.RUNNER_CPUS),
                save_host_state=save,
            )
        finally:
            (startup.perfkit.merged_config, startup.labkit.run_logged,
             startup.labkit.residual_problems) = saved
        self.assertEqual(code, 2)
        self.assertEqual(events[0], ("pin", {28, 29, 30, 31}))
        self.assertIn("compose", events)
        self.assertLess(events.index(("pin", {28, 29, 30, 31})), events.index("compose"))
        record = json.loads((root / "build" / "perf" / "lab-startup" / "run.json").read_text())
        self.assertEqual(record["runner_cpus"], [28, 29, 30, 31])
        # Fails when execute skips host-state before the first compose call or after down.
        before = ("host-state", "host-state-before.txt")
        after = ("host-state", "host-state-after.txt")
        self.assertEqual([event for event in events if event in (before, after)], [before, after])
        self.assertLess(events.index(before), events.index("compose"))
        self.assertLess(events.index("compose"), events.index(after))

        events.clear()
        startup.perfkit.merged_config = merged
        try:
            with self.assertRaises(startup.SetupError):
                startup.execute(
                    "service", "control-api", "lab-startup-bad", 1, "AB", root, images=str(images),
                    lock=root / "lab.lock",
                    env={"FRJ_LAB_LEDGER": str(root / "ledger.jsonl")},
                    set_affinity=lambda _pid, cpus: events.append(("pin", set(cpus))),
                    get_affinity=lambda _pid: {0},
                    save_host_state=save,
                )
        finally:
            startup.perfkit.merged_config = saved[0]
        self.assertEqual(events, [("pin", {28, 29, 30, 31})])
        self.assertFalse((root / "build" / "perf" / "lab-startup-bad" / "run.json").exists())


def _lab_config():
    services = {}
    for name in startup.perfkit.STACK_SERVICES:
        services[name] = {
            "cpuset": startup.perfkit.PLANS["lab"][name],
            "cpus": 1,
            "mem_limit": 268435456,
            "pids_limit": 128,
        }
    return {"services": services}


_SERVICE_PIDS = {"control-api": 5101, "postgres": 5102, "redis": 5103, "migrate": 0}


def _ready_container(service, project, image_id, *, cpuset=None, memory=268435456):
    pid = _SERVICE_PIDS[service]
    return {
        "Id": f"c-{service}",
        "Image": image_id,
        "Name": f"/{project}-{service}-1",
        "State": {
            "Pid": pid,
            "ExitCode": 0,
            "Status": "exited" if service == "migrate" else "running",
            "StartedAt": "2026-01-01T00:00:00.000000000Z",
            "Health": {"Status": "healthy"},
        },
        "HostConfig": {
            "CpusetCpus": cpuset or startup.perfkit.PLANS["lab"][service],
            "NanoCpus": 1_000_000_000,
            "Memory": memory,
            "PidsLimit": 128,
        },
        "NetworkSettings": {"Networks": {f"{project}_default": {"IPAddress": "10.9.0.8"}}},
    }


def _cgroup_reader(containers, effective_for=None):
    files = {}
    for service, info in containers.items():
        pid = (info.get("State") or {}).get("Pid") or 0
        if not pid:
            continue
        relative = f"/measured/{pid}"
        base = "/sys/fs/cgroup" + relative
        files[f"/proc/{pid}/cgroup"] = f"0::{relative}\n"
        effective = info["HostConfig"]["CpusetCpus"]
        if effective_for and service in effective_for:
            effective = effective_for[service]
        files[base + "/cpuset.cpus.effective"] = effective + "\n"
        files[base + "/cpu.max"] = startup.perfkit.expected_cpu_max(1_000_000_000) + "\n"
        files[base + "/memory.max"] = str(info["HostConfig"]["Memory"]) + "\n"

    def read_text(path):
        if path not in files:
            raise OSError(path)
        return files[path]

    return read_text


class ServiceVerificationTest(unittest.TestCase):
    """Single-service repetitions. Every Docker call is a fake."""

    def _execute(self, label, *, image_id=None, cpuset=None, memory_for=None,
                 effective_for=None, inspect_image=None, bad_local_image=False):
        root = _git_root()
        self.addCleanup(lambda: shutil.rmtree(root))
        images = _startup_images(root / "images.json")
        by_tag = {rec["tag"]: rec["image_id"] for rec in json.loads(images.read_text())}
        names = ("control-api", "postgres", "redis", "migrate")

        def side_of(project):
            return "java" if str(project).endswith("-r1") else "go"

        def containers_for(project):
            side = side_of(project)
            found = {}
            for name in names:
                memory = 268435456
                if memory_for and name in memory_for:
                    memory = memory_for[name]
                one_cpuset = cpuset if name == "control-api" else None
                if name == "control-api":
                    one_image = image_id if image_id is not None else f"sha256:control-api-{side}"
                else:
                    one_image = f"sha256:{name}"
                found[name] = _ready_container(
                    name, project, one_image, cpuset=one_cpuset, memory=memory)
            return found

        started = []

        def popen(argv, **_kwargs):
            started.append(list(argv))
            return _StartProc(0)

        def inspect(cid):
            side = "java" if str(cid).endswith("-java") else "go"
            ordinal = "r1" if side == "java" else "r0"
            project = f"frj-{label}-{ordinal}"
            info = _ready_container("control-api", project, f"sha256:control-api-{side}")
            info["Id"] = cid
            return info

        def local_image(tag):
            if bad_local_image:
                return "sha256:other"
            return by_tag[tag]

        def docker_image_id(image, capture=None):
            return by_tag[image]

        def capture(argv, **_kwargs):
            if "ps" in argv and "--filter" not in argv:
                side = "java" if "-r1" in " ".join(argv) else "go"
                return 0, f"cid-{side}\n", ""
            return 0, "", ""

        def save(_root, one, path):
            pathlib.Path(path).write_text(f"label: {one}\nutc: t\ngit_sha: abc\nmachine: test\n")
            return 0

        saved = (
            startup.perfkit.merged_config,
            startup.labkit.run_logged,
            startup.labkit.residual_problems,
            startup.labkit.capture,
            startup.perfkit.inspect_project_containers,
            startup.perfkit.docker_image_id,
        )
        startup.perfkit.merged_config = lambda *_args, **_kwargs: _lab_config()
        startup.labkit.run_logged = lambda *_args, **_kwargs: 0
        startup.labkit.residual_problems = lambda _project: []
        startup.labkit.capture = capture
        startup.perfkit.inspect_project_containers = lambda project, capture=None: containers_for(project)
        startup.perfkit.docker_image_id = docker_image_id
        try:
            code = startup.execute(
                "service", "control-api", label, 1, "AB", root, images=str(images),
                lock=root / "lab.lock",
                env={"FRJ_LAB_LEDGER": str(root / "ledger.jsonl")},
                set_affinity=lambda _pid, _cpus: None,
                get_affinity=lambda _pid: set(startup.perfkit.RUNNER_CPUS),
                save_host_state=save,
                inspect_project=containers_for,
                read_text=_cgroup_reader(containers_for("frj-" + label + "-r0"), effective_for),
                inspect_image=inspect_image or local_image,
                popen=popen,
                inspect=inspect,
                get=lambda _url: 200,
            )
        finally:
            (startup.perfkit.merged_config, startup.labkit.run_logged,
             startup.labkit.residual_problems, startup.labkit.capture,
             startup.perfkit.inspect_project_containers,
             startup.perfkit.docker_image_id) = saved
        record = json.loads((root / "build" / "perf" / label / "run.json").read_text())
        startup_path = root / "build" / "perf" / label / "startup.json"
        rows = json.loads(startup_path.read_text()) if startup_path.is_file() else None
        return code, record, started, rows

    def _refused(self, **kwargs):
        code, record, started, rows = self._execute("lab-verify", **kwargs)
        self.assertNotEqual(code, 0)
        self.assertNotEqual(record.get("verdict"), "passed")
        error = ((record.get("failure") or {}).get("error")) or ""
        return error, started, rows

    def test_measured_image_id_mismatch_fails_the_attempt(self):
        # Fails when a measured container whose Image is not images.json still passes.
        error, _started, rows = self._refused(image_id="sha256:other")
        self.assertIn("image id differs", error)
        self.assertIsNone(rows)

    def test_host_cpuset_mismatch_fails_the_attempt(self):
        # Fails when HostConfig CpusetCpus 16-31 is accepted.
        error, _started, _rows = self._refused(cpuset="16-31")
        self.assertIn("cpuset differs", error)

    def test_cgroup_cpuset_mismatch_fails_the_attempt(self):
        # Fails when cpuset.cpus.effective can differ from the stack file.
        error, _started, _rows = self._refused(effective_for={"control-api": "16-31"})
        self.assertIn("cpuset.cpus.effective", error)

    def test_dependency_memory_mismatch_fails_the_attempt(self):
        # Fails when a dependency memory limit can differ from the stack file.
        error, _started, _rows = self._refused(memory_for={"postgres": 1})
        self.assertIn("postgres", error)
        self.assertIn("memory differs", error)

    def test_local_image_id_is_refused_before_docker_start(self):
        # Fails when a local image id that differs from images.json still reaches docker start.
        error, started, _rows = self._refused(bad_local_image=True)
        self.assertIn("differs from images.json", error)
        self.assertEqual(started, [])

    def test_repetition_records_the_expected_image_and_verified_names(self):
        # Fails when image_id, expected_image_id or verified omits the service or a dependency.
        code, record, started, rows = self._execute("lab-verify-ok")
        self.assertEqual(code, 0, record)
        self.assertEqual(record.get("verdict"), "passed")
        self.assertEqual(len(started), 2)
        self.assertEqual([argv[:2] for argv in started], [["docker", "start"], ["docker", "start"]])
        self.assertEqual([row["side"] for row in rows], ["go", "java"])
        for row, side in zip(rows, ("go", "java")):
            self.assertEqual(row["image_id"], f"sha256:control-api-{side}")
            self.assertEqual(row["expected_image_id"], row["image_id"])
            self.assertEqual(row["verified"], ["control-api", "migrate", "postgres", "redis"])


if __name__ == "__main__":
    unittest.main()
