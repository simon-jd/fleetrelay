"""Recompute a closed-loop attempt from its raw files.

This module reads the gzip CSV and run.json written by closedloop. Every
statistic it checks is computed here. It does not call closedloop.percentile,
closedloop.run_statistics, or closedloop.summarize_side.

Attempt files
-------------
``pair-NN-<side>.run.json`` and the gzip CSV it names.
``attempt-summary.json`` (optional), one object per side with the keys
``runs``, ``commands``, ``failures``, ``timeouts``, ``median_of_per_run``,
and ``pooled``.
``shared-tags.json`` (optional), the record ``write_shared_tag_evidence``
writes: ``before``, ``during``, and ``after``, each tag to an image id or
null. ``after`` must equal ``before`` for every tag.
``frozen/performance.json`` (optional), the frozen script's list of runs
with ``p95_seconds``, ``variant``, and ``pair``.

Differential rule, fixed before any self-test run:
``|median_frozen - median_instrument| < max |per-pair A-A difference|``
of the instrument's attempt. See ``differential_verdict``.

Float figures compare with a relative tolerance of 1e-9. Integers compare
exactly. The differential inequality itself is exact on the recomputed
medians.

A run whose files cannot be read is a problem. The run is not omitted from
the per-side figures or from the A/A differential.
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sys
from pathlib import Path

# python3 -I does not put this file's directory on sys.path. The insert has
# to run before importing closedloop, including when this file is the program.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import closedloop

# 1 ms, the bracket and order tolerance from the package contract.
TOLERANCE_US = 1000
RELATIVE_TOLERANCE = 1e-9
ATTEMPT_SUMMARY_FILENAME = 'attempt-summary.json'
FROZEN_PERFORMANCE = Path('frozen') / 'performance.json'
QUANTILES = ('p50', 'p95', 'p99')

DIFFERENTIAL_RULE = (
    '|median_frozen - median_instrument| < max |per-pair A-A difference|'
)


class LoadedRun:
    def __init__(self, json_name, csv_name, meta, rows):
        self.json_name = json_name
        self.csv_name = csv_name
        self.meta = meta
        self.rows = rows


def _percentile(values, p):
    """Nearest rank: sorted(values)[max(0, ceil(n * p) - 1)]."""
    ordered = sorted(values)
    index = max(0, math.ceil(len(ordered) * p) - 1)
    return ordered[index]


def _median(values):
    """Median. An even count averages the two central values."""
    ordered = sorted(values)
    count = len(ordered)
    if count == 0:
        return None
    mid = count // 2
    if count % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


# Even-pair order is (first, other). A/A attempts use A and B; Go/Java uses go and java.
_SIDE_OTHER = {'go': 'java', 'java': 'go', 'A': 'B', 'B': 'A'}


def _expected_order(pair_index, first):
    """AB/BA order for 0-based pair ``pair_index`` and recorded ``first``."""
    other = _SIDE_OTHER.get(first)
    if other is None:
        return None
    even = [first, other]
    if pair_index % 2 == 0:
        return list(even)
    return [other, first]


def _side_pair(first):
    """The two side names an attempt with this ``first`` must contain."""
    if first in ('go', 'java'):
        return ('go', 'java')
    if first in ('A', 'B'):
        return ('A', 'B')
    return None


def _run_filename(pair_index, side):
    return f'pair-{pair_index:02d}-{side}.run.json'


def _numbers_equal(stored, computed):
    if stored is None or computed is None:
        return stored is None and computed is None
    stored_int = isinstance(stored, int) and not isinstance(stored, bool)
    computed_int = isinstance(computed, int) and not isinstance(computed, bool)
    if stored_int and computed_int:
        return stored == computed
    try:
        left = float(stored)
        right = float(computed)
    except (TypeError, ValueError):
        return False
    scale = max(abs(left), abs(right))
    return abs(left - right) <= RELATIVE_TOLERANCE * scale


def _recomputed_derived(row):
    """Derived columns from the raw columns. A failure has none."""
    empty = {name: None for name in closedloop.DERIVED_FIELDS}
    if row.failure_kind:
        return empty
    result = dict(empty)
    if row.mono_succeeded is not None and row.mono_submit_start is not None:
        result['client_submit_to_succeeded_s'] = row.mono_succeeded - row.mono_submit_start
    if row.created_at_us is not None and row.routed_at_us is not None:
        result['created_to_routed_us'] = row.routed_at_us - row.created_at_us
    if row.routed_at_us is not None and row.updated_at_us is not None:
        result['routed_to_succeeded_us'] = row.updated_at_us - row.routed_at_us
    if row.created_at_us is not None and row.updated_at_us is not None:
        result['created_to_succeeded_us'] = row.updated_at_us - row.created_at_us
    return result


def _statistics(rows):
    counts = {
        'commands': len(rows),
        'failures': sum(1 for row in rows if row.failure_kind),
        'timeouts': sum(1 for row in rows if row.failure_kind == closedloop.FAILURE_TIMEOUT),
    }
    timings = {}
    for name in closedloop.DERIVED_FIELDS:
        values = []
        for row in rows:
            value = _recomputed_derived(row)[name]
            if value is not None:
                values.append(value)
        unit = 'seconds' if name.endswith('_s') else 'microseconds'
        if values:
            timings[name] = {
                'ranked': len(values),
                'unit': unit,
                'p50': _percentile(values, 0.50),
                'p95': _percentile(values, 0.95),
                'p99': _percentile(values, 0.99),
            }
        else:
            timings[name] = {'ranked': 0, 'unit': unit, 'p50': None, 'p95': None, 'p99': None}
    return counts, timings


def _row_label(row, index):
    if row.row_key:
        return row.row_key
    if row.command_id:
        return row.command_id
    return f'{row.device_id}#{index}'


def _run_json_names(directory):
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(path.name for path in directory.glob('*.run.json') if path.is_file())


def _read_meta(directory, name):
    path = Path(directory) / name
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None


def _agreement(directory, names):
    """Return ``(pairs, first, problems)`` when every run.json agrees."""
    problems = []
    seen = []
    for name in names:
        meta = _read_meta(directory, name)
        if not isinstance(meta, dict):
            problems.append(_run_json_not_object(name))
            continue
        parameters = meta.get('parameters')
        if not isinstance(parameters, dict) or 'pairs' not in parameters or 'first' not in meta:
            problems.append(f'{name}: pairs or first is not recorded')
            continue
        seen.append((name, parameters['pairs'], meta['first']))
    if not seen:
        return None, None, problems
    pairs, first = seen[0][1], seen[0][2]
    for name, row_pairs, row_first in seen[1:]:
        if row_pairs != pairs or row_first != first:
            problems.append(
                f'{name}: pairs={row_pairs!r} first={row_first!r} disagrees with '
                f'{seen[0][0]} pairs={pairs!r} first={first!r}'
            )
    if problems:
        return None, None, problems
    if not isinstance(pairs, int) or isinstance(pairs, bool) or pairs < 1:
        problems.append(f'{seen[0][0]}: pairs {pairs!r} is not a positive integer')
        return None, None, problems
    if first not in ('go', 'java', 'A', 'B'):
        problems.append(f'{seen[0][0]}: first {first!r} is not go, java, A, or B')
        return None, None, problems
    return pairs, first, problems


def check_run_presence(attempt_dir):
    """Every pair has both sides, and the directory has no extra run.json."""
    directory = Path(attempt_dir)
    if not directory.is_dir():
        return [f'{directory.name}: attempt directory is missing']
    names = _run_json_names(directory)
    if not names:
        return [f'{directory.name}: missing run, no run.json']
    pairs, first, problems = _agreement(directory, names)
    if problems:
        return problems
    side_pair = _side_pair(first)
    if side_pair is None:
        return problems
    expected = {
        _run_filename(pair_index, side)
        for pair_index in range(pairs)
        for side in side_pair
    }
    problems = []
    for name in expected - set(names):
        problems.append(f'{name}: missing run')
    for name in sorted(set(names) - expected):
        problems.append(f'{name}: extra run')
    for name in sorted(expected & set(names)):
        meta = _read_meta(directory, name)
        # A run that did not complete has no CSV. check_verdict names the cause.
        if isinstance(meta, dict) and meta.get('verdict') != 'completed':
            continue
        csv_name = meta.get('csv') if isinstance(meta, dict) else None
        if not isinstance(csv_name, str) or csv_name == '':
            problems.append(_csv_not_recorded(name))
            continue
        if not (directory / csv_name).is_file():
            problems.append(_missing_run_csv(csv_name, name))
    return problems


def check_pair_order(attempt_dir):
    """Pair k's recorded order follows AB/BA for the recorded first."""
    directory = Path(attempt_dir)
    names = _run_json_names(directory)
    pairs, first, problems = _agreement(directory, names)
    if pairs is None:
        return []
    del pairs, first
    problems = []
    for name in names:
        meta = _read_meta(directory, name)
        if not isinstance(meta, dict):
            continue
        pair_index = meta.get('pair')
        first = meta.get('first')
        if not isinstance(pair_index, int) or isinstance(pair_index, bool):
            problems.append(f'{name}: pair is not an integer')
            continue
        expected = _expected_order(pair_index, first)
        if expected is None:
            problems.append(f'{name}: first does not follow AB/BA')
            continue
        if meta.get('order') != expected:
            problems.append(
                f'{name}: order {meta.get("order")!r} does not follow AB/BA {expected!r} for first {first!r}'
            )
        position = meta.get('position')
        side = meta.get('side')
        if not isinstance(position, int) or isinstance(position, bool) or position not in (0, 1):
            problems.append(f'{name}: position does not follow AB/BA')
            continue
        if side != expected[position]:
            problems.append(
                f'{name}: side {side!r} is not AB/BA position {position} ({expected[position]!r})'
            )
        parameters = meta.get('parameters') if isinstance(meta.get('parameters'), dict) else {}
        if parameters.get('first') != first:
            problems.append(f'{name}: parameters.first does not follow AB/BA first {first!r}')
    return problems


