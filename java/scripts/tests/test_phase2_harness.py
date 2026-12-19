"""Unit tests for the phase-2 harness. They do not start Docker."""
import json
import os
import pathlib
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import scriptload

harness = scriptload.load("harness", os.path.join(scriptload.SCRIPTS, "harness.py"))
go_bin = scriptload.script("go-bin")
java_bin = scriptload.script("java-bin")
require_tests = scriptload.script("require-tests")
check_go = scriptload.script("check-go-goldens")
jcstress = scriptload.script("jcstress-check")
matrix = scriptload.script("runtime-matrix")
frstack = scriptload.script("frstack")
image_check = scriptload.script("image-check")
REPO = pathlib.Path(scriptload.REPO)


class HarnessTest(unittest.TestCase):
    def test_label_matching_does_not_cross_packages(self):
        self.assertTrue(harness.name_matches("frj-p2-1-go-pg", "p2-1-go"))
        self.assertTrue(harness.name_matches("frj-p2-1-go", "p2-1-go"))
        self.assertFalse(harness.name_matches("frj-p2-1-stack-pg", "p2-1-go"))
        self.assertFalse(harness.name_matches("frj-p2-1-go-pg", "p2-1-g"))
        with self.assertRaises(SystemExit):
            harness.require_label("P2")
        self.assertEqual(harness.parse_java_list("none"), [])
        self.assertEqual(harness.parse_java_list("all"), harness.SERVICES)
        self.assertEqual(harness.parse_java_list("dispatcher,control-api"), ["dispatcher", "control-api"])

    def test_cleanup_removes_only_the_label(self):
        calls = []

        def fake(*args, timeout=180):
            calls.append(args)
            if args[:2] == ("ps", "-a"):
                return subprocess.CompletedProcess(args, 0, "111 frj-p2-1-go-pg\n222 frj-other-pg\n", "")
            if args[:2] == ("network", "ls"):
                return subprocess.CompletedProcess(args, 0, "n1 frj-p2-1-go-net\nn2 frj-other\n", "")
            return subprocess.CompletedProcess(args, 0, "", "")

        original = harness.docker
        harness.docker = fake
        try:
            harness.cleanup("p2-1-go")
        finally:
            harness.docker = original
        self.assertIn(("rm", "-fv", "111"), calls)
        self.assertIn(("network", "rm", "n1"), calls)
        self.assertFalse(any("222" in arg for args in calls for arg in args))
        self.assertFalse(any(arg == "n2" for args in calls for arg in args))

    def test_stop_pid_reaps_a_sleep_and_kills_an_ignorer_after_the_grace(self):
        sleeper = subprocess.Popen(["sleep", "30"], start_new_session=True)
        harness.stop_pid(sleeper.pid, grace=0.2)
        self.assertEqual(sleeper.wait(timeout=5), -signal.SIGTERM)
        ignorer = subprocess.Popen(
            [sys.executable, "-c",
             "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"],
            start_new_session=True, stdout=subprocess.PIPE,
        )
        self.assertEqual(ignorer.stdout.readline(), b"ready\n")
        started = time.monotonic()
        harness.stop_pid(ignorer.pid, grace=0.4)
        elapsed = time.monotonic() - started
        self.assertEqual(ignorer.wait(timeout=5), -signal.SIGKILL)
        self.assertGreaterEqual(elapsed, 0.35)


class GoAndJavaBinTest(unittest.TestCase):
    def test_go_build_command(self):
        self.assertEqual(
            go_bin.build_argv("/tmp/out"),
            ["go", "build", "-o", "/tmp/out/", "./cmd/...", "./tests/e2e/wsprobe"],
        )

    def test_launcher_execs_java_and_exits_127_when_the_jar_is_missing(self):
        text = java_bin.launcher_text("/usr/lib/jvm/java/bin/java", "/abs/control-api.jar")
        self.assertIn('JAR="/abs/control-api.jar"', text)
        self.assertIn('exec "/usr/lib/jvm/java/bin/java" ${FLEETRELAY_JAVA_OPTS-} -jar "$JAR"', text)
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "dispatcher"
            path.write_text(java_bin.launcher_text(harness.resolve_java(), str(pathlib.Path(tmp) / "missing.jar")))
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
            proc = subprocess.run([str(path)], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 127)
        self.assertIn("boot jar not found", proc.stderr)


class RequireTestsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.original = require_tests.harness.REPO
        require_tests.harness.REPO = self.root

    def tearDown(self):
        require_tests.harness.REPO = self.original
        self.tmp.cleanup()

    def write_suite(self, kind, class_name, tests, failures, errors, skipped):
        directory = self.root / "java" / "mod" / "target" / kind
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"TEST-dev.fleetrelay.{class_name}.xml"
        path.write_text(
            '<?xml version="1.0"?>\n'
            f'<testsuite name="x" tests="{tests}" failures="{failures}" errors="{errors}" skipped="{skipped}"/>\n'
        )
        return path

    def test_each_bad_report_is_named_and_a_good_one_passes(self):
        self.assertFalse(require_tests.class_passes(self.root, "mod", "Missing"))
        self.write_suite("surefire-reports", "Zero", 0, 0, 0, 0)
        self.write_suite("surefire-reports", "Failed", 1, 1, 0, 0)
        self.write_suite("surefire-reports", "Errored", 1, 0, 1, 0)
        self.write_suite("failsafe-reports", "Skipped", 1, 0, 0, 1)
        self.write_suite("failsafe-reports", "Good", 2, 0, 0, 0)
        for name in ("Zero", "Failed", "Errored", "Skipped", "Missing"):
            self.assertFalse(require_tests.class_passes(self.root, "mod", name), name)
        self.assertTrue(require_tests.class_passes(self.root, "mod", "Good"))
        code = require_tests.main(["mod", "Good", "Skipped", "Missing"])
        self.assertEqual(code, 1)


class GoldenTest(unittest.TestCase):
    def test_a_corrupt_copy_fails_and_the_original_bytes_pass(self):
        (REPO / "build").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=REPO / "build") as tmp:
            root = pathlib.Path(tmp)
            dest = root / "java" / "mod" / "src" / "test" / "resources" / "go-fixtures"
            dest.mkdir(parents=True)
            src = REPO / "java/fleetrelay-test-support/src/test/resources/go-fixtures"
            for name in ("harnessgen.go.txt", "harnessgen.files", "marker.txt"):
                shutil.copy(src / name, dest / name)
            self.assertEqual(check_go.compare_discovered(root), 0)
            (dest / "marker.txt").write_text("changed\n")
            self.assertEqual(check_go.compare_discovered(root), 1)

    def test_a_file_missing_on_both_sides_is_a_mismatch(self):
        (REPO / "build").mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=REPO / "build") as tmp:
            root = pathlib.Path(tmp)
            dest = root / "java" / "mod" / "src" / "test" / "resources" / "go-fixtures"
            dest.mkdir(parents=True)
            (dest / "emptiedgen.go.txt").write_text("package main\n\nfunc main() {}\n")
            (dest / "emptiedgen.files").write_text("absent.txt\n")
            self.assertFalse((dest / "absent.txt").exists())
            self.assertEqual(check_go.compare_discovered(root), 1)


JCSTRESS_PREFLIGHT = "\n".join([
    "----- [OK] Trying to set global affinity with taskset",
    "----- [OK] Checking for C2 availability",
    "    Test selection: \"dev.fleetrelay.jcstress.selftest.ForbiddenSanity.*\"",
])


def jcstress_log(status, name, rows, summary, tail=""):
    """A jcstress 0.16 -v log shaped like the real output (build/jcstress/*/stdout.txt)."""
    pad = "." * max(0, 15 - len(status) - 3)
    block = "\n".join([
        f"{pad} [{status}] {name}",
        "  (fork: #1, JVM args: [])",
        "  RESULT      SAMPLES     FREQ      EXPECT  DESCRIPTION",
        *rows,
        "",
    ])
    return "\n".join([JCSTRESS_PREFLIGHT, block, block, "RUN RESULTS:", *summary, tail])


