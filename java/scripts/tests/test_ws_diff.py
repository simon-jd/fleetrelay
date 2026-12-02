"""Unit tests for ws-diff. No Docker and no listening ports: socketpair and recorded fixtures only."""
import contextlib
import hashlib
import io
import itertools
import json
import pathlib
import re
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

import scriptload

wsd = scriptload.script("ws-diff")
harness = wsd.harness

# Recorded from the Go gateway (ws-diff --sides go,go, build/ws-diff/p2-7-wsdbg/{data,strict-watch-1}.go.wire.txt).
GO_SNAPSHOT = (
    b'{"device_id":"","payload":{"devices":[{"device_id":"vacuum-floor-2","display_name":"vacuum-floor-2",'
    b'"adapter_type":"vacuum-sim","capabilities":["START_TASK","PAUSE_TASK","RESUME_TASK","RETURN_HOME",'
    b'"CANCEL_TASK","QUERY_STATE"],"last_seen_at":"2026-11-27T13:45:53.898572-08:00","state":"ONLINE"},'
    b'{"device_id":"wsd-data","display_name":"wsd-data","adapter_type":"vacuum-sim","capabilities":'
    b'["START_TASK","PAUSE_TASK"],"last_seen_at":"2026-11-27T13:45:59.71297-08:00","state":"OFFLINE"}]},'
    b'"schema_version":1,"type":"snapshot"}'
)
GO_LEASE = (
    b'{"device_id":"wsd-data","payload":{"lease":{"lease_id":"0365ea25-2043-40bf-a2f2-15df6a17f48b",'
    b'"device_id":"wsd-data","operator_id":"dev-operator","lease_epoch":1,'
    b'"expires_at":"2026-11-27T13:46:29.715885467-08:00","status":"ACTIVE"}},"schema_version":1,"type":"lease.changed"}'
)
GO_NUMBERS = (
    b'{"device_id":"wsd-data","payload":{"command_id":"8fefffb9-6820-4a55-98fa-bd02a2515567",'
    b'"idempotency_key":"wsd-data-numbers","operator_id":"dev-operator","device_id":"wsd-data","device_sequence":1,'
    b'"lease_id":"0365ea25-2043-40bf-a2f2-15df6a17f48b","lease_epoch":1,"command_type":"START_TASK",'
    b'"payload":{"a":0.12345678901234568,"b":1.5,"c":100,"d":0.0001},"delivery_policy":"QUEUE_UNTIL",'
    b'"expires_at":"2031-01-01T00:00:00.123+02:00","status":"PENDING_TRANSPORT",'
    b'"created_at":"2026-11-27T13:45:59.717618353-08:00","updated_at":"2026-11-27T13:45:59.717618353-08:00"},'
    b'"schema_version":1,"type":"command.status"}'
)
_STRICT_COMMON = (
    b'{"device_id":"wsd-strict-1","payload":{"command_id":"64b81538-71dd-4201-b0ab-3d2e882cf43d",'
    b'"idempotency_key":"wsd-strict-1","operator_id":"dev-operator","device_id":"wsd-strict-1","device_sequence":1,'
    b'"lease_id":"2691dba5-84a0-4f33-a3df-d778448f7690","lease_epoch":1,"command_type":"START_TASK",'
    b'"payload":{"note":"a\\u003cb \\u0026 c\\u003e \\u2028 caf\xc3\xa9 \\u2028 \xe2\x9c\x93"},"delivery_policy":"QUEUE_UNTIL",'
)
GO_STRICT_CREATE = _STRICT_COMMON + (
    b'"expires_at":"2026-11-27T23:46:08.123+02:00","status":"PENDING_TRANSPORT",'
    b'"created_at":"2026-11-27T13:46:02.591868157-08:00","updated_at":"2026-11-27T13:46:02.591868157-08:00"},'
    b'"schema_version":1,"type":"command.status"}'
)
GO_STRICT_EXPIRED = _STRICT_COMMON + (
    b'"expires_at":"2026-11-27T13:46:08.123-08:00","status":"EXPIRED",'
    b'"created_at":"2026-11-27T13:46:02.591868-08:00","updated_at":"2026-11-27T13:46:09.145893-08:00"},'
    b'"schema_version":1,"type":"command.status"}'
)
GO_STRICT_LEASE = (
    b'{"device_id":"wsd-strict-1","payload":{"lease":{"lease_id":"2691dba5-84a0-4f33-a3df-d778448f7690",'
    b'"device_id":"wsd-strict-1","operator_id":"dev-operator","lease_epoch":1,'
    b'"expires_at":"2026-11-27T13:46:32.58-08:00","status":"ACTIVE"}},"schema_version":1,"type":"lease.changed"}'
)
AUTHENTICATED = b'{"device_id":"","payload":{"operator_id":"dev-operator","role":"operator"},"schema_version":1,"type":"authenticated"}'
VIEWER = b'{"device_id":"","payload":{"operator_id":"dev-viewer","role":"viewer"},"schema_version":1,"type":"authenticated"}'
RECORDED_GO = (GO_SNAPSHOT, GO_LEASE, GO_NUMBERS, GO_STRICT_CREATE, GO_STRICT_EXPIRED)

ACCEPT = wsd.accept_value(wsd.KEY)
GO_101 = (
    "HTTP/1.1 101 Switching Protocols",
    [("Connection", "Upgrade"), ("Sec-Websocket-Accept", ACCEPT), ("Upgrade", "websocket"), ("Date", "Fri, 27 Nov 2026 21:00:00 GMT")],
)
JAVA_101 = (
    "HTTP/1.1 101 ",
    [("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Accept", ACCEPT), ("Date", "Fri, 27 Nov 2026 21:00:01 GMT")],
)
GO_403_BODY = b'request Origin "evil.test" is not authorized for Host "gw.test"\n'
GO_403 = (
    "HTTP/1.1 403 Forbidden",
    [("Content-Type", "text/plain; charset=utf-8"), ("X-Content-Type-Options", "nosniff"), ("Content-Length", "64")],
)

DATA = wsd.Session("fx-data", [])
BYE = wsd.Session("fx-bye", [], close=(4000, b"bye now"))
STRICT = wsd.Session("fx-strict", [], watch="strict")
DEVSIM = wsd.Session("fx-devsim", [], watch="devsim")
F28 = wsd.Session("fx-f28", [], kind="f28")
HTTP = wsd.Session("fx-http", [], kind="http")


def hs(spec, body=b""):
    return wsd.Handshake(spec[0], spec[1], body)


def side(name, payloads, close=("close", 1000, b""), handshake=GO_101, f28=None, body=b""):
    run = wsd.SideRun(name)
    run.handshake = hs(handshake, body)
    run.messages = [p if isinstance(p, wsd.Message) else wsd.Message(1, p) for p in payloads]
    run.close = close
    run.f28 = f28
    return run


def pair(go_payloads, java_payloads, session=DATA, **java_kw):
    close = ("close", session.close[0], session.close[1])
    go = side("go", go_payloads, close=close)
    java = side("java", java_payloads, close=java_kw.pop("close", close), handshake=java_kw.pop("handshake", JAVA_101), **java_kw)
    return wsd.compare_session(session, go, java, "diff")


def status_frame(cid, status, *, lease="L-1", device=b"wsd-x", seq=b"1", key=b"k-1",
                 expires=b"2031-01-01T00:00:00.123+02:00", ts=b"2026-11-27T13:45:59.717618353-08:00", payload=b"{}"):
    return (
        b'{"device_id":"' + device + b'","payload":{"command_id":"' + cid + b'","idempotency_key":"' + key
        + b'","operator_id":"dev-operator","device_id":"' + device + b'","device_sequence":' + seq
        + b',"lease_id":"' + lease.encode() + b'","lease_epoch":1,"command_type":"START_TASK","payload":' + payload
        + b',"delivery_policy":"QUEUE_UNTIL","expires_at":"' + expires + b'","status":"' + status.encode()
        + b'","created_at":"' + ts + b'","updated_at":"' + ts + b'"},"schema_version":1,"type":"command.status"}'
    )


def lease_frame(lease, device=b"wsd-x", expires=b"2026-11-27T13:46:29.715885467-08:00"):
    return (
        b'{"device_id":"' + device + b'","payload":{"lease":{"lease_id":"' + lease.encode() + b'","device_id":"' + device
        + b'","operator_id":"dev-operator","lease_epoch":1,"expires_at":"' + expires + b'","status":"ACTIVE"}},'
        b'"schema_version":1,"type":"lease.changed"}'
    )


def server_frame(op, payload, fin=True, rsv=0):
    head = bytes([(0x80 if fin else 0) | (rsv << 4) | op])
    n = len(payload)
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + n.to_bytes(2, "big")
    else:
        head += bytes([127]) + n.to_bytes(8, "big")
    return head + payload


def read_client_frame(sock):
    conn = wsd.BufConn(sock)
    conn.fill(2)
    b0, b1 = conn.buf[0], conn.buf[1]
    fin, rsv, op, payload = wsd.read_frame(conn)
    return b0, b1, fin, rsv, op, payload


def response_bytes(spec):
    return ("\r\n".join([spec[0]] + [f"{n}: {v}" for n, v in spec[1]]) + "\r\n\r\n").encode("iso-8859-1")


def close_frame(code, reason=b""):
    return server_frame(0x8, code.to_bytes(2, "big") + reason)


class FakeGateway(threading.Thread):
    """The server end of a socketpair: answers the upgrade request with handshake, then runs script.

    ("expect", op, payload) reads one client frame, which must be masked and equal; ("send", raw)
    writes raw bytes; ("eof",) ends the stream without a close frame. After the script the socket
    stays open and silent.
    """

    def __init__(self, sock, script, handshake):
        super().__init__(daemon=True)
        self.sock = sock
        self.script = script
        self.handshake = handshake
        self.got = []
        self.failures = []

    def run(self):
        try:
            _head, rest = wsd.read_headers(self.sock)
            self.sock.sendall(response_bytes(self.handshake))
            conn = wsd.BufConn(self.sock, rest)
            for item in self.script:
                if item[0] == "expect":
                    masked = []
                    _fin, _rsv, op, payload = wsd.read_frame(conn, masked=masked)
                    self.got.append((op, payload))
                    if masked != [op] or (op, payload) != (item[1], item[2]):
                        self.failures.append(f"want masked {item[1:]!r}, got masked={masked} {(op, payload)!r}")
                        return
                elif item[0] == "send":
                    self.sock.sendall(item[1])
                elif item[0] == "eof":
                    self.sock.shutdown(socket.SHUT_RDWR)
        except Exception as exc:  # reported by the test through failures
            self.failures.append(f"{type(exc).__name__}: {exc}")


