"""verify_stack refuses a wrong cpuset, cpu.max, memory.max or image id, and treats 0-1 as 0,1."""
import pathlib
import unittest

import scriptload

perfkit = scriptload.perfkit

PID = 4242
CGROUP = "/measured/abc"
IMAGE = "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"


def expected():
    return {
        "cpuset": "0-1",
        "nano_cpus": 1_000_000_000,
        "memory": 268435456,
        "pids_limit": 128,
        "image_id": IMAGE,
    }


def inspect_body(cpuset="0,1", image=IMAGE, nano=1_000_000_000, memory=268435456, pids=128):
    return {
        "Id": "container-1",
        "Image": image,
        "Name": "/frj-label-control-api-1",
        "State": {"Pid": PID},
        "HostConfig": {
            "CpusetCpus": cpuset,
            "NanoCpus": nano,
            "Memory": memory,
            "PidsLimit": pids,
        },
    }


def files_for(cpu_max=None, memory_max=None, cpuset="0,1"):
    base = "/sys/fs/cgroup" + CGROUP
    return {
        f"/proc/{PID}/cgroup": f"0::{CGROUP}\n",
        base + "/cpuset.cpus.effective": cpuset + "\n",
        base + "/cpu.max": (cpu_max if cpu_max is not None else perfkit.expected_cpu_max(1_000_000_000)) + "\n",
        base + "/memory.max": (memory_max if memory_max is not None else "268435456") + "\n",
        "/sys/fs/cgroup/wrong/cpuset.cpus.effective": "4-5\n",
        "/sys/fs/cgroup/wrong/cpu.max": "max 100000\n",
        "/sys/fs/cgroup/wrong/memory.max": "max\n",
    }


def check(info, expected_row, files):
    def read_text(path):
        if path not in files:
            raise AssertionError(path)
        return files[path]

    perfkit.verify_stack(
        {"control-api": "container-1"},
        {"control-api": expected_row},
        inspect_container=lambda container_id: info,
        read_text=read_text,
    )


class VerifyStackTest(unittest.TestCase):
    def test_matching_snapshot_is_accepted_and_cpuset_ranges_match_lists(self):
        # Fails when cpuset comparison stops treating "0-1" and "0,1" as the same set,
        # or when the cgroup directory is not taken from /proc/<pid>/cgroup (the decoy files differ).
        check(inspect_body(), expected(), files_for())
        self.assertEqual(perfkit.cpu_set("0-1"), perfkit.cpu_set("0,1"))
        self.assertEqual(perfkit.cpu_set("0-1,14-15"), perfkit.cpu_set("0,1,14,15"))

    def test_wrong_cpuset_is_refused(self):
        # Fails when verify_container no longer compares HostConfig.CpusetCpus.
        with self.assertRaises(perfkit.CheckFailed) as raised:
            check(inspect_body(cpuset="2-3"), expected(), files_for())
        self.assertIn("cpuset", str(raised.exception))

    def test_wrong_cpu_max_is_refused(self):
        # Fails when verify_container no longer compares cgroup cpu.max.
        with self.assertRaises(perfkit.CheckFailed) as raised:
            check(inspect_body(), expected(), files_for(cpu_max="50000 100000"))
        self.assertIn("cpu.max", str(raised.exception))

    def test_wrong_memory_max_is_refused(self):
        # Fails when verify_container no longer compares cgroup memory.max.
        with self.assertRaises(perfkit.CheckFailed) as raised:
            check(inspect_body(), expected(), files_for(memory_max="134217728"))
        self.assertIn("memory.max", str(raised.exception))

    def test_snapshot_matching_the_copy_but_not_the_plan_is_refused(self):
        # Cpusets come from the named plan. Limits come from the config that was passed
        # (the base file plus the override). A live cpuset equal to a stack-file copy ("0-2")
        # and not the plan is refused, even when that copy's cpuset is what the config text says.
        services = {}
        for name in perfkit.STACK_SERVICES:
            services[name] = {
                "cpuset": "0-2" if name == "control-api" else perfkit.PLANS["lab"][name],
                "cpus": 1,
                "mem_limit": 268435456,
                "pids_limit": 128,
            }
        expected_rows = perfkit.expected_stack({"services": services}, cpuset_plan="lab")
        row = expected_rows["control-api"]
        self.assertEqual(row["cpuset"], "0-1")
        self.assertEqual(row["memory"], 268435456)
        self.assertEqual(row["nano_cpus"], 1_000_000_000)
        self.assertEqual(row["pids_limit"], 128)
        limits_files = perfkit.compose_files(
            "/x/checkout", "/x/checkout/build/perf/label/override.yml",
            stack_file="/x/checkout/build/perf/label/stack-copy.yml", include_stack=False)
        self.assertEqual(limits_files, [
            pathlib.Path("/x/checkout/tests/docker/compose.yml"),
            pathlib.Path("/x/checkout/build/perf/label/override.yml"),
        ])

        def read_text(path):
            raise AssertionError(path)

        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.verify_container("control-api", inspect_body(cpuset="0-2"), row, read_text)
        self.assertIn("cpuset", str(raised.exception))

    def test_stack_copy_is_checked_against_lab_even_when_the_override_masks_it(self):
        # Fails when the stack-file check against PLANS["lab"] is removed: with plan control-api-2cpu
        # the override sets control-api's cpuset, so the merged config matches the plan and only the
        # stack-file comparison sees that the copy put control-api on "0-2".
        stack = {"services": {name: {"cpuset": perfkit.PLANS["lab"][name]} for name in perfkit.STACK_SERVICES}}
        stack["services"]["control-api"]["cpuset"] = "0-2"
        merged = {"services": {name: {"cpuset": perfkit.PLANS["control-api-2cpu"][name]}
                               for name in perfkit.STACK_SERVICES}}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_plan_cpusets(stack, merged, "control-api-2cpu")
        self.assertIn("stack cpuset differs from the lab plan", str(raised.exception))
        stack["services"]["control-api"]["cpuset"] = "0-1"
        perfkit.check_plan_cpusets(stack, merged, "control-api-2cpu")

    def test_migrate_exit_zero_is_accepted_and_exit_one_is_refused(self):
        # migrate has exited (pid 0) and has no cgroup. HostConfig and exit code 0 are checked.
        # Fails when an exited migrate is refused for a missing cgroup, or when exit code 1 is accepted.
        row = expected()
        row["cpuset"] = "8-11"

        def read_text(path):
            raise AssertionError(path)

        accepted = inspect_body(cpuset="8-11")
        accepted["State"] = {"Pid": 0, "ExitCode": 0}
        perfkit.verify_container("migrate", accepted, row, read_text)
        refused = inspect_body(cpuset="8-11")
        refused["State"] = {"Pid": 0, "ExitCode": 1}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.verify_container("migrate", refused, row, read_text)
        self.assertIn("exit code", str(raised.exception))

    def test_wrong_image_id_is_refused(self):
        # Fails when verify_container no longer compares the container image id with images.json.
        with self.assertRaises(perfkit.CheckFailed) as raised:
            check(inspect_body(image="sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"),
                  expected(), files_for())
        self.assertIn("image id", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
