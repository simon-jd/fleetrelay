"""perfkit adapter, A/A mode, failed runs, and the resource summary. No Docker."""

from contextlib import redirect_stderr
import csv
import gzip
import hashlib
import importlib.util
import inspect
import io
import json
from pathlib import Path
import tempfile
import unittest

import support

closedloop = support.load_closedloop()
import checker
import perfstack
import resources

run = support.load_run()

CGROUP_HEADER = (
    'mono_ns', 'utc', 'container', 'service', 'usage_usec', 'user_usec', 'system_usec',
    'nr_throttled', 'throttled_usec', 'memory_current', 'anon', 'file', 'memory_peak',
    'rss_kib', 'rss_pid',
)
PG_HEADER = ('mono_ns', 'utc', 'service', 'client_addr', 'connections')

# Counted window used by the resource tests: start 10s, failed row deadline 71s.
_SUCCESS = closedloop.CommandRecord(
    device_id='lab-device-1',
    command_id='c-ok',
    row_key='c-ok',
    mono_submit_start=10.0,
    mono_succeeded=12.0,
    mono_end=12.0,
    final_status=closedloop.TERMINAL_SUCCESS,
)
_TIMEOUT = closedloop.CommandRecord(
    device_id='lab-device-2',
    command_id='c-timeout',
    row_key='c-timeout',
    mono_submit_start=11.0,
    mono_submit_response=11.0,
    mono_succeeded=None,
    # The poll loop ends 60 s after the submit returned.
    mono_end=71.0,
    failure_kind=closedloop.FAILURE_TIMEOUT,
    final_status='',
)


def _ns(seconds):
    return int(seconds * 1_000_000_000)


def _service_samples(stamps):
    """One control-api series. ``stamps`` is ``(seconds, usage_usec)``."""
    rows = []
    for seconds, usage in stamps:
        rows.append([
            _ns(seconds), '2026-01-01T00:00:00Z', 'control-api-1', 'control-api',
            usage, 0, 0, 0, 0, 1000, 0, 0, 1000, 100, 1,
        ])
    return _dicts(CGROUP_HEADER, rows)


def _window_row(start, end):
    return closedloop.CommandRecord(
        device_id='lab-device-1',
        command_id='c-window',
        row_key='c-window',
        mono_submit_start=start,
        mono_succeeded=end,
        mono_end=end,
        final_status=closedloop.TERMINAL_SUCCESS,
    )


def _cgroup_rows():
    """Samples around the counted window. The 9s and 80s rows are outside it."""
    stamps = (
        (9, 1_000_000, 10, 10),
        (10, 2_000_000, 100, 1000),
        (12, 3_000_000, 400, 5000),
        (71, 5_500_000, 250, 3000),
        (80, 9_000_000, 9999, 9999),
    )
    rows = []
    for seconds, usage, rss, memory in stamps:
        rows.append([
            _ns(seconds), '2026-01-01T00:00:00Z', 'control-api-1', 'control-api',
            usage, 0, 0, 0, 0, memory, 0, 0, memory, rss, 1,
        ])
    return rows


def _pg_rows():
    rows = []
    for seconds, service, addr, count in (
        (9, 'control-api', '10.1.2.3', 9),
        (10, 'control-api', '10.1.2.3', 2),
        (10, 'local', 'local', 5),
        (12, 'control-api', '10.1.2.3', 6),
        (71, 'control-api', '10.1.2.3', 4),
        (80, 'control-api', '10.1.2.3', 9),
    ):
        rows.append([_ns(seconds), '2026-01-01T00:00:00Z', service, addr, count])
    return rows


def _write_gz(path, header, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, 'wt', compresslevel=1, newline='', encoding='utf-8') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(header)
        writer.writerows(rows)


def _counted():
    return [_SUCCESS, _TIMEOUT]


def _service_records():
    names = (
        'postgres', 'redis', 'migrate', 'control-api', 'dispatcher',
        'gateway-a', 'gateway-b', 'device-1', 'device-2', 'device-3', 'device-4',
    )
    records = {}
    for index, name in enumerate(names):
        records[name] = {
            'container_id': f'id-{name}',
            'name': f'frj-label-{name}-1',
            'address': f'10.0.0.{index + 2}',
            'image_id': f'sha256:{name}',
            'started_at': '2026-01-01T00:00:00.123456789Z',
        }
    records['control-api']['address'] = '10.1.2.3'
    records['control-api']['ready_monotonic'] = 100.0
    records['control-api']['ready_wall_ns'] = 99999
    records['dispatcher']['ready_monotonic'] = 110.0
    records['dispatcher']['ready_wall_ns'] = 2000
    records['gateway-b']['ready_monotonic'] = 120.0
    records['gateway-b']['ready_wall_ns'] = 3000
    records['gateway-a']['ready_monotonic'] = 130.0
    records['gateway-a']['ready_wall_ns'] = 4000
    return records


# perfkit's record for the attempt: what ``read_run_config`` copies to run.json.
ATTEMPT_RECORD = {'cpuset_plan': 'lab', 'overrides': {}, 'override_sha256': None}
CPUSETS = {
    'postgres': '8-11', 'redis': '12-13', 'migrate': '8-11', 'control-api': '0-1', 'dispatcher': '2-3',
    'gateway-a': '4-5', 'gateway-b': '6-7', 'device-1': '16', 'device-2': '17', 'device-3': '18',
    'device-4': '19',
}

FAKE_PIDS = {service: 1000 + index for index, service in enumerate(CPUSETS)}


def fake_inspect(container_id):
    """``docker inspect`` of one fake container. ``id-<service>``; migrate has exited."""
    service = container_id[len('id-'):]
    memory = 536870912 if service == 'postgres' else 268435456
    return {
        'HostConfig': {
            'CpusetCpus': CPUSETS[service],
            'NanoCpus': 2_000_000_000 if service == 'postgres' else 1_000_000_000,
            'Memory': memory,
            'PidsLimit': 128,
        },
        'State': {'Pid': 0 if service == 'migrate' else FAKE_PIDS[service]},
        'Config': {'Labels': {'com.docker.compose.service': service}},
    }


