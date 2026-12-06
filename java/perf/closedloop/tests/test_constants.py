"""Workload constants and the service-timestamp source-point table."""

import ast
from datetime import timedelta
import unittest

import support

closedloop = support.load_closedloop()


def _frozen_tree():
    path = support.repo_root() / 'scripts' / 'verify-docker-lab.py'
    return ast.parse(path.read_text(encoding='utf-8')), path


def _function(tree, name):
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f'{name} is not defined in the frozen script')


def _assignment(tree, name):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return node.value
    raise AssertionError(f'{name} is not assigned in the frozen script')


def _eval(node):
    expression = ast.Expression(body=node)
    ast.fix_missing_locations(expression)
    return eval(compile(expression, '<frozen>', 'eval'), {'__builtins__': {'range': range}})  # noqa: S307


def _constants(node):
    values = []
    for child in ast.walk(node):
        if isinstance(child, ast.Constant) and not isinstance(child.value, bool):
            values.append(child.value)
    return values


def _lease_sql(lease_fn):
    for node in ast.walk(lease_fn):
        if isinstance(node, ast.JoinedStr) and any(
            isinstance(part, ast.Constant) and 'control_leases' in str(part.value) for part in node.values
        ):
            parts = []
            for part in node.values:
                if isinstance(part, ast.Constant):
                    parts.append(part.value)
                else:
                    parts.append('{lease_id}')
            return ''.join(parts)
    raise AssertionError('lease SQL f-string was not found')


def _call_args(fn, callee):
    found = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == callee:
            found.append(node)
    return sorted(found, key=lambda node: node.lineno)


def _string_constants(fn):
    return [value for value in _constants(fn) if isinstance(value, str)]


class FrozenConstantsTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)
        self.tree, _path = _frozen_tree()

    def _check(self):
        tree = self.tree
        self.assertEqual(list(closedloop.DEVICE_IDS), _eval(_assignment(tree, 'DEVICE_IDS')))
        self.assertEqual(closedloop.OPERATOR_TOKEN, ast.literal_eval(_assignment(tree, 'TOKEN')))

        performance = _function(tree, 'performance')
        counts = [call.args[1].value for call in _call_args(performance, 'workload')]
        self.assertEqual(counts, [closedloop.WARMUP_COMMANDS_PER_DEVICE, closedloop.COUNTED_COMMANDS_PER_DEVICE])
        self.assertEqual(counts, [4, 25])

        completed = _function(tree, 'completed')
        self.assertEqual(completed.args.args[-1].arg, 'seconds')
        self.assertEqual(completed.args.defaults[-1].value, closedloop.COMMAND_TIMEOUT_SECONDS)
        sleeps = [
            node.args[0].value for node in ast.walk(completed)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == 'sleep'
        ]
        self.assertEqual(sleeps, [closedloop.POLL_INTERVAL_SECONDS])
        statuses = [
            [element.value for element in node.comparators[0].elts]
            for node in ast.walk(completed)
            if isinstance(node, ast.Compare) and isinstance(node.ops[0], ast.In)
        ]
        self.assertEqual(statuses, [list(closedloop.TERMINAL_FAILURES)])
        successes = [
            node.comparators[0].value for node in ast.walk(completed)
            if isinstance(node, ast.Compare)
            and isinstance(node.ops[0], ast.Eq)
            and node.comparators
            and isinstance(node.comparators[0], ast.Constant)
            and node.comparators[0].value == 'SUCCEEDED'
        ]
        self.assertEqual(successes, [closedloop.TERMINAL_SUCCESS])

        submit = _function(tree, 'submit')
        self.assertEqual(submit.args.defaults[0].value, closedloop.DELIVERY_POLICY)
        payload = None
        command_type = None
        minutes = None
        for node in ast.walk(submit):
            if isinstance(node, ast.Dict) and any(
                isinstance(key, ast.Constant) and key.value == 'fixture' for key in node.keys
            ):
                payload = {key.value: value.value for key, value in zip(node.keys, node.values)}
            if isinstance(node, ast.keyword) and node.arg == 'minutes':
                minutes = node.value.value
            if isinstance(node, ast.Constant) and node.value == 'PAUSE_TASK':
                command_type = node.value
        self.assertEqual(payload, dict(closedloop.PAYLOAD))
        self.assertEqual(command_type, closedloop.COMMAND_TYPE)
        self.assertEqual(timedelta(minutes=minutes), closedloop.COMMAND_EXPIRES_IN)

        self.assertEqual(_lease_sql(_function(tree, 'lease')), closedloop.LEASE_SQL)
        self.assertIn(closedloop.DEVICES_PATH, _string_constants(_function(tree, 'online')))
        self.assertIn(closedloop.LEASE_ACQUIRE_PATH, _string_constants(_function(tree, 'lease')))
        self.assertIn(closedloop.COMMANDS_PATH, _string_constants(_function(tree, 'submit')))
        self.assertIn(closedloop.COMMAND_PATH_PREFIX, _string_constants(completed))

        http = _function(tree, 'http')
        bearer = [value for value in _string_constants(http) if value.startswith('Bearer')]
        self.assertEqual(bearer, [closedloop.AUTHORIZATION_PREFIX])

        eventually = _function(tree, 'eventually')
        self.assertEqual(eventually.args.defaults[-1].value, closedloop.ONLINE_TIMEOUT_SECONDS)
        online_sleeps = [
            node.args[0].value for node in ast.walk(eventually)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'sleep'
        ]
        self.assertEqual(online_sleeps, [closedloop.ONLINE_POLL_SECONDS])

        prefix = ast.literal_eval(_assignment(tree, 'IMAGE_PREFIX'))['go']
        images = {pair[1] for pair in ast.literal_eval(_assignment(tree, 'IMAGE_VARS')).values()}
        tags = {prefix + image + ':candidate' for image in images}
        tags.add(prefix + 'dispatcher:baseline')
        self.assertEqual(set(closedloop.SHARED_TAGS), tags)

    def test_constants_match_frozen_script(self):
        self._check()
        mutations = (
            ('DEVICE_IDS', ('lab-device-9',)),
            ('WARMUP_COMMANDS_PER_DEVICE', 3),
            ('COUNTED_COMMANDS_PER_DEVICE', 24),
            ('POLL_INTERVAL_SECONDS', 1.0),
            ('COMMAND_TIMEOUT_SECONDS', 5),
            ('COMMAND_TYPE', 'STOP_TASK'),
            ('PAYLOAD', {'fixture': 'other'}),
            ('DELIVERY_POLICY', 'QUEUE_UNTIL'),
            ('COMMAND_EXPIRES_IN', timedelta(minutes=5)),
            ('LEASE_SQL', "UPDATE control_leases SET expires_at=now() WHERE lease_id='{lease_id}'"),
            ('TERMINAL_FAILURES', ('FAILED',)),
            ('TERMINAL_SUCCESS', 'DONE'),
            ('DEVICES_PATH', '/devices'),
            ('LEASE_ACQUIRE_PATH', '/lease'),
            ('COMMANDS_PATH', '/commands'),
            ('COMMAND_PATH_PREFIX', '/commands/'),
            ('OPERATOR_TOKEN', 'other-token'),
            ('AUTHORIZATION_PREFIX', 'Token '),
            ('ONLINE_TIMEOUT_SECONDS', 1),
            ('ONLINE_POLL_SECONDS', 1.0),
            ('SHARED_TAGS', ('fleetrelay-lab-dispatcher:candidate',)),
        )
        for name, bad in mutations:
            with support.patched(closedloop, name, bad):
                try:
                    self._check()
                except AssertionError:
                    continue
                self.fail(f'changing {name} did not fail the frozen-constant check')


def _assert_source_points(table, root):
    for entry in table['timestamps']:
        for side in ('go', 'java'):
            for point in entry[side]:
                line = (root / point['file']).read_text(encoding='utf-8').splitlines()[point['line'] - 1]
                if point['contains'] not in line:
                    raise AssertionError(
                        f"{point['file']}:{point['line']} does not contain {point['contains']!r}: {line!r}"
                    )


class SourcePointsTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def test_cited_lines_contain_the_clock_call(self):
        import json
        table = json.loads((support.closedloop_dir() / 'source_points.json').read_text(encoding='utf-8'))
        root = support.repo_root()

        def assertion():
            _assert_source_points(table, root)

        assertion()
        broken = json.loads(json.dumps(table))
        broken['timestamps'][0]['go'][0]['contains'] = 'this-clock-call-is-not-on-the-line'
        try:
            _assert_source_points(broken, root)
        except AssertionError:
            return
        self.fail('a cited line that lost its clock call did not fail the source-point check')


if __name__ == '__main__':
    unittest.main()
