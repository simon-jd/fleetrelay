"""P5-15 scope 3: the startup timer's Java-only variant mode (--images-a/--images-b/--prereg/--cell): AB/BA pair
order with the variant letters, each repetition on its variant's images file and recording its variant and image
ids, the prereg and pair checks before the first container, and the void repetition on an image-id mismatch.
Invariants I1 (the go/java mode is unchanged) and I4 (a repetition is attributed to the right variant)."""
import copy
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import scriptload

startup = scriptload.load("perf_startup_p515", os.path.join(scriptload.PERF, "startup"))
perfkit = startup.perfkit


def _git_root():
    root = pathlib.Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "t@invalid"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "--allow-empty", "-q", "-m", "init"], check=True)
    return root


def _images(path, variant="plain", go_device="sha256:dev-go", services=None):
    rows = []
    for service in services or ("control-api", "dispatcher", "stream-gateway"):
        rows.append({"service": service, "side": "java", "tag": f"fleetrelay-perf-{service}:java-{variant}",
                     "image_id": f"sha256:{service}-{variant}"})
    rows.append({"service": "device-sim", "side": "go", "tag": "fleetrelay-perf-device-sim:go", "image_id": go_device})
    path.write_text(json.dumps(rows))
    return path


IDENT = {"git_sha": "a" * 40, "fingerprint": "f" * 64}


def _p52_images(path, variant, base=None, built=("control-api", "dispatcher", "stream-gateway")):
    """An images.json as P5-2's images tool writes it (hybrid/contracts/P5-2.md item 2 and its design 4.3): the
    variant's own Java records with variant, build_args, runtime, app_sha256, app_jar_sha256, app_class_index,
    archive, cache_listing, training, size_bytes and build_stage_cached; every other (service, side) record copied
    from the base set unchanged with from_base. Without base the file is the base set (images --side both)."""
    rows = []
    for service in ("control-api", "dispatcher", "stream-gateway", "device-sim"):
        for side in ("go", "java"):
            row = dict(IDENT, service=service, side=side, tag=f"fleetrelay-perf-{service}:{side}-p52base-ffffffffffff",
                       image_id=f"sha256:{service}-{side}-base")
            if side == "java":
                row.update(app_sha256="1" * 64, app_class_index={"path": "app-classes-111111111111.txt.gz",
                                                                   "sha256": "2" * 64, "count": 9000})
            if base is not None and (side != "java" or service not in built):
                row["from_base"] = base
            elif base is not None:
                row.update(variant=variant, tag=f"fleetrelay-perf-{service}:java-{variant}-ffffffffffff",
                           image_id=f"sha256:{service}-java-{variant}", build_args={"JVM_CACHE": variant},
                           runtime={"java_version": 'openjdk version "25.0.1"', "feature": 25,
                                    "base_image": "eclipse-temurin:25-jre", "base_image_id": "sha256:base"},
                           app_jar_sha256="3" * 64,
                           archive={"kind": variant, "path": "/app/cache/app.jsa", "sha256": "4" * 64, "bytes": 1},
                           cache_listing=["755 0:0 directory /app/cache"], training={"train.txt": "x"},
                           size_bytes=1, build_stage_cached=False)
            rows.append(row)
    path.write_text(json.dumps(rows))
    return path


def _ids(path):
    return {row["tag"]: row["image_id"] for row in json.loads(pathlib.Path(path).read_text())}


def _prereg(root, kind, a, b, parameters):
    doc = {"fingerprint": "fp", "image_ids": None, "cpusets": {"gateway-a": "4-5"},
           "limits": {"gateway-a": {"pids_limit": 128}}, "overrides": {}, "experiment_parameters": [],
           "cells": {"su": {"kind": kind, "variant_key": "image_set", "parameters": parameters,
                            "variants": {"A": {"images": a, "image_ids": _ids(root / a)},
                                         "B": {"images": b, "image_ids": _ids(root / b)}}}}}
    path = root / "prereg.json"
    path.write_text(json.dumps(doc))
    return path


def _check_view(current, root, env, images, mode, service, reps, order, cell, variant=None, checks=None, **timeouts):
    return {"fingerprint": "fp", "image_ids": _ids(pathlib.Path(root) / images), "cpusets": {"gateway-a": "4-5"},
            "limits": {"gateway-a": {"pids_limit": 128}}, "overrides": dict(checks or {}),
            "parameters": startup.prereg_parameters(mode, service, reps, order, **timeouts), "variant": variant,
            "images": images, "prereg_cell": cell}


