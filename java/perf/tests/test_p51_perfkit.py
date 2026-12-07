"""P5-1 in perfkit: phase-5 to phase-7 labels and the manifest (scope 1, 1b), the dispatcher memory and two-CPU gateway
overrides (scope 4), Java-only variant cells and their A/A calibration (scope 2, invariant I3), and the JVM records
read before teardown (scope 3, invariant I2). Phase-4 labels and kinds keep their rules (I1)."""
import contextlib
import copy
import json
import pathlib
import shutil
import tempfile
import unittest
from unittest.mock import patch

import scriptload
import test_measure

perfkit = scriptload.perfkit
jvmrec = perfkit._jvmrec()


class LabelTest(unittest.TestCase):
    def test_counted_phase_5_to_7_labels_need_the_manifest(self):
        # Fails when a counted p5-, p6- or p7- label can run without FRJ_PERF_MANIFEST.
        for label in ("p5-6-gc-p0-a", "p6-3-run1-p0-a", "p7-2-x-p1-b", "p5-7-sweep-l100", "p5-x"):
            self.assertTrue(perfkit.counted_label(label), label)
            with self.assertRaises(perfkit.SetupError) as raised:
                perfkit.resolve_manifest(label, None, {})
            self.assertIn("FRJ_PERF_MANIFEST", str(raised.exception))
            self.assertEqual(perfkit.resolve_manifest(label, None, {"FRJ_PERF_MANIFEST": "/m"}), "/m")

    def test_calibration_and_self_test_labels_run_without_it(self):
        for label in ("p5-1-st-gc-p0-a", "p6-2-st-x", "p7-4-cal-aa-p0-a", "p5-6-cal-aa1-p0-b"):
            self.assertFalse(perfkit.counted_label(label), label)
            self.assertIsNone(perfkit.resolve_manifest(label, None, {}))

    def test_phase_4_labels_keep_their_rules(self):
        # I1: exactly the phase-4 list is counted; p4-2-, p4-3-, p4-16- and p3- labels are not.
        for label in ("p4-4-gj-p0-go", "p4-5-a", "p4-7-x"):
            self.assertTrue(perfkit.counted_label(label))
            with self.assertRaises(perfkit.SetupError):
                perfkit.resolve_manifest(label, None, {})
        for label in ("p4-2-gj1", "p4-3-x", "p4-16-r2-cam-p0-a", "p3-1-lab", "lab-clock", "p4-1-st-x"):
            self.assertFalse(perfkit.counted_label(label), label)
            self.assertIsNone(perfkit.resolve_manifest(label, None, {}))
        self.assertEqual(perfkit.COUNTED_LABEL_PREFIXES, ("p4-4-", "p4-5-", "p4-7-"))

    def test_phase_5_output_is_under_build_perf(self):
        root = pathlib.Path("/x/checkout")
        self.assertEqual(perfkit.labkit.default_out(root, "perf", "p5-1-st-a"), root / "build/perf/p5-1-st-a")


class DispatcherMemoryTest(unittest.TestCase):
    def test_dispatcher_limit_is_one_override_entry(self):
        made = perfkit.make_override(dispatcher_mem_limit_mib=384)
        self.assertEqual(made["document"], {"services": {"dispatcher": {"mem_limit": "384m"}}})
        self.assertEqual(made["parameters"], {"dispatcher_mem_limit_mib": 384})
        for name in ("dispatcher_mem_limit_mib", "gateway_cpus"):
            self.assertIn(name, perfkit.OVERRIDE_KEYS)
            self.assertIn(name, perfkit.VARIANT_KEYS)
            self.assertIn(name, perfkit.FLAT_OVERRIDE_KEYS)

    def test_bad_values_are_refused(self):
        for value in (0, -64, True, "384", 384.0):
            with self.assertRaises(perfkit.SetupError):
                perfkit.make_override(dispatcher_mem_limit_mib=value)

    def test_hand_written_override_still_refuses_it(self):
        # The hand-written override keeps the phase-4 keys only; perfkit generates the new ones.
        directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(directory))
        hand = directory / "hand.yml"
        hand.write_text("services:\n  dispatcher:\n    mem_limit: \"384m\"\n")
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_override_file(hand)


