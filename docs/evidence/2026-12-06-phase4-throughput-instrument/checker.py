"""Evidence checks for one loadgen run directory.

The count identity (also stated on CommandTracker) is

    submitted == received + timeouts + receipt_less_failures

received is a receipt latency. timeouts were not received before the deadline.
receipt_less_failures are accepted submissions that are neither (a duplicate command id, or a receipt whose
latency is negative or above the histogram maximum). Errors by kind are not a term in the identity. HTTP
failures are not submissions. A non-SUCCEEDED terminal status is an error by kind on a command that was
received.

check_run returns the malformed-run problems followed by each beyond-the-instrument item prefixed with
"beyond the instrument: ". An empty list means the run passes both. A void run is a malformed-run
problem. Self-saturation stays a separate list on CheckResult.beyond_instrument. main prints the same
lines and exits 1 when the combined list is not empty.

check_connection_file reads conn.csv. A steady-window sum that is not the session count is a problem
(one TCP connection per session), as is a missing gateway in a sampling second, a -1 count, an empty
window, or a missing file when parameters.conn_csv_required is true. REST throughput skips that check.
Idle and REST throughput do not submit clock probes.
"""

from __future__ import annotations

import base64
import calendar
import json
import math
import re
import struct
import sys
import zlib
from dataclasses import dataclass, field
from pathlib import Path

V2_COOKIE_BASE = 0x1C849303
V2_COMPRESSED_COOKIE_BASE = 0x1C849304
HEADER_BYTES = 40

LAG_LIMIT_US = 5_000
CPU_LIMIT_NUM = 70
CPU_LIMIT_DEN = 100
GC_PAUSE_LIMIT_MS = 50
CLOCK_BRACKET_NS = 1_000_000

# RFC 3339: Z or ±HH:MM, and 0 to 9 fractional digits. The fraction is not optional-group empty.
_INSTANT_RE = re.compile(
    r"(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})"
)


@dataclass
class CheckResult:
    problems: list[str] = field(default_factory=list)
    beyond_instrument: list[str] = field(default_factory=list)

    def ok(self) -> bool:
        return not self.problems and not self.beyond_instrument


class Histogram:
    """Integer HdrHistogram with the same bucket arithmetic as org.HdrHistogram.AbstractHistogram."""

    def __init__(self, lowest: int, highest: int, sigfigs: int):
        self.lowest = lowest
        self.highest = highest
        self.sigfigs = sigfigs
        self.unit_magnitude = int(math.log(lowest) / math.log(2))
        largest = 2 * (10 ** sigfigs)
        magnitude = (largest - 1).bit_length()
        self.sub_bucket_half_magnitude = magnitude - 1
        self.sub_bucket_count = 1 << magnitude
        self.sub_bucket_half = self.sub_bucket_count // 2
        self.sub_bucket_mask = (self.sub_bucket_count - 1) << self.unit_magnitude
        self.leading_zero_base = 64 - self.unit_magnitude - magnitude
        self.counts: dict[int, int] = {}
        self.total = 0

    def _bucket_index(self, value: int) -> int:
        masked = value | self.sub_bucket_mask
        leading = 64 if masked == 0 else 64 - masked.bit_length()
        return self.leading_zero_base - leading

    def _value_from_index(self, index: int) -> int:
        bucket = (index >> self.sub_bucket_half_magnitude) - 1
        sub = (index & (self.sub_bucket_half - 1)) + self.sub_bucket_half
        if bucket < 0:
            sub -= self.sub_bucket_half
            bucket = 0
        return sub << (bucket + self.unit_magnitude)

    def highest_equivalent(self, value: int) -> int:
        bucket = self._bucket_index(value)
        sub = value >> (bucket + self.unit_magnitude)
        lowest = sub << (bucket + self.unit_magnitude)
        return lowest + (1 << (self.unit_magnitude + bucket)) - 1

    def lowest_equivalent(self, value: int) -> int:
        bucket = self._bucket_index(value)
        sub = value >> (bucket + self.unit_magnitude)
        return sub << (bucket + self.unit_magnitude)

    def add_at(self, index: int, count: int) -> None:
        if count:
            self.counts[index] = self.counts.get(index, 0) + count
            self.total += count

    def add(self, other: "Histogram") -> "Histogram":
        merged = Histogram(self.lowest, self.highest, self.sigfigs)
        for index, count in self.counts.items():
            merged.add_at(index, count)
        for index, count in other.counts.items():
            merged.add_at(index, count)
        return merged

    def max_value(self) -> int:
        if not self.counts:
            return 0
        return self.highest_equivalent(self._value_from_index(max(self.counts)))

    def value_at_percentile(self, percentile: float) -> int:
        if self.total == 0:
            return 0
        requested = min(max(math.nextafter(percentile, -math.inf), 0.0), 100.0)
        count_at = max(math.ceil((requested * self.total) / 100.0), 1)
        running = 0
        for index in sorted(self.counts):
            running += self.counts[index]
            if running >= count_at:
                value = self._value_from_index(index)
                if percentile == 0.0:
                    return self.lowest_equivalent(value)
                return self.highest_equivalent(value)
        return 0


@dataclass
class Interval:
    start_sec: float
    length_sec: float
    histogram: Histogram


def _cookie_base(cookie: int) -> int:
    return cookie & ~0xF0


