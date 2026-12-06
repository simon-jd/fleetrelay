"""Evidence check for the closed-loop comparison, Go against Java.

Run as ``python3 -B check.py`` from any working directory; every path is taken
from this file's location. ``--render`` writes README.md and results.json from
the raw files and prints the results block of the package document; without it
the published README.md, results.json and the package document's block must
equal what this file renders.

Modules imported from beside this file, each byte-for-byte the repository copy
when the directory sits inside the repository: checker.py, closedloop.py,
resources.py (closed-loop instrument), instrument_check.py (the instrument's
evidence check, for its file, perf-copy and resource-summary checks), quiet.py
(``voided_groups``) and lab_signatures.py (host interference signatures).
Percentiles, medians, thresholds and the comparison are computed here.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import json
import math
import re
import shutil
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import checker  # noqa: E402
import closedloop  # noqa: E402
import instrument_check  # noqa: E402
import lab_signatures  # noqa: E402
import quiet  # noqa: E402

SCHEMA = 'p4-4-prereg-1'
FORMULA = 'max_abs_per_pair_aa_difference'
POOLED_FORMULA = 'max(max_abs_per_pair_aa_difference, max_side_abs_pooled_a_minus_pooled_b)'
STATISTICS = ('median_of_per_run', 'pooled')
TIMINGS = (
    'client_submit_to_succeeded_s',
    'created_to_routed_us',
    'routed_to_succeeded_us',
    'created_to_succeeded_us',
)
PERCENTILES = (('p50', 0.50), ('p95', 0.95), ('p99', 0.99))
APP_SERVICES = ('control-api', 'dispatcher', 'gateway-a', 'gateway-b')
IMAGE_SERVICE = {
    'control-api': 'control-api',
    'dispatcher': 'dispatcher',
    'gateway-a': 'stream-gateway',
    'gateway-b': 'stream-gateway',
}
DEVICES = ('device-1', 'device-2', 'device-3', 'device-4')
PG_CLIENTS = ('control-api', 'dispatcher')
MODULES = {
    'checker.py': 'java/perf/closedloop/checker.py',
    'closedloop.py': 'java/perf/closedloop/closedloop.py',
    'resources.py': 'java/perf/closedloop/resources.py',
    'instrument_check.py': 'java/perf/closedloop/evidence_check.py',
    'quiet.py': 'java/perf/quiet.py',
    'lab_signatures.py': 'java/scripts/lab_signatures.py',
}
RUNNER_ONLY_PARAMETERS = ('label', 'pairs', 'first')
YIELD_KEYS = {'utc', 'other_build_lock_free', 'gpu_lock_free', 'other_worker_idle', 'other_containers',
              'private_log_sha256'}
YIELD_MAX_GAP_S = 5 * 60 + 30
YIELD_MAX_SPAN_S = 4 * 3600
MARKER_MAX_S = 48 * 3600
DOC_BEGIN = '<!-- results:begin (rendered by check.py --render) -->'
DOC_END = '<!-- results:end -->'
OTHER = {'go': 'java', 'java': 'go', 'A': 'B', 'B': 'A'}
_TRY_LABEL = re.compile(r'^(?P<group>.+)-k(?P<k>[0-9]+)-t(?P<t>[0-9]+)$')
REWRITE_RECORD = 'publish-rewrites.jsonl'
REWRITE_TOKEN = '<window-build-dir>'
REWRITE_IMAGES = '<repo>/build/<window-build-dir>/images.json'
REWRITE_KEYS = {'file', 'field', 'token', 'sha256_before', 'sha256_after'}
_PLACEHOLDER = re.compile(r'<[a-z][a-z0-9-]*>')
TIMING_HEADS = {
    'client_submit_to_succeeded_s': 'client',
    'created_to_routed_us': 'created-to-routed',
    'routed_to_succeeded_us': 'routed-to-SUCCEEDED',
    'created_to_succeeded_us': 'created-to-SUCCEEDED',
}


class Problems(list):
    def add(self, text):
        self.append(text)


# ---------------------------------------------------------------- helpers

def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, ValueError):
        return None


def read_jsonl(path):
    rows = []
    try:
        text = Path(path).read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return None
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            return None
    return rows


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def parse_utc(text):
    if not isinstance(text, str) or not text:
        raise ValueError(f'not a UTC time: {text!r}')
    value = text.replace('Z', '+00:00')
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def nearest_rank(values, p):
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * p) - 1)]


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return None
    mid = n // 2
    return ordered[mid] if n % 2 else (ordered[mid - 1] + ordered[mid]) / 2


def derived(row):
    """The four derived timings of one counted row; a failure has none."""
    out = dict.fromkeys(TIMINGS)
    if row.failure_kind:
        return out
    if row.mono_succeeded is not None and row.mono_submit_start is not None:
        out['client_submit_to_succeeded_s'] = row.mono_succeeded - row.mono_submit_start
    if row.created_at_us is not None and row.routed_at_us is not None:
        out['created_to_routed_us'] = row.routed_at_us - row.created_at_us
    if row.routed_at_us is not None and row.updated_at_us is not None:
        out['routed_to_succeeded_us'] = row.updated_at_us - row.routed_at_us
    if row.created_at_us is not None and row.updated_at_us is not None:
        out['created_to_succeeded_us'] = row.updated_at_us - row.created_at_us
    return out


def display(timing, value):
    """Milliseconds for display: seconds x 1000, microseconds / 1000."""
    if value is None:
        return None
    return value * 1000.0 if timing.endswith('_s') else value / 1000.0


def fmt(value, digits=1):
    if value is None:
        return '-'
    return f'{value:.{digits}f}'


def run_label_of(meta):
    label = meta.get('run_label')
    if isinstance(label, str) and label:
        return label
    perf = meta.get('perf_attempt')
    return Path(perf).name if isinstance(perf, str) and perf else ''


# ---------------------------------------------------------------- loading

class Run:
    def __init__(self, root_name, root, attempt, name, meta):
        self.root_name = root_name
        self.root = root
        self.attempt = attempt
        self.name = name
        self.meta = meta
        self.label = run_label_of(meta)
        self.perf_dir = root / 'perf' / self.label if self.label else None
        self.perf = read_json(self.perf_dir / 'run.json') if self.perf_dir else None
        self._rows = None

    @property
    def where(self):
        prefix = '' if self.root_name == '' else self.root_name + '/'
        return f'{prefix}closedloop/{self.attempt.name}/{self.name}'

    @property
    def completed(self):
        return self.meta.get('verdict') == 'completed'

    def rows(self):
        if self._rows is None:
            self._rows = closedloop.read_csv(str(self.attempt / self.meta['csv']))
        return self._rows

    def span(self):
        perf = self.perf if isinstance(self.perf, dict) else {}
        return perf.get('start'), perf.get('end')


class Try:
    def __init__(self, group, pair, number, attempt, runs):
        self.group = group
        self.pair = pair
        self.number = number
        self.attempt = attempt
        self.runs = sorted(runs, key=lambda run: run.meta.get('position', 9))
        self.status = None   # valid, void, failed-interference, failed-other, incomplete, bad
        self.cause = ''

    @property
    def name(self):
        return f"{self.group['label']} pair {self.pair} try {self.number}"


def attempts_under(root):
    base = root / 'closedloop'
    if not base.is_dir():
        return []
    return [path for path in sorted(base.iterdir()) if path.is_dir() and not path.is_symlink()]


def load_groups(evidence, prereg, problems):
    """{group key: {'spec', 'tries': {pair: [Try]}}} and every Run seen."""
    design = prereg['design']
    specs = {}
    for side in design['calibration']['order']:
        spec = dict(design['calibration'][side])
        spec.update(key=f'cal-{side}', root_name='calibration', side_name=side)
        specs[spec['label']] = spec
    counted = dict(design['counted'])
    counted.update(key='counted', root_name='', side_name='go-vs-java')
    specs[counted['label']] = counted
    groups = {spec['key']: {'spec': spec, 'tries': {}} for spec in specs.values()}
    all_runs = []
    for root_name in ('calibration', ''):
        root = evidence / root_name if root_name else evidence
        for attempt in attempts_under(root):
            label = attempt.name
            match = _TRY_LABEL.match(label)
            if label in specs:
                spec, single, k_fixed, number = specs[label], False, None, 1
            elif match and match.group('group') in specs:
                spec, single = specs[match.group('group')], True
                k_fixed, number = int(match.group('k')), int(match.group('t'))
            else:
                problems.add(f'{root_name or "."}/closedloop/{label}: label is not a preregistered group or repeat')
                continue
            if spec['root_name'] != root_name:
                problems.add(f'closedloop/{label}: published under {root_name or "."}, '
                             f'preregistered under {spec["root_name"] or "."}')
                continue
            by_pair = {}
            for path in sorted(attempt.glob('*.run.json')):
                meta = read_json(path)
                if not isinstance(meta, dict):
                    problems.add(f'{root_name}/closedloop/{label}/{path.name}: not a JSON object')
                    continue
                run = Run(root_name, root, attempt, path.name, meta)
                all_runs.append(run)
                by_pair.setdefault(meta.get('pair'), []).append(run)
            for pair_index, runs in sorted(by_pair.items(), key=lambda item: str(item[0])):
                if single:
                    if pair_index != 0:
                        problems.add(f'closedloop/{label}: a single-pair repeat must record pair 0')
                        continue
                    k = k_fixed
                else:
                    k = pair_index
                if not isinstance(k, int) or not 0 <= k < spec['pairs']:
                    problems.add(f'closedloop/{label}: pair {k!r} is outside the preregistered pairs')
                    continue
                expected_first = spec['first'] if k % 2 == 0 else OTHER[spec['first']]
                for run in runs:
                    meta = run.meta
                    params = meta.get('parameters') if isinstance(meta.get('parameters'), dict) else {}
                    want_first = expected_first if single else spec['first']
                    want_pairs = 1 if single else spec['pairs']
                    if meta.get('first') != want_first or params.get('pairs') != want_pairs:
                        problems.add(f'{run.where}: first {meta.get("first")!r} / pairs {params.get("pairs")!r} '
                                     f'do not follow the preregistered order for pair {k} '
                                     f'(want {want_first!r} / {want_pairs})')
                    if meta.get('kind') != spec['kind']:
                        problems.add(f'{run.where}: kind {meta.get("kind")!r} != {spec["kind"]!r}')
                    if spec['kind'] == 'aa' and meta.get('image_set') != spec['image_set']:
                        problems.add(f'{run.where}: image_set {meta.get("image_set")!r} != {spec["image_set"]!r}')
                    if spec['kind'] == 'aa' and meta.get('side') not in ('A', 'B'):
                        problems.add(f'{run.where}: A/A side {meta.get("side")!r} is not A or B')
                    if spec['kind'] != 'aa' and meta.get('side') not in ('go', 'java'):
                        problems.add(f'{run.where}: side {meta.get("side")!r} is not go or java')
                groups[spec['key']]['tries'].setdefault(k, []).append(Try(spec, k, number, attempt, runs))
    return groups, all_runs


# ---------------------------------------------------------------- checks

def check_files(evidence, problems):
    problems.extend(instrument_check.check_symlink_entries(evidence))
    problems.extend(instrument_check.check_executable_bits(evidence))
    problems.extend(instrument_check.check_compression(evidence))
    repo = evidence.parents[2] if len(evidence.parents) >= 3 else None
    for name, source in MODULES.items():
        copy = evidence / name
        if not copy.is_file():
            problems.add(f'{name} is missing beside check.py')
            continue
        if repo is not None and (repo / 'java').is_dir():
            original = repo / source
            if not original.is_file() or copy.read_bytes() != original.read_bytes():
                problems.add(f'{name} differs from {source}')


def load_prereg(evidence, problems):
    path = evidence / 'prereg.json'
    prereg = read_json(path)
    if not isinstance(prereg, dict):
        problems.add('prereg.json is missing or not a JSON object')
        return None, None
    digest = sha256_file(path)
    if prereg.get('schema') != SCHEMA:
        problems.add(f'prereg.json schema {prereg.get("schema")!r} != {SCHEMA}')
    text = path.read_text(encoding='utf-8')
    if 'FILL-AT-WINDOW' in text:
        problems.add('prereg.json still holds FILL-AT-WINDOW placeholders')
    threshold = prereg.get('threshold') if isinstance(prereg.get('threshold'), dict) else {}
    for statistic, formula in (('median_of_per_run', FORMULA), ('pooled', POOLED_FORMULA)):
        entry = threshold.get(statistic) if isinstance(threshold.get(statistic), dict) else {}
        if entry.get('formula') != formula:
            problems.add(f'prereg.json threshold formula for {statistic} {entry.get("formula")!r} is not {formula}')
    if list(prereg.get('timings') or []) != list(TIMINGS):
        problems.add('prereg.json timings differ from the four derived timings')
    if list(prereg.get('percentiles') or []) != [name for name, _ in PERCENTILES]:
        problems.add('prereg.json percentiles are not p50, p95, p99')
    if prereg.get('cpuset_plan') != 'lab':
        problems.add('prereg.json cpuset_plan is not lab')
    if prereg.get('overrides') != {}:
        problems.add('prereg.json names overrides; a Go-against-Java comparison uses none')
    params = prereg.get('parameters') if isinstance(prereg.get('parameters'), dict) else {}
    w = params.get('warmup_seconds')
    if not isinstance(w, (int, float)) or isinstance(w, bool) or w < 60:
        problems.add('prereg.json warmup_seconds is missing or below 60')
    design = prereg.get('design')
    try:
        cal = design['calibration']
        if list(cal['order']) != ['go', 'java']:
            raise KeyError('order')
        for side in ('go', 'java'):
            spec = cal[side]
            if spec['kind'] != 'aa' or spec['image_set'] != side or spec['pairs'] != 3 or spec['first'] not in ('A', 'B'):
                problems.add(f'prereg.json calibration {side} is not three A/A pairs on the {side} images')
            if not str(spec['label']).startswith('p4-4-cal-'):
                problems.add(f'prereg.json calibration {side} label does not start with p4-4-cal-')
        counted = design['counted']
        if counted['kind'] != 'go-vs-java' or counted['pairs'] != 5 or counted['first'] not in ('go', 'java'):
            problems.add('prereg.json counted design is not five Go/Java pairs')
        if not str(counted['label']).startswith('p4-4-') or str(counted['label']).startswith('p4-4-cal-'):
            problems.add('prereg.json counted label must start with p4-4- and not p4-4-cal-')
        repeats = design['repeat']['max_repeats_per_pair']
        if repeats != 3:
            problems.add('prereg.json max_repeats_per_pair is not 3')
    except (KeyError, TypeError) as error:
        problems.add(f'prereg.json design is incomplete: {error}')
        return None, digest
    return prereg, digest


def images_index(evidence, prereg, problems):
    path = evidence / 'images.json'
    document = read_json(path)
    if not isinstance(document, list):
        problems.add('images.json is missing or not a list')
        return {}
    if any(instrument_check._string_is_absolute(text) for text in instrument_check._walk_strings(document)):
        problems.add('images.json contains an absolute path')
    tags = {}
    index = {}
    for record in document:
        if isinstance(record, dict):
            tags[record.get('tag')] = record.get('image_id')
            index[(record.get('service'), record.get('side'))] = record.get('image_id')
    if prereg is not None:
        if prereg.get('images_sha256') != sha256_file(path):
            problems.add('images.json SHA-256 differs from prereg.json images_sha256')
        if prereg.get('image_ids') != tags:
            problems.add('images.json tags and ids differ from prereg.json image_ids')
    return index


def check_prereg_runs(prereg, digest, runs, index, problems):
    """I1: every run (calibration and counted) against prereg.json."""
    params = prereg['parameters']
    created = prereg.get('created_utc')
    seen_perf = set()
    for run in runs:
        meta = run.meta
        cl_params = meta.get('parameters') if isinstance(meta.get('parameters'), dict) else {}
        stripped = {key: value for key, value in cl_params.items() if key not in RUNNER_ONLY_PARAMETERS}
        if stripped != params:
            problems.add(f'{run.where}: parameters differ from prereg.json')
        if meta.get('prereg_planned_sha256') != digest:
            problems.add(f'{run.where}: prereg_planned_sha256 {meta.get("prereg_planned_sha256")!r} != prereg.json')
        if (run.completed or 'prereg_sha256' in meta) and meta.get('prereg_sha256') != digest:
            problems.add(f'{run.where}: prereg_sha256 {meta.get("prereg_sha256")!r} != prereg.json')
        perf = run.perf
        if not isinstance(perf, dict):
            problems.add(f'{run.where}: perf copy {run.label!r} is missing')
            continue
        where = f'{run.root_name + "/" if run.root_name else ""}perf/{run.label}/run.json'
        seen_perf.add(run.label)
        if perf.get('prereg_sha256') != digest:
            problems.add(f'{where}: prereg_sha256 {perf.get("prereg_sha256")!r} != prereg.json')
        if perf.get('fingerprint') != prereg.get('fingerprint'):
            problems.add(f'{where}: fingerprint differs from prereg.json')
        try:
            if created and perf.get('start') and parse_utc(perf['start']) <= parse_utc(created):
                problems.add(f'{where}: started before prereg.json was created')
        except ValueError as error:
            problems.add(f'{where}: {error}')
        if not run.completed:
            continue
        for field in ('parameters', 'overrides', 'image_ids', 'cpusets', 'limits'):
            if perf.get(field) != prereg.get(field):
                problems.add(f'{where}: {field} differs from prereg.json')
        if perf.get('cpuset_plan') != 'lab' or perf.get('override_sha256') is not None:
            problems.add(f'{where}: plan or override is not the lab plan without override')
        side = perf.get('side')
        expected_side = run.attempt_spec_side if hasattr(run, 'attempt_spec_side') else None
        if expected_side is not None and side != expected_side:
            problems.add(f'{where}: image side {side!r} != {expected_side!r}')
        services = perf.get('services') if isinstance(perf.get('services'), dict) else {}
        for name in APP_SERVICES:
            entry = services.get(name)
            actual = entry.get('image_id') if isinstance(entry, dict) else entry
            if actual != index.get((IMAGE_SERVICE[name], side)):
                problems.add(f'{where}: {name} image id is not the images.json {side} id')
        for name in DEVICES:
            entry = services.get(name)
            actual = entry.get('image_id') if isinstance(entry, dict) else entry
            if actual != index.get(('device-sim', 'go')):
                problems.add(f'{where}: {name} image id is not the images.json go device-sim id')
        perf_ids = {name: (entry.get('image_id') if isinstance(entry, dict) else entry)
                    for name, entry in services.items()}
        if meta.get('image_ids') != perf_ids:
            problems.add(f"{run.where}: image_ids differ from the perf copy's service image ids")
        if meta.get('device_side_image_ids') != {name: perf_ids.get(name) for name in DEVICES}:
            problems.add(f"{run.where}: device_side_image_ids differ from the perf copy's device image ids")
    return seen_perf


def check_publish_rewrites(evidence, problems):
    """The publication rewrite (P4-4.md, Deviations): besides `<repo>`, the only placeholder in a perf copy is
    REWRITE_TOKEN in its `images` field, each such file is listed in publish-rewrites.jsonl with the SHA-256 it
    was published with, and no other text file holds the token."""
    records = {}
    path = evidence / REWRITE_RECORD
    if path.exists():
        rows = read_jsonl(path)
        if rows is None:
            problems.add(f'{REWRITE_RECORD} is not JSON lines')
            rows = []
        for n, row in enumerate(rows, 1):
            if (not isinstance(row, dict) or set(row) != REWRITE_KEYS or row.get('field') != 'images'
                    or row.get('token') != REWRITE_TOKEN or not isinstance(row.get('file'), str)):
                problems.add(f'{REWRITE_RECORD}:{n}: not a rewrite record of a perf images field')
                continue
            records[row['file']] = row
    for item in sorted(evidence.rglob('*')):
        if not item.is_file() or item.suffix in ('.gz', '.pyc') or item == evidence / 'check.py' or item == path:
            continue
        rel = item.relative_to(evidence).as_posix()
        try:
            text = item.read_text(encoding='utf-8')
        except (OSError, UnicodeError):
            continue
        is_perf = item.name == 'run.json' and item.parent.parent.name == 'perf'
        if is_perf:
            doc = read_json(item)
            strays = set()
            for value in instrument_check._walk_strings(doc if doc is not None else []):
                strays.update(token for token in _PLACEHOLDER.findall(value) if token not in ('<repo>', REWRITE_TOKEN))
            if strays:
                problems.add(f'{rel}: placeholder(s) {sorted(strays)} other than <repo> and {REWRITE_TOKEN}')
        if REWRITE_TOKEN not in text:
            if rel in records:
                problems.add(f'{REWRITE_RECORD}: {rel} holds no {REWRITE_TOKEN}')
            continue
        record = records.get(rel)
        if record is None or not is_perf:
            problems.add(f'{rel}: holds {REWRITE_TOKEN} without a publication rewrite record')
            continue
        if not isinstance(doc, dict) or doc.get('images') != REWRITE_IMAGES or text.count(REWRITE_TOKEN) != 1:
            problems.add(f'{rel}: {REWRITE_TOKEN} is not only the images field {REWRITE_IMAGES!r}')
        if sha256_file(item) != record['sha256_after']:
            problems.add(f'{rel}: SHA-256 differs from the publication rewrite record')
    for rel in sorted(records):
        if not (evidence / rel).is_file():
            problems.add(f'{REWRITE_RECORD}: {rel} is not published')


def perf_copy_checks(evidence, problems):
    """The instrument's perf-copy, sampler, resource, readiness and plan checks on both roots."""
    for root_name in ('calibration', ''):
        root = evidence / root_name if root_name else evidence
        prefix = root_name + '/' if root_name else ''
        for function in (instrument_check.check_perf_present, instrument_check.check_sampler_sha,
                         instrument_check.check_stored_resources, instrument_check.check_readiness_recomputed,
                         instrument_check.check_run_config):
            for item in function(root):
                problems.add(prefix + item)


