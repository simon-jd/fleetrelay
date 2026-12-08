"""P5-15 scope 2: multi-service JVM option groups java_opts_append[<service>,...] (perfkit and variants.py).
Invariants I1 (the single-service key is unchanged) and I2 (a pair differs only in its variant key)."""
import copy
import json
import pathlib
import shutil
import tempfile
import unittest

import scriptload

perfkit = scriptload.perfkit
variants = scriptload.load("perf_variants_p515_groups", str(pathlib.Path(scriptload.PERF) / "variants.py"))

GROUP = "java_opts_append[gateway-a,gateway-b]"
SERIAL, G1 = "-XX:+UseSerialGC", "-XX:+UseG1GC"
GROUP_VALUES = {"A": SERIAL, "B": G1}
PREREG = {"kind": "java-only", "variant_key": GROUP, "variants": {"A": SERIAL, "B": G1},
          "overrides": {"java_opts_append": {"gateway-a": SERIAL, "gateway-b": SERIAL}}}


def _run(letter, a, b, extra=None, kind="java-only"):
    bucket = {"gateway-a": a, "gateway-b": b}
    bucket.update(extra or {})
    return {"kind": kind, "variant": letter, "image_set": "java", "images": "images.json", "device_side": "go",
            "overrides": {"java_opts_append": bucket}, "parameters": {"mode": "open"}}


class SpellingTest(unittest.TestCase):
    def test_canonical_spelling(self):
        # Fails when a sorted group of two or more application services is not a variant key.
        self.assertEqual(perfkit.group_services(GROUP), ("gateway-a", "gateway-b"))
        four = "java_opts_append[control-api,dispatcher,gateway-a,gateway-b]"
        self.assertEqual(perfkit.group_services(four), tuple(sorted(perfkit.APP_SERVICES)))
        self.assertEqual(perfkit.group_key(["gateway-b", "control-api", "gateway-a"]),
                         "java_opts_append[control-api,gateway-a,gateway-b]")
        for key in (GROUP, four):
            self.assertTrue(perfkit._variant_key_ok(key))
            self.assertTrue(variants.variant_key_ok(key))
            self.assertEqual(variants.group_services(key), perfkit.group_services(key))
        self.assertIsNone(perfkit.group_services("java_opts_append.gateway-a"))
        self.assertIsNone(variants.group_services("image_set"))

    def test_refused_spellings(self):
        # Negative controls: an unknown or repeated service, a single service, another order, white space.
        cases = {"java_opts_append[gateway-a,gateway-x]": "not an application service",
                 "java_opts_append[gateway-a,gateway-a]": "named twice",
                 "java_opts_append[gateway-a]": "two or more",
                 "java_opts_append[gateway-b,gateway-a]": "sorted order",
                 "java_opts_append[gateway-a, gateway-b]": "white space",
                 "java_opts_append[gateway-a,,gateway-b]": "empty name",
                 "java_opts_append[device-1,gateway-a]": "not an application service",
                 "java_opts_append[gateway-a,gateway-b": "ends with ]"}
        for key, reason in cases.items():
            with self.assertRaises(perfkit.SetupError, msg=key) as raised:
                perfkit.group_services(key)
            self.assertIn(reason, str(raised.exception))
            with self.assertRaises(perfkit.SetupError):
                perfkit.check_variant_key(key)
            self.assertFalse(perfkit._variant_key_ok(key), key)
            self.assertFalse(variants.variant_key_ok(key), key)
            with self.assertRaises(variants.VariantError, msg=key):
                variants.allowed_paths(key)

    def test_one_parser_and_one_service_list(self):
        # Fails when perfkit and variants.py drift apart on the application services or the group spelling.
        self.assertEqual(sorted(variants.APP_SERVICES), sorted(perfkit.APP_SERVICES))
        self.assertEqual(perfkit.GROUP_KEY_PREFIX, variants.GROUP_PREFIX)
        self.assertEqual(perfkit.NEVER_VARIANT_KEYS, variants.NEVER_VARIANT_KEYS)

    def test_single_service_key_is_unchanged(self):
        # I1: java_opts_append.<service> keeps its paths and its one service.
        self.assertTrue(perfkit._variant_key_ok("java_opts_append.gateway-a"))
        self.assertEqual(perfkit._key_services("java_opts_append.gateway-a"), ("gateway-a",))
        self.assertEqual(variants.allowed_paths("java_opts_append.gateway-a"),
                         ["variant", "overrides.java_opts_append.gateway-a", "java_tool_options.gateway-a",
                          "java_tool_options.gateway-a.*", "flags.gateway-a", "flags.gateway-a.*",
                          "flags.services.gateway-a", "parameters.java_opts.gateway-a", "override_sha256"])
        self.assertEqual(variants.expand_java_opts("java_opts_append.gateway-a", "-Dx=1"), {"gateway-a": "-Dx=1"})


