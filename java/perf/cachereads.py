"""What a run of the cache-reads load (java/loadgen CacheProbe) shows, and whether it may be used.

Usage: python3 -B java/perf/cachereads.py RUN_DIR [RECORDING.jfr.gz]

PostgreSQL counts one scan of the commands primary key for each read that reaches it. With no console attached and no
command created, the scans of a window are therefore the cache misses, and

    hit rate = 1 - scans / reads

is exact. Consoles make the gateways poll the same table, so such a run has no hit rate, only its scans. The
transactions per second are the window's commits and rollbacks minus the rate of the idle stretch before the warm-up.
A plain read is one statement in one transaction, so for the reads this is the number of statements.

With control-api's flight recording (java/perf/heap.jfc) the output also has its used heap after each collection of
the steady window.
"""
import datetime
import gzip
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import jvmrec  # noqa: E402


def _load_checker():
    """java/loadgen/check/checker.py, under its own name: the closed loop has another module called checker."""
    spec = importlib.util.spec_from_file_location("frj_reads_checker", HERE.parent / "loadgen" / "check" / "checker.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


checker = _load_checker()

MARKS = ("idle", "start", "warmed", "end")
# Window -> (the counters before it, the counters after it, its length parameter).
WINDOWS = {"warmup": ("start", "warmed", "warmup_seconds"), "steady": ("warmed", "end", "steady_seconds")}
# PostgreSQL 17: an idle connection reports its last counters after PGSTAT_IDLE_INTERVAL.
REPORT_DELAY_S = 10


def _time(text):
    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def _samples(run_dir):
    samples = json.loads((run_dir / "pg-counters.json").read_text(encoding="utf-8"))
    if [sample["mark"] for sample in samples] != list(MARKS):
        raise ValueError(f"pg-counters.json: the samples are not {', '.join(MARKS)}")
    return {sample["mark"]: sample for sample in samples}


def _delta(samples, before, after, *path):
    values = []
    for mark in (before, after):
        value = samples[mark]["counters"]
        for key in path:
            value = value[key]
        values.append(value)
    if values[1] < values[0]:
        raise ValueError(f"pg-counters.json: {'.'.join(path)} went back between {before} and {after}")
    return values[1] - values[0]


def _scans(samples, before, after):
    return _delta(samples, before, after, "indexes", "commands_pkey")


def _transactions(samples, before, after):
    return sum(_delta(samples, before, after, "database", key) for key in ("xact_commit", "xact_rollback"))


def _seconds(samples, before, after):
    return (_time(samples[after]["at"]) - _time(samples[before]["at"])).total_seconds()


def _log(run_dir, name, summary, window):
    return checker.merge_window(checker.read_hlog(run_dir / name), summary["parameters"]["warmup_seconds"],
                                steady=window == "steady")


def figures(run_dir):
    """Latency, database work and hit rate per window, from the histogram logs and the raw counters."""
    run_dir = Path(run_dir)
    summary = checker.load_summary(run_dir)
    samples = _samples(run_dir)
    observers = summary["parameters"]["observers"]
    idle = _transactions(samples, "idle", "start") / _seconds(samples, "idle", "start")
    found = {"idle_transactions_per_second": round(idle, 2)}
    for window, (before, after, length) in WINDOWS.items():
        counts = summary["windows"][window]
        reads, scans = counts["reads"], _scans(samples, before, after)
        own = _transactions(samples, before, after) - idle * _seconds(samples, before, after)
        entry = {"reads": reads, "latency_us": checker.figures(_log(run_dir, "read.hlog", summary, window)),
                 "commands_primary_key_scans": scans,
                 "transactions_per_second": round(own / summary["parameters"][length], 2),
                 "hit_rate": None}
        if not observers and not reads["errors"]:
            entry["hit_rate"] = round(1 - scans / reads["attempted"], 6)
        if observers:
            entry["observers"] = dict(counts["observers"], terminal_us=checker.figures(
                _log(run_dir, "observer.hlog", summary, window)))
        found[window] = entry
    return found


def _problems(run_dir, summary):
    parameters = summary["parameters"]
    samples = _samples(run_dir)
    alone = parameters["observers"] == 0
    if alone and _scans(samples, "idle", "start"):
        yield "commands were read by primary key in the idle stretch, so scans are not reads"
    for window, (before, after, length) in WINDOWS.items():
        counts = summary["windows"][window]
        reads = counts["reads"]
        planned = int(parameters["rate"] * parameters[length] + 0.5)
        if reads["attempted"] != planned or reads["succeeded"] + sum(reads["errors"].values()) != planned:
            yield f"{window}: {reads['attempted']} of {planned} planned reads are accounted for"
        for name, expected in (("read.hlog", reads["succeeded"]),
                               ("lag.hlog", planned + counts["observers"]["requested"])):
            total = _log(run_dir, name, summary, window).total
            if total != expected:
                yield f"{name}: {window} has {total} samples, summary.json has {expected}"
        if (_time(samples[after]["at"]) - _time(counts["until"])).total_seconds() < REPORT_DELAY_S:
            yield f"{after}: read less than {REPORT_DELAY_S} s after the window, before every counter is reported"
        if alone:
            created = _delta(samples, before, after, "tables", "commands", "n_tup_ins")
            if created:
                yield f"{window}: {created} commands were created beside the reads"
            scans = _scans(samples, before, after)
            if scans > planned:
                yield f"{window}: {scans} primary-key scans for {planned} reads"


def check_result(run_dir):
    """checker.CheckResult of one run: problems make it unusable; beyond_instrument means the load generator was the
    limit (the limits of the open-loop mode: send lag, CPU, garbage collection)."""
    run_dir = Path(run_dir)
    result = checker.CheckResult()
    try:
        summary = checker.load_summary(run_dir)
    except (OSError, ValueError) as exc:
        result.problems.append(f"summary.json: {exc}")
        return result
    result.problems.extend(checker.check_start(summary))
    result.problems.extend(checker.check_measured_window(summary))
    if summary.get("failure"):
        result.problems.append(f"summary.json: {summary['failure']}")
    if result.problems:
        return result
    try:
        result.problems.extend(_problems(run_dir, summary))
        result.beyond_instrument.extend(checker.check_sender_lag(run_dir, summary))
        malformed, beyond = checker.check_cpu(run_dir, summary)
        result.problems.extend(malformed)
        result.beyond_instrument.extend(beyond)
        result.beyond_instrument.extend(checker.check_gc(run_dir, summary))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        result.problems.append(f"{type(exc).__name__}: {exc}")
    return result


def heap_after_gc(events, summary):
    """count, min, median and max of control-api's used heap after each collection of the steady window, in bytes;
    "not emitted" when the recording has no heap event. events are `jfr print --json` events."""
    window = summary["windows"]["steady"]
    found = jvmrec.heap_summary(events, windows={"steady": (window["from"], window["until"])})["heap_after_gc"]
    return found if found == jvmrec.NOT_EMITTED else found["steady"]["figures"]


def recorded_heap(recording, run_dir):
    """heap_after_gc of a stored recording (jvm/control-api.jfr.gz); reads it with this host's jfr tool."""
    with tempfile.TemporaryDirectory() as directory:
        plain = Path(directory) / "recording.jfr"
        plain.write_bytes(gzip.decompress(Path(recording).read_bytes()))
        document, _version = jvmrec.jfr_print(plain, ("jdk.GCHeapSummary",))
    return heap_after_gc(document["recording"]["events"], checker.load_summary(Path(run_dir)))


def main(argv):
    if len(argv) not in (1, 2):
        print(__doc__, file=sys.stderr)
        return 2
    result = check_result(argv[0])
    for line in result.problems + ["beyond the instrument: " + item for item in result.beyond_instrument]:
        print(line, file=sys.stderr)
    if not result.problems:
        found = figures(argv[0])
        if len(argv) == 2:
            found["steady"]["heap_after_gc_bytes"] = recorded_heap(argv[1], argv[0])
        print(json.dumps(found, indent=2, sort_keys=True))
    return 0 if result.ok() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
