"""Unit tests for wsprobe-diff. They do not bind port 13000 and they do not start Docker."""
import os
import socket
import tempfile
import threading
import unittest

import fcntl

import scriptload

diff = scriptload.script("wsprobe-diff")


def _run(code, stdout=b"", stderr=b"", frames=None, origin=diff.ORIGIN, error=None):
    return diff.Run(code, stdout, stderr, [] if frames is None else frames, origin, error)


class CompareTest(unittest.TestCase):
    def test_every_scenario_has_an_exit_and_an_allowed_stderr(self):
        self.assertEqual(
            diff.SCENARIOS,
            (
                "success",
                "unexpected-type",
                "server-close",
                "error-frame",
                "missing-lease",
                "empty-lease",
                "missing-command",
                "empty-command",
                "followup",
                "invalid-json",
                "too-big",
                "dial-403",
                "timeout",
            ),
        )
        self.assertEqual(set(diff.PHRASES), set(diff.SCENARIOS) - {"success", "followup"})
        self.assertEqual(len(diff.TOO_BIG), 32769)
        self.assertIn(b'"lease_id":""', diff.EMPTY_LEASE)
        self.assertNotIn(b"lease-e2e-1", diff.EMPTY_LEASE)
        self.assertIn(b'"command_id":""', diff.EMPTY_COMMAND)
        self.assertEqual(diff.TOO_BIG_CLOSE, b"CLOSE:\x03\xf1read limited at 32769 bytes")
        for scenario in diff.SCENARIOS:
            self.assertIn(scenario, diff.EXPECTED_EXIT)
            self.assertIn(scenario, diff.ALLOWED_STDERR)
            self.assertTrue(diff.ALLOWED_STDERR[scenario])

    def test_clock_fields_are_the_only_allowed_frame_difference(self):
        base = (
            b'{"schema_version":1,"message_id":"e2e-4","type":"command.request","device_id":"vacuum-floor-3",'
            b'"payload":{"command_type":"PAUSE_TASK","delivery_policy":"REQUIRE_ONLINE",'
            b'"expires_at":"2026-11-26T01:03:03.123456789Z","idempotency_key":"ws-e2e-1795654923000000000",'
            b'"lease_id":"lease-e2e-1","payload":{"source":"ws-e2e"}}}'
        )
        other = base.replace(b"2026-11-26T01:03:03.123456789Z", b"2026-11-26T01:03:04.5Z")
        other = other.replace(b"1795654923000000000", b"9")
        self.assertEqual(diff.normalize_frames([base]), diff.normalize_frames([other]))
        auth = b'{"schema_version":1,"message_id":"e2e-1","type":"authenticate","payload":{"token":"dev-operator-token"}}'
        self.assertEqual(diff.normalize_frames([auth, base]), diff.normalize_frames([auth, other]))
        trailing = base.replace(b"2026-11-26T01:03:03.123456789Z", b"2026-11-26T01:03:03.10Z")
        with self.assertRaises(diff.CompareError):
            diff.normalize_frames([trailing])
        shifted = base.replace(b'"lease_id":"lease-e2e-1"', b'"lease_id":"other"')
        self.assertNotEqual(diff.normalize_frames([base]), diff.normalize_frames([shifted]))

    def test_stdout_exit_origin_and_stderr_rules(self):
        frame = b'{"type":"authenticate"}'
        go = _run(0, b"ok\n", b"", [frame])
        java = _run(0, b"ok\n", b"", [frame])
        self.assertIsNone(diff.problems("success", go, java))

        java.stdout = b"no\n"
        self.assertIn("stdout differs", diff.problems("success", go, java))
        java.stdout = b"ok\n"
        java.stderr = b"noise\n"
        self.assertIn("success stderr must be empty", diff.problems("success", go, java))

        bad = _run(2, b"ws type=whoops device= payload={}\n", b"panic: missing authenticated response\n\ngoroutine 1\n", [frame])
        good = _run(2, b"ws type=whoops device= payload={}\n", b"missing authenticated response\n", [frame])
        self.assertIsNone(diff.problems("unexpected-type", bad, good))
        good.stderr = b"other\n"
        self.assertIn("missing authenticated response", diff.problems("unexpected-type", bad, good))

        err_go = _run(2, b"line\n", b"panic: missing snapshot response\n", [frame, frame])
        err_java = _run(2, b"line\n", b"missing snapshot response\n", [frame, frame])
        self.assertIsNone(diff.problems("error-frame", err_go, err_java))

        close_go = _run(2, b"", b'panic: failed to get reader: received close frame: status = StatusGoingAway and reason = "server close"\n', [frame])
        close_java = _run(2, b"", b'received close frame: status = StatusGoingAway and reason = "server close"\n', [frame])
        self.assertIsNone(diff.problems("server-close", close_go, close_java))
        close_java.stderr = b"reset by peer\n"
        self.assertIn("received close frame", diff.problems("server-close", close_go, close_java))

        timeout_go = _run(2, b"", b"panic: failed to get reader: context deadline exceeded\n", [frame])
        timeout_java = _run(2, b"", b"context deadline exceeded\n", [frame])
        self.assertIsNone(diff.problems("timeout", timeout_go, timeout_java))
        timeout_java.stderr = b"read tcp: connection reset\n"
        self.assertIn("context deadline exceeded", diff.problems("timeout", timeout_go, timeout_java))
        timeout_java.stderr = b"context deadline exceeded\n"
        timeout_java.stdout = b"x"
        self.assertIsNotNone(diff.problems("timeout", timeout_go, timeout_java))
        timeout_java.stdout = b""
        timeout_go.code = 0
        self.assertIn("exit", diff.problems("timeout", timeout_go, timeout_java))

    def test_a_missing_close_echo_fails_the_compare(self):
        auth = b'{"type":"authenticate"}'
        echoed = diff.close_marker(1001, "server close")
        go = _run(2, b"", b"panic: received close frame: status = StatusGoingAway\n", [auth, echoed])
        java = _run(2, b"", b"received close frame: status = StatusGoingAway\n", [auth])
        self.assertIn("frames differ", diff.problems("server-close", go, java))
        java.frames = [auth, echoed]
        self.assertIsNone(diff.problems("server-close", go, java))
        java.frames = [auth, diff.close_marker(1001, "other")]
        self.assertIn("frames differ", diff.problems("server-close", go, java))

    def test_too_big_allows_only_the_jdk_refused_1009_close(self):
        auth = b'{"type":"authenticate"}'
        go = _run(
            2,
            b"",
            b"panic: websocket: message too big: read limited at 32769 bytes\n",
            [auth, diff.TOO_BIG_CLOSE],
        )
        java = _run(2, b"", b"websocket: message too big\n", [auth])
        self.assertIsNone(diff.problems("too-big", go, java))
        java.frames = [auth, diff.TOO_BIG_CLOSE]
        self.assertIsNone(diff.problems("too-big", go, java))
        java.frames = [auth, b"CLOSE:\x03\xe8"]
        self.assertIn("frames differ", diff.problems("too-big", go, java))
        java.frames = [auth]
        java.stderr = b"reset\n"
        self.assertIn("message too big", diff.problems("too-big", go, java))

    def test_new_exit_paths_use_their_phrases(self):
        auth = b'{"type":"authenticate"}'
        cases = (
            ("missing-lease", 2, b"panic: missing lease.changed response\n", b"missing lease.changed response\n"),
            ("empty-lease", 2, b"panic: empty lease id\n", b"empty lease id\n"),
            ("missing-command", 2, b"panic: missing command.status response\n", b"missing command.status response\n"),
            ("empty-command", 2, b"panic: empty command id\n", b"empty command id\n"),
            ("invalid-json", 2, b"panic: invalid character 'j' after top-level value\n", b"invalid character 'j' after top-level value\n"),
            ("dial-403", 2, b"panic: failed to WebSocket dial: expected handshake response status code 101 but got 403\n", b'failed to WebSocket dial: Get "http://127.0.0.1:13000/ws": dial java.net.http.WebSocketHandshakeException\n'),
        )
        for scenario, code, go_err, java_err in cases:
            frames = [] if scenario == "dial-403" else [auth]
            self.assertIsNone(diff.problems(scenario, _run(code, b"line\n", go_err, frames), _run(code, b"line\n", java_err, frames)))
        follow = _run(0, b"ws_terminal_status=FAILED\n", b"", [auth])
        self.assertIsNone(diff.problems("followup", follow, _run(0, b"ws_terminal_status=FAILED\n", b"", [auth])))
        noisy = _run(0, b"ws_terminal_status=FAILED\n", b"noise\n", [auth])
        self.assertIn("followup stderr must be empty", diff.problems("followup", follow, noisy))

    def test_busy_port_message_names_the_lock(self):
        text = diff.port_busy_message(13000)
        self.assertIn("127.0.0.1:13000", text)
        self.assertIn("/tmp/frj-wsprobe-13000.lock", text)
        self.assertIn("refusing to bind", text)

    def test_bind_fails_when_that_port_is_taken(self):
        held = diff.bind_listen(0)
        try:
            port = held.getsockname()[1]
            self.assertNotEqual(port, 13000)
            with self.assertRaises(diff.PortBusy):
                diff.bind_listen(port)
        finally:
            held.close()

    def test_lock_is_exclusive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "lock")
            held = diff.acquire_lock(path)
            try:
                other = open(path, "a+")
                try:
                    with self.assertRaises(BlockingIOError):
                        fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                finally:
                    other.close()
            finally:
                fcntl.flock(held.fileno(), fcntl.LOCK_UN)
                held.close()


