"""service-image-check decisions, with Docker replaced by a stub."""
import fcntl
import json
import pathlib
import subprocess
import tempfile
import time
import unittest

import scriptload

checker = scriptload.script("service-image-check")
harness = checker.harness
REPO = pathlib.Path(scriptload.REPO)


def completed(code, out="", err=""):
    return subprocess.CompletedProcess(["docker"], code, out, err)


class FakeDocker:
    def __init__(self, missing=None):
        self.calls = []
        self.missing = missing

    def __call__(self, *args, timeout=180):
        self.calls = self.calls + [args]
        if args[0] == "ps":
            return completed(0, "")
        if args[0] == "network" and args[1] in ("ls", "create", "rm"):
            return completed(0, "net\n")
        if args[0] == "rm":
            return completed(0, "")
        if args[0] == "image":
            target = args[-1]
            if self.missing and self.missing in target:
                return completed(1, "", "missing")
            fmt = args[args.index("--format") + 1] if "--format" in args else ""
            if "User" in fmt:
                return completed(0, "fleetrelay\n")
            return completed(0, "id-" + target + "\n")
        if args[0] == "run":
            return completed(0, "cid\n")
        if args[0] == "port":
            return completed(0, "127.0.0.1:23456\n")
        if args[0] == "inspect":
            text = " ".join(args)
            if "ReadonlyRootfs" in text:
                return completed(0, "true\n")
            if "Tmpfs" in text:
                return completed(0, '{"/tmp":"rw"}\n')
            if "State" in text:
                return completed(0, "true false\n")
            return completed(0, "{}\n")
        if args[0] == "exec":
            if "touch" in args and not args[-1].startswith("/tmp/"):
                return completed(1, "", "read-only")
            if "id" in args and "-un" in args:
                return completed(0, "fleetrelay\n")
            return completed(0, "")
        if args[0] == "logs":
            return completed(0, "")
        return completed(1, "", "unhandled")


