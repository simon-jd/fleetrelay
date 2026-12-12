"""Read post-workload stored rows in a single snapshot; replay the same joins offline."""
import csv
import gzip
import io
import json
import math
import subprocess
from collections import Counter
from pathlib import Path

CLIENT = ("intended_us", "sent_us", "answered_us", "receipt_us", "ack_sent_us")
STORED = ("created_us", "updated_us", "created_event_us", "created_consumed_us", "routed_us",
          "deadline_us", "delivery_created_us", "published_us", "dispatched_us", "ack_status_us")
COLUMNS = ("command_id", "device_id", "status", "window", "outcome", *CLIENT, *STORED)
SEGMENTS = (("intended_us", "sent_us"), ("sent_us", "answered_us"), ("sent_us", "created_us"),
            ("created_us", "routed_us"), ("routed_us", "published_us"), ("published_us", "receipt_us"),
            ("receipt_us", "ack_sent_us"), ("ack_sent_us", "ack_status_us"), ("created_us", "updated_us"))
OUTCOMES = {"received": "received", "timeout": "timeouts", "receipt_less_failure": "receipt_less_failures"}


def packed(path, text):
    path.write_bytes(gzip.compress(text.encode(), mtime=0))


def client_rows(path, summary):
    with gzip.open(path, "rt", newline="") as stream:
        rows = list(csv.DictReader(stream))
    counts = summary["counts"]
    found = Counter(row["outcome"] for row in rows)
    if (len(rows) != counts["submitted"] or set(found) - OUTCOMES.keys()
            or any(found[outcome] != counts[field] for outcome, field in OUTCOMES.items())):
        raise ValueError(f"per-command count identity differs: {dict(found)}")
    for window, count in summary.get("windows", {}).items():
        if window in ("steady", "warmup") and sum(r["window"] == window for r in rows) != count["counts"]["submitted"]:
            raise ValueError(f"per-command {window} count differs")
    by_id = {}
    for row in rows:
        if row["window"] not in ("warmup", "steady"):
            raise ValueError("unknown per-command window")
        # Duplicate REST ids own no second set of device/DB timestamps. Keep their submissions in the raw file.
        if row["command_id"] in by_id:
            duplicate = row if row["duplicate"] == "true" else by_id[row["command_id"]]
            if duplicate["duplicate"] != "true" or duplicate["outcome"] != "receipt_less_failure":
                raise ValueError("repeated primary submission")
        if row["command_id"] not in by_id or row["duplicate"] == "false":
            by_id[row["command_id"]] = {**row, **{name: int(row[name]) if row[name] else None for name in CLIENT}}
    return by_id


def derive(raw, clients):
    commands = {}
    attempts = {}
    events = {}
    for line in raw.splitlines():
        item = json.loads(line)
        table, row = item["table"], item["row"]
        id_ = row["id"]
        if table == "commands":
            target, key = commands, id_
        elif table == "command_attempts":
            target, key = attempts, (id_, row["attempt"])
        elif table == "outbox":
            target, key = events, (id_, row["business_key"])
        else:
            raise ValueError(f"unknown table {table}")
        if key in target:
            raise ValueError(f"duplicate {table} key {key}")
        target[key] = row
    missing = clients.keys() - commands.keys()
    if missing:
        raise ValueError(f"accepted command missing from snapshot: {min(missing)}")
    rows = []
    for id_, cmd in sorted(commands.items()):
        prefix = f"command:{id_}:"
        created = events.get((id_, prefix + "created"), {})
        first = attempts.get((id_, 1), {})
        delivery = events.get((id_, f"delivery:{id_}:1"), {})
        dispatched = events.get((id_, prefix + "DISPATCHED"), {})
        ack = events.get((id_, prefix + cmd["status"]), {}) if cmd["status"] in ("SUCCEEDED", "FAILED") else {}
        if created.get("kind") != "command.created":
            raise ValueError(f"{id_}: missing command.created")
        if first and delivery.get("kind") != "command.delivery":
            raise ValueError(f"{id_}: missing delivery outbox row")
        if delivery and not first or cmd["status"] == "SUCCEEDED" and not first:
            raise ValueError(f"{id_}: missing first attempt")
        if dispatched and (dispatched["kind"], dispatched["status"]) != ("command.status", "DISPATCHED"):
            raise ValueError(f"{id_}: wrong dispatched event")
        if cmd["status"] in ("SUCCEEDED", "FAILED") and (
                (ack.get("kind"), ack.get("status"), ack.get("created_us"))
                != ("command.status", cmd["status"], cmd["updated_us"])):
            raise ValueError(f"{id_}: terminal status row differs")
        client = clients.get(id_, {})
        row = {"command_id": id_, "device_id": cmd["device_id"], "status": cmd["status"],
               "window": client.get("window", "unclassified"), "outcome": client.get("outcome", ""),
               **{name: client.get(name) for name in CLIENT},
               "created_us": cmd["created_us"], "updated_us": cmd["updated_us"],
               "created_event_us": created["created_us"], "created_consumed_us": created["published_us"],
               "routed_us": first.get("routed_us"), "deadline_us": first.get("deadline_us"),
               "delivery_created_us": delivery.get("created_us"), "published_us": delivery.get("published_us"),
               "dispatched_us": dispatched.get("created_us"), "ack_status_us": ack.get("created_us")}
        for left, right in (("created_us", "routed_us"), ("routed_us", "published_us"), ("ack_sent_us", "ack_status_us")):
            if row[left] is not None and row[right] is not None and row[left] > row[right] + 1000:
                raise ValueError(f"{id_}: {right} before {left}")
        rows.append(row)
    return rows


def render(rows):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return output.getvalue()


def statistics(rows):
    result = {}
    for window in sorted({row["window"] for row in rows}):
        group = [r for r in rows if r["window"] == window]
        segments = {}
        for start, end in (*SEGMENTS, ("dispatched_us", "receipt_us")):
            times = sorted(r[end] - r[start] for r in group if r[start] is not None and r[end] is not None)
            segments[f"{start}_to_{end}"] = {"n": len(times), "missing": len(group)-len(times),
                "negative": sum(t < 0 for t in times),
                **{f"p{p}": times[math.ceil(len(times)*p/100)-1] if times else None for p in (50, 95, 99)}}
        result[window] = {"commands": len(group), "segments_us": segments}
    return result


def collect(out, sql, clients):
    out = Path(out)
    raw = sql(Path(__file__).with_name("hop_rows.sql").read_text())
    packed(out / "hop-db.jsonl.gz", raw)
    rows = derive(raw, clients)
    packed(out / "hops.csv.gz", render(rows))
    (out / "hop-segments.json").write_text(json.dumps(statistics(rows), indent=2, sort_keys=True) + "\n")


def postgres_reader(container):
    def read(query):
        result = subprocess.run(["docker", "exec", "-i", container, "psql", "-XAtq",
                                 "-v", "ON_ERROR_STOP=1", "-U", "fleetrelay", "-d", "fleetrelay"],
                                input=query, capture_output=True, text=True, timeout=120, check=True)
        return result.stdout
    return read
