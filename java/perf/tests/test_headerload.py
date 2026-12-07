"""Header load client against a local test server on an ephemeral loopback port (no Docker)."""
import os
import socket
import threading
import time
import unittest

import scriptload

headerload = scriptload.load("headerload", os.path.join(scriptload.PERF, "headerload.py"))


class Server:
    """Accepts connections; behaviour: 'hold' reads and never answers, 'answer' answers each complete head with
    200 and keeps the connection, 'close' closes after reading, 'reject' answers 431 and closes, 'reject-open'
    answers 431 to the first bytes and keeps the connection open."""

    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(256)
        self.port = self.listener.getsockname()[1]
        self.received = {}
        self.conns = []
        self.stop = False
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        self.listener.settimeout(0.1)
        while not self.stop:
            try:
                conn, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.conns.append(conn)
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        data = b""
        conn.settimeout(0.1)
        while not self.stop:
            try:
                chunk = conn.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            data += chunk
            self.received[id(conn)] = len(data)
            if self.behaviour == "close" and len(data) >= 1000:
                conn.close()
                return
            if self.behaviour == "reject":
                conn.sendall(b"HTTP/1.1 431 Request Header Fields Too Large\r\nContent-Length: 0\r\n\r\n")
                conn.close()
                return
            if self.behaviour == "reject-open" and self.received[id(conn)] == len(chunk):
                conn.sendall(b"HTTP/1.1 431 Request Header Fields Too Large\r\nContent-Length: 0\r\n\r\n")
            if self.behaviour == "answer" and data.endswith(b"\r\n\r\n"):
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
                data = b""

    def close(self):
        self.stop = True
        self.listener.close()
        for conn in self.conns:
            try:
                conn.close()
            except OSError:
                pass
        self.thread.join(timeout=2)


class HeadTest(unittest.TestCase):
    def test_head_is_exactly_the_size_and_ends_as_the_mode_says(self):
        # Fails when a head is not exactly the requested size, a partial head ends the request, or the 64 KiB limit
        # and the minimum are not enforced.
        for size in (200, 4096, 65536):
            partial = headerload.request_head(size)
            complete = headerload.request_head(size, complete=True)
            self.assertEqual((len(partial), len(complete)), (size, size))
            self.assertFalse(partial.endswith(b"\r\n\r\n"))
            self.assertTrue(partial.endswith(b"a\r\n"))
            self.assertTrue(complete.endswith(b"a\r\n\r\n"))
            self.assertTrue(partial.startswith(b"GET /healthz HTTP/1.1\r\nHost: "))
        with self.assertRaises(ValueError):
            headerload.request_head(65537)
        with self.assertRaises(ValueError):
            headerload.request_head(40)


class LoadTest(unittest.TestCase):
    def serve(self, behaviour):
        server = Server(behaviour)
        self.addCleanup(server.close)
        return server

    def test_partial_heads_held_open(self):
        # Fails when a connection is not opened, its head not fully sent, or a still-open connection is not counted.
        server = self.serve("hold")
        result = headerload.run("127.0.0.1", server.port, 10, 2048, mode="partial", hold_s=0.5)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["opened"], result["still_open"], result["closed_by_server"]), (10, 10, 0))
        self.assertTrue(all(r["sent"] == 2048 for r in result["records"]))
        deadline = time.monotonic() + 2
        while sum(server.received.values()) < 10 * 2048 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(sum(server.received.values()), 10 * 2048)

    def test_complete_heads_are_answered_and_stay_open(self):
        # Fails when an answered keep-alive connection is not recorded with its status, or the run fails it.
        server = self.serve("answer")
        result = headerload.run("127.0.0.1", server.port, 5, 1024, mode="complete", hold_s=0.5)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["answered"], 5)
        self.assertEqual(result["statuses"], ["HTTP/1.1 200 OK"])

    def test_server_closes_or_rejects(self):
        # Fails when a connection the server closed, or a 431 answer, is reported as held.
        server = self.serve("close")
        result = headerload.run("127.0.0.1", server.port, 3, 4096, hold_s=1.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["closed_by_server"], 3)
        self.assertTrue(all(r["closed_at_s"] is not None for r in result["records"]))
        server = self.serve("reject")
        result = headerload.run("127.0.0.1", server.port, 2, 4096, hold_s=1.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["statuses"], ["HTTP/1.1 431 Request Header Fields Too Large"])

    def test_partial_head_answered_without_a_close_fails(self):
        # Review V1-2: fails when, in partial mode, a server that answers (431) but keeps the connection open lets
        # the run pass: an answered partial head is no longer in header parsing.
        server = self.serve("reject-open")
        result = headerload.run("127.0.0.1", server.port, 3, 4096, mode="partial", hold_s=0.5)
        self.assertEqual((result["still_open"], result["closed_by_server"]), (3, 0))
        self.assertEqual(result["answered"], 3)
        self.assertEqual(result["statuses"], ["HTTP/1.1 431 Request Header Fields Too Large"])
        self.assertFalse(result["ok"])

    def test_refused_connection_is_recorded(self):
        # Fails when a refused connection is dropped from the record instead of failing the run.
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        result = headerload.run("127.0.0.1", port, 2, 512, hold_s=0.1, connect_timeout=1.0)
        self.assertFalse(result["ok"])
        self.assertEqual(result["opened"], 0)
        self.assertTrue(all(r["error"] for r in result["records"]))

    def test_command_line_arguments(self):
        # Fails when bad arguments do not exit 2.
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(headerload.main(["--host", "127.0.0.1", "--port", "1", "--connections", "0",
                                              "--head-bytes", "100"]), 2)
            self.assertEqual(headerload.main(["--host", "127.0.0.1", "--port", "1", "--connections", "1",
                                              "--head-bytes", "70000"]), 2)


if __name__ == "__main__":
    unittest.main()
