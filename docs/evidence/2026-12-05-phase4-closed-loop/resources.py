"""Resource summary for one closed-loop run.

The counted window runs from the earliest ``mono_submit_start`` of the counted
rows to the latest ``mono_end``, the time each row's outcome was seen: the
poll that saw SUCCEEDED (equal to ``mono_succeeded``) or another terminal
status, the end of the poll loop for a timeout (``mono_submit_response`` plus
the 60 s limit, or later), and the submit's return or exception for a failed
submit. The window therefore never extends past the workload's last command,
which the samplers cover.

Sampler rows use ``mono_ns``, nanoseconds of the host monotonic clock
(``time.monotonic_ns``). The runner's command times are seconds of that same
clock (``time.monotonic``). CPU seconds are the ``usage_usec`` delta of the
last sample at or before each edge, divided by 1e6. RSS and ``memory_current``
are taken from samples inside the window, inclusive. PostgreSQL client
connection counts are the pgconn samples inside the window. The sampler's own
``local`` session is not a client service.
"""

from __future__ import annotations

import csv
import gzip
import hashlib
from collections.abc import Mapping, Sequence
from pathlib import Path

import closedloop

# Columns this summary reads. The sampler files have more columns.
CGROUP_FIELDS = ('mono_ns', 'service', 'usage_usec', 'memory_current', 'rss_kib')
PG_FIELDS = ('mono_ns', 'service', 'connections')


class ResourceError(ValueError):
    """The sampler rows do not support the summary."""


class SamplerFileError(ResourceError):
    """A sampler file is missing or cannot be read."""


def _field(row, name):
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _number(text, name):
    if isinstance(text, bool) or text is None or text == '':
        raise ResourceError(f'{name} is missing')
    try:
        if isinstance(text, int):
            return text
        if isinstance(text, float):
            return text
        stripped = str(text).strip()
        if stripped.isdigit() or (stripped.startswith('-') and stripped[1:].isdigit()):
            return int(stripped)
        return float(stripped)
    except ValueError as error:
        raise ResourceError(f'{name} is not numeric: {text!r}') from error


def counted_window(rows: Sequence, *, timeout_seconds: float | None = None) -> tuple[float, float]:
    """Return ``(start, end)`` in monotonic seconds.

    Start is the earliest ``mono_submit_start``. End is the latest
    ``mono_end``. A row without ``mono_end`` is an error.
    """
    if timeout_seconds is None:
        timeout_seconds = closedloop.COMMAND_TIMEOUT_SECONDS
    if not rows:
        raise ResourceError('counted window has no rows')
    start = None
    end = None
    for row in rows:
        submit = _field(row, 'mono_submit_start')
        if submit is None:
            raise ResourceError('counted row has no mono_submit_start')
        submit = float(submit)
        failure = _field(row, 'failure_kind')
        succeeded = _field(row, 'mono_succeeded')
        if closedloop.RULES['row_end_observed']:
            seen = _field(row, 'mono_end')
            if seen is None:
                raise ResourceError('counted row has no mono_end')
            row_end = float(seen)
        elif closedloop.RULES['resource_window'] and (failure or succeeded is None):
            # Removed rule: a failed row ends 60 s after its submit start.
            row_end = submit + float(timeout_seconds)
        elif succeeded is None:
            # Removed rules: a failed row ends at its submit start.
            row_end = submit
        else:
            row_end = float(succeeded)
        if start is None or submit < start:
            start = submit
        if end is None or row_end > end:
            end = row_end
    return start, end


def _to_ns(seconds: float) -> int:
    return int(round(float(seconds) * 1_000_000_000))