class P52FormatTest(unittest.TestCase):
    """Item 3: the images files the variant mode accepts are P5-2's images.json (fixtures from P5-2's contract
    fields; the real plain-against-CDS pair runs in P5-9's calibration)."""

    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def test_base_set_against_a_variant_built_on_it(self):
        _p52_images(self.root / "plain.json", "plain")
        _p52_images(self.root / "cds.json", "cds", base="build/perf/images/base/images.json")
        paths = startup.variant_images(self.root, str(self.root / "plain.json"), str(self.root / "cds.json"),
                                       "lab-p515-fmt")
        self.assertEqual(sorted(paths), ["A", "B"])
        ids = _ids(self.root / "cds.json")
        self.assertEqual(ids["fleetrelay-perf-stream-gateway:java-cds-ffffffffffff"], "sha256:stream-gateway-java-cds")
        self.assertEqual(ids["fleetrelay-perf-device-sim:go-p52base-ffffffffffff"], "sha256:device-sim-go-base")

    def test_gateway_only_variant(self):
        # P5-2 item 3: a Java 21 variant builds the gateway only; the other Java records come from the base set.
        _p52_images(self.root / "j25.json", "java25", base="b.json", built=("stream-gateway",))
        _p52_images(self.root / "j21.json", "java21", base="b.json", built=("stream-gateway",))
        startup.variant_images(self.root, str(self.root / "j25.json"), str(self.root / "j21.json"), "lab-p515-fmt")

    def test_a_different_device_image_is_refused(self):
        _p52_images(self.root / "plain.json", "plain")
        rows = json.loads(_p52_images(self.root / "aot.json", "aot", base="b.json").read_text())
        for row in rows:
            if row["service"] == "device-sim" and row["side"] == "go":
                row["image_id"] = "sha256:other"
        (self.root / "aot.json").write_text(json.dumps(rows))
        with self.assertRaises(startup.SetupError):
            startup.variant_images(self.root, str(self.root / "plain.json"), str(self.root / "aot.json"),
                                   "lab-p515-fmt")


class PlanTest(unittest.TestCase):
    def test_variant_pair_order(self):
        self.assertEqual(startup.repetition_plan(2, "AB", variants=True),
                         [(0, 0, "A"), (1, 0, "B"), (2, 1, "B"), (3, 1, "A")])
        self.assertEqual(startup.repetition_plan(2, "BA", variants=True),
                         [(0, 0, "B"), (1, 0, "A"), (2, 1, "A"), (3, 1, "B")])

    def test_go_java_order_unchanged(self):
        # I1: the go/java mode alternates exactly as before.
        self.assertEqual(startup.repetition_plan(2, "AB"), [(0, 0, "go"), (1, 0, "java"), (2, 1, "java"),
                                                            (3, 1, "go")])
        self.assertEqual(startup.repetition_plan(1, "BA"), [(0, 0, "java"), (1, 0, "go")])


class ImagesFilesTest(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def test_two_files_and_one_file_twice(self):
        _images(self.root / "a.json", "plain")
        _images(self.root / "b.json", "cds")
        self.assertEqual(startup.variant_images(self.root, self.root / "a.json", self.root / "b.json", "lab-x"),
                         {"A": "a.json", "B": "b.json"})
        self.assertEqual(startup.variant_images(self.root, self.root / "a.json", self.root / "a.json", "lab-x"),
                         {"A": "a.json", "B": "a.json"})

    def test_refused_files(self):
        _images(self.root / "a.json", "plain")
        _images(self.root / "dev.json", "cds", go_device="sha256:other-dev")
        _images(self.root / "short.json", "cds", services=("control-api", "dispatcher"))
        rows = json.loads(_images(self.root / "extra.json", "cds").read_text())
        rows.append({"service": "control-api", "side": "go", "tag": "t", "image_id": "sha256:go"})
        (self.root / "extra.json").write_text(json.dumps(rows))
        cases = {"dev.json": "Go device-simulator", "short.json": "no stream-gateway java image",
                 "extra.json": "different services"}
        for name, reason in cases.items():
            with self.assertRaises(startup.SetupError, msg=name) as raised:
                startup.variant_images(self.root, self.root / "a.json", self.root / name, "lab-x")
            self.assertIn(reason, str(raised.exception))
        outside = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, outside)
        _images(outside / "o.json")
        with self.assertRaises(startup.SetupError):
            startup.variant_images(self.root, outside / "o.json", self.root / "a.json", "p5-9-su-x")
        self.assertTrue(startup.variant_images(self.root, outside / "o.json", outside / "o.json", "p5-15-st-x"))

    def test_cell_must_be_a_java_image_set_cell(self):
        _images(self.root / "a.json")
        good = json.loads(_prereg(self.root, "java-aa", "a.json", "a.json", {}).read_text())
        self.assertEqual(startup.check_variant_cell(good, "su")[1], "java-aa")
        for change in ({"kind": "go-vs-java"}, {"variant_key": "java_opts_append.gateway-a"},
                       {"variants": {"A": "x", "B": "y"}}):
            doc = copy.deepcopy(good)
            doc["cells"]["su"].update(change)
            with self.assertRaises(startup.SetupError):
                startup.check_variant_cell(doc, "su")