def _run_json_not_object(json_name):
    return f'{json_name}: run.json is not a JSON object'


def _csv_not_recorded(json_name):
    return f'{json_name}: csv is not recorded'


def _missing_run_csv(csv_name, json_name):
    return f'{csv_name}: missing run csv for {json_name}'


def _missing_columns(csv_path):
    """Column names from ``CSV_FIELDS`` that the gzip header does not contain.

    Raises ``OSError`` (including a bad gzip), ``UnicodeError``, or
    ``csv.Error`` when the file cannot be read.
    """
    with gzip.open(csv_path, 'rt', newline='', encoding='utf-8') as handle:
        fieldnames = csv.DictReader(handle).fieldnames or []
    return [name for name in closedloop.CSV_FIELDS if name not in fieldnames]


def _format_load_problems(load_problems):
    if len(load_problems) == 1:
        return load_problems[0]
    return '; '.join(load_problems)


def _load_runs(attempt_dir):
    """Return ``(runs, problems)``.

    ``runs`` is every run whose gzip CSV loaded. ``problems`` has one entry
    per run.json that did not load:

    - ``{run.json}: run.json is not a JSON object``
    - ``{run.json}: csv is not recorded``
    - ``{csv}: missing run csv for {run.json}`` (same text as ``check_run_presence``)
    - ``{csv}: missing columns {names}``
    - ``{csv}: cannot read csv: {error}`` (bad gzip or other read failure)
    - ``{csv}: row does not parse: {error}``
    """
    directory = Path(attempt_dir)
    runs = []
    problems = []
    if not directory.is_dir():
        return runs, problems
    for name in _run_json_names(directory):
        meta = _read_meta(directory, name)
        if not isinstance(meta, dict):
            problems.append(_run_json_not_object(name))
            continue
        if meta.get('verdict') != 'completed':
            # check_verdict reports the cause. This is not a missing CSV.
            continue
        csv_name = meta.get('csv')
        if not isinstance(csv_name, str) or csv_name == '':
            problems.append(_csv_not_recorded(name))
            continue
        csv_path = directory / csv_name
        if not csv_path.is_file():
            problems.append(_missing_run_csv(csv_name, name))
            continue
        try:
            missing = _missing_columns(csv_path)
        except (OSError, ValueError, csv.Error, EOFError) as error:
            problems.append(f'{csv_name}: cannot read csv: {error}')
            continue
        if missing:
            problems.append(f'{csv_name}: missing columns {", ".join(missing)}')
            continue
        try:
            rows = closedloop.read_csv(str(csv_path))
        except (OSError, ValueError, KeyError, json.JSONDecodeError, csv.Error, EOFError, TypeError) as error:
            problems.append(f'{csv_name}: row does not parse: {error}')
            continue
        runs.append(LoadedRun(name, csv_name, meta, rows))
    return runs, problems