class FakePerfkit:
    """Records run_measurement calls and invokes measure with synthetic records."""

    def __init__(self, records, code=0, call_measure=True, write_samplers=None, effective=None):
        self.records = records
        self.code = code
        self.call_measure = call_measure
        self.write_samplers = write_samplers
        self.calls = []
        self.measured = False
        self.effective = effective or {}
        self.attempt_record = dict(ATTEMPT_RECORD)

    # perfkit's readers that ``perfstack.read_run_config`` uses.
    def docker_inspect_container(self, container_id):
        return fake_inspect(container_id)

    def read_host_text(self, path):
        raise AssertionError(f'read_host_text({path}) is reached only through read_cgroup_limits')

    def read_cgroup_limits(self, pid, read_text):
        del read_text
        service = next(name for name, value in FAKE_PIDS.items() if value == pid)
        return {
            'cpuset.cpus.effective': self.effective.get(service, CPUSETS[service]),
            'cpu.max': '100000 100000',
            'memory.max': '268435456',
        }

    def run_measurement(self, label, **kwargs):
        self.calls.append((label, dict(kwargs)))
        root = Path(kwargs['root'])
        out = root / 'build' / 'perf' / label
        out.mkdir(parents=True, exist_ok=True)
        if self.write_samplers is not None:
            self.write_samplers(out / 'samplers')
        if not self.call_measure:
            return self.code
        attempt = type('Attempt', (), {'out': out, 'record': dict(self.attempt_record)})()
        measure = kwargs.get('measure')
        try:
            result = measure(attempt, self.records)
        except Exception:
            return 2
        self.measured = True
        if result not in (0, None):
            return int(result)
        return self.code


def _empty_drive(stack, warmup_seconds):
    del stack, warmup_seconds
    return closedloop.WorkloadResult(counted=[])


def _counted_drive(stack, warmup_seconds):
    del stack, warmup_seconds
    return closedloop.WorkloadResult(counted=list(_counted()))


def _write_resource_samplers(sampler_dir):
    _write_gz(sampler_dir / 'cgroup.csv.gz', CGROUP_HEADER, _cgroup_rows())
    _write_gz(sampler_dir / 'pgconn.csv.gz', PG_HEADER, _pg_rows())


def _pin():
    return list(range(20, 28))


class FakeAffinity:
    """Stands in for the process affinity. perfkit leaves the attempt on 28-31."""

    def __init__(self, start=(28, 29, 30, 31), readback=None):
        self.current = set(start)
        self.readback = readback
        self.calls = []

    def get(self, pid):
        del pid
        if self.readback is not None and self.calls:
            return set(self.readback)
        return set(self.current)

    def set(self, pid, cpus):
        self.calls.append((pid, set(cpus)))
        self.current = set(cpus)


class AffinityFaked(unittest.TestCase):
    """Every test of the adapter runs against a fake affinity, never the real process."""

    def setUp(self):
        support.reset_rules(closedloop)
        self.affinity = FakeAffinity()
        self._saved_affinity = (perfstack._getaffinity, perfstack._setaffinity, perfstack._sleep)
        perfstack._getaffinity = self.affinity.get
        perfstack._setaffinity = self.affinity.set
        self.sleeps = []
        perfstack._sleep = self.sleeps.append

    def tearDown(self):
        perfstack._getaffinity, perfstack._setaffinity, perfstack._sleep = self._saved_affinity
        support.reset_rules(closedloop)


def _capture(records=None, run_process=None, aa=False, side='go', run_label='p4-2-gj1-p0-go', code=0,
             call_measure=True, images='images.json'):
    records = _service_records() if records is None else records
    with tempfile.TemporaryDirectory(prefix='closedloop-perf-') as tmp:
        fake = FakePerfkit(records, code=code, call_measure=call_measure)
        run_side = perfstack.make_run_side(
            fake, root=tmp, images=images, aa=aa, run_process=run_process,
        )
        found = {}

        def body(stack):
            found['stack'] = stack
            return closedloop.WorkloadResult(counted=[])

        result = run_side(side, run_label, body)
        return found.get('stack'), fake, result


