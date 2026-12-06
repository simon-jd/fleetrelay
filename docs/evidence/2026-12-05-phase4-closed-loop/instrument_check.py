"""Evidence check for one closed-loop self-test directory.

Run as ``python3 -B check.py`` from any working directory. Every path is
taken from this file's location. The only project modules imported are the
copies of ``checker.py``, ``closedloop.py``, and (by the checker) the modules
beside this file. The resource summary below follows the package document and
does not call ``resources.summarize_resources``.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import checker
import closedloop

# Services whose readiness defines the stack's readiness: the latest of them.
READYZ_SERVICES = ('control-api', 'dispatcher', 'gateway-a', 'gateway-b')
# |recomputed - recorded| since-readiness seconds allowed: float rounding only.
SINCE_READINESS_TOLERANCE_S = 1e-6
# Fields a closed-loop run copies from its perf attempt's run.json.
PERF_RUN_CONFIG_FIELDS = ('cpuset_plan', 'overrides', 'override_sha256')
MODULE_NAMES = ('checker.py', 'closedloop.py', 'resources.py')
PASS_VERDICTS = ('passed', 'completed')
PERF_SUFFIXES = ('frozen', 'aa', 'gj', 'aaj')
# The self-test's preregistration, committed in the evidence directory before
# its first run. Its presence (or any run that records a prereg digest, or a
# Java A/A attempt) arms the prereg and Java A/A checks below.
PREREG_NAME = 'prereg.json'
# Fields perfkit compares with prereg.json when a run starts (perfkit's
# PREREG_FIELDS); the published perf run.json records each of them.
PREREG_FIELDS = ('fingerprint', 'image_ids', 'cpusets', 'limits', 'overrides', 'parameters')
# Earlier self-tests (an older code fingerprint) are published below this
# directory, kept and listed, and never counted.
SUPERSEDED = 'superseded'
# A prereg.json replaced by a later self-test moves to
# superseded/prereg/<its SHA-256>.json, so a superseded run's digest still
# names a published file.
SUPERSEDED_PREREG = 'prereg'
_DIGEST_NAME = re.compile(r'^([0-9a-f]{64})\.json$')

TAG_SERVICE = {
    'fleetrelay-lab-control-api:candidate': 'control-api',
    'fleetrelay-lab-stream-gateway:candidate': 'stream-gateway',
    'fleetrelay-lab-dispatcher:candidate': 'dispatcher',
    'fleetrelay-lab-device-sim:candidate': 'device-sim',
    'fleetrelay-lab-dispatcher:baseline': 'dispatcher',
}
APP_SERVICES = {
    'control-api': 'control-api',
    'dispatcher': 'dispatcher',
    'gateway-a': 'stream-gateway',
    'gateway-b': 'stream-gateway',
}
DEVICE_SERVICES = ('device-1', 'device-2', 'device-3', 'device-4')

_LABEL_EDGE = r'[A-Za-z0-9-]'
_ABS_TOKEN = re.compile(r'(?:^|\s)(/[^\s`\'"]+|[A-Za-z]:[\\/][^\s`\'"]*)')


def _read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        while True:
            block = handle.read(1 << 16)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def _relative(path, root):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return Path(path).name


def _compression_kind(data):
    """Archive or compression magic, or ``gzip`` for a gzip member."""
    if data.startswith(b'\x1f\x8b'):
        return 'gzip'
    if data.startswith((b'PK\x03\x04', b'PK\x05\x06', b'PK\x07\x08')):
        return 'zip'
    if data.startswith(b'\xfd7zXZ\x00'):
        return 'xz'
    if data.startswith(b'BZh'):
        return 'bzip2'
    if data.startswith(b'\x28\xb5\x2f\xfd'):
        return 'zstd'
    if data.startswith(b'7z\xbc\xaf\x27\x1c'):
        return '7z'
    if len(data) >= 262 and data[257:262] == b'ustar':
        return 'tar'
    return None


def _gzip_wraps_compression(data):
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as handle:
            inner = handle.read(512)
    except (OSError, EOFError, gzip.BadGzipFile):
        return True
    return _compression_kind(inner) is not None


def _walk_files(directory):
    """Yield ``(relative posix, path)`` for regular files. Skip symlink dirs."""
    directory = Path(directory)
    if not directory.is_dir():
        return
        yield  # pragma: no cover — keeps this a generator if the directory is missing
    for dirpath, dirnames, filenames in os_walk(directory):
        kept = []
        for name in dirnames:
            path = Path(dirpath) / name
            if path.is_symlink():
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in filenames:
            path = Path(dirpath) / name
            yield _relative(path, directory), path


def os_walk(directory):
    import os
    return os.walk(directory, followlinks=False)


def check_symlink_entries(evidence_dir):
    """A symlink, including a symlink directory, is a problem."""
    import os
    evidence = Path(evidence_dir)
    problems = []
    if not evidence.exists():
        return [f'{evidence.name}: evidence directory is missing']
    for dirpath, dirnames, filenames in os.walk(evidence, followlinks=False):
        for name in list(dirnames) + list(filenames):
            path = Path(dirpath) / name
            if path.is_symlink():
                problems.append(f'symlink: {_relative(path, evidence)}')
    return problems


def check_executable_bits(evidence_dir):
    """A regular file with an execute bit set is a problem. Symlinks are skipped."""
    problems = []
    for rel, path in _walk_files(evidence_dir):
        if path.is_symlink() or not path.is_file():
            continue
        mode = path.stat().st_mode
        if mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
            problems.append(f'executable: {rel}')
    return problems


def check_compression(evidence_dir):
    """Refuse zip, xz, bzip2, zstd, 7z, tar, and a gzip of compressed bytes."""
    problems = []
    for rel, path in _walk_files(evidence_dir):
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        kind = _compression_kind(data)
        if kind == 'gzip':
            if _gzip_wraps_compression(data):
                problems.append(f'gzip of compressed data: {rel}')
            continue
        if kind:
            problems.append(f'compressed {kind}: {rel}')
    return problems


def check_module_bytes(evidence_dir):
    """Copied modules match the repository copies when this tree sits inside one.

    The repository root is three directories above the evidence directory
    (``docs/evidence/<name>``). A tree that is not inside such a repository
    skips this comparison.
    """
    evidence = Path(evidence_dir).resolve()
    if len(evidence.parents) < 3:
        return []
    source = evidence.parents[2] / 'java' / 'perf' / 'closedloop'
    if not all((source / name).is_file() for name in MODULE_NAMES):
        return []
    problems = []
    for name in MODULE_NAMES:
        copied = evidence / name
        if not copied.is_file():
            problems.append(f'{name} is missing beside check.py')
            continue
        if copied.read_bytes() != (source / name).read_bytes():
            problems.append(f'{name} differs from the repository copy')
    return problems


def _perf_records(evidence):
    records = []
    root = Path(evidence) / 'perf'
    if not root.is_dir():
        return records
    for path in sorted(root.iterdir()):
        if not path.is_dir() or path.is_symlink():
            continue
        document = _read_json(path / 'run.json')
        if not isinstance(document, dict):
            continue
        records.append((path.name, document, path))
    return records


def _closedloop_start(perf_root, metas):
    """Earliest start of a closed-loop attempt.

    A run.json that records ``start`` gives it; otherwise the start of that
    run's published perf attempt (``<perf_root>/<run label>/run.json``) does.
    """
    starts = []
    for meta in metas:
        value = meta.get('start')
        if not isinstance(value, str) or value == '':
            label = meta.get('run_label')
            document = _read_json(Path(perf_root) / label / 'run.json') if isinstance(label, str) and label else None
            value = document.get('start') if isinstance(document, dict) else None
        if isinstance(value, str) and value:
            starts.append(value)
    return min(starts) if starts else ''


def _closedloop_records(evidence):
    records = []
    root = Path(evidence) / 'closedloop'
    if not root.is_dir():
        return records
    for path in sorted(root.iterdir()):
        if not path.is_dir() or path.is_symlink():
            continue
        runs = []
        for name in sorted(item.name for item in path.glob('*.run.json') if item.is_file()):
            document = _read_json(path / name)
            if isinstance(document, dict):
                runs.append((name, document))
        if not runs:
            continue
        kind = next((meta.get('kind') for _name, meta in runs if meta.get('kind')), '')
        start = _closedloop_start(Path(evidence) / 'perf', [meta for _name, meta in runs])
        failed = [(name, meta) for name, meta in runs if meta.get('verdict') != 'completed']
        if failed:
            _name, meta = failed[0]
            cause = meta.get('cause') if isinstance(meta.get('cause'), str) else ''
            verdict = 'failed'
        else:
            cause = ''
            verdict = 'completed'
        label = path.name
        records.append({
            'label': label,
            'kind': kind or '',
            'start': start,
            'verdict': verdict,
            'cause': cause,
            'directory': path,
            'runs': runs,
        })
    return records


def _image_sets(record):
    return {meta.get('image_set') for _name, meta in record['runs']}


def _is_aa(record):
    return record['kind'] == 'aa' or record['label'].endswith('aa') or record['label'].endswith('aaj')


def _is_java_aa(record):
    """An A/A attempt that drove the Java image set (any run records image_set java)."""
    return _is_aa(record) and 'java' in _image_sets(record)


def _is_go_aa(record):
    """An A/A attempt on the Go image set: the one the differential uses."""
    return _is_aa(record) and not _is_java_aa(record)


def _prefix_from(label):
    text = str(label)
    for suffix in PERF_SUFFIXES:
        if text.endswith(suffix):
            prefix = text[: -len(suffix)]
            if prefix.startswith('p4-2-') and prefix.endswith('-'):
                return prefix
    return None


def _plan_prefix(perf_records, closed_records):
    found = []
    for label, document, _path in perf_records:
        if document.get('kind') == 'frozen' or str(label).endswith('frozen'):
            prefix = _prefix_from(label if str(label).endswith('frozen') else document.get('label', label))
            if prefix:
                found.append(prefix)
    for record in closed_records:
        prefix = _prefix_from(record['label'])
        if prefix and record['kind'] in ('aa', 'go-vs-java'):
            found.append(prefix)
    if not found:
        return None
    unique = sorted(set(found))
    if len(unique) == 1:
        return unique[0]
    return unique


def _perf_view(label, document):
    cause = document.get('cause') if isinstance(document.get('cause'), str) else ''
    failure = document.get('failure')
    if not cause and isinstance(failure, dict):
        error = failure.get('error')
        if isinstance(error, str):
            cause = error
    return {
        'label': document.get('label') if isinstance(document.get('label'), str) else label,
        'kind': document.get('kind') or '',
        'start': document.get('start') if isinstance(document.get('start'), str) else '',
        'verdict': document.get('verdict') or '',
        'cause': cause,
        'directory_name': label,
    }


def _latest(rows):
    if not rows:
        return None
    return max(rows, key=lambda row: (row['start'], row['label']))


def _label_listed(text, label):
    pattern = rf'(?<!{_LABEL_EDGE}){re.escape(label)}(?!{_LABEL_EDGE})'
    return re.search(pattern, text) is not None


def _listing_problems(readme, attempt):
    if attempt['verdict'] in PASS_VERDICTS:
        return []
    if not _label_listed(readme, attempt['label']):
        return [f"{attempt['label']} is not listed"]
    cause = attempt['cause']
    if cause and cause not in readme:
        return [f"{attempt['label']} cause is not listed"]
    return []


def check_plan(evidence_dir):
    """Latest frozen, A/A, and Go/Java attempts passed. Earlier failures are listed."""
    evidence = Path(evidence_dir)
    perf_records = _perf_records(evidence)
    closed_records = _closedloop_records(evidence)
    prefix = _plan_prefix(perf_records, closed_records)
    problems = []
    if prefix is None:
        return ['plan prefix is missing']
    if isinstance(prefix, list):
        return ['plan prefix is not the same on frozen, A/A, and Go/Java']
    frozen_rows = []
    for label, document, _path in perf_records:
        if not str(label).startswith(prefix) and not str(document.get('label', '')).startswith(prefix):
            continue
        if document.get('kind') == 'frozen' or str(label).endswith('frozen'):
            frozen_rows.append(_perf_view(label, document))
    aa_rows = [
        row for row in closed_records
        if row['label'].startswith(prefix) and _is_go_aa(row)
    ]
    java_aa_rows = [
        row for row in closed_records
        if row['label'].startswith(prefix) and _is_java_aa(row)
    ]
    gj_rows = [
        row for row in closed_records
        if row['label'].startswith(prefix) and (row['kind'] == 'go-vs-java' or row['label'].endswith('gj'))
    ]
    latest_frozen = _latest(frozen_rows)
    latest_aa = _latest(aa_rows)
    latest_gj = _latest(gj_rows)
    if latest_frozen is None:
        problems.append(f'no published frozen attempt for prefix {prefix}')
    elif latest_frozen['verdict'] not in PASS_VERDICTS:
        problems.append(
            f"{latest_frozen['label']} did not pass: {latest_frozen['cause'] or latest_frozen['verdict']}"
        )
    if latest_aa is None:
        problems.append(f'no A/A closed-loop attempt for prefix {prefix}')
    elif latest_aa['verdict'] not in PASS_VERDICTS:
        problems.append(f"{latest_aa['label']} did not pass: {latest_aa['cause'] or latest_aa['verdict']}")
    if latest_gj is None:
        problems.append(f'no Go/Java closed-loop attempt for prefix {prefix}')
    elif latest_gj['verdict'] not in PASS_VERDICTS:
        problems.append(f"{latest_gj['label']} did not pass: {latest_gj['cause'] or latest_gj['verdict']}")
    if prereg_armed(evidence):
        latest_java_aa = _latest(java_aa_rows)
        if latest_java_aa is None:
            problems.append(f'no Java A/A closed-loop attempt for prefix {prefix}')
        elif latest_java_aa['verdict'] not in PASS_VERDICTS:
            problems.append(
                f"{latest_java_aa['label']} did not pass: {latest_java_aa['cause'] or latest_java_aa['verdict']}"
            )
    readme_path = evidence / 'README.md'
    readme = readme_path.read_text(encoding='utf-8') if readme_path.is_file() else ''
    seen = set()
    for row in frozen_rows + aa_rows + gj_rows + java_aa_rows:
        if row['label'] in seen:
            continue
        seen.add(row['label'])
        problems.extend(_listing_problems(readme, row))
    return problems


def _listing_hit(problems):
    return any('is not listed' in item or 'cause is not listed' in item for item in problems)


def check_closedloop(evidence_dir):
    """Every closed-loop attempt directory passes ``checker.check_attempt``."""
    problems = []
    for record in _closedloop_records(evidence_dir):
        for item in checker.check_attempt(record['directory']):
            problems.append(f"closedloop/{record['label']}/{item}")
    return problems


def _latest_frozen_dir(evidence):
    rows = []
    for label, document, path in _perf_records(evidence):
        if document.get('kind') == 'frozen' or str(label).endswith('frozen'):
            view = _perf_view(label, document)
            view['path'] = path
            rows.append(view)
    latest = _latest(rows)
    if latest is None:
        return None
    return latest


def _latest_aa_dir(evidence):
    """The latest Go A/A attempt. A Java A/A attempt is not the differential's noise."""
    rows = [row for row in _closedloop_records(evidence) if _is_go_aa(row)]
    return _latest(rows)