def _zigzag_long(data: bytes, index: int) -> tuple[int, int]:
    def take(at: int) -> tuple[int, int]:
        raw = data[at]
        signed = raw - 256 if raw >= 128 else raw
        return signed, at + 1

    value = 0
    v, index = take(index)
    value |= v & 0x7F
    shift = 7
    while v & 0x80:
        v, index = take(index)
        if shift == 56:
            value |= (v & 0xFFFFFFFFFFFFFFFF) << 56
            break
        value |= (v & 0x7F) << shift
        shift += 7
    value &= 0xFFFFFFFFFFFFFFFF
    decoded = (value >> 1) ^ -(value & 1)
    return decoded, index


def decode_compressed(blob: bytes) -> Histogram:
    """Decode one base64-decoded V2 compressed histogram payload."""
    if len(blob) < 8:
        raise ValueError("compressed histogram is shorter than its header")
    cookie, length = struct.unpack(">ii", blob[:8])
    if _cookie_base(cookie) != V2_COMPRESSED_COOKIE_BASE:
        raise ValueError(f"compressed cookie {cookie:#x}")
    if length < 0 or 8 + length > len(blob):
        raise ValueError("compressed length is outside the buffer")
    raw = zlib.decompress(blob[8:8 + length])
    if len(raw) < HEADER_BYTES:
        raise ValueError("uncompressed histogram is shorter than its header")
    header_cookie, payload_len, normalizing, sigfigs, lowest, highest, ratio = struct.unpack(
        ">iiiiqqd", raw[:HEADER_BYTES])
    if _cookie_base(header_cookie) != V2_COOKIE_BASE:
        raise ValueError(f"histogram cookie {header_cookie:#x}")
    if normalizing != 0:
        raise ValueError("normalizingIndexOffset is not 0")
    if ratio != 1.0:
        raise ValueError("integerToDoubleValueConversionRatio is not 1")
    if payload_len < 0 or HEADER_BYTES + payload_len > len(raw):
        raise ValueError("payload length is outside the uncompressed buffer")
    histogram = Histogram(lowest, highest, sigfigs)
    payload = raw[HEADER_BYTES:HEADER_BYTES + payload_len]
    index = 0
    dst = 0
    while index < len(payload):
        count, index = _zigzag_long(payload, index)
        if count < 0:
            dst += -count
        else:
            histogram.add_at(dst, count)
            dst += 1
    return histogram


def read_hlog(path: Path) -> list[Interval]:
    """Parse the log lines loadgen writes. Interval start is seconds since t0."""
    intervals: list[Interval] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line or line.startswith("#") or line.startswith('"'):
            continue
        parts = line.split(",")
        if len(parts) != 4:
            raise ValueError(f"{path.name}:{line_no}: expected 4 fields")
        start = float(parts[0])
        length = float(parts[1])
        histogram = decode_compressed(base64.b64decode(parts[3]))
        intervals.append(Interval(start, length, histogram))
    return intervals


def merge_window(intervals: list[Interval], warmup_seconds: int, steady: bool) -> Histogram:
    merged: Histogram | None = None
    for interval in intervals:
        in_warmup = interval.start_sec < warmup_seconds
        if steady == in_warmup:
            continue
        merged = interval.histogram if merged is None else merged.add(interval.histogram)
    if merged is None:
        return Histogram(1, 60_000_000, 3)
    return merged


def figures(histogram: Histogram) -> dict[str, int | None]:
    if histogram.total == 0:
        return {"count": 0, "p50": None, "p90": None, "p99": None, "p99.9": None, "max": None}
    return {
        "count": histogram.total,
        "p50": histogram.value_at_percentile(50),
        "p90": histogram.value_at_percentile(90),
        "p99": histogram.value_at_percentile(99),
        "p99.9": histogram.value_at_percentile(99.9),
        "max": histogram.max_value(),
    }


def _as_int(node, name: str) -> int:
    if isinstance(node, bool) or not isinstance(node, int):
        raise ValueError(f"{name} is not an integer")
    return node


def load_summary(run_dir: Path) -> dict:
    path = run_dir / "summary.json"
    if not path.is_file():
        raise FileNotFoundError("summary.json")
    return json.loads(path.read_text(encoding="utf-8"))


def check_interval_coverage(run_dir: Path) -> list[str]:
    """Every series is contiguous 1 s intervals starting at 0."""
    problems = []
    for name in ("receipt.hlog", "ack.hlog", "lag.hlog"):
        path = run_dir / name
        if not path.is_file():
            problems.append(f"{name}: missing")
            continue
        try:
            intervals = read_hlog(path)
        except (OSError, ValueError) as exc:
            problems.append(f"{name}: {exc}")
            continue
        if not intervals:
            problems.append(f"{name}: no intervals")
            continue
        starts = [interval.start_sec for interval in intervals]
        last = int(round(max(starts)))
        expected = [float(k) for k in range(last + 1)]
        if [round(start, 3) for start in starts] != expected:
            problems.append(f"{name}: intervals are not contiguous from 0 through {last}")
        for interval in intervals:
            if abs(interval.length_sec - 1.0) > 1e-9:
                problems.append(f"{name}: interval at {interval.start_sec} is not 1 s")
                break
    return problems


