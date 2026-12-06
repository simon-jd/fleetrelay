#!/usr/bin/env python3
"""Summarize one lab reliability attempt for P4-14: verdict, stack start-up time, postgres health against readiness.

Inputs (all from ignored build/ output):
  --run-json     the attempt record written by java/scripts/lab-run (DIR/run.json)
  --compose-log  DIR/raw/reliability-compose.log (`docker compose logs` of the attempt)
  --events       `docker events --format '{{json .}}'` filtered to the attempt's compose project, captured while
                 the attempt ran

Outputs (for committing; no path, host or account name):
  <out>.json  verdict, exit codes, scenarios, cleanup, image ids, tool versions, git SHA, the start-up figures
  <out>.tsv   the container lifecycle events of the project (UTC time, service, action); exec and attach events,
              which every health check produces, are left out

Start-up figures (all from the first `docker compose up -d --wait` of the attempt):
  stack_startup_s           first container `create` to the moment the last service of the default profile was
                            ready: its first `health_status: healthy` when it has a health check, `migrate`'s first
                            `die` (it must complete), otherwise its first `start`. A service counts as having a
                            health check when the attempt's events contain any `health_status` event for it; this
                            covers checks declared in the compose file and checks built into the image (the Java
                            device simulator's), and nothing about which service has one is hard-coded
  healthchecked_services    the services that count as having a health check, by the rule above
  postgres_health_minus_ready_ms
                            the postgres container's first `health_status: healthy` event minus the first
                            "database system is ready to accept connections" logged after the first
                            "listening on IPv4 address" line (the real server; the temporary server never listens
                            on TCP). Negative means compose was told postgres was healthy before the real server
                            accepted connections, the race P4-14 removes.
  migrate_start_minus_ready_ms
                            `migrate`'s first `start` minus the same readiness line.

Run with `python3 -B`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys

LIFECYCLE = {"create", "start", "die", "kill", "stop", "restart", "destroy", "oom", "pause", "unpause",
             "health_status: healthy", "health_status: unhealthy", "health_status: starting"}
DEFAULT_PROFILE = {"postgres", "redis", "migrate", "control-api", "gateway-a", "gateway-b", "dispatcher",
                   "prometheus", "grafana", "device-1", "device-2", "device-3", "device-4"}
LOG_TIME = re.compile(r"^postgres-1\s+\|\s+(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) UTC \[\d+\] LOG:\s+(.*)$")


def utc(ns: int) -> str:
    return dt.datetime.fromtimestamp(ns / 1e9, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def read_events(path: str) -> list[tuple[int, str, str]]:
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            event = json.loads(line)
            if event.get("Type") != "container":
                continue
            action = event.get("Action") or event.get("status") or ""
            if action not in LIFECYCLE:
                continue
            service = ((event.get("Actor") or {}).get("Attributes") or {}).get("com.docker.compose.service", "?")
            rows.append((int(event["timeNano"]), service, action))
    rows.sort()
    return rows


def real_ready_ns(compose_log: str) -> int | None:
    listening = False
    with open(compose_log, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            m = LOG_TIME.match(line.rstrip("\n"))
            if not m:
                continue
            stamp, message = m.groups()
            if message.startswith("listening on IPv4 address"):
                listening = True
            elif listening and message.startswith("database system is ready to accept connections"):
                when = dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=dt.timezone.utc)
                return int(when.timestamp() * 1000) * 1_000_000
    return None


def first(rows, service, action):
    return next((t for t, s, a in rows if s == service and a == action), None)


def startup(rows, ready_ns):
    creates = [t for t, _, a in rows if a == "create"]
    healthchecked = sorted({s for _, s, a in rows if a.startswith("health_status:")} & DEFAULT_PROFILE)
    ready_at = {}
    for service in sorted(DEFAULT_PROFILE):
        if service in healthchecked:
            ready_at[service] = first(rows, service, "health_status: healthy")
        elif service == "migrate":
            ready_at[service] = first(rows, service, "die")
        else:
            ready_at[service] = first(rows, service, "start")
    missing = sorted(s for s, t in ready_at.items() if t is None)
    out = {"services_never_ready": missing, "healthchecked_services": healthchecked}
    if creates and not missing:
        last = max(ready_at, key=lambda s: ready_at[s])
        out["stack_startup_s"] = round((ready_at[last] - min(creates)) / 1e9, 3)
        out["last_ready_service"] = last
    healthy = first(rows, "postgres", "health_status: healthy")
    migrate = first(rows, "migrate", "start")
    out["postgres_real_server_ready_utc"] = None if ready_ns is None else utc(ready_ns)
    out["postgres_first_healthy_utc"] = None if healthy is None else utc(healthy)
    if ready_ns is not None and healthy is not None:
        out["postgres_health_minus_ready_ms"] = round((healthy - ready_ns) / 1e6, 1)
    if ready_ns is not None and migrate is not None:
        out["migrate_start_minus_ready_ms"] = round((migrate - ready_ns) / 1e6, 1)
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--run-json", required=True)
    parser.add_argument("--compose-log", required=True)
    parser.add_argument("--events", required=True)
    parser.add_argument("--out", required=True, help="output prefix; writes <out>.json and <out>.tsv")
    args = parser.parse_args(argv)
    with open(args.run_json, encoding="utf-8") as fh:
        run = json.load(fh)
    rows = read_events(args.events)
    summary = {
        "label": run.get("label"),
        "runner": run.get("runner"),
        "start": run.get("start"),
        "end": run.get("end"),
        "verdict": run.get("verdict"),
        "exit_code": run.get("exit_code"),
        "lab_exit": run.get("lab_exit"),
        "image_set": run.get("image_set"),
        "build": run.get("build"),
        "git_sha": run.get("git_sha"),
        "fingerprint": run.get("fingerprint"),
        "command": run.get("command"),
        "versions": run.get("versions"),
        "images": run.get("images"),
        "scenarios": run.get("scenarios"),
        "problems": run.get("problems"),
        "provenance_ok": (run.get("provenance") or {}).get("ok"),
        "cleanup": {k: v for k, v in (run.get("cleanup") or {}).items() if k != "log"},
        "startup": startup(rows, real_ready_ns(args.compose_log)),
    }
    with open(args.out + ".json", "w", encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2, sort_keys=True)
        fh.write("\n")
    with open(args.out + ".tsv", "w", encoding="utf-8") as fh:
        fh.write("utc\tservice\taction\n")
        for t, service, action in rows:
            fh.write(f"{utc(t)}\t{service}\t{action}\n")
    print(json.dumps(summary["startup"], sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
