"""P5-1 rules of the loadgen runner: p5-/p6-/p7- labels, the single-run JVM options, records and overrides, the
variant of a Java-only cell, and the sweep subcommand.

Each test names the rule whose removal makes it fail. No Docker: the measurement is a fake, or perfkit's own
override, prereg and pair functions are called on what the runner hands them.
"""

import contextlib
import copy
import io
import json
import os
import sys
import unittest
from pathlib import Path

SELFTEST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SELFTEST))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner  # noqa: E402
import test_runner as tr  # noqa: E402
from test_p416 import _Base  # noqa: E402

PERFKIT = runner.load_perfkit()
JVMREC = runner.load_jvmrec()


def _rel(path: Path) -> str:
    return Path(path).resolve().relative_to(runner.repo_root().resolve()).as_posix()


def _open_spec(label, **changes):
    values = dict(label=label, side="java", mode="open", sessions=4, rate=2, warmup_seconds=1, steady_seconds=1)
    values.update(changes)
    return runner.AttemptSpec(**values)


class _Calls(_Base):
    def run_spec(self, spec, images=None, planned=None):
        calls = []

        def measurement(name, **kwargs):
            calls.append((name, kwargs))
            return 0

        with contextlib.redirect_stderr(io.StringIO()) as err:
            code = runner.execute_attempt(spec, measurement=measurement, images=images or self.images, planned=planned)
        self.stderr = err.getvalue()
        return code, calls


class LaterLabelTest(_Calls):
    def test_later_prefixes_are_accepted(self):
        # Fails when p5-/p6-/p7- labels stay refused (LATER_LABEL_PREFIXES) or other unknown prefixes are accepted.
        for label in ("p5-1-st-x", "p6-2-st-x", "p7-3-cal-x"):
            code, calls = self.run_spec(_open_spec(label))
            self.assertEqual((code, len(calls)), (0, 1), label)
        for label in ("p8-1-st-x", "p5x", "p55-1-st-x", "q5-1-st-x"):
            code, calls = self.run_spec(_open_spec(label))
            self.assertEqual((code, calls), (2, []), label)

    def test_counted_later_label_needs_prereg(self):
        # Fails when a p5-/p6-/p7- label that labkit.manifest_required names may run without --prereg, or a -cal- /
        # -st- label needs one.
        for label in ("p5-6-c1-p0-a", "p6-1-x", "p7-2-run-", "p5-x"):
            self.assertTrue(runner.prereg_required(label), label)
            self.assertIn("needs --prereg", runner.label_problem(label, None))
            code, calls = self.run_spec(_open_spec(label))
            self.assertEqual((code, calls), (2, []), label)
        for label in ("p5-1-st-x", "p5-6-cal-aa-", "p6-4-st-", "p7-1-cal-"):
            self.assertFalse(runner.prereg_required(label), label)
            self.assertIsNone(runner.label_problem(label, None))

    def test_perfkit_refusal_is_one_line(self):
        # Fails when a SetupError perfkit raises before compose (FRJ_PERF_MANIFEST unset for a counted label)
        # escapes as a traceback, changes the exit code 1, or when any other exception is swallowed.
        from unittest import mock

        def refuse(name, **kwargs):
            raise PERFKIT.SetupError("FRJ_PERF_MANIFEST is unset")

        def crash(name, **kwargs):
            raise RuntimeError("not a refusal")

        for measurement, expected in ((refuse, 1), (crash, None)):
            fake = mock.Mock(SetupError=PERFKIT.SetupError, run_measurement=measurement)
            with mock.patch.object(runner, "load_perfkit", return_value=fake), \
                    contextlib.redirect_stderr(io.StringIO()) as err:
                if expected is None:
                    with self.assertRaises(RuntimeError):
                        runner.execute_attempt(_open_spec("p5-1-st-x"), images=self.images)
                    continue
                code = runner.execute_attempt(_open_spec("p5-1-st-x"), images=self.images)
            self.assertEqual(code, expected)
            self.assertEqual(err.getvalue(), "run refused: FRJ_PERF_MANIFEST is unset\n")

    def test_phase4_rules_unchanged(self):
        # Fails when a p4- label's prereg rule now follows labkit's later-phase rule.
        self.assertTrue(runner.prereg_required("p4-5-x"))
        self.assertTrue(runner.prereg_required("p4-7-c1-"))
        self.assertFalse(runner.prereg_required("p4-5-cal-x"))
        self.assertFalse(runner.prereg_required("p4-3-x"))
        self.assertFalse(runner.prereg_required("p4-17-x"))
        self.assertIn("counted P4-5 label", runner.label_problem("p4-5-x", None))

    def test_later_label_images_path_is_relative(self):
        # Fails when a p5- label hands perfkit an absolute images path (perfkit records it verbatim).
        code, calls = self.run_spec(_open_spec("p5-1-st-x"))
        self.assertEqual(code, 0)
        self.assertEqual(calls[0][1]["images"], _rel(self.images))