class WithVariantTest(unittest.TestCase):
    def test_every_named_service_gets_the_value(self):
        for letter, value in (("A", SERIAL), ("B", G1)):
            overrides = perfkit._with_variant(PREREG, {"variant": letter}, "overrides")
            self.assertEqual(overrides, {"java_opts_append": {"gateway-a": value, "gateway-b": value}})

    def test_unnamed_services_keep_the_cell_value(self):
        prereg = copy.deepcopy(PREREG)
        prereg["overrides"]["java_opts_append"]["control-api"] = "-Dfrj.x=1"
        overrides = perfkit._with_variant(prereg, {"variant": "B"}, "overrides")
        self.assertEqual(overrides["java_opts_append"], {"gateway-a": G1, "gateway-b": G1, "control-api": "-Dfrj.x=1"})

    def test_bad_group_refused_as_a_check(self):
        prereg = dict(PREREG, variant_key="java_opts_append[gateway-b,gateway-a]")
        with self.assertRaises(perfkit.CheckFailed):
            perfkit._with_variant(prereg, {"variant": "A"}, "overrides")


class PerfkitPairTest(unittest.TestCase):
    def test_group_pair_accepted(self):
        self.assertEqual(perfkit.derive_kind(_run("A", SERIAL, SERIAL), _run("B", G1, G1), PREREG), "java-only")
        perfkit.check_pair(_run("A", SERIAL, SERIAL), _run("B", G1, G1), PREREG)
        perfkit.check_pair(_run("B", G1, G1), _run("A", SERIAL, SERIAL), PREREG)

    def test_one_named_service_with_the_other_value_refused(self):
        # Negative control: gateway-b carries variant A's value in the B half.
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(_run("A", SERIAL, SERIAL), _run("B", G1, SERIAL), PREREG)
        self.assertIn(GROUP, str(raised.exception))
        # A group's value in a run is per service (item 2a).
        self.assertEqual(perfkit._parameter_value(_run("B", G1, SERIAL), GROUP), {"gateway-a": G1, "gateway-b": SERIAL})
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(_run("A", SERIAL, G1), _run("B", G1, G1), PREREG)
        missing = _run("B", G1, G1)
        del missing["overrides"]["java_opts_append"]["gateway-b"]
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(_run("A", SERIAL, SERIAL), missing, PREREG)

    def test_unnamed_service_or_anything_else_refused(self):
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(_run("A", SERIAL, SERIAL, {"control-api": SERIAL}),
                               _run("B", G1, G1, {"control-api": G1}), PREREG)
        self.assertIn("java_opts_append.control-api differs", str(raised.exception))
        perfkit.check_pair(_run("A", SERIAL, SERIAL, {"control-api": SERIAL}),
                           _run("B", G1, G1, {"control-api": SERIAL}), PREREG)
        b = _run("B", G1, G1)
        b["overrides"]["gateway_mem_limit_mib"] = 384
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(_run("A", SERIAL, SERIAL), b, PREREG)
        b = _run("B", G1, G1)
        b["parameters"] = {"mode": "idle"}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(_run("A", SERIAL, SERIAL), b, PREREG)

    def test_group_aa_pair(self):
        prereg = dict(PREREG, kind="java-aa", variants={"A": SERIAL, "B": SERIAL})
        a, b = _run("A", SERIAL, SERIAL, kind="java-aa"), _run("B", SERIAL, SERIAL, kind="java-aa")
        self.assertEqual(perfkit.derive_kind(a, b, prereg), "java-aa")
        perfkit.check_pair(a, b, prereg)
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(a, _run("B", SERIAL, G1, kind="java-aa"), prereg)

    def test_prereg_comparison_of_a_half(self):
        prereg = {"fingerprint": "f", "image_ids": {}, "cpusets": {}, "limits": {}, "parameters": {},
                  "kind": "java-only", "variant_key": GROUP, "variants": {"A": SERIAL, "B": G1},
                  "overrides": {"java_opts_append": {"gateway-a": SERIAL, "gateway-b": SERIAL}}}
        run = {"fingerprint": "f", "image_ids": {}, "cpusets": {}, "limits": {}, "parameters": {}, "variant": "B",
               "overrides": {"java_opts_append": {"gateway-a": G1, "gateway-b": G1}}}
        perfkit._check_prereg_values(prereg, run)
        run["overrides"]["java_opts_append"]["gateway-b"] = SERIAL
        with self.assertRaises(perfkit.CheckFailed):
            perfkit._check_prereg_values(prereg, run)