class ExecuteTest(unittest.TestCase):
    def setUp(self):
        self.root = _git_root()
        self.addCleanup(shutil.rmtree, self.root)
        self.events = []
        self.saved = (startup.labkit.run_logged, startup.labkit.residual_problems)
        startup.labkit.run_logged = lambda *a, **k: 0
        startup.labkit.residual_problems = lambda _project: []
        self.addCleanup(self._restore)

    def _restore(self):
        startup.labkit.run_logged, startup.labkit.residual_problems = self.saved

    def _save(self, _root, label, path):
        pathlib.Path(path).write_text(f"label: {label}\nutc: t\ngit_sha: abc\nmachine: test\n")
        return 0

    def _execute(self, label, prereg, a, b, repetition, mode="service", reps=1, order="AB", **extra):
        return startup.execute(
            mode, "gateway-a", label, reps, order, self.root, images_a=str(self.root / a),
            images_b=str(self.root / b), prereg=str(prereg), cell="su", lock=self.root / "lab.lock",
            env={"FRJ_LAB_LEDGER": str(self.root / "ledger.jsonl")},
            set_affinity=lambda _pid, cpus: None, get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
            save_host_state=self._save, check_view=_check_view, repetition=repetition,
            jvm_check=extra.pop("jvm_check", lambda *a, **k: None), **extra)

    def _repetition(self, wrong=None):
        def run(mode, service, side, project, rep_label, root, env, current, ordinal, rep_images):
            self.events.append((ordinal, side, pathlib.Path(rep_images).name))
            rows = json.loads(pathlib.Path(rep_images).read_text())
            expected = next(r["image_id"] for r in rows if r["service"] == "stream-gateway")
            if wrong is not None and pathlib.Path(rep_images).name == wrong:
                raise startup.CheckFailed("image fleetrelay-perf-stream-gateway:java-cds id differs from images.json")
            return {"mode": mode, "repetition": ordinal, "side": side, "service": service,
                    "image_id": expected, "expected_image_id": expected, "started_at_to_ready_ms": 1.0}, []
        return run

    def _results(self, label):
        out = self.root / "build" / "perf" / label
        return json.loads((out / "run.json").read_text()), json.loads((out / "startup.json").read_text())

    def test_pairs_run_each_variant_on_its_own_file(self):
        _images(self.root / "a.json", "plain")
        _images(self.root / "b.json", "cds")
        params = startup.prereg_parameters("service", "gateway-a", 2, "AB")
        prereg = _prereg(self.root, "java-only", "a.json", "b.json", params)
        code = self._execute("lab-p515-su", prereg, "a.json", "b.json", self._repetition(), reps=2)
        self.assertEqual(code, 0)
        self.assertEqual(self.events, [(0, "java", "a.json"), (1, "java", "b.json"), (2, "java", "b.json"),
                                       (3, "java", "a.json")])
        record, results = self._results("lab-p515-su")
        self.assertEqual(record["kind"], "java-only")
        self.assertEqual(record["variant_key"], "image_set")
        self.assertEqual(record["order"], [[0, "A"], [0, "B"], [1, "B"], [1, "A"]])
        self.assertEqual(record["variants"]["B"], {"images": "b.json", "image_ids": _ids(self.root / "b.json")})
        self.assertEqual([r["variant"] for r in results], ["A", "B", "B", "A"])
        self.assertEqual([r["images"] for r in results], ["a.json", "b.json", "b.json", "a.json"])
        self.assertEqual([r["pair"] for r in results], [0, 0, 1, 1])
        self.assertFalse(any(r["void"] for r in results))
        self.assertEqual(results[1]["variant_image_ids"], _ids(self.root / "b.json"))
        self.assertEqual(results[1]["image_id"], "sha256:stream-gateway-cds")

    def test_aa_cell_runs_one_file_twice(self):
        _images(self.root / "a.json", "plain")
        params = startup.prereg_parameters("sigterm", "gateway-a", 1, "AB", stop_grace_s=10)
        prereg = _prereg(self.root, "java-aa", "a.json", "a.json", params)
        code = self._execute("lab-p515-aa", prereg, "a.json", "a.json", self._repetition(), mode="sigterm")
        self.assertEqual(code, 0)
        record, results = self._results("lab-p515-aa")
        self.assertEqual(record["kind"], "java-aa")
        self.assertEqual([r["variant"] for r in results], ["A", "B"])

    def test_mismatched_image_voids_the_repetition(self):
        # Negative control of the self-test: variant B's image id differs from its file; the repetition is void and
        # the attempt stops with exit 1, keeping the repetitions before it.
        _images(self.root / "a.json", "plain")
        _images(self.root / "b.json", "cds")
        params = startup.prereg_parameters("service", "gateway-a", 1, "AB")
        prereg = _prereg(self.root, "java-only", "a.json", "b.json", params)
        code = self._execute("lab-p515-void", prereg, "a.json", "b.json", self._repetition(wrong="b.json"))
        self.assertEqual(code, 1)
        record, results = self._results("lab-p515-void")
        self.assertEqual([(r["variant"], r["void"]) for r in results], [("A", False), ("B", True)])
        self.assertIn("id differs", results[1]["void_reason"])
        self.assertEqual(record["exit_code"], 1)

    def test_unmet_item_1a_expectation_voids_the_repetition(self):
        # I4a: the expectations are the cell's overrides; the check after the repetition voids it when not met.
        _images(self.root / "a.json", "plain")
        _images(self.root / "b.json", "cds")
        params = startup.prereg_parameters("service", "gateway-a", 1, "AB")
        doc = json.loads(_prereg(self.root, "java-only", "a.json", "b.json", params).read_text())
        checks = {"thread_prefixes": ["grpc-pt-"], "expect": {"threads.gateway-a.grpc-pt-": {"A": 0, "B": 8}}}
        doc["overrides"] = checks
        (self.root / "prereg.json").write_text(json.dumps(doc))
        seen = []

        def check(result, project, overrides, letter, inspect_project=None):
            seen.append((letter, overrides))
            observed = 0
            result["jvm_checks"] = {"services": {"gateway-a": {"threads": {"grpc-pt-": observed}}}}
            wanted = overrides["expect"]["threads.gateway-a.grpc-pt-"][letter]
            if wanted != observed:
                result.update(void=True, void_reason="item 1a expectation not met")
                raise startup.CheckFailed("void: item 1a expectation not met")
        code = self._execute("lab-p515-1a", self.root / "prereg.json", "a.json", "b.json", self._repetition(),
                             thread_prefixes=["grpc-pt-"], expect=checks["expect"], jvm_check=check)
        self.assertEqual(code, 1)
        self.assertEqual(seen, [("A", checks), ("B", checks)])
        record, results = self._results("lab-p515-1a")
        self.assertEqual(record["overrides"], checks)
        self.assertEqual([(r["variant"], r["void"]) for r in results], [("A", False), ("B", True)])
        self.assertEqual(results[1]["jvm_checks"]["services"]["gateway-a"]["threads"], {"grpc-pt-": 0})
        # Without the options in the run the cell's overrides differ: refused before the first repetition.
        self.events.clear()
        code = self._execute("lab-p515-1b", self.root / "prereg.json", "a.json", "b.json", self._repetition())
        self.assertEqual((code, self.events), (1, []))

    def test_other_failures_are_not_void(self):
        _images(self.root / "a.json", "plain")
        params = startup.prereg_parameters("service", "gateway-a", 1, "AB")
        prereg = _prereg(self.root, "java-aa", "a.json", "a.json", params)

        def failing(*_args):
            raise startup.CheckFailed("gateway-a cpuset differs")
        code = self._execute("lab-p515-cpu", prereg, "a.json", "a.json", failing)
        self.assertEqual(code, 1)
        self.assertFalse((self.root / "build" / "perf" / "lab-p515-cpu" / "startup.json").exists())

    def test_prereg_mismatch_starts_nothing(self):
        _images(self.root / "a.json", "plain")
        _images(self.root / "b.json", "cds")
        params = startup.prereg_parameters("service", "gateway-a", 1, "AB")
        doc = json.loads(_prereg(self.root, "java-only", "a.json", "b.json", params).read_text())
        doc["cells"]["su"]["variants"]["B"]["image_ids"] = _ids(self.root / "a.json")
        (self.root / "prereg.json").write_text(json.dumps(doc))
        code = self._execute("lab-p515-pre", self.root / "prereg.json", "a.json", "b.json", self._repetition())
        self.assertEqual(code, 1)
        self.assertEqual(self.events, [])
        # Variant files swapped against the cell: refused too.
        _prereg(self.root, "java-only", "a.json", "b.json", params)
        code = self._execute("lab-p515-swap", self.root / "prereg.json", "b.json", "a.json", self._repetition())
        self.assertEqual(code, 1)
        self.assertEqual(self.events, [])

    def test_refusals_before_the_attempt(self):
        _images(self.root / "a.json", "plain")
        prereg = _prereg(self.root, "java-aa", "a.json", "a.json", {})
        with self.assertRaises(startup.SetupError):
            startup.execute("service", "gateway-a", "lab-x", 1, "AB", self.root, images="a.json",
                            images_a="a.json", images_b="a.json", prereg=str(prereg), cell="su")
        with self.assertRaises(startup.SetupError):
            startup.execute("service", "gateway-a", "lab-x", 1, "AB", self.root, images_a="a.json",
                            images_b="a.json")
        doc = json.loads(prereg.read_text())
        doc["cells"]["su"]["kind"] = "go-vs-java"
        prereg.write_text(json.dumps(doc))
        with self.assertRaises(startup.SetupError):
            startup.execute("service", "gateway-a", "lab-x", 1, "AB", self.root, images_a=str(self.root / "a.json"),
                            images_b=str(self.root / "a.json"), prereg=str(prereg), cell="su")
        self.assertFalse((self.root / "ledger.jsonl").exists())

    def test_command_line(self):
        with self.assertRaises(SystemExit) as raised:
            startup.main(["service", "--service", "gateway-a", "--label", "lab-x", "--images-a", "a.json"])
        self.assertEqual(raised.exception.code, 2)
        with self.assertRaises(SystemExit):
            startup.main(["service", "--service", "gateway-a", "--label", "lab-x", "--images", "i.json",
                          "--images-a", "a.json", "--images-b", "a.json"])