def check_window_figures(run_dir: Path, summary: dict | None = None) -> list[str]:
    """Recompute count and every percentile from the intended-time logs."""
    problems = []
    if summary is None:
        try:
            summary = load_summary(run_dir)
        except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
            return [f"summary.json: {exc}"]
    try:
        warmup = int(summary["parameters"]["warmup_seconds"])
    except (KeyError, TypeError, ValueError):
        return ["summary.json: parameters.warmup_seconds is missing"]
    series = (
        ("receipt.hlog", "windows", "warmup", "receipt"),
        ("receipt.hlog", "windows", "steady", "receipt"),
        ("ack.hlog", "windows", "warmup", "ack"),
        ("ack.hlog", "windows", "steady", "ack"),
        ("lag.hlog", "sender_lag", "warmup", None),
        ("lag.hlog", "sender_lag", "steady", None),
    )
    loaded: dict[str, list[Interval]] = {}
    for name, *_rest in series:
        if name in loaded:
            continue
        path = run_dir / name
        if not path.is_file():
            problems.append(f"{name}: missing")
            loaded[name] = []
            continue
        try:
            loaded[name] = read_hlog(path)
        except (OSError, ValueError) as exc:
            problems.append(f"{name}: {exc}")
            loaded[name] = []
    for name, group, window, leaf in series:
        if not loaded.get(name):
            continue
        histogram = merge_window(loaded[name], warmup, steady=(window == "steady"))
        got = figures(histogram)
        try:
            node = summary[group][window] if leaf is None else summary[group][window][leaf]
        except (KeyError, TypeError):
            problems.append(f"summary.json: missing {group}.{window}" + ("" if leaf is None else f".{leaf}"))
            continue
        label = f"{name}: {window}" + ("" if leaf is None else f" {leaf}")
        for key in ("count", "p50", "p90", "p99", "p99.9", "max"):
            expected = node.get(key) if isinstance(node, dict) else None
            if expected is not None and not isinstance(expected, bool):
                expected = int(expected)
            if got[key] != expected:
                problems.append(f"{label} {key} is {got[key]}, summary.json has {expected}")
    return problems


def _window_counts(summary: dict, window: str) -> dict | None:
    node = ((summary.get("windows") or {}).get(window) or {}).get("counts")
    return node if isinstance(node, dict) else None


def check_window_counts(summary: dict) -> list[str]:
    """Warm-up and steady counts add up to the totals; each window keeps submitted == received + timeouts + less.

    Required in open-loop mode (contract item 3: counts for each window). A command's outcome is in the window of
    its intended send time, so a window's receipts are the receipt histogram count of that window.
    """
    warm = _window_counts(summary, "warmup")
    steady = _window_counts(summary, "steady")
    if warm is None and steady is None and _mode(summary) != "open-loop":
        return []
    if warm is None or steady is None:
        return ["summary.json: windows.warmup.counts and windows.steady.counts are required"]
    counts = summary.get("counts") or {}
    problems = []
    try:
        for key in ("submitted", "timeouts", "receipt_less_failures"):
            total = _as_int(counts.get(key), key)
            parts = _as_int(warm.get(key), f"warmup {key}") + _as_int(steady.get(key), f"steady {key}")
            if total != parts:
                problems.append(f"summary.json: counts.{key} {total} != warm-up + steady {parts}")
    except ValueError as exc:
        return [f"summary.json: {exc}"]
    totals = counts.get("errors") if isinstance(counts.get("errors"), dict) else {}
    warm_errors = warm.get("errors") if isinstance(warm.get("errors"), dict) else None
    steady_errors = steady.get("errors") if isinstance(steady.get("errors"), dict) else None
    if warm_errors is None or steady_errors is None:
        problems.append("summary.json: a window's counts.errors is missing")
    else:
        for kind in sorted(set(totals) | set(warm_errors) | set(steady_errors)):
            values = (totals.get(kind, 0), warm_errors.get(kind, 0), steady_errors.get(kind, 0))
            if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in values):
                problems.append(f"summary.json: errors.{kind} is not a non-negative integer in every window")
                continue
            if values[0] != values[1] + values[2]:
                problems.append(
                    f"summary.json: errors.{kind} {values[0]} != warm-up {values[1]} + steady {values[2]}"
                )
    if _mode(summary) == "open-loop":
        for window, node in (("warmup", warm), ("steady", steady)):
            try:
                submitted = _as_int(node.get("submitted"), f"{window} submitted")
                timeouts = _as_int(node.get("timeouts"), f"{window} timeouts")
                less = _as_int(node.get("receipt_less_failures"), f"{window} receipt_less_failures")
                received = _as_int(summary["windows"][window]["receipt"]["count"], f"{window} receipt count")
            except (ValueError, KeyError, TypeError) as exc:
                problems.append(f"summary.json: {exc}")
                continue
            if submitted != received + timeouts + less:
                problems.append(
                    f"summary.json: {window} submitted {submitted} != received {received} + timeouts {timeouts}"
                    f" + receipt_less_failures {less}"
                )
    return problems


def check_grpc_details(summary: dict) -> list[str]:
    """setup.grpc_errors and grpc_status_details are written on every exit path; the status details of each phase
    add up to that phase's gRPC error counts."""
    details = summary.get("grpc_status_details")
    if details is None:
        return ["summary.json: grpc_status_details is missing"]
    if not isinstance(details, dict):
        return ["summary.json: grpc_status_details is not an object"]
    problems = []
    setup = (summary.get("setup") or {}).get("grpc_errors")
    counts = (summary.get("counts") or {}).get("errors") or {}
    phases = (
        ("setup", setup if isinstance(setup, dict) else None),
        ("measured", {k: v for k, v in counts.items() if str(k).startswith("grpc_")}),
    )
    for phase, errors in phases:
        listed = details.get(phase)
        if not isinstance(listed, dict) or errors is None:
            problems.append(f"summary.json: grpc_status_details.{phase} or its error counts are missing")
            continue
        values = list(listed.values()) + list(errors.values())
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in values):
            problems.append(f"summary.json: grpc_status_details.{phase} holds a value that is not a count")
            continue
        if sum(listed.values()) != sum(errors.values()):
            problems.append(
                f"summary.json: grpc_status_details.{phase} adds up to {sum(listed.values())}, "
                f"its gRPC errors to {sum(errors.values())}"
            )
    return problems


