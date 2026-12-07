"""Sessions-held sweep (P5-1 Scope 5, for P5-7): step the open-loop session count up a preregistered schedule and
stop at the first level that does not hold.

A level holds when its attempt exited 0, its summary.json is not void and names no failure, and in the steady window
(the merge of the loadgen's per-intended-second buckets from warmup_seconds on) the preregistered latency's p99 is at
most the preregistered threshold, with no timeout, no receipt-less failure and no error of any kind. The first level
that does not hold stops the sweep; every level run, the one that stopped it included, is an attempt with its own
label and stays in the evidence. The result names the largest level that held (None when the first did not) and why
the sweep stopped ("schedule exhausted" when every level held: the number held is then a lower bound).

The runner supplies run_level(index, sessions, label) -> (exit code, summary dict or None); this module holds only
the plan and the decision, so the stop rule is tested without a stack.
"""
from __future__ import annotations

METRICS = ("receipt", "ack")


class SweepError(ValueError):
    """A schedule, threshold or metric that cannot be preregistered as given."""


def check_plan(schedule, threshold_us, metric="receipt") -> list[int]:
    """The schedule as a list: strictly increasing session counts from 1; a positive integer threshold in
    microseconds; a metric the loadgen summary reports per window (receipt or ack)."""
    levels = list(schedule or [])
    if not levels or not all(isinstance(n, int) and not isinstance(n, bool) and n >= 1 for n in levels):
        raise SweepError(f"schedule must list session counts of at least 1, got {schedule!r}")
    if any(b <= a for a, b in zip(levels, levels[1:])):
        raise SweepError(f"schedule must increase strictly, got {levels}")
    if not isinstance(threshold_us, int) or isinstance(threshold_us, bool) or threshold_us < 1:
        raise SweepError(f"threshold must be a positive number of microseconds, got {threshold_us!r}")
    if metric not in METRICS:
        raise SweepError(f"metric must be one of {METRICS}, got {metric!r}")
    return levels


def level_label(prefix: str, sessions: int) -> str:
    return f"{prefix}s{sessions}"


def level_verdict(code, summary, threshold_us, metric="receipt"):
    """(holds, reasons, figures) for one level's attempt."""
    reasons = []
    figures = {"p99_us": None, "count": None, "timeouts": None, "receipt_less_failures": None, "errors": None}
    if code != 0:
        reasons.append(f"attempt exited {code}")
    if not isinstance(summary, dict):
        return False, reasons + ["no summary.json"], figures
    if summary.get("void"):
        reasons.append(f"summary is void: {summary.get('void_reason')}")
    if summary.get("failure"):
        reasons.append(f"loadgen failure: {summary.get('failure')}")
    steady = (summary.get("windows") or {}).get("steady") or {}
    latency = steady.get(metric) or {}
    counts = steady.get("counts") or {}
    p99, count = latency.get("p99"), latency.get("count")
    errors = counts.get("errors") or {}
    figures.update(p99_us=p99, count=count, timeouts=counts.get("timeouts"),
                   receipt_less_failures=counts.get("receipt_less_failures"),
                   errors=sum(v for v in errors.values() if isinstance(v, int)) if isinstance(errors, dict) else None)
    if latency.get("unit") not in (None, "us"):
        reasons.append(f"steady {metric} unit is {latency.get('unit')!r}, not us")
    if not isinstance(count, int) or count <= 0 or not isinstance(p99, (int, float)):
        reasons.append(f"no steady {metric} latencies")
    elif p99 > threshold_us:
        reasons.append(f"steady {metric} p99 {p99} us is above {threshold_us} us")
    for key in ("timeouts", "receipt_less_failures"):
        value = counts.get(key)
        if not isinstance(value, int):
            reasons.append(f"steady {key} missing")
        elif value > 0:
            reasons.append(f"{value} steady {key}")
    if not isinstance(errors, dict):
        reasons.append("steady errors missing")
    elif figures["errors"]:
        reasons.append(f"steady errors {dict(sorted(errors.items()))}")
    return not reasons, reasons, figures


def run_sweep(schedule, threshold_us, run_level, prefix, metric="receipt") -> dict:
    """Run the levels in order until one does not hold. run_level(index, sessions, label) -> (code, summary)."""
    levels = check_plan(schedule, threshold_us, metric)
    records, held, stopped = [], None, None
    for index, sessions in enumerate(levels):
        label = level_label(prefix, sessions)
        code, summary = run_level(index, sessions, label)
        holds, reasons, figures = level_verdict(code, summary, threshold_us, metric)
        records.append({"index": index, "sessions": sessions, "label": label, "exit_code": code, "holds": holds,
                        "reasons": reasons, **figures})
        if not holds:
            stopped = {"sessions": sessions, "label": label, "reasons": reasons}
            break
        held = sessions
    return {"schedule": levels, "threshold_us": threshold_us, "metric": metric, "levels": records,
            "held_sessions": held, "stopped": stopped,
            "stop_reason": "schedule exhausted" if stopped is None else "; ".join(stopped["reasons"]),
            "lower_bound": stopped is None}
