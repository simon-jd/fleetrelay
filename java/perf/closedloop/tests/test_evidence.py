"""Synthetic evidence tree for check.py. No Docker and no lab lock."""

import csv
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

import support
import test_checker

closedloop = support.load_closedloop()
import evidence_check
import frozen
import resources


PREFIX = 'p4-2-r1-'
FINGERPRINT = 'a' * 64
OTHER_FINGERPRINT = 'b' * 64
GO = {
    'control-api': 'sha256:go-control-api',
    'stream-gateway': 'sha256:go-stream-gateway',
    'dispatcher': 'sha256:go-dispatcher',
    'device-sim': 'sha256:device-sim',
}
JAVA = {
    'control-api': 'sha256:java-control-api',
    'stream-gateway': 'sha256:java-stream-gateway',
    'dispatcher': 'sha256:java-dispatcher',
    'device-sim': 'sha256:java-device-sim',
}
STACK = {
    'control-api': 'control-api',
    'dispatcher': 'dispatcher',
    'gateway-a': 'stream-gateway',
    'gateway-b': 'stream-gateway',
    'device-1': 'device-sim',
    'device-2': 'device-sim',
    'device-3': 'device-sim',
    'device-4': 'device-sim',
}
MODULES = ('checker.py', 'closedloop.py', 'resources.py')


def _gz(fieldnames, rows):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fieldnames, lineterminator='\n')
    writer.writeheader()
    for row in rows:
        writer.writerow({name: row[name] for name in fieldnames})
    return gzip.compress(buffer.getvalue().encode(), compresslevel=1)


def _sampler_bytes():
    start_ns = int(round(1000.0 * 1_000_000_000))
    stamps = (start_ns - 1_000_000_000, start_ns, start_ns + 1_000_000_000)
    usages = ('0', '1000000', '3000000')
    rss = ('100', '150', '250')
    memory = ('100', '200', '400')
    cgroup = []
    for service in ('control-api', 'dispatcher'):
        for stamp, usage, rss_kib, mem in zip(stamps, usages, rss, memory):
            cgroup.append({
                'mono_ns': str(stamp),
                'service': service,
                'usage_usec': usage,
                'memory_current': mem,
                'rss_kib': rss_kib,
            })
    pg = [
        {'mono_ns': str(start_ns), 'service': 'control-api', 'connections': '2'},
        {'mono_ns': str(start_ns), 'service': 'dispatcher', 'connections': '1'},
        {'mono_ns': str(start_ns), 'service': 'local', 'connections': '5'},
        {'mono_ns': str(start_ns + 500_000_000), 'service': 'control-api', 'connections': '4'},
    ]
    cgroup_gz = _gz(('mono_ns', 'service', 'usage_usec', 'memory_current', 'rss_kib'), cgroup)
    pg_gz = _gz(('mono_ns', 'service', 'connections'), pg)
    return cgroup_gz, pg_gz


def _services(kind, side):
    app = 'go' if kind in ('aa', 'frozen') or side in ('A', 'B', 'go') else side
    chosen = GO if app == 'go' else JAVA
    services = {}
    for name, image_service in STACK.items():
        ids = GO if image_service == 'device-sim' else chosen
        recorded = 'go' if image_service == 'device-sim' else app
        services[name] = {'image_id': ids[image_service], 'side': recorded}
    return services


# The rows' mono_submit_start is 1000.0 s and since_readiness_s 120.0 s: the
# latest of the four ready_monotonic values is 880.0 s.
READY_MONOTONIC = {'control-api': 870.0, 'dispatcher': 875.5, 'gateway-a': 880.0, 'gateway-b': 879.0}


def _ready(services):
    for name, value in READY_MONOTONIC.items():
        services[name]['ready_monotonic'] = value
    return services