def pair_checker_problems(attempt, pair_index):
    """checker.check_attempt on this pair's files alone (a stopped attempt keeps its earlier pairs)."""
    names = sorted(path.name for path in attempt.glob(f'pair-{pair_index:02d}-*.run.json'))
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / attempt.name
        target.mkdir()
        for name in names:
            shutil.copy2(attempt / name, target / name)
            meta = read_json(attempt / name) or {}
            csv_name = meta.get('csv')
            if isinstance(csv_name, str) and (attempt / csv_name).is_file():
                shutil.copy2(attempt / csv_name, target / csv_name)
        found = checker.check_attempt(target)
    keep = []
    other = re.compile(r'^pair-(\d+)-[A-Za-z]+\.run\.json: missing run$')
    for item in found:
        match = other.match(item)
        if match and int(match.group(1)) != pair_index:
            continue
        keep.append(item)
    return keep


def classify_tries(groups, quiet_rows, problems):
    for group in groups.values():
        spec = group['spec']
        for k, tries in group['tries'].items():
            for attempt_try in tries:
                runs = attempt_try.runs
                failed = [run for run in runs if not run.completed]
                if failed:
                    run = failed[0]
                    attempt_try.cause = str(run.meta.get('cause') or 'verdict is not completed')
                    signature = None
                    if run.perf_dir is not None and run.perf_dir.is_dir():
                        try:
                            signature = lab_signatures.find_signature(run.perf_dir)
                        except (OSError, ValueError):
                            signature = None
                    attempt_try.status = 'failed-interference' if signature else 'failed-other'
                    if signature:
                        attempt_try.cause += f' [host interference: {signature["signature"]}]'
                    continue
                if len(runs) != 2:
                    attempt_try.status = 'incomplete'
                    attempt_try.cause = f'{len(runs)} run(s) recorded'
                    continue
                if spec['kind'] == 'aa':
                    for run in runs:
                        run.attempt_spec_side = spec['image_set']
                else:
                    for run in runs:
                        run.attempt_spec_side = run.meta.get('side')
                index = runs[0].meta.get('pair')
                found = pair_checker_problems(attempt_try.attempt, index)
                if found:
                    attempt_try.status = 'bad'
                    for item in found:
                        problems.add(f'{runs[0].where.rsplit("/", 1)[0]}/{item}')
                    continue
                spans = [run.span() for run in runs]
                if any(not edge for span in spans for edge in span):
                    attempt_try.status = 'void'
                    attempt_try.cause = 'pair span is not recorded'
                    continue
                start = min((span[0] for span in spans), key=parse_utc)
                end = max((span[1] for span in spans), key=parse_utc)
                if not start or not end:
                    attempt_try.status = 'void'
                    attempt_try.cause = 'pair span is not recorded'
                    continue
                if quiet.voided_groups(quiet_rows, [{'name': 'pair', 'start': start, 'end': end}]):
                    attempt_try.status = 'void'
                    attempt_try.cause = 'quiet-window hit or gap in the pair span'
                    continue
                attempt_try.status = 'valid'