class SingleRunOptionsTest(_Calls):
    def test_p4_invocation_hands_perfkit_the_frozen_call(self):
        # Fails when a phase-4 single run gains a kind other than go-vs-java, a variant, experiment parameters or
        # another override key.
        code, calls = self.run_spec(_open_spec("p4-17-x", side="go", gateway_mem_limit_mib=512))
        self.assertEqual(code, 0)
        (_name, kwargs), = calls
        self.assertEqual(kwargs["kind"], "go-vs-java")
        self.assertEqual(kwargs["override_kwargs"], {"gateway_mem_limit_mib": 512})
        self.assertNotIn("variant", kwargs)
        self.assertNotIn("experiment_parameters", kwargs)

    def test_later_options_refused_with_phase4_labels(self):
        # Fails when a P5-1 option is accepted with a p4- label (I1: phase-4 runs are unchanged).
        for changes in ({"java_opts": {"gateway-a": "-XX:+UseZGC"}}, {"jvm_records": {"gateway-a": ["gc"]}},
                        {"dispatcher_mem_limit_mib": 384}, {"gateway_cpus": 2}, {"experiment_parameters": ["X"]}):
            code, calls = self.run_spec(_open_spec("p4-17-x", **changes))
            self.assertEqual((code, calls), (2, []), changes)
            self.assertIn("need a p5-, p6- or p7- label", self.stderr)

    def test_java_opts_and_records_reach_java_opts_append(self):
        # Fails when --jvm-record does not append jvmrec's own options (perfkit would then collect nothing), when
        # --java-opts is lost, or when the kind stays go-vs-java (perfkit refuses java_opts_append there).
        spec = _open_spec("p5-1-st-g1", java_opts={"gateway-a": "-XX:+UseG1GC"},
                          jvm_records={"gateway-a": ["gc", "jfr"], "control-api": ["nmt"]},
                          experiment_parameters=["UseG1GC", "UseSerialGC"])
        code, calls = self.run_spec(spec)
        self.assertEqual(code, 0, self.stderr)
        (_name, kwargs), = calls
        appended = kwargs["override_kwargs"]["java_opts_append"]
        self.assertEqual(appended["gateway-a"], "-XX:+UseG1GC " + JVMREC.options_text(["gc", "jfr"]))
        self.assertEqual(appended["control-api"], JVMREC.options_text(["nmt"]))
        self.assertEqual(JVMREC.plan_for(appended), {"control-api": ["nmt"], "gateway-a": ["gc", "jfr"]})
        self.assertEqual(kwargs["kind"], "java-only")
        self.assertEqual(kwargs["experiment_parameters"], ["UseG1GC", "UseSerialGC"])
        made = PERFKIT.make_override(**dict(kwargs["override_kwargs"], kind=kwargs["kind"], image_set="java",
                                            image_envs={"gateway-a": ["JAVA_TOOL_OPTIONS=-Xss512k"],
                                                        "control-api": ["JAVA_TOOL_OPTIONS=-Xss512k"]}))
        self.assertEqual(PERFKIT.jvm_record_plan(made["parameters"]), {"control-api": ["nmt"],
                                                                       "gateway-a": ["gc", "jfr"]})

    def test_overrides_and_their_plan(self):
        # Fails when dispatcher_mem_limit_mib or gateway_cpus does not reach perfkit, or gateway_cpus is handed
        # without its cpuset plan (perfkit refuses it alone), or the runner's plan map drifts from perfkit's.
        self.assertEqual(runner.GATEWAY_CPU_PLANS, PERFKIT.GATEWAY_CPU_PLANS)
        code, calls = self.run_spec(_open_spec("p5-1-st-ov", dispatcher_mem_limit_mib=384, gateway_cpus=2))
        self.assertEqual(code, 0, self.stderr)
        override = calls[0][1]["override_kwargs"]
        self.assertEqual(override, {"dispatcher_mem_limit_mib": 384, "gateway_cpus": 2, "cpuset_plan": "gateways-2cpu"})
        self.assertEqual(calls[0][1]["kind"], "go-vs-java")
        made = PERFKIT.make_override(**override)
        self.assertEqual(made["document"]["services"]["dispatcher"], {"mem_limit": "384m"})
        self.assertEqual(made["document"]["services"]["gateway-a"], {"cpus": 2, "cpuset": "4-5,14"})

    def test_bad_values_start_nothing(self):
        # Fails when a value perfkit or jvmrec would refuse later starts an attempt.
        for changes in ({"gateway_cpus": 3}, {"dispatcher_mem_limit_mib": 0}, {"jvm_records": {"gateway-a": ["heap"]}},
                        {"java_opts": {"gateway-a": " -Xss1m"}}, {"variant": "A"}, {"variant": "C", "prereg": "p"},
                        {"java_opts": {"gateway-a": "-XX:+UseZGC"}, "side": "go"}):
            code, calls = self.run_spec(_open_spec("p5-1-st-x", **changes))
            self.assertEqual((code, calls), (2, []), changes)

    def test_parameters_record_the_later_options(self):
        # Fails when a run without --prereg loses the P5-1 options from its parameters record.
        spec = _open_spec("p5-1-st-x", jvm_records={"gateway-a": ["gc"]}, gateway_cpus=2)
        self.assertEqual(spec.parameters()["jvm_records"], {"gateway-a": ["gc"]})
        self.assertEqual(spec.parameters()["gateway_cpus"], 2)
        self.assertNotIn("jvm_records", _open_spec("p4-17-x").parameters())