class RunPairsTest(unittest.TestCase):
    def _images(self, root):
        rows = [{"service": s, "side": side, "tag": f"{s}-{side}", "image_id": f"sha256:{s}-{side}"}
                for s in ("control-api", "dispatcher", "stream-gateway", "device-sim") for side in ("go", "java")]
        path = root / "images.json"
        path.write_text(json.dumps(rows))
        return path, {row["tag"]: row["image_id"] for row in rows}

    def test_each_half_gets_its_value_on_every_named_service(self):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        images, ids = self._images(root)
        prereg = {"fingerprint": "f", "image_ids": ids, "cpusets": {}, "limits": {},
                  "overrides": {"java_opts_append": {"gateway-a": SERIAL, "gateway-b": SERIAL}},
                  "parameters": {"pairs": 1, "first": "A", "mode": "open"},
                  "kind": "java-only", "variant_key": GROUP, "variants": {"A": SERIAL, "B": G1}}
        path = root / "prereg.json"
        path.write_text(json.dumps(prereg))
        handed = {}
        for letter in ("A", "B"):
            handed[letter] = {"image_set": "java", "images": str(images),
                              "overrides": perfkit._with_variant(prereg, {"variant": letter}, "overrides")}
        calls = []
        codes = perfkit.run_pairs(path, handed, 1, "A", label_prefix="lab-p515-g-",
                                  run_measurement=lambda label, **kw: calls.append((label, kw)) or 0)
        self.assertEqual(codes, [0, 0])
        self.assertEqual([c[0] for c in calls], ["lab-p515-g-p0-a", "lab-p515-g-p0-b"])
        self.assertEqual(calls[0][1]["override_kwargs"]["java_opts_append"], {"gateway-a": SERIAL,
                                                                               "gateway-b": SERIAL})
        self.assertEqual(calls[1][1]["override_kwargs"]["java_opts_append"], {"gateway-a": G1, "gateway-b": G1})
        # A half whose overrides carry the other value on one named service is refused before the first attempt.
        handed["B"]["overrides"]["java_opts_append"]["gateway-b"] = SERIAL
        calls.clear()
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.run_pairs(path, handed, 1, "A", label_prefix="lab-p515-g2-",
                              run_measurement=lambda label, **kw: calls.append(label) or 0)
        self.assertEqual(calls, [])

    def test_bad_group_cell_refused_before_any_attempt(self):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        images, ids = self._images(root)
        for key in ("java_opts_append[gateway-a,gateway-x]", "java_opts_append[gateway-a,gateway-a]"):
            path = root / "prereg.json"
            path.write_text(json.dumps({"fingerprint": "f", "image_ids": ids, "kind": "java-only", "variant_key": key,
                                        "variants": {"A": SERIAL, "B": G1}, "overrides": {},
                                        "parameters": {"pairs": 1, "first": "A"}}))
            calls = []
            with self.assertRaises(perfkit.SetupError):
                perfkit.run_pairs(path, {"A": {"image_set": "java", "images": str(images)},
                                         "B": {"image_set": "java", "images": str(images)}}, 1, "A",
                                  label_prefix="lab-p515-g3-", run_measurement=lambda *a, **k: calls.append(a))
            self.assertEqual(calls, [])


