"""Recompute HTTP load, continuity and attribution from the worker and socket recordings."""
from bisect import bisect_left, bisect_right
from collections import Counter
import csv
from dataclasses import dataclass
import gzip
import json
from pathlib import Path
from statistics import median
import sys

from short_case import MS, POSITIVE, require
WINDOW = 100 * MS


@dataclass(frozen=True)
class Request:
    dial: int
    connected: int
    write: int
    written: int
    parsed: int
    end: int
    wire_status: int
    result: int
    reason: int

    @property
    def attempt(self):
        return self.dial or self.write

    @property
    def finish(self):
        return self.parsed or self.end


def check_endpoint(folder, endpoint):
    side = endpoint["side"]
    case = f"{side}-{int(endpoint['workers'])}-{int(endpoint['holeMs'])}"
    require(side in ("go", "java") and folder.name == case, f"{folder.name}: endpoint side or case mismatch")
    require(int(endpoint["pid"]) > 0 and 0 < int(endpoint["port"]) < 65536, f"{side}: invalid endpoint")


def read_case(folder):
    with (folder/"endpoint.tsv").open() as f:
        endpoint, = list(csv.DictReader(f, delimiter="\t"))
    check_endpoint(folder, endpoint)
    markers = {}
    for line in (folder/"markers.tsv").read_text().splitlines():
        name, t = line.split("\t")
        require(name not in markers, f"duplicate {name}")
        markers[name] = int(t)
    times = [markers[k] for k in ("warm", "blackhole", "hole", "healed", "joined", "teardown-alive")]
    require(times == sorted(times) and times[1]-times[0] >= 2000*MS, "invalid phase boundaries")
    launch_names = [f"launch-{i}" for i in range(int(endpoint["workers"]))]
    require(launch_names and {k for k in markers if k.startswith("launch-")} == set(launch_names),
            f"{folder.name}: incomplete or unexpected worker launch markers")
    launches = [markers[k] for k in launch_names]
    require(all(a < b for a, b in zip(launches, launches[1:] + [markers["warm"]])),
            f"{folder.name}: worker launches out of order or outside warm-up boundary")
    workers = [[] for _ in launches]
    raw = folder/"workers.tsv"
    stream = raw.open() if raw.exists() else gzip.open(raw.with_suffix(".tsv.gz"), "rt")
    with stream as f:
        header = next(f).strip().split()
        require(header == "worker ordinal dial connected write written parsed end wireStatus result reason".split(),
                "unexpected worker format")
        for line in f:
            i, ordinal, *values = map(int, line.split())
            require(0 <= i < len(workers) and len(workers[i]) == ordinal, "invalid worker or ordinal")
            r = Request(*values)
            event_times = [v for v in values[:6] if v]
            require(event_times == sorted(event_times) and r.attempt and r.end, "incomplete exchange")
            require(not workers[i] or workers[i][-1].end <= r.attempt, "worker exchanges overlap")
            require(not r.connected or r.dial, "connect without dial")
            require(not r.written or r.write, "completed write without start")
            require(not r.parsed or r.written and r.wire_status >= 100, "parsed before write")
            require(r.reason in range(6) and (r.result == -1 if r.reason >= 2 else r.result == r.wire_status and r.parsed),
                    "inconsistent loader outcome")
            workers[i].append(r)
    require(all(workers), "missing worker")
    require(all(launch <= rows[0].attempt for launch, rows in zip(launches, workers)),
            f"{folder.name}: worker activity before its launch marker")
    return endpoint, markers, workers


def intersect(lo, hi, start, end):
    a,b = max(lo, start), min(hi, end)
    return [(a,b)] if a < b else []


def gaps(intervals, start, end):
    cursor = start
    for a,b in sorted(intervals):
        if a > cursor:
            yield cursor, a
        cursor = max(b, cursor)
    if cursor < end:
        yield cursor, end


class Depth:
    def __init__(self, spans, start, end):
        changes = Counter({start: 0, end: 0})
        for a,b in spans:
            changes[a] += 1
            changes[b] -= 1
        self.times = sorted(changes)
        self.level = []
        self.area = []
        height = accumulated = 0
        previous = start
        for t in self.times:
            accumulated += height*(t-previous)
            height += changes[t]
            self.area.append(accumulated)
            self.level.append(height)
            previous = t

    def integral(self, t):
        i = bisect_right(self.times, t)-1
        return self.area[i] + self.level[i]*(t-self.times[i])