GC_CELL_OVERRIDES = {"java_opts_append": {"gateway-a": "-XX:+UseSerialGC"}}


class VariantRunTest(_Calls):
    """One variant of a Java-only prereg cell as a single run: kind, variant and the prereg comparison."""

    def prereg(self):
        a = "-XX:+UseG1GC " + JVMREC.options_text(["gc"])
        b = "-XX:+UseZGC " + JVMREC.options_text(["gc"])
        body = {
            "kind": "go-vs-java", "fingerprint": "f" * 64,
            "image_ids": {rec["tag"]: rec["image_id"] for rec in json.loads(self.images.read_text())},
            "cpusets": {}, "limits": {}, "experiment_parameters": ["UseG1GC", "UseZGC", "UseSerialGC"],
            "cells": {"gc": {"kind": "java-only", "variant_key": "java_opts_append.gateway-a",
                             "variants": {"A": a, "B": b},
                             "parameters": {"mode": "open", "sessions": 4, "rate": 2, "warmup_seconds": 1,
                                            "steady_seconds": 1},
                             "overrides": copy.deepcopy(GC_CELL_OVERRIDES)}},
        }
        path, digest = self.write_prereg(body)
        return path, body, a, b

    def test_variant_run_is_compared_with_its_variant(self):
        # Fails when --variant is not handed to perfkit, the kind is not the cell's, or the appended options are not
        # what perfkit's prereg comparison expects for that variant.
        path, body, a, b = self.prereg()
        for letter, opts in (("A", a), ("B", b)):
            spec = _open_spec(f"p5-6-gc-{letter.lower()}", prereg=str(path), prereg_cell="gc", variant=letter,
                              java_opts={"gateway-a": opts.split(" ", 1)[0]}, jvm_records={"gateway-a": ["gc"]},
                              experiment_parameters=["UseG1GC", "UseZGC", "UseSerialGC"])
            code, calls = self.run_spec(spec)
            self.assertEqual(code, 0, self.stderr)
            (_name, kwargs), = calls
            self.assertEqual((kwargs["kind"], kwargs["variant"], kwargs["prereg_cell"]), ("java-only", letter, "gc"))
            view = PERFKIT.cell_view(body, "gc")
            overrides = PERFKIT.make_override(**dict(kwargs["override_kwargs"], kind="java-only", image_set="java",
                                                     image_envs={"gateway-a": ["JAVA_TOOL_OPTIONS=-Xss512k"]}))
            self.assertEqual(overrides["parameters"], PERFKIT._with_variant(view, {"variant": letter}, "overrides"))
            self.assertEqual(kwargs["parameters"], view["parameters"])

    def test_wrong_variant_options_differ(self):
        # Fails when a run carrying variant B's options may be recorded as variant A.
        path, body, a, b = self.prereg()
        spec = _open_spec("p5-6-gc-a", prereg=str(path), prereg_cell="gc", variant="A",
                          java_opts={"gateway-a": "-XX:+UseZGC"}, jvm_records={"gateway-a": ["gc"]})
        code, calls = self.run_spec(spec)
        self.assertEqual(code, 0)
        made = PERFKIT.make_override(**dict(calls[0][1]["override_kwargs"], kind="java-only", image_set="java",
                                            image_envs={"gateway-a": ["JAVA_TOOL_OPTIONS=-Xss512k"]}))
        view = PERFKIT.cell_view(body, "gc")
        self.assertNotEqual(made["parameters"], PERFKIT._with_variant(view, {"variant": "A"}, "overrides"))

    def test_kind_rule(self):
        # Fails when a phase-4-shaped single run is not go-vs-java, or a run with JVM options is not java-only.
        self.assertEqual(runner.single_run_kind(_open_spec("p4-5-x"), {"kind": "java-only"}), "go-vs-java")
        self.assertEqual(runner.single_run_kind(_open_spec("p5-1-st-x"), None), "go-vs-java")
        self.assertEqual(runner.single_run_kind(_open_spec("p5-1-st-x", java_opts={"gateway-a": "-Xss1m"}), None),
                         "java-only")
        aa = {"cells": {"aa": {"kind": "java-aa"}}}
        self.assertEqual(runner.single_run_kind(_open_spec("p5-6-cal-x", prereg_cell="aa", variant="A",
                                                           prereg="p"), aa), "java-aa")