def check_counts(summary: dict) -> list[str]:
    """submitted == received + timeouts + receipt_less_failures. Errors are non-negative integers."""
    problems = []
    counts = summary.get("counts")
    if not isinstance(counts, dict):
        return ["summary.json: counts is missing"]
    try:
        submitted = _as_int(counts.get("submitted"), "submitted")
        received = _as_int(counts.get("received"), "received")
        timeouts = _as_int(counts.get("timeouts"), "timeouts")
        less = _as_int(counts.get("receipt_less_failures"), "receipt_less_failures")
    except ValueError as exc:
        return [f"summary.json: {exc}"]
    if submitted != received + timeouts + less:
        problems.append(
            "summary.json: submitted "
            f"{submitted} != received {received} + timeouts {timeouts} + receipt_less_failures {less}"
        )
    errors = counts.get("errors")
    if not isinstance(errors, dict):
        problems.append("summary.json: counts.errors is missing")
    else:
        for kind, value in errors.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                problems.append(f"summary.json: errors.{kind} is not a non-negative integer")
    problems.extend(check_window_counts(summary))
    problems.extend(check_grpc_details(summary))
    return problems


SERVICE_ACTIONS = ("oom", "kill", "die", "start", "restart")


def read_service_files(services_dir: Path | str) -> tuple[list[dict], dict]:
    """``services/events.jsonl`` (one container event of the attempt's compose project per line, from just before
    the loadgen started until it exited) and ``services/state.json`` (each service container's restart count and
    OOM flag afterwards). Raises ValueError when either is missing or malformed."""
    services_dir = Path(services_dir)
    events_path = services_dir / "events.jsonl"
    state_path = services_dir / "state.json"
    if not events_path.is_file() or not state_path.is_file():
        raise ValueError("services/events.jsonl or services/state.json is missing")
    events = []
    for number, line in enumerate(events_path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"services/events.jsonl line {number}: {exc}") from exc
        if (
            not isinstance(event, dict)
            or not isinstance(event.get("service"), str)
            or event.get("action") not in SERVICE_ACTIONS
            or isinstance(event.get("time_ns"), bool)
            or not isinstance(event.get("time_ns"), int)
        ):
            raise ValueError(f"services/events.jsonl line {number}: not a service event")
        events.append(event)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("services/state.json is not an object")
    for service, row in state.items():
        count = row.get("restart_count") if isinstance(row, dict) else None
        if isinstance(count, bool) or not isinstance(count, int) or count < 0 or not isinstance(row.get("oom_killed"), bool):
            raise ValueError(f"services/state.json: {service} has no restart_count and oom_killed")
    return events, state


def service_summary(events: list[dict], state: dict) -> dict:
    """Event counts by service and action, the services restarted (restart count above 0) and the services whose
    last exit was an OOM kill."""
    counts: dict[str, dict[str, int]] = {}
    for event in events:
        by_action = counts.setdefault(event["service"], {})
        by_action[event["action"]] = by_action.get(event["action"], 0) + 1
    return {
        "events": {service: dict(sorted(actions.items())) for service, actions in sorted(counts.items())},
        "restart_count": {service: row["restart_count"] for service, row in sorted(state.items()) if row["restart_count"] > 0},
        "oom_killed": sorted(service for service, row in state.items() if row["oom_killed"]),
    }


def service_note(summary: dict) -> str:
    """One line for the README: ``none``, or per service its event counts and restart count."""
    events = summary.get("events") or {}
    restarts = summary.get("restart_count") or {}
    oom = set(summary.get("oom_killed") or [])
    names = sorted(set(events) | set(restarts) | oom)
    if not names:
        return "none"
    parts = []
    for name in names:
        items = [f"{action} {count}" for action, count in (events.get(name) or {}).items()]
        if name in restarts:
            items.append(f"restart_count {restarts[name]}")
        if name in oom:
            items.append("last exit OOM-killed")
        parts.append(f"{name}: " + ", ".join(items))
    return "; ".join(parts)


def measured_window_reached(summary: dict) -> bool:
    """True when the loadgen recorded that the run reached its measured window (open loop: t0; REST: the clients
    started; idle: every session connected)."""
    return isinstance(summary, dict) and summary.get("measured_window") is True


# Opened by an open-loop run at t0 and written every second from then on, so they exist even when the loadgen never
# reached seal(), the only place summary.json and the intended-time logs are written.
OBSERVATION_LOGS = ("lag.obs.hlog", "receipt.obs.hlog")


def measured_window_state(run_dir: Path | str) -> tuple[str, str]:
    """Whether the run reached its measured window, from the files the loadgen left, and why.

    ``reached`` or ``not_reached``: summary.json's measured_window says so. Without a usable summary.json (the loadgen
    was killed at the wall-clock limit, crashed or ran out of memory before seal()), ``reached_unsealed`` when an
    open-loop observation-time log shows the run got to t0, otherwise ``unknown``: idle and REST runs leave nothing
    that dates the window before seal()."""
    run_dir = Path(run_dir)
    path = run_dir / "summary.json"
    summary = None
    if path.is_file():
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            summary = None
    value = summary.get("measured_window") if isinstance(summary, dict) else None
    if value is True:
        return "reached", "summary.json: measured_window true"
    if value is False:
        return "not_reached", "summary.json: measured_window false"
    if summary is None:
        missing = "summary.json is missing" if not path.is_file() else "summary.json is unreadable"
    else:
        missing = "summary.json has no measured_window"
    for name in OBSERVATION_LOGS:
        if (run_dir / name).is_file():
            return "reached_unsealed", f"{missing} although {name} shows the run reached t0"
    return "unknown", f"{missing}, so whether the run reached its measured window is unknown"


