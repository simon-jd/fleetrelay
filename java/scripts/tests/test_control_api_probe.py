"""Negative controls for control-api-probe (contract P2-3 AM5, AM6, AM9, AM13, E2, G5, H4).

Synthetic raw responses go through the probe's real parse, normalize, compare and marker code. Each tolerated case
must pass, and each non-tolerated mutation must be reported as a divergence or a missing marker. The Markers cases
for AM13 a/b (capabilities, U+FFFD replacement in every request string, device order, %FF lookup) each fail if
their marker always passes. DriverCases shows that a run clears the previous run's outputs first. No Docker and
no binaries are needed.
"""
import argparse
import contextlib
import datetime
import io
import json
import pathlib
import re
import socket
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

from scriptload import script

probe = script("control-api-probe")

START = datetime.datetime(2026, 11, 27, 12, 0, 0, tzinfo=datetime.timezone.utc)
RUN_TS = "2026-11-27T12:00:01.123456789Z"
DATE = "Fri, 27 Nov 2026 12:00:01 GMT"
UUID_A = "11111111-2222-4333-8444-555555555555"
UUID_B = "66666666-7777-4888-9999-aaaaaaaaaaaa"


def go_raw(code, body=b'{"status":"ok"}\n', extra=(), framing="length", phrase=None):
    phrase = probe.GO_STATUS[code] if phrase is None else phrase
    lines = ["HTTP/1.1 %d %s" % (code, phrase), "Content-Type: application/json", "Date: " + DATE]
    lines += list(extra)
    if framing == "length":
        lines.append("Content-Length: %d" % len(body))
    elif framing == "chunked":
        lines.append("Transfer-Encoding: chunked")
    return _assemble(lines, body, framing)


def java_raw(code, body=b'{"status":"ok"}\n', extra=(), framing="length", status=None):
    lines = [status or "HTTP/1.1 %d " % code, "Content-Type: application/json"]
    if framing == "length":
        lines.append("Content-Length: %d" % len(body))
    elif framing == "chunked":
        lines.append("Transfer-Encoding: chunked")
    lines.append("Date: " + DATE)
    lines += list(extra)
    return _assemble(lines, body, framing)


def _assemble(lines, body, framing):
    head = ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")
    if framing == "chunked":
        return head + b"%x\r\n" % len(body) + body + b"\r\n0\r\n\r\n"
    return head + body


def result(name, raw, closed=False, method="GET", get_len=None, trailing=b""):
    resp = probe.parse_response(raw, closed, trailing, method)
    return probe.StepResult(name, "%s /x" % method, [resp], [] if get_len is None else [get_len])


def diverges(go, java, strict=False):
    divergences, _, _, _ = probe.compare([go], [java], strict, START)
    return divergences


class ToleratedCases(unittest.TestCase):

    def test_forced_close_on_400_500_503_is_tolerated(self):
        for code in (400, 500, 503):
            body = b'{"error":"x"}\n'
            go = result("s", go_raw(code, body), closed=False)
            java = result("s", java_raw(code, body, ["Connection: close"]), closed=True)
            divergences, tolerated, _, _ = probe.compare([go], [java], False, START)
            self.assertEqual(divergences, [], code)
            self.assertIn("s\tconnection-close", tolerated)

    def test_empty_reason_phrase_is_tolerated_for_every_status(self):
        self.assertEqual(probe.GO_STATUS[422], "Unprocessable Entity")
        for code in (200, 201, 307, 403, 404, 405, 409, 422):
            go = result("s", go_raw(code))
            java = result("s", java_raw(code))
            self.assertEqual(diverges(go, java), [], code)

    def test_interim_100_reason_phrase_is_tolerated(self):
        go = result("s", b"HTTP/1.1 100 Continue\r\n\r\n" + go_raw(201), method="POST")
        java = result("s", b"HTTP/1.1 100 \r\n\r\n" + java_raw(201), method="POST")
        self.assertEqual(diverges(go, java), [])

    def test_strict_identical_sides_pass(self):
        self.assertEqual(diverges(result("s", go_raw(200)), result("s", go_raw(200)), strict=True), [])

    def test_run_time_timestamps_and_uuids_normalize(self):
        go = result("s", go_raw(201, ('{"id":"%s","t":"%s"}\n' % (UUID_A, RUN_TS)).encode()))
        java = result("s", java_raw(201, ('{"id":"%s","t":"%s"}\n' % (UUID_B, "2026-11-27T12:00:02.5Z")).encode()))
        self.assertEqual(diverges(go, java), [])


