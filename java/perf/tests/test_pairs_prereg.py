"""AB/BA order and prereg field comparison."""
import copy
import hashlib
import json
import pathlib
import tempfile
import unittest

import scriptload

perfkit = scriptload.perfkit


def prereg_body():
    return {
        "fingerprint": "f" * 64,
        "image_ids": {"control-api": "sha256:1"},
        "cpusets": {"control-api": "0-1"},
        "limits": {s: {"memory": 268435456, "nano_cpus": 1000000000}
                   for s in ("control-api", "gateway-a", "gateway-b")},
        "overrides": {"cpuset_plan": "lab", "control_api_cpus": 1},
        "parameters": {"pairs": 5, "first": "go"},
        "kind": "go-vs-java",
    }


class PairsTest(unittest.TestCase):
    def test_order_for_five_pairs(self):
        # Fails when pairs() stops swapping sides on odd pair indexes.
        self.assertEqual(list(perfkit.pairs(5, "go")), [
            (0, "go"), (0, "java"),
            (1, "java"), (1, "go"),
            (2, "go"), (2, "java"),
            (3, "java"), (3, "go"),
            (4, "go"), (4, "java"),
        ])
        self.assertEqual(list(perfkit.pairs(5, "java")), [
            (0, "java"), (0, "go"),
            (1, "go"), (1, "java"),
            (2, "java"), (2, "go"),
            (3, "go"), (3, "java"),
            (4, "java"), (4, "go"),
        ])


class PreregTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "prereg.json"

    def write(self, body):
        raw = json.dumps(body).encode()
        self.path.write_bytes(raw)
        return raw

    def test_each_field_mismatch_is_refused_and_the_hash_is_returned(self):
        # Fails when check_prereg stops comparing one of fingerprint, image_ids, cpusets, limits, overrides, parameters.
        # A missing field is a difference. The first field in that order is the one named.
        body = prereg_body()
        raw = self.write(body)
        digest = perfkit.check_prereg(self.path, dict(body))
        self.assertEqual(digest, hashlib.sha256(raw).hexdigest())
        fields = ("fingerprint", "image_ids", "cpusets", "limits", "overrides", "parameters")
        for field in fields:
            self.assertIn(field, perfkit.PREREG_FIELDS)
        for field in fields:
            run = dict(body)
            if field == "fingerprint":
                run[field] = "e" * 64
            elif field == "parameters":
                run[field] = {"pairs": 4, "first": "go"}
            else:
                run[field] = {"control-api": "other"}
            with self.assertRaises(perfkit.CheckFailed) as raised:
                perfkit.check_prereg(self.path, run)
            self.assertIn(field, str(raised.exception))
            missing = dict(body)
            del missing[field]
            with self.assertRaises(perfkit.CheckFailed) as raised:
                perfkit.check_prereg(self.path, missing)
            self.assertIn(field, str(raised.exception))
        both = dict(body)
        both["fingerprint"] = "e" * 64
        both["image_ids"] = {"control-api": "other"}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_prereg(self.path, both)
        self.assertIn("fingerprint", str(raised.exception))
        self.assertNotIn("image_ids", str(raised.exception))

    def test_java_only_counted_run_takes_the_variant_value(self):
        # Fails when check_prereg compares overrides without substituting variants[run.variant].
        body = prereg_body()
        body["kind"] = "java-only"
        body["variant_key"] = "gateway_mem_limit_mib"
        body["variants"] = {"A": 256, "B": 512}
        body["overrides"] = {"cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 256}
        self.write(body)
        run = copy.deepcopy(body)
        run["variant"] = "B"
        for gateway in ("gateway-a", "gateway-b"):
            run["limits"][gateway]["memory"] = 512 * 1024**2
        run["overrides"] = {"cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 512}
        perfkit.check_prereg(self.path, run)
        for service in ("gateway-a", "gateway-b", "control-api"):
            drift = copy.deepcopy(run)
            drift["limits"][service]["memory"] += 1
            with self.assertRaisesRegex(perfkit.CheckFailed, "limits differs"):
                perfkit.check_prereg(self.path, drift)
        run["overrides"] = {"cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 256}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_prereg(self.path, run)
        self.assertIn("overrides", str(raised.exception))
        run["overrides"] = {"cpuset_plan": "lab", "control_api_cpus": 2, "gateway_mem_limit_mib": 512}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_prereg(self.path, run)
        self.assertIn("overrides", str(raised.exception))


def full_prereg(kind, overrides, pairs=2):
    body = prereg_body()
    body["kind"] = kind
    body["overrides"] = overrides
    body["parameters"] = {"pairs": pairs, "first": "A"}
    return body


def write_matching_images(directory):
    """One images.json whose tag map equals the go-vs-java prereg image_ids."""
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "images.json"
    path.write_text(json.dumps([
        {"service": "control-api", "side": "go", "tag": "control-api", "image_id": "sha256:1"},
    ]))
    return path


class RunPairsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "prereg.json"
        self.images_a = write_matching_images(pathlib.Path(self.tmp.name) / "a")
        self.images_b = write_matching_images(pathlib.Path(self.tmp.name) / "b")
        self.calls = []

    def write(self, body):
        self.path.write_text(json.dumps(body))

    def variants(self, left, right):
        left = dict(left)
        right = dict(right)
        left.setdefault("images", str(self.images_a))
        right.setdefault("images", str(self.images_b))
        return {"A": left, "B": right}

    def runner(self, label, **kwargs):
        self.calls.append((label, kwargs.get("side")))
        return len(self.calls)

    def test_mismatched_overrides_java_opts_and_a_second_key_start_nothing(self):
        # Fails when a refused plan starts a run.
        overrides = {"cpuset_plan": "lab", "control_api_cpus": 1}
        self.write(full_prereg("go-vs-java", overrides))
        drifted = {"cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 512}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.run_pairs(self.path, self.variants(
                {"image_set": "go", "overrides": overrides},
                {"image_set": "java", "overrides": drifted},
            ), 2, "A", label_prefix="p4-1-", run_measurement=self.runner)
        self.assertIn("overrides", str(raised.exception))
        self.assertEqual(self.calls, [])

        opts = {"cpuset_plan": "lab", "java_opts_append": {"control-api": "-Dfrj.x=1"}}
        self.write(full_prereg("go-vs-java", opts))
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.run_pairs(self.path, self.variants(
                {"image_set": "go", "overrides": opts},
                {"image_set": "java", "overrides": opts},
            ), 2, "A", label_prefix="p4-1-", run_measurement=self.runner)
        self.assertIn("java_opts_append", str(raised.exception))
        self.assertEqual(self.calls, [])

        java_overrides = {"cpuset_plan": "lab", "gateway_mem_limit_mib": 256}
        body = full_prereg("java-only", java_overrides)
        body["variant_key"] = "gateway_mem_limit_mib"
        body["variants"] = {"A": 256, "B": 512}
        self.write(body)
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.run_pairs(self.path, self.variants(
                {"image_set": "java", "overrides": java_overrides},
                {"image_set": "java", "overrides": {
                    "cpuset_plan": "lab", "gateway_mem_limit_mib": 512, "control_api_cpus": 2}},
            ), 2, "A", label_prefix="p4-1-", run_measurement=self.runner)
        self.assertIn("control_api_cpus", str(raised.exception))
        self.assertEqual(self.calls, [])

    def test_same_java_images_accept_only_the_preregistered_option(self):
        options = {"A": "-Dfrj.sample=a", "B": "-Dfrj.sample=b"}
        rows = [{"service": "control-api", "side": "java", "tag": "sample:java", "image_id": "sha256:1"}]
        self.images_a.write_text(json.dumps(rows))
        self.write({**full_prereg("java-only", {}), "variant_key": "java_opts_append.control-api",
                    "variants": options, "image_ids": {"sample:java": "sha256:1"}})
        variants = {letter: {"image_set": "java", "images": str(self.images_a),
                             "overrides": {"java_opts_append": {"control-api": opts}}}
                    for letter, opts in options.items()}
        perfkit.run_pairs(self.path, variants, 2, "A", label_prefix="sample-", run_measurement=self.runner)
        self.assertEqual([label for label, _side in self.calls],
                         ["sample-p0-a", "sample-p0-b", "sample-p1-b", "sample-p1-a"])
        self.calls.clear()
        variants["B"]["overrides"]["gateway_mem_limit_mib"] = 512
        with self.assertRaisesRegex(perfkit.CheckFailed, "gateway_mem_limit_mib differs"):
            perfkit.run_pairs(self.path, variants, 2, "A", label_prefix="sample-", run_measurement=self.runner)
        self.assertEqual(self.calls, [])

    def test_valid_plan_runs_in_ab_ba_order(self):
        # Fails when the runs are not in pairs() order, or when a valid plan starts nothing.
        overrides = {"cpuset_plan": "lab", "control_api_cpus": 1}
        self.write(full_prereg("go-vs-java", overrides))
        codes = perfkit.run_pairs(self.path, self.variants(
            {"image_set": "go", "overrides": overrides},
            {"image_set": "java", "overrides": overrides},
        ), 2, "A", label_prefix="p4-1-", run_measurement=self.runner)
        self.assertEqual(self.calls, [
            ("p4-1-p0-a", "go"),
            ("p4-1-p0-b", "java"),
            ("p4-1-p1-b", "java"),
            ("p4-1-p1-a", "go"),
        ])
        self.assertEqual(codes, [1, 2, 3, 4])

    def test_schedule_drift_starts_no_attempts(self):
        body = full_prereg("go-vs-java", {}, pairs=5)
        self.write(body)
        variants = self.variants({"image_set": "go"}, {"image_set": "java"})
        for n, first in ((1, "A"), (5, "B"), (1, "B")):
            with self.assertRaises(perfkit.CheckFailed):
                perfkit.run_pairs(self.path, variants, n, first, label_prefix="lab-", run_measurement=self.runner)
            self.assertEqual(self.calls, [])

    def test_a_bad_label_prefix_starts_nothing(self):
        # Fails when an upper-case or too-long prefix starts a run.
        overrides = {"cpuset_plan": "lab", "control_api_cpus": 1}
        self.write(full_prereg("go-vs-java", overrides, pairs=1))
        variants = self.variants(
            {"image_set": "go", "overrides": overrides},
            {"image_set": "java", "overrides": overrides},
        )
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.run_pairs(self.path, variants, 1, "A", label_prefix="Bad-", run_measurement=self.runner)
        self.assertIn("Bad-p0-a", str(raised.exception))
        self.assertEqual(self.calls, [])
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.run_pairs(self.path, variants, 1, "A", label_prefix="a" * 60, run_measurement=self.runner)
        self.assertIn("a" * 60 + "p0-a", str(raised.exception))
        self.assertEqual(self.calls, [])

    def test_a_variant_without_images_starts_nothing(self):
        # Fails when a missing images.json still starts a run.
        overrides = {"cpuset_plan": "lab", "control_api_cpus": 1}
        self.write(full_prereg("go-vs-java", overrides, pairs=1))
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.run_pairs(self.path, {
                "A": {"image_set": "go", "overrides": overrides},
                "B": {"image_set": "java", "images": str(self.images_b), "overrides": overrides},
            }, 1, "A", label_prefix="lab-", run_measurement=self.runner)
        self.assertIn("images.json is required", str(raised.exception))
        self.assertEqual(self.calls, [])

    def test_prereg_experiment_parameters_are_the_allowed_list(self):
        # Fails when a caller list that differs from prereg.json is accepted, or when the prereg list is ignored.
        overrides = {"cpuset_plan": "lab", "control_api_cpus": 1}
        body = full_prereg("go-vs-java", overrides, pairs=1)
        body["experiment_parameters"] = ["ExitOnOutOfMemoryError"]
        self.write(body)
        seen = []

        def runner(_label, **kwargs):
            seen.append(kwargs.get("experiment_parameters"))
            return 0

        perfkit.run_pairs(self.path, self.variants(
            {"image_set": "go", "overrides": overrides},
            {"image_set": "java", "overrides": overrides},
        ), 1, "A", label_prefix="lab-", run_measurement=runner)
        self.assertEqual(seen, [["ExitOnOutOfMemoryError"], ["ExitOnOutOfMemoryError"]])
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.run_pairs(self.path, self.variants(
                {"image_set": "go", "overrides": overrides},
                {"image_set": "java", "overrides": overrides},
            ), 1, "A", label_prefix="lab-", run_measurement=self.runner,
               experiment_parameters=["MaxDirectMemorySize"])
        self.assertIn("experiment_parameters differs", str(raised.exception))
        self.assertEqual(self.calls, [])


def _image_rows(suffix):
    rows = []
    for service in ("control-api", "dispatcher", "stream-gateway"):
        rows.append({
            "service": service, "side": "java",
            "tag": f"{service}-java-{suffix}",
            "image_id": f"sha256:{service}-{suffix}",
        })
    rows.append({
        "service": "device-sim", "side": "go",
        "tag": "device-sim-go", "image_id": "sha256:device-sim-go",
    })
    return rows


class ImageSetVariantTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.path_a = base / "images-a.json"
        self.path_b = base / "images-b.json"
        self.rows_a = _image_rows("a")
        self.rows_b = _image_rows("b")
        self.path_a.write_text(json.dumps(self.rows_a))
        self.path_b.write_text(json.dumps(self.rows_b))
        self.ids_a = {row["tag"]: row["image_id"] for row in self.rows_a}
        self.ids_b = {row["tag"]: row["image_id"] for row in self.rows_b}
        self.prereg = base / "prereg.json"
        self.body = {
            "fingerprint": "f" * 64,
            "image_ids": None,
            "cpusets": {"control-api": "0-1"},
            "limits": {"control-api": {"memory": 1}},
            "overrides": {},
            "parameters": {"pairs": 1, "first": "A"},
            "kind": "java-only",
            "variant_key": "image_set",
            "variants": {
                "A": {"images": str(self.path_a), "image_ids": self.ids_a},
                "B": {"images": str(self.path_b), "image_ids": self.ids_b},
            },
        }
        self.prereg.write_text(json.dumps(self.body))
        self.calls = []

    def runner(self, label, **kwargs):
        self.calls.append((label, kwargs.get("side"), kwargs.get("images_id")))
        return 0

    def test_plan_accepts_two_java_image_sets_and_refuses_a_swap(self):
        # Fails when a Java-only pair that differs only in the image set is refused,
        # or when B's image ids may be A's, or when A may point at B's images.json.
        perfkit.run_pairs(self.prereg, {
            "A": {"image_set": "java", "images": str(self.path_a), "overrides": {}},
            "B": {"image_set": "java", "images": str(self.path_b), "overrides": {}},
        }, 1, "A", label_prefix="lab-", run_measurement=self.runner)
        self.assertEqual(self.calls, [
            ("lab-p0-a", "java", str(self.path_a)),
            ("lab-p0-b", "java", str(self.path_b)),
        ])
        shared = {
            "kind": "java-only",
            "fingerprint": "f" * 64,
            "cpusets": {"control-api": "0-1"},
            "limits": {"control-api": {"memory": 1}},
            "overrides": {},
            "parameters": {"pairs": 1, "first": "A"},
            "image_set": "java",
        }
        run_b = dict(shared, variant="B", images=str(self.path_b), image_ids=dict(self.ids_a))
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_prereg(self.prereg, run_b)
        self.assertIn("image_ids differs", str(raised.exception))
        run_a = dict(shared, variant="A", images=str(self.path_b), image_ids=dict(self.ids_a))
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_prereg(self.prereg, run_a)
        self.assertIn("images differs", str(raised.exception))
        accepted_a = dict(shared, variant="A", images=str(self.path_a), image_ids=dict(self.ids_a))
        accepted_b = dict(shared, variant="B", images=str(self.path_b), image_ids=dict(self.ids_b))
        perfkit.check_prereg(self.prereg, accepted_a)
        perfkit.check_prereg(self.prereg, accepted_b)


if __name__ == "__main__":
    unittest.main()
