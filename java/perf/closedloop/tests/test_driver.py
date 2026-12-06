"""Workload driver against an injected clock and a loopback control-api."""

from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
import time
import unittest
import uuid

import support

closedloop = support.load_closedloop()

FORBIDDEN_PORTS = {8080, 8081, 8083, 9090, 3001}
WALL_NS = 1_700_000_000_000_000_000


class IndependentClock:
    """Per-thread monotonic time. Wall time stays put, so parallel devices do not expire each other."""

    def __init__(self):
        self.wall = WALL_NS
        self._local = threading.local()
        self._lock = threading.Lock()
        self.sleeps = []

    def monotonic(self):
        return getattr(self._local, 'off', 0.0)

    def wall_ns(self):
        return self.wall

    def sleep(self, seconds):
        with self._lock:
            self.sleeps.append(seconds)
        self._local.off = self.monotonic() + seconds

    def utcnow(self):
        return datetime.fromtimestamp(self.wall / 1e9, timezone.utc)


class JumpClock:
    """One shared monotonic clock. sleep() jumps 30 s so a 60 s warm-up is two rounds."""

    def __init__(self):
        self.mono = 0.0
        self.wall = WALL_NS
        self.sleeps = []
        self._lock = threading.Lock()

    def monotonic(self):
        with self._lock:
            return self.mono

    def wall_ns(self):
        with self._lock:
            return self.wall

    def sleep(self, seconds):
        with self._lock:
            self.sleeps.append(seconds)
            self.mono += 30.0
            self.wall += int(30 * 1e9)

    def utcnow(self):
        with self._lock:
            wall = self.wall
        return datetime.fromtimestamp(wall / 1e9, timezone.utc)


def _stack(clock, sql, base, readiness_monotonic):
    from types import SimpleNamespace
    return SimpleNamespace(
        control_api_url=base,
        sql=sql,
        readiness_monotonic=readiness_monotonic,
        readiness_wall_ns=clock.wall_ns(),
        started_at={
            'control-api': clock.wall_ns() - 130_000_000_000,
            'dispatcher': clock.wall_ns() - 125_000_000_000,
        },
        device_side_image_ids={'device-sim': 'sha256:device-side'},
    )


def answer_timestamps(query, row_for):
    """Answer the batched (``IN (...)``) or the per-command timestamp query with ``row_for(command_id)``."""
    if ' IN (' in query:
        ids = re.findall(r"'([0-9a-f-]{36})'", query.split(' IN (', 1)[1])
        return '\n'.join(f'{cid}|{row_for(cid)}' for cid in ids)
    command_id = query.split("command_id='", 1)[1].split("'", 1)[0]
    return row_for(command_id)


def _online_body(device_ids):
    return {'devices': [{'device_id': device, 'state': 'ONLINE'} for device in device_ids]}


class ApiState:
    def __init__(self, created_us):
        self.lock = threading.Lock()
        self.created_us = created_us
        self.per_device = {}
        self.never = set()
        self.bodies = []
        self.auths = []
        self.polls = {}

    def accept(self, device, body, auth):
        with self.lock:
            self.bodies.append(body)
            self.auths.append(auth)
            self.per_device[device] = self.per_device.get(device, 0) + 1
            number = self.per_device[device]
            command_id = str(uuid.uuid4())
            self.polls[command_id] = 0
            # Four fixed warm-up commands, then the first counted command.
            if device == 'lab-device-1' and number == 5:
                self.never.add(command_id)
            return command_id

    def poll(self, command_id):
        with self.lock:
            self.polls[command_id] = self.polls.get(command_id, 0) + 1
            count = self.polls[command_id]
            stuck = command_id in self.never
        if stuck:
            return 'PENDING_TRANSPORT'
        if count >= 2:
            return 'SUCCEEDED'
        return 'PENDING_TRANSPORT'

    def timestamps(self, query):
        with self.lock:
            if 'UPDATE control_leases' in query:
                return ''
            created = self.created_us
            routed = created + 5_000

            def row_for(command_id):
                if command_id in self.never:
                    return f'{created}||{routed}'
                return f'{created}|{created + 20_000}|{routed}'

            return answer_timestamps(query, row_for)


