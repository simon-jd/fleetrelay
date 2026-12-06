"""measure callback, up() start and ready times, and pair images."""
import hashlib
import json
import pathlib
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

import scriptload

perfkit = scriptload.perfkit


def _config_text():
    services = {}
    for name in perfkit.STACK_SERVICES:
        services[name] = {
            "cpuset": perfkit.PLANS["lab"][name],
            "cpus": 1,
            "mem_limit": 268435456,
            "pids_limit": 128,
        }
    return json.dumps({"services": services})


def _lab_images():
    rows = []
    for service in ("control-api", "dispatcher", "stream-gateway", "device-sim"):
        for side in ("go", "java"):
            rows.append({
                "service": service,
                "side": side,
                "tag": f"lab-{service}-{side}",
                "image_id": f"sha256:{service}-{side}",
            })
    return rows


def _image_ids_for(rows, side, device_side):
    index = {(rec["service"], rec["side"]): rec["image_id"] for rec in rows}
    ids = {}
    for service in perfkit.STACK_SERVICES:
        key = perfkit.SERVICE_IMAGE.get(service)
        if not key:
            ids[service] = f"sha256:{service}"
            continue
        which = device_side if service in perfkit.DEVICE_SERVICES else side
        ids[service] = index[(key, which)]
    return ids


def _service_info(service, index, project, image_id=None):
    pid = 0 if service == "migrate" else 5000 + index
    cpuset = perfkit.PLANS["lab"][service]
    return {
        "Id": f"c-{service}",
        "Image": image_id or f"sha256:{index:064x}",
        "Name": f"/{project}-{service}-1",
        "State": {"Pid": pid, "ExitCode": 0, "StartedAt": f"stamp-{service}"},
        "HostConfig": {
            "CpusetCpus": cpuset,
            "NanoCpus": 1_000_000_000,
            "Memory": 268435456,
            "PidsLimit": 128,
        },
        "NetworkSettings": {"Networks": {f"{project}_default": {"IPAddress": f"10.9.0.{index + 1}"}}},
        "_pid": pid,
        "_cpuset": cpuset,
    }


def _infos(project, image_ids=None):
    image_ids = image_ids or {}
    return {service: _service_info(service, index, project, image_ids.get(service))
            for index, service in enumerate(perfkit.STACK_SERVICES)}


def _save_host_state(events):
    def save(_root, label, path):
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"label: {label}\nutc: t\ngit_sha: abc\nmachine: test\n")
        events.append("host-state " + path.name)
        return 0
    return save


def _cgroup_files(infos):
    files = {}
    for info in infos.values():
        pid = info["_pid"]
        if not pid:
            continue
        relative = f"/measured/{pid}"
        base = "/sys/fs/cgroup" + relative
        files[f"/proc/{pid}/cgroup"] = f"0::{relative}\n"
        files[base + "/cpuset.cpus.effective"] = info["_cpuset"] + "\n"
        files[base + "/cpu.max"] = perfkit.expected_cpu_max(1_000_000_000) + "\n"
        files[base + "/memory.max"] = "268435456\n"
    return files


class _Proc:
    def __init__(self):
        self.pid = 41
        self.returncode = None
        self.signals = []

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)
        self.returncode = 0

    def wait(self, timeout=None):
        return 0

    def kill(self):
        self.signals.append(signal.SIGKILL)
        self.returncode = -9


class _Swap:
    def __init__(self):
        self._saved = []

    def set(self, obj, name, value):
        self._saved.append((obj, name, getattr(obj, name)))
        setattr(obj, name, value)

    def restore(self):
        while self._saved:
            obj, name, old = self._saved.pop()
            setattr(obj, name, old)


def _git_root():
    root = pathlib.Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@invalid"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "--allow-empty", "-q", "-m", "init"], check=True)
    return root


def _compose(events, payload):
    def run(argv, env):
        if "config" in argv:
            return 0, payload, ""
        if "down" in argv:
            events.append("down")
            return 0, "", ""
        if "up" in argv:
            events.append("up")
            return 0, "", ""
        raise AssertionError(list(argv))
    return run


