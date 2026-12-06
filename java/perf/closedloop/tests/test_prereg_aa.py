"""P4-4 labels, the preregistration digest on every run, and the Java A/A image set. No Docker.

Each test names the rule it guards. A test either runs its assertion with a
``closedloop.RULES`` switch off (``support.assert_fails_when_rule_removed``)
or patches the guarded function back to its frozen form, and shows the
assertion then fails.
"""

from contextlib import redirect_stderr
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

import support

closedloop = support.load_closedloop()
import evidence_check
import perfstack
import test_evidence
import test_perfstack

run = support.load_run()


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _empty_drive(stack, warmup_seconds):
    del stack, warmup_seconds
    return closedloop.WorkloadResult(counted=[])


def _pin():
    return list(range(20, 28))


def _plain_side(calls):
    def run_side(side, run_label, body, **kwargs):
        calls.append((side, run_label, dict(kwargs)))
        return body(SimpleNamespace(device_side_image_ids={'device-1': 'sha256:d'}))
    return run_side


def _cli(argv, run_side=None):
    """``run.main`` with a fake run_side. Returns (exit code or None, stderr)."""
    errors = io.StringIO()
    with redirect_stderr(errors):
        try:
            run.main(argv, run_side=run_side or _plain_side([]), drive=_empty_drive, pin=_pin)
        except SystemExit as exc:
            return exc.code, errors.getvalue()
    return None, errors.getvalue()


def _assert_fails_without(test, rule, assertion):
    support.assert_fails_when_rule_removed(test, closedloop, rule, assertion)