def local_pressure(busy, long_idle, start, end):
    load, idle = Depth(busy, start, end), Depth(long_idle, start, end)
    edges = {start, end-WINDOW}
    for t in load.times + idle.times:
        for left in (t, t-WINDOW):
            if start <= left <= end-WINDOW:
                edges.add(left)
    starts, ends = sorted(a for a,_ in busy), sorted(b for _,b in busy)
    min_area = min_count = max_gaps = None
    for left in edges:
        right = left+WINDOW
        area = (load.integral(right)-load.integral(left), left)
        count = (bisect_left(starts, right)-bisect_right(ends, left), left)
        negative_gap_area = (idle.integral(left)-idle.integral(right), left)
        min_area = min(min_area, area) if min_area else area
        min_count = min(min_count, count) if min_count else count
        max_gaps = min(max_gaps, negative_gap_area) if max_gaps else negative_gap_area
    return dict(A=min_area[0]/WINDOW, N=min_count[0], H=-max_gaps[0]/WINDOW,
                starts=[min_area[1], min_count[1], max_gaps[1]])


def summarize(folder, *, scenario=None):
    endpoint, times, workers = read_case(folder)
    if scenario is not None:
        scenario.endpoints(folder.parent)
        if endpoint["side"] == "java" and (folder.parent/"identity.json").is_file():
            scenario.check_jvm(json.loads((folder/"network.json").read_text())["argv"])
        scenario.recovery(folder, endpoint, times)
    start, end = times["warm"], times["blackhole"]
    duration = end-start
    all_busy, long_idle, summaries = [], [], []
    for rows in workers:
        busy = [span for r in rows if r.write for span in intersect(r.write, r.finish, start, end)]
        active = [span for r in rows for span in intersect(r.attempt, r.end, start, end)]
        long_idle.extend((a,b) for a,b in gaps(active, start, end) if b-a >= 10*MS)
        all_busy.extend(busy)
        healthy = [j for j,r in enumerate(rows) if r.result == 200 and start <= r.parsed < end]
        require(len(healthy) >= 2, "worker completed fewer than two healthy requests")
        pauses = [min(rows[j+1].attempt if j+1 < len(rows) else end, end)-rows[j].parsed for j in healthy]
        summaries.append(dict(attempts=sum(start <= r.attempt < end for r in rows), ok=len(healthy),
                              median_gap=median(pauses), idle=1-sum(b-a for a,b in busy)/duration,
                              tail=end-busy[-1][1], dials=sum(start <= r.dial < end for r in rows),
                              connections=sum(start <= r.connected < end for r in rows),
                              reused_ok=sum(not rows[j].dial for j in healthy)))
    longest = max(gaps(all_busy, start, end), key=lambda span: span[1]-span[0], default=(start,start))
    sockets = []
    with (folder.parent/"sockets.tsv").open() as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if row["case"] == folder.name:
                require(int(row["port"]) == int(endpoint["port"]), "sampler watched wrong port")
                sockets.append(tuple(int(row[k]) for k in ("start","end","host","endpoint")))
    pre = [s for s in sockets if s[1] < times["launch-0"]]
    warm = [s for s in sockets if s[0] >= start and s[1] <= end]
    require(pre and warm, "missing pre-load or warm-up socket samples")
    return dict(local=local_pressure(all_busy,long_idle,start,end), duration=duration, workers=summaries,
                group_idle=1-sum(b-a for a,b in all_busy)/(duration*len(workers)),
                group_gap=longest[1]-longest[0], group_gap_interval=longest,
                pre=pre[-1], warm_endpoint_peak=max(s[3] for s in warm), warm_host_peak=max(s[2] for s in warm))


def reference(rows):
    a,n,h = ([r[k] for r in rows] for k in ("A","N","H"))
    if min(a)<2 or min(n)<16 or max(a)>3*min(a) or max(n)>3*min(n) or max(h)-min(h)>2:
        return None
    return min(a), min(n), max(h)


def local_result(ref, r):
    if ref is None:
        return "INCONCLUSIVE"
    a,n,h = ref
    if r["A"] >= .8*a and r["N"]+1 >= .5*n and r["H"] <= h+2:
        return "PASS"
    if r["A"] < .5*a or r["N"]+1 < .25*n or r["H"] > h+2:
        return "FAIL"
    return "INCONCLUSIVE"


def calibrate(rows):
    require(len(rows)==4, "calibration requires four complete laps")
    ref = reference(rows)
    loo = [local_result(reference(rows[:i]+rows[i+1:]), r) for i,r in enumerate(rows)]
    return dict(reference=ref, leave_one_out=loo, usable=bool(ref and loo==["PASS"]*4))


if __name__ == "__main__":
    folders = list(map(Path, sys.argv[1:]))
    for side in ("go","java"):
        summaries = [summarize(f/(side+"-16-8000"), scenario=POSITIVE) for f in folders]
        print(side, json.dumps([r["local"] for r in summaries]))
        calibration = calibrate([r["local"] for r in summaries])
        print(side, json.dumps(calibration))
