"""Tests of readme-check.py's Results rule (P8-4).

Run with `python3 -B -m unittest discover -s docs/java-port/phase8 -p 'test_readme_check.py' -v`.

The fixture tests build a report and a Java section in a temporary directory and call check_results directly. The
real-tree tests run the script on this checkout and compare its marker grammar and phase-4 sources with the phase-4
report's check.
"""

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SCRIPT = HERE / "readme-check.py"
REPORT_CHECK = REPO / "docs/evidence/2026-12-07-phase4-report/check.py"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rc = load("readme_check", SCRIPT)

PHASE4 = rc.RESULTS_BY_PHASE[4]
LATER = [(phase, label) for phase, labels in rc.RESULTS_BY_PHASE.items() if phase != 4 for label in labels]
ROWS = len(PHASE4) + len(LATER)
REPORT = rc.REPORTS[4][0]
REPORT_TEXT = "\n".join([
    "# A phase-4 report",
    "",
    "| figure | Go | Java | verdict |",
    "|---|---|---|---|",
    "| a | 330.04<!--f p4-4 results/a/go ms_s--> | 310.57<!--f p4-4 results/a/java ms_s--> "
    "| <!--t p4-4 results/a/verdict-->within noise<!--/t--> |",
    "",
    "In the summary the same figure is rounded once more: Go 330.0<!--f p4-4 results/a/go ms_s--> ms.",
    "A Java-only figure: 12.5<!--f p4-7 results/s/java raw--> ms.",
    "",
])
GOOD = ("Go 330.04<!--f p4-4 results/a/go ms_s--> ms, Java 310.57<!--f p4-4 results/a/java ms_s--> ms: "
        "<!--t p4-4 results/a/verdict-->within noise<!--/t--> ([report](docs/java-port/phase4/report.md#a-phase-4-report))")


LATER_CELL = "12 ms with the option on, 15 ms with it off ([package](docs/java-port/phase{0}/P{0}-1.md))"


def java_section(cells):
    """A Java section whose Results table holds cells[label], and 'pending (phase N)' for every other label."""
    lines = ["## Java implementation and harness", "", "### Results", "", rc.RESULTS_NOTE, "",
             "| measurement | result |", "|---|---|"]
    for phase, labels in rc.RESULTS_BY_PHASE.items():
        for label in labels:
            lines.append(f"| {label} | {cells.get(label, f'pending (phase {phase})')} |")
    lines.append("")
    return "\n".join(lines)