class MustDiverge(unittest.TestCase):

    def assertDiverges(self, go, java, strict=False):
        self.assertNotEqual(diverges(go, java, strict), [])

    def test_status_line_forms(self):
        self.assertDiverges(result("s", go_raw(400)), result("s", java_raw(400, status="HTTP/1.1 400 Bad Request")))
        self.assertDiverges(result("s", go_raw(400, phrase="")), result("s", java_raw(400)))
        self.assertDiverges(result("s", go_raw(400)), result("s", java_raw(400, extra=["Connection: close"]),
                                                             closed=True), strict=True)

    def test_connection_close_outside_the_tolerance(self):
        for code in (201, 403, 422):
            self.assertDiverges(result("s", go_raw(code)), result("s", java_raw(code, extra=["Connection: close"]),
                                                                  closed=True))
        self.assertDiverges(result("s", go_raw(400)),
                            result("s", java_raw(400, extra=["Connection: close", "Connection: close"]), closed=True))
        self.assertDiverges(result("s", go_raw(400, extra=["Connection: close"]), closed=True),
                            result("s", java_raw(400), closed=False))
        self.assertDiverges(result("s", go_raw(400)), result("s", java_raw(400, extra=["Connection: close"]),
                                                             closed=False))
        self.assertDiverges(result("s", go_raw(201), closed=True), result("s", java_raw(201), closed=True))
        go_close_open = result("s", go_raw(404, extra=["Connection: close"]), closed=False)
        self.assertDiverges(go_close_open, result("s", java_raw(404, extra=["Connection: close"]), closed=False))
        self.assertDiverges(result("s", go_raw(200)), result("s", java_raw(200), closed=True))

    def test_fields_and_body(self):
        go = result("s", go_raw(200))
        self.assertDiverges(go, result("s", java_raw(200).replace(b"Content-Type", b"content-type")))
        self.assertDiverges(go, result("s", java_raw(200).replace(b"application/json", b"application/json;charset=UTF-8")))
        self.assertDiverges(go, result("s", java_raw(200, extra=["X-Extra: 1"])))
        self.assertDiverges(go, result("s", java_raw(200, extra=["Keep-Alive: timeout=60"])))
        go_nosniff = result("s", go_raw(404, b"404 page not found\n", ["X-Content-Type-Options: nosniff"]))
        self.assertDiverges(go_nosniff, result("s", java_raw(404, b"404 page not found\n")))
        self.assertDiverges(go, result("s", java_raw(200, b'{"status":"oK"}\n')))
        self.assertDiverges(result("s", go_raw(200, b'{"s":"\xff"}\n')), result("s", java_raw(200, b'{"s":"\xfe"}\n')))
        self.assertDiverges(go, result("s", java_raw(200), trailing=b"x"))
        self.assertDiverges(result("s", go_raw(200, b""), method="HEAD"),
                            result("s", java_raw(200, b""), method="HEAD", trailing=b"{"))
        self.assertDiverges(go, result("s", java_raw(200, framing="chunked")))

    def test_head_length_against_follow_up_get(self):
        go = result("s", go_raw(200, b"").replace(b"Content-Length: 0", b"Content-Length: 16"), method="HEAD",
                    get_len=16)
        java = result("s", java_raw(200, b"").replace(b"Content-Length: 0", b"Content-Length: 17"), method="HEAD",
                      get_len=16)
        self.assertDiverges(go, java)
        self.assertEqual(diverges(go, result("s", java_raw(200, b"").replace(b"Content-Length: 0", b"Content-Length: 16"),
                                             method="HEAD", get_len=16)), [])

    def test_request_derived_timestamps_compare_exactly(self):
        go = result("s", go_raw(201, b'{"expires_at":"2030-01-01T12:00:00.5+02:00"}\n'))
        self.assertDiverges(go, result("s", java_raw(201, b'{"expires_at":"2030-01-01T12:00:00.5Z"}\n')))
        self.assertDiverges(go, result("s", java_raw(201, b'{"expires_at":"2030-01-01T12:00:00.500+02:00"}\n')))

    def test_run_time_fraction_presence_is_kept(self):
        go = result("s", go_raw(201, ('{"t":"%s"}\n' % RUN_TS).encode()))
        self.assertDiverges(go, result("s", java_raw(201, b'{"t":"2026-11-27T12:00:01Z"}\n')))

    def test_out_of_window_timestamp_is_not_normalized(self):
        go = result("s", go_raw(200, b'{"t":"2020-01-01T00:00:00Z"}\n'))
        self.assertDiverges(go, result("s", java_raw(200, b'{"t":"2020-01-01T00:00:01Z"}\n')))

    def test_uuid_identity_is_kept(self):
        create = lambda u: go_raw(201, ('{"command_id":"%s"}\n' % u).encode())
        jcreate = lambda u: java_raw(201, ('{"command_id":"%s"}\n' % u).encode())
        replay = lambda u: go_raw(200, ('{"command_id":"%s"}\n' % u).encode())
        jreplay = lambda u: java_raw(200, ('{"command_id":"%s"}\n' % u).encode())
        go = [result("create", create(UUID_A)), result("replay", replay(UUID_A))]
        java = [result("create", jcreate(UUID_B)), result("replay", jreplay("99999999-0000-4000-8000-000000000000"))]
        self.assertNotEqual(probe.compare(go, java, False, START)[0], [])
        java_ok = [result("create", jcreate(UUID_B)), result("replay", jreplay(UUID_B))]
        self.assertEqual(probe.compare(go, java_ok, False, START)[0], [])
        # dispatched carries the payload-null command's id on the Java side only
        go3 = go + [result("null", create(UUID_B)), result("dispatched", replay(UUID_A))]
        java3 = java_ok + [result("null", jcreate(UUID_A)), result("dispatched", jreplay(UUID_A))]
        self.assertNotEqual(probe.compare(go3, java3, False, START)[0], [])
        # uppercase UUID is not normalized
        self.assertDiverges(result("s", create(UUID_B)), result("s", jcreate(UUID_B.upper())))

    def test_unequal_step_counts(self):
        go = [result("a", go_raw(200)), result("b", go_raw(200))]
        java = [result("a", java_raw(200))]
        divergences = probe.compare(go, java, False, START)[0]
        self.assertIn("step count go=2 java=1", divergences)
        self.assertEqual(probe.compare(go[:1], java, False, START)[0], [])

    def test_a_step_without_status_line_on_both_sides_diverges(self):
        failed = probe.StepResult("s", "GET /x", [probe.Resp(error="no complete response: EOFError")])
        self.assertNotEqual(probe.compare([failed], [failed], False, START)[0], [])
        empty = probe.StepResult("s", "GET /x", [])
        self.assertNotEqual(probe.compare([empty], [empty], False, START)[0], [])

    def test_interim_dropped_or_changed(self):
        go = result("s", b"HTTP/1.1 100 Continue\r\n\r\n" + go_raw(201), method="POST")
        self.assertDiverges(go, result("s", java_raw(201), method="POST"))
        self.assertDiverges(go, result("s", b"HTTP/1.1 100 \r\nX-Interim: 1\r\n\r\n" + java_raw(201), method="POST"))

    def test_date_must_be_an_http_date(self):
        self.assertDiverges(result("s", go_raw(200)),
                            result("s", java_raw(200).replace(DATE.encode(), b"yesterday")))

    def test_run_time_offset_is_kept(self):
        go = result("s", go_raw(201, b'{"t":"2026-11-27T12:00:01.5Z"}\n'))
        self.assertDiverges(go, result("s", java_raw(201, b'{"t":"2026-11-27T13:00:01.5+01:00"}\n')))

    def test_duplicate_field_lines_are_not_collapsed(self):
        self.assertDiverges(result("s", go_raw(200)), result("s", java_raw(200, extra=["Date: " + DATE])))
        self.assertDiverges(result("s", go_raw(200, extra=["X-A: 1", "X-A: 1"])), result("s", java_raw(200,
                                                                                                extra=["X-A: 1"])))

    def test_raw_field_values_compare_exactly(self):
        self.assertDiverges(result("s", go_raw(200)),
                            result("s", java_raw(200).replace(b"Content-Type: ", b"Content-Type:  ")))

    def test_trailers_compare(self):
        go = result("s", go_raw(200, framing="chunked"))
        java_bytes = java_raw(200, framing="chunked").replace(b"0\r\n\r\n", b"0\r\nX-T: 1\r\n\r\n")
        self.assertDiverges(go, result("s", java_bytes))

    def test_one_sequence_response_changed(self):
        good = [probe.parse_response(go_raw(200), False) for _ in range(3)]
        jgood = [probe.parse_response(java_raw(200), False) for _ in range(3)]
        jbad = jgood[:2] + [probe.parse_response(java_raw(200, extra=["Connection: close"]), True)]
        g = probe.StepResult("seq", "GET /healthz", good)
        self.assertEqual(probe.compare([g], [probe.StepResult("seq", "GET /healthz", jgood)], False, START)[0], [])
        self.assertNotEqual(probe.compare([g], [probe.StepResult("seq", "GET /healthz", jbad)], False, START)[0], [])

    def test_escape_payload_bytes(self):
        body = b'{"payload":' + probe.ESC_MEMORY + b'}\n'
        go = result("s", go_raw(201, body))
        self.assertDiverges(go, result("s", java_raw(201, body.replace(b"\\u003cb", b"<b"))))
        self.assertDiverges(go, result("s", java_raw(201, body.replace(b'"dup":1,', b""))))