def _record(letter, a, b, other=None):
    rec = {"variant": letter, "overrides": {"java_opts_append": {"gateway-a": a, "gateway-b": b}},
           "java_tool_options": {"gateway-a": {"appended": a}, "gateway-b": {"appended": b}},
           "flags": {"gateway-a": {"UseSerialGC": a == SERIAL}, "gateway-b": {"UseSerialGC": b == SERIAL}},
           "limits": {"gateway-a": {"memory": 268435456}}}
    if other is not None:
        rec["overrides"]["java_opts_append"]["control-api"] = other
    return rec


class VariantsHelperTest(unittest.TestCase):
    def test_allowed_paths_cover_every_named_service(self):
        paths = variants.allowed_paths(GROUP)
        for service in ("gateway-a", "gateway-b"):
            self.assertIn(f"overrides.java_opts_append.{service}", paths)
            self.assertIn(f"flags.{service}.*", paths)
        self.assertNotIn("overrides.java_opts_append.control-api", paths)

    def test_group_pair_accepted_and_controls_refused(self):
        keyed = variants.check_pair(_record("A", SERIAL, SERIAL), _record("B", G1, G1), GROUP, values=GROUP_VALUES)
        self.assertIn("overrides.java_opts_append.gateway-b", keyed)
        # One named service with the other variant's value.
        with self.assertRaises(variants.VariantError) as raised:
            variants.check_pair(_record("A", SERIAL, SERIAL), _record("B", G1, SERIAL), GROUP, values=GROUP_VALUES)
        self.assertIn("gateway-b carries the same value in both variants", str(raised.exception))
        # An unnamed service that differs.
        with self.assertRaises(variants.VariantError):
            variants.check_pair(_record("A", SERIAL, SERIAL, "x"), _record("B", G1, G1, "y"), GROUP,
                                values=GROUP_VALUES)
        variants.check_pair(_record("A", SERIAL, SERIAL, "x"), _record("B", G1, G1, "x"), GROUP, values=GROUP_VALUES)
        # A limit that differs.
        b = _record("B", G1, G1)
        b["limits"]["gateway-a"]["memory"] = 1
        with self.assertRaises(variants.VariantError):
            variants.check_pair(_record("A", SERIAL, SERIAL), b, GROUP, values=GROUP_VALUES)
        # No difference at all.
        with self.assertRaises(variants.VariantError):
            variants.check_pair(_record("A", SERIAL, SERIAL), _record("B", SERIAL, SERIAL), GROUP,
                                values=GROUP_VALUES)

    def test_group_key_requires_preregistered_values(self):
        a, b = _record("A", SERIAL, SERIAL), _record("B", G1, G1)
        for call in (variants.check_pair, variants.check_runs):
            with self.assertRaises(variants.VariantError) as raised:
                call(a, b, GROUP)
            self.assertIn(GROUP, str(raised.exception))
            self.assertIn("the preregistered values are needed", str(raised.exception))

    def test_swapped_group_pair_with_values_is_refused(self):
        # Each named service carries the other variant's value. They differ, so only the preregistered values catch it.
        swapped = (_record("A", SERIAL, G1), _record("B", G1, SERIAL))
        for call in (variants.check_pair, variants.check_runs):
            with self.assertRaises(variants.VariantError) as raised:
                call(*swapped, GROUP, values=GROUP_VALUES)
            self.assertIn("does not carry variant", str(raised.exception))

    def test_group_pair_with_values_is_accepted(self):
        pair = (_record("A", SERIAL, SERIAL), _record("B", G1, G1))
        keyed = variants.check_pair(*pair, GROUP, values=GROUP_VALUES)
        self.assertIn("overrides.java_opts_append.gateway-a", keyed)
        self.assertIn("overrides.java_opts_append.gateway-b", keyed)
        variants.check_runs(*pair, GROUP, values=GROUP_VALUES)


