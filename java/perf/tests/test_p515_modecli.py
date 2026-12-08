"""P5-15 item 4 on P5-1's runner entries (java/perf/modecli.py, `failover.py run|pairs`, `headerload.py perf|pairs`):
--variant of a Java-only cell (single-service key, option group, image_set), the P5-15 overrides (pids_limit, the
native record and its period, jvm_settings, thread_prefixes and expect), --experiment-parameter, and the AB/BA
schedule of one prereg cell. perfkit.run_measurement and run_pairs are recorders here (their rules have their own
tests), except one schedule through the real run_pairs that is refused before any attempt. Invariant I1: an entry
without the new options hands perfkit exactly what P5-1's does (P5-1's own tests run unchanged)."""
import argparse
import io
import json
import os
import pathlib
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

import scriptload

perfkit = scriptload.perfkit
modecli = scriptload.load("modecli", os.path.join(scriptload.PERF, "modecli.py"))
failover = scriptload.load("failover", os.path.join(scriptload.PERF, "failover.py"))
headerload = scriptload.load("headerload", os.path.join(scriptload.PERF, "headerload.py"))
jvmrec = perfkit._jvmrec()
GROUP = "java_opts_append[gateway-a,gateway-b]"
PINNED = "java/perf/tests/data/jvmrec/pinned.jfc"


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


def _images(root, name="images.json"):
    rows = [{"service": s, "side": side, "tag": f"{s}-{side}", "image_id": f"sha256:{s}-{side}"}
            for s in ("control-api", "dispatcher", "stream-gateway", "device-sim") for side in ("go", "java")]
    path = root / name
    path.write_text(json.dumps(rows))
    return path


FAILOVER = ["run", "--label", "p5-15-st-fo", "--images", "images.json"]
HEADER = ["perf", "--label", "p5-15-st-hl", "--images", "images.json", "--service", "gateway-a",
          "--connections", "10", "--head-bytes", "8192"]


