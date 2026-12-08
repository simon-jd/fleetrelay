"""P5-15 scope 1: the pids_limit override (every application service, 128 to 65536, checked against
HostConfig.PidsLimit and the cgroup's pids.max, never a variant key). Invariants I1 and I3."""
import copy
import json
import pathlib
import shutil
import tempfile
import unittest

import scriptload

perfkit = scriptload.perfkit
variants = scriptload.load("perf_variants_p515_pids", str(pathlib.Path(scriptload.PERF) / "variants.py"))


def _info(pids, image="sha256:x", pid=4242):
    return {"Image": image, "State": {"Pid": pid},
            "HostConfig": {"CpusetCpus": "4-5", "NanoCpus": 1_000_000_000, "Memory": 268435456,
                           "PidsLimit": pids}}


def _expected(pids):
    return {"cpuset": "4-5", "nano_cpus": 1_000_000_000, "memory": 268435456, "pids_limit": pids}


def _reader(pids_max="1200", reads=None):
    files = {"/proc/4242/cgroup": "0::/docker/abc\n",
             "/sys/fs/cgroup/docker/abc/cpuset.cpus.effective": "4-5\n",
             "/sys/fs/cgroup/docker/abc/cpu.max": "100000 100000\n",
             "/sys/fs/cgroup/docker/abc/memory.max": "268435456\n",
             "/sys/fs/cgroup/docker/abc/pids.max": f"{pids_max}\n"}

    def read(path):
        if reads is not None:
            reads.append(path)
        return files[path]
    return read


class OverrideTest(unittest.TestCase):
    def test_applied_to_every_application_service_and_recorded(self):
        # Fails when pids_limit misses an application service, reaches a device simulator or the databases, or is
        # not in the parameters run.json records.
        made = perfkit.make_override(pids_limit=1200)
        self.assertEqual(made["parameters"], {"pids_limit": 1200})
        services = made["document"]["services"]
        self.assertEqual(sorted(services), sorted(perfkit.APP_SERVICES))
        for service in perfkit.APP_SERVICES:
            self.assertEqual(services[service], {"pids_limit": 1200})

    def test_joins_the_other_overrides_in_one_entry(self):
        made = perfkit.make_override(pids_limit=4096, gateway_mem_limit_mib=384, control_api_cpus=2,
                                     cpuset_plan="control-api-2cpu", dispatcher_mem_limit_mib=320)
        services = made["document"]["services"]
        self.assertEqual(services["gateway-a"], {"mem_limit": "384m", "pids_limit": 4096})
        self.assertEqual(services["control-api"], {"cpus": 2, "cpuset": "0-1,14-15", "pids_limit": 4096})
        self.assertEqual(services["dispatcher"], {"mem_limit": "320m", "pids_limit": 4096})

    def test_range_and_type(self):
        # Fails when a value outside 128..65536, a bool, a float or a string is accepted.
        for value in (128, 1145, 5395, 65536):
            self.assertEqual(perfkit.make_override(pids_limit=value)["parameters"]["pids_limit"], value)
        for value in (127, 0, -1, 65537, True, 1200.0, "1200"):
            with self.assertRaises(perfkit.SetupError, msg=repr(value)):
                perfkit.make_override(pids_limit=value)

    def test_absent_leaves_the_override_unchanged(self):
        # I1: without pids_limit the document and parameters are what P5-1 wrote.
        self.assertEqual(perfkit.make_override(gateway_mem_limit_mib=384),
                         {"document": {"services": {"gateway-a": {"mem_limit": "384m"},
                                                    "gateway-b": {"mem_limit": "384m"}}},
                          "parameters": {"gateway_mem_limit_mib": 384}, "java_tool_options": {}})
        self.assertEqual(perfkit.pids_checked_services({"gateway_mem_limit_mib": 384}), ())
        self.assertEqual(perfkit.pids_checked_services({"pids_limit": 1200}), perfkit.APP_SERVICES)

    def test_compose_limits_read_the_override(self):
        # The limits run.json and prereg.json compare are read from the merged config: the override's value.
        self.assertEqual(perfkit.limits_of({"cpus": 1, "mem_limit": "268435456", "pids_limit": 1200, "cpuset": "4-5"}),
                         {"cpuset": "4-5", "nano_cpus": 1_000_000_000, "memory": 268435456, "pids_limit": 1200})


