#!/usr/bin/env python3
"""Check the P4-16 instrument self-test from its raw files. Not a result and not a decision threshold.

Reads plan.json (which attempt plays which case), prereg.json (the cells every run was compared with) and the
published attempts under runs/. Every number README.md shows is recomputed here; ``--render`` rewrites README.md
from the same model and a plain run fails when README.md differs. Exit 0 when nothing is wrong.

Checked for every case: the attempt's fingerprint is the tree's, its prereg_sha256 is this prereg.json's SHA-256,
its prereg_cell, parameters, overrides, limits, cpusets and image ids are the cell's, the two halves of a pair
differ only in the image set, each half records its real pair index, side and the AB/BA order, and the values
verify_stack read (verified_stack) are the cell's limits. Per case:
  open             pre-load idle window before any session; P4-3's checker on the loadgen files.
  open-repeat      a single-pair repeat of pair 1 in pair 1's order (Java first when first is A).
  control-api      verified_stack shows control-api Memory and memory.max 402653184 (384 MiB).
  idle-0           no load generator; hold.json covers the cell's duration; no service event.
  scrape           requests per endpoint = rate x window (+-1) recounted from requests.csv.gz, none in the
                   control window, sender lag p99 within P4-3's 5 ms, window order from the pair's parity,
                   the sender's CPU affinity (windows.json) equal to the CPUs run.json pins the load generator to.
  startup          one prereg'd start-to-readyz attempt per side, verified limits per repetition.
  refused          a run whose control-api limit differs from its cell is refused before compose, naming limits.
"""

import csv
import gzip
import hashlib
import importlib.util
import io
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
LAG_LIMIT_NS = 5_000_000
APP = ("control-api", "dispatcher", "gateway-a", "gateway-b")
STACK = ("postgres", "redis", "migrate", "control-api", "dispatcher", "gateway-a", "gateway-b",
         "device-1", "device-2", "device-3", "device-4")
SCRAPE_ENDPOINTS = {f"{service}{path}": port for service, port in (("dispatcher", 8082), ("gateway-a", 8081),
                                                                   ("gateway-b", 8081))
                    for path in ("/metrics", "/readyz")}
PAIR_LABEL = re.compile(r"p(\d+)-([ab])$")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    sys.path.insert(0, str(Path(path).parent))
    try:
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


def cpu_set(text):
    found = set()
    for part in str(text or "").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            found.update(range(int(lo), int(hi) + 1))
        else:
            found.add(int(part))
    return found


def pairs(n, first):
    other = {"A": "B", "B": "A"}[first]
    for k in range(n):
        yield (k, first) if k % 2 == 0 else (k, other)
        yield (k, other) if k % 2 == 0 else (k, first)