F28_SESSION = next(s for s in wsd.SESSIONS if s.kind == "f28")
# Wire scripts for the F28 session as each gateway plays it (build/ws-diff/p2-7-diff/f28.*.wire.txt).
F28_PREFIX = [("expect", 0x1, wsd.AUTH_OP), ("send", server_frame(0x1, AUTHENTICATED)), ("expect", 0x1, wsd.F28_FRAME)]
GO_F28_EOF = F28_PREFIX + [("eof",)]
JAVA_F28_HEAD = F28_PREFIX + [("send", server_frame(0x1, wsd.F28_ERROR)), ("expect", 0x1, wsd.RESUME)]
JAVA_F28_OK = JAVA_F28_HEAD + [
    ("send", server_frame(0x1, wsd.SUBSCRIBE_FIRST)), ("expect", 0x8, b"\x03\xe8"), ("send", close_frame(1000)),
]
WRONG_F28_ERROR = wsd.F28_ERROR.replace(b"device_id is required", b"device_id is missing")


class FramerTest(unittest.TestCase):
    def setUp(self):
        self.a, self.b = socket.socketpair()
        self.a.settimeout(2)
        self.b.settimeout(2)

    def tearDown(self):
        self.a.close()
        self.b.close()

    def test_client_frames_are_masked_and_carry_fin_rsv_and_opcode(self):
        wsd.client_send_frame(self.a, 0x1, b"hello", fin=False, rsv=4)
        b0, b1, fin, rsv, op, payload = read_client_frame(self.b)
        self.assertEqual(b0, 0x41)
        self.assertTrue(b1 & 0x80)
        self.assertEqual((fin, rsv, op, payload), (False, 4, 1, b"hello"))
        for size, marker in ((200, 126), (70000, 127)):
            wsd.client_send_frame(self.a, 0x2, b"z" * size)
            raw = self.b.recv(2)
            self.assertEqual(raw[0], 0x82)
            self.assertEqual(raw[1], 0x80 | marker)
            ext = self.b.recv(2 if marker == 126 else 8)
            self.assertEqual(int.from_bytes(ext, "big"), size)
            mask = self.b.recv(4)
            data = bytearray()
            while len(data) < size:
                data.extend(self.b.recv(size - len(data)))
            self.assertEqual(bytes(data[i] ^ mask[i % 4] for i in range(size)), b"z" * size)
        wsd.client_send_close(self.a, 4000, b"bye now")
        b0, b1, fin, rsv, op, payload = read_client_frame(self.b)
        self.assertEqual((b0, op, payload), (0x88, 8, b"\x0f\xa0bye now"))
        self.assertTrue(b1 & 0x80)

    def test_read_frame_returns_the_rsv_bits(self):
        conn = wsd.BufConn(self.a)
        for rsv in range(8):
            self.b.sendall(server_frame(0x1, b"hi", rsv=rsv))
            self.assertEqual(wsd.read_frame(conn), (True, rsv, 1, b"hi"))
        self.b.sendall(bytes([0xC1, 0x02]) + b"ok")
        self.assertEqual(wsd.read_frame(conn), (True, 4, 1, b"ok"))
        big = b"y" * 70000
        self.b.sendall(server_frame(0x1, big))
        self.assertEqual(wsd.read_frame(conn)[3], big)

    def test_a_timeout_mid_frame_loses_no_bytes(self):
        conn = wsd.BufConn(self.a)
        frame = server_frame(0x1, b"x" * 300)
        self.b.sendall(frame[:5])
        self.a.settimeout(0.05)
        with self.assertRaises(socket.timeout):
            wsd.read_frame(conn)
        self.b.sendall(frame[5:])
        self.a.settimeout(2)
        self.assertEqual(wsd.read_frame(conn), (True, 0, 1, b"x" * 300))

    def test_a_timeout_between_fragments_keeps_the_fragments_read(self):
        conn = wsd.BufConn(self.a)
        self.b.sendall(server_frame(0x1, b'{"a":', fin=False) + server_frame(0x0, b"1,", fin=False, rsv=1))
        self.a.settimeout(0.05)
        with self.assertRaises(socket.timeout):
            wsd.read_message(conn)
        self.assertEqual((conn.msg_opcode, conn.msg_parts, conn.msg_rsvs), (1, [b'{"a":', b"1,"], [0, 1]))
        self.b.sendall(server_frame(0x9, b"p") + server_frame(0x0, b'"b":2}'))
        self.a.settimeout(2)
        self.assertEqual(wsd.read_message(conn), (1, b'{"a":1,"b":2}', [0, 1, 0]))
        self.assertEqual((conn.msg_opcode, conn.msg_parts, conn.msg_rsvs), (None, [], []))
        self.assertEqual(read_client_frame(self.b)[4:], (0xA, b"p"))
        self.b.sendall(server_frame(0x2, b"next"))
        self.assertEqual(wsd.read_message(conn), (2, b"next", [0]))

    def test_receive_continues_a_message_after_a_timeout(self):
        conn = wsd.BufConn(self.a)
        run = wsd.SideRun("go")
        ctx = wsd.Ctx({})
        self.b.sendall(server_frame(0x1, AUTHENTICATED[:40], fin=False))
        self.assertEqual(wsd.receive(run, conn, ctx, 0.05), "timeout")
        self.b.sendall(server_frame(0x0, AUTHENTICATED[40:]))
        msg = wsd.receive(run, conn, ctx, 2)
        self.assertIsInstance(msg, wsd.Message)
        self.assertEqual((msg.opcode, msg.payload, msg.rsvs), (1, AUTHENTICATED, [0, 0]))
        self.assertEqual((run.errors, run.close, [m.payload for m in run.messages]), ([], None, [AUTHENTICATED]))

    def test_masked_server_frames_are_recorded(self):
        conn = wsd.BufConn(self.a)
        run = wsd.SideRun("java")
        ctx = wsd.Ctx({})
        self.b.sendall(server_frame(0x1, AUTHENTICATED))
        self.assertEqual(wsd.receive(run, conn, ctx, 2).payload, AUTHENTICATED)
        self.assertEqual(run.masked_frames, [])
        # client_send_frame masks, so the "server" end sends masked frames with it.
        wsd.client_send_frame(self.b, 0x1, VIEWER)
        wsd.client_send_frame(self.b, 0x9, b"p")
        wsd.client_send_frame(self.b, 0x2, b"bin", fin=False)
        wsd.client_send_frame(self.b, 0x0, b"ary")
        wsd.client_send_close(self.b, 1000, b"")
        self.assertEqual(wsd.receive(run, conn, ctx, 2).payload, VIEWER)
        self.assertEqual(wsd.receive(run, conn, ctx, 2).payload, b"binary")
        self.assertEqual(wsd.receive(run, conn, ctx, 2), "close")
        self.assertEqual(run.masked_frames, [0x1, 0x9, 0x2, 0x0, 0x8])
        self.assertEqual(run.close, ("close", 1000, b""))
        self.assertEqual(wsd.rsv_problems(run), [f"java: server frames with MASK=1, opcodes {[1, 9, 2, 0, 8]}"])

    def test_a_masked_server_frame_with_an_all_zero_key_is_recorded(self):
        # MASK=1 with the key 00 00 00 00: the masked payload bytes equal the plain ones, but the frame is
        # still masked (RFC 6455 5.1), so it must be reported like any other masked server frame.
        zero = b"\x00\x00\x00\x00"
        self.assertLess(len(VIEWER), 126)
        conn = wsd.BufConn(self.a)
        run = wsd.SideRun("java")
        ctx = wsd.Ctx({})
        self.b.sendall(bytes([0x81, 0x80 | len(VIEWER)]) + zero + VIEWER)
        self.b.sendall(bytes([0x89, 0x81]) + zero + b"p")
        self.b.sendall(bytes([0x88, 0x82]) + zero + b"\x03\xe8")
        self.assertEqual(wsd.receive(run, conn, ctx, 2).payload, VIEWER)
        self.assertEqual(wsd.receive(run, conn, ctx, 2), "close")
        self.assertEqual(run.masked_frames, [0x1, 0x9, 0x8])
        self.assertEqual(run.close, ("close", 1000, b""))
        self.assertEqual(wsd.rsv_problems(run), [f"java: server frames with MASK=1, opcodes {[1, 9, 8]}"])
        masked = []
        self.b.sendall(bytes([0x82, 0x83]) + zero + b"bin")
        self.assertEqual(wsd.read_frame(conn, masked=masked), (True, 0, 2, b"bin"))
        self.assertEqual(masked, [0x2])
        go = side("go", [AUTHENTICATED])
        java = side("java", [AUTHENTICATED], handshake=JAVA_101)
        java.masked_frames = run.masked_frames
        self.assertEqual(wsd.compare_session(DATA, go, java, "diff"),
                         [f"java: server frames with MASK=1, opcodes {[1, 9, 8]}"])

    def test_read_message_reassembles_keeps_rsv_and_sends_a_masked_pong(self):
        conn = wsd.BufConn(self.a)
        self.b.sendall(
            server_frame(0x1, b"ab", fin=False) + server_frame(0x9, b"pp", rsv=0) + server_frame(0x0, b"cd", rsv=2)
        )
        control = []
        log = []
        self.assertEqual(wsd.read_message(conn, log, control), (1, b"abcd", [0, 2]))
        self.assertEqual(control, [0])
        self.assertEqual([d for d, _raw in log], ["<", "<", ">", "<"])
        b0, b1, fin, rsv, op, payload = read_client_frame(self.b)
        self.assertEqual((b0, op, payload), (0x8A, 0xA, b"pp"))
        self.assertTrue(b1 & 0x80, "the pong must be masked")
        self.b.sendall(server_frame(0x8, b"\x03\xe8"))
        with self.assertRaises(wsd.PeerClose) as caught:
            wsd.read_message(conn)
        self.assertEqual(wsd.close_parts(caught.exception.payload), (1000, b""))
        self.assertEqual(wsd.close_parts(b""), (1005, b""))
        self.b.close()
        with self.assertRaises(wsd.ConnectionClosed):
            wsd.read_message(conn)

    def test_handshake_reads_a_non_101_body_to_content_length(self):
        self.b.sendall(
            b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain; charset=utf-8\r\n"
            b"X-Content-Type-Options: nosniff\r\nContent-Length: 64\r\n\r\n" + GO_403_BODY + b"NEXT"
        )
        status, head, body, conn = wsd.client_handshake(
            self.a, "/ws", host="gw.test", origin="http://evil.test", extra_headers=("X-A: 1", "X-B: 2"),
        )
        self.assertEqual(status, "HTTP/1.1 403 Forbidden")
        self.assertEqual(body, GO_403_BODY)
        self.assertEqual(bytes(conn.buf), b"NEXT")
        self.assertEqual(
            wsd.header_list(head),
            [("Content-Type", "text/plain; charset=utf-8"), ("X-Content-Type-Options", "nosniff"), ("Content-Length", "64")],
        )
        self.assertEqual(wsd.parse_status("HTTP/1.1 403 "), ("HTTP/1.1", 403, ""))
        request = self.b.recv(4096).decode()
        lines = request.split("\r\n")
        self.assertEqual(lines[0], "GET /ws HTTP/1.1")
        self.assertEqual(lines[1], "Host: gw.test")
        self.assertIn("Origin: http://evil.test", lines)
        self.assertLess(lines.index("X-A: 1"), lines.index("X-B: 2"))
        self.assertTrue(request.endswith("\r\n\r\n"))

    def test_handshake_without_origin_keeps_bytes_after_a_101(self):
        self.b.sendall(
            b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nSec-Websocket-Accept: " + ACCEPT.encode()
            + b"\r\nUpgrade: websocket\r\n\r\n" + server_frame(0x1, AUTHENTICATED)
        )
        status, head, body, conn = wsd.client_handshake(self.a, "/ws", host="gw.test", origin=None)
        self.assertEqual((status, body), ("HTTP/1.1 101 Switching Protocols", b""))
        self.assertEqual(wsd.read_message(conn), (1, AUTHENTICATED, [0]))
        self.assertNotIn("Origin:", self.b.recv(4096).decode())
        self.assertEqual(wsd.side_handshake_problems("go", hs(GO_101)), [])

    def test_handshake_without_content_length_reads_to_eof(self):
        self.b.sendall(b"HTTP/1.1 400 \r\nConnection: close\r\n\r\nbad")
        self.b.shutdown(socket.SHUT_WR)
        _status, _head, body, _conn = wsd.client_handshake(self.a, "/ws", host="gw.test")
        self.assertEqual(body, b"bad")


