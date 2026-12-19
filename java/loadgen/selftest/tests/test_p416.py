"""P4-16 rules of the loadgen runner, each with the rule whose removal makes the test fail.

No Docker: the measurement is a fake (or the real perfkit.run_pairs with a fake runner), the service watch reads a
scripted event stream (test_runner's setUp), and the scrape load runs against stub HTTP servers on loopback
addresses other than 127.0.0.1 with dynamic ports.
"""

import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

SELFTEST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SELFTEST))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner  # noqa: E402
import test_runner as tr  # noqa: E402

scrape = runner._load_scrape()
PERFKIT = runner.load_perfkit()


class _Base(unittest.TestCase):
    """test_runner.RunnerTest's fixtures (scripted service watch, scratch directory) without its tests."""

    def setUp(self):
        tr.RunnerTest.setUp(self)

    def tearDown(self):
        tr.RunnerTest.tearDown(self)

    def _layout(self):
        return tr.RunnerTest._layout(self)

    def write_prereg(self, body) -> tuple[Path, str]:
        path = self.tmp / "prereg.json"
        raw = json.dumps(body, indent=1).encode()
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()


def _cell_prereg(images: Path, cells: dict) -> dict:
    rows = json.loads(Path(images).read_text())
    return {
        "kind": "go-vs-java",
        "fingerprint": "f" * 64,
        "image_ids": {rec["tag"]: rec["image_id"] for rec in rows},
        "cpusets": {"control-api": "0-1"},
        "cells": cells,
    }


OPEN_CELL = {
    "parameters": {"mode": "open", "sessions": 100, "rate": 20, "warmup_seconds": 10, "steady_seconds": 30,
                   "timeout_ms": 10000, "pre_idle_seconds": 30, "pairs": 2, "first": "A"},
    "overrides": {"control_api_mem_limit_mib": 384, "gateway_mem_limit_mib": 512},
    "limits": {"control-api": {"memory": 384 * 1024 * 1024}},
}


class LabelTest(_Base):
    def _called(self, label, prereg=None, cell=None):
        calls = []

        def measurement(name, **kwargs):
            calls.append((name, kwargs))
            return 0

        spec = runner.AttemptSpec(label=label, side="go", mode="open", sessions=1, rate=1, warmup_seconds=1,
                                  steady_seconds=1, prereg=prereg, prereg_cell=cell)
        with contextlib.redirect_stderr(io.StringIO()):
            code = runner.execute_attempt(spec, measurement=measurement, images=self.images)
        return code, calls

    def test_prefixes(self):
        # Fails when p4-5- or p4-16- stays refused, or another prefix (p4-4-, p4-6-, none) is accepted.
        path, _digest = self.write_prereg(_cell_prereg(self.images, {"c": {"parameters": {}}}))
        for label in ("p4-3-x", "p4-16-x", "p4-5-cal-x"):
            code, calls = self._called(label)
            self.assertEqual((code, len(calls)), (0, 1), label)
        code, calls = self._called("p4-5-x", prereg=str(path), cell="c")
        self.assertEqual((code, len(calls)), (0, 1))
        for label in ("p4-4-x", "p4-6-x", "x", "p4-1-x", "p4-55x"):
            code, calls = self._called(label)
            self.assertEqual((code, calls), (2, []), label)

    def test_counted_p4_5_label_needs_prereg(self):
        # Fails when a p4-5- label other than p4-5-cal- may run without --prereg.
        code, calls = self._called("p4-5-open-p0-a")
        self.assertEqual((code, calls), (2, []))
        self.assertIn("needs --prereg", runner.label_problem("p4-5-x", None))
        self.assertIsNone(runner.label_problem("p4-5-cal-x", None))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.cmd_plan("go", "p4-5-a-", measurement=lambda *a, **k: 0, images=self.images), 2)
            self.assertEqual(runner.cmd_plan("go", "p4-4-a-", measurement=lambda *a, **k: 0, images=self.images), 2)

    def test_cell_without_prereg_and_unknown_cell_are_refused(self):
        # Fails when --cell without --prereg, or a cell missing from prereg.json, reaches the measurement.
        code, calls = self._called("p4-16-x", cell="c")
        self.assertEqual((code, calls), (2, []))
        path, _ = self.write_prereg(_cell_prereg(self.images, {"c": {"parameters": {}}}))
        code, calls = self._called("p4-16-x", prereg=str(path), cell="d")
        self.assertEqual((code, calls), (2, []))
        code, calls = self._called("p4-16-x", prereg=str(path))
        self.assertEqual((code, calls), (2, []))