def _extend_unique(problems, extra):
    for item in extra:
        if item not in problems:
            problems.append(item)


def check_rules_recorded(runs):
    """Every run.json has rules_all_on true and the sorted rule names."""
    expected = sorted(closedloop.RULES)
    problems = []
    for run in runs:
        if run.meta.get('rules_all_on') is not True:
            problems.append(f'{run.json_name}: rules_all_on is not true')
        if run.meta.get('rules') != expected:
            problems.append(f'{run.json_name}: rules are not the sorted rule names')
    return problems


def _pairs(runs):
    grouped = {}
    for run in runs:
        pair_index = run.meta.get('pair')
        if isinstance(pair_index, int) and not isinstance(pair_index, bool):
            grouped.setdefault(pair_index, []).append(run)
    return grouped


def check_device_images(runs):
    """Device-side image ids are equal on the two sides of every pair."""
    problems = []
    for pair_index, group in sorted(_pairs(runs).items()):
        if len(group) != 2:
            continue
        left, right = sorted(group, key=lambda run: run.json_name)
        for run in (left, right):
            if 'device_side_image_ids' not in run.meta:
                problems.append(f'{run.json_name}: device_side_image_ids not recorded')
        if 'device_side_image_ids' not in left.meta or 'device_side_image_ids' not in right.meta:
            continue
        if left.meta['device_side_image_ids'] != right.meta['device_side_image_ids']:
            problems.append(
                f'{left.json_name} and {right.json_name}: device_side_image_ids differ'
            )
        del pair_index
    return problems


def _cpu_ids(text):
    """CPU ids of a cpuset string such as ``0-1,14``. None when it does not parse."""
    if not isinstance(text, str) or text.strip() == '':
        return None
    found = set()
    try:
        for part in text.strip().split(','):
            if '-' in part:
                low, high = part.split('-', 1)
                found.update(range(int(low), int(high) + 1))
            else:
                found.add(int(part))
    except ValueError:
        return None
    return found


def _run_config_problems(run):
    """Problems with one completed run's recorded limits, cpusets, plan and overrides."""
    problems = []
    meta = run.meta
    for field in closedloop.RUN_CONFIG_FIELDS:
        if field not in meta:
            problems.append(f'{run.json_name}: {field} is not recorded')
    if problems:
        return problems
    for field in ('limits', 'cpusets'):
        if not isinstance(meta[field], dict) or not meta[field]:
            problems.append(f'{run.json_name}: {field} is not recorded')
    if not isinstance(meta['cpuset_plan'], str) or meta['cpuset_plan'] == '':
        problems.append(f'{run.json_name}: cpuset_plan is not recorded')
    if not isinstance(meta['overrides'], dict):
        problems.append(f'{run.json_name}: overrides is not recorded')
    if meta['override_sha256'] is not None and not isinstance(meta['override_sha256'], str):
        problems.append(f'{run.json_name}: override_sha256 is not a string or null')
    cpusets = meta['cpusets'] if isinstance(meta['cpusets'], dict) else {}
    for service in sorted(cpusets):
        entry = cpusets[service]
        configured = _cpu_ids(entry.get('configured')) if isinstance(entry, dict) else None
        if configured is None:
            problems.append(f'{run.json_name}: cpusets {service} has no configured cpuset')
            continue
        effective = entry.get('effective')
        if effective is not None and _cpu_ids(effective) != configured:
            problems.append(f'{run.json_name}: cpusets {service} effective {effective!r} != configured')
    return problems


