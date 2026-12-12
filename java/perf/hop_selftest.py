"""Replay the published P6-1 instrument runs. evidence/check.py calls check() with its own directory."""
import copy
import csv
import gzip
import json
import tempfile
from pathlib import Path

import hops
import methodtrace
import variants


def read(path):
    return json.loads(path.read_text())


def unpack(path):
    with gzip.open(path, "rt", newline="") as stream:
        return stream.read()


def gateway_hops(segments):
    """p50 and p99 of the two hops through the traced gateway code, in the steady window.

    The end-to-end latency is no measure of the tracing overhead. At 4 commands per second every command of a run waits
    for the dispatcher's 250 ms outbox scan at the same phase, and that phase differs from run to run.
    """
    steady = segments["steady"]["segments_us"]
    return {f"{name}_{p}": steady[name][p] for p in ("p50", "p99")
            for name in ("published_us_to_receipt_us", "ack_sent_us_to_ack_status_us")}


def closed_inputs(directory, meta):
    clients = {}
    for r in csv.DictReader(unpack(directory / meta["csv"]).splitlines()):
        if r["command_id"]:
            clients[r["command_id"]] = {"window": "steady", "outcome": r["failure_kind"] or r["final_status"],
                    **{name: int(r[col])//1000 if r[col] else None for name, col in
                       (("sent_us", "wall_submit_start_ns"), ("answered_us", "wall_submit_response_ns"))}}
    return clients


def check(evidence):
    evidence = Path(evidence)
    prereg = read(evidence / "prereg.json")
    trace_path = evidence / "trace-prereg.json"
    groups = {}
    tracing = {}
    paths = {}
    for role in ("closed-ab", "closed-aa", "open-on", "open-off", "trace-on", "trace-off"):
        dirs = sorted((evidence / "selftest" / role).glob("*/run.json"))
        want = 2 if role.startswith("closed") else 1
        if len(dirs) != want:
            raise ValueError(f"{role}: expected {want} successful self-test attempts")
        cell_path = trace_path if role.startswith("trace") else evidence / "prereg.json"
        cell = read(cell_path)["cells"][role]
        runs = []
        for path in dirs:
            run = read(path)
            root = path.parent
            if not run["label"].startswith("p6-1-st-") or run.get("exit_code") != 0 or run.get("void"):
                raise ValueError(f"{role}: invalid self-test label or attempt outcome")
            if run["prereg_sha256"] != hops_digest(cell_path) or run["prereg_cell"] != role:
                raise ValueError(f"{role}: preregistration differs")
            if role.startswith("closed"):
                metas = list(root.glob("*.run.json"))
                if len(metas) != 1:
                    raise ValueError("missing or ambiguous closed-loop workload")
                meta = read(metas[0])
                if meta["run_label"] != run["label"] or meta["verdict"] != "completed":
                    raise ValueError("closed-loop run identity differs")
                clients = closed_inputs(root, meta)
            else:
                directory = root / "loadgen"
                per_command = directory / "per-command.csv.gz"
                params = run["parameters"]
                if not params["hop_readout"] or bool(params.get("per_command_records")) != per_command.is_file():
                    raise ValueError(f"{role}: raw command artifact differs from preregistered option")
                if role in ("open-on", "open-off") and per_command.is_file() != (role == "open-on"):
                    raise ValueError(f"{role}: on/off control differs")
                clients = hops.client_rows(per_command, read(directory / "summary.json")) if per_command.is_file() else {}
            rows = hops.derive(unpack(root / "hop-db.jsonl.gz"), clients)
            if (not rows or hops.render(rows) != unpack(root / "hops.csv.gz")
                    or hops.statistics(rows) != read(root / "hop-segments.json")):
                raise ValueError(f"{role}: stored-row replay differs")
            if role in ("trace-on", "trace-off"):
                tracing[role] = gateway_hops(hops.statistics(rows))
                if None in tracing[role].values():
                    raise ValueError("tracing overhead requires steady receipt and ACK samples")
            traced = methodtrace.requested(run["overrides"].get("java_opts_append"))
            if traced != (role == "trace-on") or run.get("diagnostic", False) != cell.get("diagnostic", False):
                raise ValueError("diagnostic role differs")
            if traced:
                if run.get("diagnostic") is not True:
                    raise ValueError("missing diagnostic flag")
                for service, opts in run["overrides"]["java_opts_append"].items():
                    if methodtrace.requested({service: opts}):
                        entry = run["jvm_records"][service]
                        text, _ = methodtrace.read_recording(root / "jvm", entry["jfr"])
                        if text != unpack(root / "jvm" / entry["method_summary"]["file"]):
                            raise ValueError(f"{role}: method summary differs")
            elif not role.startswith("trace"):
                methodtrace.require_countable(run)
            runs.append(run)
            paths[role] = root
        groups[role] = runs
    for role in ("closed-ab", "closed-aa"):
        a, b = sorted(groups[role], key=lambda r: r["variant"])
        if (a["variant"], b["variant"]) != ("A", "B"):
            raise ValueError(f"{role}: missing or repeated variant")
        cell = prereg["cells"][role]
        observed = [{k: r[k] for k in ("overrides", "parameters", "variant", "limits", "cpusets", "image_ids")
                     if k in r} for r in (a, b)]
        if role == "closed-aa":
            if a["kind"] != b["kind"] or a["kind"] != "java-aa":
                raise ValueError("wrong A/A kind")
            variants.check_aa(*observed)
        else:
            key = cell["variant_key"]
            if len(variants.group_services(key) or ()) != 2:
                raise ValueError("self-test requires a two-service switch")
            variants.check_pair(*observed, key, values=cell["variants"])
    on, off = groups["trace-on"][0], groups["trace-off"][0]
    for key in ("parameters", "image_ids", "cpusets", "limits"):
        if on[key] != off[key]:
            raise ValueError(f"diagnostic on/off {key} differs")
    tracing["difference_us"] = {name: value - tracing["trace-off"][name] for name, value in tracing["trace-on"].items()}
    if tracing != read(evidence / "diagnostic-overhead.json"):
        raise ValueError("diagnostic overhead differs from the steady-window rows")
    left, right = groups["open-on"][0], groups["open-off"][0]
    if left["parameters"].get("rate") != right["parameters"].get("rate"):
        raise ValueError("open-loop on/off rate differs")

    negatives(groups, paths, prereg)