class NormalizeTest(unittest.TestCase):
    def test_every_configured_key_is_in_a_recorded_go_frame_and_is_substituted(self):
        for key in wsd.NORMALIZED_ID_KEYS + wsd.NORMALIZED_TS_KEYS:
            hits = [f for f in RECORDED_GO if re.search(rb'[{,]"' + key.encode() + rb'":"', f)]
            self.assertTrue(hits, key)
            for frame in hits:
                out = wsd.Normalizer().normalize(frame)
                for value in re.findall(rb'[{,]"' + key.encode() + rb'":"([^"]*)"', out):
                    self.assertTrue(value.startswith(b"<ID#") or value.startswith(b"<TS>"), (key, value))
        lease = wsd.Normalizer().normalize(GO_LEASE)
        self.assertIn(b'"expires_at":"<TS>-08:00"', lease)
        self.assertIn(wsd.NORMALIZED_LEASE_TS_KEY.encode(), GO_LEASE)

    def test_ids_are_numbered_by_first_appearance_per_session(self):
        norm = wsd.Normalizer()
        self.assertIn(b'"lease_id":"<ID#1>"', norm.normalize(GO_LEASE))
        out = norm.normalize(GO_NUMBERS)
        self.assertIn(b'"command_id":"<ID#2>"', out)
        self.assertIn(b'"lease_id":"<ID#1>"', out)
        echo = b'{"device_id":"","payload":{"other":"8fefffb9-6820-4a55-98fa-bd02a2515567"},"schema_version":1,"type":"x"}'
        self.assertIn(b'"other":"<ID#2>"', norm.normalize(echo))
        fresh = wsd.Normalizer()
        self.assertIn(b'"command_id":"<ID#1>"', fresh.normalize(GO_NUMBERS))
        self.assertIn(b'"lease_id":"<ID#2>"', fresh.normalize(GO_LEASE))
        self.assertIn(b'"lease_id":""', wsd.Normalizer().normalize(b'{"payload":{"lease_id":""}}'))

    def test_timestamps_keep_their_offset_and_drop_the_fraction(self):
        norm = wsd.Normalizer()
        for value, want in (
            (b"2026-11-27T13:45:59.717618353-08:00", b"<TS>-08:00"),
            (b"2026-11-27T13:45:59Z", b"<TS>Z"),
            (b"2026-11-27T13:45:59.5+00:00", b"<TS>+00:00"),
            (b"2026-11-27T13:45:59.123+02:00", b"<TS>+02:00"),
            (b"not-a-time", b"not-a-time"),
            (b"2026-11-27 13:45:59Z", b"2026-11-27 13:45:59Z"),
        ):
            frame = b'{"payload":{"a":{"created_at":"' + value + b'"}}}'
            self.assertEqual(norm.normalize(frame), b'{"payload":{"a":{"created_at":"' + want + b'"}}}')
        self.assertNotEqual(
            norm.normalize(b'{"created_at":"2026-11-27T13:45:59Z"}'),
            norm.normalize(b'{"created_at":"2026-11-27T13:45:59+00:00"}'),
        )

    def test_a_timestamp_without_an_offset_is_kept_verbatim(self):
        # Rule 2: only an RFC 3339 value (Z or a +hh:mm / -hh:mm offset) becomes <TS><offset>. A value
        # without an offset is not substituted at all (never a bare <TS>), so it is compared byte for byte.
        for value in (b"2026-11-27T13:45:59.717618353", b"2026-11-27T13:45:59", b"2026-11-27T13:45:59.5"):
            self.assertIsNone(wsd.TS_VALUE_RE.match(value), value)
            for frame in (
                b'{"payload":{"a":{"created_at":"' + value + b'"}}}',
                b'{"payload":{"updated_at":"' + value + b'","last_seen_at":"' + value + b'"}}',
                b'{"payload":{"lease":{"expires_at":"' + value + b'"}}}',
            ):
                self.assertEqual(wsd.Normalizer().normalize(frame), frame)
        no_offset = b"2026-11-27T13:46:29.715885467"
        self.assertEqual(wsd.Normalizer().normalize(lease_frame("L-1", expires=no_offset)),
                         lease_frame("<ID#1>", expires=no_offset))
        self.assertEqual(wsd.Normalizer().normalize(status_frame(b"c1", "EXPIRED", ts=no_offset)),
                         status_frame(b"<ID#1>", "EXPIRED", lease="<ID#2>", ts=no_offset))
        # The cross-run report maps a command expires_at to <EXP> only when it has an offset.
        trace = wsd.cross_run_trace(side("go", [status_frame(b"c1", "PENDING_TRANSPORT", expires=b"2031-01-01T00:00:00.123")]), None)
        self.assertIn('"expires_at":"2031-01-01T00:00:00.123"', trace[0])
        self.assertNotIn("<EXP>", trace[0])

    def test_command_expires_at_and_client_fields_are_never_substituted(self):
        out = wsd.Normalizer().normalize(GO_NUMBERS)
        for kept in (
            b'"expires_at":"2031-01-01T00:00:00.123+02:00"', b'"idempotency_key":"wsd-data-numbers"',
            b'"device_id":"wsd-data"', b'"operator_id":"dev-operator"', b'"device_sequence":1', b'"lease_epoch":1',
            b'"payload":{"a":0.12345678901234568,"b":1.5,"c":100,"d":0.0001}',
        ):
            self.assertIn(kept, out)
        nested = b'{"payload":{"lease":{"x":{"expires_at":"2026-11-27T13:45:59Z"},"expires_at":"2026-11-27T13:45:59Z"}}}'
        self.assertEqual(
            wsd.Normalizer().normalize(nested),
            b'{"payload":{"lease":{"x":{"expires_at":"2026-11-27T13:45:59Z"},"expires_at":"<TS>Z"}}}',
        )
        escaped = b'{"payload":{"message":"control-api 400: {\\"created_at\\":\\"2026-11-27T13:45:59Z\\"}"}}'
        self.assertEqual(wsd.Normalizer().normalize(escaped), escaped)
        self.assertEqual(wsd.outside_lease_expires(GO_LEASE), [])
        self.assertEqual(len(wsd.outside_lease_expires(GO_NUMBERS)), 1)

    def test_classification_splits_watch_frames(self):
        msgs = wsd.classify([wsd.Message(1, p) for p in (GO_STRICT_LEASE, GO_STRICT_CREATE, VIEWER, GO_STRICT_EXPIRED)])
        self.assertEqual([m.stream for m in msgs], ["reply", "reply", "reply", "watch"])
        self.assertEqual(wsd.command_status_id(GO_STRICT_EXPIRED), b"64b81538-71dd-4201-b0ab-3d2e882cf43d")
        self.assertIsNone(wsd.command_status_id(GO_LEASE))
        self.assertEqual(wsd.frame_status(GO_STRICT_EXPIRED), "EXPIRED")
        self.assertTrue(wsd.reachable("PENDING_TRANSPORT", "SUCCEEDED"))
        self.assertFalse(wsd.reachable("SUCCEEDED", "DISPATCHED"))
        self.assertFalse(wsd.reachable("DISPATCHED", "EXPIRED"))

    def test_strict_expiry_is_now_plus_six_seconds_in_plus_two_with_a_fraction(self):
        self.assertEqual(wsd.strict_expiry(1795800000), b"2026-11-27T19:20:06.123+02:00")
        self.assertRegex(wsd.strict_expiry(), rb"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.123\+02:00$")