class VerifyTest(unittest.TestCase):
    def test_host_config_and_pids_max_both_checked(self):
        # Fails when a container whose HostConfig.PidsLimit or cgroup pids.max is not the requested value passes.
        seen = perfkit.verify_container("gateway-a", _info(1200), _expected(1200), _reader("1200"),
                                        check_pids_max=True)
        self.assertEqual(seen["HostConfig"]["PidsLimit"], 1200)
        self.assertEqual(seen["cgroup"]["pids.max"], "1200")
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.verify_container("gateway-a", _info(128), _expected(1200), _reader("1200"), check_pids_max=True)
        self.assertIn("pids_limit differs", str(raised.exception))
        record = {}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.verify_container("gateway-a", _info(1200), _expected(1200), _reader("128"), record=record,
                                     check_pids_max=True)
        self.assertIn("pids.max differs", str(raised.exception))
        self.assertEqual(record["cgroup"]["pids.max"], "128")
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.verify_container("gateway-a", _info(1200), _expected(1200), _reader("max"), check_pids_max=True)

    def test_without_the_override_nothing_more_is_read(self):
        # I1: a run without pids_limit reads exactly the three cgroup files P5-1 read.
        reads = []
        seen = perfkit.verify_container("gateway-a", _info(128), _expected(128), _reader("128", reads))
        self.assertNotIn("pids.max", seen["cgroup"])
        self.assertFalse(any(path.endswith("pids.max") for path in reads))

    def test_verify_stack_checks_only_the_named_services(self):
        containers = {"gateway-a": "a", "postgres": "p"}
        infos = {"a": _info(1200), "p": dict(_info(0), HostConfig=dict(_info(0)["HostConfig"], PidsLimit=0))}
        expected = {"gateway-a": _expected(1200), "postgres": _expected(0)}
        reads = []
        seen = perfkit.verify_stack(containers, expected, inspect_container=lambda cid: infos[cid],
                                    read_text=_reader("1200", reads), check_pids_max=("gateway-a",))
        self.assertEqual(seen["gateway-a"]["cgroup"]["pids.max"], "1200")
        self.assertNotIn("pids.max", seen["postgres"]["cgroup"])
        self.assertEqual(sum(path.endswith("pids.max") for path in reads), 1)

    def test_expected_pids_max(self):
        self.assertEqual(perfkit.expected_pids_max(1200), "1200")
        self.assertEqual(perfkit.expected_pids_max(0), "max")
        self.assertEqual(perfkit.expected_pids_max(None), "max")


class RefusedBeforeTheAttemptTest(unittest.TestCase):
    def test_out_of_range_refused_before_any_attempt(self):
        # Negative control of the self-test: an out-of-range pids_limit starts nothing, not even an attempt.
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        made = []
        saved = perfkit.labkit.Attempt

        def attempt(*args, **kwargs):
            made.append(args)
            raise AssertionError("an attempt was started")
        perfkit.labkit.Attempt = attempt
        try:
            for value in (64, 70000):
                with self.assertRaises(perfkit.SetupError) as raised:
                    perfkit.run_measurement("lab-p515-pids", side="java", kind="go-vs-java", root=root,
                                            images=str(root / "images.json"),
                                            override_kwargs={"pids_limit": value},
                                            env={"FRJ_LAB_LEDGER": str(root / "ledger.jsonl")})
                self.assertIn("pids_limit must be from 128 to 65536", str(raised.exception))
        finally:
            perfkit.labkit.Attempt = saved
        self.assertEqual(made, [])
        self.assertFalse((root / "ledger.jsonl").exists())


def _run(variant, pids=1200, extra=None):
    overrides = {"pids_limit": pids, "java_opts_append": {"gateway-a": "-XX:+UseSerialGC" if variant == "A"
                                                           else "-XX:+UseG1GC"}}
    overrides.update(extra or {})
    return {"kind": "java-only", "variant": variant, "image_set": "java", "images": "images.json",
            "device_side": "go", "overrides": overrides, "parameters": {"mode": "open"}}


PREREG = {"kind": "java-only", "variant_key": "java_opts_append.gateway-a",
          "variants": {"A": "-XX:+UseSerialGC", "B": "-XX:+UseG1GC"}}


