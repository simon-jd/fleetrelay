"""Runner behaviour with a fake measurement and a fake loadgen process."""

import contextlib
import hashlib
import io
import json
import os
import resource
import shutil
import signal
import subprocess
import sys
import threading
import unittest
from pathlib import Path

SELFTEST = Path(__file__).resolve().parents[1]
LOADGEN = SELFTEST.parent
sys.path.insert(0, str(SELFTEST))

import evidence_check  # noqa: E402
import runner  # noqa: E402

WIDE = LOADGEN / "check" / "testdata" / "wide"
SYNTHETIC = LOADGEN / "check" / "testdata" / "synthetic"
COMPOSE = """
x-lab: &lab
  DATABASE_URL: postgres://fleetrelay:lab-only@postgres:5432/fleetrelay?sslmode=disable
  DEV_OPERATOR_TOKEN: lab-operator-only
services:
  postgres:
    environment:
      POSTGRES_USER: fleetrelay
      POSTGRES_PASSWORD: lab-only
      POSTGRES_DB: fleetrelay
  control-api:
    environment:
      HTTP_ADDR: :8080
  gateway-a:
    environment:
      HTTP_ADDR: :8081
      GRPC_ADDR: :9090
"""


class FakeAttempt:
    def __init__(self, out: Path):
        self.out = Path(out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.record = {"project": "frj-" + self.out.name}

    def save(self):
        (self.out / "run.json").write_text(json.dumps(self.record), encoding="utf-8")

    @contextlib.contextmanager
    def stage(self, name):
        yield


def _write_images(path: Path, *, drop=None) -> Path:
    rows = []
    for side in ("go", "java"):
        for service in ("control-api", "stream-gateway", "dispatcher", "device-sim"):
            if drop == (service, side):
                continue
            rows.append(
                {
                    "service": service,
                    "side": side,
                    "tag": f"fleetrelay-{service}-{side}",
                    "image_id": f"sha256:{service}-{side}",
                }
            )
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _outside_home(root: Path) -> str:
    """A home-directory value that is not under ``root``. Built so the source has no home path."""
    text = str(Path(root).resolve())
    head = "/" + "home" + "/"
    for name in ("someone", "person", "account", "outside"):
        if not text.startswith(head + name + "/"):
            return head + name + "/x"
    raise AssertionError("no home directory outside the root")


def _command_images(root: Path) -> bytes:
    """Eight image-builder records whose command paths sit under ``root``."""
    rows = []
    for service in ("control-api", "stream-gateway", "dispatcher", "device-sim"):
        for side in ("go", "java"):
            tag = f"fleetrelay-perf-{service}:{side}-6c455783be52"
            dockerfile = "go-service.Dockerfile" if side == "go" else "java-service.Dockerfile"
            rows.append(
                {
                    "service": service,
                    "side": side,
                    "tag": tag,
                    "image_id": f"sha256:{service}-{side}",
                    "built_from": {"kind": "fingerprint", "value": "6c455783be52"},
                    "git_sha": "489f533f",
                    "fingerprint": "6c455783be52",
                    "command": [
                        "docker",
                        "build",
                        "--progress=plain",
                        "-f",
                        str(Path(root) / "deploy" / "docker" / dockerfile),
                        "--build-arg",
                        f"SERVICE={service}",
                        "-t",
                        tag,
                        str(Path(root)),
                    ],
                    "log": f"build-{service}-{side}.log",
                }
            )
    return json.dumps(rows).encode()


def _checked_image_ids(rows, side: str) -> dict:
    index = {(row["service"], row["side"]): row["image_id"] for row in rows}
    sim = index[("device-sim", "go")]
    return {
        "control-api": index[("control-api", side)],
        "gateway-a": index[("stream-gateway", side)],
        "gateway-b": index[("stream-gateway", side)],
        "dispatcher": index[("dispatcher", side)],
        "device-1": sim,
        "device-2": sim,
        "device-3": sim,
        "device-4": sim,
    }


def _expected_images_ids(side: str) -> dict:
    return {
        f"fleetrelay-control-api-{side}": f"sha256:control-api-{side}",
        f"fleetrelay-stream-gateway-{side}": f"sha256:stream-gateway-{side}",
        f"fleetrelay-dispatcher-{side}": f"sha256:dispatcher-{side}",
        "fleetrelay-device-sim-go": "sha256:device-sim-go",
    }


def _records():
    def row(address, image):
        return {
            "address": address,
            "image_id": image,
            "container_id": "c-" + address,
            "name": address,
            "started_at": "2026-01-01T00:00:00Z",
        }

    return {
        "gateway-a": row("10.0.0.1", "sha256:gateway-a"),
        "gateway-b": row("10.0.0.2", "sha256:gateway-b"),
        "control-api": row("10.0.0.3", "sha256:control-api"),
        "postgres": row("10.0.0.4", "sha256:postgres"),
    }


def fixture_pin(available):
    """Use the lab pin where possible and reserve a negative-control CPU on small runners."""
    if set(runner.PIN_CPUS) <= available:
        return list(runner.PIN_CPUS)
    count = min(len(runner.PIN_CPUS), max(1, len(available) - 1))
    return sorted(available)[:count]


class FixturePinTest(unittest.TestCase):
    def test_fixtures_respect_sparse_and_small_cpu_sets(self):
        # Real benchmark plans are fixed. Only fake child processes adapt.
        self.assertEqual(runner.PIN_CPUS, list(range(20, 28)))
        self.assertEqual(fixture_pin(set(range(32))), list(range(20, 28)))
        self.assertEqual(fixture_pin({1, 7, 9, 16}), [1, 7, 9])
        self.assertEqual(fixture_pin({2, 4}), [2])
        self.assertEqual(fixture_pin({3}), [3])


class RunnerTest(unittest.TestCase):
    def setUp(self):
        # These tests launch a fake loadgen and real loopback scraper. Linux
        # rejects preexec_fn if the runner cannot access any of CPUs 20..27.
        if hasattr(os, "sched_getaffinity"):
            self.addCleanup(setattr, runner, "PIN_CPUS", runner.PIN_CPUS)
            runner.PIN_CPUS = fixture_pin(os.sched_getaffinity(0))
        self._spawn = runner.spawn_loadgen
        self._sample = runner.sample_established
        self._grace = runner.WALL_GRACE_S
        self._per_session = runner.WALL_PER_SESSION_S
        self._kill = runner.KILL_WAIT_S
        self._root = runner.repo_root
        self.tmp = Path(self.id().replace(".", "_"))
        # Keep scratch under the worktree build directory, which is gitignored.
        base = runner.repo_root() / "build" / "loadgen-selftest-unit" / "tests"
        self.tmp = base / self.id().split(".")[-1]
        if self.tmp.exists():
            shutil.rmtree(self.tmp)
        self.tmp.mkdir(parents=True)
        self.images = _write_images(self.tmp / "images.json")
        runner.sample_established = lambda _destination: 1
        self._events_argv = runner.service_events_argv
        self._inspect = runner.inspect_container
        self._drain = runner.SERVICE_EVENT_DRAIN_S
        # No docker in unit tests: the watch reads a scripted event stream and a scripted inspect.
        self.service_events = []
        runner.service_events_argv = lambda _project, _since: [
            sys.executable, "-c",
            "import sys, time\nfor line in sys.argv[1:]:\n    print(line, flush=True)\ntime.sleep(30)\n",
            *[json.dumps(event) for event in self.service_events],
        ]
        self.inspected = {}
        runner.inspect_container = lambda container_id: self.inspected.get(
            container_id, {"restart_count": 0, "oom_killed": False, "status": "running", "exit_code": 0})
        runner.SERVICE_EVENT_DRAIN_S = 0.2

    def tearDown(self):
        runner.service_events_argv = self._events_argv
        runner.inspect_container = self._inspect
        runner.SERVICE_EVENT_DRAIN_S = self._drain
        runner.spawn_loadgen = self._spawn
        runner.sample_established = self._sample
        runner.WALL_GRACE_S = self._grace
        runner.WALL_PER_SESSION_S = self._per_session
        runner.KILL_WAIT_S = self._kill
        runner.repo_root = self._root

    def test_help_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, "-I", str(SELFTEST / "run"), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("build", proc.stdout)
        self.assertIn("plan", proc.stdout)
        self.assertIn("open", proc.stdout)

    def test_label_prefix_refused(self):
        def measurement(*_args, **_kwargs):
            raise AssertionError("measurement was called")

        spec = runner.AttemptSpec(label="p4-4-go-open-100", side="go", mode="open", cell="go-open-100", sessions=1)
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement), 2)

    def test_override_kwargs_is_only_the_memory_limit(self):
        captured = {}

        def measurement(label, **kwargs):
            captured["label"] = label
            captured["kwargs"] = kwargs
            return 0

        spec = runner.AttemptSpec(
            label="p4-3-a-go-open-100",
            side="go",
            mode="open",
            cell="go-open-100",
            sessions=100,
            rate=20,
            warmup_seconds=10,
            steady_seconds=30,
            timeout_ms=10000,
            gateway_mem_limit_mib=512,
        )
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement, images=self.images), 0)
        self.assertEqual(captured["kwargs"]["override_kwargs"], {"gateway_mem_limit_mib": 512})
        self.assertEqual(captured["kwargs"]["kind"], "go-vs-java")
        self.assertEqual(captured["kwargs"]["device_side"], "go")
        self.assertEqual(captured["kwargs"]["parameters"]["cell"], "go-open-100")
        self.assertEqual(captured["kwargs"]["parameters"]["sessions"], 100)
        self.assertEqual(captured["kwargs"]["parameters"]["gateway_mem_limit_mib"], 512)
        self.assertEqual(captured["kwargs"]["side"], "go")

        bare = {}

        def measurement_bare(label, **kwargs):
            bare.update(kwargs)
            return 0

        spec.gateway_mem_limit_mib = None
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement_bare, images=self.images), 0)
        self.assertIsNone(bare["override_kwargs"])
        self.assertNotIn("gateway_mem_limit_mib", bare["parameters"])

    def test_plan_passes_each_cells_memory_override(self):
        seen = {}

        def measurement(label, **kwargs):
            seen[label] = kwargs.get("override_kwargs")
            return 0

        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.cmd_plan("java", "p4-3-a-", measurement=measurement, images=self.images), 0)
        plan = json.loads(runner.plan_file().read_text(encoding="utf-8"))
        for cell in plan["cells"]:
            label = "p4-3-a-" + cell["name"].replace("{side}", "java")
            limit = cell.get("gateway_mem_limit_mib")
            self.assertEqual(seen[label], None if limit is None else {"gateway_mem_limit_mib": limit}, label)
        self.assertEqual(seen["p4-3-a-java-open-5000"], {"gateway_mem_limit_mib": 2048})
        self.assertIsNone(seen["p4-3-a-java-open-100"])

    def test_plan_cell_option_runs_only_the_named_cells(self):
        seen = []

        def measurement(label, **_kwargs):
            seen.append(label)
            return 0

        with contextlib.redirect_stdout(io.StringIO()):
            code = runner.cmd_plan("java", "p4-3-b-", measurement=measurement, images=self.images,
                                   cells=["java-open-1000", "java-idle-1000"])
        self.assertEqual(code, 0)
        self.assertEqual(seen, ["p4-3-b-java-open-1000", "p4-3-b-java-idle-1000"])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.cmd_plan("java", "p4-3-b-", measurement=measurement, images=self.images,
                                             cells=["go-open-1000"]), 2)
        self.assertEqual(len(seen), 2)

    def test_plan_runs_every_cell_after_a_failure(self):
        seen = []

        def measurement(label, **_kwargs):
            seen.append(label)
            if label.endswith("go-open-1000"):
                return 4
            return 0

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = runner.cmd_plan("go", "p4-3-a-", measurement=measurement, images=self.images)
        text = buf.getvalue()
        self.assertNotEqual(code, 0)
        self.assertEqual(len(seen), 7)
        self.assertIn("p4-3-a-go-open-5000", seen)
        self.assertIn("p4-3-a-go-rest", seen)
        self.assertIn("p4-3-a-go-open-1000", text)
        self.assertIn("4", text)
        self.assertIn("failed", text)

    def test_open_duration_is_warmup_plus_steady(self):
        root = self._layout()
        spec = runner.AttemptSpec(
            label="p4-3-a-go-open-100",
            side="go",
            mode="open",
            cell="go-open-100",
            sessions=100,
            rate=20,
            warmup_seconds=10,
            steady_seconds=30,
            timeout_ms=10000,
        )
        record = json.loads((root / "build" / "loadgen-selftest" / "jar.json").read_text(encoding="utf-8"))
        addresses = {
            "gateways": "10.0.0.1:9090,10.0.0.2:9090",
            "control_api": "http://10.0.0.3:8080",
            "database_url": "jdbc:postgresql://10.0.0.4:5432/fleetrelay?user=fleetrelay&password=lab-only&sslmode=disable",
            "operator_token": "lab-operator-only",
            "grpc_port": "9090",
        }
        argv = runner.build_argv(spec, root / "out", root, record, addresses)
        self.assertEqual(argv[argv.index("--duration") + 1], "40")
        self.assertEqual(argv[argv.index("--warmup") + 1], "10")
        self.assertIn("--conn-csv-required", argv)
        self.assertNotIn("127.0.0.1", " ".join(argv))

    def test_argv_and_pin_are_recorded_and_the_sampler_stops(self):
        code, attempt = self._run_fake("ok", warmup=0, steady=0)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        argv = attempt.record["loadgen_argv"]
        self.assertEqual(argv[0], "java")
        self.assertIn("--enable-native-access=ALL-UNNAMED", argv)
        self.assertTrue(any(item.startswith("-Xlog:gc*:file=") for item in argv))
        self.assertIn("-XX:+UseZGC", argv)
        self.assertIn("dev.fleetrelay.loadgen.Loadgen", argv)
        classpath = argv[argv.index("-cp") + 1]
        self.assertTrue(classpath.startswith("java/loadgen/target/loadgen.jar:"))
        self.assertIn(":java/loadgen/target/dependency/*", classpath)
        self.assertNotIn("127.0.0.1", " ".join(argv))
        self.assertEqual(attempt.record["pin"]["sched_setaffinity"], runner.PIN_CPUS)
        self.assertEqual(attempt.record["pin"]["rlimit_nofile"], "soft=hard")
        self.assertEqual(attempt.record["addresses"]["gateways"], "10.0.0.1:9090,10.0.0.2:9090")
        self.assertTrue(attempt.record["addresses"]["database_url"].startswith("jdbc:postgresql://10.0.0.4:5432/"))
        self.assertIn("lab-only", attempt.record["addresses"]["database_url"])
        self.assertEqual(attempt.record["instrument_verdict"], "within")
        probe = json.loads((attempt.out / "loadgen" / "probe.json").read_text(encoding="utf-8"))
        self.assertEqual(probe["affinity"], runner.PIN_CPUS)
        self.assertEqual(probe["soft"], probe["hard"])
        conn = (attempt.out / "loadgen" / "conn.csv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(conn[0], "t_ns,gateway,count,end_ns")
        self.assertGreaterEqual(len(conn), 3)
        for row in conn[1:]:
            t_ns, _gateway, _count, end_ns = row.split(",")
            self.assertGreaterEqual(int(end_ns), int(t_ns))
        rounds = {}
        for row in conn[1:]:
            t_ns, _gateway, _count, end_ns = row.split(",")
            rounds.setdefault(t_ns, set()).add(end_ns)
        self.assertTrue(all(len(ends) == 1 for ends in rounds.values()))
        names = [thread.name for thread in threading.enumerate()]
        self.assertNotIn("frj-conn-sampler", names)
        self.assertIn("jar_sha256", attempt.record["jar"])
        self.assertTrue(attempt.record["checker_sha256"])
        self.assertTrue(attempt.record["plan_sha256"])

    def test_service_events_and_restarts_are_recorded_without_other_attributes(self):
        def event(seconds, action, **attributes):
            return {
                "Type": "container", "Action": action, "timeNano": seconds * 1_000_000_000,
                "Actor": {"ID": "c1", "Attributes": {
                    "com.docker.compose.service": "control-api",
                    "com.docker.compose.project.working_dir": "/somewhere/private/repo",
                    "image": "fleetrelay-control-api-java", **attributes}},
            }

        self.service_events = [
            event(3, "oom"), event(3, "kill", signal="9"), event(4, "die", exitCode="137"),
            event(5, "start"), {"Type": "container", "Action": "exec_start: sh", "timeNano": 6},
        ]
        self.inspected = {"c-10.0.0.3": {"restart_count": 1, "oom_killed": True, "status": "running", "exit_code": 0}}
        code, attempt = self._run_fake("ok", warmup=0, steady=0)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        lines = (attempt.out / "services" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["action"] for line in lines], ["kill", "oom", "die", "start"])
        self.assertEqual(json.loads(lines[2]), {"action": "die", "exit_code": 137, "service": "control-api",
                                                "time_ns": 4_000_000_000})
        self.assertNotIn("private", "\n".join(lines))
        state = json.loads((attempt.out / "services" / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(state), ["control-api", "gateway-a", "gateway-b", "postgres"])
        self.assertEqual(attempt.record["services_observed"], {
            "events": {"control-api": {"die": 1, "kill": 1, "oom": 1, "start": 1}},
            "restart_count": {"control-api": 1},
            "oom_killed": ["control-api"],
        })
        names = [thread.name for thread in threading.enumerate()]
        self.assertNotIn("frj-service-events", names)

    def test_service_events_argv_keeps_the_projects_lifecycle_events(self):
        # setUp replaces it with a scripted stream; this pins the docker invocation the real watch uses.
        self.assertEqual(self._events_argv("frj-p4-3-x", 1_700_000_000_000_000_123), [
            "docker", "events", "--format", "{{json .}}", "--since", "1700000000.000000123",
            "--filter", "type=container", "--filter", "label=com.docker.compose.project=frj-p4-3-x",
            "--filter", "event=oom", "--filter", "event=kill", "--filter", "event=die",
            "--filter", "event=start", "--filter", "event=restart",
        ])

    def test_a_service_watch_that_cannot_inspect_fails_the_attempt(self):
        runner.inspect_container = lambda _container_id: None
        code, attempt = self._run_fake("ok", warmup=0, steady=0)
        self.assertNotEqual(code, 0)
        self.assertIn("service watch: docker inspect failed", attempt.record.get("cause", ""))

    def test_a_run_that_ends_before_its_window_is_not_reached_and_names_its_failure(self):
        code, attempt = self._run_fake("setupfail", warmup=0, steady=0)
        self.assertNotEqual(code, 0)
        self.assertEqual(attempt.record["instrument_verdict"], "not_reached")
        cause = attempt.record.get("cause", "")
        self.assertTrue(cause.startswith("loadgen exit 1; loadgen failure: lease acquire failed: HTTP -1; "), cause)
        self.assertIn("the run ended before its measured window", cause)
        self.assertNotIn("receipt.hlog: missing", cause)
        check = json.loads((attempt.out / "loadgen" / "check.json").read_text(encoding="utf-8"))
        self.assertTrue(check["beyond_instrument"])

    def test_checker_problems_fail_the_attempt(self):
        code, attempt = self._run_fake("problems", warmup=0, steady=0)
        self.assertNotEqual(code, 0)
        self.assertIn("timeouts 0", attempt.record.get("cause", ""))
        self.assertEqual(attempt.record["instrument_verdict"], "within")

    def test_beyond_only_keeps_a_zero_exit(self):
        code, attempt = self._run_fake("beyond", warmup=0, steady=0)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        self.assertEqual(attempt.record["instrument_verdict"], "beyond")
        check = json.loads((attempt.out / "loadgen" / "check.json").read_text(encoding="utf-8"))
        self.assertEqual(check["problems"], [])
        self.assertTrue(check["beyond_instrument"])

    def test_timeout_kills_the_child(self):
        runner.WALL_GRACE_S = 0.4
        runner.WALL_PER_SESSION_S = 0
        runner.KILL_WAIT_S = 0.4
        code, attempt = self._run_fake("sleep", warmup=0, steady=0)
        self.assertNotEqual(code, 0)
        self.assertIn("wall-clock", attempt.record.get("cause", ""))
        # Nothing it left dates the window: neither not_reached nor within.
        self.assertEqual(attempt.record["instrument_verdict"], "unknown")
        self.assertIn("summary.json is missing, so whether the run reached its measured window is unknown",
                      attempt.record.get("cause", ""))
        self.assertNotIn("the run ended before its measured window", attempt.record.get("cause", ""))
        probe = json.loads((attempt.out / "loadgen" / "probe.json").read_text(encoding="utf-8"))
        with self.assertRaises(ProcessLookupError):
            os.kill(probe["pid"], 0)
        names = [thread.name for thread in threading.enumerate()]
        self.assertNotIn("frj-conn-sampler", names)

    def test_a_loadgen_killed_inside_its_window_is_beyond_the_instrument(self):
        runner.WALL_GRACE_S = 0.6
        runner.WALL_PER_SESSION_S = 0
        runner.KILL_WAIT_S = 0.4
        code, attempt = self._run_fake("hangsinwindow", warmup=0, steady=0)
        self.assertNotEqual(code, 0)
        self.assertEqual(attempt.record["instrument_verdict"], "beyond")
        cause = attempt.record.get("cause", "")
        self.assertTrue(cause.startswith("wall-clock limit exceeded"), cause)
        self.assertIn("summary.json is missing although lag.obs.hlog shows the run reached t0", cause)
        self.assertNotIn("the run ended before its measured window", cause)
        self.assertFalse((attempt.out / "loadgen" / "summary.json").exists())

    def test_wall_limit_grows_with_the_session_count(self):
        def spec(mode, **kw):
            return runner.AttemptSpec(label="p4-3-x", side="go", mode=mode, **kw)

        self.assertEqual(runner.wall_limit(spec("open", sessions=100, warmup_seconds=10, steady_seconds=30)), 40 + 120 + 10)
        self.assertEqual(runner.wall_limit(spec("open", sessions=5000, warmup_seconds=10, steady_seconds=30)), 40 + 120 + 500)
        self.assertEqual(runner.wall_limit(spec("idle", sessions=2500, duration_seconds=30)), 30 + 120 + 250)
        self.assertEqual(runner.wall_limit(spec("rest", clients=8, sessions=8, duration_seconds=30)), 30 + 120 + 0.8)

    def test_jar_sha_mismatch_refuses_to_start(self):
        root = self._layout()
        jar = root / "java" / "loadgen" / "target" / "loadgen.jar"
        jar.write_bytes(jar.read_bytes() + b"x")
        called = []

        def spawn(*_args, **_kwargs):
            called.append(True)
            raise AssertionError("spawned")

        runner.spawn_loadgen = spawn
        holder = {}

        def measurement(_label, *, measure, **_kwargs):
            attempt = FakeAttempt(root / "build" / "perf" / "p4-3-a-go-open-100")
            holder["attempt"] = attempt
            return measure(attempt, _records())

        spec = runner.AttemptSpec(
            label="p4-3-a-go-open-100",
            side="go",
            mode="open",
            cell="go-open-100",
            sessions=2,
            rate=1,
            warmup_seconds=0,
            steady_seconds=0,
            timeout_ms=10000,
        )
        code = runner.execute_attempt(spec, measurement=measurement, root=root, images=self.images)
        self.assertEqual(code, 1)
        self.assertEqual(called, [])
        self.assertIn("sha256", holder["attempt"].record.get("cause", ""))

    def test_publish_calls_lab_run_without_a_ledger_flag(self):
        root = self.tmp / "repo"
        perf = root / "build" / "perf"
        first = perf / "p4-3-a-go-open-100"
        second = perf / "p4-3-a-go-idle-100"
        first.mkdir(parents=True)
        second.mkdir(parents=True)
        current = "c" * 64
        (first / "run.json").write_text(json.dumps({"label": "p4-3-a-go-open-100", "verdict": "failed", "cause": "x", "fingerprint": current}), encoding="utf-8")
        (second / "run.json").write_text(json.dumps({"label": "p4-3-a-go-idle-100", "verdict": "failed", "cause": "y", "fingerprint": current}), encoding="utf-8")
        ledger = self.tmp / "ledger.jsonl"
        ledger.write_text(
            json.dumps({"label": "p4-3-a-go-idle-100", "out": str(second)}) + "\n"
            + json.dumps({"label": "other-go-open-100", "out": str(second)}) + "\n",
            encoding="utf-8",
        )
        calls = []

        def fake_run(argv, **_kwargs):
            calls.append(list(argv))
            source = Path(argv[argv.index("--from") + 1])
            target = Path(argv[argv.index("--to") + 1])
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy(source / "run.json", target / "run.json")
            return subprocess.CompletedProcess(argv, 0)

        dest = self.tmp / "evidence"
        code = runner.publish_prefix(
            "p4-3-a-", dest, root, ledger_path=ledger, run=fake_run, images=self.images, current_fingerprint=current
        )
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 2)
        for argv in calls:
            self.assertIn("publish", argv)
            self.assertNotIn("--ledger", argv)
            self.assertIn(str(root / "java" / "scripts" / "lab-run"), argv)
        self.assertTrue((dest / "check.py").is_file())
        self.assertTrue((dest / "checker.py").is_file())
        self.assertTrue((dest / "plan.json").is_file())
        self.assertTrue((dest / "README.md").is_file())
        self.assertTrue((dest / "runs" / "p4-3-a-go-open-100" / "run.json").is_file())
        self.assertTrue((dest / "runs" / "p4-3-a-go-idle-100" / "run.json").is_file())
        self.assertEqual((dest / "images.json").read_bytes(), self.images.read_bytes())

    def test_publish_puts_attempts_on_other_code_under_superseded(self):
        root = self.tmp / "repo"
        perf = root / "build" / "perf"
        current, earlier = "c" * 64, "e" * 64
        rows = [
            ("p4-3-d-go-open-100", earlier),
            ("p4-3-d-go-idle-100", None),
            ("p4-3-r-go-open-100", current),
        ]
        for label, fingerprint in rows:
            (perf / label).mkdir(parents=True)
            record = {"label": label, "verdict": "failed", "cause": "x"}
            if fingerprint is not None:
                record["fingerprint"] = fingerprint
            (perf / label / "run.json").write_text(json.dumps(record), encoding="utf-8")
        dest = self.tmp / "evidence"
        stale = dest / "runs" / "p4-3-d-go-open-100"
        stale.mkdir(parents=True)
        (stale / "run.json").write_text("{}", encoding="utf-8")

        def fake_run(argv, **_kwargs):
            source = Path(argv[argv.index("--from") + 1])
            target = Path(argv[argv.index("--to") + 1])
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy(source / "run.json", target / "run.json")
            return subprocess.CompletedProcess(argv, 0)

        code = runner.publish_prefix(
            "p4-3-", dest, root, ledger_path=None, run=fake_run, images=self.images, current_fingerprint=current
        )
        self.assertEqual(code, 0)
        self.assertTrue((dest / "runs" / "p4-3-r-go-open-100" / "run.json").is_file())
        self.assertTrue((dest / "superseded" / "p4-3-d-go-open-100" / "run.json").is_file())
        self.assertTrue((dest / "superseded" / "p4-3-d-go-idle-100" / "run.json").is_file())
        self.assertFalse(stale.exists())
        self.assertFalse((dest / "runs" / "p4-3-d-go-idle-100").exists())
        self.assertFalse((dest / "superseded" / "p4-3-r-go-open-100").exists())

    def test_runner_has_no_perfkit_root_override(self):
        text = (SELFTEST / "runner.py").read_text(encoding="utf-8")
        self.assertNotIn("FRJ_PERFKIT_ROOT", text)
        kit = runner.load_perfkit()
        self.assertIsNotNone(kit)
        self.assertEqual(Path(kit.__file__).resolve(), runner.repo_root() / "java" / "perf" / "perfkit.py")

    def test_images_flag_is_required(self):
        commands = [
            ["open", "--side", "go", "--label", "p4-3-a-go-open-100", "--sessions", "1", "--rate", "1", "--warmup", "0", "--steady", "0"],
            ["idle", "--side", "go", "--label", "p4-3-a-go-idle-100", "--sessions", "1", "--duration", "1"],
            ["rest", "--side", "go", "--label", "p4-3-a-go-rest", "--clients", "1", "--duration", "1"],
            ["plan", "--side", "go", "--label-prefix", "p4-3-a-"],
        ]
        for argv in commands:
            help_proc = self._cli([argv[0], "--help"])
            self.assertEqual(help_proc.returncode, 0, help_proc.stderr)
            self.assertIn("--images", help_proc.stdout)
            proc = self._cli(argv)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("--images", proc.stderr)

    def test_unreadable_images_exits_before_measurement(self):
        called = []

        def measurement(*_args, **_kwargs):
            called.append(True)
            raise AssertionError("measurement was called")

        missing = self.tmp / "missing.json"
        spec = runner.AttemptSpec(label="p4-3-a-go-open-100", side="go", mode="open", sessions=1, rate=1, warmup_seconds=0, steady_seconds=0)
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement, images=missing), 2)
        broken = self.tmp / "broken.json"
        broken.write_text("{", encoding="utf-8")
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement, images=broken), 2)
        field = self.tmp / "field.json"
        field.write_text(json.dumps([{"service": "control-api", "side": "go", "tag": "t"}]), encoding="utf-8")
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement, images=field), 2)
        proc = self._cli(
            ["open", "--side", "go", "--label", "p4-3-a-go-open-100", "--sessions", "1", "--rate", "1", "--warmup", "0", "--steady", "0", "--images", str(missing)]
        )
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(called, [])

    def test_missing_java_dispatcher_exits_before_measurement(self):
        called = []

        def measurement(*_args, **_kwargs):
            called.append(True)
            return 0

        path = _write_images(self.tmp / "no-java-dispatcher.json", drop=("dispatcher", "java"))
        java = runner.AttemptSpec(
            label="p4-3-a-java-open-100",
            side="java",
            mode="open",
            sessions=1,
            rate=1,
            warmup_seconds=0,
            steady_seconds=0,
        )
        self.assertEqual(runner.execute_attempt(java, measurement=measurement, images=path), 2)
        go = runner.AttemptSpec(
            label="p4-3-a-go-open-100",
            side="go",
            mode="open",
            sessions=1,
            rate=1,
            warmup_seconds=0,
            steady_seconds=0,
        )
        self.assertEqual(runner.execute_attempt(go, measurement=measurement, images=path), 0)
        self.assertEqual(called, [True])
        called.clear()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = runner.cmd_plan("java", "p4-3-a-", measurement=measurement, images=path)
        self.assertEqual(code, 2)
        self.assertEqual(called, [])
        no_go_sim = _write_images(self.tmp / "no-go-sim.json", drop=("device-sim", "go"))
        self.assertEqual(runner.execute_attempt(java, measurement=measurement, images=no_go_sim), 2)
        self.assertEqual(called, [])

    def test_measurement_receives_images_root_and_go_simulators(self):
        here = os.getcwd()
        os.chdir(self.tmp)
        try:
            for side in ("go", "java"):
                captured = {}

                def measurement(label, **kwargs):
                    captured["label"] = label
                    captured["kwargs"] = kwargs
                    return 0

                spec = runner.AttemptSpec(
                    label=f"p4-3-a-{side}-open-100",
                    side=side,
                    mode="open",
                    sessions=1,
                    rate=1,
                    warmup_seconds=0,
                    steady_seconds=0,
                )
                code = runner.execute_attempt(spec, measurement=measurement, images="images.json")
                self.assertEqual(code, 0)
                self.assertEqual(captured["kwargs"]["images"], str(self.images.resolve()))
                self.assertTrue(Path(captured["kwargs"]["images"]).is_absolute())
                self.assertEqual(captured["kwargs"]["root"], runner.repo_root())
                self.assertEqual(captured["kwargs"]["device_side"], "go")
                self.assertEqual(captured["kwargs"]["side"], side)
        finally:
            os.chdir(here)
        explicit = {}

        def measurement_root(label, **kwargs):
            explicit.update(kwargs)
            return 0

        spec = runner.AttemptSpec(label="p4-3-a-go-open-100", side="go", mode="open", sessions=1, rate=1, warmup_seconds=0, steady_seconds=0)
        code = runner.execute_attempt(spec, measurement=measurement_root, root=self.tmp, images=self.images)
        self.assertEqual(code, 0)
        self.assertEqual(explicit["root"], self.tmp)
        self.assertEqual(explicit["images"], str(self.images.resolve()))
        self.assertEqual(explicit["device_side"], "go")

    def test_attempt_records_images_sha_and_ids(self):
        raw = self.images.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        for side in ("go", "java"):
            code, attempt = self._run_fake("ok", warmup=0, steady=0, side=side)
            self.assertEqual(code, 0, attempt.record.get("cause"))
            self.assertEqual(attempt.record["images_sha256"], digest)
            self.assertEqual(attempt.record["images_ids"], _expected_images_ids(side))
            self.assertEqual(attempt.record["device_side"], "go")
            self.assertNotIn("fleetrelay-device-sim-java", attempt.record["images_ids"])

    def test_publish_refuses_an_absolute_path(self):
        path = self.tmp / "absolute.json"
        rows = json.loads(self.images.read_text(encoding="utf-8"))
        rows[0]["tag"] = "/opt/fleetrelay/control-api"
        path.write_text(json.dumps(rows), encoding="utf-8")
        calls = []

        def fake_run(argv, **_kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0)

        dest = self.tmp / "absolute-evidence"
        code = runner.publish_prefix("p4-3-a-", dest, self.tmp, run=fake_run, images=path)
        self.assertEqual(code, 2)
        self.assertEqual(calls, [])
        self.assertFalse((dest / "images.json").exists())

    def test_publishable_images_rewrites_repo_root(self):
        root = self.tmp
        home = _outside_home(root)
        doc = json.loads(_command_images(root))
        doc[0]["mirror"] = home
        doc[0]["other"] = "/opt/x"
        raw = json.dumps(doc).encode()
        out = runner.publishable_images(raw, root)
        self.assertIn(b"<repo>/deploy/docker/", out)
        self.assertNotIn(str(root).encode(), out)
        self.assertNotIn(str(root.resolve()).encode(), out)
        self.assertNotIn(home.encode(), out)
        parsed = json.loads(out)
        self.assertEqual(len(parsed), 8)
        self.assertEqual(parsed[0]["mirror"], "~/x")
        self.assertEqual(parsed[0]["other"], "/opt/x")
        for row in parsed:
            self.assertEqual(row["command"][-1], "<repo>")
            self.assertIn("<repo>/deploy/docker/", row["command"][4])

    def test_attempt_images_sha_is_of_published_form(self):
        root = self._layout()
        raw = _command_images(root)
        path = self.tmp / "built-images.json"
        path.write_bytes(raw)
        code, attempt = self._run_fake("ok", warmup=0, steady=0, images=path)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        published = runner.publishable_images(raw, root)
        self.assertNotEqual(hashlib.sha256(raw).hexdigest(), hashlib.sha256(published).hexdigest())
        self.assertEqual(attempt.record["images_sha256"], hashlib.sha256(published).hexdigest())
        self.assertEqual(attempt.record["images_ids"], runner.images_ids_for(json.loads(raw), "go"))
        self.assertEqual((attempt.out / "images.json").read_bytes(), published)

    def test_publish_rewrites_repo_paths_in_images(self):
        root = self._layout()
        raw = _command_images(root)
        path = self.tmp / "built-images.json"
        path.write_bytes(raw)
        code, attempt = self._run_fake("ok", warmup=0, steady=0, images=path)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        saved = json.loads((attempt.out / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["images_sha256"], attempt.record["images_sha256"])
        saved["image_ids"] = _checked_image_ids(json.loads(raw), "go")
        (attempt.out / "run.json").write_text(json.dumps(saved), encoding="utf-8")

        def fake_run(argv, **_kwargs):
            source = Path(argv[argv.index("--from") + 1])
            target = Path(argv[argv.index("--to") + 1])
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy(source / "run.json", target / "run.json")
            return subprocess.CompletedProcess(argv, 0)

        dest = self.tmp / "evidence"
        # The fingerprint is given, so the test does not need the sources in a git checkout.
        code = runner.publish_prefix("p4-3-a-", dest, root, run=fake_run, images=path, current_fingerprint="f" * 64)
        self.assertEqual(code, 0)
        published = runner.publishable_images(raw, root)
        self.assertEqual((dest / "images.json").read_bytes(), published)
        self.assertFalse(evidence_check.absolute_path_value(json.loads(published)))
        self.assertEqual(path.read_bytes(), raw)
        problems, _model = evidence_check.inspect(dest)
        images_problems = [item for item in problems if "images" in item]
        self.assertEqual(images_problems, [], problems)

    def _layout(self) -> Path:
        root = self.tmp / "root"
        target = root / "java" / "loadgen" / "target"
        (target / "dependency").mkdir(parents=True, exist_ok=True)
        jar = target / "loadgen.jar"
        jar.write_bytes(b"loadgen-jar")
        digest = runner.sha256_file(jar)
        record = {
            "jar": "java/loadgen/target/loadgen.jar",
            "jar_sha256": digest,
            "dependencies": [],
            "jdk": "openjdk",
            "fingerprint": "fingerprint",
        }
        jar_path = root / "build" / "loadgen-selftest" / "jar.json"
        jar_path.parent.mkdir(parents=True, exist_ok=True)
        jar_path.write_text(json.dumps(record), encoding="utf-8")
        compose = root / "tests" / "docker"
        compose.mkdir(parents=True, exist_ok=True)
        (compose / "compose.yml").write_text(COMPOSE, encoding="utf-8")
        return root

    def _cli(self, argv):
        return subprocess.run(
            [sys.executable, "-I", str(SELFTEST / "run"), *argv],
            capture_output=True,
            text=True,
        )

    def _run_fake(self, mode: str, *, warmup: float, steady: float, side: str = "go", images=None):
        root = self._layout()
        bindir = self.tmp / "bin"
        bindir.mkdir(exist_ok=True)
        script = bindir / "java"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, resource, shutil, signal, sys, time\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            "out = Path(args[args.index('--output') + 1])\n"
            "out.mkdir(parents=True, exist_ok=True)\n"
            "soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)\n"
            "(out / 'probe.json').write_text(json.dumps({\n"
            "    'affinity': sorted(os.sched_getaffinity(0)),\n"
            "    'soft': soft, 'hard': hard, 'pid': os.getpid(),\n"
            "}))\n"
            "mode = os.environ.get('FRJ_FAKE_LOADGEN_MODE', 'ok')\n"
            "if mode == 'sleep':\n"
            "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "    time.sleep(60)\n"
            "    sys.exit(0)\n"
            "fixture = Path(os.environ['FRJ_FAKE_LOADGEN_FIXTURE'])\n"
            "if mode == 'hangsinwindow':\n"
            "    # Opened at t0 like the loadgen's observation logs; seal() never runs, so no summary.json.\n"
            "    shutil.copy(fixture / 'lag.hlog', out / 'lag.obs.hlog')\n"
            "    shutil.copy(fixture / 'receipt.hlog', out / 'receipt.obs.hlog')\n"
            "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "    time.sleep(60)\n"
            "    sys.exit(0)\n"
            "for name in fixture.iterdir():\n"
            "    if name.is_file():\n"
            "        shutil.copy(name, out / name.name)\n"
            "if mode == 'problems':\n"
            "    summary = json.loads((out / 'summary.json').read_text())\n"
            "    summary['counts']['timeouts'] = 0\n"
            "    (out / 'summary.json').write_text(json.dumps(summary))\n"
            "elif mode == 'setupfail':\n"
            "    summary = json.loads((out / 'summary.json').read_text())\n"
            "    summary['measured_window'] = False\n"
            "    summary['failure'] = 'lease acquire failed: HTTP -1'\n"
            "    summary['exit_code'] = 1\n"
            "    (out / 'summary.json').write_text(json.dumps(summary))\n"
            "    for name in ('receipt.hlog', 'ack.hlog', 'lag.hlog'):\n"
            "        (out / name).unlink()\n"
            "    sys.exit(1)\n"
            "elif mode == 'beyond':\n"
            "    (out / 'gc.log').write_text('[0.050s][info][gc] GC(0) Pause Young (Normal) 51ms\\n')\n"
            "sys.exit(0)\n",
            encoding="utf-8",
        )
        script.chmod(0o755)
        runner.repo_root = lambda: root
        old_path = os.environ.get("PATH", "")
        os.environ["PATH"] = str(bindir) + os.pathsep + old_path
        os.environ["FRJ_FAKE_LOADGEN_MODE"] = mode
        os.environ["FRJ_FAKE_LOADGEN_FIXTURE"] = str(SYNTHETIC)
        holder = {}

        def measurement(_label, *, measure, **_kwargs):
            attempt = FakeAttempt(root / "build" / "perf" / "p4-3-a-go-open-100")
            holder["attempt"] = attempt
            try:
                return measure(attempt, _records())
            finally:
                os.environ["PATH"] = old_path

        spec = runner.AttemptSpec(
            label=f"p4-3-a-{side}-open-100",
            side=side,
            mode="open",
            cell=f"{side}-open-100",
            sessions=2,
            rate=1,
            warmup_seconds=warmup,
            steady_seconds=steady,
            timeout_ms=10000,
        )
        try:
            chosen = self.images if images is None else images
            code = runner.execute_attempt(spec, measurement=measurement, root=root, images=chosen)
        finally:
            os.environ["PATH"] = old_path
            os.environ.pop("FRJ_FAKE_LOADGEN_MODE", None)
            os.environ.pop("FRJ_FAKE_LOADGEN_FIXTURE", None)
        return code, holder["attempt"]


if __name__ == "__main__":
    unittest.main()
