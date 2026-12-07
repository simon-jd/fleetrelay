"""Java-only variant pairs differ only in their variant key (P5-1 Scope 2, I3)."""
import copy
import json
import os
import pathlib
import unittest

import scriptload

variants = scriptload.load("variants", os.path.join(scriptload.PERF, "variants.py"))
EVIDENCE = pathlib.Path(scriptload.REPO) / "docs" / "evidence" / "2026-12-05-phase4-closed-loop-instrument"


def run_record(variant="A", opts="-XX:+UseG1GC"):
    return {
        "variant": variant, "kind": "java-only", "label": f"p5-6-gc-k0-{variant}",
        "overrides": {"java_opts_append": {"gateway-a": opts, "gateway-b": opts}, "gateway_mem_limit_mib": 256},
        "java_tool_options": {"gateway-a": "-Xss512k " + opts},
        "flags": {"gateway-a": {"UseG1GC": opts == "-XX:+UseG1GC", "UseZGC": opts == "-XX:+UseZGC"}},
        "limits": {"gateway-a": {"memory": 268435456, "nano_cpus": 1000000000, "cpuset": "4"},
                   "control-api": {"memory": 268435456}},
        "cpusets": {"gateway-a": "4", "control-api": "0"},
        "parameters": {"sessions": 1000, "rate": 200, "warmup_s": 60},
        "image_ids": {"fleetrelay-perf-stream-gateway:java-abc": "sha256:1"},
        "start": "2026-12-08T00:00:00Z",
    }


def both(record, opts):
    record["overrides"]["java_opts_append"]["gateway-b"] = opts
    return record


class VariantKeyTest(unittest.TestCase):
    def test_keys(self):
        # Fails when a key outside the phase-5 overrides becomes a variant key, or one of them is refused.
        for key in ("java_opts_append.gateway-a", "image_set", "dispatcher_mem_limit_mib", "gateway_cpus",
                    "control_api_mem_limit_mib", "gateway_mem_limit_mib", "control_api_cpus", "cpuset_plan"):
            self.assertTrue(variants.variant_key_ok(key), key)
        for key in ("java_opts_append.", "java_opts_append.a.b", "java_opts_append.*", "parameters.sessions",
                    "pids_limit", "sessions", None):
            self.assertFalse(variants.variant_key_ok(key), key)
        with self.assertRaises(variants.VariantError):
            variants.allowed_paths("sessions")


class CheckPairTest(unittest.TestCase):
    def test_a_pair_differing_in_its_key_passes(self):
        # Fails when a pair that differs only in gateway-a's appended options (and what they set) is refused.
        a = run_record("A", "-XX:+UseG1GC")
        b = run_record("B", "-XX:+UseZGC")
        b["overrides"]["java_opts_append"]["gateway-b"] = "-XX:+UseG1GC"
        keyed = variants.check_pair(a, b, "java_opts_append.gateway-a", ignore=("label", "start"))
        self.assertIn("overrides.java_opts_append.gateway-a", keyed)
        self.assertIn("flags.gateway-a.UseZGC", keyed)

    def test_a_pair_differing_in_two_keys_is_refused(self):
        # Fails when a second difference (another service's options, a limit, a parameter, an image id) passes.
        a = run_record("A", "-XX:+UseG1GC")
        changes = [
            lambda r: r["overrides"]["java_opts_append"].__setitem__("gateway-b", "-XX:+UseZGC"),
            lambda r: r["overrides"].__setitem__("gateway_mem_limit_mib", 320),
            lambda r: r["parameters"].__setitem__("sessions", 900),
            lambda r: r["image_ids"].__setitem__("fleetrelay-perf-stream-gateway:java-abc", "sha256:2"),
            lambda r: r["limits"]["control-api"].__setitem__("memory", 1),
            lambda r: r["parameters"].pop("warmup_s"),
        ]
        for change in changes:
            b = run_record("B", "-XX:+UseZGC")
            b["overrides"]["java_opts_append"]["gateway-b"] = "-XX:+UseG1GC"
            change(b)
            with self.assertRaisesRegex(variants.VariantError, "outside the variant key"):
                variants.check_pair(a, b, "java_opts_append.gateway-a", ignore=("label", "start"))

    def test_a_pair_not_differing_in_its_key_is_refused(self):
        # Fails when an A/B pair whose variant key has the same value on both sides passes as a comparison.
        a, b = run_record("A"), run_record("B")
        with self.assertRaisesRegex(variants.VariantError, "do not differ"):
            variants.check_pair(a, b, "java_opts_append.gateway-a", ignore=("label",))

    def test_memory_key_explains_its_limits_only(self):
        # Fails when a dispatcher memory variant may also change another service's limit.
        a = {"variant": "A", "overrides": {"dispatcher_mem_limit_mib": 256},
             "limits": {"dispatcher": {"memory": 256 << 20}, "gateway-a": {"memory": 256 << 20}}}
        b = copy.deepcopy(a)
        b["variant"] = "B"
        b["overrides"]["dispatcher_mem_limit_mib"] = 192
        b["limits"]["dispatcher"]["memory"] = 192 << 20
        self.assertEqual(variants.check_pair(a, b, "dispatcher_mem_limit_mib"),
                         ["limits.dispatcher.memory", "overrides.dispatcher_mem_limit_mib"])
        b["limits"]["gateway-a"]["memory"] = 192 << 20
        with self.assertRaises(variants.VariantError):
            variants.check_pair(a, b, "dispatcher_mem_limit_mib")

    def test_differing_paths(self):
        # Fails when a path present on one side only, or a changed list item, is not reported.
        self.assertEqual(variants.differing_paths({"a": [1, 2], "b": {}}, {"a": [1, 3], "c": 1}),
                         ["a.1", "b", "c"])
        self.assertEqual(variants.differing_paths({"a": 1.0}, {"a": 1.0}), [])