class UpTimesTest(unittest.TestCase):
    def test_started_at_and_ready_times_follow_each_wait(self):
        # Fails when started_at is dropped or rewritten, when a ready pair is taken before that
        # service's wait_readyz returns, or when the services are visited in READYZ dict order.
        label = "lab-clock"
        project = perfkit.labkit.project_name(label)
        infos = _infos(project)
        calls = []
        mono = {"n": 0}
        wall = {"n": 0}

        def clock():
            mono["n"] += 1
            calls.append(("mono", mono["n"]))
            return mono["n"] * 10

        def wall_ns():
            wall["n"] += 1
            calls.append(("wall", wall["n"]))
            return 8_000_000_000 + wall["n"]

        real_wait = perfkit.wait_readyz

        def wait_readyz(address, port, get=None, timeout_s=180, interval_s=0.2,
                        sleep=time.sleep, clock=time.monotonic):
            calls.append(("wait", address, port))
            try:
                return real_wait(address, port, get, timeout_s, interval_s, sleep, clock)
            finally:
                calls.append(("returned", address, port))

        swap = _Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        swap.set(perfkit, "wait_readyz", wait_readyz)
        try:
            records = perfkit.up(
                "go", label, root=pathlib.Path("/x/checkout"),
                images=_lab_images(),
                run_compose=_compose([], _config_text()),
                inspect_project=lambda _project: infos,
                http_get=lambda _url: 200,
                clock=clock, wall_ns=wall_ns,
            )
        finally:
            swap.restore()

        ready = [service for service in perfkit.STACK_SERVICES if service in perfkit.READYZ]
        self.assertEqual(ready, ["control-api", "dispatcher", "gateway-a", "gateway-b"])
        expected = []
        for index, service in enumerate(ready, start=1):
            address = infos[service]["NetworkSettings"]["Networks"][f"{project}_default"]["IPAddress"]
            port = perfkit.READYZ[service]
            expected.append(("wait", address, port))
            expected.append(("returned", address, port))
            expected.append(("mono", index))
            expected.append(("wall", index))
            self.assertEqual(records[service]["ready_monotonic"], index * 10)
            self.assertEqual(records[service]["ready_wall_ns"], 8_000_000_000 + index)
        self.assertEqual(calls, expected)
        for service in perfkit.STACK_SERVICES:
            self.assertEqual(records[service]["started_at"], f"stamp-{service}")
            if service not in perfkit.READYZ:
                self.assertNotIn("ready_monotonic", records[service])
                self.assertNotIn("ready_wall_ns", records[service])