class ServiceImageCheckTest(unittest.TestCase):
    def setUp(self):
        self.original_docker = harness.docker
        self.original_load = harness.load_script
        self.java_calls = []
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)

        def load(name):
            module = self.original_load(name)
            if name == "image-check":
                module.check_epoll = lambda *args, **kwargs: self.java_calls.append("epoll")
                module.check_java_runtime = lambda *args, **kwargs: self.java_calls.append("java")
            return module

        harness.load_script = load

    def tearDown(self):
        harness.docker = self.original_docker
        harness.load_script = self.original_load
        self._tmp.cleanup()

    def check(self, service, **kwargs):
        """checker.run with a temporary output directory, ledger and host lock, never the worktree's or the home's."""
        return checker.run(service, out=self.tmp / kwargs["label"], ledger=self.tmp / "ledger.jsonl",
                           lock=self.tmp / "lab.lock", lock_timeout=5, **kwargs)

    def test_go_control_api_matches_the_golden_and_skips_java_checks(self):
        fake = FakeDocker()
        harness.docker = fake
        golden = (REPO / "java/scripts/goldens/metrics-control-api.txt").read_bytes()
        fetched = []

        def fetch(url):
            fetched.append(url)
            return golden

        code = self.check(
            "control-api", go=True, label="imgchk-unit-api", fetch=fetch,
            sleeper=lambda _seconds: None, wait=lambda url, timeout: True,
        )
        self.assertEqual(code, 0)
        self.assertTrue(fetched)
        self.assertEqual(self.java_calls, [])
        run = [args for args in fake.calls if args[0] == "run" and "frj-imgchk-unit-api-svc" in args]
        self.assertTrue(run)
        self.assertIn("--read-only", run[0])
        self.assertIn("256m", run[0])
        self.assertIn("--cpus", run[0])

    def test_metrics_mismatch_is_a_check_failure_and_still_cleans_up(self):
        fake = FakeDocker()
        harness.docker = fake
        code = self.check(
            "dispatcher", go=True, label="imgchk-unit-bad",
            fetch=lambda url: b"nope\n", sleeper=lambda _seconds: None, wait=lambda url, timeout: True,
        )
        self.assertEqual(code, 1)
        self.assertTrue(any(args[0] == "rm" or (args[0] == "ps") for args in fake.calls))

    def test_missing_java_image_is_a_setup_error(self):
        fake = FakeDocker(missing="fleetrelay-java-control-api")
        harness.docker = fake
        built = []

        def builder(command):
            built.append(command)
            return completed(1)

        code = self.check("control-api", go=False, label="imgchk-unit-missing", builder=builder, sleeper=lambda _s: None)
        self.assertEqual(code, 2)
        self.assertTrue(built)
        self.assertIn("--only", built[0])
        self.assertIn("control-api", built[0])
        self.assertIn("--image-set", built[0])
        self.assertNotIn("--baseline", built[0])
        self.assertEqual(self.java_calls, [])

    def test_device_sim_waits_and_does_not_fetch_metrics(self):
        fake = FakeDocker()
        harness.docker = fake
        slept = []

        def fetch(_url):
            raise AssertionError("device-sim has no metrics fetch")

        code = self.check(
            "device-sim", go=True, label="imgchk-unit-sim", fetch=fetch, sleeper=lambda seconds: slept.append(seconds),
        )
        self.assertEqual(code, 0)
        self.assertEqual(slept, [15])
        self.assertEqual(self.java_calls, [])

    def _gateway(self, label, fake, builder=None):
        harness.docker = fake
        golden = (REPO / "java/scripts/goldens/metrics-stream-gateway.txt").read_bytes()
        kwargs = {}
        if builder is not None:
            kwargs["builder"] = builder
        code = self.check(
            "stream-gateway", label=label, fetch=lambda url: golden,
            sleeper=lambda _seconds: None, wait=lambda url, timeout: True, **kwargs,
        )
        return code, json.loads((self.tmp / label / "result.json").read_text())

    def test_stream_gateway_records_image_ids_checks_and_the_verdict(self):
        code, record = self._gateway("imgchk-unit-gw", FakeDocker())
        self.assertEqual(code, 0)
        self.assertEqual(record["verdict"], "passed")
        self.assertEqual(record["exit_code"], 0)
        self.assertEqual(record["image"], {"name": "fleetrelay-java-stream-gateway:candidate",
                                           "id": "id-fleetrelay-java-stream-gateway:candidate"})
        self.assertEqual(record["other_images"], [
            {"name": "fleetrelay-lab-control-api:candidate", "id": "id-fleetrelay-lab-control-api:candidate",
             "role": "dependency"}])
        self.assertIs(record["built_any_image"], False)
        names = [item["name"] for item in record["checks"]]
        for name in ("user", "readyz", "healthcheck-command", "metrics", "read-only", "tmp-only", "runtime-user"):
            self.assertIn(name, names)
        self.assertTrue(all(item["ok"] for item in record["checks"]))

    def test_a_missing_image_that_is_built_sets_built_any_image(self):
        fake = FakeDocker(missing="fleetrelay-java-stream-gateway:candidate")

        def builder(command):
            fake.missing = None
            return completed(0)

        code, record = self._gateway("imgchk-unit-built", fake, builder)
        self.assertEqual(code, 0)
        self.assertIs(record["built_any_image"], True)
        self.assertIn("fleetrelay-java-stream-gateway:candidate", record["built_images"])

    def test_a_second_run_into_the_same_output_directory_exits_2(self):
        code, _record = self._gateway("imgchk-unit-twice", FakeDocker())
        self.assertEqual(code, 0)
        again = self.check(
            "stream-gateway", label="imgchk-unit-twice", fetch=lambda url: b"",
            sleeper=lambda _seconds: None, wait=lambda url, timeout: True,
        )
        self.assertEqual(again, 2)

    def test_the_run_waits_for_the_host_lock_and_exits_2(self):
        lock = self.tmp / "lab.lock"
        with open(lock, "a+") as held:
            fcntl.flock(held.fileno(), fcntl.LOCK_EX)
            started = time.monotonic()
            code = checker.run(
                "stream-gateway", label="imgchk-unit-lock", out=self.tmp / "imgchk-unit-lock",
                ledger=self.tmp / "ledger.jsonl", lock=lock, lock_timeout=0.6,
            )
            elapsed = time.monotonic() - started
        self.assertEqual(code, 2)
        self.assertGreaterEqual(elapsed, 0.5)
        self.assertFalse((self.tmp / "imgchk-unit-lock" / "result.json").exists())


if __name__ == "__main__":
    unittest.main()