def read_csv_gz(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def nearest_rank(values, fraction):
    ordered = sorted(values)
    return ordered[max(1, int(math.ceil(fraction * len(ordered)))) - 1] if ordered else None


class Check:
    def __init__(self):
        self.problems = []
        self.model = {"cases": {}}
        self.plan = json.loads((HERE / "plan.json").read_text(encoding="utf-8"))
        raw = (HERE / "prereg.json").read_bytes()
        self.prereg = json.loads(raw)
        self.digest = hashlib.sha256(raw).hexdigest()
        labkit = load("frj_labkit_check", REPO / "java" / "scripts" / "labkit.py")
        self.fingerprint = labkit.fingerprint(REPO)
        self.checker = load("frj_loadgen_checker_check", REPO / "java" / "loadgen" / "check" / "checker.py")
        self.images = json.loads((HERE / "images.json").read_text(encoding="utf-8"))
        self.model.update(prereg_sha256=self.digest, fingerprint=self.fingerprint)

    def fail(self, where, text):
        self.problems.append(f"{where}: {text}")

    # --- shared ----------------------------------------------------------------------------------------------
    def run(self, label):
        path = HERE / "runs" / label / "run.json"
        if not path.is_file():
            self.fail(label, "no published run.json under runs/")
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def common(self, label, record, cell, *, passed=True):
        entry = self.prereg["cells"][cell]
        if record.get("fingerprint") != self.fingerprint:
            self.fail(label, f"fingerprint {record.get('fingerprint')} is not the tree's {self.fingerprint}")
        if record.get("prereg_sha256") != self.digest:
            self.fail(label, f"prereg_sha256 {record.get('prereg_sha256')} is not prereg.json's {self.digest}")
        if record.get("prereg_cell") != cell:
            self.fail(label, f"prereg_cell {record.get('prereg_cell')} is not {cell}")
        if passed and (record.get("verdict") != "passed" or record.get("exit_code") != 0):
            self.fail(label, f"verdict {record.get('verdict')} exit {record.get('exit_code')}: "
                             f"{(record.get('failure') or {}).get('error')}")
        for field, expected in (("parameters", entry["parameters"]), ("overrides", entry["overrides"]),
                                ("limits", entry["limits"]), ("cpusets", entry.get("cpusets", self.prereg["cpusets"])),
                                ("image_ids", self.prereg["image_ids"])):
            if passed and record.get(field) != expected:
                self.fail(label, f"{field} differs from prereg.json cell {cell}")
        return entry

    def verified(self, label, record, limits, services=STACK):
        seen = record.get("verified_stack")
        if not isinstance(seen, dict):
            self.fail(label, "no verified_stack")
            return {}
        for service in services:
            row = seen.get(service)
            if not isinstance(row, dict):
                self.fail(label, f"verified_stack has no {service}")
                continue
            want = limits[service]
            host = row.get("HostConfig") or {}
            if int(host.get("Memory") or 0) != int(want["memory"]):
                self.fail(label, f"{service} HostConfig.Memory {host.get('Memory')} != {want['memory']}")
            if int(host.get("NanoCpus") or 0) != int(want["nano_cpus"]):
                self.fail(label, f"{service} HostConfig.NanoCpus {host.get('NanoCpus')} != {want['nano_cpus']}")
            if cpu_set(host.get("CpusetCpus")) != cpu_set(want["cpuset"]):
                self.fail(label, f"{service} HostConfig.CpusetCpus {host.get('CpusetCpus')} != {want['cpuset']}")
            if int(host.get("PidsLimit") or 0) != int(want["pids_limit"]):
                self.fail(label, f"{service} HostConfig.PidsLimit {host.get('PidsLimit')} != {want['pids_limit']}")
            group = row.get("cgroup")
            if service == "migrate":
                if group is not None or row.get("exit_code") != 0:
                    self.fail(label, "migrate should have exited 0 with no cgroup")
                continue
            if not isinstance(group, dict):
                self.fail(label, f"{service} has no cgroup reading")
                continue
            memory_max = str(want["memory"]) if want["memory"] else "max"
            if group.get("memory.max") != memory_max:
                self.fail(label, f"{service} memory.max {group.get('memory.max')} != {memory_max}")
            quota = f"{want['nano_cpus'] * 100_000 // 1_000_000_000} 100000" if want["nano_cpus"] else "max 100000"
            if group.get("cpu.max") != quota:
                self.fail(label, f"{service} cpu.max {group.get('cpu.max')} != {quota}")
            if cpu_set(group.get("cpuset.cpus.effective")) != cpu_set(want["cpuset"]):
                self.fail(label, f"{service} cpuset.cpus.effective {group.get('cpuset.cpus.effective')} != "
                                 f"{want['cpuset']}")
            image = ((record.get("services") or {}).get(service) or {}).get("image_id")
            if image is not None and row.get("image_id") != image:
                self.fail(label, f"{service} verified image id differs from the started container's")
        return seen

    def pair_runs(self, case, labels, cell):
        """The pair halves of one case: real index, side, order and identical values on both halves."""
        entry = self.prereg["cells"][cell]
        n, first = entry["parameters"]["pairs"], entry["parameters"]["first"]
        order = [[k, letter] for k, letter in pairs(n, first)]
        records = {}
        for label in labels:
            record = self.run(label)
            if record is None:
                continue
            match = PAIR_LABEL.search(label)
            k, letter = int(match.group(1)), match.group(2).upper()
            self.common(label, record, cell)
            side = "go" if letter == "A" else "java"
            for key, want in (("pair", k), ("variant", letter), ("side", side), ("device_side", "go"),
                              ("kind", "go-vs-java"), ("order", order)):
                if record.get(key) != want:
                    self.fail(label, f"{key} {record.get(key)!r} != {want!r}")
            self.verified(label, record, entry["limits"])
            records[label] = (k, letter, record)
        by_pair = {}
        for label, (k, letter, record) in records.items():
            by_pair.setdefault(k, {})[letter] = (label, record)
        for k, halves in sorted(by_pair.items()):
            if set(halves) != {"A", "B"}:
                self.fail(case, f"pair {k} has halves {sorted(halves)}")
                continue
            (la, ra), (lb, rb) = halves["A"], halves["B"]
            for field in ("parameters", "overrides", "limits", "cpusets", "image_ids", "prereg_sha256"):
                if ra.get(field) != rb.get(field):
                    self.fail(case, f"pair {k}: {field} differs between {la} and {lb}")
            want_first = [letter for kk, letter in pairs(n, first) if kk == k][0]
            earlier = la if ra["start"] < rb["start"] else lb
            if earlier != halves[want_first][0]:
                self.fail(case, f"pair {k} ran {earlier} first; pair {k}'s order starts with {want_first}")
        return records

    def samplers_between(self, label, from_ns, until_ns):
        rows = read_csv_gz(HERE / "runs" / label / "samplers" / "cgroup.csv.gz")
        inside = {service: 0 for service in APP}
        for row in rows:
            if row["service"] in inside and from_ns <= int(row["mono_ns"]) <= until_ns:
                inside[row["service"]] += 1
        for service, count in inside.items():
            if count == 0:
                self.fail(label, f"no cgroup sample of {service} inside the window")
        return inside

    def pre_idle(self, label, record, seconds):
        pre = record.get("pre_idle")
        if not isinstance(pre, dict):
            self.fail(label, "no pre_idle record")
            return None
        if pre["until_ns"] - pre["from_ns"] < int(seconds * 1e9) or pre.get("seconds") != seconds:
            self.fail(label, f"pre_idle is shorter than {seconds} s")
        self.samplers_between(label, pre["from_ns"], pre["until_ns"])
        return pre

    # --- cases -----------------------------------------------------------------------------------------------
    def case_open(self, case, spec):
        records = self.pair_runs(case, spec["labels"], spec["cell"])
        parameters = self.prereg["cells"][spec["cell"]]["parameters"]
        rows = []
        for label, (k, letter, record) in sorted(records.items()):
            pre = self.pre_idle(label, record, parameters["pre_idle_seconds"])
            run_dir = HERE / "runs" / label / "loadgen"
            conn = list(csv.DictReader(io.StringIO((run_dir / "conn.csv").read_text(encoding="utf-8"))))
            busy_before = [row for row in conn if pre and int(row["end_ns"]) <= pre["until_ns"] and int(row["count"]) != 0]
            if busy_before:
                self.fail(label, f"{len(busy_before)} connection samples inside the pre-load idle window are not 0")
            if pre and (not conn or int(conn[0]["t_ns"]) > pre["from_ns"]):
                self.fail(label, "the connection sampler did not start before the pre-load idle window")
            summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
            connected = summary.get("sessions_connected_ns")
            if pre and isinstance(connected, int) and connected < pre["until_ns"]:
                self.fail(label, "sessions connected before the pre-load idle window ended")
            problems = self.checker.check_run(run_dir)
            if problems:
                self.fail(label, "P4-3 checker: " + "; ".join(problems))
            if record.get("instrument_verdict") != "within":
                self.fail(label, f"instrument verdict {record.get('instrument_verdict')}")
            rows.append({"label": label, "pair": k, "side": record["side"], "start": record["start"],
                         "pre_idle_s": round((pre["until_ns"] - pre["from_ns"]) / 1e9, 3) if pre else None,
                         "conn_zero_in_pre_idle": not busy_before,
                         "acked_steady": ((summary.get("windows") or {}).get("steady") or {}).get("ack", {}).get("count"),
                         "verdict": record.get("instrument_verdict")})
        return rows

    def case_control_api(self, case, spec):
        records = self.pair_runs(case, spec["labels"], spec["cell"])
        rows = []
        for label, (_k, _letter, record) in sorted(records.items()):
            seen = record.get("verified_stack") or {}
            control = seen.get("control-api") or {}
            memory = (control.get("HostConfig") or {}).get("Memory")
            memory_max = (control.get("cgroup") or {}).get("memory.max")
            if memory != 402653184 or memory_max != "402653184":
                self.fail(label, f"control-api Memory {memory} memory.max {memory_max}, expected 402653184")
            if record.get("overrides", {}).get("control_api_mem_limit_mib") != 384:
                self.fail(label, "overrides do not record control_api_mem_limit_mib 384")
            gateway = (seen.get("gateway-a") or {}).get("HostConfig", {}).get("Memory")
            rows.append({"label": label, "side": record["side"], "control_api_memory": memory,
                         "control_api_memory_max": memory_max, "gateway_memory": gateway,
                         "verdict": record.get("verdict")})
        return rows

    def case_idle0(self, case, spec):
        records = self.pair_runs(case, spec["labels"], spec["cell"])
        parameters = self.prereg["cells"][spec["cell"]]["parameters"]
        rows = []
        for label, (_k, _letter, record) in sorted(records.items()):
            base = HERE / "runs" / label
            if (base / "loadgen").exists() or record.get("loadgen_argv") is not None or "jar" in record:
                self.fail(label, "a load generator was prepared or started")
            hold = json.loads((base / "hold" / "hold.json").read_text(encoding="utf-8"))
            span = hold["hold_until_ns"] - hold["hold_from_ns"]
            if (hold.get("sessions"), hold.get("mode")) != (0, "idle") or span < int(parameters["duration_seconds"] * 1e9):
                self.fail(label, f"hold.json {hold}")
            pre = self.pre_idle(label, record, parameters["pre_idle_seconds"])
            if pre and pre["until_ns"] > hold["hold_from_ns"]:
                self.fail(label, "the hold started before the pre-load idle window ended")
            self.samplers_between(label, hold["hold_from_ns"], hold["hold_until_ns"])
            events = [line for line in (base / "services" / "events.jsonl").read_text().splitlines() if line.strip()]
            state = json.loads((base / "services" / "state.json").read_text())
            if events or any(row["restart_count"] or row["oom_killed"] for row in state.values()):
                self.fail(label, "service events during the hold")
            rows.append({"label": label, "side": record["side"], "hold_s": round(span / 1e9, 3),
                         "service_events": len(events), "verdict": record.get("verdict")})
        return rows

    def case_scrape(self, case, spec):
        records = self.pair_runs(case, spec["labels"], spec["cell"])
        parameters = self.prereg["cells"][spec["cell"]]["parameters"]
        rate, window = parameters["scrape_rate_per_endpoint"], parameters["window_seconds"]
        expected = int(round(rate * window))
        rows = []
        for label, (k, _letter, record) in sorted(records.items()):
            base = HERE / "runs" / label / "scrape"
            windows = json.loads((base / "windows.json").read_text(encoding="utf-8"))
            want_order = parameters["scrape_order"] if k % 2 == 0 else (
                "scrape-first" if parameters["scrape_order"] == "control-first" else "control-first")
            if windows.get("order") != want_order:
                self.fail(label, f"window order {windows.get('order')} for pair {k}, expected {want_order}")
            for name in ("control", "scrape"):
                w = windows[name]
                if w["until_ns"] - w["from_ns"] != int(round(window * 1e9)) or w.get("seen_until_ns", 0) < w["until_ns"]:
                    self.fail(label, f"{name} window is cut short or not {window} s")
            pinned = (record.get("pin") or {}).get("sched_setaffinity")
            if not pinned or windows.get("cpu_affinity") != sorted(pinned):
                self.fail(label, f"sender CPU affinity {windows.get('cpu_affinity')} is not the pinned {pinned}")
            pre = self.pre_idle(label, record, parameters["pre_idle_seconds"])
            if pre and pre["until_ns"] > min(windows["control"]["from_ns"], windows["scrape"]["from_ns"]):
                self.fail(label, "a window started before the pre-load idle window ended")
            addresses = {name: ((record.get("services") or {}).get(name) or {}).get("address") for name in APP}
            for endpoint in windows["endpoints"]:
                service, path = endpoint["name"].split("/", 1)
                want = f"http://{addresses.get(service)}:{SCRAPE_ENDPOINTS[endpoint['name']]}/{path}"
                if endpoint["url"] != want:
                    self.fail(label, f"endpoint {endpoint['name']} url {endpoint['url']} is not the container address")
            requests = read_csv_gz(base / "requests.csv.gz")
            counts = {name: 0 for name in SCRAPE_ENDPOINTS}
            errors = {name: 0 for name in SCRAPE_ENDPOINTS}
            lags, in_control = [], 0
            control, scrape = windows["control"], windows["scrape"]
            for row in requests:
                name = row["endpoint"]
                if name not in counts:
                    self.fail(label, f"request to {name}")
                    continue
                counts[name] += 1
                if row["error"] or not row["status"] or int(row["status"]) != 200:
                    errors[name] += 1
                intended, sent, done = int(row["intended_ns"]), int(row["sent_ns"]), int(row["done_ns"])
                if not scrape["from_ns"] <= intended < scrape["until_ns"]:
                    self.fail(label, f"request due at {intended} outside the scrape window")
                if sent < control["until_ns"] and done > control["from_ns"]:
                    in_control += 1
                lags.append(sent - intended)
            for name, count in counts.items():
                if abs(count - expected) > 1:
                    self.fail(label, f"{name}: {count} requests, expected {expected} +- 1")
            if in_control:
                self.fail(label, f"{in_control} requests inside the control window")
            p99 = nearest_rank(lags, 0.99)
            if p99 is None or p99 > LAG_LIMIT_NS:
                self.fail(label, f"sender lag p99 {p99} ns above {LAG_LIMIT_NS}")
            cpus = windows.get("cpu_affinity") or []
            rows.append({"label": label, "pair": k, "side": record["side"], "order": windows["order"],
                         "cpus": f"{cpus[0]}-{cpus[-1]}" if cpus == list(range(cpus[0], cpus[-1] + 1)) else cpus,
                         "per_endpoint": sorted(set(counts.values())), "errors": sum(errors.values()),
                         "in_control": in_control, "lag_p50_us": round(nearest_rank(lags, 0.5) / 1000, 1),
                         "lag_p99_us": round(p99 / 1000, 1) if p99 is not None else None,
                         "lag_max_us": round(max(lags) / 1000, 1) if lags else None})
        return rows

    def case_startup(self, case, spec):
        cell = spec["cell"]
        rows = []
        for label in spec["labels"]:
            record = self.run(label)
            if record is None:
                continue
            entry = self.common(label, record, cell)
            results = json.loads((HERE / "runs" / label / "startup.json").read_text(encoding="utf-8"))
            sides = [row["side"] for row in results]
            if sides != ["go", "java"]:
                self.fail(label, f"repetition sides {sides}, expected go then java (order AB)")
            by_tag = {(rec["service"], rec["side"]): rec["image_id"] for rec in self.images}
            for row in results:
                checked = sorted(row.get("verified_stack") or {})
                if checked != ["control-api", "migrate", "postgres", "redis"]:
                    self.fail(label, f"repetition {row['repetition']} verified {checked}")
                for name, seen in (row.get("verified_stack") or {}).items():
                    want = entry["limits"][name]
                    if int((seen.get("HostConfig") or {}).get("Memory") or 0) != want["memory"]:
                        self.fail(label, f"repetition {row['repetition']} {name} Memory differs from the cell")
                    if name != "migrate" and (seen.get("cgroup") or {}).get("memory.max") != str(want["memory"]):
                        self.fail(label, f"repetition {row['repetition']} {name} memory.max differs from the cell")
                if row.get("image_id") != by_tag[("control-api", row["side"])]:
                    self.fail(label, f"repetition {row['repetition']} image id is not images.json's")
                rows.append({"label": label, "repetition": row["repetition"], "side": row["side"],
                             "started_at_to_ready_ms": round(row["started_at_to_ready_ms"], 1),
                             "control_api_memory_max": (row["verified_stack"]["control-api"].get("cgroup") or {})
                             .get("memory.max")})
        return rows

    def case_refused(self, case, spec):
        rows = []
        for label in spec["labels"]:
            record = self.run(label)
            if record is None:
                continue
            self.common(label, record, spec["cell"], passed=False)
            error = (record.get("failure") or {}).get("error") or ""
            if record.get("verdict") != "failed" or spec["field"] + " differs" not in error:
                self.fail(label, f"expected a refusal naming {spec['field']}, got {record.get('verdict')}: {error}")
            base = HERE / "runs" / label
            if (base / "compose-up.log").exists() or "services" in record or record.get("verified_stack"):
                self.fail(label, "the refused run reached compose")
            rows.append({"label": label, "verdict": record.get("verdict"), "error": error,
                         "overrides": record.get("overrides")})
        return rows

    # --- whole directory -------------------------------------------------------------------------------------
    def inspect(self):
        handlers = {"open": self.case_open, "open-repeat": self.case_open, "control-api": self.case_control_api,
                    "idle-0": self.case_idle0, "scrape": self.case_scrape, "startup": self.case_startup,
                    "refused": self.case_refused}
        planned = set()
        for case, spec in self.plan["cases"].items():
            planned.update(spec["labels"])
            self.model["cases"][case] = {"cell": spec["cell"], "rows": handlers[spec["kind"]](case, spec)}
        repeat = self.plan["cases"].get("open-repeat")
        if repeat:
            first = self.prereg["cells"][repeat["cell"]]["parameters"]["first"]
            starts = [self.run(label)["start"] for label in repeat["labels"] if self.run(label)]
            if [PAIR_LABEL.search(label).group(1) for label in repeat["labels"]] != ["1", "1"]:
                self.fail("open-repeat", "the repeat is not pair 1")
            if len(starts) == 2 and not starts[0] < starts[1]:
                self.fail("open-repeat", "the repeat's halves did not run in the listed order")
            if PAIR_LABEL.search(repeat["labels"][0]).group(2).upper() == first:
                self.fail("open-repeat", "pair 1 must start with the side that is not first")
        other = self.plan.get("other_attempts") or {}
        runs = sorted(path.name for path in (HERE / "runs").iterdir() if path.is_dir())
        for label in runs:
            if label not in planned and label not in other:
                self.fail(label, "published under runs/ but neither planned nor listed in other_attempts")
        for label in planned | set(other):
            if label not in runs:
                self.fail(label, "listed in plan.json but not published under runs/")
        for label, reason in other.items():
            record = self.run(label)
            if record is not None and record.get("prereg_sha256") not in (None, self.digest):
                self.fail(label, "prereg_sha256 is not prereg.json's")
        self.model["other_attempts"] = other
        superseded = HERE / "superseded"
        self.model["superseded"] = sorted(p.name for p in superseded.iterdir() if p.is_dir()) \
            if superseded.is_dir() else []
        self.model["superseded_prereg"] = {
            p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(superseded.glob("prereg-*.json"))
        } if superseded.is_dir() else {}
        ids = {rec["tag"]: rec["image_id"] for rec in self.images}
        if ids != self.prereg["image_ids"]:
            self.fail("images.json", "image ids differ from prereg.json")
        return self.problems, self.model


def render(model):
    lines = [
        "# P4-16 instrument self-test",
        "",
        "Generated by `check.py --render` from the published attempts. Instrument evidence only: not a result and",
        "not a decision threshold. `python3 -B check.py` recomputes every value below from the raw files and fails",
        "when this file differs.",
        "",
        f"- prereg.json SHA-256: `{model['prereg_sha256']}` (every run below records it)",
        f"- code fingerprint: `{model['fingerprint']}`",
        "",
    ]
    titles = {
        "open": "Open-loop pair 0 through `pairs --only-pair 0`, with a pre-load idle window",
        "open-repeat": "Single-pair repeat of pair 1 (`pairs --only-pair 1`, a new label prefix)",
        "control-api": "control-api memory override 384 MiB with a gateway override",
        "idle-0": "Idle with 0 sessions (no load generator, `hold/hold.json`)",
        "scrape": "Scrape load (`scrape/requests.csv.gz`, `scrape/windows.json`)",
        "startup": "Start to /readyz with `--prereg` (control-api, order AB)",
        "refused": "A run whose limits differ from its cell, refused before compose",
    }
    for case, data in model["cases"].items():
        rows = data["rows"]
        lines.append(f"## {case}: {titles.get(case, case)}")
        lines.append("")
        lines.append(f"Cell `{data['cell']}`.")
        lines.append("")
        if rows:
            keys = list(rows[0])
            lines.append("| " + " | ".join(keys) + " |")
            lines.append("|" + "---|" * len(keys))
            for row in rows:
                lines.append("| " + " | ".join(str(row[key]) for key in keys) + " |")
        lines.append("")
    if model.get("other_attempts"):
        lines.append("## Other attempts on this fingerprint")
        lines.append("")
        for label, reason in model["other_attempts"].items():
            lines.append(f"- `{label}`: {reason}")
        lines.append("")
    if model.get("superseded"):
        lines.append("## Superseded attempts (earlier code, not counted)")
        lines.append("")
        lines.append(", ".join(f"`{name}`" for name in model["superseded"]))
        lines.append("")
    if model.get("superseded_prereg"):
        lines.append("The superseded attempts were compared with these earlier prereg.json files (SHA-256):")
        lines.append("")
        for name, digest in model["superseded_prereg"].items():
            lines.append(f"- `superseded/{name}`: `{digest}`")
        lines.append("")
    return "\n".join(lines)


def main(argv):
    problems, model = Check().inspect()
    text = render(model)
    readme = HERE / "README.md"
    if "--render" in argv:
        readme.write_text(text, encoding="utf-8")
    elif not readme.is_file() or readme.read_text(encoding="utf-8") != text:
        problems.append("README.md differs from check.py --render")
    for problem in problems:
        print(problem)
    print(f"{len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