class MeasureTest(unittest.TestCase):
    def setUp(self):
        self.root = _git_root()
        self.addCleanup(lambda: shutil.rmtree(self.root))
        self.ledger = self.root / "ledger.jsonl"
        self.lock = self.root / "lab.lock"

    def _run(self, label, measure, *, side="go", images=None, get_affinity=None, extra=None):
        events = []
        rows = images if images is not None else _lab_images()
        project = perfkit.labkit.project_name(label)
        infos = _infos(project, _image_ids_for(rows, side, "go"))
        files = _cgroup_files(infos)
        by_id = {info["Id"]: info for info in infos.values()}
        by_tag = {rec["tag"]: rec["image_id"] for rec in rows}
        real_start = perfkit.start_samplers
        real_stop = perfkit.stop_samplers

        def popen(_cmd, **_kwargs):
            return _Proc()

        def start_samplers(attempt, containers, out_dir, **kwargs):
            kwargs["popen"] = popen
            result = real_start(attempt, containers, out_dir, **kwargs)
            events.append("samplers started")
            return result

        def stop_samplers(attempt, timeout=10):
            real_stop(attempt, timeout)
            events.append("samplers stopped")

        def read_text(path):
            if path not in files:
                raise AssertionError(path)
            return files[path]

        def wrapped(current, records):
            events.append("measure")
            return measure(current, records)

        swap = _Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        swap.set(perfkit.labkit, "residual_problems", lambda _project: [])
        swap.set(perfkit, "inspect_project_containers", lambda _project, capture=None: infos)
        swap.set(perfkit, "docker_inspect_container", lambda container_id, capture=None: by_id[container_id])
        swap.set(perfkit, "read_host_text", read_text)
        swap.set(perfkit, "http_status", lambda url, timeout=2: 200)
        swap.set(perfkit, "start_samplers", start_samplers)
        swap.set(perfkit, "stop_samplers", stop_samplers)
        try:
            code = perfkit.run_measurement(
                label, side=side, root=self.root, ledger=self.ledger, lock=self.lock, env={},
                images=rows, inspect_image=lambda tag: by_tag[tag],
                run_compose=_compose(events, _config_text()), measure=wrapped,
                set_affinity=lambda _pid, cpus: events.append(("pin", set(cpus))),
                get_affinity=get_affinity or (lambda _pid: set(perfkit.RUNNER_CPUS)),
                save_host_state=_save_host_state(events),
                **(extra or {}),
            )
        finally:
            swap.restore()
        record = json.loads((self.root / "build" / "perf" / label / "run.json").read_text())
        return code, events, record

    def test_existing_project_survives_and_partial_creation_is_cleaned_up(self):
        from unittest.mock import patch
        for existing in (True, False):
            resources = {"containers": ["sentinel-id"], "volumes": ["sentinel-volume"]} if existing else {}
            actions = []
            label = "lab-existing" if existing else "lab-partial"
            def compose(argv, _env):
                if "config" in argv:
                    return 0, _config_text(), ""
                if "up" in argv:
                    actions.append("up")
                    resources["containers"] = ["partially-created"]
                    return 2, "", ""
                if "down" in argv:
                    actions.append("down")
                    resources.clear()
                    return 0, "", ""
                self.fail(argv)

            rows = _lab_images()
            ids = {row["tag"]: row["image_id"] for row in rows}
            with patch.object(perfkit.labkit, "project_resources", return_value=resources):
                code = perfkit.run_measurement(
                    label, side="go", root=self.root, ledger=self.ledger, lock=self.lock,
                    images=rows, inspect_image=ids.__getitem__, run_compose=compose,
                    save_host_state=_save_host_state([]), set_affinity=lambda *_: None,
                    get_affinity=lambda _: set(perfkit.RUNNER_CPUS))
            self.assertEqual(code, 2)
            if existing:
                self.assertEqual(actions, [])
                self.assertEqual(resources, {"containers": ["sentinel-id"], "volumes": ["sentinel-volume"]})
            else:
                self.assertEqual(actions, ["up", "down"])
                self.assertEqual(resources, {})

    def test_runner_reads_the_gateway_image_environment(self):
        from unittest.mock import patch
        flags = (pathlib.Path(scriptload.TESTS) / "data/jdk25/image.txt").read_text()
        base = "-Xss512k -Djava.io.tmpdir=/tmp"
        inspected = []

        def capture(argv, **kwargs):
            inspected.append(argv)
            return 0, json.dumps(["JAVA_TOOL_OPTIONS=" + base]), ""

        opts = "-Dfrj.sample=A"
        with patch.object(perfkit.labkit, "capture", side_effect=capture):
            code, events, record = self._run("m-jto", lambda *_: 0, side="java", extra={
                "kind": "java-only", "override_kwargs": {"java_opts_append": {"gateway-b": opts}},
                "print_flags": lambda *_: flags,
            })
        self.assertEqual(code, 0, record.get("failure"))
        self.assertIn("measure", events)
        self.assertIn(["docker", "image", "inspect", "--format", "{{json .Config.Env}}",
                       "lab-stream-gateway-java"], inspected)
        self.assertEqual(record["java_tool_options"]["gateway-b"]["generated"], base + " " + opts)

    def test_measure_runs_after_samplers_and_before_cleanup(self):
        # Fails when measure runs before the samplers start or after they stop.
        seen = {}

        def measure(current, records):
            seen["procs"] = len(current.sampler_procs)
            seen["services"] = sorted(records)
            return 0

        code, events, record = self._run("m-order", measure)
        self.assertEqual(events[0], ("pin", set(perfkit.RUNNER_CPUS)))
        self.assertLess(events.index(("pin", set(perfkit.RUNNER_CPUS))), events.index("up"))
        self.assertEqual(events, [
            ("pin", set(perfkit.RUNNER_CPUS)),
            "host-state host-state-before.txt",
            "up", "samplers started", "measure", "samplers stopped", "down",
            "host-state host-state-after.txt",
        ])
        self.assertEqual(record["runner_cpus"], [28, 29, 30, 31])
        self.assertEqual(seen["procs"], 3)
        self.assertEqual(seen["services"], sorted(perfkit.STACK_SERVICES))
        self.assertEqual(code, 0)
        self.assertEqual(record["verdict"], "passed")
        self.assertEqual(record["exit_code"], 0)

    def test_measure_return_none_is_zero_and_three_is_three(self):
        # Fails when a return value of None is not exit 0, or when a return value of 3 is not exit 3.

        def nothing(_current, _records):
            return None

        code, events, record = self._run("m-none", nothing)
        self.assertEqual(events, [
            ("pin", set(perfkit.RUNNER_CPUS)),
            "host-state host-state-before.txt",
            "up", "samplers started", "measure", "samplers stopped", "down",
            "host-state host-state-after.txt",
        ])
        self.assertEqual(code, 0)
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["verdict"], "passed")

        def three(_current, _records):
            return 3

        code, _events, record = self._run("m-three", three)
        self.assertEqual(code, 3)
        self.assertEqual(record["exit_code"], 3)
        self.assertNotEqual(record["verdict"], "passed")

    def test_measure_exception_still_stops_samplers_and_the_stack(self):
        # Fails when an exception from measure skips the sampler stop or down, or is counted as passed.

        def broken(_current, _records):
            raise RuntimeError("boom")

        code, events, record = self._run("m-raise", broken)
        self.assertEqual(events, [
            ("pin", set(perfkit.RUNNER_CPUS)),
            "host-state host-state-before.txt",
            "up", "samplers started", "measure", "samplers stopped", "down",
            "host-state host-state-after.txt",
        ])
        self.assertNotEqual(code, 0)
        self.assertNotEqual(record["verdict"], "passed")
        self.assertIn("boom", record["failure"]["error"])