def used_tries(groups, max_repeats, problems):
    """{group key: {pair: Try}} with the first valid try of every pair."""
    used = {}
    for key, group in groups.items():
        spec = group['spec']
        used[key] = {}
        for k in range(spec['pairs']):
            tries = sorted(group['tries'].get(k, []), key=lambda item: item.number)
            numbers = [item.number for item in tries]
            if numbers != list(range(1, len(tries) + 1)):
                problems.add(f'{spec["label"]} pair {k}: tries {numbers} are not 1..n')
            if len(tries) > 1 + max_repeats:
                problems.add(f'{spec["label"]} pair {k}: {len(tries) - 1} repeats exceed {max_repeats}')
            chosen = None
            for item in tries:
                if chosen is not None:
                    problems.add(f'{item.name}: a try after the valid try {chosen.number}')
                    continue
                if item.status == 'valid':
                    chosen = item
                elif item.status == 'failed-other':
                    problems.add(f'{item.name}: failed for a reason that is not host interference '
                                 f'({item.cause}); escalate')
                elif item.status == 'incomplete':
                    problems.add(f'{item.name}: {item.cause}')
            if chosen is None:
                problems.add(f'{spec["label"]} pair {k}: no valid try')
            else:
                used[key][k] = chosen
    return used


def check_window(evidence, runs, prereg, problems):
    """Host marker, yield summary, quiet summary, manifest and shared tags (I4, I2)."""
    window = read_json(evidence / 'window.json')
    yield_rows = read_jsonl(evidence / 'hostyield' / 'summary.jsonl')
    quiet_rows = read_jsonl(evidence / 'quiet' / 'summary.jsonl')
    manifest = read_jsonl(evidence / 'quiet' / 'manifest.jsonl')
    if not isinstance(window, dict):
        problems.add('window.json is missing')
        window = {}
    if yield_rows is None or not yield_rows:
        problems.add('hostyield/summary.jsonl is missing or empty')
        yield_rows = []
    if quiet_rows is None or not quiet_rows:
        problems.add('quiet/summary.jsonl is missing or empty')
        quiet_rows = []
    if manifest is None:
        problems.add('quiet/manifest.jsonl is missing')
        manifest = []
    spans = []
    for run in runs:
        start, end = run.span()
        try:
            spans.append((parse_utc(start), parse_utc(end)))
        except ValueError:
            problems.add(f'{run.where}: perf start or end is missing')
    first_start = min(span[0] for span in spans) if spans else None
    last_end = max(span[1] for span in spans) if spans else None
    try:
        if window.get('wp') != 'P4-4':
            problems.add('window.json wp is not P4-4')
        m_start = parse_utc(window.get('marker_start'))
        m_until = parse_utc(window.get('marker_until'))
        m_deleted = parse_utc(window.get('marker_deleted'))
        w_start = parse_utc(window.get('window_start'))
        w_end = parse_utc(window.get('window_end'))
        if (m_until - m_start).total_seconds() > MARKER_MAX_S:
            problems.add('window.json marker governs longer than 48 hours')
        if first_start is not None:
            if not (m_start <= w_start <= first_start):
                problems.add('window.json: the marker and the window do not start before the first run')
            if not (last_end <= w_end <= m_deleted <= m_until):
                problems.add('window.json: the window, marker deletion and until do not cover the last run')
    except ValueError as error:
        problems.add(f'window.json: {error}')
        m_start = None
    tags = window.get('shared_tags') if isinstance(window.get('shared_tags'), dict) else {}
    if not isinstance(tags.get('before'), dict) or tags.get('after') != tags.get('before'):
        problems.add('window.json shared tags after differ from before (or are not recorded)')
    # Host yield (rule b): completeness and the start condition.
    previous = None
    moments = []
    for number, row in enumerate(yield_rows, 1):
        if not isinstance(row, dict) or set(row) != YIELD_KEYS:
            problems.add(f'hostyield/summary.jsonl line {number}: keys are not the neutral summary keys')
            continue
        if not re.fullmatch(r'[0-9a-f]{64}', str(row.get('private_log_sha256'))):
            problems.add(f'hostyield/summary.jsonl line {number}: private_log_sha256 is not a SHA-256')
        try:
            moment = parse_utc(row['utc'])
        except ValueError as error:
            problems.add(f'hostyield/summary.jsonl line {number}: {error}')
            continue
        if previous is not None and (moment - previous).total_seconds() > YIELD_MAX_GAP_S:
            problems.add(f'hostyield/summary.jsonl line {number}: more than 5 min 30 s after the previous check')
        if previous is not None and moment < previous:
            problems.add(f'hostyield/summary.jsonl line {number}: out of order')
        previous = moment
        moments.append(moment)
    if moments:
        if (moments[-1] - moments[0]).total_seconds() > YIELD_MAX_SPAN_S:
            problems.add('hostyield: checks span more than 4 hours')
        if m_start is not None and moments[0] < m_start:
            problems.add('hostyield: first check before the marker was written')
        if first_start is not None and moments[-1] > first_start:
            problems.add('hostyield: last check after the first run started')
        last = yield_rows[-1]
        yielded = (last.get('other_build_lock_free') is True and last.get('gpu_lock_free') is True
                   and last.get('other_worker_idle') is True and last.get('other_containers') == 0)
        statement = window.get('background_load')
        if not yielded and not (isinstance(statement, str) and statement.strip()):
            problems.add('hostyield: the last check did not find the host yielded and no background-load '
                         'statement is recorded')
    # Quiet window: running for the whole window.
    try:
        q_moments = sorted(parse_utc(row['utc']) for row in quiet_rows)
    except (ValueError, KeyError, TypeError):
        problems.add('quiet/summary.jsonl: a row has no UTC time')
        q_moments = []
    if q_moments and first_start is not None:
        if q_moments[0] > first_start or q_moments[-1] < last_end:
            problems.add('quiet: the monitor did not run for the whole window')
    # Manifest: every run registered, every registered p4-4- label published.
    registered = {row.get('label') for row in manifest if isinstance(row, dict)}
    published = {run.label for run in runs}
    for label in sorted(published - registered):
        problems.add(f'quiet/manifest.jsonl: {label} is not registered')
    for label in sorted(label for label in registered - published if isinstance(label, str)):
        if label.startswith('p4-4-'):
            perf_dirs = [evidence / 'perf' / label, evidence / 'calibration' / 'perf' / label]
            if not any(path.is_dir() for path in perf_dirs):
                problems.add(f'quiet/manifest.jsonl: {label} is registered but not published')
    return window, quiet_rows


