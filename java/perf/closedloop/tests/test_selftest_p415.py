"""Self-test additions: prereg on every instrument run, the Java A/A step, prereg.json, and moving published copies.

No Docker and no lab lock.
"""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import support
import test_evidence
import test_perfstack
import test_prereg_aa
from test_selftest import selftest

closedloop = support.load_closedloop()
import evidence_check
import perfstack


def _tree_digest(directory):
    """{relative path: SHA-256} of every file below ``directory``."""
    found = {}
    for dirpath, _dirnames, filenames in os.walk(directory):
        for name in filenames:
            path = Path(dirpath) / name
            found[path.relative_to(directory).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _copy_publish(src, target, root):
    del root
    if Path(target).exists():
        shutil.rmtree(target)
    shutil.copytree(src, target)
    return 0


class PlanTest(unittest.TestCase):

    def _plan(self, *extra, run_code=0):
        calls = []

        def frozen_attempt(prefix, images, timeout=None, root=None):
            del prefix, images, timeout, root
            calls.append('frozen')
            return 0

        def run_main(argv):
            calls.append(list(argv))
            return run_code

        with tempfile.TemporaryDirectory() as tmp:
            images = Path(tmp) / 'images.json'
            images.write_text('[]\n', encoding='utf-8')
            code = selftest.main(
                ['plan', '--prefix', 'p4-2-r7-', '--images', str(images), '--root', tmp, *extra],
                frozen_attempt=frozen_attempt, run_main=run_main,
            )
        return code, calls

    def test_plan_with_prereg_passes_it_to_every_instrument_run_and_ends_with_java_aa(self):
        def assertion():
            code, calls = self._plan('--prereg', 'docs/evidence/x/prereg.json')
            self.assertEqual(code, 0)
            self.assertEqual(calls[0], 'frozen')
            self.assertEqual(len(calls), 4)
            labels = [argv[argv.index('--label') + 1] for argv in calls[1:]]
            self.assertEqual(labels, ['p4-2-r7-aa', 'p4-2-r7-gj', 'p4-2-r7-aaj'])
            for argv in calls[1:]:
                self.assertEqual(argv[argv.index('--prereg') + 1], 'docs/evidence/x/prereg.json')
            java = calls[3]
            self.assertIn('--aa', java)
            self.assertEqual(java[java.index('--aa-image-set') + 1], 'java')
            self.assertEqual(java[java.index('--pairs') + 1], '1')
            self.assertEqual(java[java.index('--first') + 1], 'A')
            self.assertNotIn('--aa-image-set', calls[1])

        assertion()
        with support.patched(selftest, 'cmd_aaj', lambda args, run_main: 0):
            with self.assertRaises(AssertionError):
                assertion()

    def test_plan_without_prereg_is_the_frozen_plan(self):
        code, calls = self._plan()
        self.assertEqual(code, 0)
        self.assertEqual(len(calls), 3)
        for argv in calls[1:]:
            self.assertNotIn('--prereg', argv)
            self.assertNotIn('--aa-image-set', argv)

    def test_java_aa_does_not_run_after_a_failed_go_java_attempt(self):
        code, calls = self._plan('--prereg', 'prereg.json', run_code=1)
        self.assertEqual(code, 1)
        self.assertEqual(len(calls), 2)


class PreregFileTest(test_perfstack.AffinityFaked):
    """selftest prereg writes what the repository's perfkit compares when a run starts."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory(prefix='closedloop-p415-prereg-')
        base = Path(self.tmp.name)
        self.root = test_prereg_aa._git_root(base)
        self.side_dir = base / 'side'
        self.side_dir.mkdir()
        self.real = perfstack.load_perfkit(support.repo_root())
        self.perfkit = test_prereg_aa.InjectedPerfkit(self.real, self.side_dir)
        config = self.perfkit.config_text()
        real = self.real

        class WithCompose(test_prereg_aa.InjectedPerfkit):
            def merged_config(self, root, override_path=None, env=None, run=None, stack_file=None,
                              include_stack=True):
                del run
                return real.merged_config(root, override_path, env=env, stack_file=stack_file,
                                          include_stack=include_stack, run=lambda argv, env: (0, config, ''))

        self.perfkit.__class__ = WithCompose
        rows = []
        for service in ('control-api', 'dispatcher', 'stream-gateway', 'device-sim'):
            for side in ('go', 'java'):
                rows.append({'service': service, 'side': side, 'tag': f'lab-{service}-{side}',
                             'image_id': f'sha256:{service}-{side}'})
        self.images = self.side_dir / 'images.json'
        self.images.write_text(json.dumps(rows), encoding='utf-8')
        self.out = self.side_dir / 'prereg.json'

    def tearDown(self):
        self.tmp.cleanup()
        super().tearDown()

    def write(self, warmup=None):
        argv = ['prereg', '--images', str(self.images), '--out', str(self.out), '--root', str(self.root)]
        if warmup is not None:
            argv.extend(['--warmup-seconds', str(warmup)])
        args = selftest._parser().parse_args(argv)
        return selftest.cmd_prereg(args, load_perfkit=lambda root: self.perfkit, now='2026-12-05T12:00:00Z')

    def test_written_prereg_is_accepted_by_perfkit_at_run_start(self):
        self.assertEqual(self.write(), 0)
        document = json.loads(self.out.read_text(encoding='utf-8'))
        self.assertEqual(document['parameters'], closedloop.measurement_parameters(closedloop.DEFAULT_WARMUP_SECONDS))
        self.assertEqual(len(document['image_ids']), 8)
        self.assertEqual(document['overrides'], {})
        digest = hashlib.sha256(self.out.read_bytes()).hexdigest()
        run_side = perfstack.make_run_side(
            self.perfkit, root=self.root, images=str(self.images), aa=False, prereg=self.out,
            parameters=closedloop.measurement_parameters(closedloop.DEFAULT_WARMUP_SECONDS),
        )
        with self.assertRaises(closedloop.RunFailed):
            run_side('java', 'lab-p415-pre-p0-java', lambda stack: closedloop.WorkloadResult(counted=[]),
                     planned_digest=digest)
        record = json.loads((self.root / 'build' / 'perf' / 'lab-p415-pre-p0-java' / 'run.json').read_text(
            encoding='utf-8'))
        self.assertIn('stopped after the prereg comparison', record['failure']['error'])
        self.assertEqual(record['prereg_sha256'], digest)

    def test_a_different_warmup_is_refused_by_perfkit_naming_parameters(self):
        self.assertEqual(self.write(warmup=90), 0)
        digest = hashlib.sha256(self.out.read_bytes()).hexdigest()
        run_side = perfstack.make_run_side(
            self.perfkit, root=self.root, images=str(self.images), aa=False, prereg=self.out,
            parameters=closedloop.measurement_parameters(120),
        )
        with self.assertRaises(closedloop.RunFailed):
            run_side('go', 'lab-p415-warm-p0-go', lambda stack: closedloop.WorkloadResult(counted=[]),
                     planned_digest=digest)
        record = json.loads((self.root / 'build' / 'perf' / 'lab-p415-warm-p0-go' / 'run.json').read_text(
            encoding='utf-8'))
        self.assertIn('parameters differs', record['failure']['error'])

    def test_prereg_is_written_once(self):
        self.assertEqual(self.write(), 0)
        before = self.out.read_bytes()
        self.assertEqual(self.write(warmup=90), 2)
        self.assertEqual(self.out.read_bytes(), before)


class SupersedePublishedTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = self.base / 'src'
        test_evidence.build_tree(self.source, evidence=False, prefix='p4-2-r0-')
        self.built = test_evidence.build_tree(self.source, evidence=False)
        self.dest = self.base / 'docs' / 'evidence' / '2026-12-05-phase4-closed-loop-instrument'

    def tearDown(self):
        self.tmp.cleanup()

    def publish(self, prefix, *extra):
        argv = ['publish', '--prefix', prefix, '--to', str(self.dest), '--root', str(self.source),
                '--images', str(self.built['images']), *extra]
        return selftest.main(argv, read_ledger=lambda p, r: [], lab_publish=_copy_publish, names=['secret-host'])

    def test_published_copies_move_below_superseded_byte_for_byte(self):
        self.assertEqual(self.publish('p4-2-r0-'), 0)
        older = self.dest / 'superseded' / 'perf' / 'p4-2-rx-frozen'
        older.mkdir(parents=True)
        (older / 'run.json').write_text('{"label": "p4-2-rx-frozen", "kind": "frozen"}\n', encoding='utf-8')
        before = {part: {path.name: _tree_digest(path) for path in (self.dest / part).iterdir()}
                  for part in ('perf', 'closedloop')}
        older_digest = _tree_digest(older)
        self.assertEqual(self.publish(self.built['prefix'], '--supersede-published'), 0)
        for part, copies in before.items():
            for name, digest in copies.items():
                self.assertFalse((self.dest / part / name).exists())
                self.assertEqual(_tree_digest(self.dest / 'superseded' / part / name), digest, name)
        self.assertEqual(_tree_digest(older), older_digest)
        self.assertTrue((self.dest / 'closedloop' / (self.built['prefix'] + 'aa')).is_dir())
        self.assertEqual(evidence_check.check(self.dest), [])

    def test_without_the_option_the_published_copies_are_dropped(self):
        self.assertEqual(self.publish('p4-2-r0-'), 0)
        self.assertEqual(self.publish(self.built['prefix']), 0)
        self.assertFalse((self.dest / 'superseded').exists())

    def test_a_copy_already_below_superseded_is_refused_and_nothing_moves(self):
        self.assertEqual(self.publish('p4-2-r0-'), 0)
        clash = self.dest / 'superseded' / 'closedloop' / 'p4-2-r0-aa'
        clash.mkdir(parents=True)
        before = _tree_digest(self.dest)
        self.assertEqual(self.publish(self.built['prefix'], '--supersede-published'), 1)
        self.assertEqual(_tree_digest(self.dest), before)

    def test_prereg_with_an_absolute_path_or_a_local_name_is_refused(self):
        self.assertEqual(self.publish('p4-2-r0-'), 0)
        for text in ('{"images": "/abs/images.json"}', '{"note": "built on secret-host"}'):
            (self.dest / 'prereg.json').write_text(text, encoding='utf-8')
            before = _tree_digest(self.dest)
            self.assertEqual(self.publish(self.built['prefix'], '--supersede-published'), 1)
            self.assertEqual(_tree_digest(self.dest), before)


class RepublishPreregTest(unittest.TestCase):
    """publish --prereg: the earlier prereg.json stays published below superseded/prereg/ (review r1: R1-2)."""

    publish = SupersedePublishedTest.publish
    tearDown = SupersedePublishedTest.tearDown

    def setUp(self):
        SupersedePublishedTest.setUp(self)
        # An armed r0 publication (prereg P0), then an armed r1 source tree whose runs read P1.
        self.assertEqual(self.publish('p4-2-r0-'), 0)
        self.p0 = test_prereg_aa.arm_tree(self.dest, prefix='p4-2-r0-')
        self.assertEqual(evidence_check.check(self.dest), [])
        self.p1 = test_prereg_aa.arm_tree(self.source / 'build', prefix=self.built['prefix'], note='r1')
        self.assertNotEqual(self.p0, self.p1)
        self.new = self.source / 'build' / 'prereg.json'

    def test_republish_moves_the_earlier_prereg_by_digest_and_publishes_the_new_one(self):
        before = (self.dest / 'prereg.json').read_bytes()
        self.assertEqual(self.publish(self.built['prefix'], '--supersede-published', '--prereg', str(self.new)), 0)
        kept = self.dest / 'superseded' / 'prereg' / f'{self.p0}.json'
        self.assertEqual(kept.read_bytes(), before)
        self.assertEqual((self.dest / 'prereg.json').read_bytes(), self.new.read_bytes())
        self.assertTrue((self.dest / 'superseded' / 'closedloop' / 'p4-2-r0-aaj').is_dir())
        self.assertEqual(evidence_check.check(self.dest), [])
        readme = (self.dest / 'README.md').read_text(encoding='utf-8')
        self.assertIn(f'superseded/prereg/{self.p0}.json', readme)
        self.assertIn(self.p1, readme)
        # The full check holds the superseded runs to the kept file.
        kept.unlink()
        test_evidence._retouch(self.dest)
        problems = evidence_check.check(self.dest)
        self.assertTrue(any(item.startswith('superseded/closedloop/p4-2-r0-aa/') and 'names no published prereg' in item
                            for item in problems), problems)

    def test_a_different_prereg_without_supersede_is_refused_and_nothing_changes(self):
        before = _tree_digest(self.dest)
        self.assertEqual(self.publish(self.built['prefix'], '--prereg', str(self.new)), 1)
        self.assertEqual(_tree_digest(self.dest), before)

    def test_a_kept_prereg_that_exists_is_refused_and_nothing_moves(self):
        clash = self.dest / 'superseded' / 'prereg' / f'{self.p0}.json'
        clash.parent.mkdir(parents=True)
        clash.write_bytes((self.dest / 'prereg.json').read_bytes())
        before = _tree_digest(self.dest)
        self.assertEqual(self.publish(self.built['prefix'], '--supersede-published', '--prereg', str(self.new)), 1)
        self.assertEqual(_tree_digest(self.dest), before)

    def test_the_same_prereg_moves_nothing(self):
        self.assertEqual(self.publish(self.built['prefix'], '--supersede-published', '--prereg', str(self.new)), 0)
        before = _tree_digest(self.dest / 'superseded')
        self.assertEqual(self.publish(self.built['prefix'], '--supersede-published', '--prereg', str(self.new)), 0)
        self.assertEqual(_tree_digest(self.dest / 'superseded'), before)
        self.assertEqual((self.dest / 'prereg.json').read_bytes(), self.new.read_bytes())

    def test_a_new_prereg_with_an_absolute_path_or_a_local_name_is_refused(self):
        for text in ('{"images": "/abs/images.json"}', '{"note": "built on secret-host"}'):
            bad = self.base / 'bad.json'
            bad.write_text(text, encoding='utf-8')
            before = _tree_digest(self.dest)
            self.assertEqual(self.publish(self.built['prefix'], '--supersede-published', '--prereg', str(bad)), 1)
            self.assertEqual(_tree_digest(self.dest), before)

    def test_without_prereg_the_published_prereg_stays(self):
        # The r1 runs read P1, so the check then names every run (exit 1); prereg.json is not touched.
        before = (self.dest / 'prereg.json').read_bytes()
        with contextlib.redirect_stdout(io.StringIO()) as shown:
            self.assertEqual(self.publish(self.built['prefix'], '--supersede-published'), 1)
        self.assertIn('prereg_sha256', shown.getvalue())
        self.assertEqual((self.dest / 'prereg.json').read_bytes(), before)
        self.assertFalse((self.dest / 'superseded' / 'prereg').exists())


if __name__ == '__main__':
    unittest.main()
