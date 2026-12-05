"""Stack file: cpusets match PLANS['lab'], and the merged config changes nothing else."""
import json
import os
import pathlib
import subprocess
import unittest

import scriptload

perfkit = scriptload.perfkit
REPO = pathlib.Path(scriptload.REPO)
STACK = REPO / "java" / "perf" / "compose.perf.yml"
BASE = REPO / "tests" / "docker" / "compose.yml"
IMAGE_VARS = {
    "CONTROL_API_IMAGE": "x",
    "GATEWAY_A_IMAGE": "x",
    "GATEWAY_B_IMAGE": "x",
    "DISPATCHER_IMAGE": "x",
    "DEVICE_SIM_IMAGE": "x",
}


def compose_config(files, profile=None):
    command = ["docker", "compose"]
    if profile:
        command += ["--profile", profile]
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


class StackFileTest(unittest.TestCase):
    def test_cpusets_match_the_lab_plan_and_nothing_else_is_set(self):
        # Fails when compose.perf.yml sets any key other than cpuset, or a cpuset other than PLANS["lab"].
        # The two profiles entries are the only other keys, on prometheus and grafana.
        text = STACK.read_text()
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            self.assertTrue(
                line == "services:"
                or (line.startswith("  ") and line.endswith(":") and line.count(":") == 1 and " " not in line.strip()[:-1])
                or line.startswith('    cpuset: "')
                or line == "    profiles: [perf-unused]",
                line,
            )
        parsed = perfkit.load_mapping(text)
        self.assertEqual(set(parsed), {"services"})
        services = parsed["services"]
        profiles = {}
        cpusets = {}
        for name, body in services.items():
            self.assertEqual(set(body) - {"cpuset", "profiles"}, set(), name)
            if "profiles" in body:
                profiles[name] = body["profiles"]
                self.assertNotIn("cpuset", body)
            else:
                self.assertEqual(set(body), {"cpuset"}, name)
                cpusets[name] = body["cpuset"]
        self.assertEqual(cpusets, perfkit.PLANS["lab"])
        self.assertEqual(profiles, {"prometheus": ["perf-unused"], "grafana": ["perf-unused"]})
        for name in perfkit.STACK_SERVICES:
            self.assertIn(name, cpusets)

    def test_control_api_2cpu_plan_changes_only_that_cpuset(self):
        # Fails when PLANS["control-api-2cpu"] drifts from the lab plan.
        lab = perfkit.PLANS["lab"]
        wide = perfkit.PLANS["control-api-2cpu"]
        self.assertEqual(wide["control-api"], "0-1,14-15")
        self.assertEqual({key: value for key, value in wide.items() if key != "control-api"},
                         {key: value for key, value in lab.items() if key != "control-api"})

    def test_merged_config_changes_only_cpusets_and_drops_profiled_services(self):
        # Fails when compose.perf.yml changes cpus, mem_limit, pids_limit, environment, command,
        # healthcheck, image, ports, volumes or depends_on. Profiles remove prometheus and grafana
        # from the default model; with the profile selected they differ only by that key.
        base = compose_config([BASE])
        merged = compose_config([BASE, STACK])
        self.assertEqual(set(base["services"]) - set(merged["services"]), {"prometheus", "grafana"})
        self.assertTrue(set(merged["services"]) <= set(base["services"]))
        for name, body in merged["services"].items():
            diffs = changed_keys(base["services"][name], body)
            self.assertEqual(diffs, {"cpuset"}, name)
            self.assertEqual(body["cpuset"], perfkit.PLANS["lab"][name])
        shown = compose_config([BASE], profile="perf-unused")
        with_profile = compose_config([BASE, STACK], profile="perf-unused")
        self.assertEqual(set(shown["services"]), set(with_profile["services"]))
        for name, body in with_profile["services"].items():
            diffs = changed_keys(shown["services"][name], body)
            if name in ("prometheus", "grafana"):
                self.assertEqual(diffs, {"profiles"}, name)
                self.assertEqual(body["profiles"], ["perf-unused"])
            else:
                self.assertEqual(diffs, {"cpuset"}, name)

    def test_up_command_lists_the_lab_services_and_applies_the_override_last(self):
        # Fails when the override is not the last compose file, or prometheus, grafana or device-crash is started.
        root = pathlib.Path("/x/checkout")
        override = root / "build" / "perf" / "label" / "override.yml"
        argv = perfkit.compose_up_argv("frj-p4-1-a", root, override)
        self.assertEqual(argv[:4], ["docker", "compose", "-p", "frj-p4-1-a"])
        files = [argv[index + 1] for index, part in enumerate(argv) if part == "-f"]
        self.assertEqual(files, [
            str(root / "tests" / "docker" / "compose.yml"),
            str(root / "java" / "perf" / "compose.perf.yml"),
            str(override),
        ])
        services = argv[argv.index("up") + 3:]
        # migrate is a one-shot dependency. It is not in the --wait list.
        self.assertEqual(list(services), list(perfkit.LONG_RUNNING_SERVICES))
        self.assertNotIn("migrate", services)
        for banned in ("prometheus", "grafana", "device-crash"):
            self.assertNotIn(banned, services)
        down = perfkit.compose_down_argv("frj-p4-1-a", root, override)
        self.assertEqual(down[-3:], ["down", "-v", "--remove-orphans"])
        self.assertEqual([down[index + 1] for index, part in enumerate(down) if part == "-f"], files)


class CpusetPlanTest(unittest.TestCase):
    def test_stack_file_copy_with_a_wrong_cpuset_is_refused_before_up(self):
        # The stack file's cpusets must equal PLANS["lab"] before anything starts.
        # Fails when a copy that puts control-api on "0-2" is accepted, or when compose up runs.
        services = {}
        for name in perfkit.STACK_SERVICES:
            services[name] = {
                "cpuset": "0-2" if name == "control-api" else perfkit.PLANS["lab"][name],
            }
        payload = json.dumps({"services": services})
        calls = []

        def run(argv, env):
            calls.append(list(argv))
            return 0, payload, ""

        class Attempt:
            def __init__(self):
                self.failed = None
                self.record = {}

            def stage(self, name):
                self.step = name
                return __import__("contextlib").nullcontext()

            def fail_step(self, step, error="", output=None, exit_code=1):
                self.failed = (step, exit_code)

            def save(self):
                pass

        attempt = Attempt()
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.up("java", "p4-1-cpuset", root=pathlib.Path("/x/checkout"),
                       images=[{
                           "service": service, "side": side,
                           "tag": f"{service}-{side}", "image_id": f"sha256:{service}-{side}",
                       } for service in ("control-api", "dispatcher", "stream-gateway", "device-sim")
                         for side in ("go", "java")],
                       stack_file="/x/checkout/build/perf/stack-copy.yml",
                       run_compose=run, attempt=attempt)
        self.assertIn("cpuset-check", str(raised.exception))
        self.assertEqual(attempt.failed, ("cpuset-check", 1))
        self.assertTrue(calls)
        self.assertFalse(any(part == "up" for argv in calls for part in argv))


if __name__ == "__main__":
    unittest.main()
