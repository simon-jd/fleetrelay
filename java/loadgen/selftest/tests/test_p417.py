"""P4-17 rules of the loadgen runner (labels, per-variant images in pairs, repository-relative images paths).

Each test names the rule whose removal makes it fail. No Docker: the measurement is a fake, or the real
perfkit.run_pairs with a fake per-run measurement (as test_p416).
"""

import contextlib
import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

SELFTEST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SELFTEST))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner  # noqa: E402
import test_runner as tr  # noqa: E402
from test_p416 import _Base  # noqa: E402

PERFKIT = runner.load_perfkit()

REST_CELL = {
    "parameters": {"mode": "rest", "sessions": 8, "clients": 8, "duration_seconds": 30, "rest_read": True,
                   "pairs": 2, "first": "A"},
    "overrides": {"control_api_cpus": 2, "cpuset_plan": "control-api-2cpu"},
    "limits": {"control-api": {"nano_cpus": 2_000_000_000}},
}


def _java_images(path: Path, control_api_id: str) -> Path:
    """An images.json with the Java images only (control-api with its own tag and id) and the Go device simulators."""
    rows = []
    for service in ("control-api", "stream-gateway", "dispatcher", "device-sim"):
        own = service == "control-api"
        rows.append({"service": service, "side": "java",
                     "tag": f"fleetrelay-{service}-java-{control_api_id[-6:]}" if own else f"fleetrelay-{service}-java",
                     "image_id": control_api_id if own else f"sha256:{service}-java"})
    rows.append({"service": "device-sim", "side": "go", "tag": "fleetrelay-device-sim-go",
                 "image_id": "sha256:device-sim-go"})
    path.write_text(json.dumps(rows), encoding="utf-8")
    return path


def _ids(path: Path) -> dict:
    return {rec["tag"]: rec["image_id"] for rec in json.loads(Path(path).read_text())}


def _rel(path: Path) -> str:
    return Path(path).resolve().relative_to(runner.repo_root().resolve()).as_posix()


class LabelTest(_Base):
    def _called(self, label, prereg=None, cell=None, images=None, root=None):
        calls = []

        def measurement(name, **kwargs):
            calls.append((name, kwargs, os.getcwd()))
            return 0

        spec = runner.AttemptSpec(label=label, side="go", mode="open", sessions=1, rate=1, warmup_seconds=1,
                                  steady_seconds=1, prereg=prereg, prereg_cell=cell)
        with contextlib.redirect_stderr(io.StringIO()):
            code = runner.execute_attempt(spec, measurement=measurement, images=images or self.images, root=root)
        return code, calls

    def test_p4_7_and_p4_17_prefixes(self):
        # Fails when p4-7- or p4-17- stays refused (LABEL_PREFIXES), or another p4-<n>- prefix is accepted.
        path, _digest = self.write_prereg({"kind": "go-vs-java", "cells": {"c": {"parameters": {}}}})
        for label in ("p4-17-x", "p4-7-cal-x"):
            code, calls = self._called(label)
            self.assertEqual((code, len(calls)), (0, 1), label)
        code, calls = self._called("p4-7-c1-t1-p0-a", prereg=str(path), cell="c")
        self.assertEqual((code, len(calls)), (0, 1))
        for label in ("p4-8-x", "p4-6-x", "p4-70-x", "p4-170-x", "p4-7x", "p4-4-x"):
            code, calls = self._called(label)
            self.assertEqual((code, calls), (2, []), label)

    def test_counted_p4_7_label_needs_prereg_and_calibration_does_not(self):
        # Fails when a p4-7- label other than p4-7-cal- may run without --prereg, or p4-7-cal- needs one.
        code, calls = self._called("p4-7-c1-t1-p0-a")
        self.assertEqual((code, calls), (2, []))
        self.assertIn("counted P4-7 label and needs --prereg", runner.label_problem("p4-7-x", None))
        self.assertIn("counted P4-5 label and needs --prereg", runner.label_problem("p4-5-x", None))
        self.assertIsNone(runner.label_problem("p4-7-cal-sw-c1-k8-", None))
        self.assertIsNone(runner.label_problem("p4-17-x", None))
        self.assertTrue(runner.prereg_required("p4-7-c2-t1-"))
        self.assertTrue(runner.prereg_required("p4-5-x"))
        self.assertFalse(runner.prereg_required("p4-7-cal-aa-c1-t1-"))
        self.assertFalse(runner.prereg_required("p4-17-x"))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.cmd_plan("go", "p4-7-a-", measurement=lambda *a, **k: 0, images=self.images), 2)