def _write_prereg(path):
    body = {
        "fingerprint": "f" * 64,
        "image_ids": {"control-api": "sha256:1"},
        "cpusets": {"control-api": "0-1"},
        "limits": {"control-api": {"memory": 268435456, "nano_cpus": 1000000000}},
        "overrides": {"cpuset_plan": "lab", "control_api_cpus": 1},
        "parameters": {"pairs": 2, "first": "A"},
        "kind": "go-vs-java",
    }
    path.write_text(json.dumps(body))
    return body["overrides"]


class PairHooksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "prereg.json"
        self.overrides = _write_prereg(self.path)
        payload = json.dumps([
            {"service": "control-api", "side": "go", "tag": "control-api", "image_id": "sha256:1"},
        ])
        self.images_a = pathlib.Path(self.tmp.name) / "images-a.json"
        self.images_b = pathlib.Path(self.tmp.name) / "images-b.json"
        self.images_a.write_text(payload)
        self.images_b.write_text(payload)

    def _variants(self):
        return {
            "A": {"image_set": "go", "images": str(self.images_a), "overrides": self.overrides},
            "B": {"image_set": "java", "images": str(self.images_b), "overrides": self.overrides},
        }

    def test_run_pairs_hands_measure_to_every_runner_call(self):
        # Fails when measure is omitted from a runner call.

        def measure(_current, _records):
            return 0

        seen = []

        def runner(_label, **kwargs):
            seen.append(kwargs.get("measure"))
            return 0

        perfkit.run_pairs(
            self.path, self._variants(), 2, "A", label_prefix="p4-1-",
            run_measurement=runner, measure=measure,
        )
        self.assertEqual(seen, [measure, measure, measure, measure])

    def test_default_runner_passes_each_variants_images_and_measure(self):
        # Fails when a pair attempt drops the variant's images.json or drops measure.
        def measure(_current, _records):
            return 0

        seen = []

        def fake(_label, **kwargs):
            seen.append((kwargs.get("variant"), kwargs.get("side"), kwargs.get("images"), kwargs.get("measure")))
            self.assertNotIn("images_id", kwargs)
            return 0

        swap = _Swap()
        swap.set(perfkit, "run_measurement", fake)
        try:
            perfkit.run_pairs(
                self.path, self._variants(), 2, "A", label_prefix="p4-1-", measure=measure,
            )
        finally:
            swap.restore()
        self.assertEqual(seen, [
            ("A", "go", str(self.images_a), measure),
            ("B", "java", str(self.images_b), measure),
            ("B", "java", str(self.images_b), measure),
            ("A", "go", str(self.images_a), measure),
        ])


class RequiredImagesTest(unittest.TestCase):
    def test_up_and_run_measurement_refuse_a_missing_images_json(self):
        # Fails when a missing images.json reaches compose, the lock or the ledger.
        calls = []

        def run(argv, env):
            calls.append(list(argv))
            return 0, "", ""

        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.up("java", "lab-no-images", root=pathlib.Path("/x/checkout"), run_compose=run)
        self.assertIn("images.json is required", str(raised.exception))
        self.assertEqual(calls, [])

        root = _git_root()
        self.addCleanup(lambda: shutil.rmtree(root))
        ledger = root / "ledger.jsonl"
        lock = root / "lab.lock"
        pins = []
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.run_measurement(
                "lab-no-images", side="go", root=root, ledger=ledger, lock=lock, env={},
                set_affinity=lambda _pid, cpus: pins.append(set(cpus)),
                run_compose=run,
            )
        self.assertIn("images.json is required", str(raised.exception))
        self.assertEqual(pins, [])
        self.assertEqual(calls, [])
        self.assertFalse(ledger.exists())
        self.assertFalse((root / "build" / "perf" / "lab-no-images" / "run.json").exists())