# ---------------------------------------------------------------- figures

def per_run_values(run):
    values = {timing: [] for timing in TIMINGS}
    counts = {'commands': 0, 'failures': 0, 'timeouts': 0}
    for row in run.rows():
        counts['commands'] += 1
        if row.failure_kind:
            counts['failures'] += 1
            if row.failure_kind == closedloop.FAILURE_TIMEOUT:
                counts['timeouts'] += 1
        for timing, value in derived(row).items():
            if value is not None:
                values[timing].append(value)
    return values, counts


def run_percentiles(values):
    out = {}
    for timing in TIMINGS:
        series = values[timing]
        out[timing] = {name: (nearest_rank(series, p) if series else None) for name, p in PERCENTILES}
    return out


def _blank():
    return {timing: {name: None for name, _ in PERCENTILES} for timing in TIMINGS}


def thresholds(used, prereg, problems):
    """I6, prereg.json threshold. Returns ({statistic: table}, per-pair A/A differences, pooled A-B per side).

    median_of_per_run: per timing and percentile, the largest absolute per-pair A/A difference of the
    per-run percentiles over the six calibration pairs. pooled: the larger of that value and, for each
    calibration side, |percentile of the side's three A runs pooled - percentile of its three B runs pooled|.
    """
    per_pair = _blank()
    pairs = []
    pooled_ab = {}
    for side in prereg['design']['calibration']['order']:
        halves = {'A': {timing: [] for timing in TIMINGS}, 'B': {timing: [] for timing in TIMINGS}}
        for k, item in sorted(used.get(f'cal-{side}', {}).items()):
            first, second = item.runs
            first_values = per_run_values(first)[0]
            second_values = per_run_values(second)[0]
            for run, values in ((first, first_values), (second, second_values)):
                half = run.meta.get('side')
                if half not in halves:
                    problems.add(f'{run.where}: A/A side {half!r} is not A or B')
                    continue
                for timing in TIMINGS:
                    halves[half][timing].extend(values[timing])
            a = run_percentiles(first_values)
            b = run_percentiles(second_values)
            diff = {}
            for timing in TIMINGS:
                diff[timing] = {}
                for name, _ in PERCENTILES:
                    if a[timing][name] is None or b[timing][name] is None:
                        problems.add(f'{item.name}: {timing} {name} has no ranked value')
                        diff[timing][name] = None
                        continue
                    d = a[timing][name] - b[timing][name]
                    diff[timing][name] = d
                    current = per_pair[timing][name]
                    per_pair[timing][name] = abs(d) if current is None else max(current, abs(d))
            pairs.append({'group': side, 'pair': k, 'try': item.number,
                          'first': first.meta.get('side'), 'difference': diff})
        side_ab = _blank()
        for timing in TIMINGS:
            for name, p in PERCENTILES:
                if halves['A'][timing] and halves['B'][timing]:
                    side_ab[timing][name] = (nearest_rank(halves['A'][timing], p)
                                             - nearest_rank(halves['B'][timing], p))
                else:
                    problems.add(f'calibration {side}: {timing} {name} has no pooled A or B value')
        pooled_ab[side] = side_ab
    pooled = _blank()
    for timing in TIMINGS:
        for name, _ in PERCENTILES:
            candidates = [per_pair[timing][name]]
            candidates += [abs(pooled_ab[side][timing][name]) for side in pooled_ab
                           if pooled_ab[side][timing][name] is not None]
            candidates = [value for value in candidates if value is not None]
            pooled[timing][name] = max(candidates) if candidates else None
    return {'median_of_per_run': per_pair, 'pooled': pooled}, pairs, pooled_ab