class ResultsRule(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        (self.repo / REPORT).parent.mkdir(parents=True)
        (self.repo / REPORT).write_text(REPORT_TEXT, encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def results(self, cells, final=False):
        return rc.check_results(self.repo, java_section(cells), final)

    def one_failure(self, cell, fragment, label=PHASE4[0]):
        errors, _ = self.results({label: cell})
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(fragment, errors[0])
        self.assertTrue(errors[0].startswith(f"results: {label!r}"), errors[0])

    def test_phase4_filled_and_the_rest_pending_passes(self):
        errors, counts = self.results({label: GOOD for label in PHASE4})
        self.assertEqual(errors, [])
        self.assertEqual(counts, {"rows": ROWS, "filled": len(PHASE4), "pending": len(LATER)})

    def test_all_pending_passes_in_the_default_mode(self):
        errors, counts = self.results({})
        self.assertEqual(errors, [])
        self.assertEqual(counts, {"rows": ROWS, "filled": 0, "pending": ROWS})

    def test_either_rounding_the_report_prints_is_accepted(self):
        errors, _ = self.results({PHASE4[0]: GOOD.replace("330.04<", "330.0<")})
        self.assertEqual(errors, [])

    def test_value_differing_from_the_report_fails(self):
        self.one_failure(GOOD.replace("310.57<", "310.58<"), "'310.58' under p4-4 results/a/java ms_s, but")

    def test_same_value_under_another_unit_fails(self):
        self.one_failure(GOOD.replace("results/a/java ms_s", "results/a/java ms_us"), "has no marker p4-4 results/a/java ms_us")

    def test_number_without_a_marker_fails(self):
        self.one_failure(GOOD + "; 5 pairs", "a number without a figure marker")

    def test_marker_missing_from_the_report_fails(self):
        self.one_failure(GOOD.replace("results/a/go ms_s", "results/b/go ms_s"), "has no marker p4-4 results/b/go ms_s")

    def test_verdict_differing_from_the_report_fails(self):
        self.one_failure(GOOD.replace("-->within noise<", "-->difference<"), "'difference' under p4-4 results/a/verdict")

    def test_source_the_phase_does_not_list_fails(self):
        self.one_failure(GOOD + "; StoreBound 12.5<!--f p4-7 results/s/java raw--> ms", "marker source p4-7 is not one")

    def test_malformed_marker_fails(self):
        errors, _ = self.results({PHASE4[0]: GOOD.replace("results/a/go ms_s-->", "results/a/go-->")})
        self.assertTrue(any("a figure marker does not parse" in e for e in errors), errors)

    def test_cell_without_any_number_fails(self):
        self.one_failure("<!--t p4-4 results/a/verdict-->within noise<!--/t--> ([report](docs/java-port/phase4/report.md))",
                         "quotes at least one marked number")

    def test_cell_without_a_report_or_evidence_link_fails(self):
        self.one_failure(GOOD.replace("([report](docs/java-port/phase4/report.md#a-phase-4-report))", ""),
                         "links to docs/java-port/phase4/report.md or to a file under docs/evidence/")

    def test_evidence_link_is_enough(self):
        cell = GOOD.replace("docs/java-port/phase4/report.md#a-phase-4-report", "docs/evidence/x/README.md")
        errors, _ = self.results({PHASE4[0]: cell})
        self.assertEqual(errors, [])

    def test_later_cell_needs_a_link_to_its_phase(self):
        for phase, label in LATER:
            errors, _ = self.results({label: LATER_CELL.format(phase)})
            self.assertEqual(errors, [])
        phase, label = LATER[0]
        self.one_failure(LATER_CELL.format(phase + 1), f"links to a file under docs/java-port/phase{phase}/", label=label)

    def test_open_place_counts_as_pending(self):
        phase, label = LATER[0]
        cells = {label: LATER_CELL.format(phase).replace("12 ms", "__P5-9 CDS saving__ ms")}
        errors, counts = self.results(cells)
        self.assertEqual(errors, [])
        self.assertEqual(counts["pending"], ROWS)
        errors, _ = self.results(cells, final=True)
        self.assertIn(f"results: {label!r} has open places: __P5-9 CDS saving__", errors)

    def test_pending_of_another_phase_fails(self):
        self.one_failure("pending (phase 5)", "requires exactly one value, 'pending (phase 4)'")

    def test_missing_report_file_fails(self):
        (self.repo / REPORT).unlink()
        self.one_failure(GOOD, "is missing or not a file in the working tree")

    def test_final_fails_on_every_pending_cell(self):
        errors, counts = self.results({label: GOOD for label in PHASE4}, final=True)
        self.assertEqual(counts["pending"], len(LATER))
        self.assertEqual(errors, [f"results: {label!r} is pending (phase {phase}); --final requires every cell filled"
                                  for phase, label in LATER])

    def test_final_passes_when_every_cell_is_filled(self):
        cells = {label: GOOD for label in PHASE4}
        cells.update({label: LATER_CELL.format(phase) for phase, label in LATER})
        errors, counts = self.results(cells, final=True)
        self.assertEqual(errors, [])
        self.assertEqual(counts["filled"], ROWS)


class RealTree(unittest.TestCase):
    def test_default_mode_passes_on_this_checkout(self):
        proc = subprocess.run([sys.executable, "-B", str(SCRIPT), "--base", "HEAD"], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn(f"{ROWS} results rows", proc.stdout)

    def test_marker_grammar_and_sources_match_the_report_check(self):
        check = load("phase4_report_check", REPORT_CHECK)
        for name in ("F_MARK", "T_MARK", "ANY_MARK"):
            self.assertEqual(getattr(rc, name).pattern, getattr(check, name).pattern, name)
        self.assertEqual(rc.REPORTS[4][0], check.REPORT)
        gj = {source for source, (_, cls) in check.SOURCES.items() if cls == "GJ"}
        self.assertEqual(set(rc.REPORTS[4][1]), gj)


if __name__ == "__main__":
    unittest.main()