def _inspected(status="running", restarts=0, omit_count=False):
    info = {"Id": "cid-1", "State": {"Status": status, "StartedAt": "2026-01-01T00:00:00Z"}}
    if not omit_count:
        info["RestartCount"] = restarts
    return info


def _phase4_container():
    """Phase 4's ready-container fake (test_startup._ready_container): State.Status running and no RestartCount."""
    import test_startup
    return test_startup._ready_container("control-api", "frj-lab-x-r0", "sha256:control-api-java")


class RestartCheckTest(unittest.TestCase):
    """P5-15 AM7.1: once the measured service is ready (or the first command completed) the variant mode inspects the
    measured container; State.Status running and RestartCount 0 pass, anything else voids the repetition with the
    observed values. The go/java mode records the same two fields and never voids (I1)."""

    def _check(self, info, restart_check=True):
        result = {}
        rows = startup.record_ready_state(result, {"gateway-a": "cid-1"}, lambda cid: info, restart_check)
        self.assertIs(result["ready_state"], rows)
        return rows

    def test_count_zero_running_passes(self):
        self.assertEqual(self._check(_inspected()), {"gateway-a": {"status": "running", "restart_count": 0}})
        # docker inspect returns a list; the first object is read.
        self.assertEqual(self._check([_inspected()]), {"gateway-a": {"status": "running", "restart_count": 0}})

    def test_count_one_voids_with_the_observed_values(self):
        with self.assertRaises(startup.ReadyStateVoid) as raised:
            self._check(_inspected(restarts=1))
        self.assertTrue(startup.is_void_cause(raised.exception))
        self.assertTrue(str(raised.exception).startswith("void: "))
        self.assertIn("RestartCount is 1", str(raised.exception))
        self.assertEqual(raised.exception.ready_state, {"gateway-a": {"status": "running", "restart_count": 1}})

    def test_a_status_other_than_running_voids(self):
        for status in ("restarting", "exited", "dead", "created", None):
            with self.subTest(status=status):
                with self.assertRaises(startup.ReadyStateVoid) as raised:
                    self._check(_inspected(status=status))
                self.assertIn(f"State.Status is {status!r}", str(raised.exception))
                self.assertEqual(raised.exception.ready_state["gateway-a"]["status"], status)

    def test_phase_4_fakes_pass_unchanged(self):
        # Phase 4's fakes carry no RestartCount: it reads as 0 (as the silent-PostgreSQL mode reads it) and the row
        # keeps it as reported.
        info = _phase4_container()
        self.assertNotIn("RestartCount", info)
        self.assertEqual(self._check(info), {"gateway-a": {"status": "running", "restart_count": None}})
        self.assertEqual(self._check(info, restart_check=False),
                         {"gateway-a": {"status": "running", "restart_count": None}})

    def test_go_java_mode_records_and_never_voids(self):
        self.assertEqual(self._check(_inspected(status="restarting", restarts=2), restart_check=False),
                         {"gateway-a": {"status": "restarting", "restart_count": 2}})

        def broken(_cid):
            raise startup.SetupError("docker inspect exited 1")
        rows = startup.record_ready_state({}, {"gateway-a": "cid-1"}, broken, False)
        self.assertEqual(rows, {"gateway-a": {"status": None, "restart_count": None,
                                              "error": "docker inspect exited 1"}})
        # In the variant mode an inspect that fails is a setup failure, not a void.
        with self.assertRaises(startup.SetupError):
            startup.record_ready_state({}, {"gateway-a": "cid-1"}, broken, True)

    def test_every_container_of_the_first_command_mode(self):
        infos = {"c-api": _inspected(), "c-a": _inspected(), "c-b": _inspected(restarts=1)}
        with self.assertRaises(startup.ReadyStateVoid) as raised:
            startup.record_ready_state({}, {"control-api": "c-api", "gateway-a": "c-a", "gateway-b": "c-b"},
                                       infos.__getitem__, True)
        self.assertIn("gateway-b RestartCount is 1", str(raised.exception))
        self.assertNotIn("gateway-a", str(raised.exception))
        self.assertEqual(sorted(raised.exception.ready_state), ["control-api", "gateway-a", "gateway-b"])


