"""Evidence checker and the real-run rule-switch guard. No Docker."""

import csv
import gzip
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import support

closedloop = support.load_closedloop()
import checker


IMAGES = {
    'device-sim': 'sha256:device-sim',
    'device-1': 'sha256:device-1',
    'device-2': 'sha256:device-2',
    'device-3': 'sha256:device-3',
    'device-4': 'sha256:device-4',
}

# What a completed run records about its stack's limits and cpusets.
RUN_CONFIG = {
    'limits': {
        'control-api': {'nano_cpus': 1_000_000_000, 'memory': 268435456, 'pids_limit': 128,
                        'cpu.max': '100000 100000', 'memory.max': '268435456'},
        'migrate': {'nano_cpus': 0, 'memory': 0, 'pids_limit': 0, 'cpu.max': None, 'memory.max': None},
    },
    'cpusets': {
        'control-api': {'configured': '0-1', 'effective': '0-1'},
        'migrate': {'configured': '8-11', 'effective': None},
    },
    'cpuset_plan': 'lab',
    'overrides': {},
    'override_sha256': None,
}


def run_config():
    return json.loads(json.dumps(RUN_CONFIG))


def warmup(warmup_seconds):
    return {
        'time_warmup_commands': 8,
        'time_warmup_commands_per_device': {device: 2 for device in closedloop.DEVICE_IDS},
        'fixed_warmup_commands': closedloop.WARMUP_COMMANDS_PER_DEVICE * len(closedloop.DEVICE_IDS),
        'warmup_failures': 0,
        'warmup_end_since_readiness_s': float(warmup_seconds) + 1.0,
    }


def _make_rows(latency_at, timeout):
    rows = []
    for device_index, device in enumerate(closedloop.DEVICE_IDS):
        for index in range(closedloop.COUNTED_COMMANDS_PER_DEVICE):
            created = 1_700_000_000_000_000 + device_index * 1_000_000 + index * 1_000
            latency = latency_at(device_index, index)
            is_timeout = timeout and device_index == 0 and index == 0
            row = closedloop.CommandRecord(
                device_id=device,
                command_id=f'{device}:{index}',
                row_key=f'{device}:{index}',
                mono_submit_start=1000.0,
                mono_submit_response=1000.0,
                mono_succeeded=None if is_timeout else 1000.0 + latency,
                mono_end=1060.0 if is_timeout else 1000.0 + latency,
                wall_submit_start_ns=(created - 100) * 1000,
                wall_submit_response_ns=(created + 100) * 1000,
                since_readiness_s=120.0,
                since_started_at_s={'control-api': 120.0},
                final_status='' if is_timeout else closedloop.TERMINAL_SUCCESS,
                failure_kind=closedloop.FAILURE_TIMEOUT if is_timeout else None,
                created_at_us=created,
                routed_at_us=created + 5_000,
                updated_at_us=None if is_timeout else created + 20_000,
            )
            closedloop.derive(row)
            rows.append(row)
    return rows


def _build(directory, *, first='go', pairs=2, timeout_at=('go', 0), latencies=None, summary=True, shared=True):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    grouped = {}
    for pair in range(pairs):
        order = closedloop.pair_order(pair, first)
        for position, side in enumerate(order):
            timeout = timeout_at is not None and (side, pair) == tuple(timeout_at)
            if latencies is None:
                base = 0.02 + pair * 0.01 + (0.005 if side == 'java' else 0.0)

                def latency_at(device_index, index, base=base):
                    return base + index * 0.0005 + device_index * 0.0001
            else:
                fixed = latencies[(pair, side)]

                def latency_at(device_index, index, fixed=fixed):
                    del device_index, index
                    return fixed
            rows = _make_rows(latency_at, timeout)
            closedloop.write_run_outputs(
                directory,
                pair=pair,
                side=side,
                order=order,
                position=position,
                first=first,
                label='p4-2-checker',
                pairs=pairs,
                warmup_seconds=60,
                device_side_image_ids=IMAGES,
                rows=rows,
                warmup=warmup(60),
                run_config=run_config(),
            )
            grouped.setdefault(side, []).append(rows)
    if summary:
        payload = {
            side: closedloop.summarize_side(groups)
            for side, groups in grouped.items()
            if groups
        }
        text = json.dumps(payload, indent=2, sort_keys=True) + '\n'
        (directory / checker.ATTEMPT_SUMMARY_FILENAME).write_text(text, encoding='utf-8')
    if shared:
        tags = {
            'fleetrelay-lab-control-api:candidate': 'sha256:api',
            'fleetrelay-lab-dispatcher:baseline': 'sha256:base',
            'fleetrelay-lab-dispatcher:candidate': 'sha256:disp',
            'fleetrelay-lab-device-sim:candidate': None,
        }
        during = {tag: 'sha256:during' for tag in tags}
        evidence = closedloop.SharedTagEvidence(before=dict(tags), during=during, after=dict(tags))
        closedloop.write_shared_tag_evidence(directory / closedloop.SHARED_TAG_EVIDENCE_FILENAME, evidence)
    return directory