class RelativeImagesTest(_Base):
    def setUp(self):
        super().setUp()
        self.outside_dir = Path(tempfile.mkdtemp(prefix="frj-p417-outside-"))
        self.outside = tr._write_images(self.outside_dir / "images.json")

    def tearDown(self):
        shutil.rmtree(self.outside_dir, ignore_errors=True)
        super().tearDown()

    def test_perfkit_images_rule(self):
        # Fails when the relative-path conversion is removed, applied to p4-3-/p4-16- labels, or an outside path
        # is accepted for a counted label.
        root = runner.repo_root()
        inside = _rel(self.images)
        absolute = str(self.images.resolve())
        self.assertEqual(runner.perfkit_images(self.images, "p4-3-x", root), (absolute, None))
        self.assertEqual(runner.perfkit_images(self.images, "p4-16-x", root), (absolute, None))
        for label in ("p4-17-x", "p4-7-cal-x", "p4-7-c1-", "p4-5-x", "p4-5-cal-x"):
            self.assertEqual(runner.perfkit_images(self.images, label, root), (inside, None), label)
        self.assertFalse(inside.startswith("/"))
        for label in ("p4-7-c1-", "p4-5-x"):
            handed, refused = runner.perfkit_images(self.outside, label, root)
            self.assertIsNone(handed)
            self.assertIn("outside the repository", refused)
        for label in ("p4-7-cal-x", "p4-17-x", "p4-16-x"):
            self.assertEqual(runner.perfkit_images(self.outside, label, root), (str(self.outside.resolve()), None))

    def test_single_attempt_hands_the_relative_path_from_the_root(self):
        # Fails when execute_attempt hands perfkit the absolute path for a p4-17- label, or perfkit does not run
        # from the repository root (it opens the relative path as given), or the working directory is not restored.
        before = os.getcwd()
        os.chdir(self.tmp)
        try:
            code, calls = LabelTest._called(self, "p4-17-x")
            self.assertEqual(os.getcwd(), str(self.tmp.resolve()))
        finally:
            os.chdir(before)
        self.assertEqual(code, 0)
        (_name, kwargs, cwd), = calls
        self.assertEqual(kwargs["images"], _rel(self.images))
        self.assertEqual(Path(cwd).resolve(), runner.repo_root().resolve())
        code, calls = LabelTest._called(self, "p4-16-x")
        self.assertEqual(calls[0][1]["images"], str(self.images.resolve()))

    def test_counted_label_with_an_outside_path_starts_nothing(self):
        # Fails when a counted p4-7- run may record an images path outside the repository.
        path, _digest = self.write_prereg({"kind": "go-vs-java", "cells": {"c": {"parameters": {}}}})
        code, calls = LabelTest._called(self, "p4-7-c1-t1-p0-a", prereg=str(path), cell="c", images=self.outside)
        self.assertEqual((code, calls), (2, []))
        code, calls = LabelTest._called(self, "p4-7-cal-x", images=self.outside)
        self.assertEqual((code, len(calls)), (0, 1))
        self.assertEqual(calls[0][1]["images"], str(self.outside.resolve()))