class _FakeAttempt:
    out = pathlib.Path("/nonexistent-attempt")


class ServiceRepetitionRestartTest(unittest.TestCase):
    """run_service_repetition (start to /readyz; the SIGTERM mode begins with it) inspects the measured container right
    after the first 200, before the stack checks; restart_check=True voids, the default records."""

    TIMING = {"started_at_to_ready_ms": 1.0, "start_call_to_ready_ms": 2.0, "address_known_ms": {},
              "first_poll_ms": {}, "docker_start_return_ms": 0.5, "ready_on_first_poll": False, "polls": 3,
              "address": "10.0.0.8", "wall_before_start": 0.0}

    def setUp(self):
        self.stack_checks = []
        names = ["gateway-a", *startup.dependencies_of("gateway-a")]
        patches = [
            patch.object(perfkit, "claim_empty_project", lambda *a, **k: None),
            patch.object(perfkit, "merged_config", lambda *a, **k: {}),
            patch.object(perfkit, "expected_stack", lambda *a, **k: {n: {} for n in names}),
            patch.object(perfkit, "verify_container", lambda name, *a, **k: self.stack_checks.append(name)),
            patch.object(startup.labkit, "run_logged", lambda *a, **k: 0),
            patch.object(startup, "bring_up_dependencies", lambda *a, **k: {}),
            patch.object(startup, "container_id", lambda *a, **k: "cid-1"),
            patch.object(startup, "_image_ids", lambda *a, **k: {"gateway-a": "sha256:gateway-a-java"}),
            patch.object(startup, "first_log_line_ms", lambda *a, **k: None),
            patch.object(startup, "measure_started_service",
                         lambda *a, **k: (dict(self.TIMING), [], {"Image": "sha256:gateway-a-java"}, None)),
        ]
        for one in patches:
            one.start()
            self.addCleanup(one.stop)
        self.inspect_project = lambda _project: {n: {"Id": f"c-{n}"} for n in names}

    def _run(self, info, **kwargs):
        seen = []

        def inspect(cid):
            seen.append(cid)
            return info
        result, _log = startup.run_service_repetition(
            "gateway-a", "java", "frj-lab-x-r0", "lab-x-r0", "/r", {}, _FakeAttempt(), 0, None,
            inspect_project=self.inspect_project, read_text=lambda _p: "", inspect=inspect, **kwargs)
        self.assertEqual(seen, ["cid-1"])
        return result

    def test_variant_mode_count_zero_passes_and_is_recorded(self):
        result = self._run(_inspected(), restart_check=True)
        self.assertEqual(result["ready_state"], {"gateway-a": {"status": "running", "restart_count": 0}})
        self.assertIn("gateway-a", self.stack_checks)

    def test_variant_mode_restart_voids_before_the_stack_checks(self):
        with self.assertRaises(startup.ReadyStateVoid):
            self._run(_inspected(restarts=1), restart_check=True)
        self.assertEqual(self.stack_checks, [])
        with self.assertRaises(startup.ReadyStateVoid):
            self._run(_inspected(status="restarting"), restart_check=True)

    def test_go_java_mode_records_only(self):
        result = self._run(_inspected(restarts=1))
        self.assertEqual(result["ready_state"], {"gateway-a": {"status": "running", "restart_count": 1}})
        result = self._run(_phase4_container())
        self.assertEqual(result["ready_state"], {"gateway-a": {"status": "running", "restart_count": None}})