class PreregCallTest(_Base):
    def test_digest_path_cell_and_preregistered_parameters_are_passed(self):
        # Fails when the runner stops reading the digest before the run, passing it as planned_digest with the path
        # and cell, or keeps label/side/cell in perf parameters.
        path, digest = self.write_prereg(_cell_prereg(self.images, {"open-100": {"parameters": {}}}))
        captured = {}

        def measurement(name, **kwargs):
            captured.update(kwargs)
            return 0

        spec = runner.AttemptSpec(label="p4-16-x-go", side="go", mode="open", cell="go-open-100", sessions=100,
                                  rate=20, warmup_seconds=10, steady_seconds=30, timeout_ms=10000,
                                  pre_idle_seconds=30, control_api_mem_limit_mib=384, prereg=str(path),
                                  prereg_cell="open-100")
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement, images=self.images), 0)
        self.assertEqual(captured["prereg_path"], str(path.resolve()))
        self.assertEqual(captured["planned_digest"], digest)
        self.assertEqual(captured["prereg_cell"], "open-100")
        self.assertEqual(captured["parameters"], {"mode": "open", "sessions": 100, "rate": 20, "warmup_seconds": 10,
                                                  "steady_seconds": 30, "timeout_ms": 10000,
                                                  "pre_idle_seconds": 30})
        self.assertEqual(captured["override_kwargs"], {"control_api_mem_limit_mib": 384})
        java = spec.copy(label="p4-16-x-java", side="java", cell="java-open-100")
        other = {}
        runner.execute_attempt(java, measurement=lambda name, **kw: other.update(kw) or 0, images=self.images)
        self.assertEqual(other["parameters"], captured["parameters"])

    def test_frozen_call_is_unchanged(self):
        # Fails when a P4-3 invocation without the new options passes a new keyword or a new parameter.
        captured = {}

        def measurement(name, **kwargs):
            captured.update(kwargs)
            return 0

        spec = runner.AttemptSpec(label="p4-3-a-go-open-100", side="go", mode="open", cell="go-open-100",
                                  sessions=100, rate=20, warmup_seconds=10, steady_seconds=30, timeout_ms=10000)
        self.assertEqual(runner.execute_attempt(spec, measurement=measurement, images=self.images), 0)
        self.assertEqual(set(captured), {"side", "kind", "device_side", "override_kwargs", "parameters", "images",
                                         "root", "measure"})
        self.assertEqual(captured["parameters"], {"label": "p4-3-a-go-open-100", "side": "go", "mode": "open",
                                                  "cell": "go-open-100", "sessions": 100, "rate": 20,
                                                  "warmup_seconds": 10, "steady_seconds": 30, "timeout_ms": 10000})
        self.assertIsNone(captured["override_kwargs"])

    def test_control_api_memory_option_reaches_the_override(self):
        # Fails when --control-api-mem-limit-mib is not handed to perfkit's override, alone or with the gateway key.
        seen = []
        for gateway, control in ((None, 384), (512, 384), (512, None)):
            spec = runner.AttemptSpec(label="p4-16-m", side="java", mode="idle", sessions=1, duration_seconds=1,
                                      gateway_mem_limit_mib=gateway, control_api_mem_limit_mib=control)
            runner.execute_attempt(spec, measurement=lambda name, **kw: seen.append(kw["override_kwargs"]) or 0,
                                   images=self.images)
        self.assertEqual(seen, [{"control_api_mem_limit_mib": 384},
                                {"gateway_mem_limit_mib": 512, "control_api_mem_limit_mib": 384},
                                {"gateway_mem_limit_mib": 512}])
        bad = runner.AttemptSpec(label="p4-16-m", side="java", mode="idle", sessions=1, duration_seconds=1,
                                 control_api_mem_limit_mib=0)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.execute_attempt(bad, measurement=lambda *a, **k: 0, images=self.images), 2)

    def test_measure_keeps_perfkits_parameters(self):
        # Fails when _measure_body writes the runner's record over the parameters perfkit compared.
        root = self._layout()
        attempt = tr.FakeAttempt(root / "build" / "perf" / "p4-16-keep")
        compared = {"mode": "idle", "sessions": 0, "duration_seconds": 0.2}
        attempt.record["parameters"] = dict(compared)
        tag_ids = {"fleetrelay-control-api-go": "sha256:control-api-go"}
        attempt.record["image_ids"] = dict(tag_ids)
        spec = runner.AttemptSpec(label="p4-16-keep", side="go", mode="idle", sessions=0, duration_seconds=0.2,
                                  prereg="p", prereg_cell="idle-0", cell="idle-0")
        runner.repo_root = lambda: root
        code = runner.run_measure(spec, attempt, _records(), root, self.images)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        self.assertEqual(attempt.record["parameters"], compared)
        self.assertEqual(attempt.record["image_ids"], tag_ids)
        self.assertEqual(attempt.record["service_image_ids"]["gateway-a"], "sha256:gateway-a")
        self.assertEqual(attempt.record["loadgen_parameters"]["label"], "p4-16-keep")
        self.assertEqual(attempt.record["loadgen_parameters"]["cell"], "idle-0")
        frozen = tr.FakeAttempt(root / "build" / "perf" / "p4-16-frozen")
        frozen.record["parameters"] = dict(compared)
        runner.run_measure(spec.copy(prereg=None, label="p4-16-frozen"), frozen, _records(), root, self.images)
        self.assertEqual(frozen.record["parameters"]["label"], "p4-16-frozen")
        self.assertNotIn("loadgen_parameters", frozen.record)
        self.assertEqual(frozen.record["image_ids"]["gateway-a"], "sha256:gateway-a")
        self.assertNotIn("service_image_ids", frozen.record)


def _records(address="10.0.0", dispatcher=True):
    rows = tr._records()
    if dispatcher:
        rows["dispatcher"] = {"address": f"{address}.5", "image_id": "sha256:dispatcher",
                              "container_id": "c-dispatcher", "name": "dispatcher"}
    return rows


