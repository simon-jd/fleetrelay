"""Check six matched trials and summarize per-process medians and variation."""

import json
import statistics
import sys


def main(path):
    with open(path, encoding="utf-8") as stream:
        rows = [json.loads(line) for line in stream]
    revisions = list(dict.fromkeys(row["sha"] for row in rows))
    if len(rows) != 12 or len(revisions) != 2:
        raise ValueError("expected twelve rows and two revisions")
    if len({r["snapshot_sha256"] for r in rows}) != 1:
        raise ValueError("output mismatch")
    for i in range(0, 12, 2):
        order = revisions if i % 4 == 0 else revisions[::-1]
        if [rows[i]["sha"], rows[i + 1]["sha"]] != order:
            raise ValueError("expected alternating pairs")
    for r in rows:
        if r["profile"] or not (
            r["fresh"] == 1536
            and r["replays"] == 384
            and r["device_count"] == 8
            and r["initial_entries"] == 2048
            and r["simulator_ms"] == 25
        ):
            raise ValueError("measurement workload changed")
    arms = [[r for r in rows if r["sha"] == sha] for sha in revisions]
    print(*revisions)
    print("metric: before -> after, change, sample CVs, pairs increasing / decreasing")
    for metric in (
        "fresh_ms",
        "replay_ms",
        "fresh_per_s",
        "seconds",
        "alloc_bytes_per_fresh",
        "allocs_per_fresh",
        "gc_cycles",
        "gc_pause_ms",
    ):
        samples = [[r[metric] for r in arm] for arm in arms]
        if isinstance(samples[0][0], list):
            for label, before, after in zip(
                ("p50", "p95", "p99", "p99.9"), *[zip(*values) for values in samples]
            ):
                compare(metric + " " + label, before, after)
        else:
            compare(metric, *samples)


def compare(label, before, after):
    a, b = statistics.median(before), statistics.median(after)
    cv = [statistics.stdev(v) / statistics.mean(v) if sum(v) else 0 for v in (before, after)]
    higher = sum(y > x for x, y in zip(before, after))
    lower = sum(y < x for x, y in zip(before, after))
    delta = f"{(b / a - 1):+.2%}" if a else "n/a"
    print(
        f"{label}: {a:.6g} -> {b:.6g}, {delta}, {cv[0]:.2%}/{cv[1]:.2%}, "
        f"{higher}/{lower}"
    )


if __name__ == "__main__":
    main(sys.argv[1])