class SingleRunTest(unittest.TestCase):
    def test_without_new_options_nothing_new_is_handed(self):
        # I1: no variant, experiment_parameters or P5-15 override keys reach perfkit.
        rc, calls, _err = _run(failover.main, FAILOVER)
        self.assertEqual(rc, 0)
        self.assertNotIn("variant", calls[0])
        self.assertNotIn("experiment_parameters", calls[0])
        self.assertIsNone(calls[0]["override_kwargs"])

    def test_p515_overrides(self):
        rc, calls, err = _run(headerload.main, HEADER + [
            "--pids-limit", "1200", "--jvm-record", "gateway-a=nmt,native", "--native-period", "2",
            "--jvm-record", "control-api=jfr", "--jvm-settings", f"control-api={PINNED}",
            "--thread-prefix", "grpc-pt-", "--expect", "cgroup_root.gateway-a=0::/",
            "--expect", 'threads.gateway-a.grpc-pt-={"A": 0, "B": 8}', "--experiment-parameter", "UseSerialGC"])
        self.assertEqual(rc, 0, err)
        override = calls[0]["override_kwargs"]
        self.assertEqual(override["pids_limit"], 1200)
        self.assertEqual(override["java_opts_append"]["gateway-a"],
                         jvmrec.options_text(["nmt", "native"], native_period_s=2))
        self.assertEqual(override["java_opts_append"]["control-api"],
                         jvmrec.options_text(["jfr"], settings=str(jvmrec.REPO_ROOT / PINNED)))
        self.assertEqual(override["jvm_settings"], {"control-api": jvmrec.check_settings_file(PINNED)})
        self.assertEqual(override["thread_prefixes"], ["grpc-pt-"])
        self.assertEqual(override["expect"], {"cgroup_root.gateway-a": "0::/",
                                              "threads.gateway-a.grpc-pt-": {"A": 0, "B": 8}})
        self.assertEqual(calls[0]["experiment_parameters"], ["UseSerialGC"])
        perfkit.check_jvm_settings(override["jvm_settings"], override["java_opts_append"])
        perfkit.check_jvm_expectations(override["thread_prefixes"], override["expect"])

    def test_refusals_start_nothing(self):
        cases = [(["--pids-limit", "100"], "pids_limit must be from 128"),
                 (["--jvm-record", "gateway-a=native"], "needs record nmt"),
                 (["--native-period", "5"], "--native-period goes with"),
                 (["--jvm-settings", f"gateway-a={PINNED}"], "goes with --jvm-record gateway-a=jfr"),
                 (["--jvm-record", "gateway-a=jfr", "--jvm-settings", "gateway-a=build/x.jfc"], "settings path"),
                 (["--thread-prefix", "a-very-long-prefix-"], "thread prefix"),
                 (["--expect", "threads.gateway-a.grpc-pt-=1"], "not in thread_prefixes"),
                 (["--variant", "A"], "--variant needs --prereg")]
        for extra, reason in cases:
            rc, calls, err = _run(failover.main, FAILOVER + extra)
            self.assertEqual((rc, calls), (2, []), extra)
            self.assertIn(reason, err, extra)

    def test_variant_of_a_group_cell(self):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        prereg = root / "prereg.json"
        prereg.write_text(json.dumps({"cells": {"fo": {"kind": "java-only", "variant_key": GROUP,
                                                       "variants": {"A": "-XX:+UseSerialGC",
                                                                    "B": {"gateway-a": "-XX:+UseG1GC",
                                                                          "gateway-b": "-XX:+UseZGC"}}}}}))
        rc, calls, err = _run(failover.main, FAILOVER + [
            "--prereg", str(prereg), "--cell", "fo", "--variant", "B", "--java-opts", "gateway-a=-XX:+UseG1GC",
            "--java-opts", "gateway-b=-XX:+UseZGC"])
        self.assertEqual(rc, 0, err)
        self.assertEqual((calls[0]["kind"], calls[0]["variant"], calls[0]["prereg_cell"]), ("java-only", "B", "fo"))
        # A go-vs-java cell has no variant.
        prereg.write_text(json.dumps({"cells": {"fo": {"kind": "go-vs-java"}}}))
        rc, calls, err = _run(failover.main, FAILOVER + ["--prereg", str(prereg), "--cell", "fo", "--variant", "A"])
        self.assertEqual((rc, calls), (2, []))
        self.assertIn("java-only or java-aa cell", err)


class FakeKit:
    """perfkit's pair driver, recorded."""
    SetupError = perfkit.SetupError
    CheckFailed = perfkit.CheckFailed
    JAVA_KINDS = perfkit.JAVA_KINDS
    read_prereg = staticmethod(perfkit.read_prereg)
    cell_view = staticmethod(perfkit.cell_view)
    _with_variant = staticmethod(perfkit._with_variant)
    pairs = staticmethod(perfkit.pairs)

    def __init__(self, codes=(0, 0)):
        self.codes = list(codes)
        self.calls = []

    def run_pairs(self, prereg, variants, n, first, **kwargs):
        self.calls.append((prereg, variants, n, first, kwargs))
        return self.codes


FAILOVER_CELL = {"mode": "failover", "side": "java", "gateway": "gateway-a", "warmup_s": 20.0, "settle_s": 30.0,
                 "pairs": 1, "first": "A"}
HEADER_CELL = {"mode": "headerload", "side": "java", "service": "gateway-a", "connections": 10, "head_bytes": 8192,
               "head_mode": "partial", "hold_s": 30.0, "path": "/healthz", "pace_s": 0.0, "connect_timeout_s": 5.0,
               "pairs": 1, "first": "A"}


