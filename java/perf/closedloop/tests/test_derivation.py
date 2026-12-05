"""Derivation, warm-up checks, and nearest-rank statistics."""

import ast
import math
import random
import statistics
import unittest
import uuid

import support

closedloop = support.load_closedloop()


def _record(**kwargs):
    base = dict(device_id='lab-device-1', command_id=str(uuid.uuid4()), row_key='row')
    base.update(kwargs)
    return closedloop.CommandRecord(**base)


def _frozen_percentile():
    path = support.repo_root() / 'scripts' / 'verify-docker-lab.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == 'percentile')
    module = ast.Module(body=[node], type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {}
    exec(compile(module, 'percentile', 'exec'), {'math': math}, namespace)  # noqa: S102
    return namespace['percentile']


class DerivationTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def test_failure_keeps_the_row_with_empty_derived_values(self):
        def assertion():
            record = _record(
                failure_kind=closedloop.FAILURE_TIMEOUT,
                final_status='PENDING_TRANSPORT',
                mono_submit_start=10.0,
                mono_succeeded=12.0,
                created_at_us=1_000,
                routed_at_us=2_000,
                updated_at_us=3_000,
            )
            closedloop.derive(record)
            self.assertEqual(record.failure_kind, closedloop.FAILURE_TIMEOUT)
            self.assertIsNone(record.client_submit_to_succeeded_s)
            self.assertIsNone(record.created_to_routed_us)
            self.assertIsNone(record.routed_to_succeeded_us)
            self.assertIsNone(record.created_to_succeeded_us)

        support.assert_fails_when_rule_removed(self, closedloop, 'failure_empty_derived', assertion)

    def test_first_routed_at_is_the_smallest_attempt_number(self):
        """Attempt 1 is first even when a later attempt has an earlier timestamp."""
        command_id = str(uuid.uuid4())
        created = 5_000
        first = 1_000
        later = 9_000
        updated = 20_000

        def sql(query):
            self.assertNotIn('MIN(routed_at)', query)
            if 'MIN(attempt)' in query:
                routed = first
            elif 'MAX(attempt)' in query:
                routed = later
            else:
                self.fail(f'query does not select an attempt aggregate: {query}')
            return f'{created}|{updated}|{routed}'

        def assertion():
            record = _record(
                command_id=command_id,
                final_status=closedloop.TERMINAL_SUCCESS,
                mono_submit_start=1.0,
                mono_succeeded=1.25,
            )
            closedloop.attach_service_timestamps(record, sql)
            self.assertIn('MIN(attempt)', closedloop.service_timestamp_query(command_id))
            self.assertEqual(record.routed_at_us, first)
            self.assertEqual(record.created_to_routed_us, first - created)
            self.assertEqual(record.routed_to_succeeded_us, updated - first)
            self.assertEqual(record.created_to_succeeded_us, updated - created)
            self.assertEqual(record.client_submit_to_succeeded_s, 0.25)

        support.assert_fails_when_rule_removed(self, closedloop, 'first_attempt', assertion)

    def test_created_at_outside_the_client_bracket_is_a_violation(self):
        start_ns = 1_700_000_000_000_000_000
        end_ns = start_ns + 2_000_000
        start_us = start_ns // 1000
        end_us = end_ns // 1000

        def row(created):
            return _record(
                wall_submit_start_ns=start_ns,
                wall_submit_response_ns=end_ns,
                created_at_us=created,
                final_status=closedloop.TERMINAL_SUCCESS,
            )

        def assertion():
            self.assertEqual(closedloop.check_created_bracket([row(start_us - 1000)]), [])
            self.assertEqual(closedloop.check_created_bracket([row(end_us + 1000)]), [])
            early = closedloop.check_created_bracket([row(start_us - 1001)])
            late = closedloop.check_created_bracket([row(end_us + 1001)])
            self.assertEqual(len(early), 1)
            self.assertEqual(early[0].row_id, 'row')
            self.assertIn('outside', early[0].reason)
            self.assertEqual(len(late), 1)

        support.assert_fails_when_rule_removed(self, closedloop, 'created_bracket', assertion)

    def test_routed_at_preceding_created_at_is_a_violation(self):
        def succeeded(created, routed, updated):
            return _record(
                final_status=closedloop.TERMINAL_SUCCESS,
                created_at_us=created,
                routed_at_us=routed,
                updated_at_us=updated,
            )

        def assertion():
            self.assertEqual(closedloop.check_timestamp_order([succeeded(10_000, 9_000, 12_000)]), [])
            self.assertEqual(closedloop.check_timestamp_order([succeeded(10_000, 10_000, 10_000)]), [])
            early = closedloop.check_timestamp_order([succeeded(10_000, 10_000 - 1001, 12_000)])
            self.assertEqual(len(early), 1)
            self.assertIn('precedes created_at', early[0].reason)
            late = closedloop.check_timestamp_order([succeeded(10_000, 11_000, 11_000 - 1001)])
            self.assertEqual(len(late), 1)
            self.assertIn('precedes routed_at', late[0].reason)
            failed = _record(
                failure_kind=closedloop.FAILURE_TERMINAL,
                final_status='FAILED',
                created_at_us=10_000,
                routed_at_us=1,
                updated_at_us=1,
            )
            self.assertEqual(closedloop.check_timestamp_order([failed]), [])

        support.assert_fails_when_rule_removed(self, closedloop, 'timestamp_order', assertion)

    def test_counted_command_earlier_than_warmup_fails_the_run(self):
        def assertion():
            early = _record(since_readiness_s=119.0, command_id='early', row_key='')
            violations = closedloop.check_warmup([early], 120)
            self.assertEqual(len(violations), 1)
            self.assertEqual(violations[0].row_id, 'early')
            self.assertIn('119.0', violations[0].reason)
            self.assertIn('120', violations[0].reason)
            on_time = _record(since_readiness_s=120.0, command_id='on-time', row_key='')
            self.assertEqual(closedloop.check_warmup([on_time], 120), [])
            missing = _record(since_readiness_s=None, command_id='missing', row_key='')
            self.assertEqual(len(closedloop.check_warmup([missing], 120)), 1)

        support.assert_fails_when_rule_removed(self, closedloop, 'warmup_window', assertion)

    def test_warmup_below_60_seconds_is_refused(self):
        def assertion():
            with self.assertRaises(ValueError):
                closedloop.validate_warmup_seconds(59.999)
            self.assertEqual(closedloop.validate_warmup_seconds(60), 60)
            self.assertEqual(closedloop.validate_warmup_seconds(closedloop.DEFAULT_WARMUP_SECONDS), 120)

        support.assert_fails_when_rule_removed(self, closedloop, 'min_warmup', assertion)


class PercentileTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)
        self.frozen = _frozen_percentile()

    def _hand(self):
        # index = max(0, ceil(n * p) - 1)
        self.assertEqual(closedloop.percentile([1, 2, 3, 4], 0.50), 2)
        self.assertEqual(closedloop.percentile(list(range(1, 101)), 0.50), 50)
        self.assertEqual(closedloop.percentile(list(range(1, 101)), 0.95), 95)
        self.assertEqual(closedloop.percentile(list(range(1, 101)), 0.99), 99)
        self.assertEqual(closedloop.percentile([7], 0.95), 7)
        for values, p in (
            ([1, 2, 3, 4], 0.50),
            (list(range(1, 101)), 0.95),
            (list(range(1, 101)), 0.99),
            ([7], 0.50),
        ):
            self.assertEqual(closedloop.percentile(values, p), self.frozen(values, p))

    def _random(self):
        generator = random.Random(20261203)
        for length in range(1, 40):
            for _ in range(10):
                values = [generator.random() for _ in range(length)]
                for p in (0.50, 0.95, 0.99):
                    self.assertEqual(closedloop.percentile(values, p), self.frozen(list(values), p))

    def _side(self):
        def sample(latency, failure=None):
            return _record(
                failure_kind=failure,
                final_status='' if failure else closedloop.TERMINAL_SUCCESS,
                client_submit_to_succeeded_s=None if failure else latency,
            )

        groups = [
            [sample(1), sample(2), sample(3), sample(4), sample(None, closedloop.FAILURE_TIMEOUT)],
            [sample(10), sample(20), sample(30), sample(40)],
        ]
        summary = closedloop.summarize_side(groups)
        self.assertEqual(summary['commands'], 9)
        self.assertEqual(summary['failures'], 1)
        self.assertEqual(summary['timeouts'], 1)
        self.assertEqual(summary['median_of_per_run']['client_submit_to_succeeded_s.p50'], statistics.median([2, 20]))
        self.assertEqual(summary['median_of_per_run']['client_submit_to_succeeded_s.p95'], statistics.median([4, 40]))
        self.assertEqual(summary['median_of_per_run']['client_submit_to_succeeded_s.p99'], statistics.median([4, 40]))
        pooled = summary['pooled']['client_submit_to_succeeded_s']
        self.assertEqual(pooled['ranked'], 8)
        self.assertEqual(pooled['p50'], 4)
        self.assertEqual(pooled['p95'], 40)
        self.assertEqual(pooled['p99'], 40)
        # A failure is counted and not ranked: three successes stay at p50 20.
        ranked = closedloop.run_statistics([sample(10), sample(20), sample(30), sample(None, closedloop.FAILURE_TIMEOUT)])
        self.assertEqual(ranked['commands'], 4)
        self.assertEqual(ranked['failures'], 1)
        self.assertEqual(ranked['timings']['client_submit_to_succeeded_s']['ranked'], 3)
        self.assertEqual(ranked['timings']['client_submit_to_succeeded_s']['p50'], 20)

    def test_nearest_rank_matches_hand_values_and_the_frozen_function(self):
        def assertion():
            self._hand()
            self._random()
            self._side()

        support.assert_fails_when_rule_removed(self, closedloop, 'nearest_rank', assertion)

    def test_failures_are_counted_and_not_ranked(self):
        def assertion():
            self._side()

        support.assert_fails_when_rule_removed(self, closedloop, 'exclude_failures_from_rank', assertion)


if __name__ == '__main__':
    unittest.main()