def side_figures(used_counted):
    by_side = {'go': [], 'java': []}
    for k, item in sorted(used_counted.items()):
        for run in item.runs:
            side = run.meta.get('side')
            if side in by_side:
                by_side[side].append((k, run))
    figures = {}
    for side, runs in by_side.items():
        per_run = []
        pooled_values = {timing: [] for timing in TIMINGS}
        totals = {'commands': 0, 'failures': 0, 'timeouts': 0}
        for k, run in runs:
            values, counts = per_run_values(run)
            per_run.append({'pair': k, 'run_label': run.label, 'counts': counts,
                            'percentiles': run_percentiles(values)})
            for timing in TIMINGS:
                pooled_values[timing].extend(values[timing])
            for key in totals:
                totals[key] += counts[key]
        median_of = {}
        pooled = {}
        for timing in TIMINGS:
            median_of[timing] = {}
            for name, p in PERCENTILES:
                series = [row['percentiles'][timing][name] for row in per_run
                          if row['percentiles'][timing][name] is not None]
                median_of[timing][name] = median(series) if series else None
            pooled[timing] = {name: (nearest_rank(pooled_values[timing], p) if pooled_values[timing] else None)
                              for name, p in PERCENTILES}
        figures[side] = {'runs': per_run, 'totals': totals, 'median_of_per_run': median_of, 'pooled': pooled}
    return figures, by_side


