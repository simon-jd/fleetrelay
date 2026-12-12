"""P7-1: the reads mode of the runner. Its cell parameters, the load generator's command line, the refusals before a
stack starts, the verdict of an attempt (java/perf/cachereads.py on the run's files), and the cells of the self-test
(java/perf/cachereads_selftest.py)."""
import contextlib
import copy
import io
import json
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

import test_runner as tr
from test_p416 import PERFKIT, _Base

runner = tr.runner
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "perf"))
import cachereads_selftest as selftest  # noqa: E402
import hop_selftest_run  # noqa: E402

RECORDED = Path(__file__).resolve().parents[3] / "perf" / "tests" / "data" / "cachereads"
CELL = {"mode": "reads", "sessions": 50, "rate": 100, "warmup_seconds": 4, "steady_seconds": 5, "read_ids": 300}
CONSOLES = {"observers": 2, "observer_rate": 1, "adapter_delay_ms": 600}


def spec(label="p7-1-st-x", **changes):
    return runner.AttemptSpec(label=label, side="java", **dict(CELL, **changes))


class ReadsCell(unittest.TestCase):
    def argv(self, **changes):
        addresses = {"gateways": "10.0.0.1:9090,10.0.0.2:9090", "control_api": "http://10.0.0.3:8080",
                     "database_url": "jdbc:postgresql://10.0.0.4:5432/fleetrelay", "operator_token": "x",
                     "gateway-a": "10.0.0.1", "gateway-b": "10.0.0.2", "grpc_port": "9090"}
        return runner.build_argv(spec(**changes), Path("/repo/out"), Path("/repo"), {"jar": "target/loadgen.jar"},
                                 addresses)

    def value(self, argv, flag):
        return argv[argv.index(flag) + 1]

    def test_the_probe_gets_the_cells_parameters(self):
        argv = self.argv()
        self.assertIn("dev.fleetrelay.loadgen.CacheProbe", argv)
        self.assertNotIn("dev.fleetrelay.loadgen.Loadgen", argv)
        self.assertEqual([self.value(argv, flag) for flag in ("--devices", "--ids", "--rate", "--warmup", "--steady")],
                         ["50", "300", "100", "4", "5"])
        self.assertNotIn("--observers", argv)
        argv = self.argv(**CONSOLES)
        self.assertEqual([self.value(argv, flag) for flag in
                          ("--observers", "--observer-rate", "--adapter-delay-ms", "--consoles")],
                         ["2", "1", "600", "10.0.0.1:8081,10.0.0.2:8081"])

    def test_a_preregistered_cell_round_trips(self):
        for parameters in (CELL, dict(CELL, **CONSOLES)):
            cell = dict(parameters, pairs=5, first="A")
            self.assertEqual(runner.spec_from_prereg_cell(cell, "c", {}).prereg_parameters(), parameters)

    def test_other_modes_keep_their_records(self):
        plain = runner.AttemptSpec(label="p7-1-st-x", side="java", mode="open", sessions=4, rate=4, warmup_seconds=1,
                                   steady_seconds=2)
        self.assertIsNone(plain.problem())
        self.assertFalse(set(runner.READS_KEYS) & (set(plain.parameters()) | set(plain.prereg_parameters())))
        self.assertIn("read_ids goes with mode reads", plain.copy(read_ids=3).problem())

    def test_a_cell_that_cannot_run_is_refused(self):
        self.assertIsNone(spec().problem())
        self.assertIsNone(spec(**CONSOLES).problem())
        for changes, message in (({"read_ids": None}, "read_ids"), ({"read_ids": 401}, "warm-up"), ({"rate": 0}, "rate"),
                                 ({"steady_seconds": 1.5}, "steady_seconds"), ({"observers": 2}, "go together"),
                                 (dict(CONSOLES, observers=51), "exceed sessions"),
                                 (dict(CONSOLES, observer_rate=0), "observer_rate")):
            self.assertIn(message, spec(**changes).problem() or "", changes)

    def test_the_wall_limit_covers_the_probes_own_pauses(self):
        self.assertEqual(runner.wall_limit(spec()), 4 + 5 + runner.WALL_GRACE_S + 50 * runner.WALL_PER_SESSION_S + 48 + 6)