class VariantPairsTest(_Base):
    """``pairs`` with per-variant images through the real perfkit.run_pairs and a fake per-run measurement."""

    def setUp(self):
        super().setUp()
        self.calls = []
        self.before = _java_images(self.tmp / "images-before.json", "sha256:control-api-before")
        self.after = _java_images(self.tmp / "images-after.json", "sha256:control-api-after")

    def prereg(self, kind, a, b, key="image_set"):
        body = {
            "kind": kind,
            "fingerprint": "f" * 64,
            "image_ids": None,
            "cpusets": {"control-api": "0-1,14-15"},
            "cells": {"c2": copy.deepcopy(REST_CELL)},
        }
        if kind == "java-only":
            body["variant_key"] = key
            body["variants"] = {"A": {"images": _rel(a), "image_ids": _ids(a)},
                                "B": {"images": _rel(b), "image_ids": _ids(b)}}
        else:
            body["image_ids"] = _ids(a)
        path, digest = self.write_prereg(body)
        return path

    def measurement(self, label, **kwargs):
        self.calls.append((label, kwargs))
        return 0

    def pairs_run(self, prereg, prefix="p4-17-jj-", **kwargs):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return runner.cmd_pairs(prereg, "c2", prefix, measurement=kwargs.pop("measurement", self.measurement),
                                    kit=PERFKIT, **kwargs)

    def java_java(self, prereg, **kwargs):
        return self.pairs_run(prereg, images_a=self.before, images_b=self.after, image_set_a="java", image_set_b="java",
                        **kwargs)

    def test_java_only_halves_run_on_and_record_their_own_images(self):
        # Fails when both halves get one file (the per-variant variants or measure callback), when the kind is
        # not java-only, or when the path handed to perfkit is not repository-relative (perfkit would refuse the
        # prereg's relative variant images: "images differs").
        prereg = self.prereg("java-only", self.before, self.after)
        self.assertEqual(self.java_java(prereg), 0)
        self.assertEqual([(label, kw["side"], kw["variant"], kw["images_id"], kw["kind"]) for label, kw in self.calls], [
            ("p4-17-jj-p0-a", "java", "A", _rel(self.before), "java-only"),
            ("p4-17-jj-p0-b", "java", "B", _rel(self.after), "java-only"),
            ("p4-17-jj-p1-b", "java", "B", _rel(self.after), "java-only"),
            ("p4-17-jj-p1-a", "java", "A", _rel(self.before), "java-only")])
        for _label, kw in self.calls:
            self.assertEqual(kw["parameters"], REST_CELL["parameters"])
            self.assertEqual(kw["override_kwargs"], REST_CELL["overrides"])

    def test_each_half_measures_with_its_variants_file(self):
        # Fails when the measure callback ignores the variant perfkit recorded and reads one images.json for both.
        seen = []
        real = runner.run_measure

        def fake_measure(spec, attempt, records, root, images_path):
            seen.append((spec.label, spec.side, str(images_path)))
            return 0

        def measurement(label, **kwargs):
            attempt = tr.FakeAttempt(self.tmp / "attempts" / label)
            attempt.label = label
            attempt.record.update(side=kwargs["side"], pair=kwargs["pair"], variant=kwargs["variant"])
            return kwargs["measure"](attempt, {})

        runner.run_measure = fake_measure
        try:
            self.assertEqual(self.java_java(self.prereg("java-only", self.before, self.after),
                                            measurement=measurement, only_pairs=[1]), 0)
        finally:
            runner.run_measure = real
        self.assertEqual(seen, [("p4-17-jj-p1-b", "java", str(self.after.resolve())),
                                ("p4-17-jj-p1-a", "java", str(self.before.resolve()))])

    def test_aa_on_one_java_file(self):
        # Fails when perfkit is not left to derive aa from one file twice (or the runner declares the kind).
        prereg = self.prereg("aa", self.before, self.before)
        code = self.pairs_run(prereg, images_a=self.before, images_b=self.before, image_set_a="java", image_set_b="java")
        self.assertEqual(code, 0)
        self.assertEqual({(kw["side"], kw["images_id"], kw["kind"]) for _label, kw in self.calls},
                         {("java", _rel(self.before), "aa")})

    def test_a_prereg_of_the_other_kind_starts_nothing(self):
        # Fails when the kind is declared by the runner instead of derived by perfkit and checked against prereg.json.
        self.assertEqual(self.java_java(self.prereg("aa", self.before, self.before)), 2)
        self.assertEqual(self.java_java(self.prereg("go-vs-java", self.before, self.before)), 2)
        java_only = self.prereg("java-only", self.before, self.after)
        self.assertEqual(self.pairs_run(java_only, images_a=self.before, images_b=self.before, image_set_a="java",
                                  image_set_b="java"), 2)
        swapped = self.prereg("java-only", self.after, self.before)
        self.assertEqual(self.java_java(swapped), 2)
        self.assertEqual(self.calls, [])

    def test_each_file_is_checked_against_its_own_image_set(self):
        # Fails when both files are checked against both image sets (a Java-only file would be refused for lacking
        # Go records), or a variant's file is not checked against its own set.
        go_only = tr._write_images(self.tmp / "go-only.json", drop=("control-api", "java"))
        prereg = self.prereg("java-only", self.before, self.after)
        self.assertEqual(self.java_java(prereg), 0)
        self.calls.clear()
        self.assertEqual(self.pairs_run(prereg, images_a=self.before, images_b=go_only, image_set_a="java",
                                  image_set_b="java"), 2)
        self.assertEqual(self.pairs_run(prereg, images_a=self.before, images_b=self.after, image_set_a="go",
                                  image_set_b="java"), 2)
        self.assertEqual(self.calls, [])

    @staticmethod
    def capturing_kit(captured):
        """A perfkit stand-in whose run_pairs records the variants it is handed and the working directory."""
        class Kit:
            SetupError = PERFKIT.SetupError
            CheckFailed = PERFKIT.CheckFailed
            pairs = staticmethod(PERFKIT.pairs)

            @staticmethod
            def run_pairs(prereg, variants, n, first, **kwargs):
                captured.append((copy.deepcopy(variants), os.getcwd()))
                return [0] * (2 * n)

            _run_pair_measurement = staticmethod(lambda *a, **k: 0)

        return Kit

    def test_each_variant_is_handed_with_its_own_set_and_file_and_checked_against_its_set(self):
        # Fails when variant B is handed A's file or A's image set, or a variant's file is checked against another
        # set than its own (a Java-only file named as a Go set must be refused before perfkit is called).
        captured = []
        Kit = self.capturing_kit(captured)
        prereg = self.prereg("java-only", self.before, self.after)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.cmd_pairs(prereg, "c2", "p4-17-v-", images_a=self.before, image_set_a="java",
                                              images_b=self.images, image_set_b="go", kit=Kit), 0)
            self.assertEqual(runner.cmd_pairs(prereg, "c2", "p4-17-v-", images_a=self.after, image_set_a="go",
                                              images_b=self.before, image_set_b="java", kit=Kit), 2)
        self.assertEqual([variants for variants, _cwd in captured], [
            {"A": {"image_set": "java", "images": _rel(self.before)},
             "B": {"image_set": "go", "images": _rel(self.images)}}])

    def test_defaults_are_the_frozen_go_against_java_variants(self):
        # Fails when pairs without the new options no longer hands perfkit A=go, B=java on the one (absolute, for
        # p4-16-) images.json, or a relative one for the new prefixes.
        captured = []
        Kit = self.capturing_kit(captured)
        prereg = self.prereg("go-vs-java", self.images, self.images)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(runner.cmd_pairs(prereg, "c2", "p4-16-d-", images=self.images, kit=Kit), 0)
            self.assertEqual(runner.cmd_pairs(prereg, "c2", "p4-17-d-", images=self.images, kit=Kit), 0)
        absolute = str(self.images.resolve())
        self.assertEqual(captured[0][0], {"A": {"image_set": "go", "images": absolute},
                                          "B": {"image_set": "java", "images": absolute}})
        self.assertEqual(captured[1][0], {"A": {"image_set": "go", "images": _rel(self.images)},
                                          "B": {"image_set": "java", "images": _rel(self.images)}})
        self.assertEqual(Path(captured[1][1]).resolve(), runner.repo_root().resolve())

    def test_outside_path_for_a_counted_prefix_starts_nothing(self):
        # Fails when a counted p4-7- pair may hand perfkit an images path outside the repository.
        outside_dir = Path(tempfile.mkdtemp(prefix="frj-p417-outside-"))
        try:
            outside = _java_images(outside_dir / "images.json", "sha256:control-api-before")
            prereg = self.prereg("java-only", self.before, self.after)
            code = self.pairs_run(prereg, prefix="p4-7-c2-t1-", images_a=outside, images_b=self.after,
                            image_set_a="java", image_set_b="java")
        finally:
            shutil.rmtree(outside_dir, ignore_errors=True)
        self.assertEqual((code, self.calls), (2, []))

    def test_cli_options(self):
        # Fails when the pairs subcommand loses the per-variant options or accepts no images at all.
        seen = {}
        real = runner.cmd_pairs

        def fake(prereg, cell, prefix, **kwargs):
            seen.update(kwargs, prereg=prereg, cell=cell, prefix=prefix)
            return 0

        runner.cmd_pairs = fake
        try:
            self.assertEqual(runner.main(["pairs", "--prereg", "p.json", "--cell", "c1", "--label-prefix", "p4-17-x-",
                                          "--images-a", "a.json", "--images-b", "b.json", "--image-set-a", "java",
                                          "--image-set-b", "java"]), 0)
            self.assertEqual((seen["images"], seen["images_a"], seen["images_b"], seen["image_set_a"],
                              seen["image_set_b"]), (None, "a.json", "b.json", "java", "java"))
            seen.clear()
            self.assertEqual(runner.main(["pairs", "--prereg", "p.json", "--cell", "c1", "--label-prefix", "p4-16-x-",
                                          "--images", "i.json"]), 0)
            self.assertEqual((seen["images"], seen["images_a"], seen["images_b"], seen["image_set_a"],
                              seen["image_set_b"]), ("i.json", None, None, "go", "java"))
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                runner.main(["pairs", "--prereg", "p.json", "--cell", "c1", "--label-prefix", "p4-17-x-",
                             "--images-a", "a.json"])
        finally:
            runner.cmd_pairs = real


if __name__ == "__main__":
    unittest.main()