class PairsTest(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.images = _images(self.root)

    def _args(self, prereg, prefix="p5-15-st-fog-", only=None):
        parser = argparse.ArgumentParser()
        modecli.add_pair_arguments(parser)
        argv = ["--label-prefix", prefix, "--prereg", str(prereg), "--cell", "fo", "--images-a", str(self.images),
                "--images-b", str(self.images)]
        for k in only or ():
            argv += ["--only-pair", str(k)]
        return parser.parse_args(argv)

    def _prereg(self, cell):
        path = self.root / "prereg.json"
        path.write_text(json.dumps({"cells": {"fo": cell}}))
        return path

    def _pairs(self, mode, measure_for, prereg, kit=None, **kw):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = modecli.run_pairs(self._args(prereg, **kw), mode, measure_for, kit=kit, root=self.root)
        return code, out.getvalue(), err.getvalue()

    def test_mapping_group_cell_hands_each_half_its_value(self):
        mapping = {"gateway-a": "-Dfrj.st.a=1", "gateway-b": "-Dfrj.st.b=1"}
        prereg = self._prereg({"kind": "java-only", "variant_key": GROUP,
                               "variants": {"A": "-Dfrj.st=0", "B": mapping},
                               "overrides": {"java_opts_append": {"gateway-a": "-Dfrj.st=0",
                                                                  "gateway-b": "-Dfrj.st=0"}},
                               "parameters": FAILOVER_CELL})
        kit = FakeKit()
        code, out, err = self._pairs("failover", failover.measure_from_parameters, prereg, kit=kit)
        self.assertEqual(code, 0, err)
        _prereg, variants, n, first, kwargs = kit.calls[0]
        self.assertEqual((n, first), (1, "A"))
        self.assertEqual(variants["B"]["overrides"]["java_opts_append"], mapping)
        self.assertEqual(variants["A"]["images"], "images.json")
        self.assertEqual((kwargs["cell"], kwargs["label_prefix"]), ("fo", "p5-15-st-fog-"))
        self.assertTrue(callable(kwargs["measure"]))
        self.assertIn("p5-15-st-fog-p0-a", out)

    def test_headerload_and_image_set_cells(self):
        prereg = self._prereg({"kind": "java-only", "variant_key": "image_set", "parameters": HEADER_CELL})
        kit = FakeKit(codes=(0, 1))
        code, _out, err = self._pairs("headerload", headerload.measure_from_parameters, prereg, kit=kit)
        self.assertEqual(code, 1, err)
        self.assertNotIn("overrides", kit.calls[0][1]["A"])

    def test_cell_must_be_this_mode_and_exact(self):
        for cell in ({"parameters": HEADER_CELL}, {"parameters": dict(FAILOVER_CELL, extra=1)},
                     {"parameters": dict(FAILOVER_CELL, gateway="gateway-c")},
                     {"parameters": dict(FAILOVER_CELL, side="go")}):
            kit = FakeKit()
            code, _out, _err = self._pairs("failover", failover.measure_from_parameters, self._prereg(cell), kit=kit)
            self.assertEqual((code, kit.calls), (2, []), cell)

    def test_real_run_pairs_refuses_bad_groups_before_any_attempt(self):
        for key, variants in (("java_opts_append[gateway-a,gateway-a]", {"A": "x", "B": "y"}),
                              (GROUP, {"A": {"gateway-a": "-Dx=1"}, "B": "-Dy=1"})):
            prereg = self._prereg({"kind": "java-only", "variant_key": key, "variants": variants, "overrides": {},
                                   "parameters": FAILOVER_CELL})
            with patch.object(perfkit, "run_measurement", Recorder()) as recorder:
                code, _out, err = self._pairs("failover", failover.measure_from_parameters, prereg)
            self.assertEqual((code, recorder.calls), (2, []), key)
            self.assertIn("pairs refused", err)

    def test_command_lines(self):
        prereg = self._prereg({"parameters": HEADER_CELL})
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(failover.main(["pairs", "--label-prefix", "p5-15-st-x-", "--prereg", str(prereg),
                                            "--cell", "fo", "--images-a", str(self.images), "--images-b",
                                            str(self.images)]), 2)
            self.assertEqual(headerload.main(["pairs", "--label-prefix", "Bad Prefix", "--prereg", str(prereg),
                                              "--images-a", "a", "--images-b", "b"]), 2)


if __name__ == "__main__":
    unittest.main()