class FirstCommandRestartTest(unittest.TestCase):
    """run_first_command_repetition inspects every application service container once the command succeeded."""

    def setUp(self):
        records = {s: {"container_id": f"c-{s}", "address": "10.0.0.5"}
                   for s in (*perfkit.APP_SERVICES, "postgres", "redis", "device-sim")}
        patches = [
            patch.object(perfkit, "up", lambda *a, **k: records),
            patch.object(perfkit, "stack_environment", lambda env, *a, **k: env),
            patch.object(perfkit, "merged_config", lambda *a, **k: {}),
            patch.object(perfkit, "expected_stack", lambda *a, **k: {}),
            patch.object(perfkit, "verify_stack", lambda *a, **k: {}),
            patch.object(startup, "_image_ids", lambda *a, **k: {}),
            patch.object(startup, "operator_token", lambda *_a: "t"),
            patch.object(startup, "devices_online", lambda *a, **k: True),
            patch.object(startup, "acquire_lease", lambda *a: "lease"),
            patch.object(startup, "submit_command", lambda *a: "cmd-1"),
            patch.object(startup, "poll_command", lambda *a, **k: {"ready_mono": 1e9, "polls": 1, "log": []}),
        ]
        for one in patches:
            one.start()
            self.addCleanup(one.stop)

    def _run(self, infos, **kwargs):
        seen = []

        def inspect(cid):
            seen.append(cid)
            return infos.get(cid, _inspected())
        result, _log = startup.run_first_command_repetition("java", "frj-lab-x-r0", "lab-x-r0", "/r", {}, None, 0,
                                                            "i.json", inspect=inspect, **kwargs)
        self.assertEqual(sorted(seen), sorted(f"c-{s}" for s in perfkit.APP_SERVICES))
        return result

    def test_variant_mode(self):
        result = self._run({}, restart_check=True)
        self.assertEqual(sorted(result["ready_state"]), sorted(perfkit.APP_SERVICES))
        with self.assertRaises(startup.ReadyStateVoid) as raised:
            self._run({"c-dispatcher": _inspected(restarts=1)}, restart_check=True)
        self.assertEqual(raised.exception.ready_state["dispatcher"], {"status": "running", "restart_count": 1})

    def test_go_java_mode_records_only(self):
        result = self._run({"c-dispatcher": _inspected(restarts=1)})
        self.assertEqual(result["ready_state"]["dispatcher"], {"status": "running", "restart_count": 1})