class PerfStackTest(AffinityFaked):

    def test_failed_run_is_kept_and_stops_the_attempt(self):
        def assertion():
            calls = []

            def run_side(side, run_label, body):
                del body
                calls.append((side, run_label))
                if side == 'go':
                    raise RuntimeError('stack did not come up')
                from types import SimpleNamespace
                stack = SimpleNamespace(device_side_image_ids={'device-1': 'sha256:d'})
                return _empty_drive(stack, 60)

            with tempfile.TemporaryDirectory(prefix='closedloop-fail-') as tmp:
                with self.assertRaises(RuntimeError):
                    closedloop.run_attempt(
                        pairs=1,
                        first='go',
                        warmup_seconds=60,
                        out=tmp,
                        label='p4-2-gj1',
                        run_side=run_side,
                        drive=_empty_drive,
                    )
                self.assertEqual(calls, [('go', 'p4-2-gj1-p0-go')])
                path = Path(tmp) / 'pair-00-go.run.json'
                self.assertTrue(path.is_file(), 'failed run was dropped')
                meta = json.loads(path.read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertEqual(meta['cause'], 'stack did not come up')
                self.assertEqual(meta['run_label'], 'p4-2-gj1-p0-go')
                self.assertNotIn('csv', meta)
                self.assertFalse((Path(tmp) / 'pair-00-go.csv.gz').is_file())
                self.assertFalse((Path(tmp) / 'pair-00-java.run.json').is_file())

        support.assert_fails_when_rule_removed(self, closedloop, 'keep_failed_run', assertion)

    def test_run_labels_are_lowercase_compose_suffixes(self):
        def assertion():
            seen = []

            def run_side(side, run_label, body):
                seen.append(run_label)
                from types import SimpleNamespace
                stack = SimpleNamespace(device_side_image_ids={'device-1': 'sha256:d'})
                return body(stack)

            with tempfile.TemporaryDirectory(prefix='closedloop-label-') as tmp:
                closedloop.run_attempt(
                    pairs=1,
                    first='A',
                    warmup_seconds=60,
                    out=tmp,
                    label='p4-2-aa1',
                    run_side=run_side,
                    drive=_empty_drive,
                    aa=True,
                )
                self.assertEqual(seen, ['p4-2-aa1-p0-a', 'p4-2-aa1-p0-b'])
                meta = json.loads((Path(tmp) / 'pair-00-A.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['run_label'], 'p4-2-aa1-p0-a')
                meta_b = json.loads((Path(tmp) / 'pair-00-B.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta_b['run_label'], 'p4-2-aa1-p0-b')
            with self.assertRaises(ValueError):
                closedloop.make_run_label('p4-2-bad_label', 0, 'go')

        support.assert_fails_when_rule_removed(self, closedloop, 'run_label', assertion)

    def test_aa_mode_fields_and_perfkit_side(self):
        images = 'images.json'

        def plain(side, run_label, body):
            del run_label
            from types import SimpleNamespace
            stack = SimpleNamespace(device_side_image_ids={'device-1': 'sha256:same'})
            return body(stack)

        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-aa-') as tmp:
                closedloop.run_attempt(
                    pairs=1, first='A', warmup_seconds=60, out=tmp, label='p4-2-aa1',
                    run_side=plain, drive=_empty_drive, aa=True,
                )
                meta_a = json.loads((Path(tmp) / 'pair-00-A.run.json').read_text(encoding='utf-8'))
                meta_b = json.loads((Path(tmp) / 'pair-00-B.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta_a['side'], 'A')
                self.assertEqual(meta_a['first'], 'A')
                self.assertEqual(meta_a['order'], ['A', 'B'])
                self.assertEqual(meta_a['kind'], 'aa')
                self.assertEqual(meta_a['image_set'], 'go')
                self.assertEqual(meta_b['side'], 'B')
                self.assertEqual(meta_b['kind'], 'aa')
                self.assertEqual(meta_b['image_set'], 'go')
                self.assertEqual(meta_a['verdict'], 'completed')
            with tempfile.TemporaryDirectory(prefix='closedloop-gj-') as tmp:
                closedloop.run_attempt(
                    pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                    run_side=plain, drive=_empty_drive, aa=False,
                )
                meta_java = json.loads((Path(tmp) / 'pair-00-java.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta_java['order'], ['go', 'java'])
                self.assertEqual(meta_java['kind'], 'go-vs-java')
                self.assertEqual(meta_java['image_set'], 'java')
                self.assertEqual(meta_java['run_label'], 'p4-2-gj1-p0-java')
            with tempfile.TemporaryDirectory(prefix='closedloop-call-') as tmp:
                fake = FakePerfkit(_service_records())
                run_side = perfstack.make_run_side(fake, root=tmp, images=images, aa=True)
                run_side('A', 'p4-2-aa1-p0-a', lambda stack: closedloop.WorkloadResult(counted=[]))
                run_side('B', 'p4-2-aa1-p0-b', lambda stack: closedloop.WorkloadResult(counted=[]))
                self.assertEqual([call[0] for call in fake.calls], ['p4-2-aa1-p0-a', 'p4-2-aa1-p0-b'])
                for _label, kwargs in fake.calls:
                    self.assertEqual(kwargs['side'], 'go')
                    self.assertEqual(kwargs['kind'], 'aa')
                    self.assertEqual(kwargs['device_side'], 'go')
                    self.assertEqual(kwargs['images'], images)
                    self.assertIn('measure', kwargs)
            with tempfile.TemporaryDirectory(prefix='closedloop-call-java-') as tmp:
                fake = FakePerfkit(_service_records())
                run_side = perfstack.make_run_side(fake, root=tmp, images=images, aa=False)
                run_side('java', 'p4-2-gj1-p0-java', lambda stack: closedloop.WorkloadResult(counted=[]))
                self.assertEqual(fake.calls[0][1]['side'], 'java')
                self.assertEqual(fake.calls[0][1]['kind'], 'go-vs-java')
                self.assertEqual(fake.calls[0][1]['device_side'], 'go')

        support.assert_fails_when_rule_removed(self, closedloop, 'aa_sides', assertion)

    def test_cli_refuses_first_that_does_not_match_the_mode(self):
        def run_side(side, run_label, body):
            del side, run_label
            from types import SimpleNamespace
            return body(SimpleNamespace(device_side_image_ids={'device-1': 'sha256:d'}))

        def _invoke(argv, tmp):
            errors = io.StringIO()
            with redirect_stderr(errors):
                run.main(argv, run_side=run_side, drive=_empty_drive, pin=_pin)
            return errors.getvalue()

        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-cli-') as tmp:
                images = str(Path(tmp) / 'images.json')
                base = ['--pairs', '1', '--warmup-seconds', '60', '--out', tmp, '--label', 'p4-2-aa1', '--images', images]
                _invoke(base + ['--first', 'A', '--aa'], tmp)
                for argv in (base + ['--first', 'go', '--aa'], base + ['--first', 'A']):
                    errors = io.StringIO()
                    with redirect_stderr(errors):
                        with self.assertRaises(SystemExit) as caught:
                            run.main(argv, run_side=run_side, drive=_empty_drive, pin=_pin)
                    self.assertEqual(caught.exception.code, 2)
                    self.assertIn('--first', errors.getvalue())

        support.assert_fails_when_rule_removed(self, closedloop, 'first_mode', assertion)

    def test_control_api_url_uses_the_container_address(self):
        def assertion():
            stack, _fake, _result = _capture()
            self.assertEqual(stack.control_api_url, 'http://10.1.2.3:8080')

        support.assert_fails_when_rule_removed(self, closedloop, 'container_address', assertion)

    def test_readiness_started_at_and_device_images(self):
        def assertion():
            stack, _fake, _result = _capture()
            self.assertEqual(stack.readiness_monotonic, 130.0)
            self.assertEqual(stack.readiness_wall_ns, 4000)
            self.assertEqual(
                set(stack.started_at),
                {'postgres', 'redis', 'control-api', 'dispatcher', 'gateway-a', 'gateway-b'},
            )
            self.assertEqual(stack.started_at['gateway-a'], '2026-01-01T00:00:00.123456789Z')
            self.assertEqual(stack.device_side_image_ids['device-1'], 'sha256:device-1')
            self.assertEqual(stack.device_side_image_ids['device-4'], 'sha256:device-4')
            self.assertEqual(stack.addresses['control-api'], '10.1.2.3')
            self.assertEqual(stack.image_ids['dispatcher'], 'sha256:dispatcher')
            self.assertEqual(stack.image_ids['device-2'], 'sha256:device-2')
            self.assertTrue(stack.perf_attempt.startswith('build/perf/'))

        support.assert_fails_when_rule_removed(self, closedloop, 'readiness_latest', assertion)

    def test_missing_ready_or_started_fails_the_run(self):
        def _run(records, tmp):
            fake = FakePerfkit(records, write_samplers=_write_resource_samplers)
            run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
            closedloop.run_attempt(
                pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                run_side=run_side, drive=_counted_drive, root=tmp,
            )

        def assertion():
            missing_ready = _service_records()
            del missing_ready['dispatcher']['ready_monotonic']
            with tempfile.TemporaryDirectory(prefix='closedloop-ready-') as tmp:
                with self.assertRaises(closedloop.RunFailed) as caught:
                    _run(missing_ready, tmp)
                self.assertIn('dispatcher', str(caught.exception))
                self.assertIn('ready_monotonic', str(caught.exception))
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertIn('ready_monotonic', meta['cause'])
                self.assertEqual(meta['run_label'], 'p4-2-gj1-p0-go')
                self.assertNotIn('csv', meta)
            not_numeric = _service_records()
            not_numeric['gateway-a']['ready_wall_ns'] = '4000'
            with tempfile.TemporaryDirectory(prefix='closedloop-wall-') as tmp:
                with self.assertRaises(closedloop.RunFailed) as caught:
                    _run(not_numeric, tmp)
                self.assertIn('ready_wall_ns', str(caught.exception))
            missing_started = _service_records()
            missing_started['redis']['started_at'] = None
            with tempfile.TemporaryDirectory(prefix='closedloop-started-') as tmp:
                with self.assertRaises(closedloop.RunFailed) as caught:
                    _run(missing_started, tmp)
                self.assertIn('redis', str(caught.exception))
                self.assertIn('started_at', str(caught.exception))
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertNotIn('csv', meta)

        support.assert_fails_when_rule_removed(self, closedloop, 'require_ready_fields', assertion)

    def test_psql_argv_and_stderr(self):
        def assertion():
            seen = []

            def runner(argv):
                seen.append(list(argv))
                return type('Proc', (), {'returncode': 0, 'stdout': ' ok \n', 'stderr': ''})()

            stack, _fake, _result = _capture(run_process=runner)
            self.assertEqual(stack.sql('select 1'), 'ok')
            self.assertEqual(seen, [[
                'docker', 'exec', 'frj-label-postgres-1',
                'psql', '-X', '-U', 'fleetrelay', '-d', 'fleetrelay',
                '-At', '--set', 'ON_ERROR_STOP=1', '-c', 'select 1',
            ]])

            def fail(argv):
                del argv
                return type('Proc', (), {'returncode': 2, 'stdout': '', 'stderr': 'ERROR: boom\n'})()

            stack, _fake, _result = _capture(run_process=fail)
            with self.assertRaises(closedloop.RunFailed) as caught:
                stack.sql('select bad')
            self.assertIn('ERROR: boom', str(caught.exception))

        support.assert_fails_when_rule_removed(self, closedloop, 'psql_argv', assertion)

    def test_nonzero_measurement_after_a_good_body_fails_the_run(self):
        def assertion():
            ran = []

            def drive(stack, warmup_seconds):
                del stack, warmup_seconds
                ran.append('body')
                return closedloop.WorkloadResult(counted=list(_counted()))

            with tempfile.TemporaryDirectory(prefix='closedloop-exit-') as tmp:
                fake = FakePerfkit(_service_records(), code=3, write_samplers=_write_resource_samplers)
                run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
                with self.assertRaises(closedloop.RunFailed) as caught:
                    closedloop.run_attempt(
                        pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                        run_side=run_side, drive=drive, root=tmp,
                    )
                self.assertIn('run_measurement returned 3', str(caught.exception))
                self.assertEqual(ran, ['body'])
                self.assertTrue(fake.measured)
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertIn('3', meta['cause'])
                self.assertNotIn('csv', meta)
                self.assertFalse((Path(tmp) / 'pair-00-go.csv.gz').is_file())
                self.assertFalse((Path(tmp) / 'pair-00-java.run.json').is_file())
            with tempfile.TemporaryDirectory(prefix='closedloop-noup-') as tmp:
                fake = FakePerfkit(_service_records(), code=2, call_measure=False)
                run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
                with self.assertRaises(closedloop.RunFailed) as caught:
                    closedloop.run_attempt(
                        pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                        run_side=run_side, drive=drive, root=tmp,
                    )
                self.assertIn('run_measurement returned 2', str(caught.exception))
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertEqual(meta['run_label'], 'p4-2-gj1-p0-go')

        support.assert_fails_when_rule_removed(self, closedloop, 'measurement_exit', assertion)

    def test_runner_cpus_are_pinned_and_recorded(self):
        def assertion():
            calls = []

            def setaffinity(pid, cpus):
                calls.append((pid, set(cpus)))

            def getaffinity(pid):
                del pid
                return set(calls[-1][1])

            got = perfstack.pin_runner(setaffinity=setaffinity, getaffinity=getaffinity)
            self.assertEqual(calls, [(0, set(range(20, 28)))])
            self.assertEqual(got, list(range(20, 28)))

            self.affinity = FakeAffinity()
            perfstack._getaffinity = self.affinity.get
            perfstack._setaffinity = self.affinity.set
            seen = []

            def drive(stack, warmup_seconds):
                del warmup_seconds
                seen.append(set(self.affinity.current))
                return _counted_drive(stack, 60)

            with tempfile.TemporaryDirectory(prefix='closedloop-cpu-') as tmp:
                fake = FakePerfkit(_service_records(), write_samplers=_write_resource_samplers)
                run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
                closedloop.run_attempt(
                    pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                    run_side=run_side, drive=drive, root=tmp,
                )
                self.assertEqual(seen, [set(range(20, 28))] * 2)
                for name in ('pair-00-go.run.json', 'pair-00-java.run.json'):
                    meta = json.loads((Path(tmp) / name).read_text(encoding='utf-8'))
                    self.assertEqual(meta['runner_cpus'], list(range(20, 28)))

        support.assert_fails_when_rule_removed(self, closedloop, 'runner_cpus', assertion)

    def test_measure_restores_the_affinity_perfkit_set(self):
        def assertion():
            for fails in (False, True):
                self.affinity = FakeAffinity(start=(28, 29, 30, 31))
                perfstack._getaffinity = self.affinity.get
                perfstack._setaffinity = self.affinity.set
                inside = []

                def body(stack, fails=fails):
                    inside.append((set(self.affinity.current), stack.runner_cpus))
                    if fails:
                        raise RuntimeError('workload failed')
                    return closedloop.WorkloadResult(counted=[])

                with tempfile.TemporaryDirectory(prefix='closedloop-restore-') as tmp:
                    fake = FakePerfkit(_service_records())
                    run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
                    if fails:
                        with self.assertRaises(RuntimeError):
                            run_side('go', 'p4-2-gj1-p0-go', body)
                    else:
                        run_side('go', 'p4-2-gj1-p0-go', body)
                self.assertEqual(inside, [(set(range(20, 28)), list(range(20, 28)))])
                self.assertEqual(self.affinity.current, {28, 29, 30, 31})

        support.assert_fails_when_rule_removed(self, closedloop, 'restore_affinity', assertion)

    def test_pin_runner_returns_the_affinity_it_got(self):
        calls = []

        def setaffinity(pid, cpus):
            calls.append((pid, set(cpus)))

        def getaffinity(pid):
            del pid
            # The host cgroup allows fewer CPUs than the set that was requested.
            return {20, 21}

        got = perfstack.pin_runner(setaffinity=setaffinity, getaffinity=getaffinity)
        self.assertEqual(calls, [(0, set(range(20, 28)))])
        self.assertEqual(got, [20, 21])

        self.affinity = FakeAffinity(readback={20, 21})
        perfstack._getaffinity = self.affinity.get
        perfstack._setaffinity = self.affinity.set
        with tempfile.TemporaryDirectory(prefix='closedloop-got-cpu-') as tmp:
            fake = FakePerfkit(_service_records(), write_samplers=_write_resource_samplers)
            run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
            closedloop.run_attempt(
                pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                run_side=run_side, drive=_counted_drive, root=tmp,
            )
            for name in ('pair-00-go.run.json', 'pair-00-java.run.json'):
                meta = json.loads((Path(tmp) / name).read_text(encoding='utf-8'))
                self.assertEqual(meta['runner_cpus'], [20, 21])

    def test_resource_summary_window_edges_and_means(self):
        def assertion():
            summary = resources.summarize_resources(_dicts(CGROUP_HEADER, _cgroup_rows()), _dicts(PG_HEADER, _pg_rows()), _counted())
            self.assertEqual(summary['window_start'], 10.0)
            self.assertEqual(summary['window_end'], 71.0)
            service = summary['services']['control-api']
            self.assertEqual(service['cpu_seconds'], 3.5)
            self.assertEqual(service['rss_kib_peak'], 400)
            self.assertEqual(service['rss_kib_mean'], 250.0)
            self.assertEqual(service['memory_current_peak'], 5000)
            self.assertEqual(summary['pg_connections']['control-api'], {'peak': 6, 'mean': 4.0})
            self.assertNotIn('local', summary['pg_connections'])

        support.assert_fails_when_rule_removed(self, closedloop, 'resource_window', assertion)

    def test_pg_connections_include_the_bracketing_samples(self):
        import evidence_check
        # No pgconn sample falls inside the 10 s .. 71 s window: the last one at or
        # before its start (9 s) and the first one at or after its end (80 s) are used.
        pg = [
            [_ns(seconds), '2026-01-01T00:00:00Z', service, addr, count]
            for seconds, service, addr, count in (
                (5, 'control-api', '10.1.2.3', 1),
                (9, 'control-api', '10.1.2.3', 3),
                (9, 'local', 'local', 1),
                (80, 'control-api', '10.1.2.3', 5),
                (90, 'control-api', '10.1.2.3', 7),
            )
        ]

        def assertion():
            summary = resources.summarize_resources(_dicts(CGROUP_HEADER, _cgroup_rows()), _dicts(PG_HEADER, pg), _counted())
            self.assertEqual(summary['pg_connections'], {'control-api': {'peak': 5, 'mean': 4.0}})

        assertion()
        independent = evidence_check._summarize(_dicts(CGROUP_HEADER, _cgroup_rows()), _dicts(PG_HEADER, pg), _counted())
        self.assertEqual(independent['pg_connections'], {'control-api': {'peak': 5, 'mean': 4.0}})
        support.assert_fails_when_rule_removed(self, closedloop, 'pg_bracket', assertion)

    def test_measure_keeps_the_stack_up_for_the_sampler_tail(self):
        def assertion():
            self.sleeps.clear()
            order = []

            def body(stack):
                del stack
                order.append('body')
                return closedloop.WorkloadResult(counted=[])

            with tempfile.TemporaryDirectory(prefix='closedloop-tail-') as tmp:
                fake = FakePerfkit(_service_records())
                run_side = perfstack.make_run_side(
                    fake, root=tmp, images='images.json', aa=False,
                    sleep=lambda seconds: order.append(('sleep', seconds)),
                )
                run_side('go', 'p4-2-gj1-p0-go', body)
            self.assertEqual(order, ['body', ('sleep', perfstack.SAMPLER_TAIL_SECONDS)])
            self.assertGreater(perfstack.SAMPLER_TAIL_SECONDS, 5.0)

        support.assert_fails_when_rule_removed(self, closedloop, 'sampler_tail', assertion)

    def test_cpu_seconds_use_the_last_sample_at_or_before_each_edge(self):
        # 20.5s is strictly between the 20s sample and the 21s sample.
        summary = resources.summarize_resources(
            _service_samples((
                (8, 100_000),
                (10, 2_000_000),
                (20, 5_000_000),
                (21, 9_000_000),
                (40, 15_000_000),
            )),
            [],
            [_window_row(10.0, 20.5)],
        )
        self.assertEqual(summary['window_start'], 10.0)
        self.assertEqual(summary['window_end'], 20.5)
        self.assertEqual(
            summary['services']['control-api']['cpu_seconds'],
            (5_000_000 - 2_000_000) / 1_000_000,
        )

        # 10.5s is strictly between the 10s sample and the 11s sample.
        summary = resources.summarize_resources(
            _service_samples((
                (8, 100_000),
                (10, 2_000_000),
                (11, 3_000_000),
                (21, 6_000_000),
                (40, 9_000_000),
            )),
            [],
            [_window_row(10.5, 21.0)],
        )
        self.assertEqual(summary['window_start'], 10.5)
        self.assertEqual(summary['window_end'], 21.0)
        self.assertEqual(
            summary['services']['control-api']['cpu_seconds'],
            (6_000_000 - 2_000_000) / 1_000_000,
        )

    def test_resource_summary_refuses_an_uncovered_window(self):
        def rows_at(*seconds):
            body = []
            for seconds_value in seconds:
                body.append([
                    _ns(seconds_value), 't', 'c', 'control-api',
                    1, 0, 0, 0, 0, 1, 0, 0, 1, 1, 1,
                ])
            return _dicts(CGROUP_HEADER, body)

        def assertion():
            with self.assertRaises(resources.ResourceError) as caught:
                resources.summarize_resources(rows_at(11, 12), [], _counted())
            self.assertIn('control-api', str(caught.exception))
            self.assertIn('not covered', str(caught.exception))
            with self.assertRaises(resources.ResourceError) as caught:
                resources.summarize_resources(rows_at(9, 10), [], _counted())
            self.assertIn('not covered', str(caught.exception))

        support.assert_fails_when_rule_removed(self, closedloop, 'resource_coverage', assertion)

    def test_sampler_files_land_in_run_json_and_a_missing_file_fails(self):
        def write_good(sampler_dir):
            _write_gz(sampler_dir / 'cgroup.csv.gz', CGROUP_HEADER, _cgroup_rows())
            _write_gz(sampler_dir / 'pgconn.csv.gz', PG_HEADER, _pg_rows())

        def write_no_pg(sampler_dir):
            _write_gz(sampler_dir / 'cgroup.csv.gz', CGROUP_HEADER, _cgroup_rows())

        def write_bad_pg(sampler_dir):
            _write_gz(sampler_dir / 'cgroup.csv.gz', CGROUP_HEADER, _cgroup_rows())
            (sampler_dir / 'pgconn.csv.gz').write_bytes(b'not gzip')

        def drive(stack, warmup_seconds):
            del stack, warmup_seconds
            return closedloop.WorkloadResult(counted=_counted())

        def _once(tmp, writer):
            fake = FakePerfkit(_service_records(), write_samplers=writer)
            run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
            closedloop.run_attempt(
                pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                run_side=run_side, drive=drive, root=tmp,
            )

        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-samplers-') as tmp:
                _once(tmp, write_good)
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'completed')
                self.assertEqual(meta['addresses']['control-api'], '10.1.2.3')
                self.assertEqual(meta['perf_attempt'], 'build/perf/p4-2-gj1-p0-go')
                self.assertEqual(meta['image_ids']['gateway-a'], 'sha256:gateway-a')
                service = meta['resources']['services']['control-api']
                self.assertEqual(service['cpu_seconds'], 3.5)
                self.assertEqual(meta['resources']['window_start'], 10.0)
                self.assertEqual(meta['resources']['window_end'], 71.0)
                cgroup = Path(tmp) / 'build' / 'perf' / 'p4-2-gj1-p0-go' / 'samplers' / 'cgroup.csv.gz'
                pg = cgroup.with_name('pgconn.csv.gz')
                hashes = meta['resources']['sampler_sha256']
                self.assertEqual(hashes['cgroup.csv.gz'], hashlib.sha256(cgroup.read_bytes()).hexdigest())
                self.assertEqual(hashes['pgconn.csv.gz'], hashlib.sha256(pg.read_bytes()).hexdigest())
                self.assertTrue((Path(tmp) / 'pair-00-go.csv.gz').is_file())
            with tempfile.TemporaryDirectory(prefix='closedloop-missing-sampler-') as tmp:
                with self.assertRaises(resources.SamplerFileError) as caught:
                    _once(tmp, write_no_pg)
                self.assertIn('pgconn.csv.gz', str(caught.exception))
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertIn('missing sampler file', meta['cause'])
                self.assertIn('pgconn.csv.gz', meta['cause'])
                # The workload finished: its rows stay, with the cause.
                self.assertEqual(meta['csv'], 'pair-00-go.csv.gz')
                self.assertEqual(len(closedloop.read_csv(str(Path(tmp) / 'pair-00-go.csv.gz'))), 2)
            with tempfile.TemporaryDirectory(prefix='closedloop-bad-sampler-') as tmp:
                with self.assertRaises(resources.SamplerFileError) as caught:
                    _once(tmp, write_bad_pg)
                self.assertIn('unreadable sampler file', str(caught.exception))
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertIn('unreadable', meta['cause'])
                self.assertEqual(meta['csv'], 'pair-00-go.csv.gz')

        support.assert_fails_when_rule_removed(self, closedloop, 'sampler_required', assertion)

    def test_adapter_does_not_drive_compose(self):
        source = (support.closedloop_dir() / 'perfstack.py').read_text(encoding='utf-8')
        for phrase in ('docker compose', 'docker run', 'docker stop', 'compose up', 'compose down'):
            self.assertNotIn(phrase, source)
        self.assertIn('perfkit.run_measurement', source)

    def test_missing_perfkit_names_the_path(self):
        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-noperf-') as tmp:
                path = Path(tmp) / 'java' / 'perf' / 'perfkit.py'
                with self.assertRaises(perfstack.PerfkitNotFound) as caught:
                    perfstack.load_perfkit(tmp)
                self.assertIn(str(path.resolve()), str(caught.exception))

        assertion()
        with support.patched(perfstack, 'load_perfkit', lambda root=None: object()):
            try:
                assertion()
            except AssertionError:
                return
            self.fail('a missing perfkit was not reported')

    def test_run_json_records_limits_cpusets_plan_and_overrides(self):
        def run(tmp, fake):
            run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
            closedloop.run_attempt(
                pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                run_side=run_side, drive=_counted_drive, root=tmp,
            )
            return {
                side: json.loads((Path(tmp) / f'pair-00-{side}.run.json').read_text(encoding='utf-8'))
                for side in ('go', 'java')
            }

        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-limits-') as tmp:
                fake = FakePerfkit(_service_records(), write_samplers=_write_resource_samplers)
                metas = run(tmp, fake)
                go = metas['go']
                for field in closedloop.RUN_CONFIG_FIELDS:
                    self.assertIn(field, go)
                self.assertEqual(go['cpuset_plan'], 'lab')
                self.assertEqual(go['overrides'], {})
                self.assertIsNone(go['override_sha256'])
                self.assertEqual(go['cpusets']['control-api'], {'configured': '0-1', 'effective': '0-1'})
                self.assertEqual(go['cpusets']['migrate'], {'configured': '8-11', 'effective': None})
                self.assertEqual(go['limits']['postgres']['nano_cpus'], 2_000_000_000)
                self.assertEqual(go['limits']['control-api']['memory'], 268435456)
                self.assertEqual(sorted(go['limits']), sorted(_service_records()))
                for field in closedloop.RUN_CONFIG_FIELDS:
                    self.assertEqual(go[field], metas['java'][field], field)
                problems = checker.check_recorded_limits(checker._load_runs(tmp)[0])
                self.assertEqual(problems, [])

        support.assert_fails_when_rule_removed(self, closedloop, 'record_limits', assertion)
        # A container whose effective cpuset is not its configured one is a checker problem.
        with tempfile.TemporaryDirectory(prefix='closedloop-limits-eff-') as tmp:
            fake = FakePerfkit(_service_records(), write_samplers=_write_resource_samplers,
                               effective={'gateway-a': '4-7'})
            run(tmp, fake)
            problems = checker.check_recorded_limits(checker._load_runs(tmp)[0])
            self.assertTrue(any('gateway-a effective' in item for item in problems), problems)

    def test_run_json_records_the_warmup(self):
        def drive(stack, warmup_seconds):
            del stack, warmup_seconds
            return closedloop.WorkloadResult(
                counted=list(_counted()), time_warmup_commands=7, fixed_warmup_commands=16, warmup_failures=1,
                warmup_end_since_readiness_s=60.4,
                time_warmup_commands_per_device={'lab-device-1': 4, 'lab-device-2': 3},
            )

        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-warmup-record-') as tmp:
                fake = FakePerfkit(_service_records(), write_samplers=_write_resource_samplers)
                run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
                closedloop.run_attempt(
                    pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                    run_side=run_side, drive=drive, root=tmp,
                )
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta.get('warmup'), {
                    'time_warmup_commands': 7,
                    'time_warmup_commands_per_device': {'lab-device-1': 4, 'lab-device-2': 3},
                    'fixed_warmup_commands': 16,
                    'warmup_failures': 1,
                    'warmup_end_since_readiness_s': 60.4,
                })
                runs, _problems = checker._load_runs(tmp)
                self.assertEqual([item for run in runs for item in checker.check_warmup_record(run)], [])

        support.assert_fails_when_rule_removed(self, closedloop, 'record_warmup', assertion)

    def _failure_rows(self):
        """Counted rows of one run with each failure kind; the workload ends at 61.01 s.

        A timeout submitted at 1.0 s ends 60 s after its submit returned; a
        terminal failure is seen at 50.3 s and a failed submit returns at
        52.01 s, both long before 60 s after their submits.
        """
        def row(key, start, end, *, succeeded=None, failure=None, status='', response=None):
            return closedloop.CommandRecord(
                device_id='lab-device-1', command_id=key, row_key=key,
                mono_submit_start=start, mono_submit_response=response if response is not None else start + 0.01,
                mono_succeeded=succeeded, mono_end=end, final_status=status, failure_kind=failure,
            )

        return [
            row('ok-1', 2.0, 2.3, succeeded=2.3, status=closedloop.TERMINAL_SUCCESS),
            row('timeout', 1.0, 61.01, failure=closedloop.FAILURE_TIMEOUT),
            row('ok-2', 40.0, 40.3, succeeded=40.3, status=closedloop.TERMINAL_SUCCESS),
            row('terminal', 50.0, 50.3, failure=closedloop.FAILURE_TERMINAL, status='FAILED'),
            row('submit', 52.0, 52.01, failure=closedloop.FAILURE_SUBMIT, response=52.01),
        ]

    @staticmethod
    def _samplers_until(last_seconds):
        def write(sampler_dir):
            cgroup = []
            pg = []
            for second in range(0, int(last_seconds) + 1):
                cgroup.append([_ns(second), 't', 'c', 'control-api', second * 1000, 0, 0, 0, 0,
                               1000, 0, 0, 1000, 100, 1])
                if second % 5 == 0:
                    pg.append([_ns(second), 't', 'control-api', '10.1.2.3', 3])
            _write_gz(sampler_dir / 'cgroup.csv.gz', CGROUP_HEADER, cgroup)
            _write_gz(sampler_dir / 'pgconn.csv.gz', PG_HEADER, pg)
        return write

    def test_failures_stay_counted_through_the_resource_summary(self):
        rows = self._failure_rows()

        def drive(stack, warmup_seconds):
            del stack, warmup_seconds
            return closedloop.WorkloadResult(counted=[closedloop.CommandRecord(**vars(item)) for item in rows])

        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-failure-window-') as tmp:
                # The samplers stop 6 s after the workload's last command, as perfkit's do.
                fake = FakePerfkit(_service_records(), write_samplers=self._samplers_until(61.01 + 6))
                run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
                try:
                    closedloop.run_attempt(
                        pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                        run_side=run_side, drive=drive, root=tmp,
                    )
                except resources.ResourceError as error:
                    self.fail(f'a failed row dropped the run: {error}')
                for side in ('go', 'java'):
                    meta = json.loads((Path(tmp) / f'pair-00-{side}.run.json').read_text(encoding='utf-8'))
                    self.assertEqual(meta['verdict'], 'completed')
                    self.assertEqual(meta['timings_summary']['commands'], 5)
                    self.assertEqual(meta['timings_summary']['failures'], 3)
                    self.assertEqual(meta['timings_summary']['timeouts'], 1)
                    self.assertEqual(meta['resources']['window_start'], 1.0)
                    self.assertEqual(meta['resources']['window_end'], 61.01)
                    written = closedloop.read_csv(str(Path(tmp) / meta['csv']))
                    self.assertEqual(sorted(row.failure_kind or '' for row in written),
                                     ['', '', 'submit_failed', 'terminal_status', 'timeout'])
                    # check.py's own summary of the same files agrees.
                    import evidence_check
                    samplers = Path(tmp) / meta['perf_attempt'] / 'samplers'
                    try:
                        independent = evidence_check._summarize(
                            evidence_check._read_gz_csv(samplers / 'cgroup.csv.gz'),
                            evidence_check._read_gz_csv(samplers / 'pgconn.csv.gz'),
                            written,
                        )
                    except ValueError as error:
                        self.fail(f'check.py could not summarise the run: {error}')
                    self.assertEqual(independent['window_end'], meta['resources']['window_end'])
                    self.assertEqual(independent['services'], meta['resources']['services'])

        support.assert_fails_when_rule_removed(self, closedloop, 'row_end_observed', assertion)

    def test_resource_error_keeps_the_counted_rows(self):
        rows = self._failure_rows()

        def drive(stack, warmup_seconds):
            del stack, warmup_seconds
            return closedloop.WorkloadResult(counted=[closedloop.CommandRecord(**vars(item)) for item in rows])

        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-resource-error-') as tmp:
                # The samplers stopped before the workload's last command.
                fake = FakePerfkit(_service_records(), write_samplers=self._samplers_until(30))
                run_side = perfstack.make_run_side(fake, root=tmp, images='images.json', aa=False)
                with self.assertRaises(resources.ResourceError):
                    closedloop.run_attempt(
                        pairs=1, first='go', warmup_seconds=60, out=tmp, label='p4-2-gj1',
                        run_side=run_side, drive=drive, root=tmp,
                    )
                meta = json.loads((Path(tmp) / 'pair-00-go.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta['verdict'], 'failed')
                self.assertIn('not covered', meta['cause'])
                self.assertIn('csv', meta)
                self.assertIn('timings_summary', meta)
                self.assertEqual(meta['timings_summary']['commands'], 5)
                self.assertEqual(meta['timings_summary']['failures'], 3)
                self.assertEqual(len(closedloop.read_csv(str(Path(tmp) / meta['csv']))), 5)
                self.assertFalse((Path(tmp) / 'pair-00-java.run.json').exists())
                problems = checker.check_attempt(tmp)
                self.assertTrue(any('pair-00-go.run.json' in item and 'not covered' in item for item in problems))

        support.assert_fails_when_rule_removed(self, closedloop, 'keep_rows_on_resource_error', assertion)


def _dicts(header, rows):
    return [dict(zip(header, row)) for row in rows]


def _perfkit_root():
    """The repository's own perfkit: the signature tests never use another copy."""
    return support.repo_root()


def _load_samplers(root):
    path = Path(root) / 'java' / 'perf' / 'samplers.py'
    spec = importlib.util.spec_from_file_location('fleetrelay_samplers_for_test', path)
    if spec is None or spec.loader is None or not path.is_file():
        raise AssertionError(f'samplers are not at {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PerfkitSignatureTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def tearDown(self):
        support.reset_rules(closedloop)

    def test_measurement_kwargs_bind(self):
        def assertion():
            root = _perfkit_root()
            perfkit = perfstack.load_perfkit(root)
            args, kwargs = perfstack.measurement_arguments(
                'p4-2-gj1-p0-go',
                side='go',
                root=root,
                kind='aa',
                images='images.json',
                measure=lambda attempt, records: 0,
            )
            try:
                inspect.signature(perfkit.run_measurement).bind(*args, **kwargs)
            except TypeError as error:
                self.fail(str(error))
            self.assertEqual(
                set(kwargs),
                {'side', 'root', 'kind', 'device_side', 'images', 'measure'},
            )
            self.assertEqual(kwargs['device_side'], 'go')
            self.assertEqual(args, ('p4-2-gj1-p0-go',))

        original = perfstack.measurement_arguments

        def bad(*args, **kwargs):
            bound_args, bound_kwargs = original(*args, **kwargs)
            bound_kwargs = dict(bound_kwargs)
            bound_kwargs['published_port'] = 1
            return bound_args, bound_kwargs

        assertion()
        with support.patched(perfstack, 'measurement_arguments', bad):
            try:
                assertion()
            except AssertionError:
                return
            self.fail('an unknown keyword still bound to run_measurement')

    def test_record_keys_are_named_in_up(self):
        def assertion():
            root = _perfkit_root()
            perfkit = perfstack.load_perfkit(root)
            source = inspect.getsource(perfkit.up)
            for key in perfstack.record_fields():
                self.assertIn(key, source)
            samplers = _load_samplers(root)
            for key in resources.CGROUP_FIELDS:
                self.assertIn(key, samplers.CGROUP_HEADER)
            for key in resources.PG_FIELDS:
                self.assertIn(key, samplers.PG_HEADER)

        def extra():
            return perfstack.RECORD_FIELDS + ('published_port',)

        assertion()
        with support.patched(perfstack, 'record_fields', extra):
            try:
                assertion()
            except AssertionError:
                return
            self.fail('a record key the adapter does not read was still accepted')


    def test_perfkit_has_the_readers_the_run_config_uses(self):
        perfkit = perfstack.load_perfkit(_perfkit_root())
        self.assertEqual(list(inspect.signature(perfkit.docker_inspect_container).parameters)[:1], ['container_id'])
        self.assertEqual(list(inspect.signature(perfkit.read_cgroup_limits).parameters), ['pid', 'read_text'])
        self.assertEqual(list(inspect.signature(perfkit.read_host_text).parameters), ['path'])
        files = {
            '/proc/7/cgroup': '0::/system.slice/docker-x.scope\n',
            '/sys/fs/cgroup/system.slice/docker-x.scope/cpuset.cpus.effective': '0-1\n',
            '/sys/fs/cgroup/system.slice/docker-x.scope/cpu.max': '100000 100000\n',
            '/sys/fs/cgroup/system.slice/docker-x.scope/memory.max': '268435456\n',
        }
        live = perfkit.read_cgroup_limits(7, files.__getitem__)
        self.assertEqual(live, {'cpuset.cpus.effective': '0-1', 'cpu.max': '100000 100000',
                                'memory.max': '268435456'})
        config = perfstack.read_run_config(
            perfkit, type('Attempt', (), {'record': dict(ATTEMPT_RECORD)})(),
            {'control-api': {'container_id': 'id-control-api'}},
            inspect_container=lambda cid: {'HostConfig': {'CpusetCpus': '0-1', 'NanoCpus': 1_000_000_000,
                                                          'Memory': 268435456, 'PidsLimit': 128},
                                           'State': {'Pid': 7}},
            read_text=files.__getitem__,
        )
        self.assertEqual(config['cpusets'], {'control-api': {'configured': '0-1', 'effective': '0-1'}})
        self.assertEqual(config['limits']['control-api']['memory.max'], '268435456')


if __name__ == '__main__':
    unittest.main()