def comparison(figures, table):
    rows = []
    for statistic in ('median_of_per_run', 'pooled'):
        for timing in TIMINGS:
            for name, _ in PERCENTILES:
                go = figures['go'][statistic][timing][name]
                java = figures['java'][statistic][timing][name]
                limit = table[statistic][timing][name]
                if go is None or java is None or limit is None:
                    verdict, diff = 'not computable', None
                else:
                    diff = java - go
                    verdict = 'difference' if abs(diff) > limit else 'within noise'
                rows.append({'statistic': statistic, 'timing': timing, 'percentile': name, 'go': go,
                             'java': java, 'java_minus_go': diff, 'threshold': limit, 'verdict': verdict})
    return rows


def resource_figures(by_side):
    out = {}
    for side, runs in by_side.items():
        services = {}
        pg = {}
        for _k, run in runs:
            resources = run.meta.get('resources') if isinstance(run.meta.get('resources'), dict) else {}
            for service, row in (resources.get('services') or {}).items():
                entry = services.setdefault(service, {'cpu': [], 'rss_peak': []})
                entry['cpu'].append(row.get('cpu_seconds'))
                entry['rss_peak'].append(row.get('rss_kib_peak'))
            for service, row in (resources.get('pg_connections') or {}).items():
                entry = pg.setdefault(service, {'mean': [], 'peak': []})
                entry['mean'].append(row.get('mean'))
                entry['peak'].append(row.get('peak'))
        out[side] = {
            'services': {service: {'cpu_seconds_median': median(v['cpu']), 'cpu_seconds_min': min(v['cpu']),
                                   'cpu_seconds_max': max(v['cpu']), 'rss_kib_peak_max': max(v['rss_peak'])}
                         for service, v in sorted(services.items())},
            'pg_connections': {service: {'steady': median(v['mean']), 'peak': max(v['peak'])}
                               for service, v in sorted(pg.items())},
        }
    return out


_LOAD = re.compile(r'load average:\s*([0-9.]+),\s*([0-9.]+),\s*([0-9.]+)')