class GatewayCpuTest(unittest.TestCase):
    def test_plan_gives_each_gateway_one_free_logical_cpu(self):
        lab = perfkit.PLANS["lab"]
        wide = perfkit.PLANS["gateways-2cpu"]
        self.assertEqual(wide["gateway-a"], "4-5,14")
        self.assertEqual(wide["gateway-b"], "6-7,15")
        self.assertEqual({k: v for k, v in wide.items() if not k.startswith("gateway-")},
                         {k: v for k, v in lab.items() if not k.startswith("gateway-")})
        used = set()
        for name, cpus in lab.items():
            if name != "migrate":
                used |= perfkit.cpu_set(cpus)
        added = (perfkit.cpu_set(wide["gateway-a"]) | perfkit.cpu_set(wide["gateway-b"])) - used
        self.assertEqual(added, {14, 15})
        self.assertFalse(perfkit.cpu_set(wide["gateway-a"]) & perfkit.cpu_set(wide["gateway-b"]))
        self.assertFalse(added & set(range(20, 32)))

    def test_two_cpus_set_both_gateways(self):
        made = perfkit.make_override(gateway_cpus=2, cpuset_plan="gateways-2cpu", gateway_mem_limit_mib=320)
        self.assertEqual(made["document"]["services"], {
            "gateway-a": {"mem_limit": "320m", "cpus": 2, "cpuset": "4-5,14"},
            "gateway-b": {"mem_limit": "320m", "cpus": 2, "cpuset": "6-7,15"},
        })
        self.assertEqual(made["parameters"], {"gateway_mem_limit_mib": 320, "gateway_cpus": 2,
                                              "cpuset_plan": "gateways-2cpu"})
        one = perfkit.make_override(gateway_cpus=1, cpuset_plan="lab")
        self.assertEqual(one["document"]["services"]["gateway-a"], {"cpus": 1, "cpuset": "4-5"})
        perfkit.make_override(gateway_cpus=1, control_api_cpus=1, cpuset_plan="lab")

    def test_refusals(self):
        for kwargs in (
            {"gateway_cpus": 2, "cpuset_plan": "lab"},
            {"gateway_cpus": 2},
            {"gateway_cpus": 1, "cpuset_plan": "gateways-2cpu"},
            {"gateway_cpus": 3, "cpuset_plan": "gateways-2cpu"},
            {"gateway_cpus": True, "cpuset_plan": "lab"},
            {"cpuset_plan": "gateways-2cpu"},
            {"gateway_cpus": 2, "cpuset_plan": "control-api-2cpu", "control_api_cpus": 2},
            {"gateway_cpus": 2, "cpuset_plan": "gateways-2cpu", "control_api_cpus": 1},
            {"gateway_cpus": 2, "cpuset_plan": "nope"},
        ):
            with self.assertRaises(perfkit.SetupError, msg=kwargs):
                perfkit.make_override(**kwargs)

    def test_phase_4_cpu_rules_are_unchanged(self):
        # I1: control_api_cpus keeps its rules and messages.
        made = perfkit.make_override(control_api_cpus=2, cpuset_plan="control-api-2cpu")
        self.assertEqual(made["document"]["services"], {"control-api": {"cpus": 2, "cpuset": "0-1,14-15"}})
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.make_override(control_api_cpus=2, cpuset_plan="lab")
        self.assertIn("cpus 2 is accepted only with cpuset plan control-api-2cpu", str(raised.exception))

    def test_verify_container_checks_the_two_cpu_gateway(self):
        # Scope 4: the override is checked against HostConfig and the cgroup's cpu.max and cpuset.
        cfg = {"cpus": 2, "cpuset": "4-5,14", "mem_limit": 268435456, "pids_limit": 128}
        expected = perfkit.limits_of(cfg)
        info = {"HostConfig": {"CpusetCpus": "4-5,14", "NanoCpus": 2_000_000_000, "Memory": 268435456,
                               "PidsLimit": 128}, "State": {"Pid": 77}, "Image": "sha256:x"}
        files = {"/proc/77/cgroup": "0::/c\n", "/sys/fs/cgroup/c/cpuset.cpus.effective": "4-5,14\n",
                 "/sys/fs/cgroup/c/cpu.max": "200000 100000\n", "/sys/fs/cgroup/c/memory.max": "268435456\n"}
        seen = perfkit.verify_container("gateway-a", info, expected, files.__getitem__)
        self.assertEqual(seen["cgroup"]["cpu.max"], "200000 100000")
        files["/sys/fs/cgroup/c/cpu.max"] = "100000 100000\n"
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.verify_container("gateway-a", info, expected, files.__getitem__)


def _limits(plan="lab", gateway_nano=1_000_000_000, dispatcher_memory=268435456):
    rows = {}
    for name in perfkit.STACK_SERVICES:
        rows[name] = {"cpuset": perfkit.PLANS[plan][name], "nano_cpus": 1_000_000_000, "memory": 268435456,
                      "pids_limit": 128}
    for name in ("gateway-a", "gateway-b"):
        rows[name]["nano_cpus"] = gateway_nano
    rows["dispatcher"]["memory"] = dispatcher_memory
    return rows