def check_recorded_limits(runs):
    """Each completed run records its limits, cpusets, plan and overrides; both sides of a pair record the same.

    A field that is missing is a problem, as is a difference between the two
    sides, or a service whose effective cpuset differs from its configured one.
    Container ids and other per-run values are not part of these fields.
    """
    problems = []
    completed = [run for run in runs if run.meta.get('verdict') == 'completed']
    for run in completed:
        problems.extend(_run_config_problems(run))
    for group in _pairs(completed).values():
        if len(group) != 2:
            continue
        left, right = sorted(group, key=lambda run: run.json_name)
        for field in closedloop.RUN_CONFIG_FIELDS:
            if field not in left.meta or field not in right.meta:
                continue
            if left.meta[field] != right.meta[field]:
                problems.append(f'{left.json_name} and {right.json_name}: {field} differs')
    return problems


def check_warmup_record(run):
    """The run records its warm-up: counts, failures, and an end at or after W.

    ``time_warmup_commands`` is the sum of the per-device counts,
    ``fixed_warmup_commands`` is the fixed warm-up of every device, and the
    time-based warm-up ended at least W after readiness.
    """
    if run.meta.get('verdict') != 'completed':
        return []
    warmup = run.meta.get('warmup')
    name = run.json_name
    if not isinstance(warmup, dict):
        return [f'{name}: warmup is not recorded']
    problems = []

    def count(key):
        value = warmup.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            problems.append(f'{name}: warmup {key} is not a count')
            return None
        return value

    total = count('time_warmup_commands')
    fixed = count('fixed_warmup_commands')
    failures = count('warmup_failures')
    per_device = warmup.get('time_warmup_commands_per_device')
    if not isinstance(per_device, dict) or any(
        not isinstance(value, int) or isinstance(value, bool) or value < 0 for value in per_device.values()
    ):
        problems.append(f'{name}: warmup time_warmup_commands_per_device is not recorded')
    elif total is not None and sum(per_device.values()) != total:
        problems.append(f'{name}: warmup per-device counts do not add up to time_warmup_commands')
    parameters = run.meta.get('parameters') if isinstance(run.meta.get('parameters'), dict) else {}
    devices = parameters.get('devices')
    per = parameters.get('warmup_commands_per_device')
    if fixed is not None and isinstance(devices, list) and isinstance(per, int) and fixed != per * len(devices):
        problems.append(f'{name}: warmup fixed_warmup_commands {fixed} != {per} x {len(devices)}')
    if failures is not None and total is not None and fixed is not None and failures > total + fixed:
        problems.append(f'{name}: warmup failures exceed the warm-up commands')
    end = warmup.get('warmup_end_since_readiness_s')
    limit = _recorded_warmup(run)
    if not isinstance(end, (int, float)) or isinstance(end, bool):
        problems.append(f'{name}: warmup end is not recorded')
    elif isinstance(limit, (int, float)) and not isinstance(limit, bool) and end < limit:
        problems.append(f'{name}: warm-up ended {end} s after readiness, before W ({limit} s)')
    return problems


def _recorded_warmup(run):
    parameters = run.meta.get('parameters')
    if not isinstance(parameters, dict):
        return None
    return parameters.get('warmup_seconds')


def check_warmup_rows(run, warmup_seconds=None):
    """No counted row was submitted earlier than W after readiness."""
    if warmup_seconds is not None:
        limit = warmup_seconds
    else:
        limit = _recorded_warmup(run)
    problems = []
    if not isinstance(limit, (int, float)) or isinstance(limit, bool):
        return [f'{run.json_name}: warm-up seconds are not recorded']
    for index, row in enumerate(run.rows):
        if row.since_readiness_s is None or row.since_readiness_s < limit:
            problems.append(
                f'{run.csv_name} row {_row_label(row, index)}: counted command inside warm-up '
                f'({row.since_readiness_s} s, W is {limit} s)'
            )
    return problems


def check_created_bracket(run):
    """created_at lies in the client wall-clock bracket, with 1 ms tolerance."""
    problems = []
    for index, row in enumerate(run.rows):
        if row.created_at_us is None:
            continue
        label = _row_label(row, index)
        if row.wall_submit_start_ns is None or row.wall_submit_response_ns is None:
            problems.append(
                f'{run.csv_name} row {label}: created_at present but wall-clock submit times are missing'
            )
            continue
        lower = row.wall_submit_start_ns // 1000 - TOLERANCE_US
        upper = row.wall_submit_response_ns // 1000 + TOLERANCE_US
        if row.created_at_us < lower or row.created_at_us > upper:
            problems.append(
                f'{run.csv_name} row {label}: created_at {row.created_at_us} us outside '
                f'[{lower}, {upper}] us'
            )
    return problems


