import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hops
import jvmrec
import methodtrace
import test_p416
import variants


def snapshot(routed=3000, delivery=True):
    items = [
        ("commands", dict(status="SUCCEEDED", device_id="d", created_us=2000, updated_us=9000)),
        ("command_attempts", dict(attempt=1, routed_us=routed, deadline_us=3004000)),
        ("outbox", dict(kind="command.created", business_key="command:x:created", created_us=2000,
                        published_us=3000, status="PENDING_TRANSPORT")),
        ("outbox", dict(kind="command.status", business_key="command:x:SUCCEEDED", created_us=9000,
                        published_us=None, status="SUCCEEDED")),
    ]
    if delivery:
        items.append(("outbox", dict(kind="command.delivery", business_key="delivery:x:1",
                                     created_us=routed, published_us=4000, status=None)))
    return "\n".join(json.dumps({"table": name, "row": dict(row, id="x")}) for name, row in items)


class HopControls(unittest.TestCase):
    def test_replay_rejects_missing_delivery_and_inverted_clock(self):
        rows = hops.derive(snapshot(), {"x": dict(ack_sent_us=8000, window="steady")})
        self.assertEqual(hops.statistics(rows)["steady"]["segments_us"]["ack_sent_us_to_ack_status_us"]["p99"], 1000)
        with self.assertRaisesRegex(ValueError, "missing delivery"):
            hops.derive(snapshot(delivery=False), {})
        with self.assertRaisesRegex(ValueError, "routed_us before created_us"):
            hops.derive(snapshot(routed=0), {})
        with self.assertRaisesRegex(ValueError, "ack_status_us before"):
            hops.derive(snapshot(), {"x": dict(ack_sent_us=10001)})

    def test_drop_one_submission(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "records.csv.gz"
            header = "command_id,intended_us,sent_us,answered_us,receipt_us,ack_sent_us,window,duplicate,outcome\n"
            line = "x,1,2,3,4,5,steady,false,received\n"
            summary = {"counts": dict(submitted=1, received=1, timeouts=0, receipt_less_failures=0)}
            hops.packed(path, header + line)
            self.assertEqual(hops.client_rows(path, summary)["x"]["sent_us"], 2)
            hops.packed(path, header)
            with self.assertRaisesRegex(ValueError, "count identity"):
                hops.client_rows(path, summary)

    def test_diagnostic_requires_explicit_cell_and_excludes_counted_tables(self):
        opt = {"gateway-a": "-XX:StartFlightRecording:name=frj,+jdk.MethodTrace#enabled=true"}
        self.assertTrue(methodtrace.diagnostic_cell({"diagnostic": True}, opt))
        for flag in ({}, {"diagnostic": False}, {"diagnostic": "true"}):
            with self.assertRaises(ValueError):
                methodtrace.diagnostic_cell(flag, opt)
        with self.assertRaisesRegex(ValueError, "counted"):
            methodtrace.require_countable({"diagnostic": True, "overrides": {}})

    def test_the_committed_settings_file_turns_method_tracing_on(self):
        settings = Path(methodtrace.__file__).with_name("method-trace.jfc")
        options = jvmrec.options_text(["jfr"], settings=settings)
        for event in methodtrace.EVENTS:
            self.assertIn(f"+{event}#enabled=true", options)
        self.assertTrue(methodtrace.requested({"gateway-a": options}))
        self.assertFalse(methodtrace.requested({"gateway-a": jvmrec.options_text(["jfr"])}))

    def test_confirming_comparison_preserves_both_origins(self):
        a = [dict(service=s, git_sha="a"*40, fingerprint="1"*64) for s in ("gateway-a", "dispatcher")]
        b = [dict(e, git_sha="b"*40, fingerprint="2"*64) for e in a]
        self.assertEqual(variants.check_images_variants(a, b, two_commits=True)["B"]["git_sha"], "b"*40)
        with self.assertRaisesRegex(variants.VariantError, "different commits"):
            variants.check_images_variants(a, a, two_commits=True)
        b[1]["git_sha"] = a[1]["git_sha"]
        for two in (False, True):
            with self.assertRaisesRegex(variants.VariantError, "one commit"):
                variants.check_images_variants(a, b, two_commits=two)


class DiagnosticCell(unittest.TestCase):
    """The refusal and the recorded flag through perfkit.run_measurement, with test_p416's Docker fakes."""

    def setUp(self):
        self.harness = test_p416.RunMeasurementTest()
        self.harness.setUp()
        self.addCleanup(self.harness.doCleanups)

    def run_cell(self, label, *, diagnostic=None, options=None):
        path, _ = self.harness._prereg({})
        body = json.loads(path.read_text())
        body["diagnostic"] = True  # a document-level flag must not reach a cell
        if diagnostic is not None:
            body["cells"]["c384"]["diagnostic"] = diagnostic
        path.write_text(json.dumps(body))
        extra = {} if options is None else {"override_kwargs": {"java_opts_append": options}}
        return self.harness._run(label, prereg_path=path, prereg_cell="c384", parameters={"mode": "open"}, **extra)

    def test_method_tracing_is_refused_outside_a_diagnostic_cell_before_anything_starts(self):
        options = {"gateway-a": "-XX:StartFlightRecording:name=frj,+jdk.MethodTrace#enabled=true"}
        code, events, record = self.run_cell("lab-trace", options=options)
        self.assertEqual((code, events, record), (2, [], None))

    def test_the_cell_flag_is_recorded_in_run_json(self):
        code, _events, record = self.run_cell("lab-diagnostic", diagnostic=True)
        self.assertEqual(code, 0, record and record.get("failure"))
        self.assertIs(record["diagnostic"], True)
        code, _events, record = self.run_cell("lab-ordinary")
        self.assertEqual(code, 0, record and record.get("failure"))
        self.assertNotIn("diagnostic", record)