def instrument_verdict(state: str, beyond: bool) -> str:
    """within or beyond for a sealed run that reached its window; beyond for one that reached it and did not finish
    (a loadgen that dies or hangs inside its window has failed the instrument); not_reached; unknown."""
    if state == "reached":
        return "beyond" if beyond else "within"
    if state == "reached_unsealed":
        return "beyond"
    if state == "not_reached":
        return "not_reached"
    return "unknown"


def check_measured_window(summary: dict) -> list[str]:
    value = summary.get("measured_window")
    if not isinstance(value, bool):
        return ["summary.json: measured_window is missing"]
    if not value:
        return ["summary.json: the run ended before its measured window"]
    return []


def check_void(summary: dict) -> list[str]:
    if summary.get("void") is True:
        return ["summary.json: void: true"]
    return []


def parse_instant_ns(text: str) -> int:
    """Nanoseconds since the Unix epoch.

    Fractional seconds are 0 to 9 digits, padded on the right. A ``datetime`` parse keeps only
    microseconds, so a 9-digit instant would not equal the recorded nanosecond count.
    """
    if not isinstance(text, str):
        raise ValueError("instant is not a string")
    match = _INSTANT_RE.fullmatch(text)
    if match is None:
        raise ValueError("instant is not RFC 3339")
    year, month, day, hour, minute, second, frac, offset = match.groups()
    y, mo, d = int(year), int(month), int(day)
    h, mi, s = int(hour), int(minute), int(second)
    if not 1 <= mo <= 12 or not 1 <= d <= calendar.monthrange(y, mo)[1]:
        raise ValueError("instant date is not a real day")
    if not 0 <= h <= 23 or not 0 <= mi <= 59 or not 0 <= s <= 59:
        raise ValueError("instant time is out of range")
    epoch = calendar.timegm((y, mo, d, h, mi, s))
    frac_ns = int(frac) * 10 ** (9 - len(frac)) if frac else 0
    if offset == "Z":
        off_ns = 0
    else:
        sign = 1 if offset[0] == "+" else -1
        oh = int(offset[1:3])
        om = int(offset[4:6])
        if oh > 23 or om > 59:
            raise ValueError("instant offset is out of range")
        off_ns = sign * (oh * 3600 + om * 60) * 1_000_000_000
    return epoch * 1_000_000_000 + frac_ns - off_ns


def check_start(summary: dict) -> list[str]:
    problems = []
    checks = summary.get("start_checks")
    if not isinstance(checks, dict):
        return ["summary.json: start_checks is missing"]
    try:
        sessions = _as_int(checks.get("sessions"), "sessions")
        limit = _as_int(checks.get("open_file_limit"), "open_file_limit")
        width = _as_int(checks.get("ephemeral_width"), "ephemeral_width")
    except ValueError as exc:
        return [f"summary.json: {exc}"]
    required = 2 * sessions + 1024
    if limit < required:
        problems.append(f"summary.json: open_file_limit {limit} < 2*sessions+1024 ({required})")
    if width <= sessions:
        problems.append(f"summary.json: ephemeral_width {width} is not wider than sessions {sessions}")
    return problems


def check_sender_lag(run_dir: Path, summary: dict | None = None) -> list[str]:
    """Sender-lag p99.9 from lag.hlog must be below 5 ms in the warm-up window and in the steady window.

    Both windows are results (the warm-up window is reported apart from the steady state), so the limit holds in
    each; an empty warm-up window (warm-up 0) is not checked. Failures are beyond the instrument.
    """
    if summary is None:
        summary = load_summary(run_dir)
    path = run_dir / "lag.hlog"
    if not path.is_file():
        return ["lag.hlog: missing"]
    warmup = int(summary["parameters"]["warmup_seconds"])
    intervals = read_hlog(path)
    beyond = []
    steady = merge_window(intervals, warmup, steady=True)
    if steady.total == 0:
        return ["lag.hlog: steady window has no sender-lag samples"]
    warm = merge_window(intervals, warmup, steady=False)
    for name, histogram in (("warm-up", warm), ("steady", steady)):
        if histogram.total == 0:
            continue
        p999 = histogram.value_at_percentile(99.9)
        if p999 >= LAG_LIMIT_US:
            beyond.append(f"lag.hlog: {name} sender-lag p99.9 is {p999} us, which is not below 5 ms")
    return beyond