def _latest_java_aa_dir(evidence):
    rows = [row for row in _closedloop_records(evidence) if _is_java_aa(row)]
    return _latest(rows)


def check_frozen_files(evidence_dir):
    """The latest frozen attempt has ``raw/performance.json`` and ``shared-tags.json``."""
    latest = _latest_frozen_dir(evidence_dir)
    if latest is None:
        return []
    label = latest['directory_name']
    directory = latest['path']
    problems = []
    if not (directory / 'raw' / 'performance.json').is_file():
        problems.append(f'perf/{label}/raw/performance.json is missing')
    if not (directory / closedloop.SHARED_TAG_EVIDENCE_FILENAME).is_file():
        problems.append(f'perf/{label}/shared-tags.json is missing')
    return problems


def check_restored_tags(evidence_dir):
    """``check_shared_tags`` on the latest frozen attempt reports nothing."""
    latest = _latest_frozen_dir(evidence_dir)
    if latest is None:
        return []
    path = latest['path'] / closedloop.SHARED_TAG_EVIDENCE_FILENAME
    if not path.is_file():
        return []
    problems = []
    for item in checker.check_shared_tags(latest['path']):
        problems.append(f"perf/{latest['directory_name']}/{item}")
    return problems


def _images_index(evidence):
    document = _read_json(Path(evidence) / 'images.json')
    if not isinstance(document, list):
        return None
    index = {}
    for record in document:
        if not isinstance(record, dict):
            continue
        service = record.get('service')
        side = record.get('side')
        image_id = record.get('image_id')
        if isinstance(service, str) and isinstance(side, str) and isinstance(image_id, str):
            index[(service, side)] = image_id
    return index