def check_timestamp_order(run):
    """Succeeded rows have created_at <= routed_at <= updated_at, 1 ms tolerance."""
    problems = []
    for index, row in enumerate(run.rows):
        if row.failure_kind or row.final_status != closedloop.TERMINAL_SUCCESS:
            continue
        if row.created_at_us is None or row.routed_at_us is None or row.updated_at_us is None:
            continue
        label = _row_label(row, index)
        if row.routed_at_us < row.created_at_us - TOLERANCE_US:
            problems.append(
                f'{run.csv_name} row {label}: routed_at {row.routed_at_us} us precedes '
                f'created_at {row.created_at_us} us'
            )
        elif row.updated_at_us < row.routed_at_us - TOLERANCE_US:
            problems.append(
                f'{run.csv_name} row {label}: updated_at {row.updated_at_us} us precedes '
                f'routed_at {row.routed_at_us} us'
            )
    return problems


def check_succeeded_timestamps(run):
    """A SUCCEEDED row has created_at, routed_at, and updated_at, and no failure kind."""
    problems = []
    for index, row in enumerate(run.rows):
        if row.final_status != closedloop.TERMINAL_SUCCESS:
            continue
        label = _row_label(row, index)
        if row.failure_kind:
            problems.append(f'{run.csv_name} row {label}: SUCCEEDED row has failure kind {row.failure_kind}')
        missing = []
        if row.created_at_us is None:
            missing.append('created_at')
        if row.routed_at_us is None:
            missing.append('routed_at')
        if row.updated_at_us is None:
            missing.append('updated_at')
        if missing:
            problems.append(
                f'{run.csv_name} row {label}: SUCCEEDED row missing {", ".join(missing)}'
            )
    return problems


def check_failure_rows(run):
    """A failure row has a failure kind and empty derived values."""
    problems = []
    for index, row in enumerate(run.rows):
        label = _row_label(row, index)
        failed_status = row.final_status in closedloop.TERMINAL_FAILURES
        if row.failure_kind:
            for name in closedloop.DERIVED_FIELDS:
                if getattr(row, name) is not None:
                    problems.append(
                        f'{run.csv_name} row {label}: failure row keeps derived value {name}'
                    )
        elif failed_status or row.final_status != closedloop.TERMINAL_SUCCESS:
            problems.append(f'{run.csv_name} row {label}: failure row has no failure kind')
    return problems


def check_row_end(run):
    """Each row records when its outcome was seen, and that time is consistent.

    ``mono_end`` is present, not before ``mono_submit_response``, and equal to
    ``mono_succeeded`` on a SUCCEEDED row. The resource window ends at the
    latest ``mono_end``, so a stored window and a recomputed one could agree on
    the same wrong value without this row-level check.
    """
    problems = []
    for index, row in enumerate(run.rows):
        label = _row_label(row, index)
        if row.mono_end is None:
            problems.append(f'{run.csv_name} row {label}: mono_end is missing')
            continue
        if row.mono_submit_response is not None and row.mono_end < row.mono_submit_response:
            problems.append(
                f'{run.csv_name} row {label}: mono_end {row.mono_end} precedes '
                f'mono_submit_response {row.mono_submit_response}'
            )
        if not row.failure_kind and row.final_status == closedloop.TERMINAL_SUCCESS:
            if row.mono_end != row.mono_succeeded:
                problems.append(
                    f'{run.csv_name} row {label}: SUCCEEDED row mono_end {row.mono_end} differs from '
                    f'mono_succeeded {row.mono_succeeded}'
                )
    return problems


def check_counted_rows(run):
    """Counted rows are devices × 25, failures included."""
    parameters = run.meta.get('parameters') if isinstance(run.meta.get('parameters'), dict) else {}
    devices = parameters.get('devices')
    problems = []
    if not isinstance(devices, list) or not devices:
        return [f'{run.csv_name}: devices are not recorded']
    expected_each = closedloop.COUNTED_COMMANDS_PER_DEVICE
    recorded = parameters.get('counted_commands_per_device')
    if recorded != expected_each:
        problems.append(
            f'{run.json_name}: counted_commands_per_device is {recorded!r}, expected {expected_each}'
        )
    counts = {}
    for row in run.rows:
        counts[row.device_id] = counts.get(row.device_id, 0) + 1
    for device in devices:
        got = counts.get(device, 0)
        if got != expected_each:
            problems.append(
                f'{run.csv_name}: counted rows for {device} are {got}, expected {expected_each}'
            )
    for device, got in sorted(counts.items()):
        if device not in devices:
            problems.append(f'{run.csv_name}: counted rows include unexpected device {device} ({got})')
    expected_total = expected_each * len(devices)
    if len(run.rows) != expected_total:
        problems.append(
            f'{run.csv_name}: counted rows are {len(run.rows)}, expected {expected_total}'
        )
    return problems