def steps_from(pairs):
    return [result(name, raw, closed, method) for name, raw, closed, method in pairs]


class Markers(unittest.TestCase):
    """The same mutation on both sides: compare stays clean, so only the named marker can catch it."""

    def missing(self, mode, pairs):
        go = steps_from(pairs)
        java = steps_from(pairs)
        self.assertEqual(probe.compare(go, java, True, START)[0], [])
        return {m.split(": ", 1)[1] for m in probe.check_markers(mode, go, java, START)}

    def check(self, mode, marker, good, bad):
        self.assertNotIn(marker, self.missing(mode, good), "good transcript should satisfy " + marker)
        self.assertIn(marker, self.missing(mode, bad), "mutation should break " + marker)

    def cmd(self, code, cid, extra="", expires="2030-01-01T12:00:00.5+02:00"):
        body = ('{"command_id":"%s","expires_at":"%s","created_at":"%s","updated_at":"%s"%s}\n'
                % (cid, expires, RUN_TS, RUN_TS, extra)).encode()
        return go_raw(code, body)

    def test_replay_identity(self):
        good = [("command create", self.cmd(201, UUID_A), False, "POST"),
                ("command replay", self.cmd(200, UUID_A), False, "POST")]
        bad = [good[0], ("command replay", self.cmd(200, UUID_B), False, "POST")]
        self.check("memory", "replay-id-equal", good, bad)
        self.check("memory", "replay 201 then 200", good, [good[0], ("command replay", self.cmd(201, UUID_A), False,
                                                                     "POST")])

    def test_create_timestamps_and_echo(self):
        good = [("command create", self.cmd(201, UUID_A), False, "POST")]
        uneven = go_raw(201, ('{"command_id":"%s","created_at":"%s","updated_at":"2026-11-27T12:00:01.2Z"}\n'
                              % (UUID_A, RUN_TS)).encode())
        self.check("memory", "create created_at == updated_at", good, [("command create", uneven, False, "POST")])
        utc = self.cmd(201, UUID_A, expires="2030-01-01T10:00:00.5Z")
        self.check("memory", "expires_at-echo exact", good, [("command create", utc, False, "POST")])

    def test_lease_identity_and_ttl(self):
        lease = lambda lid, exp: go_raw(201, ('{"lease_id":"%s","expires_at":"%s"}\n' % (lid, exp)).encode())
        ok_exp = "2026-11-27T12:00:31.25Z"
        good = [("lease acquire d1", lease(UUID_A, ok_exp), False, "POST"),
                ("lease reacquire d1 same operator", lease(UUID_A, ok_exp), False, "POST")]
        self.check("memory", "lease-id-unchanged", good,
                   [good[0], ("lease reacquire d1 same operator", lease(UUID_B, ok_exp), False, "POST")])
        self.check("memory", "lease ttl 30 s", good,
                   [("lease acquire d1", lease(UUID_A, "2026-11-27T12:05:01.25Z"), False, "POST"), good[1]])

    def test_devices_null_and_empty(self):
        empty = [("devices empty list viewer", go_raw(200, b'{"devices":[]}\n'), False, "GET")]
        null = [("devices empty list viewer", go_raw(200, b'{"devices":null}\n'), False, "GET")]
        self.check("memory", "first devices []", empty, null)
        self.check("durable", "first devices null", null, empty)

    def test_ttl_range(self):
        bad = [("lease ttl 301", go_raw(400, b'{"error":"invalid request"}\n'), False, "POST")]
        self.check("memory", "lease ttl 301 is 400", bad, [("lease ttl 301", go_raw(201), False, "POST")])

    def test_body_step_outcomes(self):
        good = [("trail-big", go_raw(201, extra=["Connection: close"]), True, "POST")]
        self.check("memory", "trail-big outcome", good, [("trail-big", go_raw(201), False, "POST")])
        expect_ok = [("expect-lease-exact", b"HTTP/1.1 100 Continue\r\n\r\n" + go_raw(201), False, "POST")]
        self.check("memory", "expect-lease-exact outcome", expect_ok,
                   [("expect-lease-exact", go_raw(201), False, "POST")])

    def test_fut_z_truncation(self):
        good = [("command get operator", go_raw(200, b'{"expires_at":"2030-06-01T00:00:00.123456Z"}\n'), False, "GET")]
        for bad_value in (b"2030-06-01T00:00:00.123Z", b"2030-06-01T00:00:00.123457Z"):
            bad = [("command get operator", go_raw(200, b'{"expires_at":"' + bad_value + b'"}\n'), False, "GET")]
            self.check("durable", "FUT_Z get truncated to us", good, bad)

    def test_keep_alive_and_sequence(self):
        good = [("rc-200", go_raw(200), False, "GET")]
        self.check("memory", "rc-200 no Keep-Alive", good,
                   [("rc-200", go_raw(200, extra=["Keep-Alive: timeout=60"]), False, "GET")])
        seq_ok = [probe.parse_response(go_raw(200), False) for _ in range(101)]
        seq_bad = seq_ok[:99] + [probe.parse_response(go_raw(200, extra=["Connection: close"]), True)] + seq_ok[100:]
        for responses, expect_missing in ((seq_ok, False), (seq_bad, True)):
            st = [probe.StepResult("seq-101", "GET /healthz", responses)]
            missing = {m.split(": ", 1)[1] for m in probe.check_markers("memory", st, st, START)}
            self.assertEqual("seq-101 all 200, no close" in missing, expect_missing)

    def test_run_time_fraction_markers(self):
        good = [("command create", go_raw(201, ('{"t":"%s"}\n' % RUN_TS).encode()), False, "POST")]
        ms = [("command create", go_raw(201, b'{"t":"2026-11-27T12:00:01.123Z"}\n'), False, "POST")]
        self.check("memory", "run-time fractions finer than 1 ms", good, ms)
        zero = [("command create", go_raw(201, b'{"t":"2026-11-27T12:00:01.1234560Z"}\n'), False, "POST")]
        self.check("memory", "no run-time fraction ends in 0", good, zero)

    def test_fold_markers(self):
        good = [("sessions dotless i key", go_raw(400, b'{"error":"invalid request"}\n'), False, "POST")]
        bad = [("sessions dotless i key", go_raw(201), False, "POST")]
        self.check("memory", "sessions dotless i key is 400", good, bad)

    def test_escape_markers(self):
        mem = b'{"payload":' + probe.ESC_MEMORY + b'}\n'
        good = [("command escape", go_raw(201, mem), False, "POST")]
        raw = mem.replace(b"\\u003cb\\u003e\\u0026", b"<b>&")
        self.check("memory", "escape 201 payload", good, [("command escape", go_raw(201, raw), False, "POST")])
        dur = b'{"payload":' + probe.ESC_DURABLE + b'}\n'
        good_get = [("command escape get", go_raw(200, dur), False, "GET")]
        dup = dur.replace(b'"dup":2', b'"dup":1,"dup":2')
        self.check("durable", "escape get payload (jsonb)", good_get,
                   [("command escape get", go_raw(200, dup), False, "GET")])

    # --- AM13 a/b markers (R2-PR3): a wrong value on both sides is caught only by the named marker

    def test_capabilities_markers(self):
        good = [(d, r) for d, _, r in probe.CAPABILITY_CASES]
        listing = lambda caps: [("devices capabilities", go_raw(200, devices_body(
            [device_json(d.encode(), c.encode()) for d, c in caps])), False, "GET")]
        for device, _, result in probe.CAPABILITY_CASES:
            for wrong in (NAIVE_CAPS[device], result[:-1] + ',"z"]', "null"):
                if wrong == result:
                    continue
                bad = [(d, wrong if d == device else r) for d, r in good]
                self.check("memory", "capabilities " + device, listing(good), listing(bad))

    def test_session_surrogate_markers(self):
        for step, (marker, did) in SESSION_SURROGATES.items():
            good = [(step, go_raw(201, session_json(did)), False, "POST")]
            for wrong in FFFD_WRONG:
                self.check("memory", marker, good, [(step, go_raw(201, session_json(did.replace(FFFD, wrong))),
                                                     False, "POST")])
        pair = [("surrogate valid pair", go_raw(201, session_json(b"p" + EMOJI)), False, "POST")]
        for wrong in (FFFD + FFFD, b"\xed\xa0\xbd\xed\xb8\x80", b"\\ud83d\\ude00"):
            self.check("memory", "valid pair kept", pair,
                       [("surrogate valid pair", go_raw(201, session_json(b"p" + wrong)), False, "POST")])

    def test_surrogate_payload_verbatim(self):
        body = lambda p: b'{"command_id":"' + UUID_A.encode() + b'","payload":' + p + b',"status":"PENDING_TRANSPORT"}\n'
        good = [("command surrogate payload", go_raw(201, body(b'{"s":"\\ud800"}')), False, "POST")]
        for wrong in (b'{"s":"\\ufffd"}', b'{"s":"' + FFFD + b'"}', b'{"s":"?"}', b'{"s":"\xed\xa0\x80"}'):
            self.check("memory", "surrogate payload verbatim", good,
                       [("command surrogate payload", go_raw(201, body(wrong)), False, "POST")])

    def test_surrogate_session_and_device_fields(self):
        good = [(SF + "session", go_raw(201, session_json(b"u" + FFFD, b"gw-" + FFFD)), False, "POST")]
        for wrong in FFFD_WRONG:
            for did, gw in ((b"u" + wrong, b"gw-" + FFFD), (b"u" + FFFD, b"gw-" + wrong)):
                self.check("memory", "surrogate session ids echoed", good,
                           [(SF + "session", go_raw(201, session_json(did, gw)), False, "POST")])
        self.check("memory", "surrogate session ids echoed", good,
                   [(SF + "session", go_raw(400, b'{"error":"invalid request"}\n'), False, "POST")])
        listing = lambda **kw: [(SF + "devices", go_raw(200, devices_body([sur_device(**kw)])), False, "GET")]
        self.check("memory", "surrogate device fields replaced", listing(), listing(name=SUR_NAME.replace(
            U10000, FFFD + FFFD)))  # no re-pairing after a rejected high surrogate
        for field, value in (("did", b"u"), ("name", SUR_NAME), ("adapter", b"a" + FFFD + FFFD),
                             ("caps", b'["PAUSE_TASK","C' + FFFD + b'"]')):
            for wrong in FFFD_WRONG:
                self.check("memory", "surrogate device fields replaced", listing(),
                           listing(**{field: value.replace(FFFD, wrong) if field != "did" else b"u" + wrong}))

    def test_surrogate_lease_markers(self):
        lease = lambda did: go_raw(201, b'{"lease_id":"' + UUID_A.encode() + b'","device_id":"' + did +
                                   b'","lease_epoch":1,"status":"ACTIVE"}\n')
        good = [(SF + "lease device", lease(b"u" + FFFD), False, "POST")]
        for wrong in FFFD_WRONG:
            self.check("memory", "surrogate lease device echoed", good,
                       [(SF + "lease device", lease(b"u" + wrong), False, "POST")])
        self.check("memory", "surrogate lease device echoed", good, [(SF + "lease device", NOT_FOUND, False, "POST")])
        self.check("memory", "surrogate lease missing device 404", [(SF + "lease missing device", NOT_FOUND, False,
                                                                     "POST")],
                   [(SF + "lease missing device", lease(b"m" + FFFD), False, "POST")])

    def test_surrogate_key_markers(self):
        create = (SF + "key create", go_raw(201, command_json(UUID_A)), False, "POST")
        for wrong in FFFD_WRONG:
            self.check("memory", "surrogate key echoed", [create],
                       [(SF + "key create", go_raw(201, command_json(UUID_A, key=b"k" + wrong)), False, "POST")])
        for step in ("key replay", "key literal U+FFFD", "key escaped U+FFFD", "key lone low"):
            marker = "surrogate %s replays" % step
            good = [create, (SF + step, go_raw(200, command_json(UUID_A)), False, "POST")]
            for bad_reply in (go_raw(201, command_json(UUID_B)),  # stored under another key: a new command
                              go_raw(200, command_json(UUID_B)),
                              go_raw(200, command_json(UUID_A, key=b"k?"))):
                self.check("memory", marker, good, [create, (SF + step, bad_reply, False, "POST")])
            self.check("memory", marker, good, [(SF + "key create", INVALID, False, "POST"),
                                                (SF + step, go_raw(200, command_json(UUID_A)), False, "POST")])

    def test_surrogate_type_policy_and_lease_id_markers(self):
        typed = lambda t: go_raw(201, command_json(UUID_B, key=b"kt1", ctype=t))
        good = [(SF + "type", typed(b"C" + FFFD), False, "POST"),
                (SF + "type get", go_raw(200, command_json(UUID_B, key=b"kt1", ctype=b"C" + FFFD)), False, "GET")]
        marker = "surrogate type matches replaced capability"
        self.check("memory", marker, good, [(SF + "type", INVALID, False, "POST"), good[1]])
        for wrong in FFFD_WRONG:
            self.check("memory", marker, good, [(SF + "type", typed(b"C" + wrong), False, "POST"), good[1]])
            self.check("memory", marker, good, [good[0], (SF + "type get", go_raw(200, command_json(
                UUID_B, key=b"kt1", ctype=b"C" + wrong)), False, "GET")])
        for step in ("policy", "policy only", "ack result", "ack result only"):
            for bad in (go_raw(201, command_json(UUID_B)), go_raw(400, b'{"error":"invalid request: x"}\n')):
                self.check("memory", "surrogate %s 400" % step, [(SF + step, INVALID, False, "POST")],
                           [(SF + step, bad, False, "POST")])
        for step in ("lease id", "lease id only"):
            self.check("memory", "surrogate %s 409" % step, [(SF + step, STALE_LEASE, False, "POST")],
                       [(SF + step, INVALID, False, "POST")])

    def test_memory_surrogate_store_markers(self):
        echo = lambda t: go_raw(400, b'{"error":"invalid request: unsupported capability X' + t + b'A"}\n')
        good = [(SF + "type unsupported", echo(FFFD), False, "POST")]
        for wrong in FFFD_WRONG:
            self.check("memory", "surrogate type error echo", good, [(SF + "type unsupported", echo(wrong), False,
                                                                     "POST")])
        for step in ("dispatched gateway mismatch", "dispatched", "ack gateway mismatch", "ack detail",
                     "ack detail again"):
            marker = "surrogate %s reaches the store" % step
            for bad in (STALE_SESSION, INVALID):  # the device id was not replaced, so it does not match u+U+FFFD
                self.check("memory", marker, [(SF + step, INVALID_STATE, False, "POST")], [(SF + step, bad, False,
                                                                                             "POST")])

    def test_durable_surrogate_dispatch_and_ack_markers(self):
        self.check("durable", "surrogate type unsupported 400", [(SF + "type unsupported", INVALID, False, "POST")],
                   [(SF + "type unsupported", go_raw(201, command_json(UUID_B)), False, "POST")])
        for step in ("dispatched gateway mismatch", "ack gateway mismatch"):
            self.check("durable", "surrogate %s 409" % step, [(SF + step, STALE_SESSION, False, "POST")],
                       [(SF + step, receipt_json(UUID_A, False), False, "POST")])
        create = (SF + "key create", go_raw(201, command_json(UUID_A)), False, "POST")
        for step, dup in (("dispatched", False), ("ack detail", False), ("ack detail again", True)):
            marker = "surrogate %s 200 duplicate=%s" % (step, dup)
            good = [create, (SF + step, receipt_json(UUID_A, dup), False, "POST")]
            for bad in (STALE_SESSION, receipt_json(UUID_A, not dup), receipt_json(UUID_B, dup)):
                self.check("durable", marker, good, [create, (SF + step, bad, False, "POST")])
        for step in ("ack detail", "ack detail again", "get after ack"):
            marker = "surrogate %s echoes detail" % step
            good = [(SF + step, receipt_json(UUID_A, False, SUR_DETAIL), False, "POST")]
            wrongs = [SUR_DETAIL.replace(FFFD, w) for w in FFFD_WRONG] + [SUR_DETAIL.replace(b"\\u003c", b"<"),
                                                                       SUR_DETAIL.replace(U10000, FFFD + FFFD)]
            for wrong in wrongs:
                self.check("durable", marker, good, [(SF + step, receipt_json(UUID_A, False, wrong), False, "POST")])

    def test_order_markers(self):
        stored = [s.encode() for _, _, s in probe.ORDER_CASES]
        listing = lambda ids: [("order devices", go_raw(200, devices_body([device_json(d) for d in ids])), False,
                                "GET")]
        by_bytes = sorted(stored)
        by_utf16 = sorted(stored, key=lambda d: d.decode().encode("utf-16-be"))  # Java String order
        self.assertNotEqual(by_bytes, by_utf16)
        self.check("memory", "order devices by UTF-8 bytes", listing(by_bytes), listing(by_utf16))
        self.check("memory", "order devices by UTF-8 bytes", listing(by_bytes), listing(by_bytes[::-1]))
        for i in range(len(by_bytes)):
            for mode in ("memory", "durable"):
                self.check(mode, "order devices all present", listing(by_bytes), listing(by_bytes[:i] +
                                                                                         by_bytes[i + 1:]))
        replaced = [d.replace(FFFD, b"?") for d in by_bytes]
        self.check("durable", "order devices all present", listing(by_bytes), listing(replaced))

    def test_percent_ff_marker(self):
        good = [("command get %FF", NOT_FOUND, False, "GET")]
        tomcat = go_raw(400, b"<!doctype html><html><body>Bad Request</body></html>", ["Connection: close"])
        self.check("memory", "command get %FF 404", good, [("command get %FF", tomcat, True, "GET")])
        self.check("memory", "command get %FF 404", good,
                   [("command get %FF", go_raw(404, b"404 page not found\n"), False, "GET")])


