"""Closed-loop workload library for the 4 x 25 instrument.

The counted workload matches scripts/verify-docker-lab.py (lease, submit, poll).
The frozen script raises on a command that does not succeed; this instrument
records that command as a failure row and continues, so the command stays in
the denominator. Stack bring-up is the caller's ``run_side`` callback.

Service timestamps are read back as integer microseconds since the Unix epoch.
The first routed_at is the attempt with the smallest attempt number (see
service_timestamp_query).
"""

from __future__ import annotations

import csv
import gzip
import json
import math
import re
import statistics
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

# scripts/verify-docker-lab.py:28
DEVICE_IDS = ('lab-device-1', 'lab-device-2', 'lab-device-3', 'lab-device-4')
# scripts/verify-docker-lab.py:304
WARMUP_COMMANDS_PER_DEVICE = 4
# scripts/verify-docker-lab.py:306
COUNTED_COMMANDS_PER_DEVICE = 25
# scripts/verify-docker-lab.py:115
COMMAND_TYPE = 'PAUSE_TASK'
# scripts/verify-docker-lab.py:115
PAYLOAD = {'fixture': 'docker-lab'}
# scripts/verify-docker-lab.py:115  (submit default argument)
DELIVERY_POLICY = 'REQUIRE_ONLINE'
# scripts/verify-docker-lab.py:115  (timedelta(minutes=2) added to UTC now)
COMMAND_EXPIRES_IN = timedelta(minutes=2)
# scripts/verify-docker-lab.py:131
POLL_INTERVAL_SECONDS = 0.02
# scripts/verify-docker-lab.py:122  (completed default)
COMMAND_TIMEOUT_SECONDS = 60
# scripts/verify-docker-lab.py:78  (eventually default, used to wait for ONLINE)
ONLINE_TIMEOUT_SECONDS = 60
# scripts/verify-docker-lab.py:88
ONLINE_POLL_SECONDS = 0.1
# scripts/verify-docker-lab.py:127
TERMINAL_SUCCESS = 'SUCCEEDED'
# scripts/verify-docker-lab.py:129
TERMINAL_FAILURES = ('FAILED', 'EXPIRED', 'CANCELLED', 'ACK_TIMEOUT')
# scripts/verify-docker-lab.py:110
# {lease_id} is the canonical UUID text the frozen script passes through uid().
LEASE_SQL = (
    "UPDATE control_leases SET expires_at=now()+interval '1 hour' "
    "WHERE lease_id='{lease_id}'"
)
# scripts/verify-docker-lab.py:101
DEVICES_PATH = '/v1/devices'
# scripts/verify-docker-lab.py:106
LEASE_ACQUIRE_PATH = '/v1/leases/acquire'
# scripts/verify-docker-lab.py:117
COMMANDS_PATH = '/v1/commands'
# scripts/verify-docker-lab.py:126  (prefix concatenated with the command id)
COMMAND_PATH_PREFIX = '/v1/commands/'
# scripts/verify-docker-lab.py:27
OPERATOR_TOKEN = 'lab-operator-only'
# scripts/verify-docker-lab.py:68
AUTHORIZATION_PREFIX = 'Bearer '
# scripts/verify-docker-lab.py:29, :32-34, :48, :301
# Go prefix fleetrelay-lab- plus each image name in IMAGE_VARS, tag candidate,
# and the dispatcher baseline tag the performance phase selects. gateway-a and
# gateway-b share the stream-gateway image, so that tag appears once.
SHARED_TAGS = (
    'fleetrelay-lab-control-api:candidate',
    'fleetrelay-lab-stream-gateway:candidate',
    'fleetrelay-lab-dispatcher:candidate',
    'fleetrelay-lab-device-sim:candidate',
    'fleetrelay-lab-dispatcher:baseline',
)

# Scope 1a. Not a frozen-script constant: the frozen warm-up is the 4 commands
# at scripts/verify-docker-lab.py:304. W defaults to 120 s and must be >= 60 s.
DEFAULT_WARMUP_SECONDS = 120
MIN_WARMUP_SECONDS = 60

# 1 ms tolerance for timestamp precision (scope 3 checks).
BRACKET_TOLERANCE_US = 1000

FAILURE_SUBMIT = 'submit_failed'
FAILURE_TERMINAL = 'terminal_status'
FAILURE_TIMEOUT = 'timeout'

# Each flag is the rule in its correct form. Tests turn a flag off to show
# that the corresponding assertion fails when that rule is removed.
RULES = {
    'min_warmup': True,
    'warmup_window': True,
    'created_bracket': True,
    'timestamp_order': True,
    'first_attempt': True,
    'failure_empty_derived': True,
    'nearest_rank': True,
    'exclude_failures_from_rank': True,
    'keep_failures': True,
    'ab_order': True,
    'shared_tag_restore': True,
    'shared_tag_untag_missing': True,
    'shared_tag_restore_continue': True,
    'device_images': True,
    'poll_interval': True,
    'time_warmup_uncounted': True,
    'fixed_warmup_uncounted': True,
    'csv_all_fields': True,
    'compare_tags': True,
    'started_at_ns': True,
    # P4-2 runner wiring. Each flag is the rule in its correct form.
    'keep_failed_run': True,
    'run_label': True,
    'aa_sides': True,
    'first_mode': True,
    'container_address': True,
    'readiness_latest': True,
    'require_ready_fields': True,
    'psql_argv': True,
    'measurement_exit': True,
    'runner_cpus': True,
    'restore_affinity': True,
    'timestamps_after_phase': True,
    'pg_bracket': True,
    'sampler_tail': True,
    'resource_window': True,
    'resource_coverage': True,
    'sampler_required': True,
    # Resource window, recorded limits and warm-up: a row's resource window
    # ends when its outcome was seen; a resource summary error keeps the
    # counted rows; each run records the limits and cpusets it ran with and
    # its warm-up counts; each device runs its own time-based warm-up loop.
    'row_end_observed': True,
    'keep_rows_on_resource_error': True,
    'record_limits': True,
    'record_warmup': True,
    'warmup_per_device': True,
    # P4-15: P4-4 labels, the preregistration digest on every run, and a Java
    # A/A image set. Each flag is the rule in its correct form.
    'label_prefixes': True,
    'counted_label_prereg': True,
    'prereg_arguments': True,
    'prereg_planned_digest': True,
    'prereg_recorded': True,
    'aa_image_set': True,
    'aa_image_set_mode': True,
    # P5-1: phase-5 to phase-7 labels, with --prereg when labkit.manifest_required names them.
    'later_phase_labels': True,
}

# ``run --label`` prefixes: the P4-2 self-test and the P4-4 measurement.
LABEL_PREFIXES = ('p4-2-', 'p4-4-')
# Labels that only start with ``--prereg``.
PREREG_LABEL_PREFIXES = ('p4-4-',)
# P5-1: phase-5 to phase-7 labels (labkit's reserved later phases). Which of them need ``--prereg`` is labkit's one
# rule, manifest_required: every such label except p<n>-<k>-cal-... and p<n>-<k>-st-....
LATER_LABEL_PREFIXES = ('p5-', 'p6-', 'p7-')
# Image sets an A/A attempt can drive on both halves. ``go`` is the default.
AA_IMAGE_SETS = ('go', 'java')
DEFAULT_AA_IMAGE_SET = 'go'
# Closed-loop run.json ``parameters`` keys that are not passed to perfkit as
# the run's parameters: they name the attempt, not the workload, so an A/A
# calibration and a Go-against-Java run carry the same parameters.
ATTEMPT_PARAMETER_KEYS = ('label', 'pairs', 'first')

# run.json fields of a run started with ``--prereg``: the digest the attempt
# read before pair 0 (every run) and the digest perfkit recorded when this
# run's perf attempt started (a run that reached its workload).
PREREG_RUN_FIELDS = ('prereg_planned_sha256', 'prereg_sha256')

# The checker reads this file from the attempt directory. Keys are before, during,
# and after; each value is tag to image id, or null when the tag is absent.
SHARED_TAG_EVIDENCE_FILENAME = 'shared-tags.json'


class RulesDisabled(Exception):
    """A run started while a RULES switch was not True."""


def rules_record():
    """``(all_on, sorted_names)`` for the run.json rules fields."""
    names = sorted(RULES)
    return all(RULES[name] is True for name in names), names


def require_rules_on():
    """Refuse a real run when any RULES switch is not True.

    Tests turn switches off to show a check fails. ``run_attempt`` and
    ``run_workload`` call this before doing anything else, so a run cannot
    leave with a switch off unless the caller replaces this function.
    """
    all_on, names = rules_record()
    if not all_on:
        off = [name for name in names if RULES[name] is not True]
        raise RulesDisabled('RULES switches are off: ' + ', '.join(off))

DERIVED_FIELDS = (
    'client_submit_to_succeeded_s',
    'created_to_routed_us',
    'routed_to_succeeded_us',
    'created_to_succeeded_us',
)