class JavaOnlyPairsTest(_Base):
    """pairs on a Java-only cell (java_opts_append and gateway memory variant keys) and its java-aa calibration,
    through the real perfkit.run_pairs with a fake per-run measurement."""

    def setUp(self):
        super().setUp()
        self.calls = []
        self.java = tr._write_images(self.tmp / "java.json")

    def prereg(self, cell):
        rows = json.loads(self.java.read_text())
        body = {"kind": "go-vs-java", "fingerprint": "f" * 64,
                "image_ids": {rec["tag"]: rec["image_id"] for rec in rows},
                "cpusets": {}, "limits": {"gateway-a": {"memory": 256 * 1024 ** 2},
                                          "gateway-b": {"memory": 256 * 1024 ** 2}},
                "cells": {"c": cell}}
        path, _digest = self.write_prereg(body)
        return path

    def measurement(self, label, **kwargs):
        self.calls.append((label, kwargs))
        return 0

    def run_pairs(self, prereg, prefix, measurement=None):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = runner.cmd_pairs(prereg, "c", prefix, images_a=self.java, images_b=self.java, image_set_a="java",
                                    image_set_b="java", measurement=measurement or self.measurement, kit=PERFKIT)
        self.stderr = err.getvalue()
        return code

    def cell(self, kind, a, b, key="java_opts_append.gateway-a"):
        return {"kind": kind, "variant_key": key, "variants": {"A": a, "B": b},
                "parameters": {"mode": "open", "sessions": 4, "rate": 2, "warmup_seconds": 1, "steady_seconds": 1,
                               "pairs": 1, "first": "A"},
                "overrides": {"java_opts_append": {"gateway-a": a}} if key.startswith("java_opts") else
                {"gateway_mem_limit_mib": 256}}

    def test_java_only_gc_cell(self):
        # Fails when a p5- prefix is refused, or perfkit does not derive java-only from one Java file and the cell's
        # variant key, or a half is not handed its variant's options.
        g1, zgc = "-XX:+UseG1GC", "-XX:+UseZGC"
        code = self.run_pairs(self.prereg(self.cell("java-only", g1, zgc)), "p5-6-c-")
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual([(label, kw["kind"], kw["variant"], kw["override_kwargs"]["java_opts_append"]["gateway-a"])
                          for label, kw in self.calls],
                         [("p5-6-c-p0-a", "java-only", "A", g1), ("p5-6-c-p0-b", "java-only", "B", zgc)])

    def test_java_aa_cell(self):
        # Fails when the A/A calibration of a Java-only variant is not derived as java-aa, or carries other options.
        g1 = "-XX:+UseG1GC"
        code = self.run_pairs(self.prereg(self.cell("java-aa", g1, g1)), "p5-6-cal-aa-")
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual({(kw["kind"], kw["override_kwargs"]["java_opts_append"]["gateway-a"]) for _l, kw in self.calls},
                         {("java-aa", g1)})
        self.calls.clear()
        self.assertEqual(self.run_pairs(self.prereg(self.cell("java-aa", g1, "-XX:+UseZGC")), "p5-6-cal-aa-"), 2)
        self.assertEqual(self.calls, [])

    def test_counted_prefix_needs_prereg_label_rule_in_pairs(self):
        # Fails when a counted later-phase prefix is refused in pairs (it always has --prereg) or a bad prefix runs.
        g1, zgc = "-XX:+UseG1GC", "-XX:+UseZGC"
        prereg = self.prereg(self.cell("java-only", g1, zgc))
        self.assertEqual(self.run_pairs(prereg, "p8-1-c-"), 2)
        self.assertEqual(self.calls, [])

    def test_half_records_its_variants_memory_limit(self):
        # Fails when a Java-only half with an override variant key is handed the cell's base value (perfkit's
        # check_pair refuses the pair: "gateway_mem_limit_mib differs"), or the runner's own record of the half keeps
        # the base value instead of the variant's.
        seen = []
        real = runner.run_measure

        def fake_measure(spec, attempt, records, root, images_path):
            seen.append((spec.label, spec.gateway_mem_limit_mib))
            return 0

        def measurement(label, **kwargs):
            attempt = tr.FakeAttempt(self.tmp / "attempts" / label)
            attempt.label = label
            attempt.record.update(side=kwargs["side"], pair=kwargs["pair"], variant=kwargs["variant"])
            self.calls.append((label, kwargs))
            return kwargs["measure"](attempt, {})

        runner.run_measure = fake_measure
        try:
            code = self.run_pairs(self.prereg(self.cell("java-only", 256, 384, key="gateway_mem_limit_mib")),
                                  "p5-1-st-mem-", measurement=measurement)
        finally:
            runner.run_measure = real
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual(seen, [("p5-1-st-mem-p0-a", 256), ("p5-1-st-mem-p0-b", 384)])
        self.assertEqual([kw["override_kwargs"]["gateway_mem_limit_mib"] for _l, kw in self.calls], [256, 384])