def host_state_load(path):
    try:
        text = Path(path).read_text(encoding='utf-8', errors='replace')
    except OSError:
        return None
    match = _LOAD.search(text)
    return [float(match.group(i)) for i in (1, 2, 3)] if match else None


def host_load(run):
    """Busy fraction of all CPUs between the host samples bracketing the counted window, max load1 there."""
    resources = run.meta.get('resources') or {}
    start_ns = int(round(float(resources['window_start']) * 1e9))
    end_ns = int(round(float(resources['window_end']) * 1e9))
    path = run.perf_dir / 'samplers' / 'host.csv.gz'
    with gzip.open(path, 'rt', newline='', encoding='utf-8') as handle:
        rows = list(csv.DictReader(handle))
    cpu = {}
    loads = []
    for row in rows:
        ns = int(row['mono_ns'])
        if row['kind'] == 'cpu':
            fields = [int(row[name] or 0) for name in ('user', 'nice', 'system', 'idle', 'iowait', 'irq',
                                                        'softirq', 'steal')]
            idle = fields[3] + fields[4]
            total = sum(fields)
            slot = cpu.setdefault(ns, [0, 0])
            slot[0] += idle
            slot[1] += total
        elif row['kind'] == 'load':
            loads.append((ns, float(row['load1'])))
    stamps = sorted(cpu)
    before = [ns for ns in stamps if ns <= start_ns]
    after = [ns for ns in stamps if ns >= end_ns]
    if not before or not after:
        raise ValueError('host sampler does not bracket the counted window')
    lo, hi = before[-1], after[0]
    d_idle = cpu[hi][0] - cpu[lo][0]
    d_total = cpu[hi][1] - cpu[lo][1]
    busy = 1.0 - d_idle / d_total if d_total > 0 else None
    bracket = [load for ns, load in loads if lo <= ns <= hi]
    return {
        'busy_fraction': busy,
        'load1_max': max(bracket) if bracket else None,
        'host_state_before': host_state_load(run.perf_dir / 'host-state-before.txt'),
        'host_state_after': host_state_load(run.perf_dir / 'host-state-after.txt'),
    }


# ---------------------------------------------------------------- rendering

def attempt_rows(groups):
    rows = []
    for group in groups.values():
        for k, tries in sorted(group['tries'].items()):
            for item in sorted(tries, key=lambda t: t.number):
                rows.append((group['spec']['label'], k, item.number, item.attempt.name,
                             ', '.join(run.label for run in item.runs), item.status, item.cause))
    return sorted(rows)


def render(evidence, prereg, digest, groups, used, table, aa_pairs, pooled_ab, figures, compare, resources, loads,
           window, cal_runs, cal_loads):
    lines = ['# Closed-loop comparison, Go against Java', '',
             'Rendered by `check.py --render` from the raw files in this directory; `python3 -B check.py` '
             'recomputes every figure and fails when this file differs.', '',
             f'- prereg.json SHA-256: `{digest}`',
             f'- code fingerprint: `{prereg.get("fingerprint")}`',
             f'- images built from: `{prereg.get("git_sha")}`',
             f'- window: {window.get("window_start")} to {window.get("window_end")} UTC',
             f'- background load statement: {window.get("background_load") or "none (host yielded)"}', '',
             '## Attempts', '', '| Group | Pair | Try | Attempt | Runs | Status | Cause |', '|---|---|---|---|---|---|---|']
    for row in attempt_rows(groups):
        lines.append('| ' + ' | '.join(str(cell) for cell in row) + ' |')
    lines += ['', '## Calibration (A/A) and thresholds', '',
              'Per-pair difference = per-run percentile of the pair\'s first side minus the other side (ms).', '',
              '| Group | Pair | ' + ' | '.join(f'{t} {p}' for t in TIMINGS for p, _ in PERCENTILES) + ' |',
              '|---|---|' + '---|' * (len(TIMINGS) * len(PERCENTILES))]
    for row in aa_pairs:
        cells = [fmt(display(t, row['difference'][t][p]), 2) for t in TIMINGS for p, _ in PERCENTILES]
        lines.append(f'| {row["group"]} | {row["pair"]} | ' + ' | '.join(cells) + ' |')
    for side in sorted(pooled_ab):
        cells = [fmt(display(t, pooled_ab[side][t][p]), 2) for t in TIMINGS for p, _ in PERCENTILES]
        lines.append(f'| {side} | pooled A - pooled B | ' + ' | '.join(cells) + ' |')
    for statistic in STATISTICS:
        cells = [fmt(display(t, table[statistic][t][p]), 2) for t in TIMINGS for p, _ in PERCENTILES]
        lines.append(f'| **threshold** | {statistic} | ' + ' | '.join(cells) + ' |')
    lines += ['', '### Calibration runs (ms, descriptive)', '',
              *per_run_table('Group', [(f'{row["group"]} {row["half"]}', row) for row in cal_runs]),
              '', '### Host load per calibration run', '', *host_load_table(cal_loads)]
    lines += ['', *results_block(figures, compare, resources, loads).splitlines()]
    return '\n'.join(lines) + '\n'


def results_block(figures, compare, resources, loads):
    lines = ['### Timings (ms), the preregistered rule', '',
             '| Statistic | Timing | Pct | Go | Java | Java - Go | Threshold | Verdict |',
             '|---|---|---|---|---|---|---|---|']
    for row in compare:
        t = row['timing']
        lines.append(f'| {row["statistic"]} | {t} | {row["percentile"]} | {fmt(display(t, row["go"]), 2)} | '
                     f'{fmt(display(t, row["java"]), 2)} | {fmt(display(t, row["java_minus_go"]), 2)} | '
                     f'{fmt(display(t, row["threshold"]), 2)} | {row["verdict"]} |')
    lines += ['', '### Per run (ms)', '', *per_run_table('Side', [(side, row) for side in ('go', 'java')
                                                                   for row in figures[side]['runs']])]
    lines += ['', '### Resources over the counted windows', '',
              '| Side | Service | CPU s median (min-max) | peak RSS KiB (max) |', '|---|---|---|---|']
    for side in ('go', 'java'):
        for service, row in resources[side]['services'].items():
            lines.append(f'| {side} | {service} | {fmt(row["cpu_seconds_median"], 3)} '
                         f'({fmt(row["cpu_seconds_min"], 3)}-{fmt(row["cpu_seconds_max"], 3)}) | '
                         f'{row["rss_kib_peak_max"]} |')
    lines += ['', '### PostgreSQL connections per service (F10)', '',
              '| Side | Service | steady (median of per-run mean) | peak |', '|---|---|---|---|']
    for side in ('go', 'java'):
        for service, row in resources[side]['pg_connections'].items():
            lines.append(f'| {side} | {service} | {fmt(row["steady"], 2)} | {row["peak"]} |')
    lines += ['', '### Host load per counted run', '', *host_load_table(loads)]
    return '\n'.join(lines) + '\n'


