"""P5-1 scope 6 (review R1-1): the runner entries of the failover timer (`failover.py run`) and the header load
(`headerload.py perf`) make one perfkit attempt with the phase-5 label and prereg rules, the overrides and the mode's
parameters, so a measuring package runs them from the frozen tree. perfkit.run_measurement is replaced by a recorder
(its own rules have their tests); one test runs the real default body with fakes and reads run.json back."""
import io
import json
import os
import shutil
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

import scriptload
import test_measure

perfkit = scriptload.perfkit
modecli = scriptload.load("modecli", os.path.join(scriptload.PERF, "modecli.py"))
failover = scriptload.load("failover", os.path.join(scriptload.PERF, "failover.py"))
headerload = scriptload.load("headerload", os.path.join(scriptload.PERF, "headerload.py"))
jvmrec = perfkit._jvmrec()


class Recorder:
    def __init__(self, code=0):
        self.calls = []
        self.code = code

    def __call__(self, label, **kwargs):
        self.calls.append(dict(kwargs, label=label))
        return self.code


def _run(main, argv, code=0):
    recorder = Recorder(code)
    err = io.StringIO()
    with patch.object(perfkit, "run_measurement", recorder), redirect_stderr(err):
        rc = main(argv)
    return rc, recorder.calls, err.getvalue()


FAILOVER = ["run", "--label", "p5-1-st-fo", "--images", "images.json"]
HEADER = ["perf", "--label", "p5-1-st-hl", "--images", "images.json", "--service", "gateway-a",
          "--connections", "10", "--head-bytes", "8192"]


class FailoverEntryTest(unittest.TestCase):
    def test_one_attempt_with_the_mode_parameters(self):
        # Fails when the entry does not call perfkit.run_measurement with a measure callback, or when a parameter
        # the attempt depends on is missing from the recorded (and prereg-compared) parameters.
        rc, calls, _err = _run(failover.main, FAILOVER + ["--side", "go", "--gateway", "gateway-b", "--warmup", "20",
                                                          "--settle", "30"])
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertEqual(call["label"], "p5-1-st-fo")
        self.assertEqual((call["side"], call["kind"], call["images"]), ("go", "go-vs-java", "images.json"))
        self.assertEqual(call["parameters"], {"mode": "failover", "side": "go", "gateway": "gateway-b",
                                              "warmup_s": 20.0, "settle_s": 30.0})
        self.assertTrue(callable(call["measure"]))
        self.assertIsNone(call["override_kwargs"])
        self.assertIsNone(call["prereg_path"])
        self.assertNotIn("prereg_cell", call)

    def test_the_attempt_exit_code_is_returned(self):
        rc, _calls, _err = _run(failover.main, FAILOVER, code=1)
        self.assertEqual(rc, 1)

    def test_prereg_and_cell_are_passed_on(self):
        rc, calls, _err = _run(failover.main, ["run", "--label", "p5-9-fo-p0-a", "--images", "i.json",
                                               "--prereg", "prereg.json", "--cell", "fo", "--manifest", "m.jsonl"])
        self.assertEqual(rc, 0)
        self.assertEqual((calls[0]["prereg_path"], calls[0]["prereg_cell"], calls[0]["manifest"]),
                         ("prereg.json", "fo", "m.jsonl"))

    def test_bad_values_are_refused_before_an_attempt(self):
        for argv in (FAILOVER + ["--warmup", "0"], FAILOVER + ["--settle", "-1"]):
            rc, calls, err = _run(failover.main, argv)
            self.assertEqual((rc, calls), (2, []), argv)
            self.assertIn("must be a positive number", err)


class LabelRulesTest(unittest.TestCase):
    def test_a_counted_label_needs_prereg(self):
        # Fails when a measuring package's label (labkit.manifest_required) may run without prereg.json.
        for main, base in ((failover.main, FAILOVER), (headerload.main, HEADER)):
            for label in ("p5-9-fo-p0-a", "p5-11-hl-100", "p6-3-x", "p5-6-st-gc"):
                argv = list(base)
                argv[argv.index("--label") + 1] = label
                rc, calls, err = _run(main, argv)
                self.assertEqual((rc, calls), (2, []), label)
                self.assertIn("needs --prereg", err)

    def test_calibration_and_tooling_self_test_labels_run_without_prereg(self):
        for label in ("p5-9-cal-fo", "p5-1-st-x", "p6-2-st-y"):
            argv = list(FAILOVER)
            argv[argv.index("--label") + 1] = label
            rc, calls, _err = _run(failover.main, argv)
            self.assertEqual((rc, len(calls)), (0, 1), label)

    def test_cell_without_prereg_and_a_bad_label_are_refused(self):
        rc, calls, err = _run(failover.main, FAILOVER + ["--cell", "fo"])
        self.assertEqual((rc, calls), (2, []))
        self.assertIn("--cell needs --prereg", err)
        argv = list(FAILOVER)
        argv[argv.index("--label") + 1] = "Bad Label"
        rc, calls, _err = _run(failover.main, argv)
        self.assertEqual((rc, calls), (2, []))