class JcstressClassifyTest(unittest.TestCase):
    PASS = "dev.fleetrelay.jcstress.selftest.PassSanityStress"
    FORBID = "dev.fleetrelay.jcstress.selftest.ForbiddenSanityStress"
    PASSED_SUMMARY = ["  Interesting tests: No matches.", "  Failed tests: No matches.", "  Error tests: No matches."]

    def test_pass_with_only_acceptable_outcomes(self):
        log = jcstress_log("OK", self.PASS, ["       1  104,374,291  100.00%  Acceptable  the actor stored 1"],
                           self.PASSED_SUMMARY)
        self.assertEqual(jcstress.classify(log, 0), 0)

    def test_declared_but_unobserved_forbidden_outcome_passes(self):
        # Real tests declare FORBIDDEN outcomes; jcstress lists them with 0 samples when they did not happen.
        log = jcstress_log("OK", "dev.fleetrelay.jcstress.probe.UnobservedForbiddenStress", [
            "       0            0    0.00%   Forbidden  lost update, impossible here",
            "       1  187,904,011  100.00%  Acceptable  stored",
        ], self.PASSED_SUMMARY)
        self.assertEqual(jcstress.classify(log, 0), 0)

    def test_multi_value_result_column_with_unobserved_forbidden_passes(self):
        log = jcstress_log("OK", self.PASS, [
            "    0, 0            0    0.00%   Forbidden  both lost",
            "    1, 1   55,123,456  100.00%  Acceptable  both seen",
        ], self.PASSED_SUMMARY)
        self.assertEqual(jcstress.classify(log, 0), 0)

    def test_observed_forbidden_outcome_fails(self):
        log = jcstress_log("FAILED", self.FORBID, [
            "       0            0    0.00%  Acceptable  not produced",
            "       1  103,114,771  100.00%   Forbidden  the actor always stores 1",
        ], ["  Failed tests: 1 matching test results."],
            tail=f"{self.FORBID} []: Observed forbidden state: 1 (the actor always stores 1)")
        self.assertEqual(jcstress.classify(log, 1), 1)

    def test_observed_forbidden_row_fails_even_if_status_and_exit_look_clean(self):
        log = jcstress_log("OK", self.FORBID, [
            "       1            3    0.00%   Forbidden  rare race",
            "       0  103,114,771  100.00%  Acceptable  fine",
        ], self.PASSED_SUMMARY)
        self.assertEqual(jcstress.classify(log, 0), 1)

    def test_non_ok_status_fails(self):
        for status in ("FAILED", "ERROR", "TIMEOUT", "VM ERROR", "API MISMATCH"):
            with self.subTest(status=status):
                log = jcstress_log(status, self.PASS, [], ["  Error tests: 1 matching test results."])
                self.assertEqual(jcstress.classify(log, 0), 1)

    def test_nonzero_jcstress_exit_fails(self):
        log = jcstress_log("OK", self.PASS, ["       1  104,374,291  100.00%  Acceptable  the actor stored 1"],
                           self.PASSED_SUMMARY)
        self.assertEqual(jcstress.classify(log, 1), 1)

    def test_nothing_ran_is_a_harness_error(self):
        self.assertEqual(jcstress.classify("FATAL: No matching tests.\n", 0), 2)
        self.assertEqual(jcstress.classify("", 1), 2)
        # Environment probes print "[OK]" too; they are not test results.
        self.assertEqual(jcstress.classify(JCSTRESS_PREFLIGHT + "\n", 0), 2)
        self.assertEqual(jcstress.classify(JCSTRESS_PREFLIGHT + "\nException in thread \"main\"\n", 1), 2)

    def test_zero_sample_forbidden_rows_pass_and_counted_rows_fail(self):
        header = "  RESULT    SAMPLES     FREQ      EXPECT  DESCRIPTION"
        passed = "\n".join([
            ".......... [OK] dev.fleetrelay.jcstress.runtime.CtxCancelRaceStress",
            header,
            "       1  4,555,315  100.00%  Acceptable  every child done",
            "       2          0    0.00%   Forbidden  a live child",
            "    1, 0          0    0.00%   Forbidden  a two-field result",
        ])
        self.assertEqual(jcstress.classify(passed, 0), 0)
        for row in [
            "       2   30,208    8.97%   Forbidden  a live child",
            "       1        3   <0.01%   Forbidden  body absent from the snapshot",
            "    1, 0        1   <0.01%   Forbidden  a two-field result",
        ]:
            # Counted Forbidden rows fail even without "[FAILED]" and with jcstress exit 0.
            self.assertEqual(jcstress.classify(passed + "\n" + row, 0), 1, row)
        self.assertEqual(jcstress.classify(passed + "\nObserved forbidden state: 1", 0), 1)
        self.assertEqual(jcstress.classify(passed.replace("[OK]", "[FAILED]"), 0), 1)
        self.assertEqual(jcstress.classify(passed, 1), 1)