FFFD = "�".encode()
U10000 = "\U00010000".encode()
EMOJI = "\U0001F600".encode()
SF = "surrogate fields "
# What a decoder that keeps the lone surrogate, drops it or escapes it would write instead of EF BF BD
FFFD_WRONG = (b"?", b"\xed\xa0\x80", b"", b"\\ufffd", b"\\ud800")
NAIVE_CAPS = {"dg1": '[""]', "dg2": '["","",""]', "dg3": '["","",""]', "dg4": '["",""]', "dg5": '["",""]',
              "dg6": '["","","","",""]', "dg7": '[""]'}  # last-wins decoding without Go's slice reuse
SESSION_SURROGATES = {
    "surrogate high": ("surrogate high replaced", b"s" + FFFD + b"x"),
    "surrogate high then pair": ("surrogate before pair replaced", b"t" + FFFD + U10000),
    "surrogate lone low": ("surrogate lone low replaced", b"l" + FFFD),
    "surrogate trailing high": ("surrogate trailing replaced", b"e" + FFFD),
}
SUR_NAME = b"n" + FFFD + b"A" + FFFD + U10000
SUR_DETAIL = b"r" + FFFD + b" \\u003c" + FFFD + b"\\u003e" + FFFD + b"A" + FFFD + U10000
NOT_FOUND = go_raw(404, b'{"error":"not found"}\n')
INVALID = go_raw(400, b'{"error":"invalid request"}\n')
STALE_LEASE = go_raw(409, b'{"error":"stale control lease"}\n')
STALE_SESSION = go_raw(409, b'{"error":"stale device session"}\n')
INVALID_STATE = go_raw(409, b'{"error":"invalid command state transition"}\n')