def check_during_ids(evidence_dir):
    """Every during id equals the images.json Go id for that shared tag."""
    latest = _latest_frozen_dir(evidence_dir)
    if latest is None:
        return []
    path = latest['path'] / closedloop.SHARED_TAG_EVIDENCE_FILENAME
    if not path.is_file():
        return []
    document = _read_json(path)
    if not isinstance(document, dict) or not isinstance(document.get('during'), dict):
        return [f"perf/{latest['directory_name']}/shared-tags.json: during is not recorded"]
    index = _images_index(evidence_dir)
    if index is None:
        return ['images.json is missing']
    problems = []
    during = document['during']
    for tag in closedloop.SHARED_TAGS:
        service = TAG_SERVICE[tag]
        expected = index.get((service, 'go'))
        actual = during.get(tag)
        if actual != expected:
            problems.append(
                f"perf/{latest['directory_name']}/shared-tags.json: {tag} during {actual} "
                f"!= images.json go {expected}"
            )
    return problems


def check_differential_rule(evidence_dir):
    """The A/A differential is required. A missing performance file is not a second problem."""
    if check_frozen_files(evidence_dir):
        return []
    latest = _latest_frozen_dir(evidence_dir)
    aa = _latest_aa_dir(evidence_dir)
    if latest is None or aa is None:
        return []
    performance = latest['path'] / 'raw' / 'performance.json'
    if not performance.is_file():
        return []
    verdict = checker.differential_verdict(performance, aa['directory'])
    if verdict.get('passed'):
        return []
    problem = verdict.get('problem') or 'differential rule failed'
    return [problem]


def _run_label(meta):
    if isinstance(meta.get('run_label'), str) and meta['run_label']:
        return meta['run_label']
    perf_attempt = meta.get('perf_attempt')
    if isinstance(perf_attempt, str) and perf_attempt:
        return Path(perf_attempt).name
    return ''


def check_perf_present(evidence_dir):
    """Each closed-loop run names a perf attempt whose published copy exists."""
    evidence = Path(evidence_dir)
    problems = []
    for record in _closedloop_records(evidence):
        for name, meta in record['runs']:
            where = f"closedloop/{record['label']}/{name}"
            perf_attempt = meta.get('perf_attempt')
            if not isinstance(perf_attempt, str) or perf_attempt == '':
                problems.append(f'{where}: perf_attempt is missing')
                continue
            label = _run_label(meta)
            copy = evidence / 'perf' / label
            if not copy.is_dir():
                problems.append(f'perf/{label} is missing')
                continue
            document = _read_json(copy / 'run.json')
            if not isinstance(document, dict):
                problems.append(f'perf/{label}/run.json is missing')
                continue
            if document.get('label') != label:
                problems.append(f"perf/{label}/run.json label {document.get('label')!r} != {label}")
    return problems


def _sampler_paths(evidence, label):
    directory = Path(evidence) / 'perf' / label / 'samplers'
    return {
        'cgroup.csv.gz': directory / 'cgroup.csv.gz',
        'pgconn.csv.gz': directory / 'pgconn.csv.gz',
    }


def check_sampler_sha(evidence_dir):
    """Stored ``sampler_sha256`` equals the published sampler bytes."""
    evidence = Path(evidence_dir)
    problems = []
    for record in _closedloop_records(evidence):
        for name, meta in record['runs']:
            if meta.get('verdict') != 'completed':
                continue
            label = _run_label(meta)
            copy = evidence / 'perf' / label
            if not isinstance(meta.get('perf_attempt'), str) or not copy.is_dir():
                continue
            resources = meta.get('resources')
            stored = resources.get('sampler_sha256') if isinstance(resources, dict) else None
            if not isinstance(stored, dict):
                problems.append(f"closedloop/{record['label']}/{name}: sampler_sha256 is missing")
                continue
            for filename, path in _sampler_paths(evidence, label).items():
                if not path.is_file():
                    problems.append(f'perf/{label}/samplers/{filename} is missing')
                    continue
                digest = _sha256(path)
                if stored.get(filename) != digest:
                    problems.append(
                        f"closedloop/{record['label']}/{name}: sampler_sha256 {filename} differs"
                    )
    return problems


def _row_value(row, name):
    if isinstance(row, dict):
        return row.get(name)
    return getattr(row, name, None)


def _number(text, name):
    if isinstance(text, bool) or text is None or text == '':
        raise ValueError(f'{name} is missing')
    if isinstance(text, int):
        return text
    if isinstance(text, float):
        return text
    stripped = str(text).strip()
    if stripped.isdigit() or (stripped.startswith('-') and stripped[1:].isdigit()):
        return int(stripped)
    return float(stripped)


def _counted_window(rows):
    if not rows:
        raise ValueError('counted window has no rows')
    start = None
    end = None
    for row in rows:
        submit = _row_value(row, 'mono_submit_start')
        if submit is None:
            raise ValueError('counted row has no mono_submit_start')
        submit = float(submit)
        # A row ends when its outcome was seen (the package document's definition).
        seen = _row_value(row, 'mono_end')
        if seen is None or seen == '':
            raise ValueError('counted row has no mono_end')
        row_end = float(seen)
        if start is None or submit < start:
            start = submit
        if end is None or row_end > end:
            end = row_end
    return start, end


def _to_ns(seconds):
    return int(round(float(seconds) * 1_000_000_000))