class JcstressTimeoutTest(unittest.TestCase):
    def test_timeout_keeps_both_partial_streams_and_fails(self):
        # TimeoutExpired may carry bytes even with text=True. The last chunk
        # can end inside a UTF-8 character when jcstress is interrupted.
        for stdout, stderr in [
            (b"[OK] dev.fleetrelay.A\n", b"partial stderr\xe2"),
            ("[OK] dev.fleetrelay.A\n", "partial stderr"),
            (None, None),
        ]:
            with self.subTest(stderr=stderr), tempfile.TemporaryDirectory() as tmp:
                root = pathlib.Path(tmp)
                build = subprocess.CompletedProcess(["mvn"], 0)
                timeout = subprocess.TimeoutExpired(["java"], 1, output=stdout, stderr=stderr)
                with (mock.patch.object(jcstress.harness, "REPO", root),
                      mock.patch.object(jcstress.harness, "resolve_java", return_value="java"),
                      mock.patch.object(jcstress, "find_jar", return_value=root / "jcstress.jar"),
                      mock.patch.object(jcstress.subprocess, "run", side_effect=[build, timeout]) as run,
                      mock.patch.object(sys, "stdout"), mock.patch.object(sys, "stderr")):
                    result = jcstress.main(["relay", "--mode", "quick"])
                self.assertNotEqual(result, 0)
                log = root / "build" / "jcstress" / "relay"
                self.assertEqual((log / "stdout.txt").read_text(), "[OK] dev.fleetrelay.A\n" if stdout else "")
                err = (log / "stderr.txt").read_text()
                if stderr:
                    self.assertIn("partial stderr", err)
                self.assertIn("jcstress-check: timed out", err)
                call = run.call_args_list[-1]
                self.assertEqual(call.args[0][-5:], ["-t", "relay", "-m", "quick", "-v"])
                self.assertEqual(call.kwargs["timeout"], 55 * 60)


