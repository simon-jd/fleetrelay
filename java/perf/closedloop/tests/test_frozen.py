"""Frozen differential attempt, with a fake docker and a fake process. No lock."""

import hashlib
import json
import signal
import subprocess
from pathlib import Path
import tempfile
import unittest

import support

closedloop = support.load_closedloop()
import frozen


GO = {
    'control-api': 'sha256:go-control-api',
    'stream-gateway': 'sha256:go-stream-gateway',
    'dispatcher': 'sha256:go-dispatcher',
    'device-sim': 'sha256:go-device-sim',
}
OLD = {
    'fleetrelay-lab-control-api:candidate': 'sha256:old-control-api',
    'fleetrelay-lab-stream-gateway:candidate': 'sha256:old-stream-gateway',
    'fleetrelay-lab-dispatcher:candidate': 'sha256:old-dispatcher',
    'fleetrelay-lab-dispatcher:baseline': 'sha256:old-dispatcher-base',
}
PREFIX = 'p4-2-r1-'
IMAGE_SERVICES = ('control-api', 'stream-gateway', 'dispatcher', 'device-sim')


def _outside_home():
    """A home-style path that is not the repository root. Built so the source has no home path."""
    return '/' + 'home' + '/' + 'other' + '/src/Dockerfile'


def stack_images(root, go_ids, java_ids, note=None, opt=None):
    """Eight images.json records shaped like a stack build, with the root in each command."""
    rows = []
    root = Path(root)
    for side, ids in (('go', go_ids), ('java', java_ids)):
        dockerfile = 'go-service.Dockerfile' if side == 'go' else 'java-service.Dockerfile'
        for service in IMAGE_SERVICES:
            tag = f'fleetrelay-perf-{service}:{side}-6c455783be52'
            command = [
                'docker', 'build', '--progress=plain', '-f',
                str(root / 'deploy' / 'docker' / dockerfile),
                '--build-arg', f'SERVICE={service}',
                '-t', tag,
                str(root),
            ]
            rows.append({
                'service': service,
                'side': side,
                'tag': tag,
                'image_id': ids[service],
                'built_from': {'kind': 'fingerprint', 'value': '6c4557'},
                'git_sha': '489f533f',
                'fingerprint': '6c4557',
                'command': command,
                'log': f'build-{service}-{side}.log',
            })
    if note is not None:
        rows[0]['note'] = note
    if opt is not None:
        rows[0]['opt'] = opt
    return rows