class CompareTest(unittest.TestCase):
    def base(self):
        return [AUTHENTICATED, GO_LEASE, GO_NUMBERS]

    def java_base(self):
        return [
            AUTHENTICATED,
            GO_LEASE.replace(b"0365ea25-2043-40bf-a2f2-15df6a17f48b", b"j-lease").replace(b"29.715885467", b"30.1"),
            GO_NUMBERS.replace(b"8fefffb9-6820-4a55-98fa-bd02a2515567", b"j-cmd")
            .replace(b"0365ea25-2043-40bf-a2f2-15df6a17f48b", b"j-lease").replace(b"59.717618353", b"58.9"),
        ]

    def assertDiff(self, problems, needle=None):
        self.assertTrue(problems, "a difference must be reported")
        if needle:
            self.assertIn(needle, " | ".join(problems))

    def test_equal_sessions_pass_with_other_ids_and_times(self):
        self.assertEqual(pair(self.base(), self.java_base()), [])
        self.assertEqual(pair(self.base(), self.java_base(), session=BYE), [])

    def test_one_byte_change(self):
        java = self.java_base()
        java[2] = java[2].replace(b'"b":1.5', b'"b":1.6')
        self.assertDiff(pair(self.base(), java), "reply 2")

    def test_reordered_keys(self):
        java = self.java_base()
        java[0] = b'{"device_id":"","payload":{"role":"operator","operator_id":"dev-operator"},"schema_version":1,"type":"authenticated"}'
        self.assertDiff(pair(self.base(), java), "reply 0")

    def test_30_vs_30_point_0(self):
        go = [status_frame(b"c1", "PENDING_TRANSPORT", payload=b'{"ttl":30}')]
        java = [status_frame(b"c2", "PENDING_TRANSPORT", payload=b'{"ttl":30.0}')]
        self.assertDiff(pair(go, java))

    def test_missing_and_extra_message(self):
        self.assertDiff(pair(self.base(), self.java_base()[:2]), "missing")
        self.assertDiff(pair(self.base(), self.java_base() + [AUTHENTICATED]), "missing")

    def test_close_code_and_reason(self):
        self.assertDiff(pair(self.base(), self.java_base(), close=("close", 1001, b"")), "close")
        self.assertDiff(pair(self.base(), self.java_base(), session=BYE, close=("close", 4000, b"bye")), "close")
        self.assertDiff(pair(self.base(), self.java_base(), close=("eof",)), "close")

    def test_status_device_sequence_and_device_id(self):
        for old, new in (
            (b'"status":"PENDING_TRANSPORT"', b'"status":"DISPATCHED"'),
            (b'"device_sequence":1', b'"device_sequence":2'),
            (b'{"device_id":"wsd-data"', b'{"device_id":"wsd-datb"'),
            (b'"idempotency_key":"wsd-data-numbers"', b'"idempotency_key":"wsd-data-numberz"'),
        ):
            java = self.java_base()
            java[2] = java[2].replace(old, new)
            self.assertDiff(pair(self.base(), java), "reply 2")

    def test_f28_pair(self):
        go = side("go", [AUTHENTICATED], close=("eof",), f28="eof")
        java = side("java", [AUTHENTICATED, wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST], handshake=JAVA_101, f28="accepted")
        self.assertEqual(wsd.compare_session(F28, go, java, "diff"), [])
        go.f28 = "accepted"
        self.assertDiff(wsd.compare_session(F28, go, java, "diff"), "1006")
        go.f28 = "close 1011 b''"
        self.assertDiff(wsd.compare_session(F28, go, java, "diff"), "1006")
        go.f28 = "eof"
        for closing in ("eof", "close 1011 b''", "error frame, then the following frame got eof"):
            java.f28 = closing
            self.assertDiff(wsd.compare_session(F28, go, java, "diff"), "accept the next frame")
        java.f28 = "eof"
        self.assertEqual(wsd.compare_session(F28, go, side("go2", [AUTHENTICATED], f28="eof"), "self"), [])

    def f28_runs(self, java_payloads, java_close=("close", 1000, b"")):
        go = side("go", [AUTHENTICATED], close=("eof",), f28="eof")
        java = side("java", java_payloads, close=java_close, handshake=JAVA_101, f28="accepted")
        return wsd.compare_session(F28, go, java, "diff")

    def test_f28_java_message_list_and_close_echo_are_exact(self):
        ok = [AUTHENTICATED, wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST]
        self.assertEqual(self.f28_runs(ok), [])
        for payloads in (
            ok + [wsd.SUBSCRIBE_FIRST],
            ok + [VIEWER],
            ok[:2],
            [AUTHENTICATED, wsd.F28_ERROR, wsd.F28_ERROR],
            [AUTHENTICATED, wsd.F28_ERROR, wsd.Message(2, wsd.SUBSCRIBE_FIRST)],
            [AUTHENTICATED, wsd.Message(2, wsd.F28_ERROR), wsd.SUBSCRIBE_FIRST],
        ):
            self.assertDiff(self.f28_runs(payloads), "java: F28 message list differs")
        for close in (("close", 1001, b""), ("close", 1000, b"x"), ("close", 1011, b""), ("timeout",), ("eof",)):
            self.assertDiff(self.f28_runs(ok, close), "java: F28 close")

    def test_f28_authenticate_replies_must_match(self):
        self.assertDiff(self.f28_runs([VIEWER, wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST]), "authenticate replies differ")
        go = side("go", [], close=("eof",), f28="eof")
        java = side("java", [wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST], handshake=JAVA_101, f28="accepted")
        self.assertDiff(wsd.compare_session(F28, go, java, "diff"), "authenticate replies differ")
        go2 = side("go2", [VIEWER], close=("eof",), f28="eof")
        self.assertDiff(wsd.compare_session(F28, side("go", [AUTHENTICATED], f28="eof"), go2, "self"),
                        "authenticate replies differ")

    def test_f28_go_side_has_only_the_authenticate_reply(self):
        go = side("go", [AUTHENTICATED, VIEWER], close=("eof",), f28="eof")
        java = side("java", [AUTHENTICATED, wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST], handshake=JAVA_101, f28="accepted")
        self.assertDiff(wsd.compare_session(F28, go, java, "diff"), "go: F28 session has 2 messages")
        go = side("go", [AUTHENTICATED], close=("eof",), f28="eof")
        go2 = side("go2", [AUTHENTICATED, wsd.F28_ERROR], close=("eof",), f28="eof")
        self.assertDiff(wsd.compare_session(F28, go, go2, "self"), "go2: F28 session has 2 messages")

    def test_mask_bit_on_a_server_frame(self):
        go = side("go", self.base())
        java = side("java", self.java_base(), handshake=JAVA_101)
        self.assertEqual(wsd.compare_session(DATA, go, java, "diff"), [])
        java.masked_frames = [0x1]
        self.assertDiff(wsd.compare_session(DATA, go, java, "diff"), "java: server frames with MASK=1")
        java.masked_frames = []
        go.masked_frames = [0x8]
        self.assertDiff(wsd.compare_session(DATA, go, java, "diff"), "go: server frames with MASK=1")
        f28_java = side("java", [AUTHENTICATED, wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST], handshake=JAVA_101, f28="accepted")
        f28_java.masked_frames = [0x1]
        self.assertDiff(wsd.compare_session(F28, side("go", [AUTHENTICATED], close=("eof",), f28="eof"), f28_java, "diff"),
                        "MASK=1")

    # Negative controls for comparison rules that the earlier mutation runs (b3, d1, d2, d3, d6, d8, d10-d14, a8)
    # did not cover.

    def test_go_close_must_echo_the_client_close_even_when_java_agrees(self):
        for close in (("timeout",), ("eof",), ("close", 1001, b"")):
            go = side("go", self.base(), close=close)
            java = side("java", self.java_base(), close=close, handshake=JAVA_101)
            problems = wsd.compare_session(DATA, go, java, "diff")
            self.assertDiff(problems, "go: close %r is not the echo" % (close,))

    def test_reply_opcode_is_compared(self):
        java = self.java_base()
        java[0] = wsd.Message(2, java[0])
        self.assertDiff(pair(self.base(), java), "reply 0")

    def test_type_values_are_not_normalized(self):
        java = self.java_base()
        java[0] = java[0].replace(b'"type":"authenticated"', b'"type":"error"')
        self.assertDiff(pair(self.base(), java), "reply 0")

    def test_devsim_frame_after_an_intermediate_terminal_status(self):
        go = [AUTHENTICATED] + [status_frame(b"c1", s) for s in ("PENDING_TRANSPORT", "DISPATCHED", "SUCCEEDED")]
        java = [AUTHENTICATED] + [status_frame(b"j1", s) for s in ("PENDING_TRANSPORT", "DISPATCHED", "ACK_TIMEOUT", "SUCCEEDED")]
        self.assertEqual(pair(go, java, session=DEVSIM), ["java: watch <ID#1> has a frame after terminal ACK_TIMEOUT"])

    def test_devsim_intermediate_frame_device_id(self):
        go = [AUTHENTICATED] + [status_frame(b"c1", s) for s in ("PENDING_TRANSPORT", "DISPATCHED", "SUCCEEDED")]
        java = [AUTHENTICATED, status_frame(b"j1", "PENDING_TRANSPORT"), status_frame(b"j1", "DISPATCHED", device=b"wsd-y"),
                status_frame(b"j1", "SUCCEEDED")]
        self.assertEqual(pair(go, java, session=DEVSIM), ["java: watch <ID#1> frame device_id wsd-y"])

    def test_devsim_watch_frames_without_a_create_echo(self):
        # Not reachable through compare_session (a watch frame needs an earlier reply for its id),
        # so the rule is driven directly.
        watches = {b"<ID#1>": [(1, status_frame(b"<ID#1>", "SUCCEEDED"))]}
        self.assertEqual(wsd.devsim_problems("java", {}, watches), ["java: watch frames for <ID#1> without a create echo"])

    def test_strict_watch_allows_exactly_one_command(self):
        def frames(c1, c2):
            return [AUTHENTICATED, lease_frame("L-1"),
                    status_frame(c1, "PENDING_TRANSPORT"), status_frame(c2, "PENDING_TRANSPORT", seq=b"2", key=b"k-2"),
                    status_frame(c1, "EXPIRED"), status_frame(c2, "EXPIRED", seq=b"2", key=b"k-2")]

        self.assertEqual(
            pair(frames(b"c1", b"c2"), frames(b"j1", b"j2"), session=STRICT),
            ["go: strict watch expects one command, got 2", "java: strict watch expects one command, got 2"],
        )
        self.assertEqual(wsd.strict_problems("java", {}, {}), ["java: strict watch expects one command, got 0"])

    def test_http_session_rejects_a_101(self):
        go = side("go", [])
        java = side("java", [], handshake=JAVA_101)
        self.assertEqual(wsd.compare_session(HTTP, go, java, "diff"), ["go: expected a rejection, got 101"])

    def test_handshake_header_values_are_case_sensitive(self):
        java_hs = (JAVA_101[0], [(n, "WebSocket" if n == "Upgrade" else v) for n, v in JAVA_101[1]])
        self.assertDiff(pair(self.base(), self.java_base(), handshake=java_hs), "headers")

    def test_handshake_protocol_is_compared(self):
        java_hs = ("HTTP/1.0 101 ", JAVA_101[1])
        self.assertEqual(pair(self.base(), self.java_base(), handshake=java_hs), ["protocol HTTP/1.1 vs HTTP/1.0"])

    def test_handshake_header_missing_on_java(self):
        java_hs = (JAVA_101[0], [(n, v) for n, v in JAVA_101[1] if n != "Connection"])
        self.assertEqual(
            pair(self.base(), self.java_base(), handshake=java_hs),
            ["headers: missing [('connection', 'Upgrade')] extra []"],
        )

    def test_run_errors_are_reported(self):
        go = side("go", self.base())
        java = side("java", self.java_base(), handshake=JAVA_101)
        java.errors = ["no reply within 10.0s to text frame 3"]
        self.assertEqual(wsd.compare_session(DATA, go, java, "diff"), ["java: no reply within 10.0s to text frame 3"])

    def test_expires_at_offsets_in_the_fixed_row(self):
        for other in (b"2030-12-31T22:00:00.123Z", b"2030-12-31T22:00:00.123+00:00"):
            java = self.java_base()
            java[2] = java[2].replace(b"2031-01-01T00:00:00.123+02:00", other)
            self.assertDiff(pair(self.base(), java), "reply 2")

    def strict_pair(self, java_create, java_expired):
        go = [AUTHENTICATED, GO_STRICT_LEASE, GO_STRICT_CREATE, GO_STRICT_EXPIRED]
        java = [AUTHENTICATED, GO_STRICT_LEASE, java_create, java_expired]
        return pair(go, java, session=STRICT)

    def test_strict_watch_offsets(self):
        self.assertEqual(self.strict_pair(GO_STRICT_CREATE, GO_STRICT_EXPIRED), [])
        for other in (b"2026-11-27T21:46:08.123Z", b"2026-11-27T21:46:08.123+00:00"):
            create = GO_STRICT_CREATE.replace(b"2026-11-27T23:46:08.123+02:00", other)
            self.assertDiff(self.strict_pair(create, GO_STRICT_EXPIRED), "reply 2")
            expired = GO_STRICT_EXPIRED.replace(b"2026-11-27T13:46:08.123-08:00", other)
            self.assertDiff(self.strict_pair(GO_STRICT_CREATE, expired), "watch streams differ")

    def test_get_sourced_minus_eight_vs_z(self):
        expired = GO_STRICT_EXPIRED.replace(b"2026-11-27T13:46:08.123-08:00", b"2026-11-27T21:46:08.123Z")
        self.assertDiff(self.strict_pair(GO_STRICT_CREATE, expired), "watch streams differ")

    def test_server_timestamp_z_vs_plus_zero(self):
        go = [status_frame(b"c1", "PENDING_TRANSPORT", ts=b"2026-11-27T21:45:59.7Z")]
        java = [status_frame(b"c2", "PENDING_TRANSPORT", ts=b"2026-11-27T21:45:59.7+00:00")]
        self.assertDiff(pair(go, java), "reply 0")
        java = [status_frame(b"c2", "PENDING_TRANSPORT", ts=b"2026-11-27T21:45:58.123456Z")]
        self.assertEqual(pair(go, java), [])

    def test_server_timestamp_without_an_offset_is_compared_verbatim(self):
        go = [status_frame(b"c1", "PENDING_TRANSPORT", ts=b"2026-11-27T21:45:59.7")]
        self.assertEqual(pair(go, [status_frame(b"c2", "PENDING_TRANSPORT", ts=b"2026-11-27T21:45:59.7")]), [])
        for other in (b"2026-11-27T21:45:58.123456", b"2026-11-27T21:45:59", b"2026-11-27T21:45:59.7Z"):
            java = [status_frame(b"c2", "PENDING_TRANSPORT", ts=other)]
            self.assertDiff(pair(go, java), "reply 0")
        lease_go = [lease_frame("la", expires=b"2026-11-27T13:46:29.715885467")]
        lease_java = [lease_frame("lj", expires=b"2026-11-27T13:46:30.1")]
        self.assertDiff(pair(lease_go, lease_java), "reply 0")

    def test_id_ordinal_swap(self):
        go = [lease_frame("la"), status_frame(b"ca", "PENDING_TRANSPORT", lease="la"),
              status_frame(b"cb", "PENDING_TRANSPORT", lease="la", seq=b"2", key=b"k-2"),
              status_frame(b"ca", "SUCCEEDED", lease="la")]
        java = [lease_frame("lj"), status_frame(b"ja", "PENDING_TRANSPORT", lease="lj"),
                status_frame(b"jb", "PENDING_TRANSPORT", lease="lj", seq=b"2", key=b"k-2"),
                status_frame(b"ja", "SUCCEEDED", lease="lj")]
        self.assertEqual(pair(go, java), [])
        java[3] = status_frame(b"jb", "SUCCEEDED", lease="lj")
        self.assertDiff(pair(go, java), "watch streams differ")

    def test_ten_vs_five_replacement_characters(self):
        frame = b'{"device_id":"%s","payload":{"message":"authenticate first"},"schema_version":1,"type":"error"}'
        ten = "\ufffd\ufffd\ufffdA\ufffd\ufffdB\ufffd\ufffd\ufffd\ufffd\ufffd".encode()
        five = "\ufffdA\ufffdB\ufffd\ufffd\ufffd".encode()
        self.assertEqual(ten.count("\ufffd".encode()), 10)
        self.assertDiff(pair([frame % ten], [frame % five]), "reply 0")

    def test_java_101_with_extension_or_protocol_header(self):
        for extra in (("Sec-WebSocket-Extensions", "permessage-deflate"), ("Sec-WebSocket-Protocol", "chat")):
            java_hs = (JAVA_101[0], JAVA_101[1] + [extra])
            problems = pair(self.base(), self.java_base(), handshake=java_hs)
            self.assertDiff(problems, extra[0].lower())

    def test_java_frame_with_rsv1(self):
        java = self.java_base()
        java[1] = wsd.Message(1, java[1], [4])
        self.assertDiff(pair(self.base(), java), "RSV")
        java[1] = wsd.Message(1, self.java_base()[1], [0, 4])
        self.assertDiff(pair(self.base(), java), "RSV")
        go = side("go", self.base())
        other = side("java", self.java_base(), handshake=JAVA_101)
        other.control_rsvs = [0, 1]
        self.assertDiff(wsd.compare_session(DATA, go, other, "diff"), "control frame")

    def test_403_rows(self):
        go = side("go", [], handshake=GO_403, body=GO_403_BODY)
        java_403 = ("HTTP/1.1 403 ", list(GO_403[1]))
        java = side("java", [], handshake=java_403, body=GO_403_BODY)
        self.assertEqual(wsd.compare_session(HTTP, go, java, "diff"), [])
        self.assertDiff(wsd.compare_session(HTTP, go, java, "self"), "reason phrase")
        ported = GO_403_BODY.replace(b'"gw.test"', b'"gw.test:8080"')
        java = side("java", [], handshake=("HTTP/1.1 403 ", [h if h[0] != "Content-Length" else ("Content-Length", "69") for h in GO_403[1]]), body=ported)
        self.assertDiff(wsd.compare_session(HTTP, go, java, "diff"), "body")
        java = side("java", [], handshake=(java_403[0], java_403[1] + [("Connection", "close")]), body=GO_403_BODY)
        self.assertDiff(wsd.compare_session(HTTP, go, java, "diff"), "headers")

    def test_header_allowlist(self):
        go400 = wsd.Handshake("HTTP/1.1 400 Bad Request", [("Sec-WebSocket-Version", "13")], b"x\n")
        java400 = wsd.Handshake("HTTP/1.1 400 ", [("sec-websocket-version", "13"), ("Connection", "close")], b"x\n")
        self.assertEqual(wsd.handshake_problems(go400, java400, allow_java=True), [])
        self.assertTrue(wsd.handshake_problems(go400, java400, allow_java=False))
        java400.headers.append(("Connection", "close"))
        self.assertTrue(wsd.handshake_problems(go400, java400, allow_java=True))
        self.assertEqual(wsd.handshake_problems(hs(GO_101), hs(JAVA_101), allow_java=True), [])
        bad = hs(("HTTP/1.1 101 Upgraded", JAVA_101[1]))
        self.assertDiff(wsd.handshake_problems(hs(GO_101), bad, allow_java=True), "reason phrase")
        wrong = hs((JAVA_101[0], [(n, "x" if n == "Sec-WebSocket-Accept" else v) for n, v in JAVA_101[1]]))
        self.assertDiff(wsd.side_handshake_problems("java", wrong), "Accept")

    def test_devsim_watch_rule(self):
        def frames(*statuses, cid=b"c1", device=b"wsd-x"):
            return [status_frame(cid, s, device=device) for s in statuses]

        go = [AUTHENTICATED] + frames("PENDING_TRANSPORT", "DISPATCHED", "SUCCEEDED")
        java = [AUTHENTICATED] + frames("PENDING_TRANSPORT", "SUCCEEDED", cid=b"j1")
        self.assertEqual(pair(go, java, session=DEVSIM), [])
        interleaved = [AUTHENTICATED, frames("PENDING_TRANSPORT", cid=b"j1")[0], VIEWER, frames("SUCCEEDED", cid=b"j1")[0]]
        go_order = [AUTHENTICATED] + frames("PENDING_TRANSPORT", "SUCCEEDED") + [VIEWER]
        self.assertEqual(pair(go_order, interleaved, session=DEVSIM), [])
        for bad, needle in (
            (frames("PENDING_TRANSPORT", "SUCCEEDED", "SUCCEEDED", cid=b"j1"), "repeats"),
            (frames("PENDING_TRANSPORT", "FAILED", cid=b"j1"), "terminal frames differ"),
            (frames("PENDING_TRANSPORT", "DISPATCHED", cid=b"j1"), "not UI-terminal"),
            (frames("PENDING_TRANSPORT", "SUCCEEDED", "DISPATCHED", cid=b"j1"), "lifecycle"),
            (frames("PENDING_TRANSPORT", cid=b"j1") + frames("DISPATCHED", "SUCCEEDED", cid=b"j1", device=b"wsd-y"), "device_id"),
        ):
            self.assertDiff(pair(go, [AUTHENTICATED] + bad, session=DEVSIM), needle)

    def test_strict_watch_status_rule(self):
        dispatched = GO_STRICT_EXPIRED.replace(b'"status":"EXPIRED"', b'"status":"DISPATCHED"')
        go = [AUTHENTICATED, GO_STRICT_LEASE, GO_STRICT_CREATE, dispatched, GO_STRICT_EXPIRED]
        self.assertDiff(pair(go, list(go), session=STRICT), "PENDING_TRANSPORT then EXPIRED")

    def test_cross_run_trace_uses_exp_and_the_run_device(self):
        def run_for(n, expires, get_expires):
            device = b"wsd-strict-%d" % n
            frames = [AUTHENTICATED, GO_STRICT_LEASE, GO_STRICT_CREATE, GO_STRICT_EXPIRED]
            frames = [f.replace(b"2026-11-27T23:46:08.123+02:00", expires)
                      .replace(b"2026-11-27T13:46:08.123-08:00", get_expires)
                      .replace(b'"wsd-strict-1"', b'"' + device + b'"') for f in frames]
            return wsd.cross_run_trace(side("go", frames), device)

        one = run_for(1, b"2026-11-27T23:46:08.123+02:00", b"2026-11-27T13:46:08.123-08:00")
        two = run_for(2, b"2026-11-27T23:47:30.123+02:00", b"2026-11-27T13:47:30.123-08:00")
        self.assertEqual(one, two)
        self.assertIn('"expires_at":"<EXP>3+02:00"', one[2])
        self.assertIn('"expires_at":"<TS>-08:00"', one[1])
        self.assertEqual(wsd.cross_run_problems({"go": [one, two]}), [])
        three = run_for(3, b"2026-11-27T21:48:30.123Z", b"2026-11-27T13:48:30.123-08:00")
        self.assertTrue(wsd.cross_run_problems({"go": [one, two, three]}))