class ReadsAttempt(_Base):
    def attempt(self, change=None):
        root = self._layout()
        holder = {}

        def spawn(argv, *, cwd, **_kwargs):
            out = Path(cwd) / argv[argv.index("--output") + 1]
            shutil.copytree(RECORDED / "reads", out, dirs_exist_ok=True)
            (out / "gc.log").write_text("")
            if change:
                change(out)
            return mock.Mock(pid=1, wait=lambda timeout=None: 0)

        def measurement(_label, *, measure, **_kwargs):
            holder["attempt"] = tr.FakeAttempt(root / "build" / "perf" / "p7-1-st-x")
            return measure(holder["attempt"], tr._records())

        with mock.patch.object(runner, "spawn_loadgen", spawn), \
                mock.patch.object(runner, "sample_established", lambda _destination: 25):
            code = runner.execute_attempt(spec(), measurement=measurement, root=root, images=self.images)
        return code, holder["attempt"]

    def test_the_figures_are_written_beside_the_raw_files(self):
        code, attempt = self.attempt()
        self.assertEqual(code, 0, attempt.record.get("cause"))
        figures = json.loads((attempt.out / "loadgen" / "reads.json").read_text())
        self.assertEqual(figures["steady"]["commands_primary_key_scans"], 500)
        # The recorded run comes from a laptop whose timer is late: the attempt completes and is marked.
        self.assertEqual(attempt.record["instrument_verdict"], "beyond")

    def test_a_run_whose_files_disagree_fails(self):
        def change(out):
            samples = json.loads((out / "pg-counters.json").read_text())
            samples[3]["counters"]["tables"]["commands"]["n_tup_ins"] += 1
            (out / "pg-counters.json").write_text(json.dumps(samples))
        code, attempt = self.attempt(change)
        self.assertEqual(code, 1)
        self.assertIn("commands were created", attempt.record["cause"])
        self.assertFalse((attempt.out / "loadgen" / "reads.json").exists())


class SelftestCells(_Base):
    """The preregistration the self-test writes, through perfkit's own pair schedule and override checks."""

    def setUp(self):
        super().setUp()
        self.java = tr._write_images(self.tmp / "java.json")
        limits = {service: {"cpuset": "0-1", "memory": 256 * 1024**2} for service in PERFKIT.STACK_SERVICES}
        document = {"fingerprint": "f" * 64, "cpusets": {}, "limits": limits, "cells": {}, "image_ids": {
            entry["tag"]: entry["image_id"] for entry in json.loads(self.java.read_text())}}
        with mock.patch.object(hop_selftest_run, "prereg", lambda _images, _cells: copy.deepcopy(document)):
            self.document = selftest.preregistration(self.java)
        self.path, _digest = self.write_prereg(self.document)

    def overrides(self, role):
        """The overrides perfkit records for both halves, which are the ones the cell preregisters."""
        calls = []

        def measurement(label, **kwargs):
            made = PERFKIT.make_override(**dict(kwargs["override_kwargs"], kind=kwargs["kind"], image_set="java",
                                                image_envs={"control-api": ["JAVA_TOOL_OPTIONS=-Xss512k"]}))
            self.assertEqual(made["parameters"], PERFKIT._with_variant(
                PERFKIT.cell_view(self.document, role), {"variant": kwargs["variant"]}, "overrides"))
            calls.append((label, made["parameters"]))
            return 0
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = runner.cmd_pairs(self.path, role, f"p7-1-st-x-{role}-", images=self.java, image_set_a="java",
                                    image_set_b="java", measurement=measurement, kit=PERFKIT)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual([label for label, _made in calls], [f"p7-1-st-x-{role}-p0-{half}" for half in "ab"])
        return [made for _label, made in calls]

    def test_the_pair_differs_only_in_the_cache(self):
        for role in selftest.CELLS:
            off, on = self.overrides(role)
            options = [half["java_opts_append"].pop("control-api") for half in (off, on)]
            self.assertEqual(options[0].replace(selftest.CACHE + "false", selftest.CACHE + "true"), options[1])
            self.assertIn("jdk.GCHeapSummary#enabled=true", options[1])
            self.assertEqual(off, on)

    def test_the_console_cell_names_its_memory(self):
        limits = {role: self.document["cells"][role]["limits"] for role in selftest.CELLS}
        self.assertEqual(limits["reads"], self.document["limits"])
        self.assertEqual([limits["observers"][service]["memory"] // 1024**2 for service in
                          ("control-api", "gateway-a", "gateway-b", "dispatcher")], [384, 512, 512, 256])

    def test_the_cells_can_run(self):
        for role, (parameters, limits) in selftest.CELLS.items():
            cell = runner.spec_from_prereg_cell(parameters, role, limits).copy(label="p7-1-st-x", side="java")
            self.assertIsNone(cell.problem())

    def test_the_known_answers(self):
        def found(off, on):
            return {"reads": {cache: {"warmup": {"hit_rate": rates[0]}, "steady": {"hit_rate": rates[1]}}
                              for cache, rates in (("off", off), ("on", on))}}
        selftest.known_answers(found((0.0, 0.0), (0.5, 1.0)))
        for wrong in (found((0.0, 0.0), (0.0, 0.0)), found((0.5, 1.0), (0.5, 1.0)), found((0.0, 0.0), (0.5, 0.99))):
            with self.assertRaisesRegex(ValueError, "hit rates"):
                selftest.known_answers(wrong)


if __name__ == "__main__":
    unittest.main()
