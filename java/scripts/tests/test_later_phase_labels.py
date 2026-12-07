"""p5-, p6- and p7- labels are reserved like p4- labels (default ledger, unique, output under build/perf/ for any
runner), and manifest_required is the one rule for which of them need a quiet window's manifest. Phase-3 and
phase-4 behaviour is unchanged."""
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

import scriptload

labkit = scriptload.load("labkit_later", os.path.join(scriptload.SCRIPTS, "labkit.py"))


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class LaterPhaseReservationTest(TempCase):
    def test_later_phase_labels_refuse_another_ledger(self):
        # Fails when a p5-, p6- or p7- label may use --ledger or FRJ_LAB_LEDGER.
        for prefix in ("p5-", "p6-", "p7-"):
            label = prefix + "1-st-x"
            with self.assertRaises(labkit.SetupError) as raised:
                labkit.resolve_ledger(label, self.tmp / "l.jsonl", env={})
            self.assertEqual(str(raised.exception),
                             f"labels starting with {prefix} use the default ledger; --ledger is refused")
            with self.assertRaises(labkit.SetupError) as raised:
                labkit.resolve_ledger(label, None, env={"FRJ_LAB_LEDGER": str(self.tmp / "l.jsonl")})
            self.assertEqual(str(raised.exception),
                             f"labels starting with {prefix} use the default ledger; FRJ_LAB_LEDGER is refused")
            self.assertEqual(labkit.resolve_ledger(label, None, env={}), labkit.default_ledger())
        self.assertEqual(labkit.resolve_ledger("p8-1-x", self.tmp / "l.jsonl", env={}), self.tmp / "l.jsonl")
        self.assertEqual(labkit.resolve_ledger("unit-p5-1", self.tmp / "l.jsonl", env={}), self.tmp / "l.jsonl")

    def test_later_phase_label_already_in_the_ledger_is_refused(self):
        # Fails when ledger_start accepts a p5-/p6-/p7- label the ledger already holds.
        ledger = self.tmp / "l.jsonl"
        for label in ("p5-1-st-a", "p6-2-a", "p7-3-cal-a"):
            labkit.ledger_start(ledger, {"event": "start", "runner": "perf", "label": label, "start": "t"})
            with self.assertRaises(labkit.SetupError):
                labkit.ledger_start(ledger, {"event": "start", "runner": "lab-run", "label": label, "start": "u"})

    def test_later_phase_output_lives_under_build_perf_for_any_runner(self):
        # Fails when a p5-/p6-/p7- output may leave build/perf/, or a phase-5 lab-run is sent to build/lab-run/.
        root = self.tmp
        for runner in ("perf", "lab-run", "lab-failover"):
            out = labkit.default_out(root, runner, "p5-1-st-lab")
            self.assertEqual(out, root / "build" / "perf" / "p5-1-st-lab")
            labkit.check_out_dir(root, runner, "p5-1-st-lab", out)
            with self.assertRaises(labkit.SetupError) as raised:
                labkit.check_out_dir(root, runner, "p6-1-x", root / "build" / runner / "p6-1-x"
                                     if runner != "perf" else self.tmp / "elsewhere")
            self.assertIn("p6- label keeps its output under build/perf/", str(raised.exception))
            with self.assertRaises(labkit.SetupError):
                labkit.check_out_dir(root, runner, "p7-1-x", root / "build" / "perf")

    def test_phase_3_and_4_rules_are_unchanged(self):
        # Fails when the p3-/p4- output rules or default directories change (I1).
        root = self.tmp
        self.assertEqual(labkit.default_out(root, "lab-run", "p3-1-a"), root / "build" / "lab-run" / "p3-1-a")
        self.assertEqual(labkit.default_out(root, "perf", "p4-1-a"), root / "build" / "perf" / "p4-1-a")
        self.assertEqual(labkit.default_out(root, "lab-run", "unit-a"), root / "build" / "lab-run" / "unit-a")
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "lab-run", "p4-1-a", root / "build" / "lab-run" / "p4-1-a")
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "lab-run", "p4-1-a", root / "build" / "perf" / "p4-1-a")
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "lab-run", "p3-1-a", root / "build" / "perf" / "p3-1-a")
        labkit.check_out_dir(root, "lab-run", "p3-1-a", root / "build" / "lab-run" / "p3-1-a")
        labkit.check_out_dir(root, "perf", "p4-1-a", root / "build" / "perf" / "p4-1-a")
        self.assertFalse(labkit.manifest_required("p4-4-x"))
        self.assertFalse(labkit.manifest_required("p3-1-x"))


class ManifestRuleTest(unittest.TestCase):
    def test_counted_labels_of_phases_5_to_7_require_the_manifest(self):
        # Fails when a counted p5-, p6- or p7- label could run without the window's manifest.
        for label in ("p5-6-gc-k0", "p6-3-pair-0", "p7-2-run", "p5-1-selftest-a", "p5-6-calib-a", "p6-1-cal",
                      "p7-0-st-a", "p5-x-st-a", "p5-", "p6-1-STa"):
            self.assertTrue(labkit.manifest_required(label), label)

    def test_calibration_and_self_test_labels_do_not(self):
        # Fails when the fixed infixes (-cal-, -st- right after the package number) stop exempting a label.
        for label in ("p5-6-cal-gc-0", "p6-12-cal-a", "p7-3-st-lab", "p5-1-st-jfr-g1", "p5-2-st-x"):
            self.assertFalse(labkit.manifest_required(label), label)

    def test_self_test_infix_does_not_exempt_a_phase_5_measuring_package(self):
        # Review R1-6: fails when P5-6..P5-11 (exclusive measuring packages) could skip the manifest with -st-.
        for n in range(6, 12):
            self.assertTrue(labkit.manifest_required(f"p5-{n}-st-gc-p0-a"), n)
            self.assertFalse(labkit.manifest_required(f"p5-{n}-cal-aa-p0-a"), n)
        for label in ("p5-1-st-a", "p5-5-st-a", "p5-12-st-a", "p5-13-st-a", "p6-6-st-a", "p7-9-st-a"):
            self.assertFalse(labkit.manifest_required(label), label)

    def test_other_labels_are_outside_the_rule(self):
        # Fails when a label of another phase or an unreserved label is caught by the phase-5..7 rule.
        for label in ("p4-5-cell", "p4-7-a", "p3-1-x", "p8-1-x", "unit-p5-6-x", "p50-1-x"):
            self.assertFalse(labkit.manifest_required(label), label)


class EvidenceCompleteLedgerTest(TempCase):
    def test_evidence_complete_refuses_another_ledger_for_later_prefixes(self):
        # Fails when evidence-complete reads a private ledger for a p5-, p6- or p7- prefix (exit 2).
        script = os.path.join(scriptload.SCRIPTS, "evidence-complete")
        for prefix in ("p5-1-", "p6-1-", "p7-1-"):
            proc = subprocess.run([sys.executable, "-B", script, prefix, str(self.tmp), "--ledger",
                                   str(self.tmp / "l")], capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 2, proc.stderr)
            self.assertIn("use the default ledger", proc.stderr)


if __name__ == "__main__":
    unittest.main()