class PairsTest(_Base):
    """``pairs`` through the real perfkit.run_pairs with a fake per-run measurement."""

    def setUp(self):
        super().setUp()
        self.calls = []
        self.cells = {"open-100": copy.deepcopy(OPEN_CELL)}
        self.prereg, self.digest = self.write_prereg(_cell_prereg(self.images, self.cells))

    def measurement(self, label, **kwargs):
        self.calls.append((label, kwargs))
        return 0

    def run_pairs(self, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return runner.cmd_pairs(self.prereg, kwargs.pop("cell", "open-100"), kwargs.pop("prefix", "p4-16-pr-"),
                                    images=self.images, measurement=kwargs.pop("measurement", self.measurement),
                                    kit=PERFKIT, **kwargs)

    def test_both_halves_carry_identical_preregistered_values_in_ab_ba_order(self):
        # Fails when the halves differ in anything but the image set (check_pair on what perfkit receives), when
        # the digest is not the one read before pair 0, or when the order is not AB/BA.
        self.assertEqual(self.run_pairs(), 0)
        self.assertEqual([(label, kw["side"]) for label, kw in self.calls], [
            ("p4-16-pr-p0-a", "go"), ("p4-16-pr-p0-b", "java"), ("p4-16-pr-p1-b", "java"), ("p4-16-pr-p1-a", "go")])
        for _label, kw in self.calls:
            self.assertEqual(kw["parameters"], OPEN_CELL["parameters"])
            self.assertEqual(kw["override_kwargs"], OPEN_CELL["overrides"])
            self.assertEqual(kw["prereg_cell"], "open-100")
            self.assertEqual(kw["planned_digest"], self.digest)
            self.assertEqual(kw["images_id"], str(self.images.resolve()))
        runs = {}
        for label, kw in self.calls:
            runs[label] = {"image_set": kw["side"], "overrides": kw["override_kwargs"], "parameters": kw["parameters"],
                           "device_side": kw["device_side"]}
        PERFKIT.check_pair(runs["p4-16-pr-p0-a"], runs["p4-16-pr-p0-b"], {"kind": "go-vs-java"})
        drift = dict(runs["p4-16-pr-p0-b"], parameters=dict(runs["p4-16-pr-p0-b"]["parameters"], side="java"))
        with self.assertRaises(PERFKIT.CheckFailed):
            PERFKIT.check_pair(runs["p4-16-pr-p0-a"], drift, {"kind": "go-vs-java"})

    def test_digest_is_read_once_before_the_schedule(self):
        # Fails when a prereg.json rewritten during the schedule changes the digest later halves carry.
        def measurement(label, **kwargs):
            self.calls.append((label, kwargs))
            self.prereg.write_text(self.prereg.read_text() + " ")
            return 0

        self.run_pairs(measurement=measurement)
        self.assertEqual({kw["planned_digest"] for _label, kw in self.calls}, {self.digest})

    def test_a_prereg_changed_between_the_runners_read_and_run_pairs_refuses_every_half(self):
        # Fails when the halves may run although the spec they measure came from another prereg.json.
        real = PERFKIT.read_prereg

        def changed(path):
            Path(path).write_text(Path(path).read_text() + " ")
            return real(path)

        PERFKIT.read_prereg = changed
        try:
            self.assertEqual(self.run_pairs(), 1)
        finally:
            PERFKIT.read_prereg = real
        self.assertEqual(self.calls, [])

    def test_plan_with_prereg_names_the_side_free_cell_and_the_same_parameters(self):
        # Fails when plan --prereg does not hand perfkit the prereg path, digest and the side-free cell name, or
        # the two sides' parameters differ.
        cells = {name.replace("{side}-", ""): {"parameters": {}}
                 for name in (cell["name"] for cell in json.loads(runner.plan_file().read_text())["cells"])}
        path, digest = self.write_prereg(_cell_prereg(self.images, cells))
        seen = {}
        for side in ("go", "java"):
            def measurement(label, **kwargs):
                seen[label] = kwargs
                return 0
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(runner.cmd_plan(side, "p4-16-pl-", measurement=measurement, images=self.images,
                                                 cells=[f"{side}-open-1000"], prereg=str(path)), 0)
        go, java = seen["p4-16-pl-go-open-1000"], seen["p4-16-pl-java-open-1000"]
        self.assertEqual((go["prereg_cell"], go["planned_digest"]), ("open-1000", digest))
        self.assertEqual(go["parameters"], java["parameters"])
        self.assertNotIn("label", go["parameters"])
        self.assertEqual(go["override_kwargs"], {"gateway_mem_limit_mib": 2048})

    def _plan_cells(self):
        names = [cell["name"] for cell in json.loads(runner.plan_file().read_text())["cells"]]
        return names, {name.replace("{side}-", ""): {"parameters": {}} for name in names}

    def test_plan_reads_the_digest_once_and_a_changed_file_refuses_the_later_cells(self):
        # Fails when plan --prereg reads prereg.json again for a later cell (contract item 2: once, before the first
        # run), so a file rewritten during the schedule would be compared and measured with its new digest. The fake
        # measurement applies perfkit's rule: a file whose digest is not the planned one is refused before compose.
        names, cells = self._plan_cells()
        path, digest = self.write_prereg(_cell_prereg(self.images, cells))
        seen, measured = [], []

        def measurement(label, **kwargs):
            seen.append((label, kwargs["planned_digest"]))
            if hashlib.sha256(path.read_bytes()).hexdigest() != kwargs["planned_digest"]:
                return 2
            measured.append(label)
            path.write_text(path.read_text() + " ")
            return 0

        chosen = [name.replace("{side}", "go") for name in names][:3]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = runner.cmd_plan("go", "p4-16-pl-", measurement=measurement, images=self.images, cells=chosen,
                                   prereg=str(path))
        self.assertEqual(code, 1)
        self.assertEqual([digest_seen for _label, digest_seen in seen], [digest] * 3)
        self.assertEqual(measured, ["p4-16-pl-" + chosen[0]])

    def test_plan_checks_every_cell_before_the_first_run(self):
        # Fails when a plan cell missing from prereg.json is found only when its turn comes, after earlier cells ran.
        names, cells = self._plan_cells()
        chosen = [name.replace("{side}", "go") for name in names][:3]
        cells.pop(runner.plan_prereg_cell({"name": names[2]}))
        path, _digest = self.write_prereg(_cell_prereg(self.images, cells))
        calls = []
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = runner.cmd_plan("go", "p4-16-pl-", measurement=lambda label, **kw: calls.append(label) or 0,
                                   images=self.images, cells=chosen, prereg=str(path))
        self.assertEqual((code, calls), (2, []))

    def test_single_pair_repeat_records_its_index_and_order(self):
        # Fails when --only-pair is dropped on the way to run_pairs (pair 0's order and index would be used).
        self.assertEqual(self.run_pairs(prefix="p4-16-pr-t2-", only_pairs=[1]), 0)
        self.assertEqual([(label, kw["side"], kw["pair"], kw["n"]) for label, kw in self.calls], [
            ("p4-16-pr-t2-p1-b", "java", 1, 2), ("p4-16-pr-t2-p1-a", "go", 1, 2)])

    def test_a_failed_or_raising_half_does_not_stop_the_schedule(self):
        # Fails when a failed or raising half stops the later halves and pairs.
        def measurement(label, **kwargs):
            self.calls.append((label, kwargs))
            if label.endswith("p0-a"):
                raise RuntimeError("boom")
            if label.endswith("p1-b"):
                return 1
            return 0

        self.assertEqual(self.run_pairs(measurement=measurement), 1)
        self.assertEqual(len(self.calls), 4)

    def test_measure_uses_the_side_and_pair_perfkit_recorded(self):
        # Fails when the pair's measure callback does not take label, side and pair from the attempt, so a Java
        # half would measure as Go or the scrape order would ignore the pair's parity.
        seen = []
        real = runner.run_measure

        def fake_measure(spec, attempt, records, root, images_path):
            seen.append((spec.label, spec.side, spec.pair, spec.prereg_cell))
            return 0

        def measurement(label, **kwargs):
            attempt = tr.FakeAttempt(self.tmp / "attempts" / label)
            attempt.label = label
            attempt.record.update(side=kwargs["side"], pair=kwargs["pair"])
            return kwargs["measure"](attempt, {})

        runner.run_measure = fake_measure
        try:
            self.assertEqual(self.run_pairs(measurement=measurement, only_pairs=[1]), 0)
        finally:
            runner.run_measure = real
        self.assertEqual(seen, [("p4-16-pr-p1-b", "java", 1, "open-100"), ("p4-16-pr-p1-a", "go", 1, "open-100")])

    def test_refusals_start_nothing(self):
        # Fails when an unknown cell parameter, a cell missing from prereg.json, a non go-vs-java prereg or a bad
        # label prefix reaches a run.
        bad = copy.deepcopy(self.cells)
        bad["open-100"]["parameters"]["warmup"] = 10
        self.prereg, _ = self.write_prereg(_cell_prereg(self.images, bad))
        self.assertEqual(self.run_pairs(), 2)
        self.prereg, _ = self.write_prereg(_cell_prereg(self.images, self.cells))
        self.assertEqual(self.run_pairs(cell="idle-0"), 2)
        self.assertEqual(self.run_pairs(prefix="p4-4-x-"), 2)
        aa = _cell_prereg(self.images, self.cells)
        aa["kind"] = "aa"
        self.prereg, _ = self.write_prereg(aa)
        self.assertEqual(self.run_pairs(), 2)
        self.assertEqual(self.calls, [])

    def test_cell_parameters_round_trip(self):
        # Fails when a cell parameter the runner does not use is silently dropped.
        spec = runner.spec_from_prereg_cell(OPEN_CELL["parameters"], "open-100", OPEN_CELL["overrides"])
        self.assertEqual(spec.pre_idle_seconds, 30)
        self.assertEqual(spec.control_api_mem_limit_mib, 384)
        self.assertEqual(spec.prereg_parameters(),
                         {k: v for k, v in OPEN_CELL["parameters"].items() if k not in ("pairs", "first")})
        with self.assertRaisesRegex(ValueError, "not a loadgen runner parameter"):
            runner.spec_from_prereg_cell(dict(OPEN_CELL["parameters"], cell="x"), "c", {})
        with self.assertRaisesRegex(ValueError, "no mode"):
            runner.spec_from_prereg_cell({"sessions": 1}, "c", {})


class _FakeProc:
    def __init__(self, code=0):
        self.pid = os.getpid()
        self.code = code
        self.timeouts = []

    def wait(self, timeout=None):
        self.timeouts.append(timeout)
        return self.code


class HoldAndPreIdleTest(_Base):
    def test_idle_zero_starts_no_load_generator_and_holds(self):
        # Fails when idle with 0 sessions spawns the load generator, or the hold is shorter than its duration or
        # leaves no hold.json on the samplers' clock.
        root = self._layout()
        runner.repo_root = lambda: root

        def spawn(*_args, **_kwargs):
            raise AssertionError("the load generator was started")

        runner.spawn_loadgen = spawn
        attempt = tr.FakeAttempt(root / "build" / "perf" / "p4-16-idle0")
        spec = runner.AttemptSpec(label="p4-16-idle0", side="java", mode="idle", sessions=0, duration_seconds=0.5)
        before = time.monotonic_ns()
        code = runner.run_measure(spec, attempt, _records(), root, self.images)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        hold = json.loads((attempt.out / "hold" / "hold.json").read_text())
        self.assertEqual((hold["mode"], hold["sessions"]), ("idle", 0))
        self.assertGreaterEqual(hold["hold_until_ns"] - hold["hold_from_ns"], 500_000_000)
        self.assertGreaterEqual(hold["hold_from_ns"], before)
        self.assertIsNone(attempt.record["loadgen_argv"])
        self.assertNotIn("loadgen_exit_code", attempt.record)
        self.assertFalse((attempt.out / "loadgen").exists())
        self.assertTrue((attempt.out / "services" / "events.jsonl").is_file())
        conn = (attempt.out / "hold" / "conn.csv").read_text().splitlines()
        self.assertGreaterEqual(len(conn), 2)
        self.assertLessEqual(int(conn[1].split(",")[0]), hold["hold_from_ns"])

    def test_a_service_event_fails_the_hold(self):
        # Fails when a hold passes although the service records show an event.
        root = self._layout()
        runner.repo_root = lambda: root
        self.service_events = [{"Type": "container", "Action": "die", "timeNano": 5,
                                "Actor": {"ID": "c", "Attributes": {"com.docker.compose.service": "control-api",
                                                                   "exitCode": "137"}}}]
        attempt = tr.FakeAttempt(root / "build" / "perf" / "p4-16-idle0-ev")
        spec = runner.AttemptSpec(label="p4-16-idle0-ev", side="java", mode="idle", sessions=0, duration_seconds=0.2)
        self.assertEqual(runner.run_measure(spec, attempt, _records(), root, self.images), 1)
        self.assertIn("service event during the hold", attempt.record["cause"])

    def test_a_restart_or_an_oom_kill_fails_the_hold(self):
        # Fails when a hold passes although the service records show a restart or an OOM kill without an event
        # (package doc, M7: no event, restart or OOM kill).
        root = self._layout()
        runner.repo_root = lambda: root
        records = _records()
        container = records["control-api"]["container_id"]
        cases = (({"restart_count": 1, "oom_killed": False, "status": "running", "exit_code": 0}, "restart_count 1"),
                 ({"restart_count": 0, "oom_killed": True, "status": "running", "exit_code": 0}, "OOM-killed"))
        for n, (state, note) in enumerate(cases):
            self.inspected = {container: state}
            attempt = tr.FakeAttempt(root / "build" / "perf" / f"p4-16-idle0-st{n}")
            spec = runner.AttemptSpec(label=f"p4-16-idle0-st{n}", side="java", mode="idle", sessions=0,
                                      duration_seconds=0.2)
            self.assertEqual(runner.run_measure(spec, attempt, records, root, self.images), 1, note)
            self.assertIn("service event during the hold", attempt.record["cause"])
            self.assertIn(note, attempt.record["cause"])

    def test_pre_idle_window_precedes_the_load(self):
        # Fails when the load generator starts before the pre-load idle window ends, or when the service records
        # and the connection sampler start only after it.
        root = self._layout()
        runner.repo_root = lambda: root
        spawned = []

        def spawn(argv, *, cwd, env, stdout, preexec_fn):
            spawned.append(time.monotonic_ns())
            out = Path(cwd) / argv[argv.index("--output") + 1]
            for name in tr.SYNTHETIC.iterdir():
                if name.is_file():
                    shutil.copy(name, out / name.name)
            return _FakeProc(0)

        procs = []

        def spawn_kept(*args, **kwargs):
            procs.append(spawn(*args, **kwargs))
            return procs[-1]

        runner.spawn_loadgen = spawn_kept
        attempt = tr.FakeAttempt(root / "build" / "perf" / "p4-16-pre")
        spec = runner.AttemptSpec(label="p4-16-pre", side="go", mode="open", cell="c", sessions=2, rate=1,
                                  warmup_seconds=0, steady_seconds=0, timeout_ms=10000, pre_idle_seconds=0.6)
        code = runner.run_measure(spec, attempt, _records(), root, self.images)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        pre = attempt.record["pre_idle"]
        self.assertGreaterEqual(pre["until_ns"] - pre["from_ns"], 600_000_000)
        self.assertEqual(len(spawned), 1)
        self.assertGreaterEqual(spawned[0], pre["until_ns"])
        conn = (attempt.out / "loadgen" / "conn.csv").read_text().splitlines()
        self.assertLessEqual(int(conn[1].split(",")[0]), pre["from_ns"])
        self.assertEqual(runner.wall_limit(spec), 0 + 0 + 120 + 0.2 + 0.6)
        # The limit grows by the pre-idle window once (item 8): the wait after the hold gets what is left of it.
        waited = procs[0].timeouts[0]
        self.assertLessEqual(waited, runner.wall_limit(spec) - 0.6 + 0.01)
        self.assertGreater(waited, runner.wall_limit(spec) - 0.6 - 0.5)

    def test_default_keeps_the_frozen_order(self):
        # Fails when a run without --pre-idle-seconds records a pre-idle window or waits before the load.
        root = self._layout()
        runner.repo_root = lambda: root
        spawned = []

        def spawn(argv, *, cwd, env, stdout, preexec_fn):
            spawned.append(time.monotonic_ns())
            out = Path(cwd) / argv[argv.index("--output") + 1]
            for name in tr.SYNTHETIC.iterdir():
                if name.is_file():
                    shutil.copy(name, out / name.name)
            return _FakeProc(0)

        runner.spawn_loadgen = spawn
        attempt = tr.FakeAttempt(root / "build" / "perf" / "p4-16-nopre")
        spec = runner.AttemptSpec(label="p4-16-nopre", side="go", mode="open", cell="c", sessions=2, rate=1,
                                  warmup_seconds=0, steady_seconds=0, timeout_ms=10000)
        start = time.monotonic_ns()
        self.assertEqual(runner.run_measure(spec, attempt, _records(), root, self.images), 0)
        self.assertNotIn("pre_idle", attempt.record)
        self.assertLess(spawned[0] - start, 500_000_000)
        self.assertEqual(sorted(attempt.record["parameters"]), ["cell", "label", "mode", "rate", "sessions", "side",
                                                               "steady_seconds", "timeout_ms", "warmup_seconds"])


class _Stub(BaseHTTPRequestHandler):
    slow = 0.0

    def do_GET(self):  # noqa: N802
        if self.path == "/metrics" and self.slow:
            time.sleep(self.slow)
        body = b"ok\n" * (10 if self.path == "/metrics" else 1)
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class ScrapeTest(_Base):
    def _servers(self, slow=0.0):
        handler = type("Stub", (_Stub,), {"slow": slow})
        services = []
        for name in ("dispatcher", "gateway-a", "gateway-b"):
            server = ThreadingHTTPServer(("127.0.0.2", 0), handler)
            server.daemon_threads = True
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            services.append((name, server.server_address[1]))
        return services

    def test_schedule_is_a_fixed_grid_inside_the_scrape_window(self):
        # Fails when a due time leaves the scrape window, endpoints share no common grid, or the count is not
        # rate x window per endpoint.
        plan = scrape.windows(1_000_000_000, 2, 3, "scrape-first")
        self.assertEqual(plan["scrape"], {"from_ns": 1_000_000_000, "until_ns": 3_000_000_000})
        self.assertEqual(plan["control"], {"from_ns": 6_000_000_000, "until_ns": 8_000_000_000})
        rows = scrape.schedule(["a", "b"], 20, 2, plan["scrape"])
        self.assertEqual(len(rows), 80)
        for index in (0, 1):
            due = [d for d, e in rows if e == index]
            self.assertEqual(len(due), 40)
            self.assertEqual({b - a for a, b in zip(due, due[1:])}, {50_000_000})
        self.assertEqual(scrape.order_for_pair("control-first", 0), "control-first")
        self.assertEqual(scrape.order_for_pair("control-first", 1), "scrape-first")
        self.assertEqual(scrape.order_for_pair("scrape-first", None), "scrape-first")
        with self.assertRaises(ValueError):
            scrape.per_endpoint(3, 0.5)

    def test_slow_responses_do_not_move_the_grid(self):
        # Fails when the sender waits for a response before the next due request (closed loop): with 0.3 s
        # responses at 10/s a closed-loop sender would send about a third of the requests late.
        out = self.tmp / "direct"
        calls = []

        def slow_get(url, timeout):
            calls.append(url)
            time.sleep(0.3)
            return 200, 3, ""

        spec = {"out": str(out), "endpoints": [{"name": "x/metrics", "url": "http://10.0.0.9:1/metrics"}],
                "rate_per_endpoint": 10, "window_seconds": 1, "settle_seconds": 2, "order": "control-first"}
        self.assertEqual(scrape.run(spec, getter=slow_get), 0)
        # 100 ms, not P4-3's 5 ms: this test runs inside mvn verify on a loaded host. A closed-loop sender
        # would lag by up to 2.7 s here.
        summary = scrape.summarize(out, endpoints=["x/metrics"], rate=10, window_s=1, lag_limit_ns=100_000_000)
        self.assertEqual(summary["requests_per_endpoint"], {"x/metrics": 10})
        self.assertEqual(summary["requests_in_control_window"], 0)
        self.assertLess(summary["lag_ns"]["p99"], 100_000_000, summary)
        self.assertEqual(summary["problems"], [])

    def _scrape_attempt(self, label, spawn=None):
        """A scrape attempt of the runner against three stub servers; ``spawn`` wraps runner.spawn_scrape."""
        services = self._servers(slow=0.2)
        # Restore the module's own value, not a copy of it, so a test that runs later still sees what runner.py says.
        self.addCleanup(setattr, runner, "SCRAPE_SERVICES", runner.SCRAPE_SERVICES)
        runner.SCRAPE_SERVICES = tuple(services)
        root = self._layout()
        runner.repo_root = lambda: root
        real_limit = runner.scrape_lag_limit_ns
        runner.scrape_lag_limit_ns = lambda _checker: 200_000_000
        self.addCleanup(setattr, runner, "scrape_lag_limit_ns", real_limit)
        real_spawn = runner.spawn_scrape
        self.spawned = []

        def recording(argv, **kwargs):
            self.spawned.append(kwargs)
            return (spawn or real_spawn)(argv, **kwargs)

        runner.spawn_scrape = recording
        self.addCleanup(setattr, runner, "spawn_scrape", real_spawn)
        records = _records(address="127.0.0", dispatcher=True)
        for name in ("dispatcher", "gateway-a", "gateway-b"):
            records[name]["address"] = "127.0.0.2"
        attempt = tr.FakeAttempt(root / "build" / "perf" / label)
        spec = runner.AttemptSpec(label=label, side="go", mode="scrape", scrape_rate_per_endpoint=10,
                                  window_seconds=1, settle_seconds=2, scrape_order="control-first", pair=1)
        return runner.run_measure(spec, attempt, records, root, self.images), attempt

    def test_the_sender_is_pinned_to_the_load_generators_cpus(self):
        # Fails when the scrape sender is started without the load generator's pinning (item 9), or when a sender
        # that ran on other CPUs passes: windows.json records the affinity the process had and the runner checks it.
        code, attempt = self._scrape_attempt("p4-16-scrape-pin")
        self.assertEqual(code, 0, attempt.record.get("cause"))
        self.assertIs(self.spawned[0]["preexec_fn"], runner.pin_loadgen)
        windows = json.loads((attempt.out / "scrape" / "windows.json").read_text())
        self.assertEqual(windows["cpu_affinity"], sorted(runner.PIN_CPUS))
        self.assertEqual(attempt.record["scrape_summary"]["cpu_affinity"], sorted(runner.PIN_CPUS))
        allowed = os.sched_getaffinity(0)
        other = sorted(allowed - set(runner.PIN_CPUS))[:2] or runner.PIN_CPUS[:1]
        if len(allowed) == 1:
            # One legal affinity mask. Inject the mismatch on the expected
            # side and still verify the actual child mask was rejected.
            self.addCleanup(setattr, runner, "PIN_CPUS", runner.PIN_CPUS)
            runner.PIN_CPUS = [other[0] + 1]

        def elsewhere(argv, **kwargs):
            return runner.spawn_loadgen(argv, **dict(kwargs, preexec_fn=lambda: os.sched_setaffinity(0, other)))

        code, attempt = self._scrape_attempt("p4-16-scrape-unpinned", spawn=elsewhere)
        self.assertEqual(code, 1)
        self.assertIn("not the load generator's", attempt.record["cause"])

    def test_a_scrape_over_its_wall_limit_fails(self):
        # Fails when a scrape attempt that ran into its wall-clock limit passes because its files look complete.
        signals = []
        real_signal = runner._signal_group
        runner._signal_group = lambda pid, sig: signals.append(sig)
        self.addCleanup(setattr, runner, "_signal_group", real_signal)

        class Late:
            def __init__(self, proc):
                self.proc, self.pid, self.first = proc, proc.pid, True

            def wait(self, timeout=None):
                code = self.proc.wait()
                if self.first:
                    self.first = False
                    raise subprocess.TimeoutExpired("scrape", timeout)
                return code

        code, attempt = self._scrape_attempt(
            "p4-16-scrape-late", spawn=lambda argv, **kwargs: Late(runner.spawn_loadgen(argv, **kwargs)))
        self.assertEqual(code, 1)
        self.assertIn("wall-clock limit exceeded", attempt.record["cause"])
        self.assertEqual(signals[:1], [15])

    def test_scraped_endpoints_are_the_dispatcher_and_gateways_and_not_control_api(self):
        # Fails when control-api is scraped (item 9, AM2 rule 6), a gateway or the dispatcher is left out, or a
        # service is reached on another port than its health/metrics port.
        self.assertEqual(runner.SCRAPE_SERVICES, (("dispatcher", 8082), ("gateway-a", 8081), ("gateway-b", 8081)))
        records = _records()
        self.assertIn("control-api", records)
        endpoints = runner.scrape_endpoints(records)
        self.assertEqual([(row["name"], row["url"]) for row in endpoints], [
            ("dispatcher/metrics", "http://10.0.0.5:8082/metrics"), ("dispatcher/readyz", "http://10.0.0.5:8082/readyz"),
            ("gateway-a/metrics", "http://10.0.0.1:8081/metrics"), ("gateway-a/readyz", "http://10.0.0.1:8081/readyz"),
            ("gateway-b/metrics", "http://10.0.0.2:8081/metrics"), ("gateway-b/readyz", "http://10.0.0.2:8081/readyz"),
        ])

    def _in_thread(self, call, wait_s):
        box = {}
        thread = threading.Thread(target=lambda: box.update(result=call()), daemon=True)
        start = time.monotonic()
        thread.start()
        thread.join(wait_s)
        return box.get("result"), time.monotonic() - start, thread.is_alive()

    def _drip(self, head: bytes) -> str:
        """A server that sends ``head``, then one body byte every 0.1 s for 0.5 s, then nothing for 2.5 s before it
        closes; returns its URL."""
        listener = socket.socket()
        listener.bind(("127.0.0.2", 0))
        listener.listen(4)
        self.addCleanup(listener.close)

        def drip():
            conn, _ = listener.accept()
            with conn:
                conn.recv(65536)
                conn.sendall(head)
                for _ in range(5):
                    time.sleep(0.1)
                    try:
                        conn.sendall(b"x")
                    except OSError:
                        return
                time.sleep(2.5)

        threading.Thread(target=drip, daemon=True).start()
        return f"http://127.0.0.2:{listener.getsockname()[1]}/metrics"

    def test_a_request_has_one_deadline_for_the_whole_exchange(self):
        # Fails when the request timeout bounds one socket operation instead of the whole request: the read that
        # starts after the last byte (0.5 s) would wait a full 0.6 s more, so a "0.6 s" request would end at about
        # 1.1 s. Both a Content-Length body and a close-delimited one must end at the deadline as a TimeoutError.
        for head in (b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n", b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"):
            url = self._drip(head)
            result, elapsed, alive = self._in_thread(lambda: scrape.get(url, 0.6), 6)
            self.assertFalse(alive, head)
            self.assertEqual(result, ("", 0, scrape.DEADLINE_ERROR), head)
            self.assertLess(elapsed, 0.85, head)

    def test_a_connect_that_never_completes_is_bounded(self):
        # Fails when the connection is opened without a timeout: a listener whose accept queue is full drops the
        # SYN, and such a connect would wait for the kernel's retries (minutes).
        listener = socket.socket()
        listener.bind(("127.0.0.2", 0))
        listener.listen(0)
        self.addCleanup(listener.close)
        address = listener.getsockname()
        fillers = []
        for _ in range(4):
            filler = socket.socket()
            filler.setblocking(False)
            filler.connect_ex(address)
            fillers.append(filler)
            self.addCleanup(filler.close)
        time.sleep(0.1)
        result, elapsed, alive = self._in_thread(lambda: scrape.get(f"http://{address[0]}:{address[1]}/m", 0.5), 4)
        self.assertFalse(alive, "the request did not end")
        self.assertEqual(result[:2], ("", 0))
        self.assertLess(elapsed, 1.5)

    def test_an_incomplete_sender_fails(self):
        # Fails when a sender that did not finish (a worker still running, a result missing) passes on its files.
        out = self.tmp / "incomplete"
        out.mkdir()
        windows = {"order": "control-first", "complete": True, "cpu_affinity": [20, 21],
                   "control": {"from_ns": 0, "until_ns": 1_000_000_000, "seen_until_ns": 1_000_000_000},
                   "scrape": {"from_ns": 3_000_000_000, "until_ns": 4_000_000_000, "seen_until_ns": 4_000_000_000}}
        import csv
        import gzip
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(scrape.FIELDS)
        for i in range(10):
            due = 3_000_000_000 + i * 100_000_000
            writer.writerow(["a/metrics", due, due + 100_000, due + 2_000_000, 200, 3, ""])
        (out / "requests.csv.gz").write_bytes(gzip.compress(buffer.getvalue().encode()))

        def problems(**changes):
            (out / "windows.json").write_text(json.dumps(dict(windows, **changes)))
            return scrape.summarize(out, endpoints=["a/metrics"], rate=10, window_s=1, lag_limit_ns=5_000_000,
                                    cpus=[21, 20])["problems"]

        self.assertEqual(problems(), [])
        self.assertEqual(problems(complete=False), ["the scrape sender did not complete"])
        self.assertEqual(len(problems(cpu_affinity=[0, 1])), 1)
        self.assertEqual(len(problems(cpu_affinity=None)), 1)

    def test_runner_scrape_attempt_against_stub_servers(self):
        # Fails when the scrape attempt does not reach all six endpoints at rate x window each, sends inside the
        # control window, records windows in another order than the pair's parity, or reports no sender lag.
        services = self._servers(slow=0.2)
        # Restore the module's own value, not a copy of it, so a test that runs later still sees what runner.py says.
        self.addCleanup(setattr, runner, "SCRAPE_SERVICES", runner.SCRAPE_SERVICES)
        runner.SCRAPE_SERVICES = tuple(services)
        root = self._layout()
        runner.repo_root = lambda: root
        # The lag limit is P4-3's 5 ms in a real attempt; inside mvn verify on a loaded host this test checks the
        # schedule, not the host, so it allows 200 ms.
        real_limit = runner.scrape_lag_limit_ns
        runner.scrape_lag_limit_ns = lambda _checker: 200_000_000
        self.addCleanup(setattr, runner, "scrape_lag_limit_ns", real_limit)
        records = _records(address="127.0.0", dispatcher=True)
        for name in ("dispatcher", "gateway-a", "gateway-b"):
            records[name]["address"] = "127.0.0.2"
        attempt = tr.FakeAttempt(root / "build" / "perf" / "p4-16-scrape")
        spec = runner.AttemptSpec(label="p4-16-scrape", side="go", mode="scrape", scrape_rate_per_endpoint=10,
                                  window_seconds=1, settle_seconds=2, scrape_order="control-first", pair=1)
        code = runner.run_measure(spec, attempt, records, root, self.images)
        self.assertEqual(code, 0, attempt.record.get("cause"))
        windows = json.loads((attempt.out / "scrape" / "windows.json").read_text())
        self.assertEqual(windows["order"], "scrape-first")
        self.assertLess(windows["scrape"]["until_ns"], windows["control"]["from_ns"])
        rows = scrape.read_requests(attempt.out / "scrape" / "requests.csv.gz")
        names = sorted({row["endpoint"] for row in rows})
        self.assertEqual(names, ["dispatcher/metrics", "dispatcher/readyz", "gateway-a/metrics", "gateway-a/readyz",
                                 "gateway-b/metrics", "gateway-b/readyz"])
        for name in names:
            self.assertEqual(sum(1 for row in rows if row["endpoint"] == name), 10)
        for row in rows:
            self.assertTrue(windows["scrape"]["from_ns"] <= row["intended_ns"] < windows["scrape"]["until_ns"])
            self.assertLess(row["done_ns"], windows["control"]["from_ns"])
            self.assertEqual(row["status"], 200)
        self.assertIsNotNone(attempt.record["scrape_summary"]["lag_ns"]["p99"])
        self.assertEqual(attempt.record["instrument_verdict"], "within")
        self.assertIsNone(attempt.record["loadgen_argv"])

    def test_lag_cut_window_and_control_requests_fail(self):
        # Fails when a sender lag above P4-3's limit, a window cut short or a request in the control window passes.
        out = self.tmp / "bad"
        out.mkdir()
        windows = {"order": "control-first", "complete": True,
                   "control": {"from_ns": 0, "until_ns": 1_000_000_000, "seen_until_ns": 1_000_000_000},
                   "scrape": {"from_ns": 3_000_000_000, "until_ns": 4_000_000_000, "seen_until_ns": 3_500_000_000}}
        (out / "windows.json").write_text(json.dumps(windows))
        import csv
        import gzip
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(scrape.FIELDS)
        for i in range(10):
            due = 3_000_000_000 + i * 100_000_000
            writer.writerow(["a/metrics", due, due + 9_000_000, due + 10_000_000, 200, 3, ""])
        writer.writerow(["a/metrics", 3_000_000_000, 500_000_000, 600_000_000, "", 0, "timeout"])
        (out / "requests.csv.gz").write_bytes(gzip.compress(buffer.getvalue().encode()))
        summary = scrape.summarize(out, endpoints=["a/metrics"], rate=10, window_s=1, lag_limit_ns=5_000_000)
        text = "; ".join(summary["problems"])
        self.assertIn("lag p99", text)
        self.assertIn("scrape window was cut short", text)
        self.assertIn("overlap the control window", text)
        self.assertIn("11 requests, expected 10", text)
        self.assertEqual(summary["errors_per_endpoint"], {"a/metrics": 1})

    def test_the_real_lag_limit_is_p4_3s(self):
        # Fails when the scrape sender's lag limit is not P4-3's load generator limit (5 ms).
        self.assertEqual(runner.scrape_lag_limit_ns(runner.load_checker()), 5_000_000)

    def test_published_port_address_and_bad_settle_are_refused(self):
        # Fails when a scrape endpoint may be a published host address, or settle shorter than twice the request
        # timeout (a request could run into the control window) is accepted.
        records = _records()
        records["dispatcher"]["address"] = "127.0.0.1"
        with self.assertRaisesRegex(RuntimeError, "published host address"):
            runner.scrape_endpoints(records)
        spec = runner.AttemptSpec(label="p4-16-s", side="go", mode="scrape", scrape_rate_per_endpoint=20,
                                  window_seconds=120, settle_seconds=1, scrape_order="control-first")
        self.assertIn("settle_seconds", spec.problem())
        self.assertIsNone(spec.copy(settle_seconds=10).problem())
        self.assertIn("scrape_order", spec.copy(settle_seconds=10, scrape_order="x").problem())


if __name__ == "__main__":
    unittest.main()