def whole_run(variant="A", opts="-XX:+UseSerialGC", n=0):
    """A run.json in the shape perfkit and the loadgen runner write, with the per-run values of attempt n."""
    return {
        "label": f"p5-1-st-aa-p0-{variant.lower()}{n}", "project": f"frj-p5-1-st-aa-p0-{n}",
        "out": f"build/perf/x{n}", "start": f"2026-12-07T06:0{n}:00Z", "end": f"2026-12-07T06:0{n}:59Z",
        "variant": variant, "kind": "java-aa", "side": "java", "device_side": "go", "pair": 0, "order": [[0, "A"]],
        "fingerprint": "f" * 64, "prereg_sha256": "p" * 64, "prereg_cell": "aa", "cpuset_plan": "lab",
        "overrides": {"java_opts_append": {"gateway-a": opts}}, "override_sha256": f"o-{opts}",
        "java_tool_options": {"gateway-a": {"image": "-Xss512k", "appended": opts}},
        "flags": {"services": {"gateway-a": {"image_sha256": f"img-{n}", "generated_sha256": f"gen-{n}",
                                             "caps": [{"name": "MaxHeapSize", "image": 134217728,
                                                       "generated": 134217728}],
                                             "limits": {"memory": 268435456}}}},
        "limits": {"gateway-a": {"memory": 268435456, "nano_cpus": 1000000000, "cpuset": "4"},
                   "control-api": {"memory": 268435456, "nano_cpus": 1000000000, "cpuset": "0"}},
        "cpusets": {"gateway-a": "4", "control-api": "0"},
        "parameters": {"label": f"p5-1-st-aa-p0-{n}", "sessions": 100, "rate": 50.0,
                       "java_opts": {"gateway-a": opts}},
        "image_ids": {"control-api": "sha256:1"}, "images_sha256": "i" * 64,
        "services": {"gateway-a": {"container_id": f"c{n}", "address": f"172.18.0.{n + 2}"}},
        "addresses": {"gateway-a": f"172.18.0.{n + 2}"}, "samplers": [{"pid": 1000 + n}],
        "steps": [{"step": "loadgen", "at": f"t{n}"}], "published": {"at": f"p{n}"},
        "verified_stack": {"gateway-a": {"HostConfig": {"Memory": 268435456}}},
        "jvm_record_plan": {"gateway-a": ["gc"]}, "jvm_records": {"gateway-a": {"gc": {"sha256": f"g{n}"}}},
        "exit_code": 0, "verdict": "passed",
    }