def _meta(directory, pair, side):
    return directory / f'pair-{pair:02d}-{side}.run.json'


def _load_meta(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _save_meta(path, meta):
    path.write_text(json.dumps(meta, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def _edit_rows(directory, pair, side, mutator, *, rederive=True, resync_summary=True):
    path = _meta(directory, pair, side)
    meta = _load_meta(path)
    rows = closedloop.read_csv(str(directory / meta['csv']))
    mutator(rows)
    if rederive:
        for row in rows:
            closedloop.derive(row)
    closedloop.write_csv(str(directory / meta['csv']), rows)
    if resync_summary:
        meta['timings_summary'] = closedloop.run_statistics(rows)
        _save_meta(path, meta)
    return rows


def _find(rows, key):
    for row in rows:
        if row.row_key == key:
            return row
    raise AssertionError(key)


def _strip_csv_columns(directory, pair, side, drop):
    """Rewrite one run's gzip CSV without ``drop`` header names."""
    path = _meta(directory, pair, side)
    meta = _load_meta(path)
    csv_path = directory / meta['csv']
    with gzip.open(csv_path, 'rt', newline='', encoding='utf-8') as handle:
        reader = csv.DictReader(handle)
        fieldnames = [name for name in (reader.fieldnames or []) if name not in drop]
        body = list(reader)
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator='\n', extrasaction='ignore')
    writer.writeheader()
    for row in body:
        writer.writerow({name: row.get(name, '') for name in fieldnames})
    with gzip.open(csv_path, 'wt', compresslevel=1, newline='', encoding='utf-8') as handle:
        handle.write(buffer.getvalue())
    return meta['csv']


def _skipping_load_runs(attempt_dir):
    """Previous loader: a run that cannot be read is omitted, and no problem is returned."""
    directory = Path(attempt_dir)
    runs = []
    if not directory.is_dir():
        return runs, []
    for name in checker._run_json_names(directory):
        meta = checker._read_meta(directory, name)
        if not isinstance(meta, dict):
            continue
        csv_name = meta.get('csv')
        if not isinstance(csv_name, str):
            continue
        csv_path = directory / csv_name
        if not csv_path.is_file():
            continue
        try:
            rows = closedloop.read_csv(str(csv_path))
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            continue
        runs.append(checker.LoadedRun(name, csv_name, meta, rows))
    return runs, []


class RulesGuardTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)

    def test_switch_off_is_refused_before_bring_up(self):
        def assertion():
            calls = []

            def run_side(side, run_label, body):
                del run_label, body
                calls.append(side)
                raise AssertionError('run_side was called')

            def http(*args, **kwargs):
                raise AssertionError('workload http was called')

            with tempfile.TemporaryDirectory(prefix='closedloop-guard-') as tmp:
                with support.rule_off(closedloop, 'poll_interval'):
                    with self.assertRaises(closedloop.RulesDisabled) as caught:
                        closedloop.run_attempt(
                            pairs=1,
                            first='go',
                            warmup_seconds=60,
                            out=tmp,
                            label='p4-2-guard',
                            run_side=run_side,
                            drive=lambda stack, warmup_seconds: closedloop.WorkloadResult(counted=[]),
                        )
                    self.assertIn('poll_interval', str(caught.exception))
                    self.assertEqual(calls, [])
                    with self.assertRaises(closedloop.RulesDisabled):
                        closedloop.run_workload(None, warmup_seconds=60, http=http)

        assertion()
        with support.patched(closedloop, 'require_rules_on', lambda: None):
            try:
                assertion()
            except AssertionError:
                return
            self.fail('guard disabled and the refused run still did not go through')

    def test_run_json_records_rules_all_on(self):
        def run_side(side, run_label, body):
            del side, run_label
            from types import SimpleNamespace
            stack = SimpleNamespace(device_side_image_ids={'device-sim': 'sha256:same'})
            return body(stack)

        def drive(stack, warmup_seconds):
            del stack, warmup_seconds
            return closedloop.WorkloadResult(counted=[])

        with tempfile.TemporaryDirectory(prefix='closedloop-guard-') as tmp:
            closedloop.run_attempt(
                pairs=1,
                first='go',
                warmup_seconds=60,
                out=tmp,
                label='p4-2-guard',
                run_side=run_side,
                drive=drive,
            )
            meta = _load_meta(Path(tmp) / 'pair-00-go.run.json')
            self.assertIs(meta['rules_all_on'], True)
            self.assertEqual(meta['rules'], sorted(closedloop.RULES))


class CheckerTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)
        self._tmp = tempfile.TemporaryDirectory(prefix='closedloop-check-')
        self.attempt = _build(Path(self._tmp.name) / 'attempt')

    def tearDown(self):
        self._tmp.cleanup()
        support.reset_rules(closedloop)

    def _clone(self, name):
        dest = Path(self._tmp.name) / name
        shutil.copytree(self.attempt, dest)
        return dest

    def _expect(self, directory, phrase, filename, check_name):
        def assertion():
            problems = checker.check_attempt(directory)
            matched = [item for item in problems if phrase in item and filename in item]
            self.assertTrue(matched, problems)

        assertion()
        with support.patched(checker, check_name, lambda *args, **kwargs: []):
            try:
                assertion()
            except AssertionError:
                return
            self.fail(f'{check_name} removed and {phrase!r} was still reported for {filename}')

    def _expect_loader(self, assertion, label):
        assertion()
        with support.patched(checker, '_load_runs', _skipping_load_runs):
            try:
                assertion()
            except AssertionError:
                return
            self.fail(f'loader skipped and {label} was still reported')

    def test_attempt_passes(self):
        self.assertEqual(checker.TOLERANCE_US, closedloop.BRACKET_TOLERANCE_US)
        self.assertEqual(checker.RELATIVE_TOLERANCE, 1e-9)
        self.assertEqual(checker.check_attempt(self.attempt), [])
        meta = _load_meta(_meta(self.attempt, 0, 'go'))
        self.assertIs(meta['rules_all_on'], True)
        self.assertEqual(meta['rules'], sorted(closedloop.RULES))
        self.assertEqual(meta['order'], ['go', 'java'])
        self.assertEqual(_load_meta(_meta(self.attempt, 1, 'go'))['order'], ['java', 'go'])
        loaded = closedloop.load_run(_meta(self.attempt, 0, 'go'))
        self.assertEqual(len(loaded['rows']), 100)
        self.assertEqual(sum(1 for row in loaded['rows'] if row.failure_kind == 'timeout'), 1)
        self.assertEqual(checker.check_attempt(_meta(self.attempt, 1, 'java').parent), [])

    def test_checker_recomputes_statistics_itself(self):
        def boom(*args, **kwargs):
            raise AssertionError('closedloop statistic was called')

        with support.patched(closedloop, 'percentile', boom):
            with support.patched(closedloop, 'run_statistics', boom):
                with support.patched(closedloop, 'summarize_side', boom):
                    self.assertEqual(checker.check_attempt(self.attempt), [])

    def test_completed_run_must_record_limits_cpusets_plan_and_overrides(self):
        for field in closedloop.RUN_CONFIG_FIELDS:
            directory = self._clone(f'config-missing-{field}')
            path = _meta(directory, 0, 'go')
            meta = _load_meta(path)
            del meta[field]
            _save_meta(path, meta)
            self._expect(directory, f'{field} is not recorded', 'pair-00-go.run.json', 'check_recorded_limits')
        directory = self._clone('config-empty-limits')
        path = _meta(directory, 1, 'java')
        meta = _load_meta(path)
        meta['limits'] = {}
        _save_meta(path, meta)
        self._expect(directory, 'limits is not recorded', 'pair-01-java.run.json', 'check_recorded_limits')

    def test_effective_cpuset_must_equal_the_configured_one(self):
        directory = self._clone('cpuset-effective')
        for path in directory.glob('*.run.json'):
            meta = _load_meta(path)
            meta['cpusets']['control-api']['effective'] = '0-3'
            _save_meta(path, meta)
        self._expect(directory, 'effective', 'pair-00-go.run.json', 'check_recorded_limits')

    def test_failed_run_needs_no_limits(self):
        directory = self._clone('config-failed')
        path = _meta(directory, 0, 'go')
        meta = _load_meta(path)
        meta['verdict'] = 'failed'
        meta['cause'] = 'stack did not come up'
        for field in closedloop.RUN_CONFIG_FIELDS:
            meta.pop(field, None)
        meta.pop('warmup', None)
        _save_meta(path, meta)
        problems = checker.check_attempt(directory)
        self.assertIn('pair-00-go.run.json: stack did not come up', problems)
        self.assertFalse(any('not recorded' in item and 'pair-00-go' in item for item in problems), problems)

    def test_missing_run(self):
        directory = self._clone('missing')
        path = _meta(directory, 1, 'java')
        meta = _load_meta(path)
        path.unlink()
        (directory / meta['csv']).unlink()
        self._expect(directory, 'missing run', 'pair-01-java.run.json', 'check_run_presence')

    def test_wrong_pair_order(self):
        directory = self._clone('order')
        path = _meta(directory, 0, 'go')

        def mutate(meta):
            meta['order'] = ['java', 'go']

        meta = _load_meta(path)
        mutate(meta)
        _save_meta(path, meta)
        self._expect(directory, 'AB/BA', 'pair-00-go.run.json', 'check_pair_order')

    def test_rules_all_on_false(self):
        directory = self._clone('rules')
        path = _meta(directory, 0, 'go')
        meta = _load_meta(path)
        meta['rules_all_on'] = False
        _save_meta(path, meta)
        self._expect(directory, 'rules_all_on', 'pair-00-go.run.json', 'check_rules_recorded')

    def test_device_images_differ(self):
        directory = self._clone('images')
        path = _meta(directory, 0, 'java')
        meta = _load_meta(path)
        meta['device_side_image_ids'] = dict(IMAGES, **{'device-sim': 'sha256:other'})
        _save_meta(path, meta)
        self._expect(directory, 'device_side_image_ids', 'pair-00-java.run.json', 'check_device_images')

    def test_limits_differ(self):
        self.assertEqual(checker.check_attempt(self.attempt), [])
        changes = {
            'limits': lambda meta: meta['limits']['control-api'].update(nano_cpus=2_000_000_000),
            'cpusets': lambda meta: meta['cpusets']['control-api'].update(configured='0-1,14-15', effective='0-1,14-15'),
            'cpuset_plan': lambda meta: meta.update(cpuset_plan='control-api-2cpu'),
            'overrides': lambda meta: meta.update(overrides={'control_api_cpus': 2}),
            'override_sha256': lambda meta: meta.update(override_sha256='0' * 64),
        }
        for field, change in changes.items():
            bad = self._clone(f'differ-{field}')
            path = _meta(bad, 0, 'java')
            meta = _load_meta(path)
            change(meta)
            _save_meta(path, meta)
            self._expect(bad, f'{field} differs', 'pair-00-java.run.json', 'check_recorded_limits')

    def test_warmup_must_be_recorded_and_end_at_or_after_w(self):
        def edit(name, change):
            directory = self._clone(f'warmup-record-{name}')
            path = _meta(directory, 1, 'go')
            meta = _load_meta(path)
            change(meta)
            _save_meta(path, meta)
            return directory

        self._expect(edit('missing', lambda meta: meta.pop('warmup')),
                     'warmup is not recorded', 'pair-01-go.run.json', 'check_warmup_record')
        self._expect(edit('early', lambda meta: meta['warmup'].update(warmup_end_since_readiness_s=59.5)),
                     'before W', 'pair-01-go.run.json', 'check_warmup_record')
        self._expect(edit('sum', lambda meta: meta['warmup'].update(time_warmup_commands=9)),
                     'do not add up', 'pair-01-go.run.json', 'check_warmup_record')
        self._expect(edit('fixed', lambda meta: meta['warmup'].update(fixed_warmup_commands=15)),
                     'fixed_warmup_commands 15', 'pair-01-go.run.json', 'check_warmup_record')
        self._expect(edit('failures', lambda meta: meta['warmup'].update(warmup_failures=-1)),
                     'warmup_failures is not a count', 'pair-01-go.run.json', 'check_warmup_record')

    def test_counted_row_inside_warmup(self):
        directory = self._clone('warmup')

        def mutate(rows):
            _find(rows, 'lab-device-2:0').since_readiness_s = 59.0

        _edit_rows(directory, 0, 'go', mutate, rederive=False, resync_summary=False)
        self._expect(directory, 'warm-up', 'pair-00-go.csv.gz', 'check_warmup_rows')
        overridden = checker.check_attempt(directory, warmup_seconds=10_000)
        self.assertTrue(any('warm-up' in item for item in overridden), overridden)

    def test_created_at_outside_bracket(self):
        directory = self._clone('bracket')

        def mutate(rows):
            row = _find(rows, 'lab-device-1:0')
            row.created_at_us += 2_000

        _edit_rows(directory, 0, 'java', mutate)
        self._expect(directory, 'outside', 'pair-00-java.csv.gz', 'check_created_bracket')

    def test_routed_at_precedes_created_at(self):
        directory = self._clone('routed')

        def mutate(rows):
            row = _find(rows, 'lab-device-1:0')
            row.routed_at_us = row.created_at_us - 1_001

        _edit_rows(directory, 0, 'java', mutate)
        self._expect(directory, 'precedes', 'pair-00-java.csv.gz', 'check_timestamp_order')

    def test_succeeded_row_missing_updated_at(self):
        directory = self._clone('updated')

        def mutate(rows):
            _find(rows, 'lab-device-1:0').updated_at_us = None

        _edit_rows(directory, 0, 'java', mutate)
        self._expect(directory, 'missing updated_at', 'pair-00-java.csv.gz', 'check_succeeded_timestamps')

    def test_failure_row_keeps_a_derived_value(self):
        directory = self._clone('failure-derived')

        def mutate(rows):
            _find(rows, 'lab-device-1:0').client_submit_to_succeeded_s = 1.0

        _edit_rows(directory, 0, 'go', mutate, rederive=False, resync_summary=False)
        self._expect(directory, 'failure row', 'pair-00-go.csv.gz', 'check_failure_rows')

    def test_succeeded_row_end_differs_from_succeeded(self):
        directory = self._clone('row-end-succeeded')

        def mutate(rows):
            row = _find(rows, 'lab-device-1:0')
            row.mono_end = row.mono_succeeded + 5.0

        _edit_rows(directory, 0, 'java', mutate)
        self._expect(directory, 'differs from mono_succeeded', 'pair-00-java.csv.gz', 'check_row_end')

    def test_row_end_before_the_submit_response(self):
        directory = self._clone('row-end-early')

        def mutate(rows):
            for row in rows:
                if row.failure_kind:
                    row.mono_end = row.mono_submit_start - 1.0

        _edit_rows(directory, 0, 'go', mutate)
        self._expect(directory, 'precedes mono_submit_response', 'pair-00-go.csv.gz', 'check_row_end')

    def test_row_end_missing(self):
        directory = self._clone('row-end-missing')

        def mutate(rows):
            _find(rows, 'lab-device-1:0').mono_end = None

        _edit_rows(directory, 0, 'java', mutate)
        self._expect(directory, 'mono_end is missing', 'pair-00-java.csv.gz', 'check_row_end')

    def test_missing_counted_row(self):
        directory = self._clone('short')

        def mutate(rows):
            rows.remove(_find(rows, 'lab-device-1:24'))

        _edit_rows(directory, 0, 'java', mutate, rederive=False)
        self._expect(directory, 'counted rows', 'pair-00-java.csv.gz', 'check_counted_rows')

    def test_failure_count_edited(self):
        directory = self._clone('counts')
        path = _meta(directory, 0, 'go')
        meta = _load_meta(path)
        meta['timings_summary']['failures'] = 7
        _save_meta(path, meta)
        self._expect(directory, 'failures is', 'pair-00-go.run.json', 'check_summary_counts')

    def test_derived_value_edited(self):
        directory = self._clone('derived')

        def mutate(rows):
            row = _find(rows, 'lab-device-2:0')
            row.client_submit_to_succeeded_s = row.client_submit_to_succeeded_s + 5

        _edit_rows(directory, 0, 'java', mutate, rederive=False, resync_summary=False)
        self._expect(directory, 'derived column', 'pair-00-java.csv.gz', 'check_derived_values')

    def test_p95_edited(self):
        directory = self._clone('p95')
        path = _meta(directory, 0, 'go')
        meta = _load_meta(path)
        meta['timings_summary']['timings']['client_submit_to_succeeded_s']['p95'] = -1
        _save_meta(path, meta)
        self._expect(directory, 'p95 is', 'pair-00-go.run.json', 'check_published_figures')

    def test_summary_p95_edited(self):
        directory = self._clone('summary-p95')
        path = directory / checker.ATTEMPT_SUMMARY_FILENAME
        document = json.loads(path.read_text(encoding='utf-8'))
        document['go']['median_of_per_run']['client_submit_to_succeeded_s.p95'] = -1
        path.write_text(json.dumps(document, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        self._expect(directory, 'p95 is', checker.ATTEMPT_SUMMARY_FILENAME, 'check_published_figures')

    def test_summary_file_is_optional(self):
        directory = self._clone('no-summary')
        (directory / checker.ATTEMPT_SUMMARY_FILENAME).unlink()
        self.assertEqual(checker.check_attempt(directory), [])

    def test_shared_tag_after_differs(self):
        directory = self._clone('tags')
        path = directory / closedloop.SHARED_TAG_EVIDENCE_FILENAME
        document = json.loads(path.read_text(encoding='utf-8'))
        self.assertNotEqual(document['during'], document['before'])
        self.assertEqual(document['after'], document['before'])
        self.assertEqual(checker.check_attempt(directory), [])
        document['after']['fleetrelay-lab-dispatcher:candidate'] = 'sha256:left-behind'
        path.write_text(json.dumps(document, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        self._expect(
            directory,
            'fleetrelay-lab-dispatcher:candidate',
            'shared-tags.json',
            'check_shared_tags',
        )

    def test_shared_tag_record_is_optional(self):
        directory = self._clone('no-tags')
        (directory / closedloop.SHARED_TAG_EVIDENCE_FILENAME).unlink()
        self.assertEqual(checker.check_attempt(directory), [])

    def test_first_java_order_passes(self):
        directory = _build(
            Path(self._tmp.name) / 'first-java',
            first='java',
            pairs=1,
            timeout_at=None,
            shared=False,
        )
        self.assertEqual(checker.check_attempt(directory), [])
        meta = _load_meta(_meta(directory, 0, 'java'))
        self.assertEqual(meta['order'], ['java', 'go'])
        self.assertEqual(meta['position'], 0)

    def test_differential_rule_is_strict(self):
        def build(name, latencies):
            return _build(Path(self._tmp.name) / name, latencies=latencies, timeout_at=None,
                          summary=False, shared=False)

        def frozen(directory, value):
            runs = [{'pair': pair, 'variant': variant, 'p95_seconds': value}
                    for pair in (1, 2) for variant in ('baseline', 'candidate')]
            path = directory / 'frozen' / 'performance.json'
            path.parent.mkdir(exist_ok=True)
            path.write_text(json.dumps(runs) + '\n', encoding='utf-8')
            return path

        # Gap equal to the threshold: medians 0.3125 and 0.5625, threshold 0.25.
        equal = build('strict-equal', {(0, 'go'): 0.25, (0, 'java'): 0.5, (1, 'go'): 0.375, (1, 'java'): 0.25})
        verdict = checker.differential_verdict(frozen(equal, 0.5625), equal)
        self.assertEqual(verdict['abs_median_difference'], 0.25)
        self.assertEqual(verdict['max_abs_per_pair_difference'], 0.25)
        self.assertFalse(verdict['passed'])
        self.assertIn('is not <', verdict['problem'])
        # Zero threshold with equal medians.
        zero = build('strict-zero', {(0, 'go'): 0.25, (0, 'java'): 0.25, (1, 'go'): 0.25, (1, 'java'): 0.25})
        verdict = checker.differential_verdict(frozen(zero, 0.25), zero)
        self.assertEqual(verdict['abs_median_difference'], 0.0)
        self.assertEqual(verdict['max_abs_per_pair_difference'], 0.0)
        self.assertFalse(verdict['passed'])
        self.assertTrue(any('differential' in item or 'is not <' in item for item in checker.check_attempt(zero)))

    def test_differential_rule_passes_and_fails(self):
        latencies = {
            (0, 'go'): 0.25,
            (0, 'java'): 0.5,
            (1, 'go'): 0.375,
            (1, 'java'): 0.25,
        }
        directory = _build(
            Path(self._tmp.name) / 'aa',
            latencies=latencies,
            timeout_at=None,
            summary=False,
            shared=False,
        )
        noise = checker.aa_noise(directory)
        self.assertEqual(noise['per_pair_differences'], [-0.25, 0.125])
        self.assertEqual(noise['noise_floor_range'], 0.375)
        self.assertEqual(noise['max_abs_per_pair_difference'], 0.25)
        self.assertIsNone(noise['problem'])

        def write_frozen(value):
            frozen = directory / 'frozen'
            frozen.mkdir(exist_ok=True)
            runs = []
            for pair in (1, 2):
                for variant in ('baseline', 'candidate'):
                    runs.append({'pair': pair, 'variant': variant, 'p95_seconds': value})
            (frozen / 'performance.json').write_text(json.dumps(runs, indent=2) + '\n', encoding='utf-8')

        write_frozen(0.375)
        verdict = checker.differential_verdict(directory / 'frozen' / 'performance.json', directory)
        self.assertEqual(verdict['median_instrument'], 0.3125)
        self.assertEqual(verdict['median_frozen'], 0.375)
        self.assertEqual(verdict['abs_median_difference'], 0.0625)
        self.assertTrue(verdict['passed'])
        self.assertEqual(checker.check_attempt(directory), [])
        self.assertIn(checker.DIFFERENTIAL_RULE, checker.differential_verdict.__doc__)

        write_frozen(1.0)
        failed = checker.differential_verdict(directory / 'frozen' / 'performance.json', directory)
        self.assertFalse(failed['passed'])
        self.assertEqual(failed['abs_median_difference'], 0.6875)
        self._expect(directory, 'median_frozen', 'frozen/performance.json', 'check_frozen_differential')

    def test_ungzip_csv_is_a_problem(self):
        directory = _build(Path(self._tmp.name) / 'ungzip', summary=False)
        meta = _load_meta(_meta(directory, 0, 'go'))
        csv_name = meta['csv']
        (directory / csv_name).write_bytes(b'not gzip at all')

        def assertion():
            problems = checker.check_attempt(directory)
            matched = [
                item for item in problems
                if csv_name in item and 'cannot read csv' in item
            ]
            self.assertTrue(matched, problems)

        self._expect_loader(assertion, csv_name)

    def test_csv_header_missing_columns_is_a_problem(self):
        directory = _build(Path(self._tmp.name) / 'short-header', summary=False)
        csv_name = _strip_csv_columns(directory, 0, 'go', ('failure_kind', 'device_id'))

        def assertion():
            problems = checker.check_attempt(directory)
            matched = [
                item for item in problems
                if csv_name in item and 'missing columns' in item
                and 'failure_kind' in item and 'device_id' in item
            ]
            self.assertTrue(matched, problems)
            self.assertFalse(
                any('counted rows' in item and 'are 0' in item for item in problems),
                problems,
            )

        self._expect_loader(assertion, csv_name)

    def test_run_json_without_csv_is_a_problem(self):
        directory = _build(Path(self._tmp.name) / 'no-csv-field', summary=False)
        path = _meta(directory, 0, 'go')
        meta = _load_meta(path)
        del meta['csv']
        _save_meta(path, meta)

        def assertion():
            problems = checker.check_attempt(directory)
            matched = [
                item for item in problems
                if path.name in item and 'csv is not recorded' in item
            ]
            self.assertEqual(matched, [f'{path.name}: csv is not recorded'], problems)

        self._expect_loader(assertion, path.name)

    def test_unreadable_csv_fails_the_differential(self):
        latencies = {
            (0, 'go'): 0.25,
            (0, 'java'): 0.5,
            (1, 'go'): 0.375,
            (1, 'java'): 0.25,
        }
        directory = _build(
            Path(self._tmp.name) / 'aa-unreadable',
            latencies=latencies,
            timeout_at=None,
            summary=False,
            shared=False,
        )
        frozen = directory / 'frozen'
        frozen.mkdir()
        frozen_runs = []
        for pair in (1, 2):
            for variant in ('baseline', 'candidate'):
                frozen_runs.append({'pair': pair, 'variant': variant, 'p95_seconds': 0.375})
        performance = frozen / 'performance.json'
        performance.write_text(json.dumps(frozen_runs, indent=2) + '\n', encoding='utf-8')
        before = checker.differential_verdict(performance, directory)
        self.assertTrue(before['passed'])
        meta = _load_meta(_meta(directory, 0, 'go'))
        csv_name = meta['csv']
        (directory / csv_name).write_bytes(b'not gzip at all')

        def assertion():
            verdict = checker.differential_verdict(performance, directory)
            self.assertFalse(verdict['passed'])
            self.assertIn(csv_name, verdict['problem'] or '')
            self.assertIsNone(verdict['median_instrument'])
            noise = checker.aa_noise(directory)
            self.assertFalse(noise['passed'])
            self.assertIn(csv_name, noise['problem'] or '')
            self.assertEqual(noise['per_pair_differences'], [])
            problems = checker.check_attempt(directory)
            self.assertTrue(any(csv_name in item and 'cannot read csv' in item for item in problems), problems)

        self._expect_loader(assertion, csv_name)

    def test_missing_csv_is_one_message(self):
        directory = _build(Path(self._tmp.name) / 'missing-csv', summary=False, shared=False)
        path = _meta(directory, 0, 'go')
        meta = _load_meta(path)
        (directory / meta['csv']).unlink()
        problems = checker.check_attempt(directory)
        self.assertEqual(problems, [f"{meta['csv']}: missing run csv for {path.name}"])

    def test_rule_is_stated_before_the_self_test_results(self):
        doc = (support.repo_root() / 'docs/java-port/phase4/P4-2.md').read_text(encoding='utf-8')
        rule = checker.DIFFERENTIAL_RULE
        self.assertIn(rule, doc)
        # The rule is fixed before the self-test results it judges, and no placeholder is left.
        self.assertLess(doc.index(rule), doc.index('## Self-test results'))
        self.assertNotIn('TODO(self-test)', doc)
        for snippet in (
            'scripts/verify-docker-lab.py:28',
            'scripts/verify-docker-lab.py:276',
            'scripts/verify-docker-lab.py:304',
            'scripts/verify-docker-lab.py:306',
            'scripts/verify-docker-lab.py:61',
            'scripts/verify-docker-lab.py:122',
            'scripts/verify-docker-lab.py:314',
            'internal/control/service.go:81',
            'ControlService.java:95',
            'cmd/dispatcher/main.go:160',
            'Outbox.java:139',
        ):
            self.assertIn(snippet, doc)

    def test_failed_verdict_names_the_file_and_the_cause(self):
        directory = _build(
            Path(self._tmp.name) / 'failed-verdict',
            pairs=1,
            timeout_at=None,
            summary=False,
            shared=False,
        )
        path = _meta(directory, 0, 'java')
        meta = _load_meta(path)
        cause = 'stack did not come up'
        meta['verdict'] = 'failed'
        meta['cause'] = cause
        del meta['csv']
        _save_meta(path, meta)
        (directory / 'pair-00-java.csv.gz').unlink()

        def assertion():
            problems = checker.check_attempt(directory)
            self.assertEqual(problems, [f'{path.name}: {cause}'])
            self.assertFalse(any('csv is not recorded' in item for item in problems))

        assertion()
        with support.patched(checker, 'check_verdict', lambda *args, **kwargs: []):
            try:
                assertion()
            except AssertionError:
                return
            self.fail('check_verdict removed and the failed run was still named')

    def test_aa_attempt_accepts_ab_sides(self):
        directory = _build(
            Path(self._tmp.name) / 'aa-ab',
            first='A',
            pairs=2,
            timeout_at=None,
            latencies={
                (0, 'A'): 0.25,
                (0, 'B'): 0.5,
                (1, 'A'): 0.5,
                (1, 'B'): 0.25,
            },
            summary=False,
            shared=False,
        )

        def go_java_only(pair_index, first):
            if first == 'go':
                even = ['go', 'java']
            elif first == 'java':
                even = ['java', 'go']
            else:
                return None
            if pair_index % 2 == 0:
                return list(even)
            return [even[1], even[0]]

        def assertion():
            self.assertEqual(checker.check_attempt(directory), [])
            meta = _load_meta(_meta(directory, 0, 'A'))
            self.assertEqual(meta['order'], ['A', 'B'])
            self.assertEqual(meta['side'], 'A')
            self.assertEqual(_load_meta(_meta(directory, 1, 'A'))['order'], ['B', 'A'])
            noise = checker.aa_noise(directory)
            self.assertIsNone(noise['problem'])
            self.assertTrue(noise['passed'])
            self.assertEqual(noise['first'], 'A')
            self.assertEqual(noise['per_pair_differences'], [-0.25, 0.25])
            self.assertEqual(noise['per_pair'][0]['side_a'], 'A')
            self.assertEqual(noise['per_pair'][0]['side_b'], 'B')

        assertion()
        with support.patched(checker, '_expected_order', go_java_only):
            try:
                assertion()
            except AssertionError:
                return
            self.fail('go/java-only order still accepted an A/B attempt')

    def test_aa_noise_accepts_ab_sides(self):
        directory = _build(
            Path(self._tmp.name) / 'aa-noise',
            first='A',
            pairs=1,
            timeout_at=None,
            latencies={(0, 'A'): 0.25, (0, 'B'): 0.5},
            summary=False,
            shared=False,
        )

        def assertion():
            noise = checker.aa_noise(directory)
            self.assertTrue(noise['passed'], noise)
            self.assertEqual(noise['per_pair'][0]['side_a'], 'A')
            self.assertEqual(noise['per_pair'][0]['side_b'], 'B')
            self.assertEqual(noise['per_pair_differences'], [-0.25])

        def reject(attempt_dir):
            del attempt_dir
            return checker._aa_noise_result(None, [], [], None, None, 'A/B sides are not accepted')

        assertion()
        with support.patched(checker, 'aa_noise', reject):
            try:
                assertion()
            except AssertionError:
                return
            self.fail('aa_noise replaced and an A/B attempt still passed')


if __name__ == '__main__':
    unittest.main()