def check_summary_counts(run):
    """commands, failures, and timeouts in run.json match the rows."""
    summary = run.meta.get('timings_summary')
    if not isinstance(summary, dict):
        return [f'{run.json_name}: timings_summary is not recorded']
    counts, _timings = _statistics(run.rows)
    problems = []
    for name in ('commands', 'failures', 'timeouts'):
        if summary.get(name) != counts[name]:
            problems.append(
                f'{run.json_name}: {name} is {summary.get(name)!r}, recomputed {counts[name]}'
            )
    return problems


def check_derived_values(run):
    """Every stored derived column matches the value recomputed from raw columns."""
    problems = []
    for index, row in enumerate(run.rows):
        recomputed = _recomputed_derived(row)
        label = _row_label(row, index)
        for name in closedloop.DERIVED_FIELDS:
            stored = getattr(row, name)
            if not _numbers_equal(stored, recomputed[name]):
                problems.append(
                    f'{run.csv_name} row {label}: derived column {name} is {stored!r}, '
                    f'recomputed {recomputed[name]!r}'
                )
    return problems


def _timing_problems(location, stored, computed):
    problems = []
    if not isinstance(stored, dict):
        return [f'{location}: timings are not recorded']
    for name in closedloop.DERIVED_FIELDS:
        block = stored.get(name)
        expect = computed[name]
        if not isinstance(block, dict):
            problems.append(f'{location}: {name} is not recorded')
            continue
        for key in ('ranked', 'p50', 'p95', 'p99'):
            if not _numbers_equal(block.get(key), expect[key]):
                problems.append(
                    f'{location}: {name} {key} is {block.get(key)!r}, recomputed {expect[key]!r}'
                )
        if block.get('unit') != expect['unit']:
            problems.append(
                f'{location}: {name} unit is {block.get("unit")!r}, recomputed {expect["unit"]!r}'
            )
    return problems


def _side_summary(groups):
    """Median of per-run percentiles, and pooled percentiles, for one side."""
    per_run = [_statistics(rows) for rows in groups]
    pooled_rows = [row for rows in groups for row in rows]
    pooled_counts, pooled = _statistics(pooled_rows)
    medians = {}
    for name in closedloop.DERIVED_FIELDS:
        for quantile in QUANTILES:
            samples = [
                item[1][name][quantile]
                for item in per_run
                if item[1][name][quantile] is not None
            ]
            medians[f'{name}.{quantile}'] = _median(samples) if samples else None
    return {
        'runs': len(groups),
        'commands': sum(item[0]['commands'] for item in per_run),
        'failures': sum(item[0]['failures'] for item in per_run),
        'timeouts': sum(item[0]['timeouts'] for item in per_run),
        'median_of_per_run': medians,
        'pooled': pooled,
        'pooled_counts': pooled_counts,
    }


def check_published_figures(attempt_dir, runs):
    """Compare recomputed percentiles with run.json and an optional attempt summary."""
    problems = []
    by_side = {}
    for run in runs:
        _counts, timings = _statistics(run.rows)
        summary = run.meta.get('timings_summary')
        stored = summary.get('timings') if isinstance(summary, dict) else None
        problems.extend(_timing_problems(run.json_name, stored, timings))
        side = run.meta.get('side')
        pair_index = run.meta.get('pair')
        if isinstance(side, str) and isinstance(pair_index, int) and not isinstance(pair_index, bool):
            by_side.setdefault(side, []).append((pair_index, run.rows))
    path = Path(attempt_dir) / ATTEMPT_SUMMARY_FILENAME
    if not path.is_file():
        return problems
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return problems + [f'{ATTEMPT_SUMMARY_FILENAME}: not a JSON object']
    if not isinstance(document, dict):
        return problems + [f'{ATTEMPT_SUMMARY_FILENAME}: not a JSON object']
    for side, tagged in sorted(by_side.items()):
        groups = [rows for _pair, rows in sorted(tagged, key=lambda item: item[0])]
        expect = _side_summary(groups)
        stored = document.get(side)
        location = f'{ATTEMPT_SUMMARY_FILENAME} {side}'
        if not isinstance(stored, dict):
            problems.append(f'{location}: side summary is not recorded')
            continue
        for name in ('runs', 'commands', 'failures', 'timeouts'):
            if stored.get(name) != expect[name]:
                problems.append(
                    f'{location}: {name} is {stored.get(name)!r}, recomputed {expect[name]}'
                )
        medians = stored.get('median_of_per_run')
        if not isinstance(medians, dict):
            problems.append(f'{location}: median_of_per_run is not recorded')
        else:
            for key, value in expect['median_of_per_run'].items():
                if key not in medians or not _numbers_equal(medians[key], value):
                    problems.append(
                        f'{location}: {key} is {medians.get(key)!r}, recomputed {value!r}'
                    )
            for key in medians:
                if key not in expect['median_of_per_run']:
                    problems.append(f'{location}: {key} is not a recomputed figure')
        pooled = stored.get('pooled')
        problems.extend(_timing_problems(f'{location} pooled', pooled, expect['pooled']))
    for side in document:
        if side not in by_side:
            problems.append(f'{ATTEMPT_SUMMARY_FILENAME}: side {side} has no runs')
    return problems