class _RulesReset(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)
        self.tmp = tempfile.TemporaryDirectory(prefix='closedloop-p415-')
        self.dir = Path(self.tmp.name)
        self.prereg = self.dir / 'prereg.json'
        self.prereg.write_text('{"parameters": {}}\n', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()
        support.reset_rules(closedloop)

    def base(self, label, *extra):
        return [
            '--pairs', '1', '--warmup-seconds', '60', '--out', str(self.dir / 'out'),
            '--label', label, '--images', str(self.dir / 'images.json'), *extra,
        ]


class LabelTest(_RulesReset):

    def test_label_prefixes_accepted_and_refused(self):
        # Rule label_prefixes: p4-2- and p4-4- start; any other prefix is refused before anything starts.
        def assertion():
            calls = []
            code, _ = _cli(self.base('p4-2-x', '--first', 'go'), _plain_side(calls))
            self.assertIsNone(code)
            code, _ = _cli(self.base('p4-4-cal-gg', '--first', 'A', '--aa', '--prereg', str(self.prereg)),
                           _plain_side(calls))
            self.assertIsNone(code)
            self.assertEqual(len(calls), 4)
            for label in ('p4-3-x', 'p4-5-x', 'x-p4-2-', 'P4-2-x'):
                calls.clear()
                code, errors = _cli(self.base(label, '--first', 'go', '--prereg', str(self.prereg)),
                                    _plain_side(calls))
                self.assertEqual(code, 2, label)
                self.assertIn('--label must start with p4-2- or p4-4-', errors)
                self.assertEqual(calls, [])

        _assert_fails_without(self, 'label_prefixes', assertion)

    def test_p4_4_label_without_prereg_is_refused_before_anything_starts(self):
        # Rule counted_label_prereg: a p4-4- label needs --prereg; a p4-2- label does not.
        def assertion():
            calls = []
            code, errors = _cli(self.base('p4-4-gj', '--first', 'go'), _plain_side(calls))
            self.assertEqual(code, 2)
            self.assertIn('needs --prereg', errors)
            self.assertEqual(calls, [])
            self.assertFalse((self.dir / 'out').exists())
            code, _ = _cli(self.base('p4-2-gj', '--first', 'go'), _plain_side(calls))
            self.assertIsNone(code)

        _assert_fails_without(self, 'counted_label_prereg', assertion)

    def test_missing_prereg_file_is_refused(self):
        code, errors = _cli(self.base('p4-2-x', '--first', 'go', '--prereg', str(self.dir / 'absent.json')))
        self.assertEqual(code, 2)
        self.assertIn('is not a file', errors)


class AaImageSetCliTest(_RulesReset):

    def test_aa_image_set_without_aa_is_refused(self):
        # Rule aa_image_set_mode: --aa-image-set needs --aa, and only go or java are accepted.
        def assertion():
            calls = []
            code, errors = _cli(self.base('p4-2-x', '--first', 'go', '--aa-image-set', 'java'), _plain_side(calls))
            self.assertEqual(code, 2)
            self.assertIn('--aa-image-set needs --aa', errors)
            code, errors = _cli(self.base('p4-2-x', '--first', 'A', '--aa', '--aa-image-set', 'rust'),
                                _plain_side(calls))
            self.assertEqual(code, 2)
            self.assertIn('--aa-image-set must be go or java', errors)
            self.assertEqual(calls, [])

        _assert_fails_without(self, 'aa_image_set_mode', assertion)

    def test_help_lists_the_new_options(self):
        script = support.closedloop_dir() / 'run'
        completed = subprocess.run(
            ['python3', '-B', '-I', str(script), '--help'], check=False, capture_output=True, text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for flag in ('--prereg', '--aa-image-set'):
            self.assertIn(flag, completed.stdout)


class FakePerfkit(test_perfstack.FakePerfkit):
    """The perfstack test fake, plus the digest perfkit records when a run starts with prereg_path."""

    def run_measurement(self, label, **kwargs):
        if kwargs.get('prereg_path') is not None:
            self.attempt_record = dict(test_perfstack.ATTEMPT_RECORD)
            self.attempt_record['prereg_sha256'] = _sha(Path(kwargs['prereg_path']).read_bytes())
        return super().run_measurement(label, **kwargs)


def _sampling_fake(**kwargs):
    return FakePerfkit(test_perfstack._service_records(), write_samplers=test_perfstack._write_resource_samplers,
                       **kwargs)


class PreregWiringTest(test_perfstack.AffinityFaked):

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory(prefix='closedloop-p415-')
        self.root = Path(self.tmp.name)
        self.prereg = self.root / 'prereg.json'
        self.prereg.write_text('{"parameters": {"warmup_seconds": 60}}\n', encoding='utf-8')
        self.digest = _sha(self.prereg.read_bytes())

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def _run(self, label, first, *extra, fake=None):
        fake = fake or _sampling_fake()
        out = self.root / 'out' / label
        shutil.rmtree(out, ignore_errors=True)
        argv = [
            '--pairs', '1', '--first', first, '--warmup-seconds', '60', '--out', str(out),
            '--label', label, '--images', 'images.json', '--root', str(self.root), *extra,
        ]
        run.main(argv, drive=test_perfstack._counted_drive, load_perfkit=lambda root: fake)
        return fake, out

    def test_measurement_arguments_with_and_without_prereg(self):
        # Rule prereg_arguments: with a prereg path, run_measurement gets prereg_path, parameters and the planned
        # digest; the keywords bind to the repository's run_measurement; without it the six keywords are unchanged.
        perfkit = perfstack.load_perfkit(support.repo_root())

        def assertion():
            args, kwargs = perfstack.measurement_arguments(
                'p4-4-gj-p0-go', side='go', root='.', kind='go-vs-java', images='images.json',
                measure=lambda attempt, records: 0, prereg_path='prereg.json',
                parameters={'warmup_seconds': 120}, planned_digest='f' * 64,
            )
            inspect.signature(perfkit.run_measurement).bind(*args, **kwargs)
            self.assertEqual(kwargs.get('prereg_path'), 'prereg.json')
            self.assertEqual(kwargs.get('parameters'), {'warmup_seconds': 120})
            self.assertEqual(kwargs.get('planned_digest'), 'f' * 64)
            _args, plain = perfstack.measurement_arguments(
                'p4-2-gj-p0-go', side='go', root='.', kind='go-vs-java', images='images.json',
                measure=lambda attempt, records: 0,
            )
            self.assertEqual(set(plain), {'side', 'root', 'kind', 'device_side', 'images', 'measure'})

        _assert_fails_without(self, 'prereg_arguments', assertion)

    def test_aa_and_go_java_runs_pass_the_same_parameters_and_the_planned_digest(self):
        # Rules prereg_arguments and prereg_planned_digest: every run of both attempts passes prereg_path, the
        # run.json parameters without label, pairs and first (equal for A/A and Go/Java), and the digest.
        def assertion():
            fake_aa, out_aa = self._run('p4-4-cal-gg', 'A', '--aa', '--prereg', str(self.prereg))
            fake_gj, out_gj = self._run('p4-4-gj', 'go', '--prereg', str(self.prereg))
            calls = fake_aa.calls + fake_gj.calls
            self.assertEqual(len(calls), 4)
            for _label, kwargs in calls:
                self.assertEqual(kwargs.get('prereg_path'), self.prereg)
                self.assertEqual(kwargs.get('planned_digest'), self.digest)
                self.assertEqual(kwargs.get('parameters'), closedloop.measurement_parameters(60))
            for out in (out_aa, out_gj):
                for path in sorted(out.glob('*.run.json')):
                    meta = json.loads(path.read_text(encoding='utf-8'))
                    stripped = {key: value for key, value in meta['parameters'].items()
                                if key not in ('label', 'pairs', 'first')}
                    self.assertEqual(stripped, closedloop.measurement_parameters(60))

        for rule in ('prereg_arguments', 'prereg_planned_digest'):
            _assert_fails_without(self, rule, assertion)

    def test_without_prereg_the_calls_are_the_frozen_ones(self):
        fake, out = self._run('p4-2-gj', 'go')
        for _label, kwargs in fake.calls:
            self.assertEqual(set(kwargs), {'side', 'root', 'kind', 'device_side', 'images', 'measure'})
        for path in out.glob('*.run.json'):
            meta = json.loads(path.read_text(encoding='utf-8'))
            for field in closedloop.PREREG_RUN_FIELDS:
                self.assertNotIn(field, meta)

    def test_digest_is_read_once_before_pair_zero(self):
        # Rule prereg_planned_digest: a prereg.json changed during the attempt does not change the planned digest.
        def assertion():
            seen = []

            def run_side(side, run_label, body, planned_digest=None):
                seen.append(planned_digest)
                self.prereg.write_text(json.dumps({'changed': len(seen)}), encoding='utf-8')
                return body(SimpleNamespace(device_side_image_ids={'device-1': 'sha256:d'}))

            self.prereg.write_text('{"parameters": {"warmup_seconds": 60}}\n', encoding='utf-8')
            closedloop.run_attempt(
                pairs=2, first='go', warmup_seconds=60, out=self.root / 'twice', label='p4-4-gj',
                run_side=run_side, drive=_empty_drive, prereg=self.prereg,
            )
            self.assertEqual(seen, [self.digest] * 4)

        _assert_fails_without(self, 'prereg_planned_digest', assertion)

    def test_run_json_records_the_digests(self):
        # Rule prereg_recorded: every run records the planned digest; a run that reached its workload also records
        # the prereg_sha256 of its perf attempt; a failed run keeps the planned digest.
        def assertion():
            _fake, out = self._run('p4-4-gj', 'go', '--prereg', str(self.prereg))
            for side in ('go', 'java'):
                meta = json.loads((out / f'pair-00-{side}.run.json').read_text(encoding='utf-8'))
                self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
                self.assertEqual(meta.get('prereg_sha256'), self.digest)
            failing = _sampling_fake(code=1, call_measure=False)
            with self.assertRaises(closedloop.RunFailed):
                self._run('p4-4-gj-k0-t1', 'go', '--prereg', str(self.prereg), fake=failing)
            meta = json.loads((self.root / 'out' / 'p4-4-gj-k0-t1' / 'pair-00-go.run.json').read_text(
                encoding='utf-8'))
            self.assertEqual(meta['verdict'], 'failed')
            self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
            self.assertNotIn('prereg_sha256', meta)

        _assert_fails_without(self, 'prereg_recorded', assertion)


class FailedRunDigestTest(test_perfstack.AffinityFaked):
    """A failed run records its perf attempt's prereg_sha256 whenever it is known (review r1: R1-1, M16)."""

    def setUp(self):
        super().setUp()
        support.reset_rules(closedloop)
        self.tmp = tempfile.TemporaryDirectory(prefix='closedloop-p415-')
        self.root = Path(self.tmp.name)
        self.prereg = self.root / 'prereg.json'
        self.prereg.write_text('{"parameters": {"warmup_seconds": 60}}\n', encoding='utf-8')
        self.digest = _sha(self.prereg.read_bytes())
        self.other = 'e' * 64

    def tearDown(self):
        self.tmp.cleanup()
        support.reset_rules(closedloop)
        super().tearDown()

    def _meta(self, out, name='pair-00-go.run.json'):
        return json.loads((out / name).read_text(encoding='utf-8'))

    def _attempt(self, out, run_side, *, root=True, label='p4-4-gj'):
        shutil.rmtree(out, ignore_errors=True)
        with self.assertRaises(Exception):
            closedloop.run_attempt(
                pairs=1, first='go', warmup_seconds=60, out=out, label=label, run_side=run_side,
                drive=_empty_drive, root=self.root if root else None, prereg=self.prereg,
            )
        return self._meta(out)

    def _refusing_side(self, write_record):
        def run_side(side, run_label, body, planned_digest=None):
            del side, body, planned_digest
            if write_record:
                record = self.root / 'build' / 'perf' / run_label
                record.mkdir(parents=True, exist_ok=True)
                (record / 'run.json').write_text(json.dumps({'prereg_sha256': self.other}), encoding='utf-8')
            raise closedloop.RunFailed('prereg changed after scheduling')
        return run_side

    def test_a_run_refused_before_its_workload_records_the_perf_digest(self):
        # perfkit refused the run (prereg changed) after writing its record: the closed-loop run.json carries
        # the digest perfkit recorded, next to the planned one.
        def assertion():
            shutil.rmtree(self.root / 'build', ignore_errors=True)
            meta = self._attempt(self.root / 'refused', self._refusing_side(True), label='p4-4-gj-k0-t1')
            self.assertEqual(meta['verdict'], 'failed')
            self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
            self.assertEqual(meta.get('prereg_sha256'), self.other)

        assertion()
        with support.patched(closedloop, '_failed_prereg', lambda planned, stack, perf_dir: planned):
            with self.assertRaises(AssertionError):
                assertion()
        _assert_fails_without(self, 'prereg_recorded', assertion)

    def test_a_perf_record_value_that_is_not_a_digest_is_not_copied(self):
        # Review r2 (V2-1, N4): only a 64-hex-digit prereg_sha256 from perfkit's record is copied.
        def side(value):
            def run_side(side, run_label, body, planned_digest=None):
                del side, body, planned_digest
                record = self.root / 'build' / 'perf' / run_label
                record.mkdir(parents=True, exist_ok=True)
                (record / 'run.json').write_text(json.dumps({'prereg_sha256': value}), encoding='utf-8')
                raise closedloop.RunFailed('prereg changed after scheduling')
            return run_side

        def assertion():
            for number, value in enumerate(('not-a-digest', 'E' * 64, 'e' * 63, 7)):
                shutil.rmtree(self.root / 'build', ignore_errors=True)
                meta = self._attempt(self.root / f'bad-{number}', side(value), label=f'p4-4-gj-k0-t{number + 3}')
                self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
                self.assertNotIn('prereg_sha256', meta, value)

        assertion()
        with support.patched(closedloop, '_recorded_digest', lambda value: value):
            with self.assertRaises(AssertionError):
                assertion()

    def test_a_perf_directory_from_before_the_run_is_not_read(self):
        # A record left by an earlier attempt with the same run label is not this run's.
        stale = self.root / 'build' / 'perf' / 'p4-4-gj-k0-t2-p0-go'
        stale.mkdir(parents=True)
        (stale / 'run.json').write_text(json.dumps({'prereg_sha256': self.other}), encoding='utf-8')

        def assertion():
            meta = self._attempt(self.root / 'stale', self._refusing_side(False), label='p4-4-gj-k0-t2')
            self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
            self.assertNotIn('prereg_sha256', meta)

        assertion()

        def any_dir(root, run_label):
            return Path(root) / 'build' / 'perf' / run_label
        with support.patched(closedloop, '_fresh_perf_dir', any_dir):
            with self.assertRaises(AssertionError):
                assertion()

    def test_a_workload_that_raised_records_the_stack_digest(self):
        # The run reached its workload (perfkit recorded the digest on the attempt) and the workload raised.
        def failing_drive(stack, warmup_seconds):
            del stack, warmup_seconds
            raise closedloop.RunFailed('probe: workload raised')

        def assertion():
            fake = _sampling_fake()
            out = self.root / 'raised'
            shutil.rmtree(out, ignore_errors=True)
            shutil.rmtree(self.root / 'build', ignore_errors=True)
            argv = ['--pairs', '1', '--first', 'go', '--warmup-seconds', '60', '--out', str(out),
                    '--label', 'p4-4-gj', '--images', 'images.json', '--root', str(self.root),
                    '--prereg', str(self.prereg)]
            with self.assertRaises(closedloop.RunFailed):
                run.main(argv, drive=failing_drive, load_perfkit=lambda root: fake)
            meta = self._meta(out)
            self.assertEqual(meta['verdict'], 'failed')
            self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
            self.assertEqual(meta.get('prereg_sha256'), self.digest)

        assertion()
        with support.patched(closedloop, '_failed_prereg', lambda planned, stack, perf_dir: planned):
            with self.assertRaises(AssertionError):
                assertion()

    def _stack_side(self):
        def run_side(side, run_label, body, planned_digest=None):
            del side, planned_digest
            return body(SimpleNamespace(
                device_side_image_ids={'device-1': 'sha256:d'}, perf_attempt=f'build/perf/{run_label}',
                prereg_sha256=self.digest,
            ))
        return run_side

    def test_resource_failure_records_both_digests(self):
        # The workload finished and the resource summary failed (no sampler files): kept rows, both digests.
        def assertion():
            meta = self._attempt(self.root / 'resources', self._stack_side())
            self.assertEqual(meta['verdict'], 'failed')
            self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
            self.assertEqual(meta.get('prereg_sha256'), self.digest)

        _assert_fails_without(self, 'prereg_recorded', assertion)

    def test_resource_failure_with_kept_rows_removed_still_records_both_digests(self):
        # The removed-rule branch (keep_rows_on_resource_error off) writes the run without rows, with its digests.
        def assertion():
            with support.rule_off(closedloop, 'keep_rows_on_resource_error'):
                with support.patched(closedloop, 'require_rules_on', lambda: None):
                    meta = self._attempt(self.root / 'removed', self._stack_side())
            self.assertEqual(meta['verdict'], 'failed')
            self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
            self.assertEqual(meta.get('prereg_sha256'), self.digest)

        _assert_fails_without(self, 'prereg_recorded', assertion)

    def test_a_perf_attempt_without_a_root_records_both_digests(self):
        def assertion():
            meta = self._attempt(self.root / 'noroot', self._stack_side(), root=False)
            self.assertEqual(meta['verdict'], 'failed')
            self.assertIn('root is not', meta.get('cause', ''))
            self.assertEqual(meta.get('prereg_planned_sha256'), self.digest)
            self.assertEqual(meta.get('prereg_sha256'), self.digest)

        _assert_fails_without(self, 'prereg_recorded', assertion)


class JavaAaTest(test_perfstack.AffinityFaked):

    def test_java_aa_drives_java_on_both_halves_with_go_devices(self):
        # Rule aa_image_set: --aa-image-set java makes both halves perfkit side java and image_set java;
        # the devices stay go and the kind stays aa.
        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-aaj-') as tmp:
                fake = _sampling_fake()
                out = Path(tmp) / 'out'
                run.main(
                    ['--pairs', '1', '--first', 'A', '--aa', '--aa-image-set', 'java', '--warmup-seconds', '60',
                     '--out', str(out), '--label', 'p4-2-aaj', '--images', 'images.json', '--root', tmp],
                    drive=test_perfstack._counted_drive, load_perfkit=lambda root: fake,
                )
                self.assertEqual([label for label, _ in fake.calls], ['p4-2-aaj-p0-a', 'p4-2-aaj-p0-b'])
                for _label, kwargs in fake.calls:
                    self.assertEqual(kwargs['side'], 'java')
                    self.assertEqual(kwargs['device_side'], 'go')
                    self.assertEqual(kwargs['kind'], 'aa')
                for side in ('A', 'B'):
                    meta = json.loads((out / f'pair-00-{side}.run.json').read_text(encoding='utf-8'))
                    self.assertEqual(meta['image_set'], 'java')
                    self.assertEqual(meta['kind'], 'aa')
                    self.assertEqual(meta['side'], side)

        _assert_fails_without(self, 'aa_image_set', assertion)

    def test_default_aa_is_unchanged(self):
        for extra in ([], ['--aa-image-set', 'go']):
            with tempfile.TemporaryDirectory(prefix='closedloop-aag-') as tmp:
                fake = _sampling_fake()
                out = Path(tmp) / 'out'
                run.main(
                    ['--pairs', '1', '--first', 'A', '--aa', '--warmup-seconds', '60', '--out', str(out),
                     '--label', 'p4-2-aa', '--images', 'images.json', '--root', tmp, *extra],
                    drive=test_perfstack._counted_drive, load_perfkit=lambda root: fake,
                )
                self.assertEqual([kwargs['side'] for _label, kwargs in fake.calls], ['go', 'go'])
                for side in ('A', 'B'):
                    meta = json.loads((out / f'pair-00-{side}.run.json').read_text(encoding='utf-8'))
                    self.assertEqual(meta['image_set'], 'go')


# --- the repository's perfkit, with compose, the lock, the ledger and host state faked ----------------------------

def _git_root(base):
    root = Path(base) / 'repo'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True)
    subprocess.run(['git', '-C', str(root), 'config', 'user.email', 't@invalid'], check=True)
    subprocess.run(['git', '-C', str(root), 'config', 'user.name', 't'], check=True)
    (root / '.gitignore').write_text('build/\n', encoding='utf-8')
    subprocess.run(['git', '-C', str(root), 'add', '.gitignore'], check=True)
    subprocess.run(['git', '-C', str(root), 'commit', '-q', '-m', 'init'], check=True)
    return root


class _Sentinel(Exception):
    pass


class InjectedPerfkit:
    """The repository's perfkit. ``run_measurement`` gets fakes for everything outside the process.

    Compose calls are recorded in ``events``. ``inspect_image`` (the first
    step after the prereg comparison) records ``verify-images`` and stops the
    run, so a run that passed the comparison never reaches ``up``.
    """

    def __init__(self, real, side_dir):
        self._real = real
        self.side_dir = Path(side_dir)
        self.events = []

    def __getattr__(self, name):
        return getattr(self._real, name)

    def config_text(self):
        services = {}
        for name in self._real.STACK_SERVICES:
            services[name] = {'cpuset': self._real.PLANS['lab'][name], 'cpus': 1, 'mem_limit': 268435456,
                              'pids_limit': 128}
        return json.dumps({'services': services})

    def run_measurement(self, label, **kwargs):
        events = self.events
        config = self.config_text()

        def compose(argv, env):
            del env
            for word in ('config', 'up', 'down'):
                if word in argv:
                    events.append(word)
                    return (0, config, '') if word == 'config' else (0, '', '')
            raise AssertionError(list(argv))

        def save_host_state(_root, label_arg, path):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_text(f'label: {label_arg}\n', encoding='utf-8')
            return 0

        def inspect_image(tag):
            events.append('verify-images')
            raise _Sentinel(f'stopped after the prereg comparison at {tag}')

        cpus = set(self._real.RUNNER_CPUS)
        kwargs.update(
            lock=str(self.side_dir / 'lab.lock'), ledger=str(self.side_dir / 'ledger.jsonl'), env={},
            run_compose=compose, save_host_state=save_host_state, inspect_image=inspect_image,
            set_affinity=lambda pid, wanted: None, get_affinity=lambda pid: set(cpus),
        )
        return self._real.run_measurement(label, **kwargs)


class RealPerfkitPreregTest(test_perfstack.AffinityFaked):
    """The runner's arguments reach the repository's perfkit, which checks prereg.json before compose up."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory(prefix='closedloop-p415-real-')
        base = Path(self.tmp.name)
        self.root = _git_root(base)
        self.side_dir = base / 'side'
        self.side_dir.mkdir()
        self.real = perfstack.load_perfkit(support.repo_root())
        self.perfkit = InjectedPerfkit(self.real, self.side_dir)
        rows = []
        for service in ('control-api', 'dispatcher', 'stream-gateway', 'device-sim'):
            for side in ('go', 'java'):
                rows.append({'service': service, 'side': side, 'tag': f'lab-{service}-{side}',
                             'image_id': f'sha256:{service}-{side}'})
        self.images = self.side_dir / 'images.json'
        self.images.write_text(json.dumps(rows), encoding='utf-8')
        self.prereg = self.side_dir / 'prereg.json'

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def prereg_body(self, **changes):
        limits = self.real.expected_stack(json.loads(self.perfkit.config_text()), cpuset_plan='lab')
        services = self.real.STACK_SERVICES
        body = {
            'fingerprint': self.real.labkit.fingerprint(self.root),
            'image_ids': {row['tag']: row['image_id'] for row in json.loads(self.images.read_text())},
            'cpusets': {name: limits[name]['cpuset'] for name in services},
            'limits': {name: {key: limits[name][key] for key in ('cpuset', 'nano_cpus', 'memory', 'pids_limit')}
                       for name in services},
            'overrides': {},
            'parameters': closedloop.measurement_parameters(60),
        }
        body.update(changes)
        return body

    def write_prereg(self, body):
        self.prereg.write_text(json.dumps(body, sort_keys=True), encoding='utf-8')
        return _sha(self.prereg.read_bytes())

    def run_side(self):
        return perfstack.make_run_side(
            self.perfkit, root=self.root, images=str(self.images), aa=False, prereg=self.prereg,
            parameters=closedloop.measurement_parameters(60),
        )

    def perf_record(self, run_label):
        return json.loads((self.root / 'build' / 'perf' / run_label / 'run.json').read_text(encoding='utf-8'))

    def test_matching_prereg_passes_the_comparison_and_records_the_digest(self):
        digest = self.write_prereg(self.prereg_body())
        with self.assertRaises(closedloop.RunFailed):
            self.run_side()('go', 'lab-p415-ok-p0-go', lambda stack: closedloop.WorkloadResult(counted=[]),
                            planned_digest=digest)
        record = self.perf_record('lab-p415-ok-p0-go')
        self.assertIn('stopped after the prereg comparison', record['failure']['error'])
        self.assertEqual(record['prereg_sha256'], digest)
        self.assertEqual(record['parameters'], closedloop.measurement_parameters(60))
        self.assertEqual(record['cpusets'], self.prereg_body()['cpusets'])
        self.assertEqual(self.perfkit.events, ['config', 'verify-images'])

    def test_prereg_changed_after_scheduling_is_refused_before_compose(self):
        # Rule prereg_planned_digest: run_attempt reads the digest before pair 0; perfkit refuses the run whose
        # prereg.json changed since, before any compose call. Without the planned digest the run goes on.
        def assertion():
            self.write_prereg(self.prereg_body())
            run_side = self.run_side()
            self.count = getattr(self, 'count', 0) + 1
            label = f'lab-p415-c{self.count}'

            def changing(side, run_label, body, **kwargs):
                body_doc = self.prereg_body()
                body_doc['note'] = 'edited after scheduling'
                self.write_prereg(body_doc)
                return run_side(side, run_label, body, **kwargs)

            self.perfkit.events.clear()
            with self.assertRaises(closedloop.RunFailed):
                closedloop.run_attempt(
                    pairs=1, first='go', warmup_seconds=60, out=self.side_dir / label, label=label,
                    run_side=changing, drive=_empty_drive, root=self.root, prereg=self.prereg,
                )
            record = self.perf_record(f'{label}-p0-go')
            self.assertIn('prereg changed after scheduling', record['failure']['error'])
            self.assertEqual(self.perfkit.events, [])
            meta = json.loads((self.side_dir / label / 'pair-00-go.run.json').read_text(encoding='utf-8'))
            self.assertEqual(meta['verdict'], 'failed')
            self.assertNotEqual(meta['prereg_planned_sha256'], record['prereg_sha256'])

        _assert_fails_without(self, 'prereg_planned_digest', assertion)

    def test_a_field_mismatch_is_refused_with_the_field_named(self):
        # Rule prereg_arguments: perfkit compares the run with prereg.json and names the first differing field
        # before up; without prereg_path the comparison never runs.
        cases = {
            'fingerprint': {'fingerprint': '0' * 64},
            'image_ids': {'image_ids': {'lab-control-api-go': 'sha256:other'}},
            'parameters': {'parameters': closedloop.measurement_parameters(90)},
            'limits': None,
        }

        def assertion():
            for field, change in cases.items():
                if change is None:
                    body = self.prereg_body()
                    body['limits']['control-api']['memory'] = 1
                else:
                    body = self.prereg_body(**change)
                digest = self.write_prereg(body)
                label = f'lab-p415-{field.replace("_", "")}-p0-go'
                shutil.rmtree(self.root / 'build' / 'perf' / label, ignore_errors=True)
                self.perfkit.events.clear()
                with self.assertRaises(closedloop.RunFailed):
                    self.run_side()('go', label, lambda stack: closedloop.WorkloadResult(counted=[]),
                                    planned_digest=digest)
                record = self.perf_record(label)
                self.assertIn(f'{field} differs', record['failure']['error'])
                self.assertNotIn('up', self.perfkit.events)
                self.assertNotIn('verify-images', self.perfkit.events)

        _assert_fails_without(self, 'prereg_arguments', assertion)


# --- evidence check with a preregistration and a Java A/A attempt -------------------------------------------------

def _write_json(path, document):
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    path.chmod(0o644)


def arm_tree(evidence, prefix=test_evidence.PREFIX, note=None):
    """Add prereg.json, the digests and perf fields, and a Java A/A attempt to a valid evidence tree."""
    prereg = {
        'fingerprint': test_evidence.FINGERPRINT,
        'image_ids': {row['tag']: row['image_id'] for row in test_evidence._images_document()},
        'cpusets': {'control-api': '0-1'},
        'limits': {'control-api': {'cpuset': '0-1', 'nano_cpus': 1000000000, 'memory': 268435456,
                                   'pids_limit': 128}},
        'overrides': {},
        'parameters': closedloop.measurement_parameters(120),
    }
    if note is not None:
        prereg['note'] = note
    _write_json(evidence / 'prereg.json', prereg)
    digest = _sha((evidence / 'prereg.json').read_bytes())
    closed = evidence / 'closedloop'
    perf = evidence / 'perf'
    shutil.copytree(closed / (prefix + 'aa'), closed / (prefix + 'aaj'))
    for side in ('a', 'b'):
        shutil.copytree(perf / f'{prefix}aa-p0-{side}', perf / f'{prefix}aaj-p0-{side}')
    java_aa = closed / (prefix + 'aaj')
    for path in sorted(java_aa.glob('*.run.json')):
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['label'] = prefix + 'aaj'
        meta['parameters']['label'] = prefix + 'aaj'
        meta['run_label'] = meta['run_label'].replace(prefix + 'aa-', prefix + 'aaj-')
        meta['perf_attempt'] = meta['perf_attempt'].replace(prefix + 'aa-', prefix + 'aaj-')
        meta['image_set'] = 'java'
        meta['start'] = '2026-12-03T04:00:00Z'
        _write_json(path, meta)
    for side in ('a', 'b'):
        path = perf / f'{prefix}aaj-p0-{side}' / 'run.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        document['label'] = f'{prefix}aaj-p0-{side}'
        document['side'] = 'java'
        document['start'] = '2026-12-03T04:00:00Z'
        document['services'] = test_evidence._ready(test_evidence._services('go-vs-java', 'java'))
        _write_json(path, document)
    for path in sorted(closed.glob('*/*.run.json')):
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['prereg_planned_sha256'] = digest
        meta['prereg_sha256'] = digest
        _write_json(path, meta)
    for path in sorted(perf.glob('*/run.json')):
        document = json.loads(path.read_text(encoding='utf-8'))
        if document.get('kind') not in ('aa', 'go-vs-java'):
            continue
        document['prereg_sha256'] = digest
        for field in evidence_check.PREREG_FIELDS:
            document[field] = prereg[field]
        _write_json(path, document)
    test_evidence._retouch(evidence)
    return digest


def _edit(path, change):
    document = json.loads(path.read_text(encoding='utf-8'))
    change(document)
    _write_json(path, document)


class ArmedEvidenceTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)
        self.tmp = tempfile.TemporaryDirectory()
        self.evidence = test_evidence.build_tree(Path(self.tmp.name))['evidence']
        self.digest = arm_tree(self.evidence)
        self.prefix = test_evidence.PREFIX

    def tearDown(self):
        self.tmp.cleanup()
        support.reset_rules(closedloop)

    def _expect(self, needle, function, replacement=None):
        def assertion():
            problems = evidence_check.check(self.evidence)
            self.assertTrue(problems)
            self.assertTrue(any(needle in item for item in problems), problems)

        test_evidence._retouch(self.evidence)
        assertion()
        replacement = replacement or (lambda *args, **kwargs: [])
        with support.patched(evidence_check, function, replacement):
            test_evidence._retouch(self.evidence)
            with self.assertRaises(AssertionError):
                assertion()

    def test_armed_tree_with_java_aa_reports_nothing(self):
        self.assertTrue(evidence_check.prereg_armed(self.evidence))
        self.assertEqual(evidence_check.check(self.evidence), [])
        readme = (self.evidence / 'README.md').read_text(encoding='utf-8')
        self.assertIn('## Java A/A noise', readme)
        self.assertIn(f'attempt: {self.prefix}aaj', readme)
        self.assertIn(self.digest, readme)

    def test_unarmed_tree_is_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = test_evidence.build_tree(Path(tmp))['evidence']
            self.assertFalse(evidence_check.prereg_armed(evidence))
            readme = (evidence / 'README.md').read_text(encoding='utf-8')
            self.assertIn('The noise is Go only.', readme)
            self.assertNotIn('Java A/A', readme)

    def test_perf_digest_must_equal_the_committed_prereg(self):
        _edit(self.evidence / 'perf' / f'{self.prefix}gj-p0-java' / 'run.json',
              lambda doc: doc.update(prereg_sha256='0' * 64))
        self._expect(f'perf/{self.prefix}gj-p0-java/run.json: prereg_sha256', 'check_prereg_records')

    def test_failed_perf_attempt_must_carry_the_digest_too(self):
        # A refused or failed runner attempt has no completed closed-loop run; its own record is checked.
        failed = self.evidence / 'perf' / f'{self.prefix}gj-early-p0-go'
        shutil.copytree(self.evidence / 'perf' / f'{self.prefix}gj-p0-go', failed)

        def change(doc):
            doc.update(label=f'{self.prefix}gj-early-p0-go', verdict='failed', exit_code=1,
                       start='2026-12-03T02:30:00Z', failure={'step': 'up', 'error': 'compose up exited 1'})
        _edit(failed / 'run.json', change)
        test_evidence._retouch(self.evidence)
        self.assertEqual(evidence_check.check(self.evidence), [])
        _edit(failed / 'run.json', lambda doc: doc.pop('prereg_sha256'))
        self._expect(f'perf/{self.prefix}gj-early-p0-go/run.json: prereg_sha256', 'check_prereg_records')

    def test_perf_fields_must_equal_the_committed_prereg(self):
        _edit(self.evidence / 'perf' / f'{self.prefix}aa-p0-b' / 'run.json',
              lambda doc: doc['cpusets'].update({'control-api': '0-3'}))
        self._expect(f'perf/{self.prefix}aa-p0-b/run.json: cpusets differs from prereg.json', 'check_prereg_records')

    def test_prereg_alone_arms_the_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            evidence = test_evidence.build_tree(Path(tmp))['evidence']
            _write_json(evidence / 'prereg.json', {'parameters': {}})
            test_evidence._retouch(evidence)
            self.assertTrue(evidence_check.prereg_armed(evidence))
            problems = evidence_check.check(evidence)
            self.assertIn(f'no Java A/A closed-loop attempt for prefix {self.prefix}', problems)

    def test_closedloop_planned_digest_must_equal_the_committed_prereg(self):
        _edit(self.evidence / 'closedloop' / f'{self.prefix}aa' / 'pair-00-B.run.json',
              lambda meta: meta.pop('prereg_planned_sha256'))
        self._expect('prereg_planned_sha256', 'check_prereg_records')

    def test_closedloop_digest_must_equal_its_perf_copy(self):
        _edit(self.evidence / 'closedloop' / f'{self.prefix}gj' / 'pair-00-go.run.json',
              lambda meta: meta.update(prereg_sha256='1' * 64))
        self._expect('prereg_sha256', 'check_prereg_records')

    def test_changed_prereg_bytes_are_a_problem(self):
        path = self.evidence / 'prereg.json'
        path.write_text(path.read_text(encoding='utf-8') + ' ', encoding='utf-8')
        self._expect('prereg_sha256', 'check_prereg_records')

    def test_missing_prereg_is_a_problem_once_runs_carry_a_digest(self):
        (self.evidence / 'prereg.json').unlink()
        self._expect('prereg.json is missing', 'check_prereg_records')

    def test_perf_parameters_must_be_the_run_parameters(self):
        _edit(self.evidence / 'perf' / f'{self.prefix}aa-p0-a' / 'run.json',
              lambda doc: doc['parameters'].update(warmup_seconds=60))
        self._expect('are not the run parameters without label, pairs, first', 'check_prereg_records')

    def test_java_aa_run_on_the_go_image_set_is_a_problem(self):
        _edit(self.evidence / 'closedloop' / f'{self.prefix}aaj' / 'pair-00-B.run.json',
              lambda meta: meta.update(image_set='go'))
        self._expect("image_set 'go' != java", 'check_aa_image_sets')

    def test_java_aa_perf_copy_on_go_is_a_problem(self):
        def change(doc):
            doc['side'] = 'go'
            doc['services'] = test_evidence._ready(test_evidence._services('go-vs-java', 'go'))
        _edit(self.evidence / 'perf' / f'{self.prefix}aaj-p0-a' / 'run.json', change)
        self._expect("side 'go' != java", 'check_aa_image_sets')

    def test_java_aa_side_expects_java_application_images(self):
        # A/A image ids follow perfkit's side: the frozen _app_side (A/A is always Go) refuses the Java A/A copy.
        def frozen_app_side(document):
            if document.get('kind') in ('aa', 'frozen') or document.get('side') in ('A', 'B'):
                return 'go'
            return document.get('side') if document.get('side') in ('go', 'java') else 'go'

        self.assertEqual(evidence_check.check(self.evidence), [])
        with support.patched(evidence_check, '_app_side', frozen_app_side):
            problems = evidence_check.check(self.evidence)
        self.assertTrue(any('image id' in item and 'aaj' in item for item in problems), problems)

    def test_missing_java_aa_attempt_is_a_problem(self):
        shutil.rmtree(self.evidence / 'closedloop' / f'{self.prefix}aaj')
        for side in ('a', 'b'):
            shutil.rmtree(self.evidence / 'perf' / f'{self.prefix}aaj-p0-{side}')
        test_evidence._retouch(self.evidence)
        problems = evidence_check.check(self.evidence)
        self.assertIn(f'no Java A/A closed-loop attempt for prefix {self.prefix}', problems)
        with support.patched(evidence_check, 'prereg_armed', lambda evidence: False):
            test_evidence._retouch(self.evidence)
            self.assertNotIn(f'no Java A/A closed-loop attempt for prefix {self.prefix}',
                             evidence_check.check(self.evidence))

    # --- review r1 (V1-1, R1-1, R1-2) ----------------------------------------------------------------------------

    def test_java_aa_perf_copy_with_java_devices_is_a_problem(self):
        # M5: the devices of a Java A/A stay Go.
        _edit(self.evidence / 'perf' / f'{self.prefix}aaj-p0-a' / 'run.json',
              lambda doc: doc.update(device_side='java'))
        self._expect(f"perf/{self.prefix}aaj-p0-a/run.json: device_side 'java' != go", 'check_aa_image_sets')

    def _rewrite_prereg(self, change):
        """Change prereg.json and put its new digest on every record, so only the changed field differs."""
        path = self.evidence / 'prereg.json'
        _edit(path, change)
        digest = _sha(path.read_bytes())
        for item in sorted((self.evidence / 'closedloop').glob('*/*.run.json')):
            _edit(item, lambda meta: meta.update(prereg_planned_sha256=digest, prereg_sha256=digest))
        for item in sorted((self.evidence / 'perf').glob('*/run.json')):
            if json.loads(item.read_text(encoding='utf-8')).get('kind') in ('aa', 'go-vs-java'):
                _edit(item, lambda doc: doc.update(prereg_sha256=digest))
        return digest

    def test_perf_parameters_must_equal_the_committed_prereg(self):
        # M7: the parameters perfkit compared are the preregistered ones.
        self._rewrite_prereg(lambda doc: doc['parameters'].update(warmup_seconds=90))
        self._expect('parameters differs from prereg.json', 'check_prereg_records')

    def test_a_java_aa_attempt_alone_arms_the_checks(self):
        # M13: a Java A/A attempt arms the checks even when no file or record carries a digest.
        (self.evidence / 'prereg.json').unlink()
        for item in sorted((self.evidence / 'closedloop').glob('*/*.run.json')):
            _edit(item, lambda meta: [meta.pop(field, None) for field in closedloop.PREREG_RUN_FIELDS])
        for item in sorted((self.evidence / 'perf').glob('*/run.json')):
            _edit(item, lambda doc: doc.pop('prereg_sha256', None))
        test_evidence._retouch(self.evidence)
        self.assertTrue(evidence_check.prereg_armed(self.evidence))
        self.assertIn('prereg.json is missing', evidence_check.check(self.evidence))

        def frozen_armed(evidence_dir):
            # prereg_armed without the Java A/A clause.
            evidence = Path(evidence_dir)
            if (evidence / 'prereg.json').exists():
                return True
            for record in evidence_check._closedloop_records(evidence):
                for _name, meta in record['runs']:
                    if any(field in meta for field in closedloop.PREREG_RUN_FIELDS):
                        return True
            return any('prereg_sha256' in document
                       for _label, document in evidence_check._instrument_perf_records(evidence))
        with support.patched(evidence_check, 'prereg_armed', frozen_armed):
            test_evidence._retouch(self.evidence)
            self.assertNotIn('prereg.json is missing', evidence_check.check(self.evidence))

    def test_a_failed_closedloop_run_that_records_a_digest_records_the_committed_one(self):
        # R1-1: a failed run's prereg_sha256 (perfkit's record) is held to prereg.json like a failed perf attempt.
        # An earlier Go/Java attempt refused at its first run, as the runner writes it.
        early = self.evidence / 'closedloop' / f'{self.prefix}gj-early'
        closedloop.write_failed_run(
            early, pair=0, side='go', order=['go', 'java'], position=0, first='go', label=f'{self.prefix}gj-early',
            pairs=1, warmup_seconds=120, run_label=f'{self.prefix}gj-early-p0-go', cause='probe: refused',
            kind='go-vs-java', image_set='go', runner_cpus=list(range(20, 28)),
            prereg={'prereg_planned_sha256': self.digest, 'prereg_sha256': self.digest},
        )
        # (check_closedloop names the failed attempt; with the committed digest the prereg check is silent.)
        test_evidence._retouch(self.evidence)
        self.assertFalse(any('prereg' in item for item in evidence_check.check(self.evidence)))
        _edit(early / 'pair-00-go.run.json', lambda meta: meta.update(prereg_sha256='2' * 64))
        self._expect(f"closedloop/{self.prefix}gj-early/pair-00-go.run.json: prereg_sha256 '{'2' * 64}' != "
                     'prereg.json', 'check_prereg_records')

    def _supersede(self):
        """Move this armed tree below superseded/ as an earlier self-test with its prereg.json kept by digest."""
        old = self.evidence / 'prereg.json'
        digest = _sha(old.read_bytes())
        kept = self.evidence / 'superseded' / 'prereg'
        kept.mkdir(parents=True)
        old.rename(kept / f'{digest}.json')
        for part in ('perf', 'closedloop'):
            target = self.evidence / 'superseded' / part
            target.mkdir(parents=True)
            for path in sorted((self.evidence / part).iterdir()):
                path.rename(target / path.name.replace(self.prefix, 'p4-2-r0-', 1))
        return digest

    def test_superseded_runs_name_a_kept_prereg(self):
        # R1-2: the superseded runs' digest is the name of a file below superseded/prereg/.
        digest = self._supersede()
        problems = evidence_check.check_superseded(self.evidence, self.prefix)
        problems += evidence_check.check_superseded_prereg(self.evidence)
        self.assertEqual(problems, [])
        kept = self.evidence / 'superseded' / 'prereg' / f'{digest}.json'
        kept.unlink()
        problems = evidence_check.check_superseded_prereg(self.evidence)
        self.assertTrue(any('names no published prereg' in item and 'p4-2-r0-aa' in item for item in problems),
                        problems)
        self.assertTrue(any(item.startswith('superseded/perf/p4-2-r0-gj-p0-go/run.json: prereg_sha256')
                            for item in problems), problems)

    def test_a_kept_prereg_is_named_by_its_sha256_and_by_a_superseded_run(self):
        digest = self._supersede()
        kept = self.evidence / 'superseded' / 'prereg'
        (kept / f'{digest}.json').write_text('{"changed": true}\n', encoding='utf-8')
        self.assertTrue(any('differs from its name' in item
                            for item in evidence_check.check_superseded(self.evidence, self.prefix)))
        (kept / f'{digest}.json').unlink()
        (kept / 'prereg-old.json').write_text('{}\n', encoding='utf-8')
        self.assertIn('superseded/prereg/prereg-old.json is not named <SHA-256>.json',
                      evidence_check.check_superseded(self.evidence, self.prefix))
        (kept / 'prereg-old.json').unlink()
        stray = b'{"stray": true}\n'
        (kept / f'{_sha(stray)}.json').write_bytes(stray)
        self.assertIn(f'superseded/prereg/{_sha(stray)}.json is named by no superseded run',
                      evidence_check.check_superseded_prereg(self.evidence))

    def test_a_kept_prereg_that_is_not_a_json_object_is_a_problem(self):
        # Review r2 (V2-1, N8): a kept file named by its SHA-256 must still be a JSON object.
        self._supersede()
        kept = self.evidence / 'superseded' / 'prereg'
        for text in (b'[1, 2]\n', b'"prereg"\n', b'{not json\n'):
            path = kept / f'{_sha(text)}.json'
            path.write_bytes(text)
            self.assertIn(f'superseded/prereg/{path.name} is not a JSON object',
                          evidence_check.check_superseded(self.evidence, self.prefix))
            path.unlink()
        self.assertEqual(evidence_check.check_superseded(self.evidence, self.prefix), [])

    def test_a_failed_superseded_run_is_held_by_its_planned_digest(self):
        # Review r2 (V2-1, N12): a failed superseded closed-loop run has only prereg_planned_sha256; it must name
        # a published prereg too.
        self._supersede()
        run = self.evidence / 'superseded' / 'closedloop' / 'p4-2-r0-gj' / 'pair-00-go.run.json'
        unknown = '3' * 64

        def failed(meta):
            meta.update(verdict='failed', prereg_planned_sha256=unknown)
            meta.pop('prereg_sha256', None)
        _edit(run, failed)
        self.assertEqual(evidence_check.check_superseded_prereg(self.evidence), [
            f"superseded/closedloop/p4-2-r0-gj/pair-00-go.run.json: prereg_planned_sha256 '{unknown}' "
            'names no published prereg',
        ])

    def test_a_superseded_run_may_read_the_current_prereg(self):
        # Review r2 (V2-1, N13): runs superseded under the same prereg.json (a new prefix, same file) name the
        # current prereg.json, which is published; nothing below superseded/prereg/ is needed.
        digest = self._supersede()
        kept = self.evidence / 'superseded' / 'prereg'
        (kept / f'{digest}.json').rename(self.evidence / 'prereg.json')
        kept.rmdir()
        self.assertEqual(evidence_check.check_superseded(self.evidence, self.prefix), [])
        self.assertEqual(evidence_check.check_superseded_prereg(self.evidence), [])
        (self.evidence / 'prereg.json').unlink()
        self.assertTrue(evidence_check.check_superseded_prereg(self.evidence))

    def test_differential_uses_the_go_aa_attempt(self):
        # A later Java A/A attempt with a zero per-pair difference is not the differential's noise.
        java_aa = self.evidence / 'closedloop' / f'{self.prefix}aaj'
        meta_a = json.loads((java_aa / 'pair-00-A.run.json').read_text(encoding='utf-8'))
        shutil.copyfile(java_aa / meta_a['csv'], java_aa / 'pair-00-B.csv.gz')

        def same_as_a(meta):
            meta['timings_summary'] = meta_a['timings_summary']
            meta['resources'] = meta_a['resources']
        _edit(java_aa / 'pair-00-B.run.json', same_as_a)
        test_evidence._retouch(self.evidence)
        self.assertEqual(evidence_check.check(self.evidence), [])
        with support.patched(evidence_check, '_is_go_aa', evidence_check._is_aa):
            test_evidence._retouch(self.evidence)
            problems = evidence_check.check(self.evidence)
        self.assertTrue(any('differential' in item or 'A-A difference' in item for item in problems), problems)


if __name__ == '__main__':
    unittest.main()