def _cpu_samples(path: Path) -> list[tuple[int, int]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    if not lines or lines[0] != "t_ns,process_cpu_ns":
        raise ValueError("cpu.csv header is not t_ns,process_cpu_ns")
    samples = []
    for line in lines[1:]:
        if not line:
            continue
        left, right = line.split(",")
        samples.append((int(left), int(right)))
    return samples


def check_cpu(run_dir: Path, summary: dict | None = None) -> tuple[list[str], list[str]]:
    """Returns (malformed problems, beyond-the-instrument problems). The limit is a strict 70% of the cpuset."""
    if summary is None:
        summary = load_summary(run_dir)
    path = run_dir / "cpu.csv"
    if not path.is_file():
        return ["cpu.csv: missing"], []
    try:
        samples = _cpu_samples(path)
        cpu = summary["process_cpu"]
        processors = _as_int(cpu.get("available_processors"), "available_processors")
        steady_from = cpu.get("steady_from_ns")
        if steady_from is not None:
            steady_from = _as_int(steady_from, "steady_from_ns")
        steady_until = cpu.get("steady_until_ns")
        if steady_until is not None:
            steady_until = _as_int(steady_until, "steady_until_ns")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return [f"cpu.csv: {exc}"], []
    if processors < 1:
        return ["summary.json: available_processors < 1"], []
    beyond = []
    for (t0, c0), (t1, c1) in zip(samples, samples[1:]):
        dt = t1 - t0
        dc = c1 - c0
        if dt <= 0 or c0 < 0 or c1 < 0:
            continue
        if steady_from is not None and t0 < steady_from:
            continue
        if steady_until is not None and t1 > steady_until:
            continue
        if dc * CPU_LIMIT_DEN >= dt * processors * CPU_LIMIT_NUM:
            beyond.append(
                "cpu.csv: steady CPU "
                f"{dc}/{dt * processors} is not below 70% of available_processors {processors}"
            )
            break
    return [], beyond


def _gc_path(run_dir: Path, summary: dict) -> Path | None:
    direct = run_dir / "gc.log"
    if direct.is_file():
        return direct
    recorded = None
    parameters = summary.get("parameters")
    if isinstance(parameters, dict):
        recorded = parameters.get("gc_log")
    if isinstance(recorded, str) and recorded:
        candidate = Path(recorded)
        if not candidate.is_absolute():
            candidate = run_dir / candidate
        if candidate.is_file():
            return candidate
    return None


def check_gc(run_dir: Path, summary: dict | None = None) -> list[str]:
    """JDK unified-logging Pause lines, and ZGC "Allocation Stall" lines (a thread stopped waiting for memory).

    A missing log, or any pause or stall above 50 ms, is beyond the instrument.
    """
    if summary is None:
        summary = load_summary(run_dir)
    path = _gc_path(run_dir, summary)
    if path is None:
        return ["gc.log: missing"]
    text = path.read_text(encoding="utf-8", errors="replace")
    problems = []
    for line in text.splitlines():
        stall = line.find("Allocation Stall")
        if stall >= 0:
            number = _pause_ms(line[stall + len("Allocation Stall"):])
            if number is not None and number > GC_PAUSE_LIMIT_MS:
                problems.append(f"{path.name}: allocation stall {number}ms is above 50 ms")
            continue
        marker = line.find("Pause")
        if marker < 0:
            continue
        if marker > 0 and (line[marker - 1].isalnum() or line[marker - 1] == "_"):
            continue
        rest = line[marker + len("Pause"):]
        if rest and (rest[0].isalnum() or rest[0] == "_"):
            continue
        number = _pause_ms(rest)
        if number is None:
            continue
        if number > GC_PAUSE_LIMIT_MS:
            problems.append(f"{path.name}: GC pause {number}ms is above 50 ms")
    return problems


def _pause_ms(rest: str) -> float | None:
    """The pause duration is the number immediately before the first 'ms' on the Pause line."""
    at = rest.find("ms")
    if at <= 0:
        return None
    end = at
    start = end
    while start > 0 and (rest[start - 1].isdigit() or rest[start - 1] == "."):
        start -= 1
    token = rest[start:end]
    if not token or token == "." or token.count(".") > 1:
        return None
    try:
        return float(token)
    except ValueError:
        return None


def check_connection_counts(samples: list[tuple[object, object]], sessions: int) -> list[str]:
    """Steady-window gateway connection samples. The caller passes the window. Every count must equal sessions.

    No file format: the samples are ``(t, count)`` pairs supplied by a later run.
    """
    problems = []
    if not isinstance(sessions, int) or isinstance(sessions, bool) or sessions < 1:
        problems.append("connection counts: sessions must be >= 1")
        return problems
    if not samples:
        return ["connection counts: no steady-window samples"]
    for sample in samples:
        t, count = sample
        if count != sessions:
            problems.append(f"connection counts: t={t} count={count} != sessions {sessions}")
    return problems


def _mode(summary: dict) -> str:
    mode = summary.get("mode")
    if mode in ("open-loop", "idle", "rest-throughput"):
        return mode
    return "open-loop"


def _conn_required(summary: dict) -> bool:
    parameters = summary.get("parameters")
    return isinstance(parameters, dict) and parameters.get("conn_csv_required") is True


def _session_count(summary: dict) -> int:
    parameters = summary.get("parameters")
    if isinstance(parameters, dict) and "devices" in parameters:
        return _as_int(parameters.get("devices"), "devices")
    checks = summary.get("start_checks")
    if isinstance(checks, dict) and "sessions" in checks:
        return _as_int(checks.get("sessions"), "sessions")
    raise ValueError("sessions is missing")


def check_connection_file(run_dir: Path | str, summary: dict) -> list[str]:
    """Steady-window ``conn.csv`` sums. One TCP connection per session, summed across gateways.

    Open-loop keeps rows with ``t_ns >= process_cpu.steady_from_ns``. Idle keeps rows after
    ``sessions_connected_ns`` (the monotonic time of the last session's first server hello).
    Both windows end before ``sessions_closing_ns`` (the monotonic time just before the loadgen
    closes its sessions), which is required when ``parameters.conn_csv_required`` is true. A row is
    kept only when its round's ``end_ns`` (after the round's last count) is before that mark.
    Rows in one sampling second are summed. REST throughput has no device-session count and is skipped.
    A missing file is a problem only when ``parameters.conn_csv_required`` is true, or when the file
    exists and cannot be read. A short sum, a missing gateway, a ``-1`` row, or an empty window is a
    problem, not beyond the instrument.
    """
    if _mode(summary) == "rest-throughput":
        return []
    run_dir = Path(run_dir)
    path = run_dir / "conn.csv"
    if not path.is_file():
        if _conn_required(summary):
            return ["conn.csv: missing"]
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        return [f"conn.csv: {exc}"]
    lines = text.splitlines()
    if not lines or lines[0] != "t_ns,gateway,count,end_ns":
        return ["conn.csv: header is not t_ns,gateway,count,end_ns"]
    problems = []
    rows = []
    for line in lines[1:]:
        if not line:
            continue
        parts = line.split(",")
        if len(parts) != 4:
            problems.append(f"conn.csv: row {line!r} does not have 4 fields")
            continue
        try:
            t_ns = int(parts[0])
            count = int(parts[2])
            end_ns = int(parts[3])
        except ValueError:
            problems.append(f"conn.csv: row {line!r} has a non-integer field")
            continue
        if end_ns < t_ns:
            problems.append(f"conn.csv: row {line!r} ends before it starts")
            continue
        gateway = parts[1]
        if count == -1:
            problems.append(f"conn.csv: count -1 at t_ns={t_ns} gateway={gateway}")
            continue
        rows.append((t_ns, gateway, count, end_ns))
    mode = _mode(summary)
    closing = summary.get("sessions_closing_ns")
    if closing is None and _conn_required(summary):
        return problems + ["conn.csv: sessions_closing_ns is missing"]
    try:
        end = None if closing is None else _as_int(closing, "sessions_closing_ns")
    except ValueError as exc:
        return problems + [f"conn.csv: {exc}"]
    try:
        if mode == "idle":
            mark = summary.get("sessions_connected_ns")
            if mark is None:
                return problems + ["conn.csv: sessions_connected_ns is missing"]
            mark = _as_int(mark, "sessions_connected_ns")

            def in_window(t_ns: int, end_ns: int, bound: int = mark) -> bool:
                return t_ns > bound and (end is None or end_ns < end)
        else:
            cpu = summary.get("process_cpu")
            if not isinstance(cpu, dict) or cpu.get("steady_from_ns") is None:
                return problems + ["conn.csv: steady_from_ns is missing"]
            mark = _as_int(cpu.get("steady_from_ns"), "steady_from_ns")

            def in_window(t_ns: int, end_ns: int, bound: int = mark) -> bool:
                return t_ns >= bound and (end is None or end_ns < end)
        sessions = _session_count(summary)
    except ValueError as exc:
        return problems + [f"conn.csv: {exc}"]
    if sessions < 1:
        return problems + [f"conn.csv: sessions {sessions} is not >= 1"]
    groups: dict[int, dict[str, int]] = {}
    for t_ns, gateway, count, end_ns in rows:
        if not in_window(t_ns, end_ns):
            continue
        second = t_ns // 1_000_000_000
        slot = groups.setdefault(second, {})
        if gateway in slot:
            problems.append(f"conn.csv: second {second} gateway {gateway} is duplicated")
            continue
        slot[gateway] = count
    if not groups:
        problems.append("conn.csv: no steady-window samples")
        return problems
    expected = set()
    for slot in groups.values():
        expected.update(slot)
    for second in sorted(groups):
        slot = groups[second]
        missing = sorted(expected - set(slot))
        if missing:
            problems.append(f"conn.csv: second {second} is missing gateway {missing[0]}")
        total = sum(slot.values())
        if total != sessions:
            problems.append(f"conn.csv: second {second} sum {total} != sessions {sessions}")
    return problems


def check_rest(run_dir: Path, summary: dict) -> list[str]:
    """Recompute REST throughput and latency from ``rest.hlog``."""
    path = run_dir / "rest.hlog"
    if not path.is_file():
        return ["rest.hlog: missing"]
    try:
        intervals = read_hlog(path)
    except (OSError, ValueError) as exc:
        return [f"rest.hlog: {exc}"]
    if not intervals:
        return ["rest.hlog: no intervals"]
    merged: Histogram | None = None
    elapsed = 0.0
    for interval in intervals:
        merged = interval.histogram if merged is None else merged.add(interval.histogram)
        elapsed = max(elapsed, interval.start_sec + interval.length_sec)
    got = figures(merged if merged is not None else Histogram(1, 60_000_000, 3))
    count = int(got["count"] or 0)
    rps = (count / elapsed) if elapsed > 0 else 0.0
    rest = summary.get("rest")
    if not isinstance(rest, dict):
        return ["summary.json: rest is missing"]
    problems = []
    latency = rest.get("latency")
    if not isinstance(latency, dict):
        problems.append("summary.json: rest.latency is missing")
    else:
        for key in ("count", "p50", "p90", "p99", "p99.9", "max"):
            expected = latency.get(key)
            if expected is not None and not isinstance(expected, bool):
                expected = int(expected)
            if got[key] != expected:
                problems.append(f"rest.hlog: latency {key} is {got[key]}, summary.json has {expected}")
    try:
        successes = _as_int(rest.get("successes"), "successes")
    except ValueError as exc:
        problems.append(f"summary.json: {exc}")
        successes = None
    if successes is not None and successes != count:
        problems.append(f"rest.hlog: successes is {count}, summary.json has {successes}")
    recorded = rest.get("requests_per_second")
    try:
        recorded_rps = float(recorded)
    except (TypeError, ValueError):
        problems.append(f"rest.hlog: requests_per_second is {rps}, summary.json has {recorded}")
        return problems
    if not math.isclose(recorded_rps, rps, rel_tol=1e-9, abs_tol=1e-6):
        problems.append(f"rest.hlog: requests_per_second is {rps}, summary.json has {recorded}")
    try:
        recorded_elapsed = float(rest.get("elapsed_seconds"))
    except (TypeError, ValueError):
        problems.append(f"rest.hlog: elapsed_seconds is {elapsed}, summary.json has {rest.get('elapsed_seconds')}")
    else:
        if not math.isclose(recorded_elapsed, elapsed, rel_tol=1e-9, abs_tol=1e-6):
            problems.append(f"rest.hlog: elapsed_seconds is {elapsed}, summary.json has {recorded_elapsed}")
    return problems


def check_clocks(summary: dict) -> list[str]:
    """Both phases, recomputed in integer nanoseconds, each inside the 1 ms bracket. Otherwise the run is void.

    Idle and REST throughput do not submit a probe, so they have no clock pair.
    """
    mode = summary.get("mode")
    if mode in ("idle", "rest-throughput"):
        return []
    problems = []
    checks = summary.get("clock_checks")
    if not isinstance(checks, list):
        return ["summary.json: clock_checks is missing; the run is void"]
    phases = [item.get("phase") for item in checks if isinstance(item, dict)]
    for phase in ("start", "end"):
        if phase not in phases:
            problems.append(f"summary.json: clock check {phase} is missing; the run is void")
    for item in checks:
        if not isinstance(item, dict):
            problems.append("summary.json: clock check is not an object; the run is void")
            continue
        phase = item.get("phase")
        try:
            start = parse_instant_ns(item["submit_start"])
            end = parse_instant_ns(item["submit_end"])
            created = parse_instant_ns(item["created_at"])
            recorded_start = _as_int(item.get("created_minus_start_ns"), "created_minus_start_ns")
            recorded_end = _as_int(item.get("end_minus_created_ns"), "end_minus_created_ns")
        except (KeyError, TypeError, ValueError):
            problems.append(f"summary.json: clock check {phase} cannot be recomputed; the run is void")
            continue
        created_minus_start = created - start
        end_minus_created = end - created
        inside = (start - CLOCK_BRACKET_NS) <= created <= (end + CLOCK_BRACKET_NS)
        differs = created_minus_start != recorded_start or end_minus_created != recorded_end
        if inside and not differs:
            continue
        parts = []
        if not inside:
            parts.append(
                "created_at outside [submit_start \u2212 1 ms, submit_end + 1 ms] (1 ms bracket)"
            )
        if differs:
            parts.append(
                "recorded value differs from the instants "
                f"(created_minus_start_ns {created_minus_start} != {recorded_start}, "
                f"end_minus_created_ns {end_minus_created} != {recorded_end})"
            )
        problems.append(
            f"summary.json: clock check {phase} " + "; ".join(parts) + "; the run is void"
        )
    return problems


def check_result(run_dir: Path | str) -> CheckResult:
    run_dir = Path(run_dir)
    result = CheckResult()
    try:
        summary = load_summary(run_dir)
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        result.problems.append(f"summary.json: {exc}")
        return result
    mode = _mode(summary)
    result.problems.extend(check_measured_window(summary))
    if mode == "rest-throughput":
        result.problems.extend(check_rest(run_dir, summary))
        result.problems.extend(check_counts(summary))
        result.problems.extend(check_void(summary))
        result.problems.extend(check_clocks(summary))
        result.problems.extend(check_start(summary))
    elif mode == "idle":
        result.problems.extend(check_counts(summary))
        result.problems.extend(check_void(summary))
        result.problems.extend(check_clocks(summary))
        result.problems.extend(check_start(summary))
        result.problems.extend(check_connection_file(run_dir, summary))
    else:
        result.problems.extend(check_interval_coverage(run_dir))
        result.problems.extend(check_window_figures(run_dir, summary))
        result.problems.extend(check_counts(summary))
        result.problems.extend(check_void(summary))
        result.problems.extend(check_clocks(summary))
        result.problems.extend(check_start(summary))
        result.problems.extend(check_connection_file(run_dir, summary))
        try:
            result.beyond_instrument.extend(check_sender_lag(run_dir, summary))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            result.problems.append(f"lag.hlog: {exc}")
    malformed, beyond = check_cpu(run_dir, summary)
    result.problems.extend(malformed)
    result.beyond_instrument.extend(beyond)
    try:
        result.beyond_instrument.extend(check_gc(run_dir, summary))
    except OSError as exc:
        result.beyond_instrument.append(f"gc.log: {exc}")
    return result


def check_run(run_dir: Path | str) -> list[str]:
    """Problems, then each beyond-the-instrument item. Empty means the run passes both."""
    result = check_result(run_dir)
    lines = list(result.problems)
    for item in result.beyond_instrument:
        lines.append("beyond the instrument: " + item)
    return lines


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv if argv is None else argv)
    if len(args) != 2:
        print("usage: checker.py RUN_DIR", file=sys.stderr)
        return 1
    result = check_result(args[1])
    for problem in result.problems:
        print(problem)
    for problem in result.beyond_instrument:
        print("beyond the instrument: " + problem)
    return 0 if result.ok() else 1


if __name__ == "__main__":
    sys.exit(main())