def _images_document():
    rows = []
    for side, ids in (('go', GO), ('java', JAVA)):
        for service, image_id in ids.items():
            rows.append({
                'service': service,
                'side': side,
                'tag': f'fleetrelay-{service}:{side}',
                'image_id': image_id,
                'build_log': f'{service}.log',
            })
    return rows


def _performance():
    runs = []
    for pair in range(1, 6):
        for variant in ('baseline', 'candidate'):
            runs.append({
                'pair': pair,
                'variant': variant,
                'p95_seconds': 0.04,
                'samples': [0] * 100,
            })
    return runs


def _chmod_files(root):
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            path.chmod(0o644)


def _write_json(path, document):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def build_tree(base, *, evidence=True, prefix=PREFIX):
    """A valid source tree, or a valid evidence directory inside a fake repository."""
    support.reset_rules(closedloop)
    base = Path(base)
    if evidence:
        directory = base / 'docs' / 'evidence' / 'sample'
    else:
        directory = base
    perf = directory / 'perf' if evidence else base / 'build' / 'perf'
    closed = directory / 'closedloop' if evidence else base / 'build' / 'closedloop'
    images_path = (directory if evidence else base) / 'images.json'
    _write_json(images_path, _images_document())
    cgroup_gz, pg_gz = _sampler_bytes()
    sampler_dir = base / 'sampler-src'
    sampler_dir.mkdir(parents=True, exist_ok=True)
    (sampler_dir / 'cgroup.csv.gz').write_bytes(cgroup_gz)
    (sampler_dir / 'pgconn.csv.gz').write_bytes(pg_gz)

    def add_run(attempt, pair, side, order, position, first, kind, latency, start):
        rows = test_checker._make_rows(lambda _device, _index, latency=latency: latency, False)
        run_label = f'{attempt}-p{pair}-{side.lower()}'
        out = closed / attempt
        closedloop.write_run_outputs(
            out,
            pair=pair,
            side=side,
            order=order,
            position=position,
            first=first,
            label=attempt,
            pairs=1,
            warmup_seconds=120,
            device_side_image_ids=test_checker.IMAGES,
            rows=rows,
            run_label=run_label,
            kind=kind,
            image_set='go' if kind == 'aa' or side == 'go' else side,
            perf_attempt=f'build/perf/{run_label}',
            warmup=test_checker.warmup(120),
            run_config=test_checker.run_config(),
        )
        meta_path = out / f'pair-{pair:02d}-{side}.run.json'
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        loaded = closedloop.read_csv(str(out / meta['csv']))
        meta['resources'] = resources.load_sampler_summary(sampler_dir, loaded)
        meta['fingerprint'] = FINGERPRINT
        meta['start'] = start
        _write_json(meta_path, meta)
        copy = perf / run_label
        (copy / 'samplers').mkdir(parents=True, exist_ok=True)
        (copy / 'samplers' / 'cgroup.csv.gz').write_bytes(cgroup_gz)
        (copy / 'samplers' / 'pgconn.csv.gz').write_bytes(pg_gz)
        perf_side = 'go' if kind == 'aa' else side
        _write_json(copy / 'run.json', {
            'runner': 'perf',
            'label': run_label,
            'kind': kind,
            'side': perf_side,
            'device_side': 'go',
            'start': start,
            'verdict': 'passed',
            'exit_code': 0,
            'fingerprint': FINGERPRINT,
            'services': _ready(_services(kind, perf_side)),
            'cpuset_plan': 'lab',
            'overrides': {},
            'override_sha256': None,
            'steps': [{'step': 'cpuset-check', 'at': start}],
        })

    aa = prefix + 'aa'
    order = closedloop.pair_order(0, 'A')
    for position, side in enumerate(order):
        add_run(aa, 0, side, order, position, 'A', 'aa', 0.02 if side == 'A' else 0.05, '2026-12-03T02:00:00Z')
    gj = prefix + 'gj'
    order = closedloop.pair_order(0, 'go')
    for position, side in enumerate(order):
        add_run(gj, 0, side, order, position, 'go', 'go-vs-java', 0.03 if side == 'go' else 0.04, '2026-12-03T03:00:00Z')

    frozen_label = prefix + 'frozen'
    frozen_dir = perf / frozen_label
    frozen_dir.mkdir(parents=True, exist_ok=True)
    image_bytes = images_path.read_bytes()
    digest = hashlib.sha256(image_bytes).hexdigest()
    _write_json(frozen_dir / 'run.json', {
        'runner': 'perf',
        'label': frozen_label,
        'kind': 'frozen',
        'side': 'go',
        'device_side': 'go',
        'start': '2026-12-03T01:00:00Z',
        'verdict': 'passed',
        'exit_code': 0,
        'fingerprint': FINGERPRINT,
        'images_sha256': digest,
        'services': _services('frozen', 'go'),
    })
    raw = frozen_dir / 'raw'
    raw.mkdir(parents=True, exist_ok=True)
    _write_json(raw / 'performance.json', _performance())
    mapping = {tag: GO[frozen.TAG_SERVICE[tag]] for tag in closedloop.SHARED_TAGS}
    before = {tag: f'sha256:old-{index}' for index, tag in enumerate(closedloop.SHARED_TAGS)}
    tag_evidence = closedloop.SharedTagEvidence(before=before, during=dict(mapping), after=dict(before))
    frozen.write_frozen_tag_file(frozen_dir / 'shared-tags.json', tag_evidence, mapping, digest)
    (frozen_dir / 'images.json').write_bytes(image_bytes)
    early = prefix + 'frozen-early'
    _write_json(perf / early / 'run.json', {
        'runner': 'perf',
        'label': early,
        'kind': 'frozen',
        'side': 'go',
        'device_side': 'go',
        'start': '2026-12-03T00:00:00Z',
        'verdict': 'failed',
        'exit_code': 1,
        'cause': 'compose down exited 1',
        'fingerprint': FINGERPRINT,
        'services': _services('frozen', 'go'),
    })
    if evidence:
        package = support.closedloop_dir()
        module_root = base / 'java' / 'perf' / 'closedloop'
        module_root.mkdir(parents=True, exist_ok=True)
        for name in MODULES:
            shutil.copyfile(package / name, module_root / name)
            shutil.copyfile(package / name, directory / name)
        shutil.copyfile(package / 'evidence_check.py', directory / 'check.py')
        (directory / 'README.md').write_text(evidence_check.render_readme(directory), encoding='utf-8')
        _chmod_files(directory)
    return {'base': base, 'evidence': directory if evidence else None, 'images': images_path, 'prefix': prefix}