class RuntimeMatrixTest(unittest.TestCase):
    def test_classify_requires_the_pass_line(self):
        self.assertEqual(matrix.classify("--- PASS: TestRealServicesDeliverCommandToSimulator\n", 0, True), 0)
        self.assertEqual(matrix.classify("--- FAIL: TestRealServicesDeliverCommandToSimulator\n", 1, True), 1)
        self.assertEqual(matrix.classify("--- SKIP: TestRealServicesDeliverCommandToSimulator\n", 0, True), 1)
        self.assertEqual(matrix.classify("ok\n", 0, True), 2)
        self.assertEqual(matrix.classify("setup error\n", None, False), 2)

    def test_bin_dir_mixes_launchers_without_running_them(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "java" / "scripts").mkdir(parents=True)

            def run(command, cwd):
                out = pathlib.Path(command[command.index("--out") + 1])
                out.mkdir(parents=True, exist_ok=True)
                names = harness.LAUNCHERS if "go-bin" in command[1] else ["dispatcher"]
                for name in names:
                    path = out / name
                    path.write_text("#!/bin/sh\nexit 0\n")
                    path.chmod(0o755)
                return subprocess.CompletedProcess(command, 0)

            bin_dir = matrix.prepare_bin(root, "mix", ["dispatcher"], run=run)
            self.assertEqual((bin_dir / "dispatcher").resolve(), (root / "build/runtime-matrix/mix/java-bin/dispatcher").resolve())
            self.assertEqual((bin_dir / "control-api").resolve(), (root / "build/go-bin/control-api").resolve())

    def test_setup_error_is_exit_2_and_cleans_up(self):
        calls = []
        original_cleanup = matrix.harness.cleanup
        original_prepare = matrix.prepare_bin
        matrix.harness.cleanup = lambda label: calls.append(label)

        def boom(*_args, **_kwargs):
            raise matrix.SetupError("boom")

        matrix.prepare_bin = boom
        tmp = tempfile.TemporaryDirectory()
        out = pathlib.Path(tmp.name) / "out"
        try:
            code = matrix.main(["--java", "none", "--label", "p2-unit-matrix", "--out", str(out),
                                "--ledger", str(pathlib.Path(tmp.name) / "ledger.jsonl")])
            result = json.loads((out / "result.json").read_text())
        finally:
            matrix.harness.cleanup = original_cleanup
            matrix.prepare_bin = original_prepare
            tmp.cleanup()
        self.assertEqual(code, 2)
        self.assertGreaterEqual(calls.count("p2-unit-matrix"), 2)
        self.assertEqual(result["exit_code"], 2)
        self.assertEqual(result["combination"], "none")
        self.assertFalse(result["started"])

    def test_interrupted_go_test_kills_its_whole_process_group(self):
        # The go test runs in its own session, so nothing else stops it or the services it spawned when this
        # script is interrupted (SIGTERM becomes SystemExit through harness.terminate_on_signals).
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            fake = root / "fakebin"
            fake.mkdir()
            child_file = root / "child.pid"
            (fake / "go").write_text('#!/bin/sh\nsleep 300 &\necho $! > "$P21_CHILD_PID_FILE"\nwait\n')
            (fake / "go").chmod(0o755)
            saved_env = {key: os.environ.get(key) for key in ("PATH", "P21_CHILD_PID_FILE")}
            os.environ["PATH"] = f"{fake}{os.pathsep}{os.environ['PATH']}"
            os.environ["P21_CHILD_PID_FILE"] = str(child_file)

            def interrupt(signum, frame):
                raise SystemExit(128 + signal.SIGTERM)

            previous = signal.signal(signal.SIGALRM, interrupt)
            try:
                signal.setitimer(signal.ITIMER_REAL, 1.5)
                with self.assertRaises(SystemExit):
                    matrix.run_go_test(root, root / "bin", "dsn", "127.0.0.1:1", root / "go-test.log", timeout_s=60)
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, previous)
                for key, value in saved_env.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value
            child = int(child_file.read_text())
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and process_running(child):
                time.sleep(0.05)
            self.assertFalse(process_running(child), "a grandchild of the go test survived the interrupt")


def process_running(pid):
    """True while /proc shows the pid in a state other than zombie."""
    try:
        text = pathlib.Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return False
    return text[text.rfind(")") + 2:].split()[0] != "Z"