class VariantModeRestartCheckTest(unittest.TestCase):
    """The variant mode's three Java modes call their repetition with restart_check=True, silent-pg does not, and a
    ReadyStateVoid becomes a void row carrying the observed values."""

    # ExecuteTest's fixture without its tests.
    setUp = ExecuteTest.setUp
    _restore = ExecuteTest._restore
    _save = ExecuteTest._save
    _results = ExecuteTest._results

    def _patched(self, name, calls, fail=None):
        def fake(*args, **kwargs):
            calls.append((name, kwargs.get("restart_check")))
            if name == "first":
                self.assertNotIn("service", kwargs)
            if fail is not None:
                raise fail
            return {"mode": "x", "repetition": args[7] if name != "first" else args[6], "side": "java",
                    "service": "gateway-a", "image_id": "sha256:i", "expected_image_id": "sha256:i"}, []
        return fake

    def _variant(self, mode, target, fail=None, label="lab-p515-rc"):
        _images(self.root / "a.json", "plain")
        timeouts = {"sigterm": {"stop_grace_s": startup.STOP_GRACE_S},
                    "silent-pg": {"exit_timeout_s": startup.EXIT_TIMEOUT_S}}.get(mode, {})
        service = None if mode == "first-command" else "gateway-a"
        params = startup.prereg_parameters(mode, service, 1, "AB", **timeouts)
        prereg = _prereg(self.root, "java-aa", "a.json", "a.json", params)
        calls = []
        with patch.object(startup, target, self._patched(target.split("_")[1], calls, fail)), \
                patch.object(perfkit, "down", lambda *a, **k: []):
            code = startup.execute(
                mode, service, label, 1, "AB", self.root, images_a=str(self.root / "a.json"),
                images_b=str(self.root / "a.json"), prereg=str(prereg), cell="su", lock=self.root / "lab.lock",
                env={"FRJ_LAB_LEDGER": str(self.root / "ledger.jsonl")},
                set_affinity=lambda _pid, cpus: None, get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
                save_host_state=self._save, check_view=_check_view, jvm_check=lambda *a, **k: None)
        return code, calls

    def test_the_java_modes_run_with_the_restart_check(self):
        for mode, target in (("service", "run_service_repetition"), ("sigterm", "run_sigterm_repetition"),
                             ("first-command", "run_first_command_repetition")):
            with self.subTest(mode=mode):
                code, calls = self._variant(mode, target, label=f"lab-p515-rc-{mode}")
                self.assertEqual(code, 0)
                self.assertEqual([c[1] for c in calls], [True, True])
        # silent-pg reads its own restart count (silent_start_timing) and is not given the check.
        code, calls = self._variant("silent-pg", "run_silent_pg_repetition", label="lab-p515-rc-silent")
        self.assertEqual(code, 0)
        self.assertEqual([c[1] for c in calls], [None, None])

    def test_a_restart_voids_the_repetition_with_the_observed_values(self):
        observed = {"gateway-a": {"status": "running", "restart_count": 1}}
        fail = startup.ReadyStateVoid("void: restart check once ready: gateway-a RestartCount is 1, not 0", observed)
        code, calls = self._variant("service", "run_service_repetition", fail=fail, label="lab-p515-rc-void")
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 1)
        record, results = self._results("lab-p515-rc-void")
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["void"])
        self.assertIn("RestartCount is 1", results[0]["void_reason"])
        self.assertEqual(results[0]["ready_state"], observed)
        self.assertEqual(record["exit_code"], 1)