def _group_cgroup(rows: Sequence[Mapping]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for raw in rows:
        service = str(raw.get('service') or '')
        if service == '':
            continue
        grouped.setdefault(service, []).append({
            'ns': int(_number(raw.get('mono_ns'), 'mono_ns')),
            'usage': int(_number(raw.get('usage_usec'), 'usage_usec')),
            'rss': _number(raw.get('rss_kib'), 'rss_kib'),
            'memory': _number(raw.get('memory_current'), 'memory_current'),
        })
    return grouped


def _service_summary(samples: list[dict], start_ns: int, end_ns: int, service: str) -> dict:
    before = [row for row in samples if row['ns'] <= start_ns]
    after = [row for row in samples if row['ns'] >= end_ns]
    if not before or not after:
        if closedloop.RULES['resource_coverage']:
            raise ResourceError(f'{service}: window is not covered')
        return {
            'cpu_seconds': 0.0,
            'rss_kib_peak': None,
            'rss_kib_mean': None,
            'memory_current_peak': None,
        }
    if closedloop.RULES['resource_window']:
        baseline = before[-1]
        end_row = [row for row in samples if row['ns'] <= end_ns][-1]
    else:
        # Removed rule: the counter delta uses the first and last file rows.
        baseline = samples[0]
        end_row = samples[-1]
    cpu_seconds = (end_row['usage'] - baseline['usage']) / 1_000_000
    inside = [row for row in samples if start_ns <= row['ns'] <= end_ns]
    if not inside:
        if closedloop.RULES['resource_coverage']:
            raise ResourceError(f'{service}: no sample inside the window')
        return {
            'cpu_seconds': cpu_seconds,
            'rss_kib_peak': None,
            'rss_kib_mean': None,
            'memory_current_peak': None,
        }
    rss = [row['rss'] for row in inside]
    memory = [row['memory'] for row in inside]
    return {
        'cpu_seconds': cpu_seconds,
        'rss_kib_peak': max(rss),
        'rss_kib_mean': sum(rss) / len(rss),
        'memory_current_peak': max(memory),
    }


def _pg_connections(rows: Sequence[Mapping], start_ns: int, end_ns: int) -> dict[str, dict]:
    """Peak and mean connection count per client service around the window.

    The samples taken are those inside the window plus, for each service, its
    last sample at or before the window start and its first sample at or after
    the window end. The pgconn sampler runs every 5 s and a counted window is a
    few seconds long, so samples strictly inside it are often absent; the two
    bracketing samples make every run report the pool sizes (F10). Rows for one
    service at one ``mono_ns`` are summed. ``local`` is the sampler's own
    session and is not a client service.
    """
    buckets: dict[tuple[str, int], int] = {}
    order: list[tuple[str, int]] = []
    for raw in rows:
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
    stamps: dict[str, list[int]] = {}
    for service, stamp in order:
        stamps.setdefault(service, []).append(stamp)
    by_service: dict[str, list[int]] = {}
    for service in stamps:
        ordered = sorted(stamps[service])
        chosen = [stamp for stamp in ordered if start_ns <= stamp <= end_ns]
        if closedloop.RULES['pg_bracket']:
            before = [stamp for stamp in ordered if stamp <= start_ns]
            after = [stamp for stamp in ordered if stamp >= end_ns]
            if before and before[-1] not in chosen:
                chosen.insert(0, before[-1])
            if after and after[0] not in chosen:
                chosen.append(after[0])
        if chosen:
            by_service[service] = [buckets[(service, stamp)] for stamp in chosen]
    summary = {}
    for service in sorted(by_service):
        values = by_service[service]
        summary[service] = {'peak': max(values), 'mean': sum(values) / len(values)}
    return summary


def summarize_resources(
    cgroup_rows: Sequence[Mapping],
    pg_rows: Sequence[Mapping],
    counted_rows: Sequence,
    *,
    timeout_seconds: float | None = None,
) -> dict:
    """Per-service CPU, RSS, and memory, plus per-client PostgreSQL connections.

    ``cgroup_rows`` and ``pg_rows`` are mappings keyed by the sampler header
    names. The result has ``window_start``, ``window_end``, ``services``, and
    ``pg_connections``. The caller adds the sampler file hashes.
    """
    if not cgroup_rows:
        raise ResourceError('cgroup sampler has no rows')
    start, end = counted_window(counted_rows, timeout_seconds=timeout_seconds)
    start_ns = _to_ns(start)
    end_ns = _to_ns(end)
    services = {}
    for service, samples in _group_cgroup(cgroup_rows).items():
        services[service] = _service_summary(samples, start_ns, end_ns, service)
    if not services:
        raise ResourceError('cgroup sampler has no service rows')
    return {
        'window_start': start,
        'window_end': end,
        'services': {name: services[name] for name in sorted(services)},
        'pg_connections': _pg_connections(pg_rows, start_ns, end_ns),
    }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        while True:
            chunk = handle.read(1 << 16)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _read_csv_gz(path: Path) -> list[dict]:
    with gzip.open(path, 'rt', newline='', encoding='utf-8') as handle:
        return list(csv.DictReader(handle))


def load_sampler_summary(sampler_dir, counted_rows: Sequence) -> dict:
    """Read ``cgroup.csv.gz`` and ``pgconn.csv.gz`` and summarise them.

    A missing or unreadable file raises ``SamplerFileError``. The returned
    object includes ``sampler_sha256`` of the file bytes that were read.
    """
    directory = Path(sampler_dir)
    names = ('cgroup.csv.gz', 'pgconn.csv.gz')
    paths = {name: directory / name for name in names}
    missing = [name for name in names if not paths[name].is_file()]
    if missing:
        raise SamplerFileError('missing sampler file ' + ', '.join(missing))
    try:
        cgroup_rows = _read_csv_gz(paths['cgroup.csv.gz'])
        pg_rows = _read_csv_gz(paths['pgconn.csv.gz'])
    except (OSError, UnicodeError, csv.Error, ValueError) as error:
        raise SamplerFileError(f'unreadable sampler file: {error}') from error
    summary = summarize_resources(cgroup_rows, pg_rows, counted_rows)
    summary['sampler_sha256'] = {name: _sha256(paths[name]) for name in names}
    return summary
