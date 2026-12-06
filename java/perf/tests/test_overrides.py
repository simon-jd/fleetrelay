"""Preregistered overrides and each refusal from scope 1a."""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

import scriptload

perfkit = scriptload.perfkit
REPO = pathlib.Path(scriptload.REPO)
BASE = REPO / "tests" / "docker" / "compose.yml"
STACK = REPO / "java" / "perf" / "compose.perf.yml"
IMAGE_VALUE = "-XX:MaxRAMPercentage=50 -Xss512k -Djava.io.tmpdir=/opt/tmp"
ENVS = {"control-api": [f"JAVA_TOOL_OPTIONS={IMAGE_VALUE}", "PATH=/usr/bin"]}
IMAGE_VARS = {
    "CONTROL_API_IMAGE": "x",
    "GATEWAY_A_IMAGE": "x",
    "GATEWAY_B_IMAGE": "x",
    "DISPATCHER_IMAGE": "x",
    "DEVICE_SIM_IMAGE": "x",
}


def compose_config(files):
    command = ["docker", "compose"]
    for path in files:
        command += ["-f", str(path)]
    command += ["config", "--format", "json"]
    env = dict(os.environ)
    env.update(IMAGE_VARS)
    proc = subprocess.run(command, cwd=REPO, env=env, capture_output=True, text=True)
    if proc.returncode != 0:
        raise AssertionError(proc.stderr.strip())
    return json.loads(proc.stdout)


def changed_keys(left, right):
    return {key for key in set(left) | set(right) if left.get(key) != right.get(key)}


def service_diffs(base, over):
    names = set(base["services"]) | set(over["services"])
    diffs = {}
    for name in names:
        if name not in base["services"] or name not in over["services"]:
            diffs[name] = {"<service>"}
            continue
        keys = changed_keys(base["services"][name], over["services"][name])
        if keys:
            diffs[name] = keys
    return diffs


class OverrideDocumentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = pathlib.Path(self.tmp.name)

    def merged(self, made):
        path, digest = perfkit.write_override(self.directory, made["document"])
        self.assertEqual(digest, __import__("hashlib").sha256(path.read_bytes()).hexdigest())
        stack = compose_config([BASE, STACK])
        over = compose_config([BASE, STACK, path])
        return stack, over, path

    def test_gateway_mem_limit_changes_only_both_gateways(self):
        # Fails when make_override sets mem_limit on one gateway only, or any other service field.
        made = perfkit.make_override(gateway_mem_limit_mib=512)
        stack, over, _path = self.merged(made)
        self.assertEqual(service_diffs(stack, over), {"gateway-a": {"mem_limit"}, "gateway-b": {"mem_limit"}})
        self.assertEqual(over["services"]["gateway-a"]["mem_limit"], over["services"]["gateway-b"]["mem_limit"])
        self.assertEqual(int(over["services"]["gateway-a"]["mem_limit"]), 512 * 1024 * 1024)

    def test_control_api_2cpu_changes_only_cpus_and_cpuset(self):
        # Fails when the control-api-2cpu override writes anything besides cpus and that plan's cpuset.
        made = perfkit.make_override(control_api_cpus=2, cpuset_plan="control-api-2cpu")
        stack, over, _path = self.merged(made)
        self.assertEqual(service_diffs(stack, over), {"control-api": {"cpus", "cpuset"}})
        self.assertEqual(over["services"]["control-api"]["cpus"], 2)
        self.assertEqual(over["services"]["control-api"]["cpuset"], "0-1,14-15")
        self.assertEqual(perfkit.cpu_set(over["services"]["control-api"]["cpuset"]),
                         perfkit.cpu_set(perfkit.PLANS["control-api-2cpu"]["control-api"]))

    def test_java_opts_append_changes_only_the_generated_variable(self):
        # Fails when java_opts_append replaces JAVA_TOOL_OPTIONS instead of appending, or edits another key.
        appended = "-Dcom.example.flag=1"
        made = perfkit.make_override(java_opts_append={"control-api": appended}, kind="java-only",
                                     image_set="java", image_envs=ENVS)
        stack, over, _path = self.merged(made)
        self.assertEqual(service_diffs(stack, over), {"control-api": {"environment"}})
        before = stack["services"]["control-api"]["environment"]
        after = over["services"]["control-api"]["environment"]
        self.assertEqual(set(after) - set(before), {"JAVA_TOOL_OPTIONS"})
        for key in before:
            self.assertEqual(before[key], after[key])
        self.assertEqual(after["JAVA_TOOL_OPTIONS"], IMAGE_VALUE + " " + appended)
        recorded = made["java_tool_options"]["control-api"]
        self.assertEqual(recorded["image"], IMAGE_VALUE)
        self.assertEqual(recorded["appended"], appended)
        self.assertEqual(recorded["generated"], IMAGE_VALUE + " " + appended)