def per_run_table(first_head, rows):
    """One line per run: counts and p50/p95/p99 of each of the four derived timings."""
    lines = [f'| {first_head} | Pair | Run | Commands | Failures | Timeouts | '
             + ' | '.join(f'{TIMING_HEADS[t]} p50/p95/p99' for t in TIMINGS) + ' |',
             '|---|---|---|---|---|---|' + '---|' * len(TIMINGS)]
    for first, row in rows:
        c = row['counts']
        cells = ['/'.join(fmt(display(t, row['percentiles'][t][p])) for p, _ in PERCENTILES) for t in TIMINGS]
        lines.append(f'| {first} | {row["pair"]} | {row["run_label"]} | {c["commands"]} | {c["failures"]} | '
                     f'{c["timeouts"]} | ' + ' | '.join(cells) + ' |')
    return lines


def host_load_table(loads):
    lines = ['| Run | busy fraction (all CPUs) | max load1 | host-state before | host-state after |',
             '|---|---|---|---|---|']
    for label, row in loads:
        before = '/'.join(fmt(v, 2) for v in row['host_state_before']) if row['host_state_before'] else '-'
        after = '/'.join(fmt(v, 2) for v in row['host_state_after']) if row['host_state_after'] else '-'
        lines.append(f'| {label} | {fmt(row["busy_fraction"], 3)} | {fmt(row["load1_max"], 2)} | {before} | {after} |')
    return lines


def calibration_figures(used, prereg):
    """Descriptive: per-run figures and host load of the calibration runs used for the thresholds."""
    runs, loads = [], []
    for side in prereg['design']['calibration']['order']:
        group = f'cal-{side}'
        for k, item in sorted(used.get(group, {}).items()):
            for run in item.runs:
                values, counts = per_run_values(run)
                runs.append({'group': group, 'pair': k, 'half': run.meta.get('side'), 'run_label': run.label,
                             'counts': counts, 'percentiles': run_percentiles(values)})
                loads.append((run.label, host_load(run)))
    return runs, loads


def doc_block(block):
    return f'{DOC_BEGIN}\n{block}{DOC_END}'


# ---------------------------------------------------------------- main

def check(evidence, render_out=False):
    evidence = Path(evidence)
    problems = Problems()
    check_files(evidence, problems)
    prereg, digest = load_prereg(evidence, problems)
    if prereg is None:
        return problems, None
    index = images_index(evidence, prereg, problems)
    groups, runs = load_groups(evidence, prereg, problems)
    window, quiet_rows = check_window(evidence, runs, prereg, problems)
    classify_tries(groups, quiet_rows, problems)
    check_prereg_runs(prereg, digest, runs, index, problems)
    perf_copy_checks(evidence, problems)
    check_publish_rewrites(evidence, problems)
    used = used_tries(groups, prereg['design']['repeat']['max_repeats_per_pair'], problems)
    complete = all(len(used[key]) == groups[key]['spec']['pairs'] for key in used)
    rendered = None
    if complete:
        try:
            table, aa_pairs, pooled_ab = thresholds(used, prereg, problems)
            figures, by_side = side_figures(used['counted'])
            compare = comparison(figures, table)
            resources = resource_figures(by_side)
            cal_runs, cal_loads = calibration_figures(used, prereg)
            loads = []
            for side in ('go', 'java'):
                for _k, run in by_side[side]:
                    loads.append((run.label, host_load(run)))
        except (OSError, ValueError, KeyError, TypeError) as error:
            problems.add(f'figures cannot be computed: {error}')
            return problems, None
        results = {'prereg_sha256': digest, 'thresholds': table, 'aa_pairs': aa_pairs,
                   'aa_pooled_a_minus_b': pooled_ab, 'figures': figures,
                   'comparison': compare, 'resources': resources,
                   'host_load': [{'run_label': label, **row} for label, row in loads],
                   'calibration_runs': cal_runs,
                   'calibration_host_load': [{'run_label': label, **row} for label, row in cal_loads]}
        readme = render(evidence, prereg, digest, groups, used, table, aa_pairs, pooled_ab, figures, compare,
                        resources, loads, window, cal_runs, cal_loads)
        block = doc_block(results_block(figures, compare, resources, loads))
        rendered = (readme, results, block)
        if render_out:
            (evidence / 'README.md').write_text(readme, encoding='utf-8')
            (evidence / 'results.json').write_text(json.dumps(results, indent=1, sort_keys=True) + '\n',
                                                   encoding='utf-8')
            print(block)
        else:
            published = read_json(evidence / 'results.json')
            if not isinstance(published, dict):
                problems.add('results.json is missing')
            else:
                if published.get('thresholds') != json.loads(json.dumps(table)):
                    problems.add('results.json thresholds are not the calibration\'s (prereg formula)')
                for row, want in zip(published.get('comparison') or [], json.loads(json.dumps(compare))):
                    if row.get('threshold') != want['threshold']:
                        problems.add(f'results.json uses another threshold for {want["statistic"]} '
                                     f'{want["timing"]} {want["percentile"]}')
                        break
                if published != json.loads(json.dumps(results)):
                    problems.add('results.json differs from the recomputed results')
            readme_path = evidence / 'README.md'
            if not readme_path.is_file() or readme_path.read_text(encoding='utf-8') != readme:
                problems.add('README.md differs from the rendered text')
            doc = evidence.parents[1] / 'java-port' / 'phase4' / 'P4-4.md' if len(evidence.parents) >= 2 else None
            if doc is not None and (evidence.parents[2] / 'java').is_dir():
                text = doc.read_text(encoding='utf-8') if doc.is_file() else ''
                start, end = text.find(DOC_BEGIN), text.find(DOC_END)
                if start < 0 or end < 0 or text[start:end + len(DOC_END)] != block:
                    problems.add('docs/java-port/phase4/P4-4.md results block differs from the rendered block')
    problems.extend(instrument_check.check_local_text(evidence, problems))
    return problems, rendered


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    problems, _ = check(HERE, render_out='--render' in args)
    for item in problems:
        print(item)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
