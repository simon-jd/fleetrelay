"""Negative controls: each test mutates the committed synthetic fixture in one place.

The wide fixture is checked as committed. It is not mutated.
"""

import calendar
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import checker

FIXTURE = Path(__file__).resolve().parent / "testdata" / "synthetic"
WIDE = Path(__file__).resolve().parent / "testdata" / "wide"
LAGWARM = Path(__file__).resolve().parent / "testdata" / "lagwarm"

PERCENTILE_KEYS = ("count", "p50", "p90", "p99", "p99.9", "max")


def _summary(run):
    return json.loads((run / "summary.json").read_text(encoding="utf-8"))


def _write_summary(run, summary):
    (run / "summary.json").write_text(json.dumps(summary), encoding="utf-8")


def _assert_figures(test, run):
    summary = _summary(run)
    warmup = int(summary["parameters"]["warmup_seconds"])
    series = {
        "receipt.hlog": ("windows", ("receipt",)),
        "ack.hlog": ("windows", ("ack",)),
        "lag.hlog": ("sender_lag", ()),
    }
    for name, (group, leaf) in series.items():
        intervals = checker.read_hlog(run / name)
        for window, steady in (("warmup", False), ("steady", True)):
            got = checker.figures(checker.merge_window(intervals, warmup, steady))
            node = summary[group][window]
            for key in leaf:
                node = node[key]
            for key in PERCENTILE_KEYS:
                expected = node[key]
                if expected is not None:
                    expected = int(expected)
                test.assertEqual(got[key], expected, f"{name} {window} {key}")


def _clock_item(phase, start, end, created, minus_start, minus_end):
    return {
        "phase": phase,
        "submit_start": start,
        "submit_end": end,
        "created_at": created,
        "created_minus_start_ns": minus_start,
        "end_minus_created_ns": minus_end,
        "ok": True,
        "detail": None,
    }


def _nine_digit_summary():
    """The pair from a real run, with created_at written out to 9 fractional digits."""
    return {"clock_checks": [
        _clock_item(
            "start",
            "2026-12-03T13:46:29.462719383Z",
            "2026-12-03T13:46:29.489849536Z",
            "2026-12-03T13:46:29.468911000Z",
            6191617,
            20938536,
        ),
        _clock_item(
            "end",
            "2026-12-03T13:46:32.341797879Z",
            "2026-12-03T13:46:32.349432133Z",
            "2026-12-03T13:46:32.343829000Z",
            2031121,
            5603133,
        ),
    ]}


def _datetime_instant_ns(text):
    """The previous parser: datetime keeps microseconds, so the last three digits are dropped."""
    raw = text[:-1] + "+00:00" if text.endswith("Z") else text
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    whole = calendar.timegm(parsed.utctimetuple())
    return whole * 1_000_000_000 + parsed.microsecond * 1_000


class CheckerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Path(self.tmp.name) / "synthetic"
        shutil.copytree(FIXTURE, self.run)

    def tearDown(self):
        self.tmp.cleanup()

    def test_fixture_reproduces_every_summary_figure(self):
        result = checker.check_result(FIXTURE)
        self.assertEqual(result.problems, [])
        self.assertEqual(result.beyond_instrument, [])
        self.assertEqual(checker.check_run(FIXTURE), [])
        summary = _summary(self.run)
        warmup = int(summary["parameters"]["warmup_seconds"])
        series = {
            "receipt.hlog": ("windows", ("receipt",)),
            "ack.hlog": ("windows", ("ack",)),
            "lag.hlog": ("sender_lag", ()),
        }
        for name, (group, leaf) in series.items():
            intervals = checker.read_hlog(FIXTURE / name)
            for window, steady in (("warmup", False), ("steady", True)):
                got = checker.figures(checker.merge_window(intervals, warmup, steady))
                node = summary[group][window]
                for key in leaf:
                    node = node[key]
                for key in PERCENTILE_KEYS:
                    expected = node[key]
                    if expected is not None:
                        expected = int(expected)
                    self.assertEqual(got[key], expected, f"{name} {window} {key}")

    def test_percentile_off_by_one(self):
        summary = _summary(self.run)
        summary["windows"]["warmup"]["receipt"]["p50"] += 1
        _write_summary(self.run, summary)
        problems = checker.check_window_figures(self.run, summary)
        self.assertEqual(problems, [
            "receipt.hlog: warmup receipt p50 is "
            f"{summary['windows']['warmup']['receipt']['p50'] - 1}, summary.json has "
            f"{summary['windows']['warmup']['receipt']['p50']}"
        ])

    def test_missing_interval(self):
        path = self.run / "receipt.hlog"
        kept = [line for line in path.read_text(encoding="utf-8").splitlines(keepends=True)
                if not line.startswith("2.000,")]
        self.assertNotEqual(len(kept), len(path.read_text(encoding="utf-8").splitlines()))
        path.write_text("".join(kept), encoding="utf-8")
        problems = checker.check_interval_coverage(self.run)
        self.assertEqual(problems, ["receipt.hlog: intervals are not contiguous from 0 through 3"])

    def test_one_timeout_fewer(self):
        summary = _summary(self.run)
        summary["counts"]["timeouts"] -= 1
        _write_summary(self.run, summary)
        problems = checker.check_counts(summary)
        self.assertEqual(problems, [
            "summary.json: submitted 6 != received 5 + timeouts 0 + receipt_less_failures 0",
            "summary.json: counts.timeouts 0 != warm-up + steady 1",
        ])

    def test_window_counts_must_add_up_to_the_totals(self):
        summary = _summary(self.run)
        self.assertEqual(checker.check_window_counts(summary), [])
        moved = json.loads(json.dumps(summary))
        moved["windows"]["steady"]["counts"]["timeouts"] -= 1
        moved["windows"]["warmup"]["counts"]["timeouts"] += 1
        self.assertEqual(checker.check_window_counts(moved), [
            "summary.json: warmup submitted 4 != received 4 + timeouts 1 + receipt_less_failures 0",
            "summary.json: steady submitted 2 != received 1 + timeouts 0 + receipt_less_failures 0",
        ])
        dropped = json.loads(json.dumps(summary))
        dropped["windows"]["warmup"]["counts"]["errors"] = {}
        self.assertEqual(checker.check_window_counts(dropped), [
            "summary.json: errors.http_500 1 != warm-up 0 + steady 0",
        ])
        missing = json.loads(json.dumps(summary))
        del missing["windows"]["steady"]["counts"]
        self.assertEqual(checker.check_window_counts(missing), [
            "summary.json: windows.warmup.counts and windows.steady.counts are required",
        ])

    def test_grpc_details_must_add_up_to_the_grpc_errors(self):
        summary = _summary(self.run)
        self.assertEqual(checker.check_grpc_details(summary), [])
        summary["setup"] = {"grpc_errors": {"grpc_UNAVAILABLE": 3}}
        summary["counts"]["errors"]["grpc_CANCELLED"] = 1
        summary["windows"]["steady"]["counts"]["errors"]["grpc_CANCELLED"] = 1
        summary["grpc_status_details"] = {
            "setup": {"UNAVAILABLE: io exception": 2, "UNAVAILABLE: Connection refused": 1},
            "measured": {"CANCELLED": 1},
        }
        self.assertEqual(checker.check_counts(summary), [])
        summary["grpc_status_details"]["setup"]["UNAVAILABLE: io exception"] = 1
        self.assertEqual(checker.check_grpc_details(summary), [
            "summary.json: grpc_status_details.setup adds up to 2, its gRPC errors to 3",
        ])

    def test_grpc_details_and_setup_statuses_are_required(self):
        summary = _summary(self.run)
        del summary["grpc_status_details"]
        self.assertEqual(checker.check_grpc_details(summary), ["summary.json: grpc_status_details is missing"])
        summary = _summary(self.run)
        del summary["setup"]["grpc_errors"]
        self.assertEqual(checker.check_grpc_details(summary), [
            "summary.json: grpc_status_details.setup or its error counts are missing",
        ])

    def test_a_run_that_ended_before_its_measured_window_is_a_problem(self):
        summary = _summary(self.run)
        self.assertTrue(checker.measured_window_reached(summary))
        summary["measured_window"] = False
        _write_summary(self.run, summary)
        self.assertFalse(checker.measured_window_reached(summary))
        self.assertEqual(checker.check_result(self.run).problems,
                         ["summary.json: the run ended before its measured window"])
        del summary["measured_window"]
        _write_summary(self.run, summary)
        self.assertFalse(checker.measured_window_reached(summary))
        self.assertEqual(checker.check_result(self.run).problems, ["summary.json: measured_window is missing"])

    def test_the_window_state_comes_from_the_summary_or_else_the_observation_logs(self):
        summary = _summary(self.run)
        self.assertEqual(checker.measured_window_state(self.run)[0], "reached")
        summary["measured_window"] = False
        _write_summary(self.run, summary)
        self.assertEqual(checker.measured_window_state(self.run)[0], "not_reached")
        del summary["measured_window"]
        _write_summary(self.run, summary)
        self.assertEqual(checker.measured_window_state(self.run),
                         ("unknown", "summary.json has no measured_window, so whether the run reached its measured "
                                     "window is unknown"))
        (self.run / "summary.json").unlink()
        self.assertEqual(checker.measured_window_state(self.run),
                         ("unknown", "summary.json is missing, so whether the run reached its measured window is "
                                     "unknown"))
        # A loadgen killed inside its window: the intended-time logs come from seal(), the observation logs do not.
        (self.run / "lag.obs.hlog").write_bytes((self.run / "lag.hlog").read_bytes())
        self.assertEqual(checker.measured_window_state(self.run),
                         ("reached_unsealed", "summary.json is missing although lag.obs.hlog shows the run reached t0"))
        (self.run / "summary.json").write_text("{", encoding="utf-8")
        self.assertEqual(checker.measured_window_state(self.run)[0], "reached_unsealed")
        summary["measured_window"] = False
        _write_summary(self.run, summary)
        self.assertEqual(checker.measured_window_state(self.run)[0], "not_reached")

    def test_the_instrument_verdict_follows_the_window_state(self):
        self.assertEqual(checker.instrument_verdict("reached", False), "within")
        self.assertEqual(checker.instrument_verdict("reached", True), "beyond")
        self.assertEqual(checker.instrument_verdict("reached_unsealed", False), "beyond")
        self.assertEqual(checker.instrument_verdict("not_reached", True), "not_reached")
        self.assertEqual(checker.instrument_verdict("unknown", True), "unknown")
        self.assertEqual(checker.instrument_verdict("unknown", False), "unknown")

    def test_warmup_sender_lag_at_6ms_is_beyond_the_instrument(self):
        result = checker.check_result(LAGWARM)
        self.assertEqual(result.problems, [])
        self.assertEqual(
            result.beyond_instrument,
            ["lag.hlog: warm-up sender-lag p99.9 is 6003 us, which is not below 5 ms"],
        )
        self.assertEqual(checker.check_result(FIXTURE).beyond_instrument, [])

    def test_clock_bracket_two_milliseconds_off(self):
        summary = _summary(self.run)
        end = next(item for item in summary["clock_checks"] if item["phase"] == "end")
        end["created_at"] = "2026-01-01T00:00:05.005Z"
        _write_summary(self.run, summary)
        problems = checker.check_clocks(summary)
        self.assertEqual(len(problems), 1)
        self.assertIn("clock check end", problems[0])
        self.assertIn("the run is void", problems[0])
        self.assertIn("1 ms bracket", problems[0])

    def test_gc_pause_of_51ms(self):
        text = (self.run / "gc.log").read_text(encoding="utf-8").replace("12.345ms", "51ms")
        (self.run / "gc.log").write_text(text, encoding="utf-8")
        problems = checker.check_gc(self.run, _summary(self.run))
        self.assertEqual(problems, ["gc.log: GC pause 51.0ms is above 50 ms"])
        result = checker.check_result(self.run)
        self.assertEqual(result.problems, [])
        self.assertEqual(result.beyond_instrument, problems)

    def test_cpu_sample_at_71_percent(self):
        lines = (self.run / "cpu.csv").read_text(encoding="utf-8").splitlines()
        # Last steady interval: left cpu is the previous row. 0.71 of 4 processors over 1e9 ns is 2840000000.
        previous = int(lines[-2].split(",")[1])
        stamp = lines[-1].split(",")[0]
        lines[-1] = f"{stamp},{previous + 2_840_000_000}"
        (self.run / "cpu.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        malformed, beyond = checker.check_cpu(self.run, _summary(self.run))
        self.assertEqual(malformed, [])
        self.assertEqual(len(beyond), 1)
        self.assertIn("not below 70%", beyond[0])
        result = checker.check_result(self.run)
        self.assertEqual(result.problems, [])
        self.assertEqual(result.beyond_instrument, beyond)

    def test_cpu_interval_after_the_sessions_close_is_not_steady(self):
        lines = (self.run / "cpu.csv").read_text(encoding="utf-8").splitlines()
        previous = int(lines[-2].split(",")[1])
        stamp = int(lines[-1].split(",")[0])
        lines[-1] = f"{stamp},{previous + 2_840_000_000}"
        (self.run / "cpu.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        summary = _summary(self.run)
        summary["process_cpu"]["steady_until_ns"] = stamp - 1
        self.assertEqual(checker.check_cpu(self.run, summary), ([], []))
        summary["process_cpu"]["steady_until_ns"] = stamp
        malformed, beyond = checker.check_cpu(self.run, summary)
        self.assertEqual(malformed, [])
        self.assertEqual(len(beyond), 1)
        self.assertIn("not below 70%", beyond[0])

    def test_zgc_lines(self):
        log = self.run / "gc.log"
        log.write_text(
            "[0.667s][info][gc,phases   ] GC(0) Y: Pause Mark Start 0.010ms\n"
            "[0.673s][info][gc,phases   ] GC(0) Y: Pause Mark Start (Major) 0.021ms\n"
            "[0.900s][info][gc          ] Allocation Stall (main) 50.000ms\n",
            encoding="utf-8",
        )
        self.assertEqual(checker.check_gc(self.run, _summary(self.run)), [])
        with log.open("a", encoding="utf-8") as handle:
            handle.write("[1.200s][info][gc          ] Allocation Stall (loadgen-submit-7) 51.250ms\n")
            handle.write("[1.300s][info][gc,phases   ] GC(1) O: Pause Relocate Start 50.5ms\n")
        self.assertEqual(
            checker.check_gc(self.run, _summary(self.run)),
            ["gc.log: allocation stall 51.25ms is above 50 ms", "gc.log: GC pause 50.5ms is above 50 ms"],
        )

    def test_lag_p999_at_5ms(self):
        shutil.copy(LAGWARM / "lag.hlog", self.run / "lag.hlog")
        summary = _summary(self.run)
        summary["parameters"]["warmup_seconds"] = 0
        _write_summary(self.run, summary)
        problems = checker.check_sender_lag(self.run, summary)
        self.assertEqual(len(problems), 1)
        self.assertIn("not below 5 ms", problems[0])
        self.assertIn("lag.hlog", problems[0])
        value = int(problems[0].split("is ")[1].split(" us")[0])
        self.assertGreaterEqual(value, 5000)

    def test_void_flag_is_not_a_pass(self):
        summary = _summary(self.run)
        summary["void"] = True
        _write_summary(self.run, summary)
        self.assertEqual(checker.check_void(summary), ["summary.json: void: true"])
        result = checker.check_result(self.run)
        self.assertEqual(result.problems, ["summary.json: void: true"])
        self.assertEqual(result.beyond_instrument, [])
        self.assertNotEqual(checker.check_run(self.run), [])

    def test_open_file_limit_below_the_floor(self):
        summary = _summary(self.run)
        summary["start_checks"]["open_file_limit"] = 1027
        _write_summary(self.run, summary)
        self.assertEqual(
            checker.check_start(summary),
            ["summary.json: open_file_limit 1027 < 2*sessions+1024 (1028)"],
        )

    def test_missing_gc_log(self):
        (self.run / "gc.log").unlink()
        problems = checker.check_gc(self.run, _summary(self.run))
        self.assertEqual(problems, ["gc.log: missing"])
        result = checker.check_result(self.run)
        self.assertEqual(result.problems, [])
        self.assertEqual(result.beyond_instrument, ["gc.log: missing"])

    def test_gc_pause_of_50ms_is_inside_the_limit(self):
        text = (self.run / "gc.log").read_text(encoding="utf-8").replace("12.345ms", "50ms")
        (self.run / "gc.log").write_text(text, encoding="utf-8")
        self.assertEqual(checker.check_gc(self.run, _summary(self.run)), [])

    def test_connection_counts_match_sessions_in_the_steady_window(self):
        self.assertEqual(checker.check_connection_counts([(1.0, 2), (2.0, 2)], 2), [])
        self.assertEqual(
            checker.check_connection_counts([(1.0, 2), (2.0, 1)], 2),
            ["connection counts: t=2.0 count=1 != sessions 2"],
        )
        self.assertEqual(
            checker.check_connection_counts([], 2),
            ["connection counts: no steady-window samples"],
        )

    def test_main_exits_on_a_problem_and_prints_both_verdicts(self):
        self.assertEqual(checker.main(["checker.py", str(FIXTURE)]), 0)
        summary = _summary(self.run)
        summary["void"] = True
        _write_summary(self.run, summary)
        text = (self.run / "gc.log").read_text(encoding="utf-8").replace("12.345ms", "51ms")
        (self.run / "gc.log").write_text(text, encoding="utf-8")
        from io import StringIO
        import contextlib
        buffer = StringIO()
        with contextlib.redirect_stdout(buffer):
            code = checker.main(["checker.py", str(self.run)])
        self.assertEqual(code, 1)
        printed = buffer.getvalue()
        self.assertIn("summary.json: void: true", printed)
        self.assertIn("beyond the instrument: gc.log: GC pause 51.0ms is above 50 ms", printed)

    def test_nine_digit_instant_reproduces_recorded_nanoseconds(self):
        start = "2026-12-03T13:46:29.462719383Z"
        created = "2026-12-03T13:46:29.468911000Z"
        self.assertEqual(checker.parse_instant_ns(created) - checker.parse_instant_ns(start), 6_191_617)
        self.assertEqual(
            checker.parse_instant_ns("2026-12-03T13:46:29.468911Z"),
            checker.parse_instant_ns(created),
        )
        self.assertEqual(checker.check_clocks(_nine_digit_summary()), [])

    def test_datetime_parser_fails_the_nine_digit_instant(self):
        original = checker.parse_instant_ns
        checker.parse_instant_ns = _datetime_instant_ns
        try:
            with self.assertRaises(AssertionError):
                self.test_nine_digit_instant_reproduces_recorded_nanoseconds()
            problems = checker.check_clocks(_nine_digit_summary())
        finally:
            checker.parse_instant_ns = original
        self.assertEqual(len(problems), 2)
        start = next(problem for problem in problems if "clock check start" in problem)
        self.assertIn("recorded value differs from the instants", start)
        self.assertIn("6192000", start)
        self.assertIn("6191617", start)
        self.assertNotIn("created_at outside", start)

    def test_fractional_digits_and_numeric_offset_share_one_nanosecond_value(self):
        z_forms = (
            "2026-06-15T12:34:56.4Z",
            "2026-06-15T12:34:56.400Z",
            "2026-06-15T12:34:56.400000Z",
            "2026-06-15T12:34:56.400000000Z",
        )
        offset_forms = (
            "2026-06-15T12:34:56.4+00:00",
            "2026-06-15T12:34:56.400+00:00",
            "2026-06-15T12:34:56.400000+00:00",
            "2026-06-15T12:34:56.400000000+00:00",
        )
        expected = checker.parse_instant_ns(z_forms[0])
        for text in z_forms[1:] + offset_forms:
            self.assertEqual(checker.parse_instant_ns(text), expected, text)
        self.assertEqual(
            checker.parse_instant_ns("2026-06-15T13:34:56.4+01:00"),
            expected,
        )
        self.assertEqual(
            checker.parse_instant_ns("2026-06-15T11:34:56.4-01:00"),
            expected,
        )
        full = checker.parse_instant_ns("2026-12-03T13:46:29.462719383Z")
        truncated = checker.parse_instant_ns("2026-12-03T13:46:29.462719Z")
        self.assertEqual(full - truncated, 383)

    def test_one_millisecond_before_start_is_inside_and_one_nanosecond_more_is_outside(self):
        end = _clock_item(
            "end",
            "2026-01-01T00:00:09.000000000Z",
            "2026-01-01T00:00:09.002000000Z",
            "2026-01-01T00:00:09.001000000Z",
            1_000_000,
            1_000_000,
        )
        inside = _clock_item(
            "start",
            "2026-01-01T00:00:02.000000000Z",
            "2026-01-01T00:00:02.005000000Z",
            "2026-01-01T00:00:01.999000000Z",
            -1_000_000,
            6_000_000,
        )
        self.assertEqual(checker.check_clocks({"clock_checks": [inside, end]}), [])
        outside = _clock_item(
            "start",
            "2026-01-01T00:00:02.000000000Z",
            "2026-01-01T00:00:02.005000000Z",
            "2026-01-01T00:00:01.998999999Z",
            -1_000_001,
            6_000_001,
        )
        problems = checker.check_clocks({"clock_checks": [outside, end]})
        self.assertEqual(len(problems), 1)
        self.assertIn("clock check start", problems[0])
        self.assertIn(
            "created_at outside [submit_start \u2212 1 ms, submit_end + 1 ms]",
            problems[0],
        )
        self.assertIn("1 ms bracket", problems[0])
        self.assertIn("the run is void", problems[0])
        self.assertNotIn("recorded value differs from the instants", problems[0])

    def test_recorded_value_off_by_one_nanosecond(self):
        end = _clock_item(
            "end",
            "2026-01-01T00:00:09.000000000Z",
            "2026-01-01T00:00:09.002000000Z",
            "2026-01-01T00:00:09.001000000Z",
            1_000_000,
            1_000_000,
        )
        off = _clock_item(
            "start",
            "2026-01-01T00:00:02.000000000Z",
            "2026-01-01T00:00:02.005000000Z",
            "2026-01-01T00:00:01.999000000Z",
            -999_999,
            6_000_000,
        )
        problems = checker.check_clocks({"clock_checks": [off, end]})
        self.assertEqual(len(problems), 1)
        self.assertIn("recorded value differs from the instants", problems[0])
        self.assertIn("-1000000 != -999999", problems[0])
        self.assertNotIn("created_at outside", problems[0])
        self.assertIn("the run is void", problems[0])

    def test_ephemeral_width_not_wider_than_sessions(self):
        summary = _summary(self.run)
        sessions = summary["start_checks"]["sessions"]
        summary["start_checks"]["ephemeral_width"] = sessions
        _write_summary(self.run, summary)
        self.assertEqual(
            checker.check_start(summary),
            [f"summary.json: ephemeral_width {sessions} is not wider than sessions {sessions}"],
        )

    def test_check_run_is_not_empty_for_a_beyond_the_instrument_run(self):
        text = (self.run / "gc.log").read_text(encoding="utf-8").replace("12.345ms", "51ms")
        (self.run / "gc.log").write_text(text, encoding="utf-8")
        result = checker.check_result(self.run)
        self.assertEqual(result.problems, [])
        self.assertNotEqual(result.beyond_instrument, [])
        lines = checker.check_run(self.run)
        self.assertNotEqual(lines, [])
        self.assertEqual(
            lines,
            ["beyond the instrument: gc.log: GC pause 51.0ms is above 50 ms"],
        )

    def test_wide_fixture_reproduces_every_summary_figure(self):
        result = checker.check_result(WIDE)
        self.assertEqual(result.problems, [])
        self.assertEqual(result.beyond_instrument, [])
        self.assertEqual(checker.check_run(WIDE), [])
        _assert_figures(self, WIDE)
        summary = _summary(WIDE)
        self.assertGreaterEqual(len(checker.read_hlog(WIDE / "receipt.hlog")), 6)
        self.assertEqual(int(summary["parameters"]["warmup_seconds"]), 2)
        for series in ("receipt", "ack"):
            warmup = summary["windows"]["warmup"][series]
            steady = summary["windows"]["steady"][series]
            self.assertGreaterEqual(int(warmup["count"]) + int(steady["count"]), 2000)
            self.assertGreater(int(steady["p99"]), 1_000_000)
            self.assertGreater(int(steady["p99.9"]), int(steady["p99"]))
        lag = int(summary["sender_lag"]["warmup"]["count"]) + int(summary["sender_lag"]["steady"]["count"])
        self.assertGreaterEqual(lag, 2000)
        self.assertLess(int(summary["sender_lag"]["steady"]["p99.9"]), 5000)
        for item in summary["clock_checks"]:
            for key in ("submit_start", "submit_end", "created_at"):
                self.assertRegex(item[key], r"\.\d{9}Z$")
        self.assertTrue((WIDE / "cpu.csv").is_file())
        self.assertTrue((WIDE / "gc.log").is_file())

    def test_connection_file_passes_for_the_steady_window(self):
        _write_conn(self.run, _steady_rows())
        summary = _summary(self.run)
        self.assertEqual(checker.check_connection_file(self.run, summary), [])
        result = checker.check_result(self.run)
        self.assertEqual(result.problems, [])

    def test_connection_sum_one_short(self):
        rows = _steady_rows()
        rows[-1] = (5_000_000_000, "10.0.0.2", 0)
        _write_conn(self.run, rows)
        problems = checker.check_connection_file(self.run, _summary(self.run))
        self.assertIn("conn.csv: second 5 sum 1 != sessions 2", problems)
        self.assertTrue(any("sum 1 != sessions 2" in problem for problem in checker.check_result(self.run).problems))

    def test_connection_gateway_missing_for_one_second(self):
        rows = [
            (4_000_000_000, "10.0.0.1", 1),
            (4_000_000_000, "10.0.0.2", 1),
            (5_000_000_000, "10.0.0.1", 2),
        ]
        _write_conn(self.run, rows)
        problems = checker.check_connection_file(self.run, _summary(self.run))
        self.assertIn("conn.csv: second 5 is missing gateway 10.0.0.2", problems)
        self.assertFalse(any("sum " in problem for problem in problems))

    def test_connection_count_minus_one(self):
        rows = _steady_rows() + [(6_100_000_000, "10.0.0.1", -1)]
        _write_conn(self.run, rows)
        problems = checker.check_connection_file(self.run, _summary(self.run))
        self.assertIn("conn.csv: count -1 at t_ns=6100000000 gateway=10.0.0.1", problems)

    def test_connection_file_missing_when_required(self):
        summary = _summary(self.run)
        summary["parameters"]["conn_csv_required"] = True
        _write_summary(self.run, summary)
        self.assertEqual(
            checker.check_connection_file(self.run, summary),
            ["conn.csv: missing"],
        )
        self.assertIn("conn.csv: missing", checker.check_result(self.run).problems)
        summary["parameters"]["conn_csv_required"] = False
        self.assertEqual(checker.check_connection_file(self.run, summary), [])

    def test_idle_connection_window_starts_after_sessions_connected(self):
        summary = _summary(self.run)
        summary["mode"] = "idle"
        summary["sessions_connected_ns"] = 4_500_000_000
        summary["sessions_closing_ns"] = 6_000_000_000
        summary["parameters"]["conn_csv_required"] = True
        rows = [
            (4_000_000_000, "10.0.0.1", 0),
            (4_000_000_000, "10.0.0.2", 0),
            (4_500_000_000, "10.0.0.1", 0),
            (4_500_000_000, "10.0.0.2", 0),
            (5_000_000_000, "10.0.0.1", 1),
            (5_000_000_000, "10.0.0.2", 1),
        ]
        _write_conn(self.run, rows)
        _write_summary(self.run, summary)
        self.assertEqual(checker.check_connection_file(self.run, summary), [])
        self.assertEqual(checker.check_clocks(summary), [])
        result = checker.check_result(self.run)
        self.assertEqual(result.problems, [])

    def test_connection_window_ends_when_the_sessions_close(self):
        summary = _summary(self.run)
        summary["parameters"]["conn_csv_required"] = True
        rows = _steady_rows() + [(6_000_000_000, "10.0.0.1", 0), (6_000_000_000, "10.0.0.2", 0)]
        _write_conn(self.run, rows)
        # The 0 round runs from 6.000 s to 6.001 s. A bound at its end leaves it out; 1 ns later keeps it.
        summary["sessions_closing_ns"] = 6_001_000_000
        self.assertEqual(checker.check_connection_file(self.run, summary), [])
        summary["sessions_closing_ns"] = 6_001_000_001
        self.assertEqual(
            checker.check_connection_file(self.run, summary), ["conn.csv: second 6 sum 0 != sessions 2"]
        )
        del summary["sessions_closing_ns"]
        self.assertEqual(checker.check_connection_file(self.run, summary), ["conn.csv: sessions_closing_ns is missing"])
        summary["parameters"]["conn_csv_required"] = False
        self.assertEqual(
            checker.check_connection_file(self.run, summary), ["conn.csv: second 6 sum 0 != sessions 2"]
        )

    def test_idle_connection_window_ends_when_the_sessions_close(self):
        summary = _summary(self.run)
        summary["mode"] = "idle"
        summary["sessions_connected_ns"] = 4_500_000_000
        summary["parameters"]["conn_csv_required"] = True
        rows = [
            (5_000_000_000, "10.0.0.1", 1),
            (5_000_000_000, "10.0.0.2", 1),
            (6_000_000_000, "10.0.0.1", 0),
            (6_000_000_000, "10.0.0.2", 0),
        ]
        _write_conn(self.run, rows)
        summary["sessions_closing_ns"] = 6_001_000_000
        self.assertEqual(checker.check_connection_file(self.run, summary), [])
        summary["sessions_closing_ns"] = 6_001_000_001
        self.assertEqual(
            checker.check_connection_file(self.run, summary), ["conn.csv: second 6 sum 0 != sessions 2"]
        )

    def test_a_round_that_ends_after_the_sessions_start_closing_is_outside(self):
        # The final self-test's Java idle-1000 attempt: the round began 38.6 ms before the sessions started closing
        # and the second gateway's count (497 of 500) was taken after. Bounding on the round's start kept it.
        summary = _summary(self.run)
        summary["mode"] = "idle"
        summary["sessions_connected_ns"] = 4_500_000_000
        summary["sessions_closing_ns"] = 6_038_000_000
        summary["parameters"]["conn_csv_required"] = True
        rows = [
            (5_000_000_000, "10.0.0.1", 1, 5_001_000_000),
            (5_000_000_000, "10.0.0.2", 1, 5_001_000_000),
            (6_000_000_000, "10.0.0.1", 1, 6_050_000_000),
            (6_000_000_000, "10.0.0.2", 0, 6_050_000_000),
        ]
        _write_conn(self.run, rows)
        self.assertEqual(checker.check_connection_file(self.run, summary), [])
        rows[2] = (6_000_000_000, "10.0.0.1", 1, 6_037_000_000)
        rows[3] = (6_000_000_000, "10.0.0.2", 0, 6_037_000_000)
        _write_conn(self.run, rows)
        self.assertEqual(
            checker.check_connection_file(self.run, summary), ["conn.csv: second 6 sum 1 != sessions 2"]
        )

    def test_conn_rows_need_four_fields_and_an_ordered_round(self):
        summary = _summary(self.run)
        (self.run / "conn.csv").write_text("t_ns,gateway,count\n4000000000,10.0.0.1,1\n", encoding="utf-8")
        self.assertEqual(
            checker.check_connection_file(self.run, summary), ["conn.csv: header is not t_ns,gateway,count,end_ns"]
        )
        _write_conn(self.run, _steady_rows() + [(5_500_000_000, "10.0.0.1", 1, 5_400_000_000)])
        self.assertIn("ends before it starts", " ".join(checker.check_connection_file(self.run, summary)))

    def test_rest_interval_log_figures_match(self):
        shutil.copy(self.run / "receipt.hlog", self.run / "rest.hlog")
        summary = _summary(self.run)
        summary["mode"] = "rest-throughput"
        intervals = checker.read_hlog(self.run / "rest.hlog")
        merged = None
        elapsed = 0.0
        for interval in intervals:
            merged = interval.histogram if merged is None else merged.add(interval.histogram)
            elapsed = max(elapsed, interval.start_sec + interval.length_sec)
        figures = checker.figures(merged)
        count = int(figures["count"])
        summary["rest"] = {
            "successes": count,
            "elapsed_seconds": elapsed,
            "requests_per_second": count / elapsed if elapsed else 0.0,
            "latency": {
                "count": figures["count"],
                "unit": "us",
                "p50": figures["p50"],
                "p90": figures["p90"],
                "p99": figures["p99"],
                "p99.9": figures["p99.9"],
                "max": figures["max"],
            },
            "log": "rest.hlog",
        }
        _write_summary(self.run, summary)
        self.assertEqual(checker.check_rest(self.run, summary), [])
        self.assertEqual(checker.check_result(self.run).problems, [])
        summary["rest"]["requests_per_second"] = count / elapsed + 1
        self.assertIn(
            "requests_per_second",
            " ".join(checker.check_rest(self.run, summary)),
        )


def _steady_rows():
    return [
        (1_000_000_000, "10.0.0.1", 0),
        (1_000_000_000, "10.0.0.2", 0),
        (4_000_000_000, "10.0.0.1", 1),
        (4_000_000_000, "10.0.0.2", 1),
        (5_000_000_000, "10.0.0.1", 1),
        (5_000_000_000, "10.0.0.2", 1),
    ]


def _write_conn(run, rows):
    """Rows are (t_ns, gateway, count) or (t_ns, gateway, count, end_ns); end_ns defaults to t_ns + 1 ms."""
    lines = ["t_ns,gateway,count,end_ns"]
    for row in rows:
        t_ns, gateway, count = row[:3]
        end_ns = row[3] if len(row) > 3 else t_ns + 1_000_000
        lines.append(f"{t_ns},{gateway},{count},{end_ns}")
    (run / "conn.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    unittest.main()