FAST = {"CLOSE_TIMEOUT": 0.3, "REPLY_TIMEOUT": 1.0}


class F28StepTest(unittest.TestCase):
    """f28_step and receive over a socketpair; the gateway's bytes are written before the step runs."""

    def setUp(self):
        patcher = mock.patch.multiple(wsd, **FAST)
        patcher.start()
        self.addCleanup(patcher.stop)

    def step(self, *gateway_frames, eof=False):
        """(run, f28_step's return value, [(opcode, payload)] the client sent). A fresh socketpair each call."""
        client, gateway = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(gateway.close)
        client.settimeout(2)
        gateway.settimeout(2)
        gateway.sendall(b"".join(gateway_frames))
        if eof:
            gateway.shutdown(socket.SHUT_WR)
        run = wsd.SideRun("x")
        alive = wsd.f28_step(run, wsd.BufConn(client), wsd.Ctx({}))
        client.shutdown(socket.SHUT_WR)
        sent = []
        conn = wsd.BufConn(gateway)
        while True:
            try:
                sent.append(wsd.read_frame(conn)[2:])
            except wsd.ConnectionClosed:
                break
        return run, alive, sent

    def test_go_eof_without_a_close_frame(self):
        run, alive, sent = self.step(eof=True)
        self.assertEqual((run.f28, alive, run.close, run.messages), ("eof", False, ("eof",), []))
        self.assertEqual(sent, [(0x1, wsd.F28_FRAME)])

    def test_go_close_frame(self):
        run, alive, sent = self.step(close_frame(1011))
        self.assertEqual((run.f28, alive, run.close), ("close 1011 b''", False, ("close", 1011, b"")))
        self.assertEqual(sent, [(0x1, wsd.F28_FRAME)])

    def test_go_timeout(self):
        run, alive, sent = self.step()
        self.assertEqual((run.f28, alive, run.close), ("no frame and no close within 0.3s", True, None))
        self.assertEqual(sent, [(0x1, wsd.F28_FRAME)])

    def test_java_error_frame_then_the_answer_to_the_following_frame(self):
        run, alive, sent = self.step(server_frame(0x1, wsd.F28_ERROR), server_frame(0x1, wsd.SUBSCRIBE_FIRST))
        self.assertEqual((run.f28, alive, run.close), ("accepted", True, None))
        self.assertEqual([m.payload for m in run.messages], [wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST])
        self.assertEqual(sent, [(0x1, wsd.F28_FRAME), (0x1, wsd.RESUME)])

    def test_java_closing(self):
        run, alive, _sent = self.step(server_frame(0x1, wsd.F28_ERROR), close_frame(1011))
        self.assertEqual((run.f28, alive), ("error frame, then the following frame got close", False))
        run, alive, _sent = self.step(server_frame(0x1, wsd.F28_ERROR), eof=True)
        self.assertEqual((run.f28, alive), ("error frame, then the following frame got eof", False))

    def test_java_wrong_error_text(self):
        run, alive, sent = self.step(server_frame(0x1, WRONG_F28_ERROR), server_frame(0x1, wsd.SUBSCRIBE_FIRST))
        self.assertEqual((run.f28, alive), ("unexpected frame " + WRONG_F28_ERROR.decode(), True))
        self.assertEqual(sent, [(0x1, wsd.F28_FRAME)], "no following frame after a wrong error frame")

    def test_java_wrong_or_missing_answer_to_the_following_frame(self):
        run, alive, _sent = self.step(server_frame(0x1, wsd.F28_ERROR), server_frame(0x1, AUTHENTICATED))
        self.assertEqual((run.f28, alive), ("error frame, then the following frame got " + AUTHENTICATED.decode(), True))
        run, alive, _sent = self.step(server_frame(0x1, wsd.F28_ERROR))
        self.assertEqual((run.f28, alive), ("error frame, then the following frame got timeout", True))


