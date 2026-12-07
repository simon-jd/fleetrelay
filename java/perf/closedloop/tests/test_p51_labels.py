"""P5-1 scope 1/1b in the closed-loop runner: p5-, p6- and p7- labels start, a counted one only with --prereg
(labkit.manifest_required), calibration and self-test labels without it. Phase-4 labels keep their rules. No Docker.
"""

import unittest

import support
import test_prereg_aa as base

closedloop = base.closedloop


class LaterPhaseLabelTest(base._RulesReset):
    def test_later_phase_labels_start(self):
        # Rule later_phase_labels: a p5-/p6-/p7- label reaches run_side; without the rule it is refused.
        def assertion():
            calls = []
            for label in ('p5-1-st-cl', 'p6-2-cal-aa', 'p7-3-st-x'):
                code, errors = base._cli(self.base(label, '--first', 'go'), base._plain_side(calls))
                self.assertIsNone(code, errors)
            code, errors = base._cli(self.base('p5-9-fo', '--first', 'go', '--prereg', str(self.prereg)),
                                     base._plain_side(calls))
            self.assertIsNone(code, errors)
            self.assertEqual(len(calls), 8)

        support.assert_fails_when_rule_removed(self, closedloop, 'later_phase_labels', assertion)

    def test_counted_later_phase_label_needs_prereg(self):
        for label in ('p5-9-fo', 'p6-1-x', 'p7-2-y', 'p5-x'):
            calls = []
            code, errors = base._cli(self.base(label, '--first', 'go'), base._plain_side(calls))
            self.assertEqual(code, 2, label)
            self.assertIn('needs --prereg', errors)
            self.assertEqual(calls, [])
        closedloop.validate_label('p5-1-st-cl', None)
        closedloop.validate_label('p5-6-cal-aa', None)
        with self.assertRaises(ValueError):
            closedloop.validate_label('p5-6-gc', None)

    def test_phase_4_rules_are_unchanged(self):
        closedloop.validate_label('p4-2-x', None)
        with self.assertRaises(ValueError) as raised:
            closedloop.validate_label('p4-4-gj', None)
        self.assertIn('needs --prereg', str(raised.exception))
        for label in ('p4-3-x', 'p4-5-x', 'p3-1-x', 'x-p5-1-'):
            with self.assertRaises(ValueError) as raised:
                closedloop.validate_label(label, self.prereg)
            self.assertIn('--label must start with p4-2- or p4-4-', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