class EchoTest(unittest.TestCase):
    """The JVM's own echo of JAVA_TOOL_OPTIONS, recorded per service that appends options (a group's named services
    and any other service with options)."""

    def test_echo_recorded_and_checked(self):
        generated = "-Xss512k -XX:+UseSerialGC"
        logs = {"cid-a": (0, "service started\n", f"Picked up JAVA_TOOL_OPTIONS: {generated}\n"),
                "cid-b": (0, "", "Picked up JAVA_TOOL_OPTIONS: -Xss512k -XX:+UseG1GC\n"),
                "cid-c": (0, "no echo here\n", ""), "cid-d": (1, "", "no such container")}
        calls = []

        def capture(argv):
            calls.append(argv)
            return logs[argv[-1]]
        rows = {"gateway-a": {"generated": generated}}
        perfkit.record_tool_options_echo({"gateway-a": {"container_id": "cid-a"}}, rows, capture=capture)
        self.assertEqual(rows["gateway-a"]["echo"], generated)
        self.assertEqual(calls, [["docker", "logs", "cid-a"]])
        rows = {"gateway-b": {"generated": generated}}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.record_tool_options_echo({"gateway-b": {"container_id": "cid-b"}}, rows, capture=capture)
        self.assertEqual(rows["gateway-b"]["echo"], "-Xss512k -XX:+UseG1GC")
        for cid in ("cid-c", "cid-d"):
            rows = {"control-api": {"generated": generated}}
            perfkit.record_tool_options_echo({"control-api": {"container_id": cid}}, rows, capture=capture)
            self.assertIsNone(rows["control-api"]["echo"])

    def test_echo_is_inside_the_allowed_paths(self):
        # The echo lives under java_tool_options.<service>, which a group's (and a single key's) allowed paths cover.
        a = _record("A", SERIAL, SERIAL)
        b = _record("B", G1, G1)
        a["java_tool_options"]["gateway-a"]["echo"] = "x " + SERIAL
        b["java_tool_options"]["gateway-a"]["echo"] = "x " + G1
        variants.check_pair(a, b, GROUP, values=GROUP_VALUES)


MAP_A = {"gateway-a": "-Dfrj.st.a=1", "gateway-b": "-Dfrj.st.b=1"}
STRING_B = "-Dfrj.st=0"
MAP_PREREG = {"kind": "java-only", "variant_key": GROUP, "variants": {"A": MAP_A, "B": STRING_B},
              "overrides": {"java_opts_append": {"gateway-a": STRING_B, "gateway-b": STRING_B}}}