class F28SessionTest(unittest.TestCase):
    """The F28 row of SESSIONS through drive_session against scripted gateways, then compare_session."""

    def setUp(self):
        patcher = mock.patch.multiple(wsd, **FAST)
        patcher.start()
        self.addCleanup(patcher.stop)

    def drive(self, name, script, handshake=GO_101):
        client, server_sock = socket.socketpair()
        client.settimeout(2)
        server_sock.settimeout(2)
        server = FakeGateway(server_sock, script, handshake)
        server.start()
        try:
            run = wsd.drive_session(wsd.SideRun(name), client, F28_SESSION, {})
            server.join(5)
        finally:
            client.close()
            server_sock.close()
        self.assertFalse(server.is_alive())
        self.assertEqual(server.failures, [])
        return run

    def go(self, script=GO_F28_EOF):
        return self.drive("go", script)

    def java(self, script):
        return self.drive("java", script, JAVA_101)

    def test_go_eof_and_java_answer_pass(self):
        go = self.go()
        java = self.java(JAVA_F28_OK)
        self.assertEqual((go.f28, go.close, [m.payload for m in go.messages]), ("eof", ("eof",), [AUTHENTICATED]))
        self.assertEqual((java.f28, java.close), ("accepted", ("close", 1000, b"")))
        self.assertEqual([m.payload for m in java.messages], [AUTHENTICATED, wsd.F28_ERROR, wsd.SUBSCRIBE_FIRST])
        self.assertEqual(wsd.compare_session(F28_SESSION, go, java, "diff"), [])
        self.assertEqual(wsd.compare_session(F28_SESSION, go, self.drive("go2", GO_F28_EOF), "self"), [])

    def test_go_close_frame_fails(self):
        go = self.go(F28_PREFIX + [("send", close_frame(1011))])
        self.assertEqual(go.f28, "close 1011 b''")
        problems = wsd.compare_session(F28_SESSION, go, self.java(JAVA_F28_OK), "diff")
        self.assertIn("go: F28 must end the connection without a close frame (1006), got \"close 1011 b''\"", problems)
        go = self.go(F28_PREFIX + [("send", close_frame(1000))])
        self.assertIn("1006", " ".join(wsd.compare_session(F28_SESSION, go, self.java(JAVA_F28_OK), "diff")))

    def test_go_timeout_fails(self):
        go = self.go(F28_PREFIX)
        self.assertEqual((go.f28, go.close), ("no frame and no close within 0.3s", ("timeout",)))
        self.assertIn("1006", " ".join(wsd.compare_session(F28_SESSION, go, self.java(JAVA_F28_OK), "diff")))

    def assertJavaFails(self, script, f28, needle):
        java = self.java(script)
        self.assertEqual(java.f28, f28)
        problems = wsd.compare_session(F28_SESSION, self.go(), java, "diff")
        self.assertIn(needle, " | ".join(problems))
        return java

    def test_java_closing_fails(self):
        self.assertJavaFails(F28_PREFIX + [("send", close_frame(1011))], "close 1011 b''", "accept the next frame")
        self.assertJavaFails(F28_PREFIX + [("eof",)], "eof", "accept the next frame")
        self.assertJavaFails(JAVA_F28_HEAD + [("send", close_frame(1000))],
                             "error frame, then the following frame got close", "accept the next frame")
        self.assertJavaFails(JAVA_F28_HEAD + [("eof",)], "error frame, then the following frame got eof", "accept the next frame")

    def test_java_wrong_error_text_fails(self):
        script = F28_PREFIX + [("send", server_frame(0x1, WRONG_F28_ERROR)), ("expect", 0x8, b"\x03\xe8"), ("send", close_frame(1000))]
        java = self.assertJavaFails(script, "unexpected frame " + WRONG_F28_ERROR.decode(), "accept the next frame")
        self.assertIn("java: F28 message list differs at 1",
                      " | ".join(wsd.compare_session(F28_SESSION, self.go(), java, "diff")))

    def test_java_wrong_answer_to_the_following_frame_fails(self):
        script = JAVA_F28_HEAD + [("send", server_frame(0x1, AUTHENTICATED)), ("expect", 0x8, b"\x03\xe8"), ("send", close_frame(1000))]
        self.assertJavaFails(script, "error frame, then the following frame got " + AUTHENTICATED.decode(), "accept the next frame")

    def test_java_tail_after_the_answer_is_exact(self):
        answer = JAVA_F28_HEAD + [("send", server_frame(0x1, wsd.SUBSCRIBE_FIRST)), ("expect", 0x8, b"\x03\xe8")]
        extra = answer + [("send", server_frame(0x1, wsd.SUBSCRIBE_FIRST) + close_frame(1000))]
        java = self.assertJavaFails(extra, "accepted", "java: F28 message list differs at 3 (4 messages, want 3)")
        self.assertEqual(java.close, ("close", 1000, b""))
        self.assertJavaFails(answer + [("send", close_frame(1011))], "accepted",
                             "java: F28 close ('close', 1011, b'') is not the echo of ('close', 1000, b'')")
        java = self.assertJavaFails(answer, "accepted", "java: F28 close ('timeout',) is not the echo")
        self.assertEqual(java.close, ("timeout",))
        binary = JAVA_F28_HEAD + [("send", server_frame(0x2, wsd.SUBSCRIBE_FIRST)), ("expect", 0x8, b"\x03\xe8"),
                                  ("send", close_frame(1000))]
        self.assertJavaFails(binary, "accepted", "java: F28 message list differs at 2")