class RefusalTest(unittest.TestCase):
    def pair(self, **kwargs):
        base = {
            "kind": "java-only",
            "variant": "A",
            "image_set": "java",
            "device_side": "go",
            "overrides": {"cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 256},
            "parameters": {"pairs": 5},
        }
        base.update(kwargs)
        return base

    def test_java_only_pair_accepts_only_the_variant_key(self):
        # Fails when check_pair allows a second override to differ, or skips the prereg variant value.
        prereg = {
            "kind": "java-only",
            "variant_key": "gateway_mem_limit_mib",
            "variants": {"A": 256, "B": 512},
        }
        run_a = self.pair(variant="A")
        run_b = self.pair(variant="B", overrides={
            "cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 512})
        perfkit.check_pair(run_a, run_b, prereg)
        drifted = self.pair(variant="B", overrides={
            "cpuset_plan": "control-api-2cpu", "control_api_cpus": 1, "gateway_mem_limit_mib": 512})
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(run_a, drifted, prereg)
        wrong = self.pair(variant="B", overrides={
            "cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 400})
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(run_a, wrong, prereg)

    def test_java_opts_service_variant_and_image_set_variant(self):
        # Fails when a java_opts_append.<service> difference outside the named service is accepted.
        prereg = {
            "kind": "java-only",
            "variant_key": "java_opts_append.control-api",
            "variants": {"A": "-Dcom.example.flag=1", "B": "-Dcom.example.flag=2"},
        }
        overrides_a = {"cpuset_plan": "lab", "control_api_cpus": 1,
                       "java_opts_append": {"control-api": "-Dcom.example.flag=1"}}
        overrides_b = {"cpuset_plan": "lab", "control_api_cpus": 1,
                       "java_opts_append": {"control-api": "-Dcom.example.flag=2"}}
        perfkit.check_pair(self.pair(variant="A", overrides=overrides_a),
                           self.pair(variant="B", overrides=overrides_b), prereg)
        extra = {"cpuset_plan": "lab", "control_api_cpus": 1,
                 "java_opts_append": {"control-api": "-Dcom.example.flag=2", "dispatcher": "-Dcom.example.other=1"}}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(self.pair(variant="A", overrides=overrides_a),
                               self.pair(variant="B", overrides=extra), prereg)
        image_a = {"side": "java", "images": "images-a.json"}
        image_b = {"side": "java", "images": "images-b.json"}
        image_prereg = {"kind": "java-only", "variant_key": "image_set", "variants": {"A": image_a, "B": image_b}}
        perfkit.check_pair(self.pair(variant="A", image_set=image_a),
                           self.pair(variant="B", image_set=image_b), image_prereg)
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(self.pair(variant="A", image_set=image_a, device_side="java"),
                               self.pair(variant="B", image_set=image_b), image_prereg)
        # Go and Java image sets are go-vs-java. A declared java-only kind is refused.
        mixed = {"kind": "java-only", "variant_key": "image_set", "variants": {"A": "java", "B": "go"}}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(self.pair(variant="A", image_set="java"),
                               self.pair(variant="B", image_set="go"), mixed)

    def test_go_vs_java_refuses_any_override_difference_and_java_opts(self):
        # Fails when check_pair allows a go-vs-java pair to differ in an override, or to carry java_opts_append.
        prereg = {"kind": "go-vs-java"}
        overrides = {"cpuset_plan": "lab", "control_api_cpus": 1}
        perfkit.check_pair(self.pair(kind="go-vs-java", variant=None, image_set="go", overrides=overrides),
                           self.pair(kind="go-vs-java", variant=None, image_set="java", overrides=overrides), prereg)
        other = {"cpuset_plan": "lab", "control_api_cpus": 1, "gateway_mem_limit_mib": 512}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(self.pair(kind="go-vs-java", variant=None, image_set="go", overrides=overrides),
                               self.pair(kind="go-vs-java", variant=None, image_set="java", overrides=other), prereg)
        with self.assertRaises(perfkit.SetupError):
            perfkit.make_override(kind="go-vs-java", image_set="java", java_opts_append={"control-api": "-Dcom.example.flag=1"},
                                  image_envs=ENVS)
        opts = {"cpuset_plan": "lab", "java_opts_append": {"control-api": "-Dcom.example.flag=1"}}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(self.pair(kind="go-vs-java", variant=None, image_set="go", overrides=opts),
                               self.pair(kind="go-vs-java", variant=None, image_set="java", overrides=opts), prereg)

    def test_generated_value_image_without_the_variable_and_direct_parameters(self):
        # Fails when an image without JAVA_TOOL_OPTIONS is accepted, or a direct JAVA_TOOL_OPTIONS / JDK_JAVA_OPTIONS
        # parameter is accepted, or require_tool_options_extension stops checking the image prefix.
        appended = "-Dcom.example.flag=1"
        made = perfkit.make_override(kind="java-only", image_set="java",
                                     java_opts_append={"control-api": appended}, image_envs=ENVS)
        self.assertEqual(made["java_tool_options"]["control-api"]["generated"], IMAGE_VALUE + " " + appended)
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.make_override(kind="java-only", image_set="java",
                                  java_opts_append={"control-api": appended},
                                  image_envs={"control-api": ["PATH=/usr/bin"]})
        self.assertIn("JAVA_TOOL_OPTIONS", str(raised.exception))
        for name in ("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS"):
            with self.assertRaises(perfkit.SetupError) as raised:
                perfkit.make_override(**{name: "-Xmx1m"})
            self.assertIn(name, str(raised.exception))
        with self.assertRaises(perfkit.SetupError):
            perfkit.require_tool_options_extension(IMAGE_VALUE, "-Xmx1m")
        with self.assertRaises(perfkit.SetupError):
            perfkit.require_tool_options_extension(IMAGE_VALUE, IMAGE_VALUE + "-Dcom.example.flag=1")

    def test_hand_written_override_and_unknown_key_are_refused(self):
        # Fails when check_override_file allows JAVA_TOOL_OPTIONS or a key outside the preregistered list.
        directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(directory))
        hand = directory / "hand.yml"
        hand.write_text("services:\n  control-api:\n    environment:\n      JAVA_TOOL_OPTIONS: \"-Xmx1m\"\n")
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.check_override_file(hand)
        self.assertIn("JAVA_TOOL_OPTIONS", str(raised.exception))
        jdk = directory / "jdk.yml"
        jdk.write_text("services:\n  control-api:\n    environment:\n      JDK_JAVA_OPTIONS: \"-Xmx1m\"\n")
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.check_override_file(jdk)
        self.assertIn("JDK_JAVA_OPTIONS", str(raised.exception))
        extra = directory / "extra.yml"
        extra.write_text("services:\n  gateway-a:\n    mem_limit: \"128m\"\n    cpus: 2\n")
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_override_file(extra)
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.make_override(not_an_override=1)
        self.assertIn("unknown override parameter", str(raised.exception))
        allowed = directory / "allowed.yml"
        allowed.write_text("services:\n  gateway-a:\n    mem_limit: \"128m\"\n  gateway-b:\n    mem_limit: \"128m\"\n")
        perfkit.check_override_file(allowed)

    def test_reset_caps_are_refused_unless_prereg_names_them(self):
        # The spelling pre-check refuses a -D key the image already sets, unless experiment_parameters
        # names it. -XX and -Xss spellings are not a cap decision here; PrintFlagsFinal is.
        # Fails when -Djava.io.tmpdir may be set again without being named, or when -Xmx/-Xss/-XX
        # are refused by this spelling check.
        token = "-Djava.io.tmpdir=/x"
        with self.assertRaises(perfkit.SetupError):
            perfkit.make_override(kind="java-only", image_set="java",
                                  java_opts_append={"control-api": token}, image_envs=ENVS)
        for name in ("-Djava.io.tmpdir", "java.io.tmpdir"):
            made = perfkit.make_override(kind="java-only", image_set="java",
                                         java_opts_append={"control-api": token}, image_envs=ENVS,
                                         experiment_parameters=[name])
            self.assertEqual(made["java_tool_options"]["control-api"]["generated"], IMAGE_VALUE + " " + token)
        for spelled in ("-XX:MaxRAMPercentage=75", "-Xss1m", "-Xmx1g"):
            made = perfkit.make_override(kind="java-only", image_set="java",
                                         java_opts_append={"control-api": spelled}, image_envs=ENVS)
            self.assertEqual(made["java_tool_options"]["control-api"]["generated"], IMAGE_VALUE + " " + spelled)

    def test_go_image_refuses_java_opts_and_cpus_2_needs_its_plan(self):
        # Fails when java_opts_append is accepted for a Go image, or cpus 2 is accepted without control-api-2cpu.
        # device_side defaults to go, so a device service is a Go image unless the run says otherwise.
        with self.assertRaises(perfkit.SetupError):
            perfkit.make_override(kind="java-only", image_set="java",
                                  java_opts_append={"device-1": "-Dcom.example.flag=1"},
                                  image_envs={"device-1": ENVS["control-api"]})
        with self.assertRaises(perfkit.SetupError):
            perfkit.make_override(kind="java-only", image_set="go",
                                  java_opts_append={"control-api": "-Dcom.example.flag=1"}, image_envs=ENVS)
        for kwargs in (
            {"control_api_cpus": 2},
            {"control_api_cpus": 2, "cpuset_plan": "lab"},
            {"cpuset_plan": "control-api-2cpu"},
            {"control_api_cpus": 1, "cpuset_plan": "control-api-2cpu"},
        ):
            with self.assertRaises(perfkit.SetupError):
                perfkit.make_override(**kwargs)
        made = perfkit.make_override(control_api_cpus=1, cpuset_plan="lab")
        self.assertEqual(made["document"]["services"]["control-api"]["cpuset"], "0-1")
        made = perfkit.make_override(control_api_cpus=2, cpuset_plan="control-api-2cpu")
        self.assertEqual(made["document"]["services"]["control-api"]["cpus"], 2)


if __name__ == "__main__":
    unittest.main()
