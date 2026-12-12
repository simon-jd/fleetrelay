"""cachereads.py on two recorded runs of CacheProbeIT (java/loadgen): reads alone, and reads beside two consoles.

The runs come from a laptop without CPU pinning, so their send lag is above the limit and they also serve as the
control for a late sender. Each other control changes one recorded fact and names the message that must refuse it.
"""
import gzip
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import cachereads  # noqa: E402

DATA = HERE / "data" / "cachereads"


class CacheReads(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_dir(self, name, summary=None, counters=None):
        """A copy of a recorded run, with summary.json and pg-counters.json changed in place by the callbacks."""
        target = Path(self.tmp.name) / f"{name}-{len(list(Path(self.tmp.name).iterdir()))}"
        shutil.copytree(DATA / name, target)
        (target / "gc.log").write_text("[0.100s][info][gc] GC(0) Pause Mark Start 0.010ms\n")
        for file, change in (("summary.json", summary), ("pg-counters.json", counters)):
            if change is not None:
                document = json.loads((target / file).read_text())
                change(document)
                (target / file).write_text(json.dumps(document))
        return target

    def problems(self, *args, **kwargs):
        return "\n".join(cachereads.check_result(self.run_dir(*args, **kwargs)).problems)

    def test_recorded_runs_pass(self):
        for name in ("reads", "observed"):
            with mock.patch.object(cachereads.checker, "LAG_LIMIT_US", 20_000):
                result = cachereads.check_result(self.run_dir(name))
            self.assertEqual((result.problems, result.beyond_instrument), ([], []), name)

    def test_without_a_cache_every_read_is_one_scan(self):
        got = cachereads.figures(DATA / "reads")
        self.assertEqual([got[w]["commands_primary_key_scans"] for w in ("warmup", "steady")], [400, 500])
        self.assertEqual([got[w]["hit_rate"] for w in ("warmup", "steady")], [0.0, 0.0])
        steady = got["steady"]
        self.assertEqual(steady["latency_us"]["count"], 500)
        self.assertLess(steady["latency_us"]["p50"], steady["latency_us"]["p99"])
        # One autocommit statement per read, beside what the services do on their own.
        self.assertAlmostEqual(steady["transactions_per_second"], 100, delta=15)

    def test_misses_are_the_scans(self):
        def cached(samples):
            for sample, scans in zip(samples, (7, 7, 307, 307)):
                sample["counters"]["indexes"]["commands_pkey"] = scans
        run = self.run_dir("reads", counters=cached)
        self.assertEqual(cachereads.check_result(run).problems, [])
        got = cachereads.figures(run)
        self.assertEqual((got["warmup"]["hit_rate"], got["steady"]["hit_rate"]), (0.25, 1.0))

    def test_consoles_leave_the_hit_rate_open(self):
        got = cachereads.figures(DATA / "observed")["steady"]
        self.assertIsNone(got["hit_rate"])
        self.assertGreater(got["commands_primary_key_scans"], 500)
        self.assertEqual(got["observers"]["finished"], {"SUCCEEDED": 10})
        self.assertGreater(got["observers"]["terminal_us"]["p50"], 600_000)

    def test_failed_reads_are_counted_and_leave_the_hit_rate_open(self):
        def failed(summary):
            reads = summary["windows"]["steady"]["reads"]
            reads.update(attempted=500, succeeded=499, errors={"read_http_500": 1})
        self.assertIsNone(cachereads.figures(self.run_dir("reads", summary=failed))["steady"]["hit_rate"])

    def test_a_command_created_beside_the_reads_is_refused(self):
        def created(samples):
            samples[3]["counters"]["tables"]["commands"]["n_tup_ins"] += 1
        self.assertIn("steady: 1 commands were created", self.problems("reads", counters=created))

    def test_a_scan_while_idle_is_refused(self):
        def idle(samples):
            for sample in samples[1:]:
                sample["counters"]["indexes"]["commands_pkey"] += 1
        self.assertIn("idle stretch", self.problems("reads", counters=idle))

    def test_more_scans_than_reads_are_refused(self):
        def extra(samples):
            samples[3]["counters"]["indexes"]["commands_pkey"] += 1
        self.assertIn("steady: 501 primary-key scans for 500 reads", self.problems("reads", counters=extra))

    def test_a_counter_read_too_early_is_refused(self):
        def early(samples):
            samples[3]["at"] = "2026-12-11T07:56:20Z"
        self.assertIn("end: read less than 10 s after the window", self.problems("reads", counters=early))

    def test_missing_records_are_refused(self):
        self.assertIn("pg-counters.json", self.problems("reads", counters=lambda samples: samples.pop()))

        def lost(summary):
            summary["windows"]["steady"]["reads"]["attempted"] -= 1
        self.assertIn("steady: 499 of 500 planned reads", self.problems("reads", summary=lost))
        run = self.run_dir("reads")
        lines = (run / "read.hlog").read_text().splitlines()
        (run / "read.hlog").write_text("\n".join(lines[:-1]) + "\n")
        self.assertIn("read.hlog: steady has 400 samples", "\n".join(cachereads.check_result(run).problems))

    def test_a_late_sender_is_beyond_the_instrument(self):
        result = cachereads.check_result(self.run_dir("reads"))
        self.assertEqual(result.problems, [])
        self.assertIn("steady sender-lag p99.9 is 10015 us", "\n".join(result.beyond_instrument))

    def test_a_failed_run_has_a_problem_and_no_figures(self):
        def failed(summary):
            summary.update(failure="outbox did not drain", measured_window=False)
        self.assertIn("outbox did not drain", self.problems("reads", summary=failed))

    def test_heap_after_gc_is_read_in_the_steady_window(self):
        with gzip.open(HERE / "data" / "jvmrec" / "heap-g1.print.json.gz", "rt") as stream:
            events = json.load(stream)["recording"]["events"]
        times = sorted(e["values"]["startTime"] for e in events if e["type"] == "jdk.GCHeapSummary")

        def window(summary):
            summary["windows"]["steady"].update({"from": times[0], "until": times[len(times) // 2]})
        summary = json.loads((self.run_dir("reads", summary=window) / "summary.json").read_text())
        got = cachereads.heap_after_gc(events, summary)
        self.assertGreater(got["count"], 0)
        self.assertLess(got["count"], len(times) // 2)
        self.assertGreater(got["median"], 0)
        self.assertEqual(cachereads.heap_after_gc([], summary), "not emitted")


if __name__ == "__main__":
    unittest.main()