def _retouch(evidence):
    (evidence / 'README.md').write_text(evidence_check.render_readme(evidence), encoding='utf-8')
    (evidence / 'README.md').chmod(0o644)


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        support.reset_rules(closedloop)
        self.tmp = tempfile.TemporaryDirectory()
        self.built = build_tree(Path(self.tmp.name))
        self.evidence = self.built['evidence']

    def tearDown(self):
        self.tmp.cleanup()
        support.reset_rules(closedloop)

    def _expect(self, needle, function):
        def assertion():
            problems = evidence_check.check(self.evidence)
            self.assertEqual(len(problems), 1, problems)
            self.assertIn(needle, problems[0])

        assertion()
        replacement = lambda *args, **kwargs: []
        with support.patched(evidence_check, function, replacement):
            with self.assertRaises(AssertionError):
                assertion()

    def _expect_one(self, expected, function):
        def assertion():
            self.assertEqual(evidence_check.check(self.evidence), [expected])

        assertion()
        replacement = lambda *args, **kwargs: []
        with support.patched(evidence_check, function, replacement):
            with self.assertRaises(AssertionError):
                assertion()

    def test_valid_tree_reports_nothing(self):
        self.assertEqual(evidence_check.check(self.evidence), [])

    def test_frozen_after_id_must_equal_before(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'shared-tags.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        tag = closedloop.SHARED_TAGS[0]
        document['after'][tag] = 'sha256:changed'
        _write_json(path, document)
        self._expect('after', 'check_restored_tags')

    def test_during_id_must_equal_the_go_image(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'shared-tags.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        tag = 'fleetrelay-lab-control-api:candidate'
        document['during'][tag] = 'sha256:not-the-go-id'
        _write_json(path, document)
        self._expect('during', 'check_during_ids')

    def test_missing_performance_json_is_a_problem(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'raw' / 'performance.json'
        path.unlink()
        _retouch(self.evidence)
        self._expect('raw/performance.json is missing', 'check_frozen_files')

    def test_missing_shared_tags_is_a_problem(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'shared-tags.json'
        path.unlink()
        self._expect('shared-tags.json is missing', 'check_frozen_files')

    def test_differential_fails_when_the_gap_is_at_least_the_maximum(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'raw' / 'performance.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        for run in document:
            run['p95_seconds'] = 1
        _write_json(path, document)
        _retouch(self.evidence)
        self._expect('is not <', 'check_differential_rule')

    def test_missing_perf_copy_is_a_problem(self):
        label = PREFIX + 'aa-p0-a'
        shutil.rmtree(self.evidence / 'perf' / label)
        _retouch(self.evidence)
        self._expect(f'perf/{label} is missing', 'check_perf_present')

    def test_sampler_sha_must_match_the_published_file(self):
        path = self.evidence / 'closedloop' / (PREFIX + 'aa') / 'pair-00-A.run.json'
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['resources']['sampler_sha256']['cgroup.csv.gz'] = '0' * 64
        _write_json(path, meta)
        self._expect('sampler_sha256', 'check_sampler_sha')

    def test_stored_resources_off_by_one_cpu_second(self):
        path = self.evidence / 'closedloop' / (PREFIX + 'aa') / 'pair-00-A.run.json'
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['resources']['services']['control-api']['cpu_seconds'] = (
            meta['resources']['services']['control-api']['cpu_seconds'] + 1
        )
        _write_json(path, meta)
        self._expect('cpu_seconds', 'check_stored_resources')

    def _edit_perf(self, label, change):
        path = self.evidence / 'perf' / label / 'run.json'
        meta = json.loads(path.read_text(encoding='utf-8'))
        change(meta)
        _write_json(path, meta)

    def test_since_readiness_is_recomputed_from_the_perf_copy(self):
        self.assertEqual(evidence_check.check_readiness_recomputed(self.evidence), [])
        # A later gateway-a readiness: every row's recorded 120 s is wrong and
        # the recomputed 119.5 s lies inside the warm-up.
        self._edit_perf(PREFIX + 'gj-p0-java', lambda meta: meta['services']['gateway-a'].update(ready_monotonic=880.5))

        def assertion():
            problems = evidence_check.check(self.evidence)
            self.assertTrue(problems)
            self.assertTrue(all('gj/pair-00-java.csv.gz' in item for item in problems), problems[:3])
            self.assertEqual(sum('since_readiness_s 120.0 != recomputed 119.5' in item for item in problems), 100)
            self.assertEqual(sum('inside warm-up' in item for item in problems), 100)

        assertion()
        with support.patched(evidence_check, 'check_readiness_recomputed', lambda *args, **kwargs: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_missing_ready_monotonic_is_a_problem(self):
        self._edit_perf(PREFIX + 'aa-p0-b', lambda meta: meta['services']['dispatcher'].pop('ready_monotonic'))
        self._expect('dispatcher ready_monotonic is missing', 'check_readiness_recomputed')

    def test_plan_and_overrides_must_equal_the_perf_copy(self):
        self._edit_perf(PREFIX + 'aa-p0-a', lambda meta: meta.update(cpuset_plan='control-api-2cpu'))
        self._expect("cpuset_plan 'lab' != perf/", 'check_run_config')

    def test_changed_perf_overrides_are_a_problem(self):
        def change(meta):
            meta['overrides'] = {'control_api_cpus': 2}
            meta['override_sha256'] = '0' * 64

        self._edit_perf(PREFIX + 'gj-p0-go', change)

        def assertion():
            problems = evidence_check.check(self.evidence)
            self.assertEqual(len(problems), 2, problems)
            self.assertTrue(any('overrides' in item for item in problems), problems)
            self.assertTrue(any('override_sha256' in item for item in problems), problems)

        assertion()
        with support.patched(evidence_check, 'check_run_config', lambda *args, **kwargs: []):
            with self.assertRaises(AssertionError):
                assertion()

    def test_perf_copy_without_cpuset_check_is_a_problem(self):
        self._edit_perf(PREFIX + 'gj-p0-java', lambda meta: meta.update(steps=[]))
        self._expect('cpuset-check step is missing', 'check_run_config')

    def test_two_fingerprints_are_a_problem(self):
        path = self.evidence / 'perf' / (PREFIX + 'gj-p0-java') / 'run.json'
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['fingerprint'] = OTHER_FINGERPRINT
        _write_json(path, meta)
        self._expect('fingerprints differ', 'check_fingerprints')

    def test_aa_side_rejects_a_java_image(self):
        path = self.evidence / 'perf' / (PREFIX + 'aa-p0-a') / 'run.json'
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['services']['control-api']['image_id'] = JAVA['control-api']
        _write_json(path, meta)
        self._expect('image id', 'check_image_ids')

    def test_readme_must_match_the_rendered_text(self):
        path = self.evidence / 'README.md'
        text = path.read_text(encoding='utf-8')
        path.write_text(text.replace('Plan:', 'Xlan:', 1), encoding='utf-8')
        self._expect('README.md is not the rendered text', 'check_readme')

    def test_xz_bytes_named_gz_are_refused(self):
        path = self.evidence / 'nested.gz'
        path.write_bytes(b'\xfd7zXZ\x00' + b'rest')
        path.chmod(0o644)
        self._expect('xz', 'check_compression')

    def test_gzip_of_a_gzip_is_refused(self):
        path = self.evidence / 'twice.gz'
        path.write_bytes(gzip.compress(gzip.compress(b'{}'), compresslevel=1))
        path.chmod(0o644)
        self._expect('gzip of compressed data', 'check_compression')

    def test_symlink_is_refused(self):
        os.symlink(self.evidence / 'README.md', self.evidence / 'link.txt')
        self._expect('symlink', 'check_symlink_entries')

    def test_executable_bit_is_refused(self):
        path = self.evidence / 'README.md'
        path.chmod(0o755)
        self._expect('executable', 'check_executable_bits')

    def test_latest_aa_attempt_must_pass(self):
        attempt = self.evidence / 'closedloop' / (PREFIX + 'aa')
        for name in ('pair-00-A.run.json', 'pair-00-B.run.json'):
            path = attempt / name
            meta = json.loads(path.read_text(encoding='utf-8'))
            meta['verdict'] = 'failed'
            meta['cause'] = 'stack did not come up'
            _write_json(path, meta)
        _retouch(self.evidence)
        self._expect('did not pass', 'check_plan')

    def test_earlier_failed_attempt_must_be_listed(self):
        path = self.evidence / 'README.md'
        kept = [
            line for line in path.read_text(encoding='utf-8').splitlines(keepends=True)
            if PREFIX + 'frozen-early' not in line
        ]
        path.write_text(''.join(kept), encoding='utf-8')
        self._expect('is not listed', 'check_plan')

    def test_copied_modules_must_match_the_repository_copies(self):
        path = self.evidence / 'checker.py'
        path.write_bytes(path.read_bytes() + b'\n')
        self._expect('differs from the repository copy', 'check_module_bytes')

    def test_closedloop_attempt_must_pass_check_attempt(self):
        path = self.evidence / 'closedloop' / (PREFIX + 'gj') / 'pair-00-go.run.json'
        meta = json.loads(path.read_text(encoding='utf-8'))
        meta['rules_all_on'] = False
        _write_json(path, meta)
        self._expect('rules_all_on', 'check_closedloop')

    def test_readme_absolute_path_is_a_problem(self):
        path = self.evidence / 'README.md'
        path.write_text(path.read_text(encoding='utf-8') + '/tmp/place\n', encoding='utf-8')
        self._expect('absolute path', 'check_local_text')

    def _set_images_sha(self, name, value):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / name
        document = json.loads(path.read_text(encoding='utf-8'))
        document['images_sha256'] = value
        _write_json(path, document)
        return document

    def test_run_json_images_sha256_changed_by_one_character(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'run.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        digest = document['images_sha256']
        changed = digest[:-1] + ('0' if digest[-1] != '0' else '1')
        self._set_images_sha('run.json', changed)
        self._expect_one(
            f'perf/{PREFIX}frozen/run.json images_sha256 {changed} != images.json {digest}',
            'check_published_images',
        )

    def test_shared_tags_images_sha256_changed(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'shared-tags.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        digest = document['images_sha256']
        changed = digest[:-1] + ('0' if digest[-1] != '0' else '1')
        self._set_images_sha('shared-tags.json', changed)
        self._expect_one(
            f'perf/{PREFIX}frozen/shared-tags.json images_sha256 {changed} != images.json {digest}',
            'check_published_images',
        )

    def test_frozen_images_differing_by_one_byte(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'images.json'
        data = path.read_bytes()
        flipped = b'x' if data[-1:] != b'x' else b'y'
        path.write_bytes(data[:-1] + flipped)
        self._expect_one(
            f'perf/{PREFIX}frozen/images.json differs from images.json',
            'check_published_images',
        )

    def test_missing_images_sha256_is_a_problem(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'run.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        del document['images_sha256']
        _write_json(path, document)
        self._expect_one(
            f'perf/{PREFIX}frozen/run.json images_sha256 is missing',
            'check_published_images',
        )

    def test_missing_frozen_images_copy_is_a_problem(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'images.json'
        path.unlink()
        self._expect_one(
            f'perf/{PREFIX}frozen/images.json is missing',
            'check_published_images',
        )

    def test_missing_shared_tags_images_sha256_is_a_problem(self):
        path = self.evidence / 'perf' / (PREFIX + 'frozen') / 'shared-tags.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        del document['images_sha256']
        _write_json(path, document)
        self._expect_one(
            f'perf/{PREFIX}frozen/shared-tags.json images_sha256 is missing',
            'check_published_images',
        )

    def test_missing_top_level_images_json_is_reported_by_the_images_rule(self):
        (self.evidence / 'images.json').unlink()

        def assertion():
            problems = evidence_check.check_published_images(self.evidence)
            self.assertIn('images.json is missing', problems)

        assertion()
        replacement = lambda *args, **kwargs: []
        with support.patched(evidence_check, 'check_published_images', replacement):
            with self.assertRaises(AssertionError):
                assertion()

    def test_images_json_absolute_path_is_a_problem(self):
        path = self.evidence / 'images.json'
        document = json.loads(path.read_text(encoding='utf-8'))
        document[0]['note'] = '/opt/fleetrelay/control-api'
        _write_json(path, document)
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        frozen_dir = self.evidence / 'perf' / (PREFIX + 'frozen')
        (frozen_dir / 'images.json').write_bytes(raw)
        self._set_images_sha('run.json', digest)
        self._set_images_sha('shared-tags.json', digest)
        self._expect_one('images.json contains an absolute path', 'check_published_images')


if __name__ == '__main__':
    unittest.main()