def _summary(p99, timeouts=0, errors=None):
    return {"windows": {"steady": {"receipt": {"unit": "us", "count": 100, "p99": p99},
                                   "counts": {"timeouts": timeouts, "receipt_less_failures": 0,
                                              "errors": errors or {}}}}}


class SweepTest(_Base):
    def sweep(self, template, p99s, schedule=(100, 200, 400), threshold=250_000, codes=None, **kwargs):
        calls = []

        def measurement(name, **kw):
            calls.append((name, kw))
            return (codes or {}).get(name, 0)

        out = self.tmp / "sweep.json"
        summaries = {f"p5-1-st-sw-s{n}": _summary(p) for n, p in zip(schedule, p99s)}
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            code = runner.cmd_sweep(template, "p5-1-st-sw-", list(schedule), threshold, images=self.images,
                                    measurement=measurement, summary_of=summaries.get, out=out, **kwargs)
        self.stderr = err.getvalue()
        result = json.loads(out.read_text()) if out.is_file() else None
        return code, calls, result

    def template(self, **changes):
        values = dict(label="p5-1-st-sw-", side="java", mode="open", rate=50, warmup_seconds=5, steady_seconds=10)
        values.update(changes)
        return runner.AttemptSpec(**values)

    def test_stops_at_the_first_level_that_does_not_hold(self):
        # Fails when the sweep runs past the stopping level, labels levels otherwise, or loses the decision record.
        code, calls, result = self.sweep(self.template(), [100_000, 300_000, 50_000])
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual([name for name, _kw in calls], ["p5-1-st-sw-s100", "p5-1-st-sw-s200"])
        self.assertEqual(result["held_sessions"], 100)
        self.assertEqual(result["stopped"]["sessions"], 200)
        self.assertFalse(result["lower_bound"])

    def test_each_level_runs_its_session_count_and_rate(self):
        # Fails when every level runs the template's sessions, or rate_per_session does not scale the rate.
        records = []
        real = runner.run_measure

        def fake_measure(spec, attempt, recs, root, images_path):
            records.append((spec.label, spec.sessions, spec.rate, spec.sweep["index"]))
            return 0

        def measurement(name, **kw):
            attempt = tr.FakeAttempt(self.tmp / "attempts" / name)
            return kw["measure"](attempt, {})

        runner.run_measure = fake_measure
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                runner.cmd_sweep(self.template(rate=None), "p5-1-st-sw-", [100, 200], 250_000, rate_per_session=0.5,
                                 images=self.images, measurement=measurement, summary_of=lambda label: _summary(1),
                                 out=self.tmp / "s.json")
        finally:
            runner.run_measure = real
        self.assertEqual(records, [("p5-1-st-sw-s100", 100, 50.0, 0), ("p5-1-st-sw-s200", 200, 100.0, 1)])

    def test_level_parameters_are_the_preregistered_sweep(self):
        # Fails when a level hands perfkit its own session count (every level must equal the one prereg cell), or the
        # runner's per-level record loses the level's sessions.
        path, digest = self.write_prereg({"kind": "go-vs-java", "cells": {"sw": {"parameters": {}}}})
        code, calls, result = self.sweep(self.template(label="p5-7-sw-", prereg=str(path), prereg_cell="sw"),
                                         [1, 1, 1])
        self.assertEqual(code, 0, self.stderr)
        params = [kw["parameters"] for _name, kw in calls]
        self.assertEqual(params[0], {"mode": "open", "rate": 50, "warmup_seconds": 5, "steady_seconds": 10,
                                     "sweep_schedule": [100, 200, 400], "sweep_threshold_us": 250_000,
                                     "sweep_metric": "receipt"})
        self.assertTrue(all(p == params[0] for p in params))
        self.assertEqual({kw["planned_digest"] for _n, kw in calls}, {digest})
        self.assertEqual(result["prereg_sha256"], digest)
        level = self.template(sessions=200, sweep={"schedule": [100, 200, 400], "threshold_us": 250_000,
                                                   "metric": "receipt", "rate_per_session": None, "index": 1})
        self.assertEqual(level.parameters()["sessions"], 200)

    def test_schedule_exhausted_is_a_lower_bound(self):
        # Fails when a sweep whose every level held is not reported as a lower bound.
        code, calls, result = self.sweep(self.template(), [1, 2, 3])
        self.assertEqual((code, len(calls), result["held_sessions"], result["lower_bound"]), (0, 3, 400, True))

    def test_refused_sweeps_start_nothing(self):
        # Fails when a bad schedule, both or neither rate, a phase-4 prefix, or a counted prefix without prereg starts
        # a level.
        cases = [
            (self.template(), {"schedule": (200, 100)}),
            (self.template(), {"threshold": 0}),
            (self.template(), {"rate_per_session": 1.0}),
            (self.template(rate=None), {}),
        ]
        for template, kwargs in cases:
            code, calls, result = self.sweep(template, [1, 1, 1], **kwargs)
            self.assertEqual((code, calls, result), (2, [], None), kwargs)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(runner.cmd_sweep(self.template(label="p4-17-sw-"), "p4-17-sw-", [1], 1,
                                              images=self.images, measurement=lambda *a, **k: 0), 2)
            self.assertEqual(runner.cmd_sweep(self.template(label="p5-7-sw-"), "p5-7-sw-", [1], 1,
                                              images=self.images, measurement=lambda *a, **k: 0), 2)

    def test_failed_level_stops_and_refused_level_is_reported(self):
        # Fails when a level whose attempt failed may count as held, or a level the runner refused gives exit 0.
        code, calls, result = self.sweep(self.template(), [1, 1, 1], codes={"p5-1-st-sw-s200": 1})
        self.assertEqual((code, len(calls), result["held_sessions"]), (0, 2, 100))
        self.assertIn("attempt exited 1", result["stopped"]["reasons"])

    def test_cli(self):
        # Fails when the sweep subcommand loses an option or parses the schedule otherwise.
        seen = {}
        real = runner.cmd_sweep

        def fake(template, prefix, schedule, threshold, **kwargs):
            seen.update(kwargs, template=template, prefix=prefix, schedule=schedule, threshold=threshold)
            return 0

        runner.cmd_sweep = fake
        try:
            self.assertEqual(runner.main(["sweep", "--side", "java", "--label-prefix", "p5-1-st-sw-", "--schedule",
                                          "100,200", "--threshold-us", "250000", "--rate-per-session", "0.5",
                                          "--warmup", "5", "--steady", "10", "--images", "i.json",
                                          "--jvm-record", "gateway-a=gc,jfr", "--metric", "ack"]), 0)
        finally:
            runner.cmd_sweep = real
        self.assertEqual((seen["prefix"], seen["schedule"], seen["threshold"], seen["metric"],
                          seen["rate_per_session"]), ("p5-1-st-sw-", [100, 200], 250000, "ack", 0.5))
        self.assertEqual(seen["template"].jvm_records, {"gateway-a": ["gc", "jfr"]})
        self.assertIsNone(seen["template"].rate)