class PinAndFlagsCleanupTest(unittest.TestCase):
    def setUp(self):
        self.root = _git_root()
        self.addCleanup(lambda: shutil.rmtree(self.root))
        self.ledger = self.root / "ledger.jsonl"
        self.lock = self.root / "lab.lock"
        self.rows = _lab_images()
        self.by_tag = {rec["tag"]: rec["image_id"] for rec in self.rows}

    def test_a_wrong_affinity_is_refused_before_compose(self):
        # Fails when a getter that does not return 28-31 still starts compose.
        events = []

        def run(argv, env):
            events.append("compose")
            return 0, "", ""

        with self.assertRaises(perfkit.SetupError):
            perfkit.run_measurement(
                "lab-pin", side="go", root=self.root, ledger=self.ledger, lock=self.lock, env={},
                images=self.rows, inspect_image=lambda tag: self.by_tag[tag],
                set_affinity=lambda _pid, cpus: events.append(("pin", set(cpus))),
                get_affinity=lambda _pid: {0},
                run_compose=run,
            )
        self.assertEqual(events, [("pin", set(perfkit.RUNNER_CPUS))])
        self.assertFalse(self.ledger.exists())
        self.assertFalse((self.root / "build" / "perf" / "lab-pin" / "run.json").exists())

    def test_flag_container_is_removed_when_the_flags_step_raises(self):
        # Fails when a flags container registered before the flags step raises is left out of docker rm -f.
        removed = []
        events = []

        def run(argv, env):
            events.append(list(argv))
            return 0, _config_text(), ""

        def capture(argv, **_kwargs):
            removed.append(list(argv))
            return 0, "", ""

        def printer(image, jto, label, n, *, limits=None, attempt=None, run=None, remove=None):
            containers = getattr(attempt, "flag_containers", None)
            if containers is None:
                attempt.flag_containers = []
                containers = attempt.flag_containers
            containers.append("f" * 64)
            raise perfkit.SetupError("flags failed after register")

        swap = _Swap()
        swap.set(perfkit, "print_flags_final", printer)
        swap.set(perfkit.labkit, "capture", capture)
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        swap.set(perfkit.labkit, "residual_problems", lambda _project: [])
        try:
            code = perfkit.run_measurement(
                "lab-flags", side="java", root=self.root, kind="java-only",
                ledger=self.ledger, lock=self.lock, env={},
                images=self.rows, inspect_image=lambda tag: self.by_tag[tag],
                image_tags={"control-api": "img:java"},
                inspect_env=lambda _image: ["JAVA_TOOL_OPTIONS=" + (
                    "-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k "
                    "-XX:MaxDirectMemorySize=32m -XX:ReservedCodeCacheSize=48m "
                    "-XX:MaxMetaspaceSize=128m -XX:+ExitOnOutOfMemoryError "
                    "-XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp"
                )],
                override_kwargs={"java_opts_append": {"control-api": "-Dfrj.x=1"}},
                set_affinity=lambda _pid, _cpus: None,
                get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
                save_host_state=_save_host_state(events),
                run_compose=run,
            )
        finally:
            swap.restore()
        self.assertNotEqual(code, 0)
        self.assertIn(["docker", "rm", "-f", "f" * 64], removed)

    def test_prereg_flag_list_is_used_and_a_caller_only_name_is_refused(self):
        # Fails when a caller-only cap name authorizes a flag, or when prereg's list is ignored.
        image = (pathlib.Path(scriptload.TESTS) / "data" / "jdk25" / "image.txt").read_text()
        generated = (pathlib.Path(scriptload.TESTS) / "data" / "jdk25" / "gen-no-exit-on-oom.txt").read_text()
        direct = (pathlib.Path(scriptload.TESTS) / "data" / "jdk25" / "gen-max-direct-1g.txt").read_text()
        texts = {"image": image}

        def printer(_image, jto, _label, _n, _limits):
            if jto.endswith("-XX:-ExitOnOutOfMemoryError"):
                return generated
            if "MaxDirectMemorySize=1g" in jto:
                return direct
            return texts["image"]

        jto = (
            "-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k "
            "-XX:MaxDirectMemorySize=32m -XX:ReservedCodeCacheSize=48m "
            "-XX:MaxMetaspaceSize=128m -XX:+ExitOnOutOfMemoryError "
            "-XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp"
        )
        prereg = self.root / "prereg.json"
        prereg.write_text(json.dumps({
            "experiment_parameters": ["ExitOnOutOfMemoryError"],
            "fingerprint": "f" * 64,
            "image_ids": {},
            "cpusets": {},
            "limits": {},
            "overrides": {},
            "parameters": {},
        }))
        initial_digest = hashlib.sha256(prereg.read_bytes()).hexdigest()
        reads = []
        original_reader = perfkit.read_prereg
        def read(path):
            reads.append(path)
            return original_reader(path)

        events = []
        swap = _Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        swap.set(perfkit.labkit, "residual_problems", lambda _project: [])
        swap.set(perfkit, "read_prereg", read)
        def host_state(root, label, path):
            if path.name == "host-state-before.txt":
                prereg.write_text(prereg.read_text() + "\n")
            saved = json.loads((path.parent / "run.json").read_text())
            self.assertEqual(saved["prereg_sha256"], initial_digest)
            return _save_host_state(events)(root, label, path)

        try:
            code = perfkit.run_measurement(
                "lab-flags-ok", side="java", root=self.root, kind="java-only",
                ledger=self.ledger, lock=self.lock, env={},
                images=self.rows, inspect_image=lambda tag: self.by_tag[tag],
                image_tags={"control-api": "img:java"},
                inspect_env=lambda _image: ["JAVA_TOOL_OPTIONS=" + jto],
                override_kwargs={"java_opts_append": {"control-api": "-XX:-ExitOnOutOfMemoryError"}},
                prereg_path=prereg, print_flags=printer,
                set_affinity=lambda _pid, _cpus: None,
                get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
                save_host_state=host_state,
                run_compose=lambda argv, env: (0, _config_text(), ""),
            )
        finally:
            swap.restore()
        record = json.loads((self.root / "build" / "perf" / "lab-flags-ok" / "run.json").read_text())
        self.assertEqual(reads, [prereg])
        self.assertEqual(record["prereg_sha256"], initial_digest)
        self.assertEqual(code, 1, record["failure"])
        self.assertIn("fingerprint differs", record["failure"]["error"])
        self.assertIn("flags", record)
        self.assertNotEqual((record.get("failure") or {}).get("step"), "flags-check")

        pins = []
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.run_measurement(
                "lab-flags-differ", side="java", root=self.root, kind="java-only",
                ledger=self.root / "ledger-differ.jsonl", lock=self.root / "lock-differ", env={},
                images=self.rows,
                experiment_parameters=["MaxDirectMemorySize"],
                prereg_path=prereg,
                set_affinity=lambda _pid, cpus: pins.append(set(cpus)),
            )
        self.assertIn("experiment_parameters differs", str(raised.exception))
        self.assertEqual(pins, [])
        self.assertFalse((self.root / "build" / "perf" / "lab-flags-differ" / "run.json").exists())

    def _flags_limits(self, label, override_kwargs, service):
        image = (pathlib.Path(scriptload.TESTS) / "data" / "jdk25" / "image.txt").read_text()
        seen = []

        def printer(_image, _jto, _label, _n, limits):
            seen.append(dict(limits))
            return image

        def run(argv, _env):
            if "config" not in argv:
                return 0, "", ""
            services = json.loads(_config_text())["services"]
            previous = None
            for token in argv:
                if previous == "-f" and str(token).endswith("override.yml"):
                    document = json.loads(pathlib.Path(token).read_text())
                    for name, body in (document.get("services") or {}).items():
                        row = services.setdefault(name, {})
                        if "mem_limit" in body:
                            text = str(body["mem_limit"])
                            if text.endswith("m") and text[:-1].isdigit():
                                row["mem_limit"] = int(text[:-1]) * 1024 * 1024
                            else:
                                row["mem_limit"] = int(text)
                        if "cpus" in body:
                            row["cpus"] = body["cpus"]
                        if "cpuset" in body:
                            row["cpuset"] = body["cpuset"]
                previous = token
            return 0, json.dumps({"services": services}), ""

        jto = (
            "-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k "
            "-XX:MaxDirectMemorySize=32m -XX:ReservedCodeCacheSize=48m "
            "-XX:MaxMetaspaceSize=128m -XX:+ExitOnOutOfMemoryError "
            "-XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp"
        )
        events = []
        swap = _Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        swap.set(perfkit.labkit, "residual_problems", lambda _project: [])
        swap.set(perfkit, "inspect_project_containers", lambda _project, capture=None: {})
        try:
            perfkit.run_measurement(
                label, side="java", root=self.root, kind="java-only",
                ledger=self.root / (label + ".jsonl"), lock=self.root / (label + ".lock"), env={},
                images=self.rows, inspect_image=lambda tag: self.by_tag[tag],
                image_tags={service: "img:java"},
                inspect_env=lambda _image: ["JAVA_TOOL_OPTIONS=" + jto],
                override_kwargs=override_kwargs,
                print_flags=printer,
                set_affinity=lambda _pid, _cpus: None,
                get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
                save_host_state=_save_host_state(events),
                run_compose=run,
            )
        finally:
            swap.restore()
        record = json.loads((self.root / "build" / "perf" / label / "run.json").read_text())
        return seen, record

    def test_flags_use_the_gateway_memory_override(self):
        # Fails when the flags container for gateway-a keeps the base memory instead of the override.
        seen, record = self._flags_limits("lab-flags-mem", {
            "java_opts_append": {"gateway-a": "-Dfrj.selftest=appended"},
            "gateway_mem_limit_mib": 192,
        }, "gateway-a")
        self.assertTrue(seen)
        for row in seen:
            self.assertEqual(row["cpuset"], "4-5")
            self.assertEqual(row["nano_cpus"], 1_000_000_000)
            self.assertEqual(row["memory"], 201326592)
        limits = record["flags"]["services"]["gateway-a"]["limits"]
        self.assertEqual(limits, {"cpuset": "4-5", "nano_cpus": 1_000_000_000, "memory": 201326592})

    def test_flags_use_the_control_api_2cpu_plan(self):
        # Fails when control-api's flags container stays on the lab cpuset or one CPU.
        seen, record = self._flags_limits("lab-flags-cpu", {
            "java_opts_append": {"control-api": "-Dfrj.selftest=appended"},
            "control_api_cpus": 2,
            "cpuset_plan": "control-api-2cpu",
        }, "control-api")
        self.assertTrue(seen)
        for row in seen:
            self.assertEqual(row["cpuset"], "0-1,14-15")
            self.assertEqual(row["nano_cpus"], 2_000_000_000)
            self.assertEqual(row["memory"], 268435456)
        limits = record["flags"]["services"]["control-api"]["limits"]
        self.assertEqual(limits, {
            "cpuset": "0-1,14-15", "nano_cpus": 2_000_000_000, "memory": 268435456,
        })


