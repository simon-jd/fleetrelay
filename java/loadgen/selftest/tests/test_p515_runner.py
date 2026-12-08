"""P5-15 in the loadgen runner: --pids-limit (perfkit's pids_limit override), the native-memory record and its
period, --jvm-settings (item 5a), and pairs on an option-group cell (java_opts_append[<service>,...]) with a string
or a per-service mapping value (item 2a).

Each test names the rule whose removal makes it fail. No Docker: the measurement is a fake, or perfkit's own
override and pair functions are called on what the runner hands them.
"""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner  # noqa: E402
import test_runner as tr  # noqa: E402
import test_p51_runner as p51  # noqa: E402
from test_p51_runner import _Calls, _open_spec  # noqa: E402

PERFKIT = runner.load_perfkit()
JVMREC = runner.load_jvmrec()


class PidsLimitTest(_Calls):
    def test_reaches_perfkit_and_the_range_matches(self):
        # Fails when --pids-limit does not reach perfkit's override or the runner's range drifts from perfkit's.
        self.assertEqual(runner.PIDS_LIMIT_RANGE, (PERFKIT.PIDS_LIMIT_MIN, PERFKIT.PIDS_LIMIT_MAX))
        code, calls = self.run_spec(_open_spec("p5-15-st-pids", pids_limit=1200))
        self.assertEqual(code, 0, self.stderr)
        override = calls[0][1]["override_kwargs"]
        self.assertEqual(override, {"pids_limit": 1200})
        self.assertEqual(calls[0][1]["kind"], "go-vs-java")
        made = PERFKIT.make_override(**override)
        self.assertEqual(sorted(made["document"]["services"]), sorted(PERFKIT.APP_SERVICES))
        self.assertEqual(_open_spec("p5-15-st-x", pids_limit=1200).parameters()["pids_limit"], 1200)

    def test_out_of_range_starts_nothing(self):
        # Negative control: an out-of-range pids_limit is refused before anything starts.
        for value in (127, 65537, 0, True):
            code, calls = self.run_spec(_open_spec("p5-15-st-x", pids_limit=value))
            self.assertEqual((code, calls), (2, []), value)
            self.assertIn("pids_limit must be an int from 128 to 65536", self.stderr)

    def test_refused_with_a_phase4_label(self):
        # I1: a phase-4 run cannot take the new option.
        code, calls = self.run_spec(_open_spec("p4-17-x", pids_limit=1200))
        self.assertEqual((code, calls), (2, []))
        self.assertIn("need a p5-, p6- or p7- label", self.stderr)

    def test_command_line(self):
        import argparse
        args = argparse.Namespace(java_opts=None, jvm_record=[("gateway-a", "nmt,native")], experiment_parameter=None,
                                  dispatcher_mem_limit_mib=None, gateway_cpus=None, variant=None, pids_limit=1200,
                                  native_period_s=2)
        values = runner._later_values(args)
        self.assertEqual(values["pids_limit"], 1200)
        self.assertEqual(values["native_period_s"], 2)
        self.assertEqual(values["jvm_records"], {"gateway-a": ["nmt", "native"]})
        parser = argparse.ArgumentParser()
        runner._add_later(parser)
        parsed = parser.parse_args(["--pids-limit", "1200", "--native-period", "2"])
        self.assertEqual((parsed.pids_limit, parsed.native_period_s), (1200, 2))


class NativeRecordTest(_Calls):
    def test_native_record_and_period(self):
        spec = _open_spec("p5-15-st-nat", jvm_records={"gateway-a": ["nmt", "native"]}, native_period_s=2)
        code, calls = self.run_spec(spec)
        self.assertEqual(code, 0, self.stderr)
        appended = calls[0][1]["override_kwargs"]["java_opts_append"]["gateway-a"]
        self.assertEqual(appended, JVMREC.options_text(["nmt", "native"], native_period_s=2))
        self.assertEqual(JVMREC.requested(appended), ["nmt", "native"])

    def test_native_without_nmt_starts_nothing(self):
        # Negative control: the NMT events requested without NMT are refused before an attempt.
        token = next(t for t in JVMREC.options_for(["nmt", "native"]) if t.startswith("-XX:StartFlightRecording"))
        for changes in ({"jvm_records": {"gateway-a": ["native"]}}, {"java_opts": {"gateway-a": token}},
                        {"native_period_s": 2}, {"jvm_records": {"gateway-a": ["gc"]}, "native_period_s": 2},
                        {"jvm_records": {"gateway-a": ["nmt", "native"]}, "native_period_s": 0}):
            code, calls = self.run_spec(_open_spec("p5-15-st-x", **changes))
            self.assertEqual((code, calls), (2, []), changes)

    def test_default_period_keeps_the_p51_options(self):
        # I1: without --native-period the record options are jvmrec's defaults, as P5-1 wrote them.
        spec = _open_spec("p5-15-st-x", jvm_records={"gateway-a": ["gc", "jfr"]})
        self.assertEqual(spec.java_opts_append()["gateway-a"], JVMREC.options_text(["gc", "jfr"]))
        self.assertNotIn("native_period_s", spec.parameters())