def _images(path):
    rows = []
    for service, image_id in GO.items():
        rows.append({
            'service': service,
            'side': 'go',
            'tag': f'fleetrelay-{service}:go',
            'image_id': image_id,
            'build_log': f'{service}.log',
        })
    path.write_text(json.dumps(rows, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return rows


def _performance():
    runs = []
    for pair in range(1, 6):
        for variant in ('baseline', 'candidate'):
            runs.append({
                'pair': pair,
                'variant': variant,
                'p95_seconds': 0.04,
                'samples': list(range(100)),
            })
    return runs


class FakeProc:
    def __init__(self, code, timeout):
        self.pid = 4242
        self.returncode = None
        self.code = code
        self.timeout = timeout

    def wait(self, timeout=None):
        del timeout
        if self.timeout and self.returncode is None:
            raise subprocess.TimeoutExpired('frozen', 0)
        if self.returncode is None:
            self.returncode = self.code
        return self.returncode


class FakeDocker:
    def __init__(self):
        self.tags = {f'fleetrelay-{service}:go': image_id for service, image_id in GO.items()}
        self.tags.update(OLD)
        self.commands = []
        self.residue = ''
        self.down_code = 0
        self.inspect_nth = {}
        self.inspect_override = None

    def __call__(self, argv):
        argv = [str(part) for part in argv]
        self.commands.append(argv)
        if argv[:3] == ['docker', 'image', 'inspect']:
            tag = argv[-1]
            nth = self.inspect_nth.get(tag, 0) + 1
            self.inspect_nth[tag] = nth
            if self.inspect_override is not None:
                overridden = self.inspect_override(tag, nth)
                if overridden is not None:
                    return 0, overridden + '\n', ''
            image_id = self.tags.get(tag)
            if not image_id:
                return 1, '', 'missing'
            return 0, image_id + '\n', ''
        if argv[:2] == ['docker', 'tag']:
            self.tags[argv[3]] = argv[2]
            return 0, '', ''
        if argv[:2] == ['docker', 'rmi']:
            self.tags.pop(argv[2], None)
            return 0, '', ''
        if 'compose' in argv and 'down' in argv:
            if self.down_code != 0:
                return self.down_code, '', 'down failed'
            return 0, 'down\n', ''
        if argv[:2] == ['docker', 'ps']:
            return 0, (self.residue + '\n') if self.residue else '', ''
        if argv[:3] in (['docker', 'network', 'ls'], ['docker', 'volume', 'ls']):
            return 0, '', ''
        return 1, '', 'unexpected ' + ' '.join(argv)


class FrozenAttemptTest(unittest.TestCase):
    def setUp(self):
        self.labkit = frozen.load_labkit()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.images = self.root / 'images.json'
        _images(self.images)
        self.docker = FakeDocker()
        self.events = []
        self.signals = []
        self.locks = []
        self.mode = 'ok'
        self.script_code = 0
        self.script_started = False
        self.performance = None

    def tearDown(self):
        self.tmp.cleanup()

    def _docker(self, argv):
        self.events.append(tuple(str(part) for part in argv))
        return self.docker(argv)

    def _host(self, root, label, path):
        del root
        self.events.append(('host-state', label))
        Path(path).write_text(label + '\n', encoding='utf-8')
        return 0

    def _popen(self, argv, **kwargs):
        del kwargs
        self.script_started = True
        if self.mode == 'raise':
            raise RuntimeError('mid-run')
        if self.mode in ('ok', 'fail'):
            rel = argv[argv.index('--output') + 1]
            directory = self.root / rel
            directory.mkdir(parents=True, exist_ok=True)
            document = _performance() if self.performance is None else self.performance
            (directory / 'performance.json').write_text(json.dumps(document), encoding='utf-8')
        timeout = self.mode == 'timeout'
        code = self.script_code
        proc = FakeProc(code, timeout)

        def killpg(pid, sig):
            self.assertEqual(pid, proc.pid)
            self.signals.append(sig)
            self.events.append(('signal', sig))
            if sig == signal.SIGKILL:
                proc.returncode = -9
                proc.timeout = False

        self.killpg = killpg
        return proc

    def _run(self, prefix=PREFIX, timeout=15):
        def run_attempt(attempt, body, cleanup, lock=None):
            self.locks.append(lock)
            self.assertEqual(lock, self.labkit.DEFAULT_LOCK)
            code = 0
            try:
                result = body(attempt)
                code = 0 if result is None else int(result)
            except self.labkit.CheckFailed:
                code = 1
            except self.labkit.SetupError:
                code = 2
            except Exception:
                code = 2
            problems = list(cleanup(attempt) or [])
            if problems:
                code = 2
            attempt.record['exit_code'] = code
            if code == 0:
                attempt.record['verdict'] = 'passed'
            elif code == 1:
                attempt.record['verdict'] = 'failed'
            else:
                attempt.record['verdict'] = 'error'
            attempt.save()
            return code

        return frozen.frozen_attempt(
            prefix,
            self.images,
            timeout=timeout,
            root=self.root,
            docker=self._docker,
            popen=self._popen,
            killpg=lambda pid, sig: self.killpg(pid, sig),
            grace=0,
            host_state=self._host,
            run_attempt_fn=run_attempt,
            labkit_module=self.labkit,
            ledger=self.root / 'ledger.jsonl',
        )

    def _index(self, predicate):
        for index, event in enumerate(self.events):
            if predicate(event):
                return index
        raise AssertionError('event not found')

    def test_retag_map_points_shared_tags_at_the_go_ids(self):
        rows = json.loads(self.images.read_text(encoding='utf-8'))
        records = frozen.go_records(rows)

        def assertion():
            mapping = frozen.retag_map(records)
            self.assertEqual(set(mapping), set(closedloop.SHARED_TAGS))
            self.assertEqual(mapping['fleetrelay-lab-control-api:candidate'], GO['control-api'])
            self.assertEqual(mapping['fleetrelay-lab-stream-gateway:candidate'], GO['stream-gateway'])
            self.assertEqual(mapping['fleetrelay-lab-dispatcher:candidate'], GO['dispatcher'])
            self.assertEqual(mapping['fleetrelay-lab-dispatcher:baseline'], GO['dispatcher'])
            self.assertEqual(mapping['fleetrelay-lab-device-sim:candidate'], GO['device-sim'])

        assertion()
        with support.patched(frozen, 'retag_map', lambda records: {tag: 'sha256:wrong' for tag in closedloop.SHARED_TAGS}):
            with self.assertRaises(AssertionError):
                assertion()

    def test_success_restores_tags_and_brings_the_project_down(self):
        def assertion():
            self.events.clear()
            self.docker.tags = {f'fleetrelay-{service}:go': image_id for service, image_id in GO.items()}
            self.docker.tags.update(OLD)
            code = self._run()
            self.assertEqual(code, 0)
            self.assertEqual(self.locks[-1], self.labkit.DEFAULT_LOCK)
            label = PREFIX + 'frozen'
            out = self.root / 'build' / 'perf' / label
            record = json.loads((out / 'run.json').read_text(encoding='utf-8'))
            digest = hashlib.sha256(self.images.read_bytes()).hexdigest()
            self.assertEqual(record['images_sha256'], digest)
            self.assertEqual(record['images_json'], 'images.json')
            self.assertEqual(record['timeout'], 15)
            self.assertEqual(record['project'], f'frj-{label}')
            self.assertEqual(record['frozen_exit'], 0)
            self.assertEqual(record['frozen_argv'], [
                'python3', 'scripts/verify-docker-lab.py',
                '--phase', 'performance',
                '--project', f'frj-{label}',
                '--output', f'build/perf/{label}/raw',
            ])
            for service, image_id in GO.items():
                self.assertIn(image_id, record['go_image_ids'].values())
            tags = json.loads((out / 'shared-tags.json').read_text(encoding='utf-8'))
            self.assertEqual(tags['images_sha256'], digest)
            self.assertEqual(tags['before']['fleetrelay-lab-control-api:candidate'], OLD['fleetrelay-lab-control-api:candidate'])
            self.assertEqual(tags['during']['fleetrelay-lab-dispatcher:baseline'], GO['dispatcher'])
            self.assertEqual(tags['after']['fleetrelay-lab-device-sim:candidate'], None)
            self.assertEqual(tags['after'], tags['before'])
            down = frozen.compose_down_argv(f'frj-{label}')
            self.assertIn(tuple(down), self.events)
            self.assertEqual(self.docker.tags['fleetrelay-lab-control-api:candidate'], OLD['fleetrelay-lab-control-api:candidate'])
            self.assertNotIn('fleetrelay-lab-device-sim:candidate', self.docker.tags)
            rmi = [event for event in self.events if event[:2] == ('docker', 'rmi')]
            self.assertEqual(rmi, [('docker', 'rmi', 'fleetrelay-lab-device-sim:candidate')])
            before = self._index(lambda event: event[:1] == ('host-state',) and event[1].endswith('-before'))
            retag = self._index(lambda event: event[:2] == ('docker', 'tag') and event[2] in GO.values())
            cleaned = self._index(lambda event: event[:3] == ('docker', 'compose', '-p'))
            restored = self._index(lambda event: event[:2] == ('docker', 'tag') and event[2] in OLD.values())
            after = self._index(lambda event: event[:1] == ('host-state',) and event[1].endswith('-after'))
            self.assertLess(before, retag)
            self.assertLess(retag, cleaned)
            self.assertLess(cleaned, restored)
            self.assertLess(restored, after)

        assertion()
        with support.patched(frozen, 'cleanup_project', lambda project, log_path, docker: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_image_id_mismatch_does_not_retag(self):
        def assertion():
            self.events.clear()
            self.docker.tags['fleetrelay-control-api:go'] = 'sha256:wrong'
            code = self._run()
            self.assertEqual(code, 1)
            self.assertFalse(any(event[:2] == ('docker', 'tag') for event in self.events))
            self.assertFalse(any(event[:3] == ('docker', 'compose', '-p') for event in self.events))
            self.docker.tags['fleetrelay-control-api:go'] = GO['control-api']

        assertion()
        with support.patched(frozen, 'verify_go_image_ids', lambda docker, records: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_script_failure_still_restores_and_brings_the_project_down(self):
        def assertion():
            self.events.clear()
            self.docker.tags = {f'fleetrelay-{service}:go': image_id for service, image_id in GO.items()}
            self.docker.tags.update(OLD)
            self.mode = 'fail'
            self.script_code = 1
            code = self._run()
            self.mode = 'ok'
            self.script_code = 0
            self.assertEqual(code, 1)
            label = PREFIX + 'frozen'
            self.assertIn(tuple(frozen.compose_down_argv(f'frj-{label}')), self.events)
            self.assertEqual(self.docker.tags['fleetrelay-lab-dispatcher:candidate'], OLD['fleetrelay-lab-dispatcher:candidate'])
            record = json.loads((self.root / 'build' / 'perf' / label / 'run.json').read_text(encoding='utf-8'))
            self.assertIn('exited 1', record['cause'])

        assertion()
        with support.patched(frozen, 'cleanup_project', lambda project, log_path, docker: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_timeout_signals_the_group_and_records_the_cause(self):
        def assertion():
            self.events.clear()
            self.signals.clear()
            self.docker.tags = {f'fleetrelay-{service}:go': image_id for service, image_id in GO.items()}
            self.docker.tags.update(OLD)
            self.mode = 'timeout'
            code = self._run(timeout=7)
            self.mode = 'ok'
            self.assertEqual(code, 1)
            self.assertEqual(self.signals, [signal.SIGTERM, signal.SIGKILL])
            label = PREFIX + 'frozen'
            record = json.loads((self.root / 'build' / 'perf' / label / 'run.json').read_text(encoding='utf-8'))
            self.assertEqual(record['frozen_cause'], 'timed out after 7 s')
            self.assertIn(tuple(frozen.compose_down_argv(f'frj-{label}')), self.events)
            self.assertEqual(
                self.docker.tags['fleetrelay-lab-stream-gateway:candidate'],
                OLD['fleetrelay-lab-stream-gateway:candidate'],
            )

        assertion()
        with support.patched(frozen, 'run_in_group', lambda *args, **kwargs: (0, None)):
            with self.assertRaises(AssertionError):
                assertion()

    def test_exception_mid_run_restores_and_brings_the_project_down(self):
        def assertion():
            self.events.clear()
            self.docker.tags = {f'fleetrelay-{service}:go': image_id for service, image_id in GO.items()}
            self.docker.tags.update(OLD)
            self.mode = 'raise'
            code = self._run()
            self.mode = 'ok'
            self.assertEqual(code, 2)
            label = PREFIX + 'frozen'
            self.assertIn(tuple(frozen.compose_down_argv(f'frj-{label}')), self.events)
            self.assertNotIn('fleetrelay-lab-device-sim:candidate', self.docker.tags)
            self.assertTrue((self.root / 'build' / 'perf' / label / 'shared-tags.json').is_file())
            self.assertTrue(any(event[:1] == ('host-state',) and str(event[1]).endswith('-after') for event in self.events))

        assertion()
        with support.patched(frozen, 'cleanup_project', lambda project, log_path, docker: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_residue_exits_2(self):
        def assertion():
            self.docker.tags = {f'fleetrelay-{service}:go': image_id for service, image_id in GO.items()}
            self.docker.tags.update(OLD)
            self.docker.residue = 'frj-p4-2-r1-frozen-left'
            code = self._run()
            self.docker.residue = ''
            self.assertEqual(code, 2)
            self.assertEqual(self.docker.tags['fleetrelay-lab-control-api:candidate'], OLD['fleetrelay-lab-control-api:candidate'])

        assertion()
        with support.patched(frozen, 'residual_problems', lambda project, docker: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_prefix_must_start_with_p4_2_and_end_with_a_dash(self):
        def assertion():
            self.events.clear()
            code = self._run(prefix='nope-')
            self.assertEqual(code, 2)
            self.assertEqual(self.events, [])

        assertion()
        with support.patched(frozen, 'prefix_error', lambda prefix: None):
            with self.assertRaises(AssertionError):
                assertion()

    def _reset_tags(self):
        self.events.clear()
        self.script_started = False
        self.docker.inspect_nth = {}
        self.docker.tags = {f'fleetrelay-{service}:go': image_id for service, image_id in GO.items()}
        self.docker.tags.update(OLD)

    def test_short_sample_run_exits_1_and_names_the_run(self):
        runs = _performance()
        runs[3]['samples'] = list(range(99))
        self.performance = runs

        def assertion():
            self._reset_tags()
            code = self._run()
            self.assertEqual(code, 1)
            self.assertTrue(self.script_started)
            label = PREFIX + 'frozen'
            record = json.loads((self.root / 'build' / 'perf' / label / 'run.json').read_text(encoding='utf-8'))
            self.assertIn('row 3 pair 2 candidate', record['cause'])
            self.assertIn('99', record['cause'])

        assertion()
        with support.patched(frozen, 'performance_problems', lambda path: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_after_id_differing_from_before_exits_1(self):
        tag = 'fleetrelay-lab-control-api:candidate'

        def override(seen, nth):
            if seen == tag and nth == 3:
                return 'sha256:after-drift'
            return None

        def assertion():
            self._reset_tags()
            self.docker.inspect_override = override
            code = self._run()
            self.docker.inspect_override = None
            self.assertEqual(code, 1)
            self.assertTrue(self.script_started)
            label = PREFIX + 'frozen'
            record = json.loads((self.root / 'build' / 'perf' / label / 'run.json').read_text(encoding='utf-8'))
            self.assertIn(tag, record['cause'])
            self.assertEqual(self.docker.tags[tag], OLD[tag])

        assertion()
        with support.patched(closedloop, 'compare_shared_tags', lambda before, after: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_during_id_mismatch_does_not_start_the_script(self):
        tag = 'fleetrelay-lab-control-api:candidate'

        def override(seen, nth):
            if seen == tag and nth == 2:
                return 'sha256:during-drift'
            return None

        self._reset_tags()
        self.docker.inspect_override = override
        code = self._run()
        self.docker.inspect_override = None
        self.assertEqual(code, 1)
        self.assertFalse(self.script_started)
        label = PREFIX + 'frozen'
        self.assertIn(tuple(frozen.compose_down_argv(f'frj-{label}')), self.events)
        self.assertTrue(any(event[:2] == ('docker', 'ps') for event in self.events))
        self.assertTrue(any(event[:3] == ('docker', 'network', 'ls') for event in self.events))
        self.assertTrue(any(event[:3] == ('docker', 'volume', 'ls') for event in self.events))
        self.assertEqual(self.docker.tags[tag], OLD[tag])
        self.assertNotIn('fleetrelay-lab-device-sim:candidate', self.docker.tags)

    def test_attempt_records_the_published_images(self):
        home = _outside_home()
        java_ids = {service: f'sha256:java-{service}' for service in IMAGE_SERVICES}
        rows = stack_images(self.root, GO, java_ids, note=home)
        raw = json.dumps(rows).encode()
        self.images.write_bytes(raw)
        published = frozen.publishable_images(raw, self.root)

        def assertion():
            self._reset_tags()
            for row in rows:
                if row['side'] == 'go':
                    self.docker.tags[row['tag']] = row['image_id']
            code = self._run()
            self.assertEqual(code, 0, msg=self.root)
            label = PREFIX + 'frozen'
            out = self.root / 'build' / 'perf' / label
            self.assertEqual((out / 'images.json').read_bytes(), published)
            digest = hashlib.sha256(published).hexdigest()
            self.assertNotEqual(digest, hashlib.sha256(raw).hexdigest())
            record = json.loads((out / 'run.json').read_text(encoding='utf-8'))
            tags = json.loads((out / 'shared-tags.json').read_text(encoding='utf-8'))
            self.assertEqual(record['images_sha256'], digest)
            self.assertEqual(tags['images_sha256'], digest)
            self.assertEqual(self.images.read_bytes(), raw)

        assertion()
        with support.patched(frozen, 'publishable_images', lambda data, root: data):
            with self.assertRaises(AssertionError):
                assertion()


class PerformanceProblemsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, document):
        path = self.root / 'performance.json'
        path.write_text(json.dumps(document), encoding='utf-8')
        return path

    def test_valid_file_has_no_problem(self):
        path = self._write(_performance())
        self.assertEqual(frozen.performance_problems(path), [])

    def test_nine_runs_is_a_problem(self):
        path = self._write(_performance()[:9])
        problems = frozen.performance_problems(path)
        self.assertTrue(any('9 runs' in item for item in problems), problems)

    def test_ninety_nine_samples_names_the_row(self):
        runs = _performance()
        runs[0]['samples'] = list(range(99))
        path = self._write(runs)
        problems = frozen.performance_problems(path)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('row 0 pair 1 baseline', problems[0])
        self.assertIn('99', problems[0])

    def test_two_baseline_rows_for_one_pair(self):
        runs = _performance()
        for run in runs:
            if run['pair'] == 1 and run['variant'] == 'candidate':
                run['variant'] = 'baseline'
        path = self._write(runs)
        problems = frozen.performance_problems(path)
        self.assertEqual(problems, ['raw/performance.json is not 5 pairs of baseline and candidate'])

    def test_missing_file(self):
        path = self.root / 'missing' / 'performance.json'
        self.assertEqual(frozen.performance_problems(path), ['raw/performance.json is missing'])

    def test_not_a_list(self):
        path = self._write({'runs': []})
        self.assertEqual(frozen.performance_problems(path), ['raw/performance.json is not a JSON list'])


class PublishableImagesTest(unittest.TestCase):
    def test_rewrites_the_repository_root_and_a_home_prefix(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            go_ids = {service: f'sha256:go-{service}' for service in IMAGE_SERVICES}
            java_ids = {service: f'sha256:java-{service}' for service in IMAGE_SERVICES}
            home = _outside_home()
            rows = stack_images(root, go_ids, java_ids, note=home, opt='/opt/x')
            self.assertEqual(len(rows), 8)
            raw = json.dumps(rows).encode()
            out = frozen.publishable_images(raw, root)
            self.assertIn(b'<repo>/deploy/docker/', out)
            self.assertNotIn(str(root).encode(), out)
            self.assertNotIn(home.encode(), out)
            self.assertIn(b'~/src/Dockerfile', out)
            self.assertIn(b'/opt/x', out)
            self.assertEqual(frozen.publishable_images(out, root), out)


if __name__ == '__main__':
    unittest.main()