class MappingValueTest(unittest.TestCase):
    """Item 2a: a group's value is one string or a mapping of exactly its services."""

    def test_expand_is_the_one_parser(self):
        self.assertEqual(variants.expand_java_opts(GROUP, SERIAL), {"gateway-a": SERIAL, "gateway-b": SERIAL})
        self.assertEqual(variants.expand_java_opts(GROUP, MAP_A), MAP_A)
        self.assertEqual(perfkit.expand_java_opts(GROUP, MAP_A), MAP_A)
        refused = {"names control-api, which is not in the group": dict(MAP_A, **{"control-api": "-Dx=1"}),
                   "leaves out gateway-b": {"gateway-a": "-Dx=1"},
                   "is not a string": {"gateway-a": "-Dx=1", "gateway-b": 3},
                   "a string or a mapping": ["-Dx=1"]}
        for reason, value in refused.items():
            with self.assertRaises(variants.VariantError, msg=reason) as raised:
                variants.expand_java_opts(GROUP, value)
            self.assertIn(reason, str(raised.exception))
            with self.assertRaises(perfkit.SetupError):
                perfkit.check_variant_value(GROUP, value)
        with self.assertRaises(variants.VariantError):
            variants.expand_java_opts("image_set", "x")

    def test_with_variant_gives_each_service_its_own_value(self):
        self.assertEqual(perfkit._with_variant(MAP_PREREG, {"variant": "A"}, "overrides"),
                         {"java_opts_append": MAP_A})
        self.assertEqual(perfkit._with_variant(MAP_PREREG, {"variant": "B"}, "overrides"),
                         {"java_opts_append": {"gateway-a": STRING_B, "gateway-b": STRING_B}})
        bad = copy.deepcopy(MAP_PREREG)
        bad["variants"]["A"] = dict(MAP_A, **{"control-api": "-Dx=1"})
        with self.assertRaises(perfkit.CheckFailed):
            perfkit._with_variant(bad, {"variant": "A"}, "overrides")

    def test_pair_compares_each_service_with_its_own_value(self):
        a = _run("A", MAP_A["gateway-a"], MAP_A["gateway-b"])
        b = _run("B", STRING_B, STRING_B)
        self.assertEqual(perfkit.derive_kind(a, b, MAP_PREREG), "java-only")
        perfkit.check_pair(a, b, MAP_PREREG)
        # Negative control: the two named services swap their mapping values.
        swapped = _run("A", MAP_A["gateway-b"], MAP_A["gateway-a"])
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(swapped, b, MAP_PREREG)
        # variants.check_pair with the preregistered values does the same per service.
        values = MAP_PREREG["variants"]
        ra, rb = _record("A", MAP_A["gateway-a"], MAP_A["gateway-b"]), _record("B", STRING_B, STRING_B)
        variants.check_pair(ra, rb, GROUP, values=values)
        with self.assertRaises(variants.VariantError) as raised:
            variants.check_pair(_record("A", MAP_A["gateway-b"], MAP_A["gateway-a"]), rb, GROUP, values=values)
        self.assertIn("does not carry variant A's value", str(raised.exception))

    def test_a_service_with_one_value_on_both_sides_is_refused(self):
        prereg = dict(MAP_PREREG, variants={"A": MAP_A, "B": {"gateway-a": "-Dfrj.st.a=1", "gateway-b": "-Dy=2"}})
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.check_group_variants(GROUP, prereg["variants"])
        self.assertIn("gateway-a carries the same value", str(raised.exception))

    def test_mapping_aa_cell(self):
        prereg = dict(MAP_PREREG, kind="java-aa", variants={"A": MAP_A, "B": copy.deepcopy(MAP_A)})
        a = _run("A", MAP_A["gateway-a"], MAP_A["gateway-b"], kind="java-aa")
        b = _run("B", MAP_A["gateway-a"], MAP_A["gateway-b"], kind="java-aa")
        self.assertEqual(perfkit.derive_kind(a, b, prereg), "java-aa")
        perfkit.check_pair(a, b, prereg)

    def test_am53_one_value_on_both_sides_refused_before_any_attempt(self):
        # P5-15 AM5.3: a named service whose A and B values are equal (string or mapping form) refuses the cell.
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        images, ids = RunPairsTest()._images(root)
        # Every named service equal (one string on both sides): the pair derives as java-aa, "kind differs".
        for a, b, same in (("-Dx=1", "-Dx=1", None),
                           (MAP_A, {"gateway-a": MAP_A["gateway-a"], "gateway-b": "-Dy=2"}, "gateway-a"),
                           ({"gateway-a": "-Dx=1", "gateway-b": "-Dy=2"}, "-Dy=2", "gateway-b")):
            path = root / "prereg.json"
            path.write_text(json.dumps({"fingerprint": "f", "image_ids": ids, "kind": "java-only",
                                        "variant_key": GROUP, "variants": {"A": a, "B": b},
                                        "overrides": {}, "parameters": {"pairs": 1, "first": "A"}}))
            calls = []
            with self.assertRaises((perfkit.SetupError, perfkit.CheckFailed)) as raised:
                perfkit.run_pairs(path, {"A": {"image_set": "java", "images": str(images)},
                                         "B": {"image_set": "java", "images": str(images)}}, 1, "A",
                                  label_prefix="lab-p515-g5-", run_measurement=lambda *a, **k: calls.append(a))
            self.assertIn(f"{same} carries the same value in both variants" if same else "kind differs",
                          str(raised.exception))
            self.assertEqual(calls, [])

    def test_am53_other_order_refused_with_the_canonical_form(self):
        # P5-15 AM5.3: AM2.3's spelling [gateway-a,gateway-b,control-api] is refused, naming the sorted form.
        for key, canonical in (("java_opts_append[gateway-a,gateway-b,control-api]",
                                "java_opts_append[control-api,gateway-a,gateway-b]"),
                               ("java_opts_append[gateway-b,gateway-a]", GROUP)):
            for parse in (perfkit.group_services, variants.group_services, perfkit.check_variant_key):
                with self.assertRaises((perfkit.SetupError, variants.VariantError), msg=key) as raised:
                    parse(key)
                self.assertIn(f"the canonical form is {canonical}", str(raised.exception))
            self.assertEqual(len(variants.group_services(canonical)), canonical.count(",") + 1)
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        images, ids = RunPairsTest()._images(root)
        path = root / "prereg.json"
        path.write_text(json.dumps({"fingerprint": "f", "image_ids": ids, "kind": "java-only",
                                    "variant_key": "java_opts_append[gateway-b,gateway-a]",
                                    "variants": {"A": "-Dx=1", "B": "-Dx=2"},
                                    "overrides": {}, "parameters": {"pairs": 1, "first": "A"}}))
        calls = []
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.run_pairs(path, {"A": {"image_set": "java", "images": str(images)},
                                     "B": {"image_set": "java", "images": str(images)}}, 1, "A",
                              label_prefix="lab-p515-g6-", run_measurement=lambda *a, **k: calls.append(a))
        self.assertIn(f"the canonical form is {GROUP}", str(raised.exception))
        self.assertEqual(calls, [])

    def test_bad_mapping_refused_before_any_attempt(self):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        images, ids = RunPairsTest()._images(root)
        for value in (dict(MAP_A, **{"control-api": "-Dx=1"}), {"gateway-a": "-Dx=1"}):
            path = root / "prereg.json"
            path.write_text(json.dumps({"fingerprint": "f", "image_ids": ids, "kind": "java-only",
                                        "variant_key": GROUP, "variants": {"A": value, "B": STRING_B},
                                        "overrides": {}, "parameters": {"pairs": 1, "first": "A"}}))
            calls = []
            with self.assertRaises(perfkit.SetupError):
                perfkit.run_pairs(path, {"A": {"image_set": "java", "images": str(images)},
                                         "B": {"image_set": "java", "images": str(images)}}, 1, "A",
                                  label_prefix="lab-p515-g4-", run_measurement=lambda *a, **k: calls.append(a))
            self.assertEqual(calls, [])