def _run(letter, overrides, plan="lab", kind="java-only", **limits):
    return {"kind": kind, "variant": letter, "image_set": "java", "images": "images.json", "device_side": "go",
            "overrides": overrides, "parameters": {"rate": 10}, "fingerprint": "f",
            "cpusets": {n: perfkit.PLANS[plan][n] for n in perfkit.STACK_SERVICES},
            "limits": _limits(plan, **limits), "image_ids": {"t": "sha256:1"}}


def _prereg(kind, key, a, b, overrides=None, plan="lab"):
    return {"kind": kind, "variant_key": key, "variants": {"A": a, "B": b}, "fingerprint": "f",
            "image_ids": {"t": "sha256:1"}, "cpusets": {n: perfkit.PLANS[plan][n] for n in perfkit.STACK_SERVICES},
            "limits": _limits(plan), "overrides": overrides or {}, "parameters": {"rate": 10}}


ZGC = "-XX:+UseZGC"
G1 = "-XX:+UseG1GC"


class VariantCellTest(unittest.TestCase):
    def test_java_opts_append_pair_differs_in_its_key_only(self):
        prereg = _prereg("java-only", "java_opts_append.gateway-a", G1, ZGC)
        a = _run("A", {"java_opts_append": {"gateway-a": G1}})
        b = _run("B", {"java_opts_append": {"gateway-a": ZGC}})
        perfkit.check_pair(a, b, prereg)
        two = copy.deepcopy(b)
        two["overrides"]["gateway_mem_limit_mib"] = 320
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(a, two, prereg)
        self.assertIn("gateway_mem_limit_mib differs", str(raised.exception))
        other = copy.deepcopy(b)
        other["overrides"]["java_opts_append"]["control-api"] = "-Dfrj.x=1"
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(a, other, prereg)

    def test_java_aa_calibration_carries_the_variant_options_on_both_halves(self):
        prereg = _prereg("java-aa", "java_opts_append.gateway-a", ZGC, ZGC)
        a = _run("A", {"java_opts_append": {"gateway-a": ZGC}}, kind="java-aa")
        b = _run("B", {"java_opts_append": {"gateway-a": ZGC}}, kind="java-aa")
        self.assertEqual(perfkit.derive_kind(a, b, prereg), "java-aa")
        perfkit.check_pair(a, b, prereg)
        perfkit._check_prereg_values(prereg, a)
        differ = _run("B", {"java_opts_append": {"gateway-a": G1}}, kind="java-aa")
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(a, differ, prereg)
        extra = _run("B", {"java_opts_append": {"gateway-a": ZGC}, "gateway_mem_limit_mib": 320}, kind="java-aa")
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(a, extra, prereg)
        unequal = _prereg("java-aa", "java_opts_append.gateway-a", ZGC, G1)
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(a, b, unequal)

    def test_phase_4_aa_still_refuses_java_opts_append(self):
        # I1: kind aa is unchanged; only the declared java-aa kind accepts the options.
        prereg = _prereg("aa", "java_opts_append.gateway-a", ZGC, ZGC)
        a = _run("A", {"java_opts_append": {"gateway-a": ZGC}}, kind=None)
        b = _run("B", {"java_opts_append": {"gateway-a": ZGC}}, kind=None)
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(a, b, prereg)
        self.assertIn("java_opts_append is refused", str(raised.exception))
        with self.assertRaises(perfkit.SetupError):
            perfkit.make_override(kind="aa", image_set="java", java_opts_append={"gateway-a": ZGC})

    def test_gateway_cpus_variant_carries_its_plan(self):
        prereg = _prereg("java-only", "gateway_cpus", 1, 2, overrides={"cpuset_plan": "lab", "gateway_cpus": 1})
        a = _run("A", {"gateway_cpus": 1, "cpuset_plan": "lab"})
        b = _run("B", {"gateway_cpus": 2, "cpuset_plan": "gateways-2cpu"}, plan="gateways-2cpu",
                 gateway_nano=2_000_000_000)
        perfkit.check_pair(a, b, prereg)
        perfkit._check_prereg_values(prereg, a)
        perfkit._check_prereg_values(prereg, b)
        wrong = _run("B", {"gateway_cpus": 2, "cpuset_plan": "lab"}, gateway_nano=2_000_000_000)
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.check_pair(a, wrong, prereg)
        self.assertIn("cpuset_plan differs", str(raised.exception))
        with self.assertRaises(perfkit.CheckFailed):
            perfkit._check_prereg_values(prereg, wrong)

    def test_dispatcher_memory_variant_sets_the_limit(self):
        prereg = _prereg("java-only", "dispatcher_mem_limit_mib", 256, 384,
                         overrides={"dispatcher_mem_limit_mib": 256})
        a = _run("A", {"dispatcher_mem_limit_mib": 256})
        b = _run("B", {"dispatcher_mem_limit_mib": 384}, dispatcher_memory=384 * 1024**2)
        perfkit.check_pair(a, b, prereg)
        perfkit._check_prereg_values(prereg, b)
        b["limits"]["dispatcher"]["memory"] = 268435456
        with self.assertRaises(perfkit.CheckFailed):
            perfkit._check_prereg_values(prereg, b)

    def test_cells_carry_their_own_comparison(self):
        # Scope 2: one prereg.json holds a variant cell and its A/A cell; the cell's kind, key and variants apply.
        top = _prereg("java-only", "java_opts_append.gateway-a", G1, ZGC)
        top["cells"] = {
            "gc": {"parameters": {"rate": 10}},
            "aa-zgc": {"kind": "java-aa", "variants": {"A": ZGC, "B": ZGC}, "parameters": {"rate": 10}},
        }
        view = perfkit.cell_view(top, "aa-zgc")
        self.assertEqual(view["kind"], "java-aa")
        self.assertEqual(view["variant_key"], "java_opts_append.gateway-a")
        a = dict(_run("A", {"java_opts_append": {"gateway-a": ZGC}}, kind="java-aa"), prereg_cell="aa-zgc")
        b = dict(_run("B", {"java_opts_append": {"gateway-a": ZGC}}, kind="java-aa"), prereg_cell="aa-zgc")
        perfkit.check_pair(a, b, view)
        perfkit._check_prereg_values(top, b)
        gc = perfkit.cell_view(top, "gc")
        self.assertEqual(gc["kind"], "java-only")
        perfkit.check_pair(dict(_run("A", {"java_opts_append": {"gateway-a": G1}}), prereg_cell="gc"),
                           dict(_run("B", {"java_opts_append": {"gateway-a": ZGC}}), prereg_cell="gc"), gc)

    def test_run_pairs_drives_a_java_aa_cell(self):
        directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(directory))
        images = directory / "images.json"
        images.write_text(json.dumps([{"service": "control-api", "side": "java", "tag": "t", "image_id": "sha256:1"}]))
        top = _prereg("java-only", "java_opts_append.gateway-a", G1, ZGC)
        top["cells"] = {"aa-zgc": {"kind": "java-aa", "variants": {"A": ZGC, "B": ZGC},
                                   "parameters": {"rate": 10, "pairs": 2, "first": "A"}}}
        path = directory / "prereg.json"
        path.write_text(json.dumps(top))
        calls = []
        variant = {"image_set": "java", "images": str(images), "overrides": {"java_opts_append": {"gateway-a": ZGC}}}

        def fake(label, **call):
            calls.append((label, call["kind"], call["variant"], call["prereg_cell"]))
            return 0
        codes = perfkit.run_pairs(path, {"A": variant, "B": variant}, 2, "A", label_prefix="p5-6-cal-aa1-",
                                  run_measurement=fake, cell="aa-zgc")
        self.assertEqual(codes, [0, 0, 0, 0])
        self.assertEqual([c[0] for c in calls], ["p5-6-cal-aa1-p0-a", "p5-6-cal-aa1-p0-b",
                                                 "p5-6-cal-aa1-p1-b", "p5-6-cal-aa1-p1-a"])
        self.assertTrue(all(c[1] == "java-aa" and c[3] == "aa-zgc" for c in calls))
        bad = {"image_set": "java", "images": str(images), "overrides": {"java_opts_append": {"gateway-a": G1}}}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.run_pairs(path, {"A": variant, "B": bad}, 2, "A", label_prefix="p5-6-cal-aa2-",
                              run_measurement=fake, cell="aa-zgc")
        self.assertEqual(len(calls), 4)