class SessionTableTest(unittest.TestCase):
    def payloads(self, name):
        session = next(s for s in wsd.SESSIONS if s.name == name)
        return [(step[0], step[1]) for step in session.steps if step[0] in ("text", "binary")]

    def test_names_devices_and_closes(self):
        names = [s.name for s in wsd.SESSIONS]
        self.assertEqual(len(names), len(set(names)))
        devices = [d for s in wsd.SESSIONS for d in s.devices]
        self.assertEqual(len(devices), len(set(devices)))
        closes = [s.close for s in wsd.SESSIONS if s.kind == "ws"]
        self.assertEqual(closes.count((4000, b"bye now")), 1)
        self.assertEqual(len(closes) - 1, closes.count((1000, b"")))
        self.assertEqual(wsd.SESSIONS[-1].kind, "f28")
        self.assertEqual([s.name for s in wsd.SESSIONS if s.watch == "strict"], ["strict-watch-1", "strict-watch-2", "strict-watch-3"])
        self.assertEqual({s.name for s in wsd.SESSIONS if s.watch == "devsim"}, {"devsim-watch", "reauth-viewer-watch"})
        for session in wsd.SESSIONS:
            for step in session.steps:
                if step[0] in ("text", "binary"):
                    self.assertEqual(step[2], 1, (session.name, step))

    def test_decode_error_rows(self):
        rows = self.payloads("decode-errors")
        for sv in (b'"1"', b"1.0", b"1e0", b"1.5", b"-0", b"true", b"null"):
            self.assertIn(("text", b'{"schema_version":' + sv + b',"type":"resume"}'), rows)
        self.assertIn(("text", b""), rows)
        self.assertIn(("binary", b""), rows)
        self.assertIn(("text", b'{"schema_version":1,"message_id":5,"type":"resume"}'), rows)
        self.assertTrue(any(b"bogus" in p for _k, p in rows))
        fold = b"".join(p for _k, p in self.payloads("case-fold"))
        for needle in (b'"Token"', b'"TYPE"', "\u017fchema_version".encode(), "to\u212aen".encode(), b'"TOKEN"'):
            self.assertIn(needle, fold)

    def test_binary_and_order_rows(self):
        rows = self.payloads("binary")
        self.assertEqual(rows[0][0], "binary")
        self.assertIn(bytes.fromhex("F0908041E28242EDA080C0AF"), rows[0][1])
        self.assertIn(("binary", wsd.AUTH_OP), rows)
        self.assertIn(("binary", b"\xef\xbb\xbf" + wsd.RESUME), rows)
        for kind in ("text", "binary"):
            self.assertIn((kind, wsd.RESUME + b" {}"), rows)
            self.assertIn((kind, wsd.RESUME + b"x"), rows)
        order = self.payloads("order")
        self.assertEqual(order[0][1], wsd.RESUME)
        self.assertEqual(order[1][1], wsd.SUBSCRIBE)
        self.assertIn(b'"device_id":"vacuum-floor-2"', order[2][1])
        self.assertEqual(order[3][1], wsd.AUTH_OP)

    def test_data_deflate_and_origin_rows(self):
        data = b"".join(p for _k, p in self.payloads("data"))
        for needle in (b'"ttl_seconds":30.0', b"0.12345678901234567890", b"1.50", b"100.00", b"0.0001",
                       b"2031-01-01T00:00:00.123+02:00", b'"x' + b"x" * 20000):
            self.assertIn(needle, data)
        self.assertEqual(len(wsd.BLOB), 20480 + 11)
        html = b"".join(p for _k, p in self.payloads("html"))
        for needle in (b"<", b"&", "\u2028".encode(), "\u00e9".encode()):
            self.assertIn(needle, html)
        deflate = next(s for s in wsd.SESSIONS if s.name == "deflate")
        self.assertEqual(deflate.extra_headers, (
            "Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits",
            "Sec-WebSocket-Protocol: chat, superchat",
        ))
        absent = next(s for s in wsd.SESSIONS if s.name == "origin-absent")
        disallowed = next(s for s in wsd.SESSIONS if s.name == "origin-disallowed")
        self.assertIsNone(absent.origin)
        self.assertEqual((disallowed.origin, disallowed.kind), ("http://evil.test", "http"))
        self.assertEqual(wsd.HOST, "gw.test")
        self.assertEqual(wsd.F28_FRAME, b'{"schema_version":1,"type":"lease.acquire","device_id":"vacuum-floor-2","payload":null}')

    # Contract W1 rows (design-v3 7 "Sessions", kept by design-v4 8), pinned byte for byte. The literals
    # below are written out rather than built from the script's constants or helpers, so a change to
    # either fails here.
    OP_AUTH = b'{"schema_version":1,"message_id":"m-auth","type":"authenticate","payload":{"token":"dev-operator-token"}}'
    VIEWER_AUTH = b'{"schema_version":1,"type":"authenticate","payload":{"token":"dev-viewer-token"}}'
    WRONG_AUTH = b'{"schema_version":1,"type":"authenticate","payload":{"token":"wrong-token"}}'
    SUB = b'{"schema_version":1,"type":"subscribe"}'
    RES = b'{"schema_version":1,"type":"resume"}'
    SIM_LEASE = b'{"schema_version":1,"type":"lease.acquire","device_id":"vacuum-floor-2","payload":{}}'
    NUMBERS_BYTES = b'{"a":0.12345678901234567890,"b":1.50,"c":100.00,"d":0.0001}'

    @staticmethod
    def sim_command(key):
        return (
            b'{"schema_version":1,"message_id":"' + key + b'","type":"command.request","device_id":"vacuum-floor-2",'
            b'"payload":{"lease_id":"@LEASE@","idempotency_key":"' + key + b'","command_type":"PAUSE_TASK",'
            b'"payload":{},"delivery_policy":"REQUIRE_ONLINE","expires_at":"2031-01-01T00:00:00.123+02:00"}}'
        )

    def session(self, name):
        return next(s for s in wsd.SESSIONS if s.name == name)

    def assertPlainSession(self, name, steps, watch=None):
        session = self.session(name)
        self.assertEqual(session.steps, steps, name)
        self.assertEqual(
            (session.kind, session.watch, session.devices, session.origin, session.extra_headers, session.close,
             session.prepare, session.run_device),
            ("ws", watch, (), "http://localhost:3000", (), (1000, b""), None, None),
            name,
        )

    def test_numbers_are_the_four_contract_numbers_sent_unquoted(self):
        # design-v3 7 Data paths: command.request with 0.12345678901234567890, 1.50, 100.00, 0.0001 as JSON
        # numbers (the F30 float64 re-encoding row); quoted, they would be strings and test nothing.
        self.assertEqual(wsd.NUMBERS, self.NUMBERS_BYTES)
        for number in (b"0.12345678901234567890", b"1.50", b"100.00", b"0.0001"):
            self.assertIn(b":" + number, wsd.NUMBERS)
            self.assertNotIn(b'"' + number + b'"', wsd.NUMBERS)
        rows = [step for step in self.session("data").steps if b"wsd-data-numbers" in step[1]]
        self.assertEqual(rows, [(
            "text",
            b'{"schema_version":1,"message_id":"wsd-data-numbers","type":"command.request","device_id":"wsd-data",'
            b'"payload":{"lease_id":"@LEASE@","idempotency_key":"wsd-data-numbers","command_type":"START_TASK",'
            b'"payload":' + self.NUMBERS_BYTES + b',"delivery_policy":"QUEUE_UNTIL",'
            b'"expires_at":"2031-01-01T00:00:00.123+02:00"}}',
            1,
        )])
        self.assertEqual(self.session("data").devices, ("wsd-data",))

    def test_token_rows_are_exact(self):
        # Good, wrong and viewer tokens; a failed re-auth after which subscribe still snapshots.
        self.assertEqual((wsd.AUTH_OP, wsd.AUTH_VIEWER, wsd.AUTH_WRONG), (self.OP_AUTH, self.VIEWER_AUTH, self.WRONG_AUTH))
        self.assertPlainSession("auth-good", [("text", self.OP_AUTH, 1)])
        self.assertPlainSession("auth-wrong", [("text", self.WRONG_AUTH, 1), ("text", self.SUB, 1), ("text", self.RES, 1)])
        self.assertPlainSession("auth-viewer", [
            ("text", self.VIEWER_AUTH, 1), ("text", self.SUB, 1), ("text", self.SIM_LEASE, 1), ("text", self.RES, 1),
        ])
        self.assertPlainSession("reauth-failed", [("text", self.OP_AUTH, 1), ("text", self.WRONG_AUTH, 1), ("text", self.SUB, 1)])

    def test_devsim_watch_rows_are_exact(self):
        # A device-sim watch to terminal, and a re-auth to viewer during an operator watch: the watch still
        # reaches terminal, then a new command.request as viewer (Go: the control-api 403 error frame).
        self.assertPlainSession("devsim-watch", [
            ("text", self.OP_AUTH, 1),
            ("text", self.SIM_LEASE, 1),
            ("text", self.sim_command(b"wsd-devsim-1"), 1),
            ("watch", 20.0, 1.0),
        ], watch="devsim")
        self.assertPlainSession("reauth-viewer-watch", [
            ("text", self.OP_AUTH, 1),
            ("text", self.SIM_LEASE, 1),
            ("text", self.sim_command(b"wsd-reauth-1"), 1),
            ("text", self.VIEWER_AUTH, 1),
            ("watch", 20.0, 1.0),
            ("text", self.sim_command(b"wsd-reauth-2"), 1),
        ], watch="devsim")
        self.assertEqual(wsd.SIM_DEVICE, "vacuum-floor-2")


