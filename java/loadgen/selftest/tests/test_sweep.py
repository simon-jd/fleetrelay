"""Sessions-held sweep: the stop rule over loadgen summary.json documents (no stack)."""

import sys
import unittest
from pathlib import Path

SELFTEST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SELFTEST))
sys.dont_write_bytecode = True

import sweep  # noqa: E402


def summary(p99_us=50_000, count=1000, timeouts=0, rlf=0, errors=None, failure=None, void=False, unit="us"):
    ack_p99 = None if p99_us is None else p99_us + 1000
    return {"void": void, "failure": failure,
            "windows": {"steady": {"receipt": {"count": count, "unit": unit, "p99": p99_us},
                                   "ack": {"count": count, "unit": unit, "p99": ack_p99},
                                   "counts": {"timeouts": timeouts, "receipt_less_failures": rlf,
                                              "errors": errors or {}}}}}


class PlanTest(unittest.TestCase):
    def test_plan_is_checked(self):
        # Fails when a schedule that does not increase strictly, a non-integer threshold or an unknown metric is
        # accepted.
        self.assertEqual(sweep.check_plan((100, 200, 400), 250_000), [100, 200, 400])
        for schedule, threshold, metric in (([], 1, "receipt"), ([100, 100], 1, "receipt"), ([200, 100], 1, "receipt"),
                                            ([0, 10], 1, "receipt"), ([1.5], 1, "receipt"), ([100], 0, "receipt"),
                                            ([100], 2.5, "receipt"), ([100], 1, "lag"), ([True], 1, "receipt")):
            with self.assertRaises(sweep.SweepError):
                sweep.check_plan(schedule, threshold, metric)


class VerdictTest(unittest.TestCase):
    def test_each_reason_stops_a_level(self):
        # Fails when a level over the threshold, with a timeout, an error, a receipt-less failure, a void or failed
        # summary, a non-zero exit, no latencies or no summary is taken as held.
        self.assertEqual(sweep.level_verdict(0, summary(), 250_000)[:2], (True, []))
        self.assertTrue(sweep.level_verdict(0, summary(p99_us=250_000), 250_000)[0])
        cases = [(0, summary(p99_us=250_001)), (0, summary(timeouts=1)), (0, summary(errors={"UNAVAILABLE": 2})),
                 (0, summary(rlf=1)), (0, summary(void=True)), (0, summary(failure="refused start")),
                 (2, summary()), (0, summary(count=0, p99_us=None)), (0, None), (0, summary(unit="ms"))]
        for code, doc in cases:
            holds, reasons, _ = sweep.level_verdict(code, doc, 250_000)
            self.assertFalse(holds, doc)
            self.assertTrue(reasons)
        doc = summary()
        del doc["windows"]["steady"]["counts"]["timeouts"]
        self.assertFalse(sweep.level_verdict(0, doc, 250_000)[0])

    def test_metric_selects_the_window_latency(self):
        # Fails when the ack metric reads the receipt latency.
        self.assertTrue(sweep.level_verdict(0, summary(p99_us=100_000), 100_500, "receipt")[0])
        self.assertFalse(sweep.level_verdict(0, summary(p99_us=100_000), 100_500, "ack")[0])


class SweepTest(unittest.TestCase):
    def run_with(self, results, schedule=(100, 200, 400, 800)):
        calls = []

        def run_level(index, sessions, label):
            calls.append((index, sessions, label))
            return results[sessions]

        return sweep.run_sweep(schedule, 250_000, run_level, "p5-7-st-sweep-"), calls

    def test_stops_at_the_first_level_that_does_not_hold(self):
        # Fails when the sweep runs past the first failing level, drops that level from the record, or reports a
        # held count other than the last level that held.
        results = {100: (0, summary(60_000)), 200: (0, summary(120_000)), 400: (0, summary(400_000)),
                   800: (0, summary(10_000))}
        result, calls = self.run_with(results)
        self.assertEqual([c[1] for c in calls], [100, 200, 400])
        self.assertEqual([c[2] for c in calls], ["p5-7-st-sweep-s100", "p5-7-st-sweep-s200", "p5-7-st-sweep-s400"])
        self.assertEqual(result["held_sessions"], 200)
        self.assertEqual(result["stopped"]["sessions"], 400)
        self.assertEqual([lv["holds"] for lv in result["levels"]], [True, True, False])
        self.assertFalse(result["lower_bound"])
        self.assertIn("above", result["stop_reason"])

    def test_first_level_failing_and_schedule_exhausted(self):
        # Fails when a sweep whose first level fails reports a held count, or a sweep that never fails is not
        # marked as a lower bound.
        result, _ = self.run_with({100: (0, summary(timeouts=3))}, schedule=(100, 200))
        self.assertIsNone(result["held_sessions"])
        self.assertEqual(len(result["levels"]), 1)
        result, calls = self.run_with({100: (0, summary()), 200: (0, summary())}, schedule=(100, 200))
        self.assertEqual(result["held_sessions"], 200)
        self.assertTrue(result["lower_bound"])
        self.assertEqual(result["stop_reason"], "schedule exhausted")
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