class NeverAVariantKeyTest(unittest.TestCase):
    def test_refused_as_a_variant_key(self):
        # Fails when pids_limit can be the variant key of a cell.
        self.assertFalse(perfkit._variant_key_ok("pids_limit"))
        self.assertFalse(variants.variant_key_ok("pids_limit"))
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.check_variant_key("pids_limit")
        self.assertIn("never a variant key", str(raised.exception))
        with self.assertRaises(variants.VariantError):
            variants.allowed_paths("pids_limit")
        prereg = {"kind": "java-only", "variant_key": "pids_limit", "variants": {"A": 1200, "B": 5400},
                  "overrides": {"pids_limit": 1200}}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit._with_variant(prereg, {"variant": "B"}, "overrides")
        self.assertIn("never a variant key", str(raised.exception))
        with self.assertRaises((perfkit.CheckFailed, perfkit.SetupError)):
            perfkit.check_pair(dict(_run("A"), overrides={"pids_limit": 1200}),
                               dict(_run("B"), overrides={"pids_limit": 5400}), prereg)

    def test_run_pairs_refuses_the_cell_before_any_attempt(self):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        path = root / "prereg.json"
        path.write_text(json.dumps({"kind": "java-only", "variant_key": "pids_limit",
                                    "variants": {"A": 1200, "B": 5400}, "parameters": {"pairs": 1, "first": "A"}}))
        calls = []
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.run_pairs(path, {"A": {"image_set": "java", "images": "a.json"},
                                     "B": {"image_set": "java", "images": "a.json"}}, 1, "A",
                              label_prefix="lab-p515-", run_measurement=lambda *a, **k: calls.append(a))
        self.assertIn("never a variant key", str(raised.exception))
        self.assertEqual(calls, [])

    def test_both_variants_carry_the_same_value(self):
        # I2: a pair whose pids_limit differs is refused, whatever its variant key; equal values pass.
        perfkit.check_pair(_run("A"), _run("B"), PREREG)
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(_run("A", 1200), _run("B", 5400), PREREG)
        self.assertIn("pids_limit differs", str(raised.exception))
        with self.assertRaises(perfkit.CheckFailed):
            no_pids = copy.deepcopy(_run("B"))
            del no_pids["overrides"]["pids_limit"]
            perfkit.check_pair(_run("A"), no_pids, PREREG)
        a = {"variant": "A", "overrides": {"pids_limit": 1200, "java_opts_append": {"gateway-a": "x"}},
             "limits": {"gateway-a": {"pids_limit": 1200}}}
        b = {"variant": "B", "overrides": {"pids_limit": 5400, "java_opts_append": {"gateway-a": "y"}},
             "limits": {"gateway-a": {"pids_limit": 5400}}}
        with self.assertRaises(variants.VariantError):
            variants.check_pair(a, b, "java_opts_append.gateway-a")

    def test_go_vs_java_pair_with_equal_values(self):
        go = {"image_set": "go", "device_side": "go", "overrides": {"pids_limit": 1200}, "parameters": {}}
        java = dict(go, image_set="java")
        perfkit.check_pair(go, java, {"kind": "go-vs-java"})
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(go, dict(java, overrides={"pids_limit": 1300}), {"kind": "go-vs-java"})

    def test_prereg_comparison_of_the_override(self):
        prereg = {"fingerprint": "f", "image_ids": {}, "cpusets": {}, "limits": {"gateway-a": {"pids_limit": 1200}},
                  "overrides": {"pids_limit": 1200}, "parameters": {}}
        run = copy.deepcopy(prereg)
        perfkit._check_prereg_values(prereg, run)
        for field, value in (("overrides", {"pids_limit": 1300}), ("overrides", {}),
                             ("limits", {"gateway-a": {"pids_limit": 128}})):
            changed = dict(copy.deepcopy(prereg), **{field: value})
            with self.assertRaises(perfkit.CheckFailed):
                perfkit._check_prereg_values(prereg, changed)
        # Under --prereg the command line's override options are required and compared: an option the cell does
        # not preregister is refused too (P5-15.md, AM4.2).
        bare = dict(copy.deepcopy(prereg), overrides={}, limits={"gateway-a": {"pids_limit": 128}})
        with self.assertRaisesRegex(perfkit.CheckFailed, "overrides differs"):
            perfkit._check_prereg_values(bare, dict(copy.deepcopy(bare), overrides={"pids_limit": 1200}))


if __name__ == "__main__":
    unittest.main()