CSV_FIELDS = (
    'row_key',
    'device_id',
    'command_id',
    'mono_submit_start',
    'mono_submit_response',
    'mono_succeeded',
    'mono_end',
    'wall_submit_start_ns',
    'wall_submit_response_ns',
    'since_readiness_s',
    'since_started_at_s',
    'final_status',
    'failure_kind',
    'created_at_us',
    'routed_at_us',
    'updated_at_us',
    'client_submit_to_succeeded_s',
    'created_to_routed_us',
    'routed_to_succeeded_us',
    'created_to_succeeded_us',
)

_FLOAT_FIELDS = frozenset({
    'mono_submit_start',
    'mono_submit_response',
    'mono_succeeded',
    'mono_end',
    'since_readiness_s',
    'client_submit_to_succeeded_s',
})
_INT_FIELDS = frozenset({
    'wall_submit_start_ns',
    'wall_submit_response_ns',
    'created_at_us',
    'routed_at_us',
    'updated_at_us',
    'created_to_routed_us',
    'routed_to_succeeded_us',
    'created_to_succeeded_us',
})


class Stack(Protocol):
    """What the later perfkit wiring must provide. This library does not start containers.

    control_api_url: base URL of control-api on the compose network (the
        container address, with no trailing slash).
    sql: one SQL string in, stripped text out, the way ``psql -At`` prints a
        row (columns separated by ``|``).
    readiness_monotonic: ``time.monotonic()`` when the last service became ready.
    readiness_wall_ns: ``time.time_ns()`` (CLOCK_REALTIME) at that same moment.
    started_at: service name to that container's State.StartedAt, either an
        RFC3339 string or integer nanoseconds since the Unix epoch.
    device_side_image_ids: device-side image ids recorded by the caller
        (service name to image id). Both sides of a pair must be equal.
    """

    control_api_url: str
    readiness_monotonic: float
    readiness_wall_ns: int
    started_at: Mapping[str, str | int]
    device_side_image_ids: Mapping[str, str]

    def sql(self, query: str) -> str:
        """Run one SQL statement and return stripped text."""


class Clock(Protocol):
    def monotonic(self) -> float:
        """Monotonic seconds, as ``time.monotonic``."""

    def wall_ns(self) -> int:
        """CLOCK_REALTIME nanoseconds, as ``time.time_ns``."""

    def utcnow(self) -> datetime:
        """Timezone-aware UTC datetime used for command expires_at."""

    def sleep(self, seconds: float) -> None:
        """Pause the caller. Injected so tests do not wait on the wall clock."""


class Http(Protocol):
    def __call__(
        self,
        base: str,
        path: str,
        payload: Any = None,
        auth: str | None = None,
        timeout: float = 3,
    ) -> tuple[int, Any]:
        """Return ``(status_code, decoded_json_or_text)``."""