def device_json(did, caps=b"[]", name=b"", adapter=b""):
    return (b'{"device_id":"' + did + b'","display_name":"' + name + b'","adapter_type":"' + adapter +
            b'","capabilities":' + caps + b',"last_seen_at":"' + RUN_TS.encode() + b'","state":"ONLINE"}')


def sur_device(did=b"u" + FFFD, name=SUR_NAME, adapter=b"a" + FFFD + FFFD, caps=b'["PAUSE_TASK","C' + FFFD + b'"]'):
    return device_json(did, caps, name, adapter)


def devices_body(devices):
    return b'{"devices":[' + b",".join(devices) + b"]}\n"


def session_json(did, gateway=None):
    return (b'{"session_id":"' + UUID_A.encode() + b'","device_id":"' + did + b'","gateway_id":"' +
            (did if gateway is None else gateway) + b'","session_generation":1,"started_at":"' + RUN_TS.encode() +
            b'"}\n')


def command_json(cid, key=b"k" + FFFD, ctype=b"PAUSE_TASK", detail=None):
    extra = b',"result_detail":"' + detail + b'"' if detail is not None else b""
    return (b'{"command_id":"' + cid.encode() + b'","idempotency_key":"' + key + b'","device_id":"u' + FFFD +
            b'","command_type":"' + ctype + b'","payload":{},"status":"PENDING_TRANSPORT"' + extra + b"}")