class GroupPairsTest(p51._Base):
    """pairs on an option-group cell through the real perfkit.run_pairs (P5-1's pair fixtures, not its tests)."""

    def setUp(self):
        super().setUp()
        self.calls = []
        self.java = tr._write_images(self.tmp / "java.json")

    prereg = p51.JavaOnlyPairsTest.prereg
    measurement = p51.JavaOnlyPairsTest.measurement
    run_pairs = p51.JavaOnlyPairsTest.run_pairs
    cell = p51.JavaOnlyPairsTest.cell

    GROUP = "java_opts_append[gateway-a,gateway-b]"

    def group_cell(self, kind, a, b, key=None):
        cell = self.cell(kind, a, b)
        cell["variant_key"] = key or self.GROUP
        cell["overrides"] = {"java_opts_append": {"gateway-a": a, "gateway-b": a}}
        return cell

    def test_group_cell_hands_each_half_its_value(self):
        serial, g1 = "-XX:+UseSerialGC", "-XX:+UseG1GC"
        code = self.run_pairs(self.prereg(self.group_cell("java-only", serial, g1)), "p5-15-st-grp-")
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual([(label, kw["kind"], kw["variant"], kw["override_kwargs"]["java_opts_append"])
                          for label, kw in self.calls],
                         [("p5-15-st-grp-p0-a", "java-only", "A", {"gateway-a": serial, "gateway-b": serial}),
                          ("p5-15-st-grp-p0-b", "java-only", "B", {"gateway-a": g1, "gateway-b": g1})])

    def test_group_aa_cell(self):
        serial = "-XX:+UseSerialGC"
        code = self.run_pairs(self.prereg(self.group_cell("java-aa", serial, serial)), "p5-15-st-grpaa-")
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual({kw["kind"] for _l, kw in self.calls}, {"java-aa"})

    def test_bad_group_starts_nothing(self):
        # Negative controls: a group naming an unknown or a repeated service is refused before any attempt.
        for key in ("java_opts_append[gateway-a,gateway-x]", "java_opts_append[gateway-a,gateway-a]",
                    "java_opts_append[gateway-b,gateway-a]"):
            self.calls.clear()
            code = self.run_pairs(self.prereg(self.group_cell("java-only", "-XX:+UseSerialGC", "-XX:+UseG1GC",
                                                              key=key)), "p5-15-st-bad-")
            self.assertEqual((code, self.calls), (2, []), key)

    def test_mapping_value_hands_each_service_its_own(self):
        # Item 2a: a mapping value gives each named service its own options; unnamed services keep the cell's.
        a, b = {"gateway-a": "-Dfrj.st.a=1", "gateway-b": "-Dfrj.st.b=1"}, "-Dfrj.st=0"
        cell = self.group_cell("java-only", "-Dfrj.st=0", "-Dfrj.st=0")
        cell["variants"] = {"A": a, "B": b}
        code = self.run_pairs(self.prereg(cell), "p5-15-st-map-")
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual([kw["override_kwargs"]["java_opts_append"] for _l, kw in self.calls],
                         [a, {"gateway-a": b, "gateway-b": b}])

    def test_bad_mapping_starts_nothing(self):
        # Negative control: a mapping naming a service outside the group, or leaving one out, starts nothing.
        for value in ({"gateway-a": "-Dx=1", "gateway-b": "-Dy=1", "control-api": "-Dz=1"}, {"gateway-a": "-Dx=1"}):
            self.calls.clear()
            cell = self.group_cell("java-only", "-Dfrj.st=0", "-Dfrj.st=0")
            cell["variants"] = {"A": value, "B": "-Dfrj.st=0"}
            code = self.run_pairs(self.prereg(cell), "p5-15-st-badmap-")
            self.assertEqual((code, self.calls), (2, []), value)