class SystemClock:
    """Process clocks: monotonic, CLOCK_REALTIME via time.time_ns, and sleep."""

    def monotonic(self) -> float:
        return time.monotonic()

    def wall_ns(self) -> int:
        return time.time_ns()

    def utcnow(self) -> datetime:
        return datetime.now(timezone.utc)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def default_http(
    base: str,
    path: str,
    payload: Any = None,
    auth: str | None = OPERATOR_TOKEN,
    timeout: float = 3,
) -> tuple[int, Any]:
    """HTTP helper shaped like scripts/verify-docker-lab.py:65-75."""
    headers = {'Content-Type': 'application/json'}
    if auth:
        headers['Authorization'] = AUTHORIZATION_PREFIX + auth
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(base + path, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            return response.status, json.loads(body) if body else None
    except urllib.error.HTTPError as error:
        raw = error.read()
        text = raw.decode() if isinstance(raw, bytes) else raw
        try:
            parsed = json.loads(text) if text else None
        except json.JSONDecodeError:
            parsed = text
        return error.code, parsed


def parse_started_at(value: str | int) -> int:
    """State.StartedAt as integer nanoseconds since the Unix epoch.

    Integers are already nanoseconds. Strings are RFC3339, including a ``Z``
    suffix and a fractional part of up to 9 digits (Docker's StartedAt).
    """
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value).strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    frac_ns = 0
    if '.' in text:
        head, rest = text.split('.', 1)
        sign_at = None
        for index, char in enumerate(rest):
            if char in '+-':
                sign_at = index
                break
        if sign_at is None:
            raise ValueError(f'started_at has no timezone offset: {value!r}')
        frac = rest[:sign_at]
        if not frac.isdigit():
            raise ValueError(f'started_at fraction is not digits: {value!r}')
        frac_ns = int((frac + '000000000')[:9])
        text = head + rest[sign_at:]
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        raise ValueError(f'started_at must be timezone-aware: {value!r}')
    result = int(parsed.timestamp()) * 1_000_000_000 + frac_ns
    if not RULES['started_at_ns']:
        # Removed rule: keep only whole microseconds of a fractional StartedAt.
        result = (result // 1000) * 1000
    return result


def canonical_uuid(value: str) -> str:
    """scripts/verify-docker-lab.py:96-97. Rejects non-UUID text."""
    return str(uuid.UUID(value))


def validate_warmup_seconds(seconds: float) -> float:
    """Refuse a time-based warm-up shorter than MIN_WARMUP_SECONDS (scope 1a)."""
    if RULES['min_warmup'] and seconds < MIN_WARMUP_SECONDS:
        raise ValueError(
            f'warmup seconds must be >= {MIN_WARMUP_SECONDS}, got {seconds}'
        )
    return seconds


# Even-pair order is ``(first, other)``. Odd pairs reverse it.
_SIDE_OTHER = {'go': 'java', 'java': 'go', 'A': 'B', 'B': 'A'}

# Compose project suffix: lower case letters, digits, and '-'. harness.require_label
# accepts the same shape, at most 63 characters, starting with a letter or digit.
_RUN_LABEL_RE = re.compile(r'^[a-z0-9][a-z0-9-]{0,62}$')


class RunFailed(Exception):
    """One side did not finish. The attempt keeps that side's run.json and stops."""


def pair_order(k: int, first: str) -> list[str]:
    """Side order for 0-based pair k.

    ``--first go`` makes the even-pair order go then java. ``--first java``
    swaps that. ``--first A`` and ``--first B`` are the same alternation for
    an A/A attempt. Odd pairs reverse the even order.
    """
    other = _SIDE_OTHER.get(first)
    if other is None:
        raise ValueError(f'--first must be go, java, A, or B, got {first!r}')
    if RULES['ab_order']:
        even = [first, other]
    else:
        even = [other, first]
    if k % 2 == 0:
        return list(even)
    return list(reversed(even))


def validate_first(first: str, aa: bool) -> None:
    """Refuse a ``--first`` value that does not match the mode.

    With ``--aa``, the sides are A and B. Without it, the sides are go and java.
    """
    if not RULES['first_mode']:
        return
    if aa:
        if first not in ('A', 'B'):
            raise ValueError(f'--first must be A or B with --aa, got {first!r}')
        return
    if first not in ('go', 'java'):
        raise ValueError(f'--first must be go or java, got {first!r}')


def validate_label(label: str, prereg) -> None:
    """Refuse a ``--label`` this runner does not start.

    A label starts with ``p4-2-`` or ``p4-4-``. A ``p4-4-`` label also needs
    ``--prereg``: every counted run records prereg.json's SHA-256. P5-1: a
    ``p5-``, ``p6-`` or ``p7-`` label is accepted too, and needs ``--prereg``
    unless it is a calibration or self-test label (labkit.manifest_required).
    """
    text = str(label)
    later = RULES['later_phase_labels'] and text.startswith(LATER_LABEL_PREFIXES)
    if RULES['label_prefixes'] and not text.startswith(LABEL_PREFIXES) and not later:
        raise ValueError('--label must start with ' + ' or '.join(LABEL_PREFIXES) + ' (or p5-, p6- or p7-)')
    if RULES['counted_label_prereg'] and text.startswith(PREREG_LABEL_PREFIXES) and prereg is None:
        raise ValueError(f'--label {text} needs --prereg')
    if later and prereg is None and _labkit().manifest_required(text):
        raise ValueError(f'--label {text} needs --prereg')


def _labkit():
    """java/scripts/labkit.py of this checkout, imported on first use."""
    import sys
    from pathlib import Path

    scripts = str(Path(__file__).resolve().parents[2] / 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import labkit

    return labkit


def validate_aa_image_set(aa_image_set, aa: bool) -> str:
    """The A/A image set to use: ``go`` (default) or ``java``.

    ``aa_image_set`` None means the default. A value given without ``--aa``
    is refused, as is a value other than go or java.
    """
    if aa_image_set is None:
        return DEFAULT_AA_IMAGE_SET
    if RULES['aa_image_set_mode']:
        if not aa:
            raise ValueError('--aa-image-set needs --aa')
        if aa_image_set not in AA_IMAGE_SETS:
            raise ValueError(f'--aa-image-set must be go or java, got {aa_image_set!r}')
    return aa_image_set


def measurement_parameters(warmup_seconds: float) -> dict[str, Any]:
    """The parameters passed to perfkit and compared with prereg.json.

    They are a run.json's ``parameters`` without ``label``, ``pairs`` and
    ``first``, so every run of a measurement (A/A or Go against Java, any
    attempt) carries the same value for the same warm-up.
    """
    full = _parameters('', 1, '', warmup_seconds)
    return {key: value for key, value in full.items() if key not in ATTEMPT_PARAMETER_KEYS}


def prereg_digest(path) -> str:
    """SHA-256 of prereg.json's bytes, as perfkit computes it."""
    import hashlib
    from pathlib import Path

    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def attempt_kind(aa: bool) -> str:
    """perfkit attempt kind. A/A is ``aa``; Go against Java is ``go-vs-java``."""
    if aa and RULES['aa_sides']:
        return 'aa'
    return 'go-vs-java'


def _aa_side(aa_image_set: str) -> str:
    if RULES['aa_image_set']:
        return aa_image_set
    # Removed rule: A/A always drives the Go image set.
    return 'go'


def image_set_for(side: str, aa: bool, aa_image_set: str = DEFAULT_AA_IMAGE_SET) -> str:
    """Image set recorded on the run. Both A/A halves use ``aa_image_set`` (default go)."""
    if aa and RULES['aa_sides']:
        return _aa_side(aa_image_set)
    return side


def perfkit_side(side: str, aa: bool, aa_image_set: str = DEFAULT_AA_IMAGE_SET) -> str:
    """``run_measurement`` side. A/A drives ``aa_image_set`` (default go) on both halves."""
    if aa and RULES['aa_sides']:
        return _aa_side(aa_image_set)
    return side


def make_run_label(label: str, pair: int, side: str) -> str:
    """Per-run compose suffix ``<label>-p<k>-<side>`` in lower case.

    Examples: ``p4-2-aa1-p0-a``, ``p4-2-gj1-p0-go``.
    """
    text = f'{label}-p{pair}-{side}'
    if RULES['run_label']:
        text = text.lower()
        if _RUN_LABEL_RE.fullmatch(text) is None:
            raise ValueError(f'run label {text!r} is not a compose project suffix')
    return text


@dataclass
class CommandRecord:
    device_id: str
    command_id: str = ''
    row_key: str = ''
    mono_submit_start: float | None = None
    mono_submit_response: float | None = None
    mono_succeeded: float | None = None
    # When the row's outcome was seen: the SUCCEEDED or other terminal poll,
    # the end of the poll loop for a timeout, the submit's return or exception.
    mono_end: float | None = None
    wall_submit_start_ns: int | None = None
    wall_submit_response_ns: int | None = None
    since_readiness_s: float | None = None
    since_started_at_s: dict[str, float] = field(default_factory=dict)
    final_status: str = ''
    failure_kind: str | None = None
    created_at_us: int | None = None
    routed_at_us: int | None = None
    updated_at_us: int | None = None
    client_submit_to_succeeded_s: float | None = None
    created_to_routed_us: int | None = None
    routed_to_succeeded_us: int | None = None
    created_to_succeeded_us: int | None = None


@dataclass
class WorkloadResult:
    counted: list[CommandRecord]
    time_warmup_commands: int = 0
    fixed_warmup_commands: int = 0
    warmup_failures: int = 0
    # Seconds since readiness when the time-based warm-up ended (every device
    # had stopped); at least W unless the warm-up rule is removed.
    warmup_end_since_readiness_s: float | None = None
    time_warmup_commands_per_device: dict[str, int] = field(default_factory=dict)


def warmup_record(result: 'WorkloadResult') -> dict[str, Any] | None:
    """The run.json ``warmup`` object for one workload result."""
    if not RULES['record_warmup']:
        return None
    return {
        'time_warmup_commands': int(result.time_warmup_commands),
        'time_warmup_commands_per_device': {
            str(name): int(count) for name, count in sorted(result.time_warmup_commands_per_device.items())
        },
        'fixed_warmup_commands': int(result.fixed_warmup_commands),
        'warmup_failures': int(result.warmup_failures),
        'warmup_end_since_readiness_s': result.warmup_end_since_readiness_s,
    }


# Fields each completed run.json records about the limits and cpusets of its
# stack: the values read from the running containers (``limits``,
# ``cpusets``) and perfkit's plan and overrides for the run.
RUN_CONFIG_FIELDS = ('limits', 'cpusets', 'cpuset_plan', 'overrides', 'override_sha256')


@dataclass(frozen=True)
class Violation:
    row_id: str
    reason: str


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile, scripts/verify-docker-lab.py:275-276.

    ``values`` is the ranked sample only. Failures are not inserted here:
    they have no latency, so run_statistics counts them and leaves them out
    of this list. This function does not treat a missing latency as zero.
    """
    ordered = sorted(values)
    if RULES['nearest_rank']:
        index = max(0, math.ceil(len(ordered) * p) - 1)
    else:
        # Removed rule: truncate toward zero instead of nearest rank.
        index = min(len(ordered) - 1, int(len(ordered) * p))
    return ordered[index]


def _latency_values(rows: Sequence[CommandRecord], name: str) -> list[float]:
    values: list[float] = []
    for row in rows:
        value = getattr(row, name)
        if value is not None:
            values.append(value)
        elif row.failure_kind and not RULES['exclude_failures_from_rank']:
            # Removed rule: a failure with no latency is ranked as zero.
            values.append(0)
    return values


def run_statistics(rows: Sequence[CommandRecord]) -> dict[str, Any]:
    """Per-run counts and nearest-rank percentiles of each derived timing.

    ``commands`` is the denominator: every counted row, failures included.
    ``failures`` counts rows with a failure_kind (submit_failed,
    terminal_status, or timeout). ``timeouts`` is the subset whose
    failure_kind is timeout, so a timeout is in ``commands``, ``failures``,
    and ``timeouts``.

    Percentile inputs are the derived latencies that exist. A failure has
    empty derived fields, so it is counted and not ranked: it is not inserted
    as zero, as a gap, or as +inf. A succeeded command missing one service
    timestamp is omitted from that timing's percentile only and stays in
    ``commands``. Units: client_submit_to_succeeded_s is monotonic seconds;
    the three service timings are integer microseconds.
    """
    timings = {}
    for name in DERIVED_FIELDS:
        values = _latency_values(rows, name)
        if values:
            timings[name] = {
                'ranked': len(values),
                'unit': 'seconds' if name.endswith('_s') else 'microseconds',
                'p50': percentile(values, 0.50),
                'p95': percentile(values, 0.95),
                'p99': percentile(values, 0.99),
            }
        else:
            timings[name] = {
                'ranked': 0,
                'unit': 'seconds' if name.endswith('_s') else 'microseconds',
                'p50': None,
                'p95': None,
                'p99': None,
            }
    return {
        'commands': len(rows),
        'failures': sum(1 for row in rows if row.failure_kind),
        'timeouts': sum(1 for row in rows if row.failure_kind == FAILURE_TIMEOUT),
        'timings': timings,
    }


def summarize_side(groups: Sequence[Sequence[CommandRecord]]) -> dict[str, Any]:
    """Per side: median of the per-run percentiles, and pooled percentiles.

    The median matches scripts/verify-docker-lab.py:314 (statistics.median of
    the per-run figures). Pooled percentiles rank every derived latency from
    every run of the side together. Failure and timeout counts are sums.
    The command denominator is the sum of the per-run denominators, failures
    included. Failures are not ranked; see run_statistics.
    """
    per_run = [run_statistics(rows) for rows in groups]
    pooled_rows = [row for rows in groups for row in rows]
    pooled = run_statistics(pooled_rows)
    medians: dict[str, Any] = {}
    for name in DERIVED_FIELDS:
        for quantile in ('p50', 'p95', 'p99'):
            samples = [
                item['timings'][name][quantile]
                for item in per_run
                if item['timings'][name][quantile] is not None
            ]
            key = f'{name}.{quantile}'
            medians[key] = statistics.median(samples) if samples else None
    return {
        'runs': len(groups),
        'commands': sum(item['commands'] for item in per_run),
        'failures': sum(item['failures'] for item in per_run),
        'timeouts': sum(item['timeouts'] for item in per_run),
        'median_of_per_run': medians,
        'pooled': pooled['timings'],
    }


def service_timestamp_query(command_id: str) -> str:
    """One SQL statement for one counted command's service timestamps.

    The first routed_at is the row with the smallest attempt number, not the
    smallest routed_at timestamp. Attempt numbers are allocated as
    MAX(attempt)+1 at insert, so the smallest number is the first attempt the
    dispatcher created. MIN(routed_at) would follow a backward clock step onto
    a later attempt.

    Times are microseconds since the Unix epoch, taken from the timestamptz
    values the services stored (their own clocks). updated_at is selected only
    when the command row is SUCCEEDED; otherwise that column is null.
    PostgreSQL's now() is not used.
    """
    aggregate = 'MIN' if RULES['first_attempt'] else 'MAX'
    command = canonical_uuid(command_id)
    return (
        "SELECT (EXTRACT(EPOCH FROM c.created_at)*1000000)::bigint,"
        " CASE WHEN c.status='SUCCEEDED'"
        " THEN (EXTRACT(EPOCH FROM c.updated_at)*1000000)::bigint END,"
        " (EXTRACT(EPOCH FROM a.routed_at)*1000000)::bigint"
        " FROM commands c"
        " LEFT JOIN command_attempts a ON a.command_id=c.command_id"
        f" AND a.attempt=(SELECT {aggregate}(attempt) FROM command_attempts"
        f" WHERE command_id=c.command_id)"
        f" WHERE c.command_id='{command}'"
    )


def service_timestamps_query(command_ids: Sequence[str]) -> str:
    """One SQL statement for the service timestamps of every given command.

    The same columns as ``service_timestamp_query``, with the command id in
    front, so the counted phase needs a single ``psql`` call after its last
    command instead of one between commands.
    """
    aggregate = 'MIN' if RULES['first_attempt'] else 'MAX'
    ids = ','.join(f"'{canonical_uuid(command_id)}'" for command_id in command_ids)
    return (
        "SELECT c.command_id::text,"
        " (EXTRACT(EPOCH FROM c.created_at)*1000000)::bigint,"
        " CASE WHEN c.status='SUCCEEDED'"
        " THEN (EXTRACT(EPOCH FROM c.updated_at)*1000000)::bigint END,"
        " (EXTRACT(EPOCH FROM a.routed_at)*1000000)::bigint"
        " FROM commands c"
        " LEFT JOIN command_attempts a ON a.command_id=c.command_id"
        f" AND a.attempt=(SELECT {aggregate}(attempt) FROM command_attempts"
        f" WHERE command_id=c.command_id)"
        f" WHERE c.command_id IN ({ids})"
    )


def parse_service_timestamps(text: str) -> tuple[int | None, int | None, int | None]:
    """Parse one ``psql -At`` row: created_us|updated_us|routed_us."""
    stripped = (text or '').strip()
    if not stripped:
        return (None, None, None)
    parts = stripped.splitlines()[0].split('|')
    if len(parts) != 3:
        raise ValueError(f'service timestamp row must have 3 columns, got {text!r}')

    def cell(value: str) -> int | None:
        value = value.strip()
        if value == '':
            return None
        return int(value)

    return cell(parts[0]), cell(parts[1]), cell(parts[2])


def derive(record: CommandRecord) -> CommandRecord:
    """Fill derived timings. Failures keep the row and get empty derived fields.

    client submit-to-SUCCEEDED is the runner's monotonic clock.
    created-to-routed, routed-to-SUCCEEDED and created-to-SUCCEEDED are
    differences of the stored microsecond timestamps (the first two cross
    processes).
    """
    if record.failure_kind and RULES['failure_empty_derived']:
        record.client_submit_to_succeeded_s = None
        record.created_to_routed_us = None
        record.routed_to_succeeded_us = None
        record.created_to_succeeded_us = None
        return record
    if record.mono_succeeded is not None and record.mono_submit_start is not None:
        record.client_submit_to_succeeded_s = record.mono_succeeded - record.mono_submit_start
    else:
        record.client_submit_to_succeeded_s = None
    if record.created_at_us is not None and record.routed_at_us is not None:
        record.created_to_routed_us = record.routed_at_us - record.created_at_us
    else:
        record.created_to_routed_us = None
    if record.routed_at_us is not None and record.updated_at_us is not None:
        record.routed_to_succeeded_us = record.updated_at_us - record.routed_at_us
    else:
        record.routed_to_succeeded_us = None
    if record.created_at_us is not None and record.updated_at_us is not None:
        record.created_to_succeeded_us = record.updated_at_us - record.created_at_us
    else:
        record.created_to_succeeded_us = None
    return record


def attach_service_timestamps(record: CommandRecord, sql: Callable[[str], str]) -> CommandRecord:
    """Read one command's service timestamps and derive timings."""
    if not record.command_id or record.failure_kind == FAILURE_SUBMIT:
        return derive(record)
    created, updated, routed = parse_service_timestamps(sql(service_timestamp_query(record.command_id)))
    record.created_at_us = created
    record.routed_at_us = routed
    if record.final_status == TERMINAL_SUCCESS and not record.failure_kind:
        record.updated_at_us = updated
    else:
        record.updated_at_us = None
    return derive(record)


def attach_service_timestamps_batch(
    records: Sequence[CommandRecord], sql: Callable[[str], str],
) -> list[CommandRecord]:
    """Read the service timestamps of every record with one query, then derive.

    Called once after the counted phase, so no database read sits between two
    commands of a device (the frozen workload has none). A record whose
    command has no row keeps empty service timestamps, as with the per-command
    query.
    """
    wanted = [r for r in records if r.command_id and r.failure_kind != FAILURE_SUBMIT]
    rows: dict[str, str] = {}
    if wanted:
        text = sql(service_timestamps_query([r.command_id for r in wanted]))
        for line in (text or '').splitlines():
            if not line.strip():
                continue
            command_id, _bar, rest = line.partition('|')
            rows[canonical_uuid(command_id.strip())] = rest
    wanted_ids = {id(r) for r in wanted}
    for record in records:
        if id(record) in wanted_ids:
            line = rows.get(canonical_uuid(record.command_id), '')
            attach_service_timestamps(record, lambda _query, line=line: line)
        else:
            derive(record)
    return list(records)


def _row_id(record: CommandRecord) -> str:
    return record.row_key or record.command_id or record.device_id


def check_warmup(rows: Sequence[CommandRecord], warmup_seconds: float) -> list[Violation]:
    """Counted commands submitted earlier than W after readiness fail the run."""
    if not RULES['warmup_window']:
        return []
    violations = []
    for row in rows:
        if row.since_readiness_s is None or row.since_readiness_s < warmup_seconds:
            seen = row.since_readiness_s
            violations.append(Violation(
                _row_id(row),
                f'counted command submitted {seen} s after readiness, warm-up is {warmup_seconds} s',
            ))
    return violations


def check_created_bracket(rows: Sequence[CommandRecord]) -> list[Violation]:
    """created_at must lie in [wall submit start - 1 ms, wall submit response + 1 ms]."""
    if not RULES['created_bracket']:
        return []
    violations = []
    for row in rows:
        if row.created_at_us is None:
            continue
        if row.wall_submit_start_ns is None or row.wall_submit_response_ns is None:
            violations.append(Violation(_row_id(row), 'created_at present but wall-clock submit times are missing'))
            continue
        lower = row.wall_submit_start_ns // 1000 - BRACKET_TOLERANCE_US
        upper = row.wall_submit_response_ns // 1000 + BRACKET_TOLERANCE_US
        if row.created_at_us < lower or row.created_at_us > upper:
            violations.append(Violation(
                _row_id(row),
                f'created_at {row.created_at_us} us outside [{lower}, {upper}] us',
            ))
    return violations


def check_timestamp_order(rows: Sequence[CommandRecord]) -> list[Violation]:
    """For succeeded commands, created_at <= routed_at <= updated_at, 1 ms tolerance."""
    if not RULES['timestamp_order']:
        return []
    violations = []
    for row in rows:
        if row.failure_kind or row.final_status != TERMINAL_SUCCESS:
            continue
        if row.created_at_us is None or row.routed_at_us is None or row.updated_at_us is None:
            violations.append(Violation(_row_id(row), 'succeeded command is missing a service timestamp'))
            continue
        if row.routed_at_us < row.created_at_us - BRACKET_TOLERANCE_US:
            violations.append(Violation(
                _row_id(row),
                f'routed_at {row.routed_at_us} us precedes created_at {row.created_at_us} us by more than 1 ms',
            ))
        elif row.updated_at_us < row.routed_at_us - BRACKET_TOLERANCE_US:
            violations.append(Violation(
                _row_id(row),
                f'updated_at {row.updated_at_us} us precedes routed_at {row.routed_at_us} us by more than 1 ms',
            ))
    return violations


def check_rows(rows: Sequence[CommandRecord], warmup_seconds: float) -> dict[str, list[Violation]]:
    """The three scope-1a/3 checks. Callers decide pass or fail from the lists."""
    return {
        'warmup': check_warmup(rows, warmup_seconds),
        'created_at_bracket': check_created_bracket(rows),
        'timestamp_order': check_timestamp_order(rows),
    }


def _csv_fieldnames() -> list[str]:
    fields = list(CSV_FIELDS)
    if not RULES['csv_all_fields']:
        fields = [name for name in fields if name != 'failure_kind']
    return fields


def _encode_cell(name: str, value: Any) -> str:
    if value is None:
        return ''
    if name == 'since_started_at_s':
        encoded = {key: repr(value[key]) for key in sorted(value)}
        return json.dumps(encoded, sort_keys=True)
    if name in _FLOAT_FIELDS:
        return repr(float(value))
    if name in _INT_FIELDS:
        return str(int(value))
    return str(value)


def _decode_cell(name: str, text: str) -> Any:
    if name == 'failure_kind':
        return text or None
    if name in ('row_key', 'device_id', 'command_id', 'final_status'):
        return text
    if text == '':
        return None
    if name == 'since_started_at_s':
        raw = json.loads(text)
        return {key: float(raw[key]) for key in raw}
    if name in _FLOAT_FIELDS:
        return float(text)
    if name in _INT_FIELDS:
        return int(text)
    return text


def write_csv(path: str, rows: Sequence[CommandRecord]) -> None:
    """One gzip CSV (compress level 1) with a header naming every field."""
    fieldnames = _csv_fieldnames()
    with gzip.open(path, 'wt', compresslevel=1, newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator='\n')
        writer.writeheader()
        for row in rows:
            payload = {name: _encode_cell(name, getattr(row, name)) for name in fieldnames}
            writer.writerow(payload)


def read_csv(path: str) -> list[CommandRecord]:
    """Load a gzip CSV written by write_csv."""
    with gzip.open(path, 'rt', newline='', encoding='utf-8') as handle:
        reader = csv.DictReader(handle)
        records = []
        for raw in reader:
            data = {name: _decode_cell(name, raw.get(name, '')) for name in CSV_FIELDS}
            records.append(CommandRecord(**data))
        return records


def _parameters(label: str, pairs: int, first: str, warmup_seconds: float) -> dict[str, Any]:
    return {
        'label': label,
        'pairs': pairs,
        'first': first,
        'warmup_seconds': warmup_seconds,
        'devices': list(DEVICE_IDS),
        'warmup_commands_per_device': WARMUP_COMMANDS_PER_DEVICE,
        'counted_commands_per_device': COUNTED_COMMANDS_PER_DEVICE,
        'poll_interval_seconds': POLL_INTERVAL_SECONDS,
        'command_timeout_seconds': COMMAND_TIMEOUT_SECONDS,
        'command_type': COMMAND_TYPE,
        'payload': dict(PAYLOAD),
        'delivery_policy': DELIVERY_POLICY,
        'expires_in_seconds': int(COMMAND_EXPIRES_IN.total_seconds()),
    }


def _identity(
    *,
    pair: int,
    side: str,
    order: Sequence[str],
    position: int,
    first: str,
    label: str,
    pairs: int,
    warmup_seconds: float,
) -> dict[str, Any]:
    rules_all_on, rule_names = rules_record()
    return {
        'label': label,
        'parameters': _parameters(label, pairs, first, warmup_seconds),
        'pair': pair,
        'side': side,
        'order': list(order),
        'position': position,
        'first': first,
        'rules_all_on': rules_all_on,
        'rules': rule_names,
    }


def _optional_run_fields(
    meta: dict[str, Any],
    *,
    run_label: str | None,
    kind: str | None,
    image_set: str | None,
    addresses: Mapping[str, str] | None,
    perf_attempt: str | None,
    image_ids: Mapping[str, str] | None,
    runner_cpus: Sequence[int] | None,
    resources: Mapping[str, Any] | None,
    warmup: Mapping[str, Any] | None = None,
    run_config: Mapping[str, Any] | None = None,
    cause: str | None = None,
    prereg: Mapping[str, Any] | None = None,
) -> None:
    if prereg is not None and RULES['prereg_recorded']:
        for name in PREREG_RUN_FIELDS:
            if prereg.get(name) is not None:
                meta[name] = prereg[name]
    if cause is not None:
        meta['cause'] = cause
    if warmup is not None:
        meta['warmup'] = dict(warmup)
    if run_config is not None and RULES['record_limits']:
        for name in RUN_CONFIG_FIELDS:
            if name in run_config:
                meta[name] = run_config[name]
    if run_label is not None:
        meta['run_label'] = run_label
    if kind is not None:
        meta['kind'] = kind
    if image_set is not None:
        meta['image_set'] = image_set
    if addresses is not None:
        meta['addresses'] = dict(addresses)
    if perf_attempt is not None:
        meta['perf_attempt'] = perf_attempt
    if image_ids is not None:
        meta['image_ids'] = dict(image_ids)
    if runner_cpus is not None and RULES['runner_cpus']:
        meta['runner_cpus'] = [int(cpu) for cpu in runner_cpus]
    if resources is not None:
        meta['resources'] = resources


def write_run_outputs(
    directory,
    *,
    pair: int,
    side: str,
    order: Sequence[str],
    position: int,
    first: str,
    label: str,
    pairs: int,
    warmup_seconds: float,
    device_side_image_ids: Mapping[str, str],
    rows: Sequence[CommandRecord],
    run_label: str | None = None,
    kind: str | None = None,
    image_set: str | None = None,
    addresses: Mapping[str, str] | None = None,
    perf_attempt: str | None = None,
    image_ids: Mapping[str, str] | None = None,
    runner_cpus: Sequence[int] | None = None,
    resources: Mapping[str, Any] | None = None,
    verdict: str = 'completed',
    warmup: Mapping[str, Any] | None = None,
    run_config: Mapping[str, Any] | None = None,
    cause: str | None = None,
    prereg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write ``pair-NN-side.csv.gz`` and ``pair-NN-side.run.json``.

    A run whose workload finished but whose resource summary failed is written
    here too, with ``verdict`` failed and a ``cause``, so its counted rows stay
    in the evidence.
    """
    from pathlib import Path

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stem = f'pair-{pair:02d}-{side}'
    csv_name = stem + '.csv.gz'
    json_name = stem + '.run.json'
    write_csv(str(directory / csv_name), rows)
    meta = _identity(
        pair=pair, side=side, order=order, position=position, first=first,
        label=label, pairs=pairs, warmup_seconds=warmup_seconds,
    )
    meta['verdict'] = verdict
    meta['device_side_image_ids'] = dict(device_side_image_ids)
    meta['timings_summary'] = run_statistics(rows)
    meta['csv'] = csv_name
    _optional_run_fields(
        meta,
        run_label=run_label,
        kind=kind,
        image_set=image_set,
        addresses=addresses,
        perf_attempt=perf_attempt,
        image_ids=image_ids,
        runner_cpus=runner_cpus,
        resources=resources,
        warmup=warmup,
        run_config=run_config,
        cause=cause,
        prereg=prereg,
    )
    text = json.dumps(meta, indent=2, sort_keys=True) + '\n'
    (directory / json_name).write_text(text, encoding='utf-8')
    return meta


def run_config_of(stack: Any) -> dict[str, Any] | None:
    """``RUN_CONFIG_FIELDS`` read from the stack, or None when it has none of them."""
    if stack is None:
        return None
    found = {name: getattr(stack, name) for name in RUN_CONFIG_FIELDS if hasattr(stack, name)}
    return found or None


def write_failed_run(
    directory,
    *,
    pair: int,
    side: str,
    order: Sequence[str],
    position: int,
    first: str,
    label: str,
    pairs: int,
    warmup_seconds: float,
    run_label: str,
    cause: str,
    kind: str | None = None,
    image_set: str | None = None,
    runner_cpus: Sequence[int] | None = None,
    prereg: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a run.json for a side that did not finish. There is no CSV."""
    from pathlib import Path

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    meta = _identity(
        pair=pair, side=side, order=order, position=position, first=first,
        label=label, pairs=pairs, warmup_seconds=warmup_seconds,
    )
    meta['verdict'] = 'failed'
    meta['cause'] = cause
    meta['run_label'] = run_label
    _optional_run_fields(
        meta,
        run_label=None,
        kind=kind,
        image_set=image_set,
        addresses=None,
        perf_attempt=None,
        image_ids=None,
        runner_cpus=runner_cpus,
        resources=None,
        prereg=prereg,
    )
    json_name = f'pair-{pair:02d}-{side}.run.json'
    text = json.dumps(meta, indent=2, sort_keys=True) + '\n'
    (directory / json_name).write_text(text, encoding='utf-8')
    return meta


def load_run(json_path) -> dict[str, Any]:
    """Load one run.json and the gzip CSV it names."""
    from pathlib import Path

    path = Path(json_path)
    meta = json.loads(path.read_text(encoding='utf-8'))
    rows = read_csv(str(path.parent / meta['csv']))
    return {'meta': meta, 'rows': rows}


class DeviceSideMismatch(Exception):
    """The two sides of a pair do not have the same device-side image ids."""


def require_same_device_side(left: Mapping[str, str], right: Mapping[str, str]) -> None:
    """Raise when the device-side image ids of the two sides differ."""
    if not RULES['device_images']:
        return
    if dict(left) != dict(right):
        raise DeviceSideMismatch(f'device-side image ids differ: {dict(left)!r} vs {dict(right)!r}')


def _cause_text(error: BaseException) -> str:
    text = str(error).strip()
    if text:
        return text
    return type(error).__name__


def _recorded_digest(value) -> str | None:
    if isinstance(value, str) and len(value) == 64 and all(ch in '0123456789abcdef' for ch in value):
        return value
    return None


def _fresh_perf_dir(root, run_label):
    """``<root>/build/perf/<run_label>`` when it does not exist yet, else None.

    perfkit writes a run's attempt record there; only a directory created by
    the run about to start is read back after a failure.
    """
    if root is None:
        return None
    from pathlib import Path

    candidate = Path(root) / 'build' / 'perf' / run_label
    if candidate.exists() or candidate.is_symlink():
        return None
    return candidate


def _failed_prereg(planned_only, stack, perf_dir) -> dict[str, Any] | None:
    """The prereg fields of a run whose ``run_side`` raised.

    The planned digest, plus the ``prereg_sha256`` perfkit recorded for the
    run's perf attempt when it can be known: from the stack when the workload
    started, else from ``perf_dir/run.json`` (``perf_dir`` is only given when
    the directory did not exist before the run started).
    """
    if planned_only is None:
        return None
    fields = dict(planned_only)
    recorded = _recorded_digest(getattr(stack, 'prereg_sha256', None)) if stack is not None else None
    if recorded is None and perf_dir is not None:
        from pathlib import Path

        try:
            document = json.loads((Path(perf_dir) / 'run.json').read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError):
            document = None
        if isinstance(document, dict):
            recorded = _recorded_digest(document.get('prereg_sha256'))
    if recorded is not None:
        fields['prereg_sha256'] = recorded
    return fields


def _record_failed_run(
    out,
    *,
    pair: int,
    side: str,
    order: Sequence[str],
    position: int,
    first: str,
    label: str,
    pairs: int,
    warmup_seconds: float,
    run_label: str,
    cause: str,
    kind: str,
    image_set: str,
    runner_cpus: Sequence[int] | None,
    prereg: Mapping[str, Any] | None = None,
) -> None:
    """Keep a failed side in the attempt, unless that rule is removed."""
    if not RULES['keep_failed_run']:
        return
    write_failed_run(
        out,
        pair=pair,
        side=side,
        order=order,
        position=position,
        first=first,
        label=label,
        pairs=pairs,
        warmup_seconds=warmup_seconds,
        run_label=run_label,
        cause=cause,
        kind=kind,
        image_set=image_set,
        runner_cpus=runner_cpus,
        prereg=prereg,
    )


def run_attempt(
    *,
    pairs: int,
    first: str,
    warmup_seconds: float,
    out,
    label: str,
    run_side: Callable[[str, str, Callable[[Stack], WorkloadResult]], WorkloadResult],
    drive: Callable[..., WorkloadResult] | None = None,
    aa: bool = False,
    root=None,
    runner_cpus: Sequence[int] | None = None,
    prereg=None,
    aa_image_set: str | None = None,
    java_kind: str | None = None,
) -> list[dict[str, Any]]:
    """Run pairs of sides. ``run_side(side, run_label, body)`` returns what ``body`` returned.

    With ``prereg`` (a path to prereg.json), the attempt reads the file's
    SHA-256 once before pair 0 and calls ``run_side(side, run_label, body,
    planned_digest=<digest>)``; perfkit refuses a run whose prereg.json no
    longer has that digest when the run starts. Every run.json records that
    digest as ``prereg_planned_sha256``, and records its perf attempt's
    ``prereg_sha256`` whenever that is known: always for a run that reached
    its workload (completed or failed), and for a run refused or failed
    before its workload when perfkit wrote the attempt's record below
    ``<root>/build/perf/<run label>/`` in this call. Without ``prereg`` the
    call and the run.json fields are as before.

    ``aa_image_set`` (``go`` or ``java``, A/A only, default go) is the image
    set both A/A halves drive and record.

    ``body(stack)`` runs the workload while that side's stack is up. A side
    that raises is written with ``verdict`` failed and a cause (no CSV), and
    the attempt stops. A side whose workload returned but whose resource
    summary fails (sampler files missing or not covering the counted window)
    is written with its CSV, ``verdict`` failed and the cause, and the attempt
    stops: its counted rows stay in the evidence. Device-side image
    ids are compared after both sides of a pair have completed.
    """
    require_rules_on()
    validate_warmup_seconds(warmup_seconds)
    validate_first(first, aa or java_kind is not None)
    aa_set = validate_aa_image_set(aa_image_set, aa)
    if pairs < 1:
        raise ValueError('pairs must be >= 1')
    planned = None
    side_kwargs: dict[str, Any] = {}
    if prereg is not None:
        # Read once, before pair 0: a prereg.json changed after this point
        # refuses every later run before its stack is built.
        planned = prereg_digest(prereg)
        if RULES['prereg_planned_digest']:
            side_kwargs['planned_digest'] = planned
    planned_only = None if planned is None else {'prereg_planned_sha256': planned}
    drive = drive or run_workload
    from pathlib import Path

    import resources

    out_dir = Path(out)
    out_dir.mkdir(parents=True, exist_ok=True)
    kind = java_kind or attempt_kind(aa)
    written: list[dict[str, Any]] = []
    for k in range(pairs):
        order = pair_order(k, first)
        images: dict[str, Mapping[str, str]] = {}
        for position, side in enumerate(order):
            run_label = make_run_label(label, k, side)
            image_set = "java" if java_kind else image_set_for(side, aa, aa_set)
            captured: dict[str, Any] = {}

            if java_kind:
                side_kwargs['pair'] = k

            def body(stack, captured=captured):
                captured['stack'] = stack
                return drive(stack, warmup_seconds=warmup_seconds)

            perf_dir = None if planned_only is None else _fresh_perf_dir(root, run_label)
            try:
                result = run_side(side, run_label, body, **side_kwargs)
            except Exception as error:
                _record_failed_run(
                    out_dir,
                    pair=k, side=side, order=order, position=position, first=first,
                    label=label, pairs=pairs, warmup_seconds=warmup_seconds,
                    run_label=run_label, cause=_cause_text(error), kind=kind,
                    image_set=image_set, runner_cpus=runner_cpus,
                    prereg=_failed_prereg(planned_only, captured.get('stack'), perf_dir),
                )
                raise
            stack = captured.get('stack')
            side_images = dict(getattr(stack, 'device_side_image_ids', {}) or {})
            perf_attempt = getattr(stack, 'perf_attempt', None) if stack is not None else None
            addresses = getattr(stack, 'addresses', None) if stack is not None else None
            service_image_ids = getattr(stack, 'image_ids', None) if stack is not None else None
            run_cpus = getattr(stack, 'runner_cpus', None) if stack is not None else None
            if run_cpus is None:
                run_cpus = runner_cpus
            resource_summary = None
            run_config = run_config_of(stack)
            warmup = warmup_record(result)
            prereg_fields = None
            if planned_only is not None:
                prereg_fields = dict(planned_only)
                recorded = getattr(stack, 'prereg_sha256', None) if stack is not None else None
                if recorded is not None:
                    prereg_fields['prereg_sha256'] = recorded
            common = dict(
                pair=k,
                side=side,
                order=order,
                position=position,
                first=first,
                label=label,
                pairs=pairs,
                warmup_seconds=warmup_seconds,
                device_side_image_ids=side_images,
                rows=result.counted,
                run_label=run_label,
                kind=kind,
                image_set=image_set,
                addresses=None if addresses is None else dict(addresses),
                perf_attempt=None if perf_attempt is None else str(perf_attempt),
                image_ids=None if service_image_ids is None else dict(service_image_ids),
                runner_cpus=run_cpus,
                warmup=warmup,
                run_config=run_config,
                prereg=prereg_fields,
            )
            if perf_attempt:
                if root is None:
                    cause = 'perf_attempt is set and root is not'
                    _record_failed_run(
                        out_dir,
                        pair=k, side=side, order=order, position=position, first=first,
                        label=label, pairs=pairs, warmup_seconds=warmup_seconds,
                        run_label=run_label, cause=cause, kind=kind,
                        image_set=image_set, runner_cpus=runner_cpus, prereg=prereg_fields,
                    )
                    raise RunFailed(cause)
                sampler_dir = Path(root) / str(perf_attempt) / 'samplers'
                try:
                    resource_summary = resources.load_sampler_summary(sampler_dir, result.counted)
                except Exception as error:
                    if isinstance(error, resources.SamplerFileError) and not RULES['sampler_required']:
                        resource_summary = None
                    else:
                        cause = _cause_text(error)
                        if RULES['keep_rows_on_resource_error']:
                            # The workload finished: its counted rows, failures
                            # included, stay in the attempt with the cause.
                            written.append(write_run_outputs(
                                out_dir, verdict='failed', cause=cause, **common,
                            ))
                        else:
                            # Removed rule: the run is written without its rows.
                            _record_failed_run(
                                out_dir,
                                pair=k, side=side, order=order, position=position, first=first,
                                label=label, pairs=pairs, warmup_seconds=warmup_seconds,
                                run_label=run_label, cause=cause, kind=kind,
                                image_set=image_set, runner_cpus=runner_cpus, prereg=prereg_fields,
                            )
                        raise
            images[side] = side_images
            written.append(write_run_outputs(out_dir, resources=resource_summary, **common))
        require_same_device_side(images[order[0]], images[order[1]])
    return written


def _since_started(stack: Stack, wall_ns: int) -> dict[str, float]:
    started = {}
    for name, value in stack.started_at.items():
        started[name] = (wall_ns - parse_started_at(value)) / 1_000_000_000
    return started


def _status_of(body: Any) -> str | None:
    if isinstance(body, dict):
        status = body.get('status')
        if isinstance(status, str):
            return status
    return None


def _poll_interval() -> float:
    if RULES['poll_interval']:
        return POLL_INTERVAL_SECONDS
    return 0.5


def run_workload(
    stack: Stack,
    *,
    warmup_seconds: float = DEFAULT_WARMUP_SECONDS,
    clock: Clock | None = None,
    http: Http | None = None,
    command_timeout_seconds: float | None = None,
    device_ids: Sequence[str] | None = None,
    warmup_commands: int | None = None,
    counted_commands: int | None = None,
    online_timeout_seconds: float = ONLINE_TIMEOUT_SECONDS,
    online_poll_seconds: float = ONLINE_POLL_SECONDS,
) -> WorkloadResult:
    """Drive the closed loop against ``stack``.

    Waits until the devices are ONLINE, runs the time-based warm-up until W
    seconds after readiness (not counted; each device submits one command
    after another until W, the devices in parallel), then one fixed warm-up of 4 and one
    counted phase of 25, matching performance(). Each of those phases acquires
    leases the way workload() does at its start. Devices run in parallel; each
    device is sequential.

    A command that does not reach SUCCEEDED within the timeout, that ends in
    another terminal status, or whose submit fails, is a failure row. The
    frozen script raises (scripts/verify-docker-lab.py:122-132); this
    instrument records the row and continues.
    """
    require_rules_on()
    validate_warmup_seconds(warmup_seconds)
    clock = clock or SystemClock()
    http = http or default_http
    devices = tuple(device_ids) if device_ids is not None else DEVICE_IDS
    warmup_n = WARMUP_COMMANDS_PER_DEVICE if warmup_commands is None else warmup_commands
    counted_n = COUNTED_COMMANDS_PER_DEVICE if counted_commands is None else counted_commands
    timeout = COMMAND_TIMEOUT_SECONDS if command_timeout_seconds is None else command_timeout_seconds
    interval = _poll_interval()
    _wait_online(stack, http, clock, devices, online_timeout_seconds, online_poll_seconds)

    counted: list[CommandRecord] = []
    time_warmup_commands = 0
    fixed_warmup_commands = 0
    warmup_failures = 0
    per_device: dict[str, int] = {device: 0 for device in devices}

    with ThreadPoolExecutor(max_workers=max(1, len(devices))) as pool:
        if clock.monotonic() - stack.readiness_monotonic < warmup_seconds:
            leases = _acquire_leases(stack, http, devices)
            if RULES['warmup_per_device']:
                warm_rows = _time_warmup(
                    pool, stack, http, clock, devices, leases, warmup_seconds, timeout, interval,
                )
            else:
                # Removed rule: lock-step rounds, one command per device per round.
                warm_rows = []
                while clock.monotonic() - stack.readiness_monotonic < warmup_seconds:
                    warm_rows.extend(_run_round(
                        pool, stack, http, clock, devices, leases, 1, timeout, interval, counted_phase=False,
                    ))
            for row in warm_rows:
                time_warmup_commands += 1
                per_device[row.device_id] = per_device.get(row.device_id, 0) + 1
                if row.failure_kind:
                    warmup_failures += 1
                if not RULES['time_warmup_uncounted']:
                    if row.failure_kind and not RULES['keep_failures']:
                        continue
                    counted.append(row)
        warmup_end = clock.monotonic() - stack.readiness_monotonic
        fixed_rows, fixed_failures = _phase(
            pool, stack, http, clock, devices, warmup_n, timeout, interval, counted_phase=False,
        )
        fixed_warmup_commands = warmup_n * len(devices)
        warmup_failures += fixed_failures
        if not RULES['fixed_warmup_uncounted']:
            for row in fixed_rows:
                if row.failure_kind and not RULES['keep_failures']:
                    continue
                counted.append(row)
        counted_rows, _ignored = _phase(
            pool, stack, http, clock, devices, counted_n, timeout, interval, counted_phase=True,
        )
        if RULES['timestamps_after_phase']:
            attach_service_timestamps_batch(counted_rows, stack.sql)
        for row in counted_rows:
            if row.failure_kind and not RULES['keep_failures']:
                continue
            counted.append(row)
    return WorkloadResult(
        counted=counted,
        time_warmup_commands=time_warmup_commands,
        fixed_warmup_commands=fixed_warmup_commands,
        warmup_failures=warmup_failures,
        warmup_end_since_readiness_s=warmup_end,
        time_warmup_commands_per_device=per_device,
    )


def _wait_online(stack, http, clock, devices, timeout_seconds, poll_seconds) -> None:
    deadline = clock.monotonic() + timeout_seconds
    last = None
    while True:
        try:
            if _devices_online(http, stack.control_api_url, devices):
                return
        except (OSError, ValueError, KeyError, TypeError) as error:
            last = str(error)
        if clock.monotonic() >= deadline:
            raise TimeoutError(f'devices did not become ONLINE: {last}')
        clock.sleep(poll_seconds)


def _devices_online(http, base, devices) -> bool:
    # scripts/verify-docker-lab.py:100-102
    code, result = http(base, DEVICES_PATH, None, OPERATOR_TOKEN, 3)
    if code != 200 or not isinstance(result, dict):
        return False
    online = {item['device_id'] for item in result['devices'] if item['state'] == 'ONLINE'}
    return set(devices) <= online


def _acquire_leases(stack: Stack, http: Http, devices: Sequence[str]) -> dict[str, str]:
    # scripts/verify-docker-lab.py:105-111, called at the start of workload().
    leases = {}
    for device in devices:
        code, result = http(
            stack.control_api_url, LEASE_ACQUIRE_PATH, {'device_id': device}, OPERATOR_TOKEN, 3,
        )
        if code not in (200, 201) or not isinstance(result, dict) or 'lease_id' not in result:
            raise RuntimeError(f'lease acquire failed for {device}: {(code, result)!r}')
        lease_id = result['lease_id']
        stack.sql(LEASE_SQL.format(lease_id=canonical_uuid(lease_id)))
        leases[device] = lease_id
    return leases


def _phase(pool, stack, http, clock, devices, count, timeout, interval, counted_phase: bool):
    if count < 0:
        raise ValueError('command count must be >= 0')
    leases = _acquire_leases(stack, http, devices)
    rows = _run_round(pool, stack, http, clock, devices, leases, count, timeout, interval, counted_phase)
    failures = sum(1 for row in rows if row.failure_kind)
    return rows, failures


def _time_warmup(pool, stack, http, clock, devices, leases, warmup_seconds, timeout, interval):
    """Each device submits commands one after another until W after readiness.

    The devices run in parallel and independently, as in the counted phase; a
    device stops after the first command it finishes at or after W.
    """
    def worker(device: str) -> list[CommandRecord]:
        rows = []
        index = 0
        while clock.monotonic() - stack.readiness_monotonic < warmup_seconds:
            rows.append(_one_command(
                stack, http, clock, device, leases[device], index, timeout, interval, False,
            ))
            index += 1
        return rows

    grouped = pool.map(worker, devices)
    return [row for rows in grouped for row in rows]


def _run_round(pool, stack, http, clock, devices, leases, count, timeout, interval, counted_phase: bool):
    def worker(device: str) -> list[CommandRecord]:
        rows = []
        for index in range(count):
            record = _one_command(
                stack, http, clock, device, leases[device], index, timeout, interval, counted_phase,
            )
            rows.append(record)
        return rows

    if count == 0:
        return []
    grouped = pool.map(worker, devices)
    return [row for rows in grouped for row in rows]


def _one_command(stack, http, clock, device, lease_id, index, timeout, interval, counted_phase: bool) -> CommandRecord:
    expires_at = (clock.utcnow() + COMMAND_EXPIRES_IN).isoformat()
    request = {
        'device_id': device,
        'lease_id': lease_id,
        'idempotency_key': str(uuid.uuid4()),
        'command_type': COMMAND_TYPE,
        'payload': dict(PAYLOAD),
        'delivery_policy': DELIVERY_POLICY,
        'expires_at': expires_at,
    }
    # The client timing starts here; the times since readiness and since each
    # StartedAt are computed from these two readings after the submit returns.
    start_mono = clock.monotonic()
    start_wall = clock.wall_ns()
    try:
        code, body = http(stack.control_api_url, COMMANDS_PATH, request, OPERATOR_TOKEN, 3)
    except Exception:  # noqa: BLE001 — a failed submit is a recorded failure, not a crash
        end_mono = clock.monotonic()
        end_wall = clock.wall_ns()
        since_ready = start_mono - stack.readiness_monotonic
        since_started = _since_started(stack, start_wall)
        record = _base_record(
            device, '', index, start_mono, end_mono, start_wall, end_wall, since_ready, since_started,
        )
        record.final_status = ''
        record.failure_kind = FAILURE_SUBMIT
        record.row_key = f'{device}:submit_failed:{index}'
        record.mono_end = end_mono
        return derive(record)
    end_mono = clock.monotonic()
    end_wall = clock.wall_ns()
    since_ready = start_mono - stack.readiness_monotonic
    since_started = _since_started(stack, start_wall)
    command_id = body.get('command_id') if isinstance(body, dict) else None
    if not (200 <= code < 300) or not isinstance(command_id, str) or command_id == '':
        record = _base_record(
            device, command_id or '', index, start_mono, end_mono, start_wall, end_wall,
            since_ready, since_started,
        )
        record.failure_kind = FAILURE_SUBMIT
        record.row_key = command_id or f'{device}:submit_failed:{index}'
        record.mono_end = end_mono
        return derive(record)
    succeeded_at, final_status, failure, seen_at = _poll(
        stack, http, clock, command_id, timeout, interval,
    )
    record = _base_record(
        device, command_id, index, start_mono, end_mono, start_wall, end_wall, since_ready, since_started,
    )
    record.mono_succeeded = succeeded_at
    record.mono_end = seen_at
    record.final_status = final_status
    record.failure_kind = failure
    record.row_key = command_id
    if counted_phase and not RULES['timestamps_after_phase']:
        # Removed rule: a database read between two commands of one device.
        attach_service_timestamps(record, stack.sql)
    else:
        derive(record)
    return record


def _base_record(
    device, command_id, index, start_mono, end_mono, start_wall, end_wall, since_ready, since_started,
) -> CommandRecord:
    return CommandRecord(
        device_id=device,
        command_id=command_id,
        row_key=command_id or f'{device}:submit_failed:{index}',
        mono_submit_start=start_mono,
        mono_submit_response=end_mono,
        wall_submit_start_ns=start_wall,
        wall_submit_response_ns=end_wall,
        since_readiness_s=since_ready,
        since_started_at_s=since_started,
    )


def _poll(stack, http, clock, command_id, timeout, interval):
    """Poll GET until a terminal status or the per-command limit.

    The frozen completed() (scripts/verify-docker-lab.py:122-132) starts its
    deadline when polling begins, after submit has returned, and raises on a
    non-SUCCEEDED terminal status or on timeout. Those outcomes are returned
    here as failure kinds so the command stays in the rows.

    Returns ``(succeeded_at, status, failure_kind, seen_at)``. ``seen_at`` is
    the monotonic time the outcome was known: the poll that saw the terminal
    status, or the end of the loop for a timeout.
    """
    deadline = clock.monotonic() + timeout
    last_status = ''
    while clock.monotonic() < deadline:
        try:
            code, body = http(
                stack.control_api_url, COMMAND_PATH_PREFIX + command_id, None, OPERATOR_TOKEN, 3,
            )
        except Exception:  # noqa: BLE001 — a poll error keeps the command in the loop until the limit
            clock.sleep(interval)
            continue
        status = _status_of(body)
        if status:
            last_status = status
        if code == 200 and status == TERMINAL_SUCCESS:
            seen = clock.monotonic()
            return seen, status, None, seen
        if code == 200 and status in TERMINAL_FAILURES:
            return None, status, FAILURE_TERMINAL, clock.monotonic()
        clock.sleep(interval)
    return None, last_status, FAILURE_TIMEOUT, clock.monotonic()


@dataclass
class SharedTagEvidence:
    """Image ids of the shared lab tags before the retag, during the block, and after restore."""

    before: dict[str, str | None]
    during: dict[str, str | None]
    after: dict[str, str | None] | None = None


class SharedTagRestoreError(Exception):
    """One or more shared-tag restore steps failed. Other tags were still attempted."""

    def __init__(self, errors: list[tuple[str, BaseException]]):
        self.errors = errors
        detail = '; '.join(f'{tag}: {error}' for tag, error in errors)
        super().__init__(detail)


def _image_id(docker: Callable[[Sequence[str]], str], tag: str) -> str | None:
    try:
        output = docker(['docker', 'image', 'inspect', '--format', '{{.Id}}', tag])
    except Exception:  # noqa: BLE001 — a missing tag is recorded as absence
        return None
    text = (output or '').strip()
    return text or None


def _restore_tags(docker, before: Mapping[str, str | None]) -> list[tuple[str, BaseException]]:
    if not RULES['shared_tag_restore']:
        return []
    errors: list[tuple[str, BaseException]] = []
    for tag, old in before.items():
        try:
            if old is None:
                if _image_id(docker, tag) is None:
                    continue
                if RULES['shared_tag_untag_missing']:
                    # Untag only. Never ``docker rmi <image id>``.
                    docker(['docker', 'rmi', tag])
                else:
                    current = _image_id(docker, tag)
                    docker(['docker', 'rmi', current if current is not None else tag])
            else:
                docker(['docker', 'tag', old, tag])
        except Exception as error:  # noqa: BLE001 — keep going so one failure does not skip the rest
            errors.append((tag, error))
            if not RULES['shared_tag_restore_continue']:
                break
    return errors


@contextmanager
def shared_tag_guard(docker: Callable[[Sequence[str]], str], retag_to: Mapping[str, str], tags: Sequence[str] = SHARED_TAGS):
    """Retag shared lab tags for a differential run and restore them on every exit.

    ``docker`` receives an argv beginning with ``docker``. Mutating commands
    are ``docker tag <id> <tag>`` and, for a tag that was absent on entry,
    ``docker rmi <tag>``. An image is never removed by id.

    Restores on a normal return, on an exception, and on KeyboardInterrupt
    (``finally`` runs for BaseException). If one restore step fails, the
    others are still attempted and SharedTagRestoreError is raised afterwards.

    The yielded SharedTagEvidence has before and during set immediately, and
    after set before the block finishes (including when the body raised).
    """
    tag_list = tuple(tags)
    missing = [tag for tag in tag_list if tag not in retag_to]
    if missing:
        raise ValueError(f'retag map is missing {missing}')
    before = {tag: _image_id(docker, tag) for tag in tag_list}
    evidence = SharedTagEvidence(before=before, during={}, after=None)
    try:
        for tag in tag_list:
            docker(['docker', 'tag', retag_to[tag], tag])
        evidence.during = {tag: _image_id(docker, tag) for tag in tag_list}
        yield evidence
    finally:
        errors = _restore_tags(docker, before)
        evidence.after = {tag: _image_id(docker, tag) for tag in tag_list}
        if errors:
            raise SharedTagRestoreError(errors)


def write_shared_tag_evidence(path, evidence: SharedTagEvidence) -> None:
    """Write ``shared-tags.json`` in the shape the checker reads.

    The object has ``before``, ``during``, and ``after``. Each of ``before``
    and ``during`` is an object from tag name to image id, or null when that
    tag had no image. ``after`` has the same shape, or is null when restore
    has not been recorded. Tag names are sorted.
    """
    from pathlib import Path

    def side(mapping):
        if mapping is None:
            return None
        return {tag: mapping[tag] for tag in sorted(mapping)}

    payload = {
        'before': side(dict(evidence.before)),
        'during': side(dict(evidence.during)),
        'after': side(None if evidence.after is None else dict(evidence.after)),
    }
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def compare_shared_tags(before: Mapping[str, str | None], after: Mapping[str, str | None]) -> list[dict[str, Any]]:
    """Report tags whose after id is not the before id, including absence."""
    if not RULES['compare_tags']:
        return []
    names = list(before)
    for tag in after:
        if tag not in before:
            names.append(tag)
    diffs = []
    for tag in names:
        left = before.get(tag)
        right = after.get(tag)
        if left != right:
            diffs.append({'tag': tag, 'before': left, 'after': right})
    return diffs