def _read_gz_csv(path):
    with gzip.open(path, 'rt', newline='', encoding='utf-8') as handle:
        return list(csv.DictReader(handle))


def _summarize(cgroup_rows, pg_rows, counted_rows):
    """CPU, RSS, memory, and PostgreSQL connections for the counted window.

    This is the package document's definition. It does not call
    ``resources.summarize_resources`` and it does not consult ``RULES``.
    """
    if not cgroup_rows:
        raise ValueError('cgroup sampler has no rows')
    start, end = _counted_window(counted_rows)
    start_ns = _to_ns(start)
    end_ns = _to_ns(end)
    grouped = {}
    for raw in cgroup_rows:
        service = str(raw.get('service') or '')
        if service == '':
            continue
        grouped.setdefault(service, []).append({
            'ns': int(_number(raw.get('mono_ns'), 'mono_ns')),
            'usage': int(_number(raw.get('usage_usec'), 'usage_usec')),
            'rss': _number(raw.get('rss_kib'), 'rss_kib'),
            'memory': _number(raw.get('memory_current'), 'memory_current'),
        })
    if not grouped:
        raise ValueError('cgroup sampler has no service rows')
    services = {}
    for service in sorted(grouped):
        samples = grouped[service]
        before = [row for row in samples if row['ns'] <= start_ns]
        after = [row for row in samples if row['ns'] >= end_ns]
        if not before or not after:
            raise ValueError(f'{service}: window is not covered')
        baseline = before[-1]
        end_row = [row for row in samples if row['ns'] <= end_ns][-1]
        inside = [row for row in samples if start_ns <= row['ns'] <= end_ns]
        if not inside:
            raise ValueError(f'{service}: no sample inside the window')
        rss = [row['rss'] for row in inside]
        memory = [row['memory'] for row in inside]
        services[service] = {
            'cpu_seconds': (end_row['usage'] - baseline['usage']) / 1_000_000,
            'rss_kib_peak': max(rss),
            'rss_kib_mean': sum(rss) / len(rss),
            'memory_current_peak': max(memory),
        }
    buckets = {}
    order = []
    for raw in pg_rows:
        service = str(raw.get('service') or '')
        if service == '' or service == 'local':
            continue
        stamp = int(_number(raw.get('mono_ns'), 'mono_ns'))
        count = int(_number(raw.get('connections'), 'connections'))
        key = (service, stamp)
        if key not in buckets:
            order.append(key)
            buckets[key] = 0
        buckets[key] += count
    # Samples inside the window plus each service's last one at or before the
    # start and first one at or after the end (the package document's definition).
    stamps = {}
    for service, stamp in order:
        stamps.setdefault(service, []).append(stamp)
    by_service = {}
    for service, values in stamps.items():
        ordered = sorted(values)
        picked = set(stamp for stamp in ordered if start_ns <= stamp <= end_ns)
        lower = [stamp for stamp in ordered if stamp <= start_ns]
        upper = [stamp for stamp in ordered if stamp >= end_ns]
        if lower:
            picked.add(lower[-1])
        if upper:
            picked.add(upper[0])
        if picked:
            by_service[service] = [buckets[(service, stamp)] for stamp in sorted(picked)]
    pg = {}
    for service in sorted(by_service):
        values = by_service[service]
        pg[service] = {'peak': max(values), 'mean': sum(values) / len(values)}
    return {
        'window_start': start,
        'window_end': end,
        'services': services,
        'pg_connections': pg,
    }


def _resource_diffs(stored, computed, prefix=''):
    diffs = []
    if isinstance(stored, dict) and isinstance(computed, dict):
        for key in sorted(set(stored) | set(computed)):
            diffs.extend(_resource_diffs(stored.get(key), computed.get(key), f'{prefix}{key}.'))
        return diffs
    if checker._numbers_equal(stored, computed):
        return []
    return [f'{prefix[:-1]} stored {stored!r} recomputed {computed!r}']


def check_stored_resources(evidence_dir):
    """Stored ``resources`` equal a fresh summary of the published sampler files."""
    evidence = Path(evidence_dir)
    problems = []
    for record in _closedloop_records(evidence):
        for name, meta in record['runs']:
            if meta.get('verdict') != 'completed':
                continue
            label = _run_label(meta)
            copy = evidence / 'perf' / label
            if not isinstance(meta.get('perf_attempt'), str) or not copy.is_dir():
                continue
            where = f"closedloop/{record['label']}/{name}"
            stored = meta.get('resources')
            if not isinstance(stored, dict):
                problems.append(f'{where}: resources differ: resources is missing')
                continue
            csv_name = meta.get('csv')
            csv_path = record['directory'] / csv_name if isinstance(csv_name, str) else None
            paths = _sampler_paths(evidence, label)
            if csv_path is None or not csv_path.is_file() or any(not path.is_file() for path in paths.values()):
                problems.append(f'{where}: resources differ: sampler or csv is missing')
                continue
            try:
                rows = closedloop.read_csv(str(csv_path))
                computed = _summarize(_read_gz_csv(paths['cgroup.csv.gz']), _read_gz_csv(paths['pgconn.csv.gz']), rows)
            except (OSError, UnicodeError, ValueError, csv.Error, KeyError) as error:
                problems.append(f'{where}: resources differ: {error}')
                continue
            comparable = {key: stored.get(key) for key in ('window_start', 'window_end', 'services', 'pg_connections')}
            diffs = _resource_diffs(comparable, computed)
            if diffs:
                problems.append(f'{where}: resources differ: ' + '; '.join(diffs))
    return problems


def _perf_copy(evidence, meta):
    label = _run_label(meta)
    if not label:
        return label, None
    document = _read_json(Path(evidence) / 'perf' / label / 'run.json')
    return label, document if isinstance(document, dict) else None


def check_readiness_recomputed(evidence_dir):
    """Each counted row's ``since_readiness_s`` recomputed from the perf copy.

    Readiness is the latest ``ready_monotonic`` of the four application
    services in ``perf/<run label>/run.json``; ``mono_submit_start`` minus it
    must equal the row's ``since_readiness_s`` and be at least W.
    """
    evidence = Path(evidence_dir)
    problems = []
    for record in _closedloop_records(evidence):
        for name, meta in record['runs']:
            if not isinstance(meta.get('csv'), str):
                continue
            where = f"closedloop/{record['label']}/{name}"
            label, document = _perf_copy(evidence, meta)
            if document is None:
                continue  # check_perf_present names the missing copy.
            services = document.get('services')
            readies = []
            for service in READYZ_SERVICES:
                entry = services.get(service) if isinstance(services, dict) else None
                value = entry.get('ready_monotonic') if isinstance(entry, dict) else None
                if not isinstance(value, (int, float)) or isinstance(value, bool):
                    problems.append(f'perf/{label}/run.json: {service} ready_monotonic is missing')
                    readies = None
                    break
                readies.append(float(value))
            if not readies:
                continue
            readiness = max(readies)
            parameters = meta.get('parameters')
            limit = parameters.get('warmup_seconds') if isinstance(parameters, dict) else None
            if not isinstance(limit, (int, float)) or isinstance(limit, bool):
                problems.append(f'{where}: warm-up seconds are not recorded')
                continue
            csv_path = record['directory'] / meta['csv']
            try:
                rows = closedloop.read_csv(str(csv_path))
            except (OSError, UnicodeError, ValueError, csv.Error, KeyError) as error:
                problems.append(f'{where}: csv cannot be read: {error}')
                continue
            for index, row in enumerate(rows):
                key = row.row_key or str(index)
                if row.mono_submit_start is None:
                    problems.append(f"{record['label']}/{meta['csv']} row {key}: mono_submit_start is missing")
                    continue
                since = float(row.mono_submit_start) - readiness
                recorded = row.since_readiness_s
                if recorded is None or abs(float(recorded) - since) > SINCE_READINESS_TOLERANCE_S:
                    problems.append(
                        f"{record['label']}/{meta['csv']} row {key}: since_readiness_s {recorded!r} "
                        f'!= recomputed {since!r}'
                    )
                if since < limit:
                    problems.append(
                        f"{record['label']}/{meta['csv']} row {key}: counted command inside warm-up "
                        f'(recomputed {since} s, W is {limit} s)'
                    )
    return problems