class CliTest(unittest.TestCase):
    def test_stack_labels_do_not_overlap(self):
        self.assertEqual(wsd.stack_labels("p2-7-x", wsd.SIDES["go,java"]), ["p2-7-x-go", "p2-7-x-java"])
        self.assertEqual(wsd.stack_labels("p2-7-x", wsd.SIDES["go,go"]), ["p2-7-x-go", "p2-7-x-go2"])
        self.assertFalse(harness.name_matches("frj-p2-7-x-java-pg", "p2-7-x-go"))
        self.assertFalse(harness.name_matches("frj-p2-7-x-go2-pg", "p2-7-x-go"))
        self.assertTrue(harness.name_matches("frj-p2-7-x-go-pg", "p2-7-x-go"))

    def test_bad_arguments_exit_before_any_stack(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(wsd.main(["--label", "p2-7-x", "--sides", "java,go"]), 2)
        self.assertIn("--sides", err.getvalue())
        with self.assertRaises(SystemExit):
            wsd.main(["--label", "Bad Label"])

    def test_labels_with_a_side_part_are_rejected_before_any_stack(self):
        self.assertEqual(wsd.SIDE_NAMES, {"go", "java", "go2"})
        for bad in ("x-go", "x-java", "x-go2", "p2-7-go-x", "x-java-y", "go", "java-x", "go2-x", "a--go"):
            self.assertIsNotNone(wsd.label_problem(bad), bad)
            with self.assertRaises(wsd.SetupError):
                wsd.stack_labels(bad, wsd.SIDES["go,java"])
            err = io.StringIO()
            with contextlib.redirect_stderr(err), mock.patch.object(wsd, "run") as run, \
                    mock.patch.object(wsd.harness, "terminate_on_signals") as signals:
                self.assertEqual(wsd.main(["--label", bad]), 2)
            run.assert_not_called()
            signals.assert_not_called()
            self.assertIn("--label", err.getvalue())
        for good in ("p2-7-diff", "p2-7-wsself", "x-gox", "x-ja", "gopher", "x-javax", "x-go3", "a" * 58):
            self.assertIsNone(wsd.label_problem(good), good)
        self.assertIn("too long", wsd.label_problem("a" * 59))
        self.assertIsNotNone(wsd.label_problem("Bad Label"))

    def test_accepted_labels_never_share_a_cleanup_prefix(self):
        # Without the rule: cleanup of run 'x' (stack 'x-go') would match run 'x-go' (stack 'x-go-go').
        self.assertTrue(harness.name_matches("frj-x-go-go-pg", "x-go"))
        parts = ("x", "y", "go", "java", "go2", "gox", "")
        labels = {"-".join(p) for n in (1, 2, 3) for p in itertools.product(parts, repeat=n)}
        accepted = sorted(l for l in labels if wsd.label_problem(l) is None)
        self.assertIn("x-y", accepted)
        self.assertNotIn("x-go-y", accepted)

        def stacks(label):
            return {s for sides in wsd.SIDES.values() for s in wsd.stack_labels(label, sides)}

        for one, other in itertools.permutations(accepted, 2):
            for mine in stacks(one):
                for theirs in stacks(other):
                    for resource in (f"frj-{theirs}", f"frj-{theirs}-pg", f"frj-{theirs}-net"):
                        self.assertFalse(harness.name_matches(resource, mine), (one, other, resource))


class SourceIdentityTest(unittest.TestCase):
    """meta.json git_dirty and java_artifact, against a throwaway git repository and a fake jar."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        exclude = self.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        exclude.write_text("java/\n")
        self.jar = self.root / wsd.JAVA_ARTIFACT
        self.jar.parent.mkdir(parents=True)
        self.jar.write_bytes(b"PK\x03\x04 fake boot jar")

    def test_dirty_flag_and_jar_hash(self):
        want_jar = {"path": "java/stream-gateway/target/stream-gateway.jar",
                    "sha256": hashlib.sha256(b"PK\x03\x04 fake boot jar").hexdigest()}
        self.assertEqual(wsd.source_identity(self.root, "diff"), {"git_dirty": False, "java_artifact": want_jar})
        self.assertEqual(wsd.source_identity(self.root, "self"), {"git_dirty": False, "java_artifact": None})
        (self.root / "edited.txt").write_text("uncommitted\n")
        self.assertTrue(wsd.source_identity(self.root, "self")["git_dirty"])
        self.assertTrue(wsd.git_dirty(self.root))
        self.jar.write_bytes(b"PK\x03\x04 rebuilt")
        self.assertEqual(wsd.source_identity(self.root, "diff")["java_artifact"]["sha256"],
                         hashlib.sha256(b"PK\x03\x04 rebuilt").hexdigest())
        self.jar.unlink()
        self.assertEqual(wsd.source_identity(self.root, "diff")["java_artifact"], {"path": wsd.JAVA_ARTIFACT, "sha256": None})

    def test_git_failure_is_a_setup_error(self):
        with tempfile.TemporaryDirectory() as plain:
            with self.assertRaises(wsd.SetupError):
                wsd.git_dirty(pathlib.Path(plain))

    def test_meta_records_the_dirty_flag_and_the_jar_hash(self):
        (self.root / "edited.txt").write_text("uncommitted\n")
        with mock.patch.object(wsd, "versions", return_value={"python": "x"}), \
                mock.patch.object(wsd.harness, "git_sha", return_value="e1ec7f2"):
            meta = wsd.build_meta(self.root, "p2-7-x", "diff", ("go", "java"), ["p2-7-x-go", "p2-7-x-java"], wsd.SESSIONS, None)
            self_meta = wsd.build_meta(self.root, "p2-7-x", "self", ("go", "go2"), ["p2-7-x-go", "p2-7-x-go2"], wsd.SESSIONS, None)
        self.assertEqual((meta["git_sha"], meta["git_dirty"]), ("e1ec7f2", True))
        self.assertEqual(meta["java_artifact"]["sha256"], hashlib.sha256(b"PK\x03\x04 fake boot jar").hexdigest())
        self.assertEqual((self_meta["git_dirty"], self_meta["java_artifact"]), (True, None))


class JavaArtifactRecheckTest(unittest.TestCase):
    """The jar is hashed again once the stacks are up and after the sessions (a fake jar under a temp root)."""

    FIRST = b"PK\x03\x04 fake boot jar"
    REBUILT = b"PK\x03\x04 rebuilt"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.jar = self.root / wsd.JAVA_ARTIFACT
        self.jar.parent.mkdir(parents=True)
        self.jar.write_bytes(self.FIRST)
        self.directory = self.root / "evidence"
        self.first = hashlib.sha256(self.FIRST).hexdigest()
        self.rebuilt = hashlib.sha256(self.REBUILT).hexdigest()

    def meta(self):
        return {"label": "p2-7-x", "java_artifact": {"path": wsd.JAVA_ARTIFACT, "sha256": self.first}}

    def written(self, directory=None):
        return json.loads(((directory or self.directory) / "meta.json").read_text())

    def test_an_unchanged_jar_records_every_hash(self):
        meta = self.meta()
        wsd.check_java_artifact(self.root, self.directory, meta, "after_up")
        self.assertEqual(self.written()["java_artifact"],
                         {"path": wsd.JAVA_ARTIFACT, "sha256": self.first, "sha256_after_up": self.first})
        wsd.check_java_artifact(self.root, self.directory, meta, "after_sessions")
        want = {"path": wsd.JAVA_ARTIFACT, "sha256": self.first, "sha256_after_up": self.first,
                "sha256_after_sessions": self.first}
        self.assertEqual(meta["java_artifact"], want)
        self.assertEqual(self.written(), {"label": "p2-7-x", "java_artifact": want})

    def test_a_rebuilt_jar_is_a_setup_error_and_meta_holds_both_hashes(self):
        for stage in ("after_up", "after_sessions"):
            self.jar.write_bytes(self.REBUILT)
            meta = self.meta()
            with self.assertRaises(wsd.SetupError) as caught:
                wsd.check_java_artifact(self.root, self.directory, meta, stage)
            message = str(caught.exception)
            self.assertIn(wsd.JAVA_ARTIFACT, message)
            self.assertIn(self.first, message)
            self.assertIn(self.rebuilt, message)
            self.assertIn(stage.replace("_", " "), message)
            self.assertEqual(self.written()["java_artifact"],
                             {"path": wsd.JAVA_ARTIFACT, "sha256": self.first, "sha256_" + stage: self.rebuilt})

    def test_a_missing_jar_is_a_change(self):
        self.jar.unlink()
        meta = self.meta()
        with self.assertRaises(wsd.SetupError):
            wsd.check_java_artifact(self.root, self.directory, meta, "after_sessions")
        self.assertEqual(self.written()["java_artifact"]["sha256_after_sessions"], None)
        # Missing before and after is no change (frstack up has already failed on a missing jar).
        meta = {"java_artifact": {"path": wsd.JAVA_ARTIFACT, "sha256": None}}
        wsd.check_java_artifact(self.root, self.directory, meta, "after_up")
        self.assertEqual(meta["java_artifact"]["sha256_after_up"], None)

    def test_no_java_side_is_never_checked(self):
        self.jar.write_bytes(self.REBUILT)
        meta = {"java_artifact": None}
        wsd.check_java_artifact(self.root, self.directory, meta, "after_up")
        self.assertEqual(meta, {"java_artifact": None})
        self.assertFalse((self.directory / "meta.json").exists())

    def run_main(self, sides="go,java", change=None):
        """main() for a partial auth-good run with frstack, the sessions and cleanup stubbed out.

        change is None, 'up' (the jar is rebuilt while the Java stack starts), 'every-up' (while any
        stack starts) or 'sessions' (while a session runs). Returns (exit code, meta.json, evidence
        directory, stderr, frstack.down mock).
        """
        def up(label, java="none"):
            if (change == "up" and java == "stream-gateway") or change == "every-up":
                self.jar.write_bytes(self.REBUILT)
            return 0

        def stack_info(side_name, label):
            return {"side": side_name, "label": label, "gateway": ("127.0.0.1", 9), "control": "http://127.0.0.1:9",
                    "java": []}

        def run_pair(stacks, session):
            if change == "sessions":
                self.jar.write_bytes(self.REBUILT)
            return {}, [side(s["side"], [AUTHENTICATED], handshake=JAVA_101 if s["side"] == "java" else GO_101)
                        for s in stacks]

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(wsd.harness, "REPO", self.root), \
                mock.patch.object(wsd.harness, "terminate_on_signals"), \
                mock.patch.object(wsd.harness, "git_sha", return_value="e1ec7f2"), \
                mock.patch.object(wsd.harness, "cleanup"), \
                mock.patch.object(wsd, "git_dirty", return_value=False), \
                mock.patch.object(wsd, "versions", return_value={"python": "x"}), \
                mock.patch.object(wsd.frstack, "up", side_effect=up), \
                mock.patch.object(wsd.frstack, "down") as down, \
                mock.patch.object(wsd, "stack_info", side_effect=stack_info), \
                mock.patch.object(wsd, "device_online", return_value=True), \
                mock.patch.object(wsd, "run_pair", side_effect=run_pair):
            code = wsd.main(["--label", "p2-7-x", "--sides", sides, "--only", "auth-good"])
        directory = self.root / "build" / "ws-diff" / "p2-7-x"
        return code, self.written(directory), directory, err.getvalue(), down

    def test_run_rechecks_the_jar_after_up_and_after_the_sessions(self):
        code, meta, directory, _err, down = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(meta["java_artifact"], {"path": wsd.JAVA_ARTIFACT, "sha256": self.first,
                                                 "sha256_after_up": self.first, "sha256_after_sessions": self.first})
        self.assertEqual(json.loads((directory / "result.json").read_text())["exit"], 0)
        self.assertEqual([c.args for c in down.call_args_list], [("p2-7-x-go",), ("p2-7-x-java",)])

    def test_run_exits_2_when_the_jar_changes_while_the_stacks_start(self):
        code, meta, directory, err, down = self.run_main(change="up")
        self.assertEqual(code, 2)
        self.assertEqual(meta["java_artifact"], {"path": wsd.JAVA_ARTIFACT, "sha256": self.first,
                                                 "sha256_after_up": self.rebuilt})
        self.assertIn("ws-diff: setup: " + wsd.JAVA_ARTIFACT + " changed during the run", err)
        self.assertFalse((directory / "result.json").exists())
        self.assertFalse((directory / "auth-good.go.wire.txt").exists(), "no session may run")
        self.assertEqual([c.args for c in down.call_args_list], [("p2-7-x-go",), ("p2-7-x-java",)])

    def test_run_exits_2_when_the_jar_changes_during_the_sessions(self):
        code, meta, directory, err, down = self.run_main(change="sessions")
        self.assertEqual(code, 2)
        self.assertEqual(meta["java_artifact"], {"path": wsd.JAVA_ARTIFACT, "sha256": self.first,
                                                 "sha256_after_up": self.first, "sha256_after_sessions": self.rebuilt})
        self.assertIn("after sessions", err)
        self.assertFalse((directory / "result.json").exists())
        self.assertTrue((directory / "auth-good.java.wire.txt").exists())
        self.assertEqual(len(down.call_args_list), 2)

    def test_self_check_does_not_hash_the_jar(self):
        code, meta, _directory, _err, _down = self.run_main(sides="go,go", change="every-up")
        self.assertEqual(self.jar.read_bytes(), self.REBUILT)
        self.assertEqual((code, meta["java_artifact"]), (0, None))


if __name__ == "__main__":
    unittest.main()