class SigtermItem1aTest(unittest.TestCase):
    """Variant-mode sigterm reads item 1a after the service is ready and before the SIGTERM.

    The fake inspect reports a live State.Pid until the stop call and Pid 0 after it. A read that raises CheckFailed
    does not time the stop (cleanup removes the container); the void startup.json entry keeps jvm_checks and has no
    sigterm object."""

    setUp = ExecuteTest.setUp
    _restore = ExecuteTest._restore
    _save = ExecuteTest._save
    _results = ExecuteTest._results

    def _run(self, label, cgroup):
        _images(self.root / "a.json", "plain")
        params = startup.prereg_parameters("sigterm", "gateway-a", 1, "AB", stop_grace_s=startup.STOP_GRACE_S)
        prereg = _prereg(self.root, "java-aa", "a.json", "a.json", params)
        doc = json.loads(prereg.read_text())
        doc["overrides"] = {"expect": {"cgroup_root.gateway-a": cgroup}}
        prereg.write_text(json.dumps(doc))
        events = []
        state = {"stopped": False}
        real_listdir = os.listdir
        real_read = perfkit.read_host_text

        def service(*args, **kwargs):
            state["stopped"] = False
            events.append("ready")
            return {"mode": "service", "repetition": args[7], "side": "java", "service": "gateway-a",
                    "image_id": "sha256:stream-gateway-plain",
                    "expected_image_id": "sha256:stream-gateway-plain"}, []

        def inspect_container(_cid):
            events.append("read")
            pid = 0 if state["stopped"] else 4242
            return {"Id": "cid-gw", "State": {"Pid": pid, "Status": "exited" if pid == 0 else "running"},
                    "HostConfig": {"CgroupnsMode": "private"}}

        def inspect_project(_project):
            pid = 0 if state["stopped"] else 4242
            return {"gateway-a": {"Id": "cid-gw", "State": {"Pid": pid},
                                  "HostConfig": {"CgroupnsMode": "private"}}}

        def find_pid(state_pid, proc_root="/"):
            return int(state_pid) if int(state_pid) > 0 else None

        def read_text(path):
            text = str(path)
            if text.endswith("/comm"):
                return "java\n"
            if text.startswith("/proc/"):
                return "0::/system.slice/docker.scope\n"
            return real_read(path)

        def listdir(path):
            if "/task" in str(path):
                return ["4242"]
            return real_listdir(path)

        def capture(command, **kwargs):
            return (0, "0::/\n", "")

        def stop(_cid, grace_s=None, **kwargs):
            events.append("stop")
            state["stopped"] = True
            return {"exit_code": 0, "killed_after_grace": False, "stop_to_die_ms": 12.5}

        with patch.object(startup, "run_service_repetition", service), \
                patch.object(startup, "container_id", lambda *a, **k: "cid-gw"), \
                patch.object(perfkit, "down", lambda *a, **k: []), \
                patch.object(perfkit, "docker_inspect_container", inspect_container), \
                patch.object(perfkit, "find_jvm_pid", find_pid), \
                patch.object(perfkit, "read_host_text", read_text), \
                patch.object(perfkit.os, "listdir", listdir), \
                patch.object(perfkit.labkit, "capture", capture):
            code = startup.execute(
                "sigterm", "gateway-a", label, 1, "AB", self.root,
                images_a=str(self.root / "a.json"), images_b=str(self.root / "a.json"),
                prereg=str(prereg), cell="su", lock=self.root / "lab.lock",
                env={"FRJ_LAB_LEDGER": str(self.root / "ledger.jsonl")},
                set_affinity=lambda _pid, cpus: None, get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
                save_host_state=self._save, check_view=_check_view, inspect_project=inspect_project,
                stop=stop, expect={"cgroup_root.gateway-a": cgroup})
        return code, events

    def test_sigterm_item_1a_reads_the_live_service(self):
        code, events = self._run("lab-p515-sig1a", "0::/")
        record, rows = self._results("lab-p515-sig1a")
        self.assertEqual(code, 0, record.get("failure"))
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertFalse(row["void"])
            self.assertEqual(row["mode"], "sigterm")
            self.assertIn("sigterm", row)
            gateway = row["jvm_checks"]["services"]["gateway-a"]
            self.assertIsInstance(gateway["pid"], int)
            self.assertNotIsInstance(gateway["pid"], bool)
            self.assertEqual(gateway["cgroup_inside"], "0::/")
            self.assertNotIn("error", gateway)
            self.assertEqual(row["jvm_checks"]["expect"]["cgroup_root.gateway-a"], "0::/")
            self.assertEqual(row["jvm_checks"]["unmet"], [])
        self.assertEqual(events, ["ready", "read", "stop", "ready", "read", "stop"])

    def test_unmet_sigterm_item_1a_voids_with_jvm_checks(self):
        code, events = self._run("lab-p515-sig1b", "0::/elsewhere")
        record, rows = self._results("lab-p515-sig1b")
        self.assertEqual(code, 1)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertTrue(row["void"])
        self.assertEqual(row["mode"], "sigterm")
        self.assertEqual(row["variant"], "A")
        self.assertEqual(row["images"], "a.json")
        self.assertEqual(row["pair"], 0)
        self.assertIn("variant_image_ids", row)
        self.assertNotIn("sigterm", row)
        gateway = row["jvm_checks"]["services"]["gateway-a"]
        self.assertIsInstance(gateway["pid"], int)
        self.assertNotIsInstance(gateway["pid"], bool)
        self.assertEqual(gateway["cgroup_inside"], "0::/")
        self.assertNotIn("error", gateway)
        self.assertTrue(row["jvm_checks"]["unmet"])
        self.assertEqual(record["exit_code"], 1)
        self.assertEqual(events, ["ready", "read"])

    def test_injected_repetition_still_reads_item_1a_in_sigterm(self):
        # The repetition hook replaces the whole repetition; sigterm's item 1a read still runs once per repetition.
        _images(self.root / "a.json", "plain")
        params = startup.prereg_parameters("sigterm", "gateway-a", 1, "AB", stop_grace_s=10)
        prereg = _prereg(self.root, "java-aa", "a.json", "a.json", params)
        calls = []

        def repetition(mode, service, side, project, rep_label, root, env, current, ordinal, rep_images):
            calls.append(("rep", ordinal))
            return {"mode": mode, "repetition": ordinal, "side": side, "service": service,
                    "image_id": "sha256:stream-gateway-plain",
                    "expected_image_id": "sha256:stream-gateway-plain"}, []

        code = ExecuteTest._execute(self, "lab-p515-sig1d", prereg, "a.json", "a.json", repetition, mode="sigterm",
                                    jvm_check=lambda result, *a, **k: calls.append(("1a", result["repetition"])))
        self.assertEqual(code, 0)
        self.assertEqual(calls, [("rep", 0), ("1a", 0), ("rep", 1), ("1a", 1)])

    def test_sigterm_item_1a_is_read_before_the_stop(self):
        code, events = self._run("lab-p515-sig1c", "0::/")
        self.assertEqual(code, 0)
        self.assertEqual(events, ["ready", "read", "stop", "ready", "read", "stop"])
        for start in (0, 3):
            ready, read, stop = (events.index(name, start) for name in ("ready", "read", "stop"))
            self.assertLess(ready, read)
            self.assertLess(read, stop)


if __name__ == "__main__":
    unittest.main()