def check_run_config(evidence_dir):
    """Each completed run's plan and overrides equal its perf copy's, and the copy passed cpuset-check.

    The two sides of a pair having equal limits, cpusets, plan and overrides is
    ``checker.check_recorded_limits`` (run by ``check_closedloop``).
    """
    evidence = Path(evidence_dir)
    problems = []
    for record in _closedloop_records(evidence):
        for name, meta in record['runs']:
            if meta.get('verdict') != 'completed':
                continue
            where = f"closedloop/{record['label']}/{name}"
            label, document = _perf_copy(evidence, meta)
            if document is None:
                continue  # check_perf_present names the missing copy.
            for field in PERF_RUN_CONFIG_FIELDS:
                if field not in meta:
                    problems.append(f'{where}: {field} is not recorded')
                elif field not in document:
                    problems.append(f'perf/{label}/run.json: {field} is not recorded')
                elif meta[field] != document[field]:
                    problems.append(f'{where}: {field} {meta[field]!r} != perf/{label} {document[field]!r}')
            steps = document.get('steps')
            names = [step.get('step') for step in steps if isinstance(step, dict)] if isinstance(steps, list) else []
            if 'cpuset-check' not in names:
                problems.append(f'perf/{label}/run.json: cpuset-check step is missing')
            if document.get('verdict') not in PASS_VERDICTS:
                problems.append(f"perf/{label}/run.json: verdict {document.get('verdict')!r}")
    return problems


def _instrument_perf_records(evidence):
    """Published perf attempts started by the closed-loop runner (A/A and Go/Java)."""
    return [
        (label, document) for label, document, _path in _perf_records(evidence)
        if document.get('kind') in ('aa', 'go-vs-java')
    ]


def prereg_armed(evidence_dir):
    """True when the evidence carries a preregistration.

    ``prereg.json`` is present, a closed-loop run records a prereg digest, a
    runner perf attempt records ``prereg_sha256``, or an A/A attempt drove
    the Java image set. Then every runner run must carry the digest.
    """
    evidence = Path(evidence_dir)
    if (evidence / PREREG_NAME).exists():
        return True
    for record in _closedloop_records(evidence):
        if _is_java_aa(record):
            return True
        for _name, meta in record['runs']:
            if any(field in meta for field in closedloop.PREREG_RUN_FIELDS):
                return True
    return any('prereg_sha256' in document for _label, document in _instrument_perf_records(evidence))


def _without_attempt_keys(parameters):
    if not isinstance(parameters, dict):
        return None
    return {key: value for key, value in parameters.items() if key not in closedloop.ATTEMPT_PARAMETER_KEYS}


def check_prereg_records(evidence_dir):
    """Every runner run read the committed prereg.json when it started.

    ``prereg.json`` is a JSON object. Each runner perf attempt (A/A or
    Go/Java, failed ones included) records ``prereg_sha256`` equal to the
    SHA-256 of ``prereg.json`` and the six fields perfkit compared with it.
    Each closed-loop run records ``prereg_planned_sha256`` equal to that
    digest; a failed run that records ``prereg_sha256`` records that digest;
    a completed run also records ``prereg_sha256`` equal to it and to
    its perf copy's, and its perf copy's ``parameters`` are the closed-loop
    parameters without label, pairs and first.
    """
    evidence = Path(evidence_dir)
    path = evidence / PREREG_NAME
    if not path.is_file() or path.is_symlink():
        return [f'{PREREG_NAME} is missing']
    document = _read_json(path)
    if not isinstance(document, dict):
        return [f'{PREREG_NAME} is not a JSON object']
    digest = _sha256(path)
    problems = []
    for field in PREREG_FIELDS:
        if field not in document:
            problems.append(f'{PREREG_NAME}: {field} is missing')
    for label, perf in _instrument_perf_records(evidence):
        where = f'perf/{label}/run.json'
        recorded = perf.get('prereg_sha256')
        if recorded != digest:
            problems.append(f'{where}: prereg_sha256 {recorded!r} != {PREREG_NAME} {digest}')
            continue
        if perf.get('verdict') not in PASS_VERDICTS:
            continue
        for field in PREREG_FIELDS:
            if field not in perf:
                problems.append(f'{where}: {field} is not recorded')
            elif field in document and perf[field] != document[field]:
                problems.append(f'{where}: {field} differs from {PREREG_NAME}')
    for record in _closedloop_records(evidence):
        for name, meta in record['runs']:
            where = f"closedloop/{record['label']}/{name}"
            planned = meta.get('prereg_planned_sha256')
            if planned != digest:
                problems.append(f'{where}: prereg_planned_sha256 {planned!r} != {PREREG_NAME} {digest}')
            if meta.get('verdict') != 'completed':
                if 'prereg_sha256' in meta and meta.get('prereg_sha256') != digest:
                    problems.append(f"{where}: prereg_sha256 {meta.get('prereg_sha256')!r} != {PREREG_NAME} {digest}")
                continue
            if meta.get('prereg_sha256') != digest:
                problems.append(f"{where}: prereg_sha256 {meta.get('prereg_sha256')!r} != {PREREG_NAME} {digest}")
            label, perf = _perf_copy(evidence, meta)
            if perf is None:
                continue  # check_perf_present names the missing copy.
            if perf.get('prereg_sha256') != meta.get('prereg_sha256'):
                problems.append(f'{where}: prereg_sha256 differs from perf/{label}')
            expected = _without_attempt_keys(meta.get('parameters'))
            if perf.get('parameters') != expected:
                problems.append(f'{where}: perf/{label} parameters are not the run parameters without label, pairs, first')
    return problems


def check_aa_image_sets(evidence_dir):
    """Each A/A attempt drives one image set on both halves, with Go devices.

    Every run of a Java A/A attempt records image_set java and its perf copy
    side java and device_side go; every run of a Go A/A attempt records
    image_set go and its perf copy side go. Image ids per side are
    ``check_image_ids``.
    """
    evidence = Path(evidence_dir)
    problems = []
    for record in _closedloop_records(evidence):
        if not _is_aa(record):
            continue
        wanted = 'java' if _is_java_aa(record) else 'go'
        for name, meta in record['runs']:
            where = f"closedloop/{record['label']}/{name}"
            if meta.get('image_set') != wanted:
                problems.append(f"{where}: image_set {meta.get('image_set')!r} != {wanted}")
            if meta.get('verdict') != 'completed':
                continue
            label, perf = _perf_copy(evidence, meta)
            if perf is None:
                continue  # check_perf_present names the missing copy.
            if perf.get('side') != wanted:
                problems.append(f"perf/{label}/run.json: side {perf.get('side')!r} != {wanted}")
            if perf.get('device_side') != 'go':
                problems.append(f"perf/{label}/run.json: device_side {perf.get('device_side')!r} != go")
    return problems