class WholeRunTest(unittest.TestCase):
    """Review R1-2: the helpers on whole run.json records, which differ between any two attempts in their own
    identity, containers, times, results and the PrintFlagsFinal text's SHA-256."""

    def test_aa_halves_pass_and_any_other_difference_is_refused(self):
        a, b = whole_run("A", n=0), whole_run("B", n=1)
        self.assertEqual(variants.check_aa(a, b), [])
        # A difference outside the per-run fields (another limit, the options, a parameter, a capped flag).
        for change in (lambda r: r["limits"]["control-api"].__setitem__("memory", 1),
                       lambda r: r["overrides"]["java_opts_append"].__setitem__("gateway-a", "-XX:+UseG1GC"),
                       lambda r: r["parameters"].__setitem__("sessions", 200),
                       lambda r: r["flags"]["services"]["gateway-a"]["caps"][0].__setitem__("generated", 1),
                       lambda r: r.__setitem__("prereg_sha256", "q" * 64),
                       lambda r: r.__setitem__("jvm_record_plan", {})):
            changed = whole_run("B", n=1)
            change(changed)
            with self.assertRaisesRegex(variants.VariantError, "A/A halves differ"):
                variants.check_aa(a, changed)

    def test_one_key_passes_and_two_keys_are_refused_on_whole_runs(self):
        a = whole_run("A", "-XX:+UseG1GC", n=0)
        b = whole_run("B", "-XX:+UseZGC", n=1)
        keyed = variants.check_runs(a, b, "java_opts_append.gateway-a")
        self.assertIn("overrides.java_opts_append.gateway-a", keyed)
        self.assertIn("parameters.java_opts.gateway-a", keyed)
        b["limits"]["control-api"]["memory"] = 512 << 20
        with self.assertRaisesRegex(variants.VariantError, r"outside the variant key.*limits.control-api.memory"):
            variants.check_runs(a, b, "java_opts_append.gateway-a")
        with self.assertRaisesRegex(variants.VariantError, "do not differ"):
            variants.check_runs(a, whole_run("B", "-XX:+UseG1GC", n=1), "java_opts_append.gateway-a")
        # Without PER_RUN, check_pair itself sees the per-run fields.
        with self.assertRaisesRegex(variants.VariantError, "outside the variant key"):
            variants.check_pair(a, whole_run("B", "-XX:+UseZGC", n=1), "java_opts_append.gateway-a")

    def test_a_memory_variant_explains_the_service_flags(self):
        a = whole_run("A", n=0)
        a["overrides"]["gateway_mem_limit_mib"] = 256
        b = copy.deepcopy(whole_run("B", n=1))
        b["overrides"]["gateway_mem_limit_mib"] = 384
        b["limits"]["gateway-a"]["memory"] = 384 << 20
        b["flags"]["services"]["gateway-a"]["limits"]["memory"] = 384 << 20
        self.assertIn("limits.gateway-a.memory", variants.check_runs(a, b, "gateway_mem_limit_mib"))


class ImagesTest(unittest.TestCase):
    def images(self):
        return json.loads((EVIDENCE / "images.json").read_text())

    def test_image_set_pair_differs_only_in_the_named_service(self):
        # Fails when an image set differing in the gateway image is refused, or one differing in another service
        # (or built from another commit) passes.
        a = [e for e in self.images() if e["side"] == "java"]
        b = copy.deepcopy(a)
        gateway = next(e for e in b if e["service"] == "stream-gateway")
        gateway["tag"] = "fleetrelay-perf-stream-gateway:java-pin21-444ddfb24435"
        gateway["image_id"] = "sha256:" + "f" * 64
        self.assertEqual(variants.check_images_variants(a, b, ["stream-gateway"]), ["stream-gateway/java"])
        with self.assertRaisesRegex(variants.VariantError, "names only"):
            variants.check_images_variants(a, b, ["control-api"])
        c = copy.deepcopy(b)
        c[0]["git_sha"] = "0" * 40
        with self.assertRaisesRegex(variants.VariantError, "one commit"):
            variants.check_images_variants(a, c, ["stream-gateway"])
        with self.assertRaisesRegex(variants.VariantError, "identical"):
            variants.check_images_variants(a, copy.deepcopy(a), ["stream-gateway"])
        with self.assertRaisesRegex(variants.VariantError, "different services"):
            variants.check_images_variants(a, b[1:], ["stream-gateway"])
        self.assertEqual(variants.check_images_variants({"images": a}, {"images": b}, ["stream-gateway"]),
                         ["stream-gateway/java"])


if __name__ == "__main__":
    unittest.main()