class StackHelpersTest(unittest.TestCase):
    def test_gateway_ws_url_and_floor3_env(self):
        self.assertEqual(
            diff.gateway_ws_url({"stream-gateway": "http://127.0.0.1:1234"}),
            "ws://127.0.0.1:1234/ws",
        )
        with self.assertRaises(diff.SetupError):
            diff.gateway_ws_url({"stream-gateway": "https://127.0.0.1:1"})
        env = diff.floor3_env(
            {"DEVICE_ID": "nope", "ADAPTER_DELAY_MS": "10000", "PATH": "/usr/bin", "DEV_OPERATOR_TOKEN": "x"},
            "127.0.0.1:9",
        )
        self.assertEqual(env["DEVICE_ID"], "vacuum-floor-3")
        self.assertEqual(env["GATEWAY_GRPC_ADDR"], "127.0.0.1:9")
        self.assertNotIn("ADAPTER_DELAY_MS", env)
        self.assertNotIn("DEV_OPERATOR_TOKEN", env)
        self.assertEqual(env["PATH"], "/usr/bin")


class ScriptedServerTest(unittest.TestCase):
    def _serve(self, scenario, box):
        listener = diff.bind_listen(0)
        box["port"] = listener.getsockname()[1]
        box["ready"].set()
        conn = None
        try:
            listener.settimeout(5)
            conn, _ = listener.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.settimeout(5)
            wrapped, origin = diff.accept_handshake(conn)
            box["origin"] = origin
            wrapped.settimeout(5)
            box["frames"] = diff.play(wrapped, scenario)
        except Exception as exc:
            box["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if conn is not None:
                conn.close()
            listener.close()

    def _client(self, scenario):
        box = {"ready": threading.Event()}
        thread = threading.Thread(target=self._serve, args=(scenario, box), daemon=True)
        thread.start()
        self.assertTrue(box["ready"].wait(5))
        client = socket.create_connection(("127.0.0.1", box["port"]), 5)
        client.settimeout(5)
        return box, thread, client

    def test_unexpected_type_records_the_unmasked_frame(self):
        box, thread, client = self._client("unexpected-type")
        try:
            diff.client_handshake(client, "/ws", "http://localhost:3000")
            sent = b'{"schema_version":1,"message_id":"e2e-1","type":"authenticate","payload":{"token":"dev-operator-token"}}'
            diff.client_send_text(client, sent)
            reply = diff.read_message(client)
            self.assertEqual(reply, diff.WHOOPS)
            client.close()
            thread.join(5)
        finally:
            client.close()
        self.assertNotIn("error", box, box.get("error"))
        self.assertEqual(box["origin"], "http://localhost:3000")
        self.assertEqual(box["frames"], [sent])

    def test_success_path_replies_in_order(self):
        box, thread, client = self._client("success")
        sent = [
            b'{"n":1}',
            b'{"n":2}',
            b'{"n":3}',
            b'{"n":4,"type":"command.request"}',
        ]
        try:
            diff.client_handshake(client, "/ws", "http://localhost:3000")
            for frame in sent:
                diff.client_send_text(client, frame)
            replies = [diff.read_message(client) for _ in range(6)]
            client.close()
            thread.join(5)
        finally:
            client.close()
        self.assertNotIn("error", box, box.get("error"))
        self.assertEqual(box["frames"], sent)
        self.assertEqual(replies, [
            diff.AUTHENTICATED, diff.SNAPSHOT, diff.LEASE, diff.ACCEPTED, diff.SKIP, diff.SUCCEEDED,
        ])

    def test_server_close_records_the_client_echo(self):
        box, thread, client = self._client("server-close")
        sent = b'{"n":1}'
        try:
            diff.client_handshake(client, "/ws", "http://localhost:3000")
            diff.client_send_text(client, sent)
            with self.assertRaises(diff.PeerClose):
                diff.read_message(client)
            diff.client_send_close(client, 1001, "server close")
            client.close()
            thread.join(5)
        finally:
            client.close()
        self.assertNotIn("error", box, box.get("error"))
        self.assertEqual(box["frames"], [sent, diff.close_marker(1001, "server close")])


if __name__ == "__main__":
    unittest.main()
