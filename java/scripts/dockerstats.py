"""Parsing of `docker stats --no-stream --format '{{json .}}'` output, shared by host-state and spike-measure.

docker prints "--" for the CPU, memory or PID figures of a container that is starting, stopping or already gone,
and "0B / 0B" once its cgroup has been released. Neither may crash an evidence run: every reader here returns None
for a value docker could not report, so callers can record it as unknown.
"""
import json
import re

# MemUsage uses binary units (docker's units.BytesSize); NetIO/BlockIO use decimal ones (units.HumanSize).
UNIT_BYTES = {
    'B': 1,
    'KiB': 1024, 'MiB': 1024 ** 2, 'GiB': 1024 ** 3, 'TiB': 1024 ** 4, 'PiB': 1024 ** 5,
    'kB': 1000, 'KB': 1000, 'MB': 1000 ** 2, 'GB': 1000 ** 3, 'TB': 1000 ** 4, 'PB': 1000 ** 5,
}
_SIZE = re.compile(r'^\s*(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*([A-Za-z]+)\s*$')
_PERCENT = re.compile(r'^\s*(\d+(?:\.\d+)?)\s*%\s*$')
_COUNT = re.compile(r'^\s*(\d+)\s*$')


def parse_rows(text):
    """The JSON object rows of the output; blank, truncated or non-object lines are skipped."""
    rows = []
    for line in (text or '').splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def size_bytes(text):
    """'12.5MiB' -> 13107200; '0B' -> 0; '--', '' or an unknown unit -> None."""
    match = _SIZE.match(text or '')
    if not match or match.group(2) not in UNIT_BYTES:
        return None
    return int(float(match.group(1)) * UNIT_BYTES[match.group(2)])


def percent(text):
    """'12.34%' -> 12.34; '--' or '' -> None."""
    match = _PERCENT.match(text or '')
    return float(match.group(1)) if match else None


def count(text):
    """'17' -> 17; '--' or '' -> None."""
    match = _COUNT.match(text or '')
    return int(match.group(1)) if match else None


def cpu_percent(row):
    return percent(row.get('CPUPerc'))


def mem_used_bytes(row):
    """Used part of MemUsage ('12.5MiB / 256MiB'), or None when docker reported '--'."""
    used, _, _ = (row.get('MemUsage') or '').partition('/')
    return size_bytes(used)


def pids(row):
    return count(row.get('PIDs'))