def _fingerprints(evidence):
    found = []
    for label, document, _path in _perf_records(evidence):
        if isinstance(document.get('fingerprint'), str):
            found.append((f'perf/{label}', document['fingerprint']))
    for record in _closedloop_records(evidence):
        for name, meta in record['runs']:
            if isinstance(meta.get('fingerprint'), str):
                found.append((f"closedloop/{record['label']}/{name}", meta['fingerprint']))
    return found


def check_fingerprints(evidence_dir):
    """One code fingerprint across every record that has one."""
    found = _fingerprints(evidence_dir)
    if not found:
        return ['no code fingerprint is recorded']
    values = sorted({value for _where, value in found})
    if len(values) == 1:
        return []
    shown = ', '.join(values)
    return [f'fingerprints differ: {shown}']


def _app_side(document):
    """Image set of a perf attempt's application services.

    An A/A attempt drives the image set perfkit recorded as its ``side`` (go
    or java); the frozen attempt and a run whose side is A or B are Go.
    """
    kind = document.get('kind')
    side = document.get('side')
    if kind == 'frozen' or side in ('A', 'B'):
        return 'go'
    if side in ('go', 'java'):
        return side
    return 'go'


def _service_image(entry):
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return entry.get('image_id')
    return None


def _walk_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _walk_strings(key)
            yield from _walk_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_strings(item)


def _string_is_absolute(text):
    if text.startswith('/') or text.startswith('\\'):
        return True
    if len(text) >= 3 and text[0].isalpha() and text[1] == ':' and text[2] in '\\/':
        return True
    return False


def check_published_images(evidence_dir):
    """The latest frozen attempt's images.json matches the recorded SHA-256.

    ``run.json`` ``images_sha256``, ``shared-tags.json`` ``images_sha256``, and
    the SHA-256 of ``images.json`` are the same value. ``perf/<label>/images.json``
    is byte-for-byte ``images.json``. A missing value is a problem. An absolute
    path in ``images.json`` is a problem. A missing ``shared-tags.json`` file is
    left to ``check_frozen_files``.
    """
    latest = _latest_frozen_dir(evidence_dir)
    if latest is None:
        return []
    label = latest['directory_name']
    evidence = Path(evidence_dir)
    problems = []
    images = evidence / 'images.json'
    published_sha = None
    if not images.is_file():
        problems.append('images.json is missing')
    else:
        published_sha = _sha256(images)
        document = _read_json(images)
        if any(_string_is_absolute(text) for text in _walk_strings(document)):
            problems.append('images.json contains an absolute path')
    run = _read_json(latest['path'] / 'run.json')
    run_sha = run.get('images_sha256') if isinstance(run, dict) else None
    if not isinstance(run_sha, str) or run_sha == '':
        problems.append(f'perf/{label}/run.json images_sha256 is missing')
    elif published_sha is not None and run_sha != published_sha:
        problems.append(
            f'perf/{label}/run.json images_sha256 {run_sha} != images.json {published_sha}'
        )
    tags_path = latest['path'] / closedloop.SHARED_TAG_EVIDENCE_FILENAME
    if tags_path.is_file():
        tags = _read_json(tags_path)
        tags_sha = tags.get('images_sha256') if isinstance(tags, dict) else None
        if not isinstance(tags_sha, str) or tags_sha == '':
            problems.append(f'perf/{label}/shared-tags.json images_sha256 is missing')
        elif published_sha is not None and tags_sha != published_sha:
            problems.append(
                f'perf/{label}/shared-tags.json images_sha256 {tags_sha} != images.json {published_sha}'
            )
    copy = latest['path'] / 'images.json'
    if not copy.is_file():
        problems.append(f'perf/{label}/images.json is missing')
    elif images.is_file() and copy.read_bytes() != images.read_bytes():
        problems.append(f'perf/{label}/images.json differs from images.json')
    return problems


def check_image_ids(evidence_dir):
    """Service image ids match images.json for the attempt's side. Devices stay on Go."""
    index = _images_index(evidence_dir)
    if index is None:
        return ['images.json is missing']
    problems = []
    for label, document, _path in _perf_records(evidence_dir):
        services = document.get('services')
        if not isinstance(services, dict):
            problems.append(f'perf/{label}: services are not recorded')
            continue
        app_side = _app_side(document)
        expected = {}
        for name, image_service in APP_SERVICES.items():
            expected[name] = index.get((image_service, app_side))
        for name in DEVICE_SERVICES:
            expected[name] = index.get(('device-sim', 'go'))
        for name in sorted(set(expected) | set(services)):
            actual = _service_image(services.get(name))
            want = expected.get(name)
            if name not in expected:
                continue
            if actual != want:
                side_name = 'go' if name in DEVICE_SERVICES else app_side
                problems.append(f'perf/{label}: {name} image id {actual} != images.json {side_name} {want}')
    return problems


def _num(value):
    if value is None:
        return 'none'
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (int, float)):
        return json.dumps(value)
    return str(value)


def _attempts_for_readme(evidence):
    rows = []
    for label, document, _path in _perf_records(evidence):
        view = _perf_view(label, document)
        rows.append(view)
    for record in _closedloop_records(evidence):
        rows.append({
            'label': record['label'],
            'kind': record['kind'],
            'start': record['start'],
            'verdict': record['verdict'],
            'cause': record['cause'],
        })
    rows.sort(key=lambda row: (row['start'], row['label'], row['kind']))
    return rows


def _prefix_for_readme(evidence):
    prefix = _plan_prefix(_perf_records(evidence), _closedloop_records(evidence))
    if isinstance(prefix, str):
        return prefix
    return ''


def _side_statistics(record, side):
    for _name, meta in record['runs']:
        if meta.get('side') != side or meta.get('verdict') != 'completed':
            continue
        csv_name = meta.get('csv')
        if not isinstance(csv_name, str):
            return None
        path = record['directory'] / csv_name
        if not path.is_file():
            return None
        try:
            rows = closedloop.read_csv(str(path))
        except (OSError, UnicodeError, ValueError, KeyError):
            return None
        _counts, timings = checker._statistics(rows)
        failures = sum(1 for row in rows if row.failure_kind)
        timeouts = sum(1 for row in rows if row.failure_kind == closedloop.FAILURE_TIMEOUT)
        return timings, failures, timeouts
    return None


def _format_timing(timings, name):
    block = timings.get(name) or {}
    return (
        f"p50 {_num(block.get('p50'))} p95 {_num(block.get('p95'))} p99 {_num(block.get('p99'))}"
    )


def _resource_lines(evidence, record):
    lines = []
    for name, meta in record['runs']:
        label = _run_label(meta)
        if meta.get('verdict') != 'completed' or not label:
            continue
        copy = Path(evidence) / 'perf' / label
        csv_name = meta.get('csv')
        paths = _sampler_paths(evidence, label)
        if not isinstance(csv_name, str) or not copy.is_dir() or any(not path.is_file() for path in paths.values()):
            lines.append(f'run {label}: resources not recomputed')
            continue
        try:
            rows = closedloop.read_csv(str(record['directory'] / csv_name))
            summary = _summarize(
                _read_gz_csv(paths['cgroup.csv.gz']),
                _read_gz_csv(paths['pgconn.csv.gz']),
                rows,
            )
        except (OSError, UnicodeError, ValueError, csv.Error, KeyError):
            lines.append(f'run {label}: resources not recomputed')
            continue
        lines.append(f'run {label}')
        for service, block in summary['services'].items():
            lines.append(
                f"service {service} cpu_seconds {_num(block['cpu_seconds'])} "
                f"rss_kib_peak {_num(block['rss_kib_peak'])} rss_kib_mean {_num(block['rss_kib_mean'])}"
            )
        for service, block in summary['pg_connections'].items():
            lines.append(
                f"pg {service} peak {_num(block['peak'])} mean {_num(block['mean'])}"
            )
    return lines