def _handler(state):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            self._dispatch()

        def do_POST(self):
            self._dispatch()

        def _json(self):
            length = int(self.headers.get('Content-Length', '0') or 0)
            raw = self.rfile.read(length) if length else b''
            return json.loads(raw) if raw else None

        def _send(self, code, payload):
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _dispatch(self):
            path = self.path
            if path == closedloop.DEVICES_PATH:
                self._send(200, _online_body(closedloop.DEVICE_IDS))
                return
            if path == closedloop.LEASE_ACQUIRE_PATH:
                self._send(201, {'lease_id': str(uuid.uuid4())})
                return
            if path == closedloop.COMMANDS_PATH:
                body = self._json()
                command_id = state.accept(body['device_id'], body, self.headers.get('Authorization'))
                self._send(201, {'command_id': command_id})
                return
            if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                command_id = path[len(closedloop.COMMAND_PATH_PREFIX):]
                self._send(200, {'command_id': command_id, 'status': state.poll(command_id)})
                return
            self._send(404, {'error': path})

    return Handler


def _start_server(state):
    server = ThreadingHTTPServer(('127.0.0.1', 0), _handler(state))
    server.daemon_threads = True
    host, port = server.server_address
    if port in FORBIDDEN_PORTS:
        server.server_close()
        raise RuntimeError(f'refused to bind port {port}')
    thread = threading.Thread(target=server.serve_forever, name='closedloop-http')
    thread.start()
    base = f'http://{host}:{port}'
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline:
        try:
            closedloop.default_http(base, closedloop.DEVICES_PATH, None, None, 0.2)
            return server, thread, base
        except OSError:
            time.sleep(0.01)
    server.shutdown()
    thread.join(timeout=2)
    server.server_close()
    raise RuntimeError('loopback control-api did not accept')


def _stop_server(server, thread):
    server.shutdown()
    thread.join(timeout=5)
    server.server_close()


class LoopbackDriverTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def _run(self):
        clock = IndependentClock()
        state = ApiState(clock.wall_ns() // 1000)
        server, thread, base = _start_server(state)
        try:
            stack = _stack(clock, state.timestamps, base, readiness_monotonic=-120.0)
            result = closedloop.run_workload(
                stack,
                warmup_seconds=120,
                clock=clock,
                http=closedloop.default_http,
                command_timeout_seconds=0.25,
            )
            return clock, state, result
        finally:
            _stop_server(server, thread)

    def test_counted_workload_keeps_a_timeout_and_observes_the_poll_interval(self):
        def assertion():
            clock, state, result = self._run()
            self.assertEqual(result.time_warmup_commands, 0)
            self.assertEqual(result.fixed_warmup_commands, 16)
            self.assertEqual(len(result.counted), 100)
            self.assertEqual(len(state.bodies), 116)
            self.assertEqual(sorted(state.per_device), list(closedloop.DEVICE_IDS))
            self.assertTrue(all(count == 29 for count in state.per_device.values()))
            failures = [row for row in result.counted if row.failure_kind]
            self.assertEqual(len(failures), 1)
            self.assertEqual(failures[0].failure_kind, closedloop.FAILURE_TIMEOUT)
            self.assertEqual(failures[0].device_id, 'lab-device-1')
            self.assertIsNone(failures[0].client_submit_to_succeeded_s)
            self.assertIsNone(failures[0].created_to_routed_us)
            self.assertIsNone(failures[0].routed_to_succeeded_us)
            self.assertIsNone(failures[0].created_to_succeeded_us)
            # The timeout's outcome is known when its poll loop ends, 0.25 s after the submit returned.
            self.assertGreaterEqual(failures[0].mono_end, failures[0].mono_submit_response + 0.25)
            self.assertTrue(all(row.mono_end == row.mono_succeeded for row in result.counted if not row.failure_kind))
            stats = closedloop.run_statistics(result.counted)
            self.assertEqual(stats['commands'], 100)
            self.assertEqual(stats['failures'], 1)
            self.assertEqual(stats['timeouts'], 1)
            self.assertEqual(stats['timings']['client_submit_to_succeeded_s']['ranked'], 99)
            problems = closedloop.check_rows(result.counted, 120)
            self.assertEqual(problems['warmup'], [])
            self.assertEqual(problems['created_at_bracket'], [])
            self.assertEqual(problems['timestamp_order'], [])
            self.assertTrue(clock.sleeps)
            self.assertTrue(all(abs(item - closedloop.POLL_INTERVAL_SECONDS) < 1e-12 for item in clock.sleeps))
            self.assertTrue(all(body['command_type'] == closedloop.COMMAND_TYPE for body in state.bodies))
            self.assertTrue(all(body['payload'] == dict(closedloop.PAYLOAD) for body in state.bodies))
            self.assertTrue(all(body['delivery_policy'] == closedloop.DELIVERY_POLICY for body in state.bodies))
            expected_expiry = (clock.utcnow() + closedloop.COMMAND_EXPIRES_IN).isoformat()
            self.assertTrue(all(body['expires_at'] == expected_expiry for body in state.bodies))
            self.assertTrue(all(auth == 'Bearer ' + closedloop.OPERATOR_TOKEN for auth in state.auths))
            succeeded = next(row for row in result.counted if row.failure_kind is None)
            self.assertEqual(succeeded.created_to_routed_us, 5_000)
            self.assertEqual(succeeded.created_to_succeeded_us, 20_000)
            self.assertGreater(succeeded.client_submit_to_succeeded_s, 0)

        support.assert_fails_when_rule_removed(self, closedloop, 'keep_failures', assertion)
        support.assert_fails_when_rule_removed(self, closedloop, 'fixed_warmup_uncounted', assertion)
        support.assert_fails_when_rule_removed(self, closedloop, 'poll_interval', assertion)

    def test_gzip_csv_round_trip(self):
        def assertion():
            _clock, _state, result = self._run()
            from pathlib import Path
            import tempfile
            with tempfile.TemporaryDirectory(prefix='closedloop-') as tmp:
                meta = closedloop.write_run_outputs(
                    tmp,
                    pair=0,
                    side='go',
                    order=['go', 'java'],
                    position=0,
                    first='go',
                    label='p4-2-roundtrip',
                    pairs=1,
                    warmup_seconds=120,
                    device_side_image_ids={'device-sim': 'sha256:device-side'},
                    rows=result.counted,
                )
                path = Path(tmp) / meta['csv']
                self.assertEqual(path.read_bytes()[:2], b'\x1f\x8b')
                loaded = closedloop.load_run(Path(tmp) / 'pair-00-go.run.json')
                self.assertEqual(len(loaded['rows']), 100)
                self.assertEqual(
                    [row.command_id for row in loaded['rows']],
                    [row.command_id for row in result.counted],
                )
                original = next(row for row in result.counted if row.failure_kind)
                again = next(row for row in loaded['rows'] if row.command_id == original.command_id)
                self.assertEqual(again.failure_kind, closedloop.FAILURE_TIMEOUT)
                self.assertIsNone(again.client_submit_to_succeeded_s)
                self.assertEqual(again.created_at_us, original.created_at_us)
                self.assertEqual(again.routed_at_us, original.routed_at_us)
                self.assertIsNone(again.updated_at_us)
                self.assertEqual(loaded['meta']['timings_summary']['failures'], 1)
                self.assertEqual(loaded['meta']['timings_summary']['commands'], 100)
                ok = next(row for row in loaded['rows'] if row.failure_kind is None)
                self.assertEqual(ok.since_started_at_s, next(
                    row.since_started_at_s for row in result.counted if row.command_id == ok.command_id
                ))

        support.assert_fails_when_rule_removed(self, closedloop, 'csv_all_fields', assertion)


class InjectedHttpTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def _drive(self, http, sql, clock, device_ids, **kwargs):
        stack = _stack(clock, sql, 'http://127.0.0.1:9', readiness_monotonic=clock.monotonic() - 120)
        return closedloop.run_workload(
            stack,
            warmup_seconds=120,
            clock=clock,
            http=http,
            device_ids=device_ids,
            command_timeout_seconds=0.25,
            **kwargs,
        )

    def test_submit_failure_stays_in_the_rows(self):
        def assertion():
            clock = IndependentClock()
            clock._local.off = 1_000.0

            def http(base, path, payload=None, auth=None, timeout=3):
                del base, auth, timeout
                if path == closedloop.DEVICES_PATH:
                    return 200, _online_body(('lab-device-1',))
                if path == closedloop.LEASE_ACQUIRE_PATH:
                    return 201, {'lease_id': str(uuid.uuid4())}
                if path == closedloop.COMMANDS_PATH:
                    if payload and payload.get('mark') == 'raise':
                        raise ConnectionError('submit failed')
                    return 500, {'error': 'no'}
                raise AssertionError(path)

            def sql(query):
                self.assertIn('UPDATE control_leases', query)
                return ''

            refused = self._drive(http, sql, clock, ('lab-device-1',), warmup_commands=0, counted_commands=1)
            self.assertEqual(len(refused.counted), 1)
            self.assertEqual(refused.counted[0].failure_kind, closedloop.FAILURE_SUBMIT)
            self.assertEqual(refused.counted[0].command_id, '')
            self.assertIsNone(refused.counted[0].client_submit_to_succeeded_s)

            def raising(base, path, payload=None, auth=None, timeout=3):
                del base, payload, auth, timeout
                if path == closedloop.DEVICES_PATH:
                    return 200, _online_body(('lab-device-1',))
                if path == closedloop.LEASE_ACQUIRE_PATH:
                    return 201, {'lease_id': str(uuid.uuid4())}
                if path == closedloop.COMMANDS_PATH:
                    raise ConnectionError('down')
                raise AssertionError(path)

            blown = self._drive(raising, sql, clock, ('lab-device-1',), warmup_commands=0, counted_commands=1)
            self.assertEqual(len(blown.counted), 1)
            self.assertEqual(blown.counted[0].failure_kind, closedloop.FAILURE_SUBMIT)

        support.assert_fails_when_rule_removed(self, closedloop, 'keep_failures', assertion)

    def test_terminal_status_stays_in_the_rows(self):
        def assertion():
            clock = IndependentClock()
            created = clock.wall_ns() // 1000

            def http(base, path, payload=None, auth=None, timeout=3):
                del base, payload, auth, timeout
                if path == closedloop.DEVICES_PATH:
                    return 200, _online_body(('lab-device-1',))
                if path == closedloop.LEASE_ACQUIRE_PATH:
                    return 201, {'lease_id': str(uuid.uuid4())}
                if path == closedloop.COMMANDS_PATH:
                    return 201, {'command_id': '11111111-1111-1111-1111-111111111111'}
                if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                    return 200, {'status': 'FAILED', 'command_id': path.rsplit('/', 1)[-1]}
                raise AssertionError(path)

            def sql(query):
                if 'UPDATE control_leases' in query:
                    return ''
                return answer_timestamps(query, lambda _cid: f'{created}|{created + 50_000}|{created + 5_000}')

            result = self._drive(http, sql, clock, ('lab-device-1',), warmup_commands=0, counted_commands=1)
            self.assertEqual(len(result.counted), 1)
            row = result.counted[0]
            self.assertEqual(row.failure_kind, closedloop.FAILURE_TERMINAL)
            self.assertEqual(row.final_status, 'FAILED')
            self.assertIsNone(row.client_submit_to_succeeded_s)
            self.assertIsNone(row.created_to_routed_us)
            self.assertIsNone(row.updated_at_us)
            stats = closedloop.run_statistics(result.counted)
            self.assertEqual(stats['commands'], 1)
            self.assertEqual(stats['failures'], 1)
            self.assertEqual(stats['timeouts'], 0)
            self.assertEqual(stats['timings']['client_submit_to_succeeded_s']['ranked'], 0)

        support.assert_fails_when_rule_removed(self, closedloop, 'keep_failures', assertion)

    def test_time_warmup_is_not_counted_and_reaches_w(self):
        def assertion():
            clock = JumpClock()
            posts = []

            def http(base, path, payload=None, auth=None, timeout=3):
                del base, payload, auth, timeout
                if path == closedloop.DEVICES_PATH:
                    return 200, _online_body(('lab-device-1',))
                if path == closedloop.LEASE_ACQUIRE_PATH:
                    return 201, {'lease_id': str(uuid.uuid4())}
                if path == closedloop.COMMANDS_PATH:
                    command_id = str(uuid.uuid4())
                    with clock._lock:
                        # Advance the warm-up clock as the command is accepted.
                        # The poll below succeeds immediately, so the jump is not a sleep.
                        created = clock.wall // 1000
                        clock.mono += 30.0
                    posts.append((command_id, created))
                    return 201, {'command_id': command_id}
                if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                    return 200, {'status': 'SUCCEEDED', 'command_id': path.rsplit('/', 1)[-1]}
                raise AssertionError(path)

            def sql(query):
                if 'UPDATE control_leases' in query:
                    return ''
                def row_for(command_id):
                    created = next(stamp for cid, stamp in posts if cid == command_id)
                    return f'{created}|{created + 20_000}|{created + 5_000}'

                return answer_timestamps(query, row_for)

            stack = _stack(clock, sql, 'http://127.0.0.1:9', readiness_monotonic=0.0)
            result = closedloop.run_workload(
                stack,
                warmup_seconds=60,
                clock=clock,
                http=http,
                device_ids=('lab-device-1',),
                warmup_commands=0,
                counted_commands=1,
                command_timeout_seconds=30,
            )
            self.assertEqual(result.time_warmup_commands, 2)
            self.assertEqual(result.time_warmup_commands_per_device, {'lab-device-1': 2})
            self.assertGreaterEqual(result.warmup_end_since_readiness_s, 60)
            record = closedloop.warmup_record(result)
            self.assertEqual(record['time_warmup_commands'], 2)
            self.assertEqual(record['fixed_warmup_commands'], 0)
            self.assertEqual(record['warmup_end_since_readiness_s'], result.warmup_end_since_readiness_s)
            self.assertEqual(len(result.counted), 1)
            self.assertGreaterEqual(result.counted[0].since_readiness_s, 60)
            self.assertEqual(closedloop.check_warmup(result.counted, 60), [])
            self.assertGreater(len(posts), len(result.counted))

        support.assert_fails_when_rule_removed(self, closedloop, 'time_warmup_uncounted', assertion)

    def test_each_row_records_when_its_outcome_was_seen(self):
        command = '22222222-2222-2222-2222-222222222222'
        # A failed submit takes this long, so a row end taken from the submit
        # start, or pushed past the submit, is told apart from the response.
        submit_seconds = 1.5

        def http_for(kind, clock):
            def http(base, path, payload=None, auth=None, timeout=3):
                del base, payload, auth, timeout
                if path == closedloop.DEVICES_PATH:
                    return 200, _online_body(('lab-device-1',))
                if path == closedloop.LEASE_ACQUIRE_PATH:
                    return 201, {'lease_id': str(uuid.uuid4())}
                if path == closedloop.COMMANDS_PATH:
                    if kind == 'submit':
                        clock.sleep(submit_seconds)
                        return 503, {'error': 'busy'}
                    if kind == 'raise':
                        clock.sleep(submit_seconds)
                        raise ConnectionError('connection reset')
                    return 201, {'command_id': command}
                if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                    status = {'terminal': 'EXPIRED', 'timeout': 'PENDING_TRANSPORT', 'ok': 'SUCCEEDED'}[kind]
                    return 200, {'status': status, 'command_id': command}
                raise AssertionError(path)
            return http

        def sql(query):
            if 'UPDATE control_leases' in query:
                return ''
            return answer_timestamps(query, lambda _cid: '1|3|2')

        rows = {}
        for kind in ('submit', 'raise', 'terminal', 'timeout', 'ok'):
            clock = IndependentClock()
            result = self._drive(
                http_for(kind, clock), sql, clock, ('lab-device-1',), warmup_commands=0, counted_commands=1,
            )
            rows[kind] = result.counted[0]
        for kind in ('submit', 'raise'):
            row = rows[kind]
            self.assertEqual(row.failure_kind, closedloop.FAILURE_SUBMIT, kind)
            # The response time is read after the request returned or raised.
            self.assertEqual(row.mono_submit_response - row.mono_submit_start, submit_seconds, kind)
            self.assertEqual(row.mono_end, row.mono_submit_response, kind)
            self.assertLess(row.mono_end, row.mono_submit_start + 60, kind)
        self.assertEqual(rows['raise'].command_id, '')
        self.assertEqual(rows['terminal'].failure_kind, closedloop.FAILURE_TERMINAL)
        self.assertIsNotNone(rows['terminal'].mono_end)
        self.assertGreaterEqual(rows['terminal'].mono_end, rows['terminal'].mono_submit_response)
        self.assertLess(rows['terminal'].mono_end, rows['terminal'].mono_submit_response + 0.25)
        self.assertEqual(rows['timeout'].failure_kind, closedloop.FAILURE_TIMEOUT)
        self.assertGreaterEqual(rows['timeout'].mono_end, rows['timeout'].mono_submit_response + 0.25)
        self.assertIsNone(rows['ok'].failure_kind)
        self.assertEqual(rows['ok'].mono_end, rows['ok'].mono_succeeded)

    def test_submit_timing_starts_right_before_the_request(self):
        events = []
        clock = IndependentClock()

        def http(base, path, payload=None, auth=None, timeout=3):
            del base, payload, auth, timeout
            if path == closedloop.DEVICES_PATH:
                return 200, _online_body(('lab-device-1',))
            if path == closedloop.LEASE_ACQUIRE_PATH:
                return 201, {'lease_id': str(uuid.uuid4())}
            if path == closedloop.COMMANDS_PATH:
                events.append('post')
                return 201, {'command_id': '33333333-3333-3333-3333-333333333333'}
            if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                return 200, {'status': 'SUCCEEDED'}
            raise AssertionError(path)

        original = closedloop._since_started

        def since_started(stack, wall_ns):
            events.append('since_started')
            return original(stack, wall_ns)

        def sql(query):
            if 'UPDATE control_leases' in query:
                return ''
            return answer_timestamps(query, lambda _cid: '1|3|2')

        with support.patched(closedloop, '_since_started', since_started):
            result = self._drive(http, sql, clock, ('lab-device-1',), warmup_commands=0, counted_commands=1)
        self.assertEqual(events, ['post', 'since_started'])
        self.assertEqual(set(result.counted[0].since_started_at_s), {'control-api', 'dispatcher'})

    def test_submit_start_is_the_last_clock_reading_before_the_request(self):
        """Building the request body (expiry, idempotency key) happens before the submit timing starts."""

        class TickClock:
            """Every reading advances one tick and is logged, with markers, in call order."""

            def __init__(self):
                self.tick = 0
                self.events = []
                self.lock = threading.Lock()

            def _read(self, name):
                with self.lock:
                    self.tick += 1
                    self.events.append((name, self.tick))
                    return self.tick

            def mark(self, name):
                with self.lock:
                    self.events.append((name, None))

            def monotonic(self):
                return float(self._read('monotonic'))

            def wall_ns(self):
                return WALL_NS + self._read('wall_ns')

            def sleep(self, seconds):
                del seconds
                self._read('sleep')

            def utcnow(self):
                self._read('utcnow')
                return datetime.fromtimestamp(WALL_NS / 1e9, timezone.utc)

        clock = TickClock()

        def http(base, path, payload=None, auth=None, timeout=3):
            del base, payload, auth, timeout
            if path == closedloop.DEVICES_PATH:
                return 200, _online_body(('lab-device-1',))
            if path == closedloop.LEASE_ACQUIRE_PATH:
                return 201, {'lease_id': '44444444-4444-4444-4444-444444444444'}
            if path == closedloop.COMMANDS_PATH:
                clock.mark('post')
                return 201, {'command_id': '55555555-5555-5555-5555-555555555555'}
            if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                return 200, {'status': 'SUCCEEDED'}
            raise AssertionError(path)

        def sql(query):
            if 'UPDATE control_leases' in query:
                return ''
            return answer_timestamps(query, lambda _cid: '1|3|2')

        original_uuid4 = uuid.uuid4

        def marked_uuid4():
            clock.mark('uuid4')
            return original_uuid4()

        with support.patched(closedloop.uuid, 'uuid4', marked_uuid4):
            result = self._drive(http, sql, clock, ('lab-device-1',), warmup_commands=0, counted_commands=1)
        row = result.counted[0]
        names = [name for name, _tick in clock.events]
        post = names.index('post')
        self.assertEqual(names[post - 4:post], ['utcnow', 'uuid4', 'monotonic', 'wall_ns'], clock.events)
        self.assertEqual(row.mono_submit_start, float(clock.events[post - 2][1]))
        self.assertEqual(row.wall_submit_start_ns, WALL_NS + clock.events[post - 1][1])

    def test_time_warmup_runs_each_device_on_its_own(self):
        """A fast device is not held back by a slow one during the time-based warm-up."""
        scale = 200.0  # 60 s of warm-up take 0.3 s of real time.

        class ScaledClock:
            def __init__(self):
                self.wall = WALL_NS

            def monotonic(self):
                return time.monotonic() * scale

            def wall_ns(self):
                return self.wall

            def sleep(self, seconds):
                time.sleep(seconds / scale)

            def utcnow(self):
                return datetime.fromtimestamp(self.wall / 1e9, timezone.utc)

        seconds_per_command = {'lab-device-1': 0.01, 'lab-device-2': 0.05}

        def assertion():
            clock = ScaledClock()
            devices = tuple(seconds_per_command)

            def http(base, path, payload=None, auth=None, timeout=3):
                del base, auth, timeout
                if path == closedloop.DEVICES_PATH:
                    return 200, _online_body(devices)
                if path == closedloop.LEASE_ACQUIRE_PATH:
                    return 201, {'lease_id': str(uuid.uuid4())}
                if path == closedloop.COMMANDS_PATH:
                    time.sleep(seconds_per_command[payload['device_id']])
                    return 201, {'command_id': str(uuid.uuid4())}
                if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                    return 200, {'status': 'SUCCEEDED'}
                raise AssertionError(path)

            def sql(query):
                if 'UPDATE control_leases' in query:
                    return ''
                return answer_timestamps(query, lambda _cid: '1|3|2')

            stack = _stack(clock, sql, 'http://127.0.0.1:9', readiness_monotonic=clock.monotonic())
            result = closedloop.run_workload(
                stack, warmup_seconds=60, clock=clock, http=http, device_ids=devices,
                warmup_commands=0, counted_commands=0, command_timeout_seconds=30,
            )
            counts = result.time_warmup_commands_per_device
            self.assertEqual(sum(counts.values()), result.time_warmup_commands)
            self.assertGreaterEqual(counts['lab-device-2'], 1)
            # About 30 against 6 commands; lock-step rounds would give equal counts.
            self.assertGreaterEqual(counts['lab-device-1'], 2 * counts['lab-device-2'], counts)
            self.assertGreaterEqual(result.warmup_end_since_readiness_s, 60)

        support.assert_fails_when_rule_removed(self, closedloop, 'warmup_per_device', assertion)

    def test_counted_phase_reads_timestamps_once_after_its_last_command(self):
        def assertion():
            clock = IndependentClock()
            clock._local.off = 1_000.0
            created = clock.wall_ns() // 1000
            events = []
            lock = threading.Lock()
            devices = ('lab-device-1', 'lab-device-2')

            def http(base, path, payload=None, auth=None, timeout=3):
                del base, auth, timeout
                if path == closedloop.DEVICES_PATH:
                    return 200, _online_body(devices)
                if path == closedloop.LEASE_ACQUIRE_PATH:
                    return 201, {'lease_id': str(uuid.uuid4())}
                if path == closedloop.COMMANDS_PATH:
                    with lock:
                        events.append(('submit', payload['device_id']))
                    return 201, {'command_id': str(uuid.uuid4())}
                if path.startswith(closedloop.COMMAND_PATH_PREFIX):
                    return 200, {'status': 'SUCCEEDED', 'command_id': path.rsplit('/', 1)[-1]}
                raise AssertionError(path)

            def sql(query):
                if 'UPDATE control_leases' in query:
                    return ''
                with lock:
                    events.append(('timestamps', None))
                return answer_timestamps(query, lambda _cid: f'{created}|{created + 20_000}|{created + 5_000}')

            result = self._drive(http, sql, clock, devices, warmup_commands=0, counted_commands=3)
            kinds = [kind for kind, _device in events]
            self.assertEqual(kinds.count('submit'), 6)
            self.assertEqual(kinds.count('timestamps'), 1)
            self.assertEqual(kinds[-1], 'timestamps')
            self.assertEqual(len(result.counted), 6)
            for row in result.counted:
                self.assertEqual(row.created_at_us, created)
                self.assertEqual(row.created_to_succeeded_us, 20_000)

        support.assert_fails_when_rule_removed(self, closedloop, 'timestamps_after_phase', assertion)

    def test_batch_timestamps_match_rows_by_command_id(self):
        def assertion():
            first = str(uuid.uuid4())
            second = str(uuid.uuid4())
            absent = str(uuid.uuid4())
            records = []
            for command_id in (first, second, absent):
                record = closedloop.CommandRecord(
                    device_id='lab-device-1', command_id=command_id, row_key=command_id,
                    mono_submit_start=1.0, mono_submit_response=1.01,
                    wall_submit_start_ns=WALL_NS, wall_submit_response_ns=WALL_NS + 1_000_000,
                    since_readiness_s=130.0, since_started_at_s={},
                )
                record.final_status = closedloop.TERMINAL_SUCCESS
                record.mono_succeeded = 1.2
                records.append(record)
            queries = []

            def sql(query):
                queries.append(query)
                # Rows come back in another order and with upper-case ids; one command has no row.
                return f'{second.upper()}|100|900|300\n{first}|10|90|30\n'

            closedloop.attach_service_timestamps_batch(records, sql)
            self.assertEqual(len(queries), 1)
            self.assertIn('MIN(attempt)', queries[0])
            for command_id in (first, second, absent):
                self.assertIn(f"'{command_id}'", queries[0])
            self.assertEqual((records[0].created_at_us, records[0].routed_at_us, records[0].updated_at_us), (10, 30, 90))
            self.assertEqual((records[1].created_at_us, records[1].routed_at_us, records[1].updated_at_us), (100, 300, 900))
            self.assertEqual((records[2].created_at_us, records[2].routed_at_us, records[2].updated_at_us), (None, None, None))
            self.assertEqual(records[1].created_to_succeeded_us, 800)

        support.assert_fails_when_rule_removed(self, closedloop, 'first_attempt', assertion)

    def test_parse_started_at_keeps_nanoseconds(self):
        def assertion():
            whole = int(datetime(2026, 12, 3, tzinfo=timezone.utc).timestamp()) * 1_000_000_000
            self.assertEqual(closedloop.parse_started_at(whole), whole)
            parsed = closedloop.parse_started_at('2026-12-03T00:00:00.123456789Z')
            self.assertEqual(parsed, whole + 123_456_789)
            self.assertEqual(
                closedloop.parse_started_at('2026-12-03T00:00:00.123456789+00:00'),
                whole + 123_456_789,
            )

        support.assert_fails_when_rule_removed(self, closedloop, 'started_at_ns', assertion)


if __name__ == '__main__':
    unittest.main()