PINNED = "java/perf/tests/data/jvmrec/pinned.jfc"


class JvmSettingsTest(_Calls):
    def test_settings_reach_the_recording_and_perfkit(self):
        spec = _open_spec("p5-15-st-set", jvm_records={"gateway-a": ["jfr"]}, jvm_settings={"gateway-a": PINNED})
        code, calls = self.run_spec(spec)
        self.assertEqual(code, 0, self.stderr)
        override = calls[0][1]["override_kwargs"]
        self.assertEqual(override["java_opts_append"]["gateway-a"],
                         JVMREC.options_text(["jfr"], settings=str(runner.repo_root() / PINNED)))
        self.assertEqual(override["jvm_settings"], {"gateway-a": JVMREC.check_settings_file(PINNED)})
        PERFKIT.check_jvm_settings(override["jvm_settings"], override["java_opts_append"])

    def test_refusals_start_nothing(self):
        # Negative controls: a settings file without that service's jfr record, outside the repository, or ignored.
        for changes in ({"jvm_records": {"gateway-a": ["gc"]}, "jvm_settings": {"gateway-a": PINNED}},
                        {"jvm_records": {"gateway-a": ["jfr"]}, "jvm_settings": {"gateway-a": "/etc/hostname"}},
                        {"jvm_records": {"gateway-a": ["jfr"]}, "jvm_settings": {"gateway-a": "build/x.jfc"}},
                        {"jvm_records": {"gateway-a": ["jfr"]}, "jvm_settings": {"gateway-a": "../x.jfc"}}):
            code, calls = self.run_spec(_open_spec("p5-15-st-x", **changes))
            self.assertEqual((code, calls), (2, []), changes)
            self.assertIn("--jvm-settings gateway-a", self.stderr)

    def test_without_settings_the_p51_options(self):
        # I1: no --jvm-settings, no jvm_settings override, P5-1's default file.
        spec = _open_spec("p5-15-st-x", jvm_records={"gateway-a": ["jfr"]})
        self.assertNotIn("jvm_settings", spec.override_kwargs())
        self.assertEqual(spec.java_opts_append()["gateway-a"], JVMREC.options_text(["jfr"]))

    def test_command_line(self):
        import argparse
        parser = argparse.ArgumentParser()
        runner._add_later(parser)
        parsed = parser.parse_args(["--jvm-settings", f"gateway-a={PINNED}", "--jvm-record", "gateway-a=jfr"])
        self.assertEqual(runner._later_values(parsed)["jvm_settings"], {"gateway-a": PINNED})



class JvmChecksTest(_Calls):
    def test_options_reach_perfkit(self):
        expect = {"cgroup_root.gateway-a": "0::/", "threads.gateway-a.grpc-pt-": 0}
        code, calls = self.run_spec(_open_spec("p5-15-st-1a", thread_prefixes=["grpc-pt-"], expect=expect))
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual(calls[0][1]["override_kwargs"], {"thread_prefixes": ["grpc-pt-"], "expect": expect})
        PERFKIT.make_override(**calls[0][1]["override_kwargs"])

    def test_bad_expectation_starts_nothing(self):
        for changes in ({"thread_prefixes": ["a-very-long-prefix-"]},
                        {"expect": {"threads.gateway-a.grpc-pt-": 1}},
                        {"thread_prefixes": ["grpc-pt-"], "expect": {"threads.gateway-a.grpc-pt-": {"A": 1}}}):
            code, calls = self.run_spec(_open_spec("p5-15-st-x", **changes))
            self.assertEqual((code, calls), (2, []), changes)

    def test_command_line(self):
        import argparse
        parser = argparse.ArgumentParser()
        runner._add_later(parser)
        parsed = parser.parse_args(["--thread-prefix", "grpc-pt-", "--expect", "cgroup_root.gateway-a=0::/",
                                    "--expect", "threads.gateway-a.grpc-pt-=8",
                                    "--expect", 'threads.gateway-b.grpc-pt-={"A": 0, "B": 8}'])
        values = runner._later_values(parsed)
        self.assertEqual(values["thread_prefixes"], ["grpc-pt-"])
        self.assertEqual(values["expect"], {"cgroup_root.gateway-a": "0::/", "threads.gateway-a.grpc-pt-": 8,
                                            "threads.gateway-b.grpc-pt-": {"A": 0, "B": 8}})

if __name__ == "__main__":
    unittest.main()