def render_readme(evidence_dir):
    """README text from the published files. Numbers are recomputed."""
    evidence = Path(evidence_dir)
    prefix = _prefix_for_readme(evidence)
    armed = prereg_armed(evidence)
    if armed:
        prereg_path = evidence / PREREG_NAME
        digest = _sha256(prereg_path) if prereg_path.is_file() else 'none'
        header = [
            'Plan: frozen, then A/A, then Go/Java, then Java A/A.',
            f'Every instrument run read {PREREG_NAME} (SHA-256 {digest}) when it started.',
            '',
            'These are instrument checks from a non-exclusive window. The differential uses the Go A/A noise; '
            'the Java A/A noise is descriptive. They are not results and not decision thresholds.',
        ]
    else:
        header = [
            'Plan: frozen, then A/A, then Go/Java.',
            '',
            'These are instrument checks from a non-exclusive window. The noise is Go only. They are not results.',
        ]
    lines = [
        '# Closed-loop instrument self-test',
        '',
        f'Prefix: {prefix}',
        *header,
        '',
        '## Attempts',
        '',
        '| label | kind | start | verdict | cause |',
        '| --- | --- | --- | --- | --- |',
    ]
    for row in _attempts_for_readme(evidence):
        cause = row['cause'] or '-'
        lines.append(
            f"| {row['label']} | {row['kind']} | {row['start']} | {row['verdict']} | {cause} |"
        )
    lines.extend(['', '## A/A noise', ''])
    aa = _latest_aa_dir(evidence)
    if aa is None:
        lines.append('per-pair differences: none')
        lines.append('range: none')
        lines.append('maximum absolute difference: none')
    else:
        noise = checker.aa_noise(aa['directory'])
        differences = noise.get('per_pair_differences') or []
        shown = ', '.join(_num(value) for value in differences) if differences else 'none'
        lines.append(f'per-pair differences: {shown}')
        lines.append(f"range: {_num(noise.get('noise_floor_range'))}")
        lines.append(f"maximum absolute difference: {_num(noise.get('max_abs_per_pair_difference'))}")
    if armed:
        lines.extend(['', '## Java A/A noise', ''])
        java_aa = _latest_java_aa_dir(evidence)
        if java_aa is None:
            lines.append('per-pair differences: none')
            lines.append('maximum absolute difference: none')
        else:
            noise = checker.aa_noise(java_aa['directory'])
            differences = noise.get('per_pair_differences') or []
            shown = ', '.join(_num(value) for value in differences) if differences else 'none'
            lines.append(f"attempt: {java_aa['label']}")
            lines.append(f'per-pair differences: {shown}')
            lines.append(f"range: {_num(noise.get('noise_floor_range'))}")
            lines.append(f"maximum absolute difference: {_num(noise.get('max_abs_per_pair_difference'))}")
    lines.extend(['', '## Differential', ''])
    frozen = _latest_frozen_dir(evidence)
    performance = None if frozen is None else frozen['path'] / 'raw' / 'performance.json'
    if frozen is None or aa is None or performance is None or not performance.is_file():
        lines.append('median_frozen: none')
        lines.append('median_instrument: none')
        lines.append('absolute gap: none')
        lines.append('verdict: fail')
    else:
        verdict = checker.differential_verdict(performance, aa['directory'])
        lines.append(f"median_frozen: {_num(verdict.get('median_frozen'))}")
        lines.append(f"median_instrument: {_num(verdict.get('median_instrument'))}")
        lines.append(f"absolute gap: {_num(verdict.get('abs_median_difference'))}")
        lines.append('verdict: pass' if verdict.get('passed') else 'verdict: fail')
    lines.extend(['', '## Go/Java', ''])
    gj_rows = [row for row in _closedloop_records(evidence) if row['kind'] == 'go-vs-java' or row['label'].endswith('gj')]
    gj = _latest(gj_rows)
    if gj is None:
        lines.append('pair: none')
    else:
        for side in ('go', 'java'):
            stats = _side_statistics(gj, side)
            if stats is None:
                lines.append(f'side {side}: none')
                continue
            timings, failures, timeouts = stats
            lines.append(
                f"side {side} client_submit_to_succeeded_s {_format_timing(timings, 'client_submit_to_succeeded_s')}"
            )
            lines.append(
                f"side {side} created_to_succeeded_us {_format_timing(timings, 'created_to_succeeded_us')}"
            )
            lines.append(f'side {side} failures {_num(failures)} timeouts {_num(timeouts)}')
    lines.extend(['', '## Resources', ''])
    resource_lines = []
    for record in _closedloop_records(evidence):
        resource_lines.extend(_resource_lines(evidence, record))
    if not resource_lines:
        lines.append('runs: none')
    else:
        lines.extend(resource_lines)
    superseded = _superseded_rows(evidence)
    if superseded:
        lines.extend([
            '',
            '## Superseded',
            '',
            'Earlier self-tests on an older code fingerprint. Kept and listed; not counted above.',
            '',
            '| copy | kind | start | verdict | cause |',
            '| --- | --- | --- | --- | --- |',
        ])
        for where, row in superseded:
            cause = row['cause'] or '-'
            lines.append(f"| {where} | {row['kind']} | {row['start']} | {row['verdict']} | {cause} |")
        kept = _superseded_prereg_digests(evidence)
        if kept:
            lines.extend(['', 'Preregistrations read by superseded runs:', ''])
            for digest in sorted(kept):
                lines.append(f'- {SUPERSEDED}/{SUPERSEDED_PREREG}/{digest}.json')
    lines.append('')
    return '\n'.join(lines)


def check_readme(evidence_dir):
    """``README.md`` is byte-for-byte what ``render_readme`` produces."""
    path = Path(evidence_dir) / 'README.md'
    if not path.is_file():
        return ['README.md is missing']
    actual = path.read_text(encoding='utf-8')
    expected = render_readme(evidence_dir)
    if actual != expected:
        return ['README.md is not the rendered text']
    return []


def _text_has_forbidden(text):
    if '/home/' in text:
        return True
    return _ABS_TOKEN.search(text) is not None


def check_local_text(evidence_dir, problems):
    """Problem text and README lines carry no absolute path, host, or account marker.

    This function does not read the host name or the account name. Publish
    refuses those strings in copied files. Here a line is a problem when it
    contains ``/home/`` or an absolute path.
    """
    found = []
    for item in problems:
        if _text_has_forbidden(item):
            found.append('problem text contains an absolute path')
            break
    path = Path(evidence_dir) / 'README.md'
    if path.is_file():
        for line in path.read_text(encoding='utf-8').splitlines():
            if _text_has_forbidden(line):
                found.append('README.md contains an absolute path')
                break
    return found


def _superseded_entries(evidence):
    """``[(part, label, path)]`` for each attempt directory below ``superseded/``."""
    rows = []
    root = Path(evidence) / SUPERSEDED
    for part in ('perf', 'closedloop'):
        base = root / part
        if not base.is_dir():
            continue
        for path in sorted(base.iterdir()):
            if path.is_dir() and not path.is_symlink():
                rows.append((part, path.name, path))
    return rows