def _java_rows(suffix):
    rows = []
    for service in ("control-api", "dispatcher", "stream-gateway"):
        rows.append({
            "service": service, "side": "java",
            "tag": f"{service}-java-{suffix}",
            "image_id": f"sha256:{service}-{suffix}",
        })
    rows.append({
        "service": "device-sim", "side": "go", "tag": "device-sim-go", "image_id": "sha256:device-sim-go",
    })
    return rows


class PairEndToEndTest(unittest.TestCase):
    def test_run_pairs_reaches_measure_with_lower_case_labels(self):
        # Fails when the default runner skips label checks, images.json, or a Java image-set pair.
        root = _git_root()
        self.addCleanup(lambda: shutil.rmtree(root))
        # Attempt output lives under build/. Ignore it so the second attempt's fingerprint
        # stays the one recorded before either attempt wrote a file.
        (root / ".gitignore").write_text("build/\n")
        outside = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(outside))
        path_a = outside / "images-a.json"
        path_b = outside / "images-b.json"
        rows_a = _java_rows("a")
        rows_b = _java_rows("b")
        path_a.write_text(json.dumps(rows_a))
        path_b.write_text(json.dumps(rows_b))
        ids_a = {row["tag"]: row["image_id"] for row in rows_a}
        ids_b = {row["tag"]: row["image_id"] for row in rows_b}
        config = json.loads(_config_text())
        expected = perfkit.expected_stack(config, cpuset_plan="lab")
        cpusets = {name: expected[name]["cpuset"] for name in perfkit.STACK_SERVICES}
        limits = {
            name: {key: expected[name][key] for key in ("cpuset", "nano_cpus", "memory", "pids_limit")}
            for name in perfkit.STACK_SERVICES
        }
        prereg_path = outside / "prereg.json"
        prereg_path.write_text(json.dumps({
            "fingerprint": perfkit.labkit.fingerprint(root),
            "image_ids": None,
            "cpusets": cpusets,
            "limits": limits,
            "overrides": {},
            "parameters": {"pairs": 1, "first": "A"},
            "kind": "java-only",
            "variant_key": "image_set",
            "variants": {
                "A": {"images": str(path_a), "image_ids": ids_a},
                "B": {"images": str(path_b), "image_ids": ids_b},
            },
        }))
        by_tag = {}
        by_tag.update(ids_a)
        by_tag.update(ids_b)
        state = {"env": {}}
        seen = []
        events = []

        def run(argv, env):
            state["env"] = env or {}
            if "config" in argv:
                return 0, _config_text(), ""
            if "down" in argv:
                events.append("down")
                return 0, "", ""
            if "up" in argv:
                events.append("up")
                return 0, "", ""
            raise AssertionError(list(argv))

        def infos(project):
            env = state["env"]
            ids = {
                "control-api": by_tag[env["CONTROL_API_IMAGE"]],
                "dispatcher": by_tag[env["DISPATCHER_IMAGE"]],
                "gateway-a": by_tag[env["GATEWAY_A_IMAGE"]],
                "gateway-b": by_tag[env["GATEWAY_B_IMAGE"]],
            }
            for service in perfkit.DEVICE_SERVICES:
                ids[service] = by_tag[env["DEVICE_SIM_IMAGE"]]
            return _infos(project, ids)

        def inspect(container_id, capture=None):
            for info in infos("current").values():
                if info["Id"] == container_id:
                    return info
            raise AssertionError(container_id)

        files_box = {}

        def read_text(path):
            if not files_box:
                files_box.update(_cgroup_files(infos("current")))
            if path not in files_box:
                raise AssertionError(path)
            return files_box[path]

        real_popen = perfkit.subprocess.Popen

        def popen(cmd, **kwargs):
            # Sampler children only. git fingerprint and anything else keep the real process.
            joined = " ".join(str(part) for part in (cmd or []))
            if "samplers.py" in joined:
                return _Proc()
            return real_popen(cmd, **kwargs)

        swap = _Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        swap.set(perfkit.labkit, "residual_problems", lambda _project: [])
        swap.set(perfkit, "inspect_project_containers", lambda project, capture=None: infos(project))
        swap.set(perfkit, "docker_inspect_container", inspect)
        swap.set(perfkit, "read_host_text", read_text)
        swap.set(perfkit, "http_status", lambda url, timeout=2: 200)
        swap.set(perfkit.subprocess, "Popen", popen)
        try:
            codes = perfkit.run_pairs(
                prereg_path,
                {
                    "A": {"image_set": "java", "images": str(path_a), "overrides": {}},
                    "B": {"image_set": "java", "images": str(path_b), "overrides": {}},
                },
                1, "A", label_prefix="lab-", root=root, env={},
                ledger=outside / "ledger.jsonl", lock=outside / "lab.lock",
                run_compose=run, inspect_image=lambda tag: by_tag[tag],
                set_affinity=lambda _pid, cpus: events.append(("pin", set(cpus))),
                get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
                save_host_state=_save_host_state(events),
                measure=lambda current, _records: seen.append(current.label) or 0,
            )
        finally:
            swap.restore()
        failures = []
        for label in ("lab-p0-a", "lab-p0-b"):
            saved = root / "build" / "perf" / label / "run.json"
            if saved.exists():
                failures.append(json.loads(saved.read_text()).get("failure"))
        self.assertEqual(codes, [0, 0], failures)
        self.assertEqual(seen, ["lab-p0-a", "lab-p0-b"])
        starts = [row["label"] for row in perfkit.labkit.read_ledger(outside / "ledger.jsonl")
                  if row["event"] == "start"]
        self.assertEqual(starts, seen)
        self.assertEqual(events[0], ("pin", set(perfkit.RUNNER_CPUS)))
        self.assertLess(events.index(("pin", set(perfkit.RUNNER_CPUS))), events.index("up"))
        for label in ("lab-p0-a", "lab-p0-b"):
            record = json.loads((root / "build" / "perf" / label / "run.json").read_text())
            self.assertEqual(record["label"], label)
            self.assertEqual(record["order"], [[0, "A"], [0, "B"]])
            self.assertEqual(record["pair"], 0)
            self.assertEqual(record["variant"], label[-1].upper())
            self.assertEqual(record["runner_cpus"], [28, 29, 30, 31])
            self.assertEqual(record["verdict"], "passed")


if __name__ == "__main__":
    unittest.main()
