"""p4- labels are reserved like p3- labels, and p3- refusal text stays exact."""
import os
import pathlib
import tempfile
import unittest

import scriptload

labkit = scriptload.load("labkit_p4", os.path.join(scriptload.SCRIPTS, "labkit.py"))


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class P4ReservationTest(TempCase):
    def test_p4_label_refuses_another_ledger(self):
        # Fails when resolve_ledger no longer reserves a p4- label. The p3- text is asserted separately.
        with self.assertRaises(labkit.SetupError) as raised:
            labkit.resolve_ledger("p4-1-x", self.tmp / "l.jsonl", env={})
        self.assertEqual(str(raised.exception),
                         "labels starting with p4- use the default ledger; --ledger is refused")
        with self.assertRaises(labkit.SetupError) as raised:
            labkit.resolve_ledger("p4-1-x", None, env={"FRJ_LAB_LEDGER": str(self.tmp / "l.jsonl")})
        self.assertEqual(str(raised.exception),
                         "labels starting with p4- use the default ledger; FRJ_LAB_LEDGER is refused")
        self.assertEqual(labkit.resolve_ledger("p4-1-x", None, env={}), labkit.default_ledger())

    def test_p3_ledger_messages_stay_exact(self):
        # Fails when the p3- refusal text changes.
        with self.assertRaises(labkit.SetupError) as raised:
            labkit.resolve_ledger("p3-1-x", self.tmp / "l.jsonl", env={})
        self.assertEqual(str(raised.exception),
                         "labels starting with p3- use the default ledger; --ledger is refused")
        with self.assertRaises(labkit.SetupError) as raised:
            labkit.resolve_ledger("p3-1-x", None, env={"FRJ_LAB_LEDGER": "/x/y"})
        self.assertEqual(str(raised.exception),
                         "labels starting with p3- use the default ledger; FRJ_LAB_LEDGER is refused")

    def test_p4_label_already_in_the_ledger_is_refused(self):
        # Fails when ledger_start stops refusing a p4- label the ledger already holds.
        ledger = self.tmp / "l.jsonl"
        labkit.ledger_start(ledger, {"event": "start", "runner": "perf", "label": "p4-1-a", "start": "t"})
        with self.assertRaises(labkit.SetupError):
            labkit.ledger_start(ledger, {"event": "start", "runner": "perf", "label": "p4-1-a", "start": "u"})

    def test_p4_output_outside_build_perf_is_refused(self):
        # Fails when check_out_dir accepts a p4- directory outside build/perf/.
        root = self.tmp
        with self.assertRaises(labkit.SetupError) as raised:
            labkit.check_out_dir(root, "perf", "p4-1-a", self.tmp / "elsewhere")
        self.assertIn("p4-", str(raised.exception))
        self.assertIn("build/perf/", str(raised.exception))
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "lab-run", "p4-1-a", root / "build" / "lab-run" / "p4-1-a")
        with self.assertRaises(labkit.SetupError):
            labkit.check_out_dir(root, "perf", "p4-1-a", root / "build" / "perf")
        labkit.check_out_dir(root, "perf", "p4-1-a", root / "build" / "perf" / "p4-1-a")


if __name__ == "__main__":
    unittest.main()