class _Attempt:
    def __init__(self, out):
        self.out = pathlib.Path(out)
        self.record = {"failure": None}
        self.steps = []

    @contextlib.contextmanager
    def stage(self, name, output=None):
        self.steps.append(name)
        yield

    def fail_step(self, step=None, error="", output=None, exit_code=1):
        if self.record["failure"] is None:
            self.record["failure"] = {"step": step, "error": str(error)}

    def save(self):
        pass


class JvmRecordTest(unittest.TestCase):
    def test_plan_comes_from_the_appended_options(self):
        self.assertEqual(perfkit.jvm_record_plan({}), {})
        self.assertEqual(perfkit.jvm_record_plan({"java_opts_append": {"gateway-b": "-Dfrj.sample=A"}}), {})
        opts = jvmrec.options_text(["gc", "jfr"])
        self.assertEqual(perfkit.jvm_record_plan({"java_opts_append": {"gateway-a": opts}}),
                         {"gateway-a": ["gc", "jfr"]})

    def test_a_missing_record_fails_the_attempt(self):
        attempt = _Attempt(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(attempt.out))

        def broken(out, plan, records, clients=(), appended=None):
            raise jvmrec.RecordError("gc log: no /tmp/frj-gc.log in c")
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.collect_jvm_records(attempt, {"gateway-a": ["gc"]}, {}, 0, collect=broken)
        self.assertEqual(attempt.record["failure"]["step"], "jvm-records")
        self.assertEqual(attempt.steps, ["jvm-records"])

    def test_a_failed_measure_keeps_its_failure(self):
        attempt = _Attempt(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(attempt.out))

        def broken(out, plan, records, clients=(), appended=None):
            raise jvmrec.RecordError("nmt: no summary")
        perfkit.collect_jvm_records(attempt, {"gateway-a": ["nmt"]}, {}, 1, collect=broken)
        self.assertIsNone(attempt.record["failure"])
        self.assertEqual(attempt.record["jvm_records_error"], "nmt: no summary")