def check_shared_tags(attempt_dir):
    """When shared-tags.json is present, every after id equals the before id."""
    path = Path(attempt_dir) / closedloop.SHARED_TAG_EVIDENCE_FILENAME
    if not path.is_file():
        return []
    name = path.name
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return [f'{name}: not a JSON object']
    if not isinstance(document, dict):
        return [f'{name}: not a JSON object']
    problems = []
    before = document.get('before')
    during = document.get('during')
    after = document.get('after')
    if not isinstance(before, dict):
        problems.append(f'{name}: before is not recorded')
        before = {}
    if not isinstance(during, dict):
        problems.append(f'{name}: during is not recorded')
    if not isinstance(after, dict):
        problems.append(f'{name}: after is not recorded')
        return problems
    tags = list(before)
    for tag in after:
        if tag not in before:
            tags.append(tag)
    for tag in tags:
        left = before.get(tag)
        right = after.get(tag)
        if left != right:
            problems.append(f'{name}: tag {tag} after {right!r} != before {left!r}')
    return problems


def _client_p95(rows):
    values = []
    for row in rows:
        value = _recomputed_derived(row)['client_submit_to_succeeded_s']
        if value is not None:
            values.append(value)
    if not values:
        return None
    return _percentile(values, 0.95)


def aa_noise(attempt_dir):
    """Per-pair client p95 differences for an A/A attempt.

    Sides keep the runner's labels. For each pair the signed difference is
    the per-run client p95 (``client_submit_to_succeeded_s``) of the side
    named by ``first``, minus the per-run client p95 of the other side.

    ``noise_floor_range`` is max(differences) - min(differences).
    ``max_abs_per_pair_difference`` is the maximum of the absolute differences.
    The differential rule uses the maximum absolute difference, not the range.

    When a run cannot be loaded, ``problem`` names that file and ``passed``
    is false. The per-pair figures are not computed from the runs that did load.
    """
    runs, load_problems = _load_runs(attempt_dir)
    if load_problems:
        return _aa_noise_result(None, [], [], None, None, _format_load_problems(load_problems))
    by_pair = {}
    first = None
    for run in runs:
        pair_index = run.meta.get('pair')
        side = run.meta.get('side')
        if not isinstance(pair_index, int) or isinstance(pair_index, bool) or not isinstance(side, str):
            continue
        by_pair.setdefault(pair_index, {})[side] = _client_p95(run.rows)
        if first is None:
            first = run.meta.get('first')
    differences = []
    details = []
    problem = None
    for pair_index in sorted(by_pair):
        sides = by_pair[pair_index]
        if first not in sides or len(sides) != 2:
            problem = f'pair {pair_index}: A/A client p95 is missing a side'
            break
        other = next(side for side in sides if side != first)
        left = sides[first]
        right = sides[other]
        if left is None or right is None:
            problem = f'pair {pair_index}: client p95 is empty'
            break
        difference = left - right
        differences.append(difference)
        details.append({
            'pair': pair_index,
            'side_a': first,
            'side_b': other,
            'p95_a': left,
            'p95_b': right,
            'difference': difference,
        })
    noise_floor_range = None
    max_abs = None
    if differences and problem is None:
        noise_floor_range = max(differences) - min(differences)
        max_abs = max(abs(item) for item in differences)
    elif problem is None:
        problem = 'A/A attempt has no pairs'
    return _aa_noise_result(first, details, differences, noise_floor_range, max_abs, problem)


def _aa_noise_result(first, per_pair, differences, noise_floor_range, max_abs, problem):
    return {
        'first': first,
        'per_pair': per_pair,
        'per_pair_differences': differences,
        'noise_floor_range': noise_floor_range,
        'max_abs_per_pair_difference': max_abs,
        'problem': problem,
        'passed': problem is None,
    }


def _frozen_p95s(performance_json):
    path = Path(performance_json)
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as error:
        return None, f'{path.name}: {error}'
    if not isinstance(document, list) or not document:
        return None, f'{path.name}: performance.json is not a non-empty list of runs'
    values = []
    for index, run in enumerate(document):
        if not isinstance(run, dict):
            return None, f'{path.name} row {index}: run is not an object'
        for key in ('p95_seconds', 'variant', 'pair'):
            if key not in run:
                return None, f'{path.name} row {index}: {key} is not recorded'
        value = run['p95_seconds']
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None, f'{path.name} row {index}: p95_seconds is not a number'
        values.append(float(value))
    return values, None


