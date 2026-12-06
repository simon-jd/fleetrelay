"""Attempt kind is derived from the two image sets. A disagreeing declared kind is refused."""
import unittest

import scriptload

perfkit = scriptload.perfkit


def run(side, images=None, overrides=None):
    body = {
        "image_set": side,
        "device_side": "go",
        "overrides": {} if overrides is None else overrides,
        "parameters": {},
    }
    if images is not None:
        body["images"] = images
    return body


class DeriveKindTest(unittest.TestCase):
    def test_one_go_and_one_java_is_go_vs_java(self):
        # Fails when a mixed pair is not go-vs-java.
        self.assertEqual(perfkit.derive_kind("go", "java"), "go-vs-java")
        self.assertEqual(
            perfkit.derive_kind({"side": "go", "images": "images-a.json"},
                                {"side": "java", "images": "images-b.json"}),
            "go-vs-java")

    def test_the_same_image_set_is_aa(self):
        # The same side and the same images.json is an A/A pair. It follows the go-vs-java rules.
        # Fails when that pair is treated as java-only, or when java_opts_append is accepted.
        same = {"side": "java", "images": "images-a.json"}
        self.assertEqual(perfkit.derive_kind(same, {"side": "java", "images": "images-a.json"}), "aa")
        self.assertEqual(
            perfkit.derive_kind({"side": "go", "images": "images-a.json"},
                                {"side": "go", "images": "images-a.json"}),
            "aa")
        overrides = {"cpuset_plan": "lab"}
        perfkit.check_pair(run("java", "images-a.json", overrides),
                           run("java", "images-a.json", overrides), {"kind": "aa"})
        opts = {"java_opts_append": {"control-api": "-Dfrj.x=1"}}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(run("java", "images-a.json", opts),
                               run("java", "images-a.json", opts), {"kind": "aa"})
        with self.assertRaises(perfkit.SetupError):
            perfkit.make_override(kind="aa", image_set="java", java_opts_append=opts["java_opts_append"])

    def test_both_java_sets_are_java_only(self):
        # Different images.json entries are two Java commits. A side string does not name a file,
        # so two Java sides are java-only as well.
        # Fails when two Java commits are classified as aa or go-vs-java.
        self.assertEqual(
            perfkit.derive_kind({"side": "java", "images": "images-a.json"},
                                {"side": "java", "images": "images-b.json"}),
            "java-only")
        self.assertEqual(perfkit.derive_kind("java", "java"), "java-only")

    def test_a_declared_kind_that_disagrees_is_refused(self):
        # Fails when a declared kind is trusted over the image sets.
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(run("go"), run("java"), {"kind": "java-only"})
        self.assertIn("kind", str(raised.exception))
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(
                run("java", "images-a.json"), run("java", "images-b.json"), {"kind": "aa"})
        self.assertIn("kind", str(raised.exception))
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(
                {**run("java", "images-a.json"), "kind": "java-only"},
                run("java", "images-a.json"),
                {"kind": "aa"})
        self.assertIn("kind", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