def _superseded_rows(evidence):
    """README rows for the superseded attempts, in path order."""
    rows = []
    for part, label, path in _superseded_entries(evidence):
        if part == 'perf':
            document = _read_json(path / 'run.json')
            view = _perf_view(label, document if isinstance(document, dict) else {})
        else:
            metas = [_read_json(item) for item in sorted(path.glob('*.run.json'))]
            metas = [meta for meta in metas if isinstance(meta, dict)]
            failed = [meta for meta in metas if meta.get('verdict') != 'completed']
            kind = next((meta.get('kind') for meta in metas if meta.get('kind')), '')
            cause = failed[0].get('cause') if failed and isinstance(failed[0].get('cause'), str) else ''
            view = {
                'label': label,
                'kind': kind or '',
                'start': _closedloop_start(Path(evidence) / SUPERSEDED / 'perf', metas),
                'verdict': 'failed' if failed or not metas else 'completed',
                'cause': cause,
            }
        rows.append((f'{part}/{label}', view))
    return rows


def check_superseded(evidence_dir, prefix):
    """``superseded/`` holds only earlier self-tests.

    No superseded label carries the counted prefix (a counted attempt cannot be
    moved out of the figures), each superseded perf copy has ``run.json`` and
    each superseded closed-loop copy has at least one ``*.run.json``. Only
    ``perf/``, ``closedloop/`` and ``prereg/`` are allowed below
    ``superseded/``; ``prereg/`` holds only regular files named
    ``<SHA-256>.json`` whose bytes have that SHA-256 and are a JSON object.
    """
    evidence = Path(evidence_dir)
    root = evidence / SUPERSEDED
    if not root.exists():
        return []
    problems = []
    for child in sorted(root.iterdir()):
        if child.name not in ('perf', 'closedloop', SUPERSEDED_PREREG):
            # Message kept from P4-2 (its tests name it); prereg/ is also allowed.
            problems.append(f'{SUPERSEDED}/{child.name} is not perf or closedloop')
    prereg_dir = root / SUPERSEDED_PREREG
    if prereg_dir.is_dir() and not prereg_dir.is_symlink():
        for path in sorted(prereg_dir.iterdir()):
            where = f'{SUPERSEDED}/{SUPERSEDED_PREREG}/{path.name}'
            match = _DIGEST_NAME.match(path.name)
            if path.is_symlink() or not path.is_file():
                problems.append(f'{where} is not a regular file')
            elif match is None:
                problems.append(f'{where} is not named <SHA-256>.json')
            elif _sha256(path) != match.group(1):
                problems.append(f'{where}: SHA-256 {_sha256(path)} differs from its name')
            elif not isinstance(_read_json(path), dict):
                problems.append(f'{where} is not a JSON object')
    elif prereg_dir.exists() or prereg_dir.is_symlink():
        problems.append(f'{SUPERSEDED}/{SUPERSEDED_PREREG} is not a directory')
    for part, label, path in _superseded_entries(evidence):
        where = f'{SUPERSEDED}/{part}/{label}'
        if isinstance(prefix, str) and label.startswith(prefix):
            problems.append(f'{where} has the counted prefix {prefix}')
        if part == 'perf' and not (path / 'run.json').is_file():
            problems.append(f'{where}/run.json is missing')
        if part == 'closedloop' and not any(item.is_file() for item in path.glob('*.run.json')):
            problems.append(f'{where} has no run.json')
    return problems


def _superseded_prereg_digests(evidence):
    """``{digest: path}`` for the files below ``superseded/prereg/`` named by their SHA-256."""
    found = {}
    base = Path(evidence) / SUPERSEDED / SUPERSEDED_PREREG
    if not base.is_dir() or base.is_symlink():
        return found
    for path in sorted(base.iterdir()):
        match = _DIGEST_NAME.match(path.name)
        if match and path.is_file() and not path.is_symlink() and _sha256(path) == match.group(1):
            found[match.group(1)] = path
    return found


def check_superseded_prereg(evidence_dir):
    """Each superseded run's prereg digest names a published prereg.json.

    A superseded closed-loop run's ``prereg_planned_sha256``, a completed one's
    ``prereg_sha256`` and a passed superseded runner perf attempt's
    ``prereg_sha256`` are each the name of a file below ``superseded/prereg/``
    or the SHA-256 of the current ``prereg.json``. Each file below
    ``superseded/prereg/`` is named by at least one superseded run.
    """
    evidence = Path(evidence_dir)
    kept = _superseded_prereg_digests(evidence)
    known = set(kept)
    current = evidence / PREREG_NAME
    if current.is_file() and not current.is_symlink():
        known.add(_sha256(current))
    problems = []
    named = set()
    for part, label, path in _superseded_entries(evidence):
        where = f'{SUPERSEDED}/{part}/{label}'
        if part == 'perf':
            document = _read_json(path / 'run.json')
            if not isinstance(document, dict) or document.get('kind') not in ('aa', 'go-vs-java'):
                continue
            recorded = document.get('prereg_sha256')
            if recorded is None:
                continue
            named.add(recorded)
            if document.get('verdict') in PASS_VERDICTS and recorded not in known:
                problems.append(f'{where}/run.json: prereg_sha256 {recorded!r} names no published prereg')
            continue
        for item in sorted(path.glob('*.run.json')):
            meta = _read_json(item)
            if not isinstance(meta, dict):
                continue
            fields = ['prereg_planned_sha256']
            if meta.get('verdict') == 'completed':
                fields.append('prereg_sha256')
            for field in fields:
                recorded = meta.get(field)
                if recorded is None:
                    continue
                named.add(recorded)
                if recorded not in known:
                    problems.append(f'{where}/{item.name}: {field} {recorded!r} names no published prereg')
    for digest in sorted(set(kept) - named):
        problems.append(f'{SUPERSEDED}/{SUPERSEDED_PREREG}/{digest}.json is named by no superseded run')
    return problems


def check(evidence_dir):
    """Return every problem in ``evidence_dir``. An empty list is a pass."""
    evidence = Path(evidence_dir)
    problems = []
    problems.extend(check_symlink_entries(evidence))
    problems.extend(check_executable_bits(evidence))
    problems.extend(check_compression(evidence))
    problems.extend(check_module_bytes(evidence))
    plan = check_plan(evidence)
    problems.extend(plan)
    if not plan:
        problems.extend(check_closedloop(evidence))
        problems.extend(check_frozen_files(evidence))
        problems.extend(check_restored_tags(evidence))
        problems.extend(check_during_ids(evidence))
        problems.extend(check_differential_rule(evidence))
        problems.extend(check_perf_present(evidence))
        problems.extend(check_sampler_sha(evidence))
        problems.extend(check_stored_resources(evidence))
        problems.extend(check_readiness_recomputed(evidence))
        problems.extend(check_run_config(evidence))
        problems.extend(check_fingerprints(evidence))
        problems.extend(check_image_ids(evidence))
        problems.extend(check_published_images(evidence))
        if prereg_armed(evidence):
            problems.extend(check_prereg_records(evidence))
            problems.extend(check_aa_image_sets(evidence))
        prefix = _plan_prefix(_perf_records(evidence), _closedloop_records(evidence))
        problems.extend(check_superseded(evidence, prefix))
        problems.extend(check_superseded_prereg(evidence))
    text = check_local_text(evidence, problems)
    if text:
        problems.extend(text)
    elif not _listing_hit(plan):
        problems.extend(check_readme(evidence))
    return problems


def main(argv=None):
    """Print each problem. Exit 1 when any problem is present."""
    del argv
    evidence = Path(__file__).resolve().parent
    problems = check(evidence)
    for item in problems:
        print(item)
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
