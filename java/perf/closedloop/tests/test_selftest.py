"""Self-test command: help, plan stop, and publish. No Docker and no lab lock."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest

import support
import test_evidence
import test_frozen
import frozen

import importlib.util
from importlib.machinery import SourceFileLoader


def _load_selftest():
    path = support.closedloop_dir() / 'selftest'
    loader = SourceFileLoader('closedloop_selftest', str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


selftest = _load_selftest()


class SelftestTest(unittest.TestCase):
    def test_help_under_isolated_python_lists_the_subcommands(self):
        completed = subprocess.run(
            ['python3', '-B', '-I', str(support.closedloop_dir() / 'selftest'), '--help'],
            cwd=support.repo_root(),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for name in ('frozen', 'aa', 'gj', 'plan', 'publish'):
            self.assertIn(name, completed.stdout)

    def test_subcommands_import_their_modules_under_isolated_python(self):
        # python3 -I leaves the script's directory off sys.path; frozen must still import.
        with tempfile.TemporaryDirectory() as tmp:
            completed = subprocess.run(
                ['python3', '-B', '-I', str(support.closedloop_dir() / 'selftest'), 'frozen',
                 '--prefix', 'p4-2-zz-', '--images', str(Path(tmp) / 'missing.json')],
                cwd=tmp,
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertIn('images.json is missing', completed.stderr)
        self.assertNotIn('ModuleNotFoundError', completed.stderr)

    def test_default_root_is_the_repository(self):
        seen = {}

        def frozen_attempt(prefix, images, timeout=None, root=None):
            del prefix, images, timeout
            seen['root'] = root
            return 0

        self.assertEqual(selftest.repo_root(), support.repo_root())
        code = selftest.main(['frozen', '--prefix', 'p4-2-zz-', '--images', 'images.json'],
                             frozen_attempt=frozen_attempt)
        self.assertEqual(code, 0)
        self.assertEqual(Path(seen['root']), support.repo_root())
        self.assertTrue((Path(seen['root']) / 'scripts' / 'verify-docker-lab.py').is_file())

    def test_plan_stops_at_the_first_failed_step(self):
        calls = []

        def frozen_attempt(prefix, images, timeout=None, root=None):
            del prefix, images, timeout, root
            calls.append('frozen')
            return 1

        def run_main(argv):
            calls.append(list(argv))
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            images = Path(tmp) / 'images.json'
            images.write_text('[]\n', encoding='utf-8')
            code = selftest.main(
                ['plan', '--prefix', 'p4-2-r1-', '--images', str(images), '--root', tmp],
                frozen_attempt=frozen_attempt,
                run_main=run_main,
            )
        self.assertEqual(code, 1)
        self.assertEqual(calls, ['frozen'])

    def test_plan_runs_aa_before_gj(self):
        calls = []

        def frozen_attempt(prefix, images, timeout=None, root=None):
            del prefix, images, timeout, root
            calls.append('frozen')
            return 0

        def run_main(argv):
            calls.append(list(argv))
            return 1

        with tempfile.TemporaryDirectory() as tmp:
            images = Path(tmp) / 'images.json'
            images.write_text('[]\n', encoding='utf-8')
            code = selftest.main(
                ['plan', '--prefix', 'p4-2-r1-', '--images', str(images), '--root', tmp, '--warmup-seconds', '120'],
                frozen_attempt=frozen_attempt,
                run_main=run_main,
            )
        self.assertEqual(code, 1)
        self.assertEqual(calls[0], 'frozen')
        self.assertIn('--aa', calls[1])
        self.assertIn('--pairs', calls[1])
        self.assertEqual(calls[1][calls[1].index('--pairs') + 1], '5')
        self.assertIn('--warmup-seconds', calls[1])
        self.assertEqual(len(calls), 2)

    def test_prefix_without_a_trailing_dash_is_refused(self):
        code = selftest.main(
            ['frozen', '--prefix', 'p4-2-r1', '--images', 'images.json'],
            frozen_attempt=lambda *args, **kwargs: 0,
        )
        self.assertEqual(code, 2)

    def test_publish_copies_attempts_and_check_py_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'src'
            built = test_evidence.build_tree(source, evidence=False)
            dest = tmp / 'docs' / 'evidence' / '2026-12-03-phase4-closed-loop-instrument'
            package = support.closedloop_dir()
            module_root = tmp / 'java' / 'perf' / 'closedloop'
            module_root.mkdir(parents=True)
            for name in test_evidence.MODULES:
                shutil.copyfile(package / name, module_root / name)

            def lab_publish(src, target, root):
                del root
                if Path(target).exists():
                    shutil.rmtree(target)
                shutil.copytree(src, target)
                return 0

            code = selftest.main(
                [
                    'publish', '--prefix', built['prefix'], '--to', str(dest),
                    '--root', str(source), '--images', str(built['images']),
                ],
                read_ledger=lambda prefix, root: [],
                lab_publish=lab_publish,
                names=[],
            )
            self.assertEqual(code, 0, msg=dest)
            self.assertEqual(evidence_mode(dest), [])
            completed = subprocess.run(
                ['python3', '-B', str(dest / 'check.py')],
                cwd=source,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
            mode = (dest / 'check.py').stat().st_mode
            self.assertEqual(mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH), 0)

    def _publish_with_superseded(self, tmp, superseded):
        source = tmp / 'src'
        old = test_evidence.build_tree(source, evidence=False, prefix='p4-2-r0-')
        built = test_evidence.build_tree(source, evidence=False)
        dest = tmp / 'docs' / 'evidence' / '2026-12-03-phase4-closed-loop-instrument'

        def lab_publish(src, target, root):
            del root
            if Path(target).exists():
                shutil.rmtree(target)
            shutil.copytree(src, target)
            return 0

        argv = [
            'publish', '--prefix', built['prefix'], '--to', str(dest),
            '--root', str(source), '--images', str(built['images']),
        ]
        for prefix in superseded:
            argv.extend(['--superseded', prefix])
        code = selftest.main(argv, read_ledger=lambda prefix, root: [], lab_publish=lab_publish, names=[])
        return code, dest, old, built

    def test_publish_puts_an_earlier_prefix_below_superseded(self):
        import evidence_check
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            code, dest, old, built = self._publish_with_superseded(tmp, [old_prefix := 'p4-2-r0-'])
            self.assertEqual(code, 0, msg=dest)
            self.assertTrue((dest / 'superseded' / 'closedloop' / (old_prefix + 'aa')).is_dir())
            self.assertTrue((dest / 'superseded' / 'perf' / (old_prefix + 'frozen') / 'run.json').is_file())
            self.assertFalse((dest / 'closedloop' / (old_prefix + 'aa')).exists())
            self.assertFalse((dest / 'perf' / (old_prefix + 'frozen')).exists())
            readme = (dest / 'README.md').read_text(encoding='utf-8')
            self.assertIn('## Superseded', readme)
            self.assertIn('closedloop/' + old_prefix + 'aa', readme)
            # A closed-loop run.json without ``start`` takes it from its published perf attempt.
            target = dest / 'closedloop' / (built['prefix'] + 'aa')
            perf_starts = []
            for meta_path in target.glob('*.run.json'):
                meta = json.loads(meta_path.read_text(encoding='utf-8'))
                perf_starts.append(json.loads((dest / 'perf' / meta['run_label'] / 'run.json').read_text(encoding='utf-8'))['start'])
                meta.pop('start', None)
                meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            record = [r for r in evidence_check._closedloop_records(dest) if r['label'] == built['prefix'] + 'aa'][0]
            self.assertEqual(record['start'], min(perf_starts))
            self.assertNotEqual(record['start'], '')
            self.assertEqual(evidence_check.check(dest), [])
            # Overlapping prefixes are refused before anything is written.
            again = tmp / 'again'
            code = selftest.main(
                ['publish', '--prefix', built['prefix'], '--to', str(again), '--root', str(tmp / 'src'),
                 '--images', str(built['images']), '--superseded', built['prefix']],
                read_ledger=lambda prefix, root: [], lab_publish=lambda *a, **k: 0, names=[],
            )
            self.assertEqual(code, 2)
            self.assertFalse(again.exists())
            del old

    def test_publish_drops_copies_an_earlier_publish_left_as_counted(self):
        import evidence_check
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'src'
            test_evidence.build_tree(source, evidence=False, prefix='p4-2-r0-')
            built = test_evidence.build_tree(source, evidence=False)
            dest = tmp / 'docs' / 'evidence' / '2026-12-03-phase4-closed-loop-instrument'

            def lab_publish(src, target, root):
                del root
                if Path(target).exists():
                    shutil.rmtree(target)
                shutil.copytree(src, target)
                return 0

            def publish(prefix, *superseded):
                argv = ['publish', '--prefix', prefix, '--to', str(dest), '--root', str(source),
                        '--images', str(built['images'])]
                for item in superseded:
                    argv.extend(['--superseded', item])
                return selftest.main(argv, read_ledger=lambda p, r: [], lab_publish=lab_publish, names=[])

            publish('p4-2-r0-')
            self.assertTrue((dest / 'closedloop' / 'p4-2-r0-aa').is_dir())
            self.assertEqual(publish(built['prefix'], 'p4-2-r0-'), 0)
            self.assertFalse((dest / 'closedloop' / 'p4-2-r0-aa').exists())
            self.assertFalse(any(path.name.startswith('p4-2-r0-') for path in (dest / 'perf').iterdir()))
            self.assertTrue((dest / 'superseded' / 'closedloop' / 'p4-2-r0-aa').is_dir())
            self.assertEqual(evidence_check.check(dest), [])

    def test_check_refuses_a_counted_label_below_superseded(self):
        import evidence_check
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            code, dest, _old, built = self._publish_with_superseded(tmp, ['p4-2-r0-'])
            self.assertEqual(code, 0)
            moved = dest / 'superseded' / 'closedloop' / (built['prefix'] + 'hidden')
            shutil.copytree(dest / 'closedloop' / (built['prefix'] + 'aa'), moved)
            stray = dest / 'superseded' / 'other'
            stray.mkdir()
            empty = dest / 'superseded' / 'perf' / 'p4-2-r0-empty'
            empty.mkdir()

            def found():
                return [item for item in evidence_check.check_superseded(dest, built['prefix'])]

            problems = found()
            self.assertIn(f"superseded/closedloop/{built['prefix']}hidden has the counted prefix {built['prefix']}", problems)
            self.assertIn('superseded/other is not perf or closedloop', problems)
            self.assertIn('superseded/perf/p4-2-r0-empty/run.json is missing', problems)
            self.assertIn('superseded/other is not perf or closedloop', evidence_check.check(dest))
            # Negative control: without the rule the hidden counted copy goes unreported.
            with support.patched(evidence_check, 'check_superseded', lambda evidence, prefix: []):
                self.assertNotIn('superseded/other is not perf or closedloop', evidence_check.check(dest))

    def test_publish_refuses_a_symlink_and_an_absolute_image_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'src'
            built = test_evidence.build_tree(source, evidence=False)
            link = source / 'build' / 'closedloop' / (built['prefix'] + 'aa') / 'link.txt'
            link.symlink_to(built['images'])
            dest = tmp / 'docs' / 'evidence' / 'sample'
            code = selftest.main(
                ['publish', '--prefix', built['prefix'], '--to', str(dest), '--root', str(source)],
                read_ledger=lambda prefix, root: [],
                lab_publish=lambda *args, **kwargs: 0,
                names=[],
            )
            self.assertEqual(code, 1)
            self.assertFalse(dest.exists())
            link.unlink()
            document = json.loads(built['images'].read_text(encoding='utf-8'))
            document.append({'service': 'control-api', 'side': 'go', 'tag': 't', 'image_id': 'sha256:x', 'note': '/tmp/images'})
            built['images'].write_text(json.dumps(document) + '\n', encoding='utf-8')
            code = selftest.main(
                [
                    'publish', '--prefix', built['prefix'], '--to', str(dest),
                    '--root', str(source), '--images', str(built['images']),
                ],
                read_ledger=lambda prefix, root: [],
                lab_publish=lambda *args, **kwargs: 0,
                names=[],
            )
            self.assertEqual(code, 1)
            self.assertFalse(dest.exists())

    def test_publish_again_replaces_the_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'src'
            built = test_evidence.build_tree(source, evidence=False)
            dest = tmp / 'out'
            module_root = tmp / 'java' / 'perf' / 'closedloop'
            module_root.mkdir(parents=True)
            for name in test_evidence.MODULES:
                shutil.copyfile(support.closedloop_dir() / name, module_root / name)

            def lab_publish(src, target, root):
                del root
                if Path(target).exists():
                    shutil.rmtree(target)
                shutil.copytree(src, target)
                return 0

            argv = [
                'publish', '--prefix', built['prefix'], '--to', str(dest),
                '--root', str(source), '--images', str(built['images']),
            ]
            kwargs = {
                'read_ledger': lambda prefix, root: [],
                'lab_publish': lab_publish,
                'names': [],
            }
            self.assertEqual(selftest.main(argv, **kwargs), 0)
            marker = dest / 'closedloop' / (built['prefix'] + 'aa') / 'marker.txt'
            self.assertFalse(marker.exists())
            marker_source = source / 'build' / 'closedloop' / (built['prefix'] + 'aa') / 'marker.txt'
            marker_source.write_text('replaced\n', encoding='utf-8')
            self.assertEqual(selftest.main(argv, **kwargs), 0)
            self.assertEqual(marker.read_text(encoding='utf-8'), 'replaced\n')

    def _publish_kwargs(self):
        def lab_publish(src, target, root):
            del root
            if Path(target).exists():
                shutil.rmtree(target)
            shutil.copytree(src, target)
            return 0

        return {
            'read_ledger': lambda prefix, root: [],
            'lab_publish': lab_publish,
            'names': [],
        }

    def test_publish_writes_the_rewritten_images(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'src'
            built = test_evidence.build_tree(source, evidence=False)
            home = test_frozen._outside_home()
            rows = test_frozen.stack_images(source, test_evidence.GO, test_evidence.JAVA, note=home)
            raw = json.dumps(rows).encode()
            built['images'].write_bytes(raw)
            published = frozen.publishable_images(raw, source)
            digest = hashlib.sha256(published).hexdigest()
            frozen_dir = source / 'build' / 'perf' / (built['prefix'] + 'frozen')
            (frozen_dir / 'images.json').write_bytes(published)
            for name in ('run.json', 'shared-tags.json'):
                path = frozen_dir / name
                document = json.loads(path.read_text(encoding='utf-8'))
                document['images_sha256'] = digest
                path.write_text(json.dumps(document, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            module_root = tmp / 'java' / 'perf' / 'closedloop'
            module_root.mkdir(parents=True)
            for name in test_evidence.MODULES:
                shutil.copyfile(support.closedloop_dir() / name, module_root / name)
            dest = tmp / 'docs' / 'evidence' / 'sample'
            code = selftest.main(
                [
                    'publish', '--prefix', built['prefix'], '--to', str(dest),
                    '--root', str(source), '--images', str(built['images']),
                ],
                **self._publish_kwargs(),
            )
            self.assertEqual(code, 0, msg=dest)
            written = (dest / 'images.json').read_bytes()
            self.assertEqual(written, published)
            self.assertIn(b'<repo>/deploy/docker/', written)
            self.assertNotIn(str(source).encode(), written)
            self.assertNotEqual(written, raw)

    def test_publish_refuses_a_path_outside_the_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / 'src'
            source.mkdir()
            images = source / 'images.json'
            rows = [{'service': 'control-api', 'side': 'go', 'note': '/opt/fleetrelay/control-api'}]
            images.write_text(json.dumps(rows) + '\n', encoding='utf-8')
            dest = tmp / 'out'
            code = selftest.main(
                [
                    'publish', '--prefix', 'p4-2-r1-', '--to', str(dest),
                    '--root', str(source), '--images', str(images),
                ],
                read_ledger=lambda prefix, root: [],
                lab_publish=lambda *args, **kwargs: 0,
                names=[],
            )
            self.assertEqual(code, 1)
            self.assertFalse(dest.exists())


def evidence_mode(dest):
    import evidence_check
    return evidence_check.check(dest)


if __name__ == '__main__':
    unittest.main()