def receipt_json(cid, duplicate, detail=None):
    return go_raw(200, b'{"command":' + command_json(cid, detail=detail) + b',"duplicate":' +
                  (b"true" if duplicate else b"false") + b"}\n")


class FakeTransport:
    def __init__(self, answer):
        self.answer = answer
        self.requests = []

    def exchange(self, req):
        self.requests.append((req.method, req.path, req.body))
        resp = probe.parse_response(self.answer(req), False, b"", req.method)
        return [resp]


class FakeHarness:
    def __init__(self):
        self.calls = []

    def docker(self, *args, **kw):
        self.calls.append(args)

        class P:
            returncode = 0
            stdout = ""
            stderr = ""
        return P()


class RunCases(unittest.TestCase):

    def test_missing_capture_is_a_divergence_not_a_keyerror(self):
        steps = [probe.http("command create", "POST", "/v1/commands", "{}", capture={"cmd": ["command_id"]}),
                 probe.http("command get", "GET", lambda c: "/v1/commands/" + c.captured("cmd"))]
        go = FakeTransport(lambda r: go_raw(201, ('{"command_id":"%s"}\n' % UUID_A).encode()))
        java = FakeTransport(lambda r: java_raw(400, b'{"error":"invalid request"}\n'))
        code = probe.run(None, steps, {"go": go, "java": java}, None, start=START, guards=False)
        self.assertEqual(code, 1)
        self.assertEqual(java.requests[1][1], "/v1/commands/missing-cmd")

    def test_head_step_sends_a_follow_up_get(self):
        transport = FakeTransport(lambda r: go_raw(200, b"" if r.method == "HEAD" else b'{"status":"ok"}\n'))
        other = FakeTransport(lambda r: go_raw(200, b"" if r.method == "HEAD" else b'{"status":"ok"}\n'))
        probe.run(None, [probe.http("h", "HEAD", "/healthz")], {"go": transport, "java": other}, None, strict=True,
                  start=START, guards=False)
        self.assertEqual([r[0] for r in transport.requests], ["HEAD", "GET"])
        self.assertEqual([r[0] for r in other.requests], ["HEAD", "GET"])

    def test_durable_seeding_skips_a_side_without_capture(self):
        fake = FakeHarness()
        seeder = probe.Seeder(fake, "lbl")
        steps = [probe.http("command create", "POST", "/v1/commands", "{}", capture={"cmd": ["command_id"],
                                                                                     "gen2": ["gen"]}),
                 probe.Step("seed attempt", kind="action",
                            fn=lambda c, s: s.attempt(c.side, c.captured("cmd"), c.captured("gen2")))]
        go = FakeTransport(lambda r: go_raw(201, ('{"command_id":"%s","gen":2}\n' % UUID_A).encode()))
        java = FakeTransport(lambda r: java_raw(400, b'{"error":"invalid request"}\n'))
        code = probe.run(None, steps, {"go": go, "java": java}, None, seeder=seeder, start=START, guards=False)
        self.assertEqual(code, 1)
        sql = [c for c in fake.calls if "psql" in c]
        self.assertEqual(len(sql), 1)
        self.assertIn("frj_go", sql[0])

    def test_connect_failure_is_a_response_error_not_a_crash(self):
        port_socket = socket.socket()
        port_socket.bind(("127.0.0.1", 0))
        port = port_socket.getsockname()[1]
        port_socket.close()
        resp = probe.HttpTransport("127.0.0.1", port).exchange(probe.Req("GET", "/healthz"))[0]
        self.assertTrue(resp.error)

    def test_expect_final_response_first_sends_the_withheld_body(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        received = {}

        def serve():
            conn, _ = server.accept()
            data = b""
            while b"\r\n\r\n" not in data:
                data += conn.recv(4096)
            conn.sendall(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            rest = data.split(b"\r\n\r\n", 1)[1]
            conn.settimeout(3)
            try:
                while len(rest) < 10:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    rest += chunk
            except socket.timeout:
                pass
            received["body"] = rest
            conn.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        transport = probe.HttpTransport("127.0.0.1", server.getsockname()[1])
        resp = transport.exchange(probe.Req("POST", "/nope", b"0123456789", expect=True))[0]
        transport.join()
        t.join(5)
        server.close()
        self.assertEqual(resp.code, 404)
        self.assertEqual(received.get("body"), b"0123456789")
        self.assertTrue(resp.closed)


class DriverCases(unittest.TestCase):
    """V2-N-b2-1: a run that stops early must not leave the previous run's verdict files behind."""

    OUTPUTS = ("go.txt", "java.txt", "diff.txt", "tolerated.txt", "summary.txt")

    def test_driver_removes_stale_outputs_before_anything_else(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = pathlib.Path(tmp)
            out = repo / "build" / "control-api-probe" / "stale-lbl"
            out.mkdir(parents=True)
            for name in self.OUTPUTS + ("keep.log",):
                (out / name).write_text("steps=1 divergences=0 (previous run)\n")
            seen = {}

            def cleanup(label):
                seen.setdefault("cleanup", []).append(label)

            def stop(args, harness):
                seen["at build"] = sorted(p.name for p in out.iterdir())
                raise probe.GuardError("stopped by the test after the output reset")

            fake = types.SimpleNamespace(LABEL_RE=re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$"), cleanup=cleanup,
                                         terminate_on_signals=lambda: None)
            args = argparse.Namespace(mode="memory", label="stale-lbl", go_bin=None, java_bin=None, strict=False)
            with mock.patch.dict(sys.modules, {"harness": fake}), mock.patch.object(probe, "REPO", repo), \
                    mock.patch.object(probe, "build_binaries", stop), contextlib.redirect_stderr(io.StringIO()):
                code = probe.driver(args)
            self.assertEqual(code, 2)
            self.assertEqual(seen["at build"], ["keep.log"])
            self.assertEqual(sorted(p.name for p in out.iterdir()), ["keep.log"])
            self.assertEqual(seen["cleanup"], ["stale-lbl", "stale-lbl"])

    def test_bad_label_touches_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = types.SimpleNamespace(LABEL_RE=re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$"),
                                         cleanup=lambda label: self.fail("cleanup ran"),
                                         terminate_on_signals=lambda: None)
            args = argparse.Namespace(mode="memory", label="Bad_Label", go_bin=None, java_bin=None, strict=False)
            with mock.patch.dict(sys.modules, {"harness": fake}), mock.patch.object(probe, "REPO",
                                                                                   pathlib.Path(tmp)), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(probe.driver(args), 2)
            self.assertFalse((pathlib.Path(tmp) / "build").exists())


if __name__ == "__main__":
    unittest.main()
