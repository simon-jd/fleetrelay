#!/usr/bin/env python3
"""Summarize raw JDBC replays. Keep failures in nearest-rank latency and report each phase."""
from collections import defaultdict
from dataclasses import dataclass
import json
import math
from pathlib import Path
import statistics
import sys


@dataclass
class Round:
    failed: int
    nanos: list[int]
    batch_ns: int
    stranded: bool
    order: tuple[int, ...]
    delay: int


def trials(path):
    pair = arm = None
    measurement = []
    expected = False
    for line in path.read_text().splitlines():
        if line.startswith("JDBC_ARM "):
            _, pair, _, arm = line.split()
        elif line.startswith("JDBC_REPLAY "):
            if expected:
                raise ValueError(f"missing observations before {line}")
            expected = True
            _, revision, mode, count, *fields = line.split()
            count = int(count)
            warm, cool = map(int, fields[:2]) if fields[0].isdigit() else (0, 0)
            label = f"{pair}-{mode}-{arm}" if arm else path.name
            batch_ns = 0
            stranded = False
            order = ()
            delay = 0
        elif line.startswith("JDBC_SAMPLE "):
            state = {k: int(v) for k, v in (item.split("=") for item in line.split()[2:])}
            if (state["waiting"] and state["total"] < 4 and state["idle"] == 0
                    and state["dialing"] == 0 and state["queued"] == 0):
                stranded = True
        elif line.startswith("JDBC_NOTIFY "):
            counts, delivered = line.split(" sent=")
            order = tuple(json.loads(delivered))
            delay = int(counts.split()[2].split("=")[1])
            if not order or len(order) != int(counts.split()[1].split("=")[1]):
                raise ValueError(f"missing notification in {path}")
        elif line.startswith("JDBC_BATCH "):
            batch_ns = int(line.split()[1])
        elif line.startswith("JDBC_ROUND "):
            _, failed, values = line.split(" ", 2)
            nanos = json.loads(values)
            if len(nanos) != 8 or min(nanos) <= 0 or (arm and batch_ns < max(nanos)):
                raise ValueError(f"incomplete batch in {path}")
            measurement.append(Round(int(failed), nanos, batch_ns, stranded, order, delay))
            batch_ns = 0
            stranded = False
            order = ()
            delay = 0
            if len(measurement) == warm + count + cool:
                yield (label, mode, arm, measurement[:warm], measurement[warm:warm + count],
                       measurement[warm + count:])
                measurement = []
                pair = arm = None
                expected = False
    if measurement or arm or expected:
        raise ValueError(f"truncated trial in {path}")


def summarize(label, rounds, warm, cool):
    samples = sorted(ns for row in rounds for ns in row.nanos)
    failures = sum(row.failed for row in rounds)
    stalls = sum(row.stranded for row in rounds)
    times = [samples[math.ceil(q * len(samples)) - 1] / 1e6 for q in (0.50, 0.95, 0.99, 0.999)]
    seconds = sum(row.batch_ns for row in rounds) / 1e9
    rate = (len(samples) - failures) / seconds if seconds > 0 else None
    print(label, len(samples), failures, stalls, sum(row.failed for row in warm), sum(row.failed for row in cool),
          *(f"{ms:.3f}" for ms in times), f"{rate:.3f}" if rate else "-")
    return failures, rate, times


def main(paths):
    print("trial borrows failed stalled_rounds warm_fail cool_fail p50_ms p95_ms p99_ms p99.9_ms successes/s")
    groups = defaultdict(list)
    runners = defaultdict(lambda: defaultdict(int))
    seen = set()
    changes = defaultdict(dict)
    notifications = defaultdict(list)
    delays = defaultdict(list)
    for path in paths:
        blocks = list(trials(path))
        if not blocks:
            raise ValueError(f"no JDBC trials in {path}")
        for label, mode, arm, warm, rounds, cool in blocks:
            if label in seen:
                raise ValueError(f"duplicate JDBC trial {label}")
            seen.add(label)
            failures, rate, quantiles = summarize(label, rounds, warm, cool)
            if arm:
                groups[mode, arm].append((rounds, failures, rate, warm, cool))
                runner = label.split("-")[0]
                runners[runner][arm] += failures
                changes[mode, runner][arm] = quantiles + [rate]
                for row in rounds:
                    if row.order:
                        notifications[arm, row.order].append(row.failed)
                delays[arm].extend(row.delay for row in warm + rounds + cool if row.order)
    for key, values in sorted(groups.items()):
        rates = [v[2] for v in values]
        if len(rates) >= 2:
            summarize("-".join(key), [row for v in values for row in v[0]],
                      [row for v in values for row in v[3]], [row for v in values for row in v[4]])
            cv = statistics.stdev(rates) / statistics.mean(rates) * 100
            print(*key, "median successes/s", f"{statistics.median(rates):.3f}", "CV %", f"{cv:.2f}",
                  "failures", *(v[1] for v in values))

    for (arm, order), values in sorted(notifications.items()):
        print(arm, "notification order", order, "rounds", len(values), "failures", sum(values))
    for arm, gates in sorted(delays.items()):
        if gates:
            print(arm, "all gate delays, ns", "median", statistics.median(gates), "max", max(gates))
    for mode in sorted({k[0] for k in changes}):
        paired = [arms for (m, _), arms in changes.items() if m == mode and set(arms) == {"A", "B"}]
        if paired:
            ratios = [[100 * (b / a - 1) for a, b in zip(row["A"], row["B"])] for row in paired]
            print(mode, "median paired changes % (p50 p95 p99 p99.9 rate)",
                  *(f"{statistics.median(column):.2f}" for column in zip(*ratios)))
    if runners and any(len(group) != len(runners) for group in groups.values()):
        raise ValueError("incomplete runner pairs")
    if runners and all("A" in r and "B" in r for r in runners.values()):
        differences = [r["A"] - r["B"] for _, r in sorted(runners.items())]
        wins = sum(value > 0 for value in differences)
        losses = sum(value < 0 for value in differences)
        n = wins + losses
        probability = 2 * sum(math.comb(n, k) for k in range(min(wins, losses) + 1)) / 2 ** n
        print("failure differences per runner", differences, "two-sided sign p", min(1, probability))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: summarize.py LOG [LOG ...]")
    main([Path(arg) for arg in sys.argv[1:]])