class CliTest(_Base):
    def test_single_run_options(self):
        # Fails when a single-run subcommand loses the P5-1 options or merges repeated ones wrongly.
        seen = []
        real = runner.execute_attempt

        def fake(spec, **kwargs):
            seen.append(spec)
            return 0

        runner.execute_attempt = fake
        try:
            self.assertEqual(runner.main([
                "idle", "--side", "java", "--label", "p5-1-st-i", "--sessions", "0", "--duration", "5",
                "--images", "i.json", "--java-opts", "gateway-a=-XX:+UseZGC", "--java-opts", "gateway-a=-Xss1m",
                "--jvm-record", "gateway-a=gc", "--jvm-record", "gateway-a=jfr", "--dispatcher-mem-limit-mib", "384",
                "--gateway-cpus", "2", "--experiment-parameter", "UseZGC"]), 0)
            self.assertEqual(runner.main(["rest", "--side", "java", "--label", "p5-1-st-r", "--clients", "2",
                                          "--duration", "5", "--images", "i.json", "--variant", "B"]), 0)
        finally:
            runner.execute_attempt = real
        spec = seen[0]
        self.assertEqual(spec.java_opts, {"gateway-a": "-XX:+UseZGC -Xss1m"})
        self.assertEqual(spec.jvm_records, {"gateway-a": ["gc", "jfr"]})
        self.assertEqual((spec.dispatcher_mem_limit_mib, spec.gateway_cpus, spec.experiment_parameters),
                         (384, 2, ["UseZGC"]))
        self.assertEqual(seen[1].variant, "B")
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            runner.main(["open", "--side", "java", "--label", "p5-1-st-o", "--sessions", "1", "--rate", "1",
                         "--warmup", "1", "--steady", "1", "--images", "i.json", "--java-opts", "no-equals"])


if __name__ == "__main__":
    unittest.main()