class TerminateOnSignalsTest(unittest.TestCase):
    def test_sigterm_runs_finally_blocks_and_exits_143(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = pathlib.Path(tmp) / "cleaned"
            code = (
                "import os, signal, sys, time\n"
                f"sys.path.insert(0, {scriptload.SCRIPTS!r})\n"
                "import harness\n"
                "harness.terminate_on_signals()\n"
                "try:\n"
                "    os.kill(os.getpid(), signal.SIGTERM)\n"
                "    time.sleep(30)\n"
                "finally:\n"
                f"    open({str(marker)!r}, 'w').write('cleanup ran')\n"
            )
            proc = subprocess.run([sys.executable, "-c", code], timeout=20)
            self.assertEqual(proc.returncode, 128 + signal.SIGTERM)
            self.assertEqual(marker.read_text(), "cleanup ran")


class FrstackTest(unittest.TestCase):
    def test_service_env_uses_go_defaults_for_tokens(self):
        previous = os.environ.get("INTERNAL_SHARED_TOKEN")
        os.environ["INTERNAL_SHARED_TOKEN"] = "from-parent"
        try:
            env = frstack.service_env(
                "control-api", "dsn", "127.0.0.1:9",
                {"control-api": "http://127.0.0.1:9"}, "127.0.0.1:8",
            )
        finally:
            if previous is None:
                os.environ.pop("INTERNAL_SHARED_TOKEN", None)
            else:
                os.environ["INTERNAL_SHARED_TOKEN"] = previous
        self.assertNotIn("INTERNAL_SHARED_TOKEN", env)
        self.assertEqual(env["HTTP_ADDR"], "127.0.0.1:9")
        self.assertEqual(env["DATABASE_URL"], "dsn")
        self.assertNotIn(int(env["HTTP_ADDR"].rsplit(":", 1)[1]), harness.FORBIDDEN_PORTS)

    def test_up_setup_failure_cleans_up(self):
        calls = []
        original_cleanup = frstack.harness.cleanup
        original_prepare = frstack.prepare_bin
        original_stores = frstack.start_datastores
        frstack.harness.cleanup = lambda label: calls.append(label)
        frstack.prepare_bin = lambda *args, **kwargs: pathlib.Path("/tmp")

        def boom(*_args, **_kwargs):
            raise frstack.SetupError("nope")

        frstack.start_datastores = boom
        try:
            code = frstack.up("p2-unit-up", java="none", services="control-api")
        finally:
            frstack.harness.cleanup = original_cleanup
            frstack.prepare_bin = original_prepare
            frstack.start_datastores = original_stores
        self.assertEqual(code, 2)
        self.assertEqual(calls, ["p2-unit-up", "p2-unit-up"])

    def test_unexpected_error_stops_the_started_pid_and_cleans_up(self):
        label = "p2-unit-boom"
        prior = frstack.stack_path(frstack.harness.REPO, label)
        if prior.exists():
            prior.unlink()
        cleanups = []
        stops = []
        original_cleanup = frstack.harness.cleanup
        original_stop = frstack.harness.stop_pid
        original_prepare = frstack.prepare_bin
        original_stores = frstack.start_datastores
        original_spawn = frstack.spawn
        original_wait = frstack.harness.wait_http
        frstack.harness.cleanup = lambda name: cleanups.append(name)
        frstack.harness.stop_pid = lambda pid, grace=10, expected_start=None, child=None: stops.append(int(pid))
        frstack.prepare_bin = lambda *args, **kwargs: pathlib.Path("/tmp")
        frstack.start_datastores = lambda *args, **kwargs: ("dsn", "127.0.0.1:9")
        frstack.spawn = lambda *args, **kwargs: mock.Mock(pid=4242)

        def explode(_url, _timeout):
            raise RuntimeError("docker exec timed out")

        frstack.harness.wait_http = explode
        try:
            with self.assertRaises(RuntimeError):
                frstack.up(label, java="none", services="control-api")
        finally:
            frstack.harness.cleanup = original_cleanup
            frstack.harness.stop_pid = original_stop
            frstack.prepare_bin = original_prepare
            frstack.start_datastores = original_stores
            frstack.spawn = original_spawn
            frstack.harness.wait_http = original_wait
        self.assertEqual(cleanups, [label, label])
        self.assertEqual(stops, [4242])

    def test_second_up_stops_the_previous_pid(self):
        label = "p2-unit-reup"
        path = frstack.stack_path(frstack.harness.REPO, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "pids": {"control-api": 4242},
            "starttimes": {"control-api": "live"},
            "status": "up",
        }))
        stops = []
        original_cleanup = frstack.harness.cleanup
        original_stop = frstack.harness.stop_pid
        original_prepare = frstack.prepare_bin
        original_stores = frstack.start_datastores
        original_spawn = frstack.spawn
        original_wait = frstack.harness.wait_http
        original_start = frstack.proc_starttime
        frstack.harness.cleanup = lambda name: None
        frstack.harness.stop_pid = lambda pid, grace=10, expected_start=None, child=None: stops.append(int(pid))
        frstack.prepare_bin = lambda *args, **kwargs: pathlib.Path("/tmp")
        frstack.start_datastores = lambda *args, **kwargs: ("dsn", "127.0.0.1:9")
        frstack.spawn = lambda *args, **kwargs: mock.Mock(pid=999999)
        frstack.harness.wait_http = lambda url, timeout: True

        def starttime(pid):
            return {4242: "live", 999999: "next"}.get(int(pid))

        frstack.proc_starttime = starttime
        try:
            code = frstack.up(label, java="none", services="control-api")
        finally:
            frstack.harness.cleanup = original_cleanup
            frstack.harness.stop_pid = original_stop
            frstack.prepare_bin = original_prepare
            frstack.start_datastores = original_stores
            frstack.spawn = original_spawn
            frstack.harness.wait_http = original_wait
            frstack.proc_starttime = original_start
        self.assertEqual(code, 0)
        self.assertEqual(stops, [4242])
        payload = json.loads(path.read_text())
        self.assertEqual(payload["status"], "up")
        self.assertEqual(payload["pids"]["control-api"], 999999)
        self.assertEqual(payload["starttimes"]["control-api"], "next")

    def test_up_skips_a_stale_pid_and_drops_the_failed_one(self):
        label = "p2-unit-stale"
        path = frstack.stack_path(frstack.harness.REPO, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"pids": {"control-api": 4242}, "status": "down"}))
        stops = []
        original_cleanup = frstack.harness.cleanup
        original_stop = frstack.harness.stop_pid
        original_prepare = frstack.prepare_bin
        original_stores = frstack.start_datastores
        original_spawn = frstack.spawn
        original_wait = frstack.harness.wait_http
        original_start = frstack.proc_starttime
        frstack.harness.cleanup = lambda name: None
        frstack.harness.stop_pid = lambda pid, grace=10, expected_start=None, child=None: stops.append((int(pid), grace))
        frstack.prepare_bin = lambda *args, **kwargs: pathlib.Path("/tmp")
        frstack.start_datastores = lambda *args, **kwargs: ("dsn", "127.0.0.1:9")
        frstack.spawn = lambda *args, **kwargs: mock.Mock(pid=999999)
        frstack.harness.wait_http = lambda url, timeout: False
        frstack.proc_starttime = lambda pid: None
        try:
            code = frstack.up(label, java="none", services="control-api")
        finally:
            frstack.harness.cleanup = original_cleanup
            frstack.harness.stop_pid = original_stop
            frstack.prepare_bin = original_prepare
            frstack.start_datastores = original_stores
            frstack.spawn = original_spawn
            frstack.harness.wait_http = original_wait
            frstack.proc_starttime = original_start
        self.assertEqual(code, 1)
        self.assertEqual(stops, [(999999, 10)])
        payload = json.loads(path.read_text())
        self.assertEqual(payload["status"], "not-ready")
        self.assertEqual(payload["pids"], {})
        self.assertEqual(payload["starttimes"], {})

    def test_up_does_not_signal_a_reused_pid(self):
        label = "p2-unit-reused"
        path = frstack.stack_path(frstack.harness.REPO, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "pids": {"control-api": 4242},
            "starttimes": {"control-api": "born"},
            "status": "down",
        }))
        stops = []
        original_cleanup = frstack.harness.cleanup
        original_stop = frstack.harness.stop_pid
        original_prepare = frstack.prepare_bin
        original_stores = frstack.start_datastores
        original_spawn = frstack.spawn
        original_wait = frstack.harness.wait_http
        original_start = frstack.proc_starttime
        frstack.harness.cleanup = lambda name: None
        frstack.harness.stop_pid = lambda pid, grace=10, expected_start=None, child=None: stops.append(int(pid))
        frstack.prepare_bin = lambda *args, **kwargs: pathlib.Path("/tmp")
        frstack.start_datastores = lambda *args, **kwargs: ("dsn", "127.0.0.1:9")
        frstack.spawn = lambda *args, **kwargs: mock.Mock(pid=999999)
        frstack.harness.wait_http = lambda url, timeout: True
        frstack.proc_starttime = lambda pid: "other" if int(pid) == 4242 else "next"
        try:
            code = frstack.up(label, java="none", services="control-api")
        finally:
            frstack.harness.cleanup = original_cleanup
            frstack.harness.stop_pid = original_stop
            frstack.prepare_bin = original_prepare
            frstack.start_datastores = original_stores
            frstack.spawn = original_spawn
            frstack.harness.wait_http = original_wait
            frstack.proc_starttime = original_start
        self.assertEqual(code, 0)
        self.assertEqual(stops, [])
        payload = json.loads(path.read_text())
        self.assertEqual(payload["pids"]["control-api"], 999999)
        self.assertEqual(payload["starttimes"]["control-api"], "next")

    def test_signal_at_launch_registration_reaps_the_owned_service(self):
        self.interrupt_launch("starttime")

    def test_signal_before_spawn_returns_reaps_the_owned_service(self):
        self.interrupt_launch("spawn")

    def interrupt_launch(self, phase):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            binary = root / "control-api"
            binary.write_text("#!/bin/sh\nexec sleep 60\n")
            binary.chmod(0o700)
            real_spawn, read_start = frstack.spawn, frstack.proc_starttime
            children = []

            def spawn(*args):
                child = real_spawn(*args)
                children.append(child)
                if phase == "spawn":
                    signal.raise_signal(signal.SIGTERM)
                return child

            def interrupted_start(pid):
                if phase == "starttime":
                    signal.raise_signal(signal.SIGTERM)
                return read_start(pid)

            previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP)}
            try:
                frstack.harness.terminate_on_signals()
                with mock.patch.object(frstack.harness, "REPO", root), mock.patch.object(frstack.harness, "cleanup"), \
                        mock.patch.object(frstack, "prepare_bin", return_value=root), \
                        mock.patch.object(frstack, "start_datastores", return_value=("dsn", "redis")), \
                        mock.patch.object(frstack, "spawn", spawn), \
                        mock.patch.object(frstack, "proc_starttime", interrupted_start):
                    with self.assertRaises(SystemExit) as stopped:
                        frstack.main(["up", "--label", "launch-test", "--services", "control-api"])
                self.assertEqual(stopped.exception.code, 128 + signal.SIGTERM)
                self.assertEqual(len(children), 1)
                self.assertEqual(children[0].poll(), -signal.SIGTERM)
                state = json.loads(frstack.stack_path(root, "launch-test").read_text())
                self.assertEqual(state["pids"], {})
            finally:
                for sig, handler in previous.items():
                    signal.signal(sig, handler)
                for child in children:
                    child.kill()
                    child.wait(timeout=5)

    def test_proc_starttime_reads_this_process(self):
        pid = os.getpid()
        first = frstack.proc_starttime(pid)
        self.assertIsNotNone(first)
        self.assertEqual(first, frstack.proc_starttime(pid))
        self.assertIsNone(frstack.proc_starttime(0))
        self.assertIsNone(frstack.proc_starttime(-1))

    def test_down_signals_only_the_same_starttime_and_drops_dead_pids(self):
        label = "p2-unit-down-id"
        path = frstack.stack_path(frstack.harness.REPO, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "pids": {"control-api": 4242, "dispatcher": 4243},
            "starttimes": {"control-api": "same", "dispatcher": "gone"},
            "status": "up",
        }))
        stops = []
        alive = {4242: "same"}

        def starttime(pid):
            return alive.get(int(pid))

        def stop(pid, grace=10, expected_start=None):
            stops.append(int(pid))
            alive.pop(int(pid), None)

        original_cleanup = frstack.harness.cleanup
        original_stop = frstack.harness.stop_pid
        original_start = frstack.proc_starttime
        frstack.harness.cleanup = lambda name: None
        frstack.harness.stop_pid = stop
        frstack.proc_starttime = starttime
        try:
            code = frstack.down(label)
        finally:
            frstack.harness.cleanup = original_cleanup
            frstack.harness.stop_pid = original_stop
            frstack.proc_starttime = original_start
        self.assertEqual(code, 0)
        self.assertEqual(stops, [4242])
        payload = json.loads(path.read_text())
        self.assertEqual(payload["status"], "down")
        self.assertEqual(payload["pids"], {})
        self.assertEqual(payload["starttimes"], {})

    def test_down_without_state_is_idempotent(self):
        calls = []
        original = frstack.harness.cleanup
        frstack.harness.cleanup = lambda label: calls.append(label)
        try:
            self.assertEqual(frstack.down("p2-unit-down"), 0)
        finally:
            frstack.harness.cleanup = original
        self.assertEqual(calls, ["p2-unit-down"])


class ImageCheckNamesTest(unittest.TestCase):
    def test_names_carry_the_label(self):
        run, gc = image_check.names("imgchk-9")
        self.assertEqual(run, "frj-imgchk-9-run")
        self.assertEqual(gc, "frj-imgchk-9-gc")


if __name__ == "__main__":
    unittest.main()