def differential_verdict(performance_json, attempt_dir):
    """Compare the frozen script's client p95 with the instrument's A/A attempt.

    Rule, fixed before any self-test run:
    ``|median_frozen - median_instrument| < max |per-pair A-A difference|``
    of the instrument's attempt.

    ``median_frozen`` is the median of ``p95_seconds`` over every run in the
    frozen ``performance.json`` (both variants; the shared-tag step points
    both dispatcher tags at the same image). ``median_instrument`` is the
    median of the per-run client p95 over every run of the instrument attempt.
    The threshold is ``aa_noise``'s maximum absolute per-pair difference.
    The comparison is strict. A zero threshold does not pass.

    When a run cannot be loaded, ``problem`` names that file, ``passed`` is
    false, and ``median_instrument`` is not taken from the remaining runs.
    """
    noise = aa_noise(attempt_dir)
    frozen_values, frozen_problem = _frozen_p95s(performance_json)
    _runs, load_problems = _load_runs(attempt_dir)
    load_problem = _format_load_problems(load_problems) if load_problems else None
    median_frozen = _median(frozen_values) if frozen_values else None
    instrument_values = []
    if load_problem is None:
        for run in _runs:
            value = _client_p95(run.rows)
            if value is not None:
                instrument_values.append(value)
    median_instrument = _median(instrument_values) if instrument_values else None
    max_abs = None if load_problem else noise['max_abs_per_pair_difference']
    abs_gap = None
    passed = False
    problem = load_problem or noise['problem'] or frozen_problem
    if (
        load_problem is None
        and median_frozen is not None
        and median_instrument is not None
        and max_abs is not None
        and problem is None
    ):
        abs_gap = abs(median_frozen - median_instrument)
        passed = abs_gap < max_abs
        if not passed:
            problem = (
                f'frozen/performance.json: {DIFFERENTIAL_RULE} failed: '
                f'|median_frozen - median_instrument| = {abs_gap} '
                f'is not < max |per-pair A-A difference| = {max_abs}'
            )
    elif problem is None:
        problem = 'frozen/performance.json: median_frozen or median_instrument is missing'
    return {
        'rule': DIFFERENTIAL_RULE,
        'median_frozen': median_frozen,
        'median_instrument': median_instrument,
        'abs_median_difference': abs_gap,
        'max_abs_per_pair_difference': max_abs,
        'noise_floor_range': noise['noise_floor_range'],
        'per_pair_differences': noise['per_pair_differences'],
        'passed': passed,
        'problem': None if passed else problem,
    }


def check_frozen_differential(attempt_dir):
    """Apply the differential rule when ``frozen/performance.json`` is present."""
    path = Path(attempt_dir) / FROZEN_PERFORMANCE
    if not path.is_file():
        return []
    verdict = differential_verdict(path, attempt_dir)
    if verdict['passed']:
        return []
    problem = verdict['problem'] or 'frozen/performance.json: differential rule failed'
    return [problem]


def check_verdict(attempt_dir):
    """Every run.json whose verdict is not ``completed`` is one problem.

    The problem names the file and the cause. It does not say the CSV is
    missing: a failed run has no CSV.
    """
    problems = []
    directory = Path(attempt_dir)
    for name in _run_json_names(directory):
        meta = _read_meta(directory, name)
        if not isinstance(meta, dict):
            continue
        if meta.get('verdict') == 'completed':
            continue
        cause = meta.get('cause')
        if not isinstance(cause, str) or cause.strip() == '':
            cause = 'verdict is not completed'
        problems.append(f'{name}: {cause}')
    return problems


def check_attempt(attempt_dir, *, warmup_seconds=None):
    """Return problems for one attempt. An empty list is a pass.

    Each problem names the file and, for a row check, the row. A run.json
    that is not an object, that names no CSV, or whose CSV is missing or
    cannot be read is one problem. A missing CSV that ``check_run_presence``
    already reports is not repeated.
    ``warmup_seconds`` overrides the W recorded in run.json. Limits,
    cpusets, plan and overrides that a completed run does not record are
    problems.
    """
    directory = Path(attempt_dir)
    problems = []
    # _load_runs reports "csv is not recorded". Drop the same sentence from
    # presence so the attempt lists that cause once, and so a loader that
    # skips the run does not leave the cause looking checked.
    for item in check_run_presence(directory):
        if not item.endswith(': csv is not recorded'):
            problems.append(item)
    problems.extend(check_pair_order(directory))
    problems.extend(check_verdict(directory))
    runs, load_problems = _load_runs(directory)
    _extend_unique(problems, load_problems)
    problems.extend(check_rules_recorded(runs))
    problems.extend(check_device_images(runs))
    problems.extend(check_recorded_limits(runs))
    for run in runs:
        problems.extend(check_warmup_rows(run, warmup_seconds))
        problems.extend(check_warmup_record(run))
        problems.extend(check_created_bracket(run))
        problems.extend(check_timestamp_order(run))
        problems.extend(check_succeeded_timestamps(run))
        problems.extend(check_failure_rows(run))
        problems.extend(check_row_end(run))
        problems.extend(check_counted_rows(run))
        problems.extend(check_summary_counts(run))
        problems.extend(check_derived_values(run))
    problems.extend(check_published_figures(directory, runs))
    problems.extend(check_shared_tags(directory))
    extra = check_frozen_differential(directory)
    if load_problems:
        # The differential names the same unreadable run already listed above.
        combined = _format_load_problems(load_problems)
        extra = [item for item in extra if item != combined]
    _extend_unique(problems, extra)
    return problems


def main(argv=None):
    """Print problems. Exit 1 when any problem is present."""
    parser = argparse.ArgumentParser(description='Check a closed-loop attempt directory.')
    parser.add_argument('attempt_dir', help='directory of pair run.json files')
    parser.add_argument(
        '--warmup-seconds', type=float, default=None,
        help='override W from run.json when checking counted rows',
    )
    args = parser.parse_args(argv)
    problems = check_attempt(args.attempt_dir, warmup_seconds=args.warmup_seconds)
    for problem in problems:
        print(problem)
    raise SystemExit(1 if problems else 0)


if __name__ == '__main__':
    main()
