"""AB/BA order, shared-tag restore, and device-side image equality."""

from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import support

closedloop = support.load_closedloop()
run = support.load_run()


def _expected_order(k, first):
    if first == 'go':
        even = ['go', 'java']
    elif first == 'java':
        even = ['java', 'go']
    else:
        raise AssertionError(first)
    return list(even) if k % 2 == 0 else list(reversed(even))


def _run_side(side, run_label, body):
    from types import SimpleNamespace
    del side, run_label
    stack = SimpleNamespace(device_side_image_ids={'device-sim': 'sha256:same'})
    return body(stack)


def _drive(stack, warmup_seconds):
    del stack, warmup_seconds
    return closedloop.WorkloadResult(counted=[])


def _pin():
    return list(range(20, 28))


class FakeDocker:
    def __init__(self, tags):
        self.tags = dict(tags)
        self.calls = []
        self.fail_sources = set()

    def __call__(self, args):
        args = list(args)
        self.calls.append(args)
        if not args or args[0] != 'docker':
            raise AssertionError(args)
        command = args[1]
        if command == 'image':
            tag = args[-1]
            if tag not in self.tags:
                raise RuntimeError(f'absent {tag}')
            return self.tags[tag] + '\n'
        if command == 'tag':
            source, target = args[2], args[3]
            if source in self.fail_sources:
                raise RuntimeError(f'fail {source}')
            self.tags[target] = source if str(source).startswith('sha256:') else self.tags[source]
            return ''
        if command == 'rmi':
            target = args[2]
            if str(target).startswith('sha256:'):
                victims = [tag for tag, image in self.tags.items() if image == target]
                if not victims:
                    raise RuntimeError(f'no image {target}')
                for tag in victims:
                    del self.tags[tag]
                return ''
            if target not in self.tags:
                raise RuntimeError(f'no tag {target}')
            del self.tags[target]
            return ''
        raise AssertionError(args)


def _initial(absent=()):
    tags = {}
    for index, tag in enumerate(closedloop.SHARED_TAGS):
        if tag not in absent:
            tags[tag] = f'sha256:old-{index}'
    return tags


def _retag():
    return {tag: f'sha256:new-{index}' for index, tag in enumerate(closedloop.SHARED_TAGS)}


class OrderTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def test_ab_ba_order_in_run_json(self):
        def assertion():
            for first in ('go', 'java'):
                with tempfile.TemporaryDirectory(prefix='closedloop-') as tmp:
                    run.main(
                        [
                            '--pairs', '4', '--first', first, '--warmup-seconds', '60',
                            '--out', tmp, '--label', 'p4-2-order', '--images', str(Path(tmp) / 'images.json'),
                        ],
                        run_side=_run_side,
                        drive=_drive,
                        pin=_pin,
                    )
                    metas = [json.loads(path.read_text(encoding='utf-8')) for path in sorted(Path(tmp).glob('*.run.json'))]
                    self.assertEqual(len(metas), 8)
                    for meta in metas:
                        expected = _expected_order(meta['pair'], first)
                        self.assertEqual(meta['order'], expected)
                        self.assertEqual(meta['side'], expected[meta['position']])
                        self.assertEqual(meta['first'], first)
                        self.assertEqual(meta['parameters']['pairs'], 4)
                        self.assertEqual(meta['parameters']['first'], first)
                        self.assertEqual(meta['device_side_image_ids'], {'device-sim': 'sha256:same'})
                        loaded = closedloop.load_run(Path(tmp) / f"pair-{meta['pair']:02d}-{meta['side']}.run.json")
                        self.assertEqual(loaded['rows'], [])
                        self.assertEqual(loaded['meta']['order'], expected)

        support.assert_fails_when_rule_removed(self, closedloop, 'ab_order', assertion)

    def test_help_exits_zero(self):
        script = support.closedloop_dir() / 'run'
        completed = subprocess.run(
            [sys.executable, '-B', '-I', str(script), '--help'],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for flag in ('--pairs', '--first', '--warmup-seconds', '--out', '--label', '--aa', '--images', '--root'):
            self.assertIn(flag, completed.stdout)

    def test_short_warmup_is_refused_on_the_command_line(self):
        def assertion():
            with tempfile.TemporaryDirectory(prefix='closedloop-') as tmp:
                errors = io.StringIO()
                with redirect_stderr(errors):
                    with self.assertRaises(SystemExit) as caught:
                        run.main(
                            [
                                '--pairs', '1', '--first', 'go', '--warmup-seconds', '30',
                                '--out', tmp, '--label', 'p4-2-short', '--images', str(Path(tmp) / 'images.json'),
                            ],
                            run_side=_run_side,
                            drive=_drive,
                            pin=_pin,
                        )
                self.assertEqual(caught.exception.code, 2)
                self.assertIn('60', errors.getvalue())

        support.assert_fails_when_rule_removed(self, closedloop, 'min_warmup', assertion)

    def test_different_device_side_images_are_refused(self):
        def assertion():
            def run_side(side, run_label, body):
                del run_label
                from types import SimpleNamespace
                stack = SimpleNamespace(
                    device_side_image_ids={'device-sim': 'sha256:' + side, 'device-1': 'sha256:sim'},
                )
                return body(stack)

            with tempfile.TemporaryDirectory(prefix='closedloop-') as tmp:
                with self.assertRaises(closedloop.DeviceSideMismatch):
                    closedloop.run_attempt(
                        pairs=1,
                        first='go',
                        warmup_seconds=60,
                        out=tmp,
                        label='p4-2-images',
                        run_side=run_side,
                        drive=_drive,
                    )
            closedloop.require_same_device_side({'device-sim': 'sha256:same'}, {'device-sim': 'sha256:same'})

        support.assert_fails_when_rule_removed(self, closedloop, 'device_images', assertion)


class SharedTagTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def test_normal_exit_restores_every_tag(self):
        def assertion():
            before = _initial()
            docker = FakeDocker(before)
            new_ids = _retag()
            with closedloop.shared_tag_guard(docker, new_ids) as evidence:
                self.assertEqual(evidence.during, new_ids)
                self.assertNotEqual(evidence.before, new_ids)
            self.assertEqual(evidence.after, evidence.before)
            self.assertEqual(closedloop.compare_shared_tags(evidence.before, evidence.after), [])
            self.assertEqual(docker.tags, before)

        support.assert_fails_when_rule_removed(self, closedloop, 'shared_tag_restore', assertion)

    def test_exception_inside_the_block_restores_every_tag(self):
        def assertion():
            before = _initial()
            docker = FakeDocker(before)
            with self.assertRaises(RuntimeError) as caught:
                with closedloop.shared_tag_guard(docker, _retag()) as evidence:
                    raise RuntimeError('body failed')
            self.assertEqual(str(caught.exception), 'body failed')
            self.assertEqual(evidence.after, evidence.before)
            self.assertEqual(docker.tags, before)

        support.assert_fails_when_rule_removed(self, closedloop, 'shared_tag_restore', assertion)

    def test_keyboard_interrupt_restores_every_tag(self):
        def assertion():
            before = _initial()
            docker = FakeDocker(before)
            with self.assertRaises(KeyboardInterrupt):
                with closedloop.shared_tag_guard(docker, _retag()) as evidence:
                    raise KeyboardInterrupt()
            self.assertEqual(evidence.after, evidence.before)
            self.assertEqual(docker.tags, before)

        support.assert_fails_when_rule_removed(self, closedloop, 'shared_tag_restore', assertion)

    def test_missing_tag_is_untagged_and_no_image_is_removed_by_id(self):
        absent = 'fleetrelay-lab-device-sim:candidate'

        def assertion():
            before = _initial(absent=(absent,))
            docker = FakeDocker(before)
            with closedloop.shared_tag_guard(docker, _retag()) as evidence:
                self.assertIsNone(evidence.before[absent])
                self.assertEqual(evidence.during[absent], _retag()[absent])
            self.assertIsNone(evidence.after[absent])
            self.assertEqual(docker.tags, before)
            removed = [call for call in docker.calls if len(call) >= 2 and call[1] == 'rmi']
            self.assertEqual(removed, [['docker', 'rmi', absent]])
            self.assertFalse(any(str(call[-1]).startswith('sha256:') for call in removed))

        support.assert_fails_when_rule_removed(self, closedloop, 'shared_tag_untag_missing', assertion)

    def test_one_restore_failure_still_attempts_the_others(self):
        def assertion():
            before = _initial()
            docker = FakeDocker(before)
            failed = closedloop.SHARED_TAGS[1]
            docker.fail_sources.add(before[failed])
            with self.assertRaises(closedloop.SharedTagRestoreError) as caught:
                with closedloop.shared_tag_guard(docker, _retag()) as evidence:
                    pass
            self.assertTrue(any(item[0] == failed for item in caught.exception.errors))
            self.assertIsNotNone(evidence.after)
            restored = [
                call[3] for call in docker.calls
                if call[:2] == ['docker', 'tag'] and str(call[2]).startswith('sha256:old-')
            ]
            for tag in closedloop.SHARED_TAGS:
                self.assertIn(tag, restored)

        support.assert_fails_when_rule_removed(self, closedloop, 'shared_tag_restore_continue', assertion)

    def test_comparison_reports_after_differing_from_before(self):
        def assertion():
            self.assertEqual(
                closedloop.compare_shared_tags({'tag': 'sha256:a'}, {'tag': 'sha256:b'}),
                [{'tag': 'tag', 'before': 'sha256:a', 'after': 'sha256:b'}],
            )
            self.assertEqual(closedloop.compare_shared_tags({'tag': None}, {'tag': None}), [])
            self.assertEqual(
                closedloop.compare_shared_tags({'tag': 'sha256:a'}, {})[0]['after'],
                None,
            )

        support.assert_fails_when_rule_removed(self, closedloop, 'compare_tags', assertion)


if __name__ == '__main__':
    unittest.main()