class JvmRecordRunTest(unittest.TestCase):
    """The whole default body with fakes: records are read after measure (the samplers are stopped first, so they
    cover the measurement only) and before the stack goes down; a missing record fails the attempt with exit 1 and
    still takes the stack down."""

    def setUp(self):
        self.root = test_measure._git_root()
        self.addCleanup(lambda: shutil.rmtree(self.root))
        self.ledger = self.root / "ledger.jsonl"
        self.lock = self.root / "lab.lock"

    def _go(self, label, collect):
        flags = (pathlib.Path(scriptload.TESTS) / "data/jdk25/image.txt").read_text()
        base = "-Xss512k -Djava.io.tmpdir=/tmp"
        opts = jvmrec.options_text(["gc", "nmt"])

        def capture(argv, **kwargs):
            return 0, json.dumps(["JAVA_TOOL_OPTIONS=" + base]), ""
        with patch.object(perfkit.labkit, "capture", side_effect=capture):
            return test_measure.MeasureTest._run(self, label, lambda *_: 0, side="java", extra={
                "kind": "java-only", "override_kwargs": {"java_opts_append": {"gateway-a": opts}},
                "print_flags": lambda *_: flags, "jvm_collect": collect,
            })

    def test_records_are_read_before_teardown(self):
        # Fails also when the device simulators are not passed as the clients to stop before an NMT stop, or when
        # the appended options (the source of each record's /tmp bound) are not passed on.
        seen, passed, options = [], [], []

        def collect(out, plan, records, clients=(), appended=None):
            seen.append((plan, records["gateway-a"]["container_id"]))
            passed.append(list(clients))
            options.append(appended)
            return {"gateway-a": {"records": plan["gateway-a"]}}
        code, events, record = self._go("lab-jvm", collect)
        self.assertEqual(code, 0, record.get("failure"))
        self.assertEqual(seen, [({"gateway-a": ["gc", "nmt"]}, "c-gateway-a")])
        self.assertEqual(passed, [["device-1", "device-2", "device-3", "device-4"]])
        self.assertEqual(options, [{"gateway-a": jvmrec.options_text(["gc", "nmt"])}])
        self.assertEqual(record["jvm_record_plan"], {"gateway-a": ["gc", "nmt"]})
        self.assertEqual(record["jvm_records"], {"gateway-a": {"records": ["gc", "nmt"]}})
        self.assertEqual(record["jvm_records_dir"], "jvm")
        self.assertIn("jvm-records", [s["step"] for s in record["steps"]])
        self.assertLess(events.index("measure"), events.index("samplers stopped"))

    def test_missing_record_fails_and_the_stack_still_goes_down(self):
        def collect(out, plan, records, clients=(), appended=None):
            raise jvmrec.RecordError("jfr: no chunk under /tmp/frj-jfr in c")
        code, events, record = self._go("lab-jvm-missing", collect)
        self.assertEqual(code, 1)
        self.assertEqual(record["failure"]["step"], "jvm-records")
        self.assertEqual(record["verdict"], "failed")
        self.assertIn("down", events)


if __name__ == "__main__":
    unittest.main()