class AaCellsUnderTheGroupRuleTest(unittest.TestCase):
    """P5-15 AM6.2: AM5.3's "each named service's A and B values differ" applies to compared pairs. An option-group
    A/A cell (one value for every named service on both sides) follows the A/A rule and is not refused; a cell in
    which some named services differ and others are equal is refused before any attempt."""

    THREE = "java_opts_append[control-api,gateway-a,gateway-b]"

    def _pairs(self, key, kind, a, b, handed_a, handed_b, label):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        images, ids = RunPairsTest()._images(root)
        prereg = {"fingerprint": "f", "image_ids": ids, "cpusets": {}, "limits": {}, "overrides": {},
                  "parameters": {"pairs": 1, "first": "A", "mode": "open"},
                  "kind": kind, "variant_key": key, "variants": {"A": a, "B": b}}
        path = root / "prereg.json"
        path.write_text(json.dumps(prereg))
        handed = {"A": {"image_set": "java", "images": str(images), "overrides": {"java_opts_append": handed_a}},
                  "B": {"image_set": "java", "images": str(images), "overrides": {"java_opts_append": handed_b}}}
        calls = []
        codes = perfkit.run_pairs(path, handed, 1, "A", label_prefix=label,
                                  run_measurement=lambda name, **kw: calls.append((name, kw)) or 0)
        return codes, calls

    def test_all_equal_aa_cell_runs(self):
        # Fails when AM5.3's same-value refusal reaches an A/A cell: one string, a mapping, the string against the
        # mapping that spells it out, and AM2.3's three-service group, each run both halves.
        three = {"control-api": SERIAL, "gateway-a": SERIAL, "gateway-b": SERIAL}
        both = {"gateway-a": SERIAL, "gateway-b": SERIAL}
        for i, (key, a, b, handed) in enumerate(((GROUP, SERIAL, SERIAL, both),
                                                 (GROUP, MAP_A, copy.deepcopy(MAP_A), MAP_A),
                                                 (GROUP, SERIAL, both, both),
                                                 (self.THREE, SERIAL, SERIAL, three),
                                                 (self.THREE, three, SERIAL, three))):
            label = f"lab-p515-aa{i}-"
            prereg = {"kind": "java-aa", "variant_key": key, "variants": {"A": a, "B": b}}
            self.assertEqual(perfkit.derive_kind({"image_set": "java", "images": "i.json"},
                                                 {"image_set": "java", "images": "i.json"}, prereg), "java-aa", label)
            codes, calls = self._pairs(key, "java-aa", a, b, dict(handed), dict(handed), label)
            self.assertEqual(codes, [0, 0], label)
            self.assertEqual([c[0] for c in calls], [f"{label}p0-a", f"{label}p0-b"])
            self.assertEqual(calls[0][1]["override_kwargs"]["java_opts_append"],
                             calls[1][1]["override_kwargs"]["java_opts_append"])
            self.assertEqual(calls[1][1]["override_kwargs"]["java_opts_append"], handed)
            # The A/A rule on the two records: no difference outside the per-run fields.
            variants.check_aa(_record("A", handed["gateway-a"], handed["gateway-b"]),
                              _record("B", handed["gateway-a"], handed["gateway-b"]))
            ra, rb = (_run(letter, None, None, kind="java-aa") for letter in "AB")
            for run in (ra, rb):
                run["overrides"]["java_opts_append"] = dict(handed)
            perfkit.check_pair(ra, rb, prereg)

    def test_partly_equal_cell_refused(self):
        # Some named services differ and others are equal: refused before any attempt with AM5.3's message, whether
        # declared java-only or java-aa (the values are not one value, so the cell derives as a compared pair).
        cases = ((GROUP, MAP_A, {"gateway-a": MAP_A["gateway-a"], "gateway-b": "-Dy=2"}, "gateway-a"),
                 (self.THREE, SERIAL, {"control-api": SERIAL, "gateway-a": G1, "gateway-b": G1}, "control-api"),
                 (self.THREE, {"control-api": SERIAL, "gateway-a": SERIAL, "gateway-b": G1},
                  {"control-api": G1, "gateway-a": G1, "gateway-b": G1}, "gateway-b"))
        for i, (key, a, b, same) in enumerate(cases):
            group = variants.group_services(key)
            handed_a, handed_b = variants.expand_java_opts(key, a), variants.expand_java_opts(key, b)
            reason = f"{same} carries the same value in both variants of {key}"
            for kind in ("java-only", "java-aa"):
                with self.assertRaises((perfkit.SetupError, perfkit.CheckFailed), msg=(i, kind)) as raised:
                    self._pairs(key, kind, a, b, handed_a, handed_b, f"lab-p515-pe{i}-")
                self.assertIn(reason, str(raised.exception))
            # The records of such a pair fail both the compared-pair rule and the A/A rule.
            ra = {"variant": "A", "overrides": {"java_opts_append": handed_a}}
            rb = {"variant": "B", "overrides": {"java_opts_append": handed_b}}
            with self.assertRaises(variants.VariantError) as raised:
                variants.check_pair(ra, rb, key, values={"A": a, "B": b})
            self.assertIn(f"{same} carries the same value", str(raised.exception))
            with self.assertRaises(variants.VariantError):
                variants.check_aa(ra, rb)
            self.assertEqual(len(group), len(handed_a))


if __name__ == "__main__":
    unittest.main()
