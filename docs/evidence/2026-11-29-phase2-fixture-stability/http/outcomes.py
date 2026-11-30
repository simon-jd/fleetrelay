"""Recompute each service's load and socket counts from its own listener and worker records."""
import csv
import gzip
import json

from binding import listener, traces
from pressure import read_case
from short_case import POSITIVE, ZERO_BOUND, require


def sample_count(native, port):
    fields = native.split()
    if fields[0] == "ZERO":
        require(int(fields[1]) <= port <= int(fields[2]), "zero range excludes listener")
        return 0
    require(fields[0] == "PORT" and int(fields[1]) == port, "different sampled port")
    local, peer, both = map(int, fields[2:5])
    require(0 <= both <= min(local, peer), "inconsistent TIME_WAIT sample")
    return local + peer - both


def socket_peaks(folder, meta, endpoints):
    with gzip.open(folder/"port-receipts.jsonl.gz", "rt") as stream:
        native = [json.loads(line) for line in stream]
    with gzip.open(folder/"sockets.tsv.gz", "rt") as stream:
        rows = list(csv.DictReader(stream, delimiter="\t"))
    cycles = meta["cycles"]
    require(len(native) == 2 * cycles and len(rows) == 2 * cycles and cycles > 0, "incomplete socket samples")
    peaks = {}
    for case, (port, start, end) in endpoints.items():
        samples = [r for r in rows if r["case"] == case]
        observed = []
        for i, row in zip(range(cycles), samples, strict=True):
            require(int(row["sample"]) == i + 1 and int(row["port"]) == port, "listener or sample mismatch")
            for j, (role, begin, finish, count, digest) in enumerate((
                    ("listener", "start", "end", "endpoint", "endpointReceipt"),
                    ("host", "hostStart", "hostEnd", "hostSamePort", "hostReceipt"))):
                raw = native[2*i+j]
                envelope = raw["envelope"]
                stamp = f"{meta['net']}/{role}/{i+1}/{meta[role]}"
                line = raw["ports"][str(port)]
                require((envelope["role"], envelope["seq"], envelope["ns"], envelope["run"], envelope["exit"]) ==
                        (role, i+1, meta[role], meta["net"], 0) and line.split()[-1] == stamp, "wrong socket source")
                require((envelope["start"], envelope["end"], envelope["sha256"]) ==
                        (int(row[begin]), int(row[finish]), row[digest]), "socket sample envelope differs")
                value = sample_count(line, port)
                require(int(row[count]) == value, "socket count differs from native port row")
                if role == "listener" and start <= envelope["start"] < envelope["end"] < end:
                    observed.append(value)
        require(observed, f"{case}: no socket sample in the load window")
        peaks[case] = max(observed)
    return peaks


def load_results(folder, mode):
    meta = json.loads((folder/"identity.json").read_text())
    scenario = ZERO_BOUND if mode == "zero" else POSITIVE
    require(meta["host"] != meta["listener"] and meta["ryuk"].endswith(" true") and not meta["ryuk_disabled"],
            "missing private listener or active Ryuk")
    require(meta["case"] == ("original" if mode == "before" else "candidate"), "wrong fixture variant")
    require(json.loads((folder/"scenario.json").read_text()) == vars(scenario), "wrong bound or observation window")
    require("-Dit.test=ControlApiProcessIT#halfOpenPostgresRecovers" in
            json.loads((folder/"command.json").read_text()), "different test selector")
    endpoints, result = {}, {}
    for file in scenario.endpoints(folder):
        side_dir = file.parent
        traces(side_dir)
        ep, marks, workers = read_case(side_dir)
        scenario.check_parameters(ep)
        listener(ep, json.loads((side_dir/"network.json").read_text()), meta, scenario)
        lo, hi = marks["launch-0"], marks["heal-call"]
        endpoints[side_dir.name] = (int(ep["port"]), lo, hi)
        calls = [request for worker in workers for request in worker]
        written = sum(lo <= r.written < hi for r in calls)
        connections = sum(lo <= r.connected < hi for r in calls)
        failed = sum(marks["hole"] <= r.attempt <= r.end < hi and r.result != 200 and r.reason != 4 for r in calls)
        require(written > 0 and connections > 0 and failed > 0, "missing measured requests, connections or fault")
        with (side_dir/"probes.tsv").open() as stream:
            probes = list(csv.reader(stream, delimiter="\t"))
        require(probes[0][0:2] == ["baseline","/v1/devices"] and probes[0][4] == "200", "missing healthy baseline")
        recovery = [p for p in probes if p[0].startswith("recovery-")]
        require(len(recovery) >= 2 and len(recovery) % 2 == 0, "incomplete recovery pair")
        pairs = []
        for devices, ready in zip(recovery[::2], recovery[1::2], strict=True):
            require(devices[0] == ready[0] and (devices[1],ready[1]) == ("/v1/devices","/readyz")
                    and devices[5:7] == ready[5:7] == ["true","true"], "wrong recovery probes or dead process")
            pairs.append((int(devices[4]), int(ready[4])))
        if mode == "zero" and ep["side"] == "java":
            require(all(p == (500,503) for p in pairs), "zero-bound Java service escaped the fault")
        else:
            require((200,200) in pairs, "service did not recover")
        result[ep["side"]] = dict(requests=written, connections=connections, failed_in_hole=failed,
                                  final_pair=list(pairs[-1]))
    for case, peak in socket_peaks(folder, meta, endpoints).items():
        result[case.split("-")[0]]["peak_time_wait"] = peak
    return result