def refused(message, fn, exceptions=(ValueError, variants.VariantError)):
    try:
        fn()
    except exceptions as exc:
        if message not in str(exc):
            raise ValueError(f"control failed for a different reason: {exc}") from exc
        return
    raise ValueError(f"negative control passed unexpectedly: {message}")


def negatives(groups, paths, prereg):
    root = paths["open-on"]
    path = root / "loadgen" / "per-command.csv.gz"
    summary = read(root / "loadgen" / "summary.json")
    clients = hops.client_rows(path, summary)
    with tempfile.TemporaryDirectory() as tmp:
        broken = Path(tmp) / path.name
        hops.packed(broken, "\n".join(unpack(path).splitlines()[:-1]) + "\n")
        refused("count identity", lambda: hops.client_rows(broken, summary))
    raw = [json.loads(line) for line in unpack(root / "hop-db.jsonl.gz").splitlines()]
    command = next(i["row"] for i in raw if i["table"] == "commands" and i["row"]["status"] == "SUCCEEDED")
    first = next(i for i in raw if i["table"] == "command_attempts" and i["row"]["id"] == command["id"]
                 and i["row"]["attempt"] == 1)
    def replay(items):
        return hops.derive("\n".join(json.dumps(item) for item in items), clients)
    no_delivery = [i for i in raw if i["row"].get("business_key") != f"delivery:{command['id']}:1"]
    refused("missing delivery", lambda: replay(no_delivery))
    first["row"]["routed_us"] = command["created_us"] - 1001
    refused("routed_us before created_us", lambda: replay(raw))
    a, b = sorted(groups["closed-ab"], key=lambda r: r["variant"])
    key = prereg["cells"]["closed-ab"]["variant_key"]
    service = variants.group_services(key)[0]
    left = {"variant": "A", "overrides": a["overrides"]}
    right = {"variant": "B", "overrides": copy.deepcopy(b["overrides"])}
    right["overrides"]["java_opts_append"][service] = left["overrides"]["java_opts_append"][service]
    refused("same value", lambda: variants.check_pair(left, right, key, values=prereg["cells"]["closed-ab"]["variants"]))
    trace_opts = groups["trace-on"][0]["overrides"]["java_opts_append"]
    refused("diagnostic cell", lambda: methodtrace.diagnostic_cell({}, trace_opts))
    refused("counted table", lambda: methodtrace.require_countable(groups["trace-on"][0]))
    images = read(root / "images.json")
    entries = variants._entries(images)
    mixed = copy.deepcopy(entries)
    mixed[0]["git_sha"] = "0"*40 if entries[0]["git_sha"] != "0"*40 else "1"*40
    for two in (True, False):
        refused("one commit", lambda: variants.check_images_variants(entries, mixed, two_commits=two))


def hops_digest(path):
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()