class OverrideTest(unittest.TestCase):
    def test_overrides_reach_perfkit(self):
        # Fails when an override flag is dropped, the gateway CPU plan is not named with gateway_cpus, the record
        # options are not jvmrec's, or a run with appended options is not java-only.
        rc, calls, _err = _run(headerload.main, HEADER + [
            "--java-opts", "gateway-a=-XX:+UseZGC", "--jvm-record", "gateway-a=gc,nmt",
            "--jvm-record", "control-api=jfr", "--gateway-mem-limit-mib", "512", "--control-api-mem-limit-mib", "384",
            "--dispatcher-mem-limit-mib", "320", "--gateway-cpus", "2"])
        self.assertEqual(rc, 0)
        call = calls[0]
        self.assertEqual(call["kind"], "java-only")
        self.assertEqual(call["override_kwargs"], {
            "gateway_mem_limit_mib": 512, "control_api_mem_limit_mib": 384, "dispatcher_mem_limit_mib": 320,
            "gateway_cpus": 2, "cpuset_plan": "gateways-2cpu",
            "java_opts_append": {"gateway-a": "-XX:+UseZGC " + jvmrec.options_text(["gc", "nmt"]),
                                 "control-api": jvmrec.options_text(["jfr"])}})
        self.assertEqual(jvmrec.plan_for(call["override_kwargs"]["java_opts_append"]),
                         {"control-api": ["jfr"], "gateway-a": ["gc", "nmt"]})

    def test_bad_overrides_are_refused(self):
        for extra in (["--side", "go", "--java-opts", "gateway-a=-Xss1m"],
                      ["--side", "go", "--jvm-record", "gateway-a=gc"],
                      ["--jvm-record", "gateway-a=heap"],
                      ["--java-opts", "gateway-a=-Xss1m", "--java-opts", "gateway-a=-Xss2m"],
                      ["--gateway-mem-limit-mib", "0"]):
            rc, calls, _err = _run(headerload.main, HEADER + extra)
            self.assertEqual((rc, calls), (2, []), extra)
        with redirect_stderr(io.StringIO()):
            for extra in (["--gateway-cpus", "3"], ["--java-opts", "redis=-Xss1m"]):
                with self.assertRaises(SystemExit, msg=extra):
                    headerload.main(HEADER + extra)


class HeaderLoadEntryTest(unittest.TestCase):
    def test_one_attempt_with_the_mode_parameters(self):
        rc, calls, _err = _run(headerload.main, HEADER + ["--mode", "complete", "--hold", "5", "--pace", "0.1",
                                                          "--path", "/readyz", "--connect-timeout", "2"])
        self.assertEqual(rc, 0)
        call = calls[0]
        self.assertEqual((call["side"], call["kind"]), ("java", "go-vs-java"))
        self.assertEqual(call["parameters"], {"mode": "headerload", "side": "java", "service": "gateway-a",
                                              "connections": 10, "head_bytes": 8192, "head_mode": "complete",
                                              "hold_s": 5.0, "path": "/readyz", "pace_s": 0.1,
                                              "connect_timeout_s": 2.0})
        self.assertTrue(callable(call["measure"]))

    def test_a_head_outside_the_limit_is_refused_before_an_attempt(self):
        argv = list(HEADER)
        argv[argv.index("--head-bytes") + 1] = str(headerload.MAX_HEAD + 1)
        rc, calls, err = _run(headerload.main, argv)
        self.assertEqual((rc, calls), (2, []))
        self.assertIn("header limit", err)

    def test_the_bare_client_form_is_unchanged(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(headerload.main(["--host", "h", "--port", "1", "--connections", "0",
                                              "--head-bytes", "100"]), 2)


class RunJsonTest(unittest.TestCase):
    """The real perfkit default body (fake docker, as test_measure): the entry's parameters and the measure's
    result land in run.json."""

    def setUp(self):
        self.root = test_measure._git_root()
        self.addCleanup(lambda: shutil.rmtree(self.root))
        self.ledger = self.root / "ledger.jsonl"
        self.lock = self.root / "lab.lock"

    def test_header_load_attempt_records_its_parameters_and_result(self):
        seen = []

        def fake_client(host, port, connections, head_bytes, **kwargs):
            seen.append((host, port, connections, head_bytes, kwargs["mode"]))
            return {"tool": "headerload", "ok": True, "connections": connections, "still_open": connections,
                    "records": []}
        real_measure = headerload.measure

        def measure(*args, **kwargs):
            kwargs["runner"] = fake_client
            kwargs["affinity"] = None
            return real_measure(*args, **kwargs)

        real_run = perfkit.run_measurement

        def via_harness(label, **kwargs):
            extra = {"parameters": kwargs["parameters"], "kind": kwargs["kind"]}
            with patch.object(perfkit, "run_measurement", real_run):
                return test_measure.MeasureTest._run(self, label, kwargs["measure"], side=kwargs["side"],
                                                     extra=extra)

        # The harness runs with its own ledger, which a p5- label refuses: a lab label here.
        argv = HEADER + ["--side", "go", "--hold", "0"]
        argv[argv.index("--label") + 1] = "lab-hl"
        with patch.object(headerload, "measure", measure), patch.object(perfkit, "run_measurement", via_harness), \
                patch.object(headerload, "load_cpus", lambda: _NoPin()):
            result = headerload.main(argv)
        code, _events, record = result
        self.assertEqual(code, 0, record.get("failure"))
        self.assertEqual(seen, [(record["services"]["gateway-a"]["address"], 8081, 10, 8192, "partial")])
        self.assertEqual(record["parameters"]["mode"], "headerload")
        self.assertEqual(record["parameters"]["connections"], 10)
        self.assertEqual(record["headerload"]["still_open"], 10)
        self.assertEqual(json.loads((self.root / "build/perf/lab-hl/headerload.json").read_text())["ok"], True)


class _NoPin:
    def __enter__(self):
        return [20]

    def __exit__(self, *exc):
        return False


if __name__ == "__main__":
    unittest.main()
