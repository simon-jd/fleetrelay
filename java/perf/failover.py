"""Failover timer (P5-1 Scope 6, for P5-9): with the stack under a closed load, one gateway is SIGKILLed; for every
device that had its open session on that gateway, the time from the kill to the device's next session on another
gateway and to its next acknowledged command.

This module holds the queries and the computation, the measure callback (measure) and the runner entry:

  java/perf/failover.py run --label LABEL --images IMAGES [--side go|java] [--gateway gateway-a|gateway-b]
                            [--warmup SECONDS] [--settle SECONDS] [--prereg P [--cell C] [--variant A|B]] [overrides]
  java/perf/failover.py pairs --label-prefix P --prereg F [--cell C] --images-a A --images-b B   (P5-15)

`run` makes one perfkit attempt (java/perf/modecli.py: the phase-4 runner rules, the phase-5 label and prereg rules,
the overrides); its parameters (mode failover, side, gateway, warmup_s, settle_s) are recorded in run.json and
compared with prereg.json. In the attempt the stack comes up, the closed load runs, the gateway is killed
(`docker kill --signal KILL`, the kill time taken from the host clock just before the call) and the tables are read
with `psql -At` in the PostgreSQL container after the load has ended.

Timestamps:
- the kill: the host's clock (microseconds since the epoch) just before `docker kill` is called; the container's
  die event time is recorded next to it by the runner;
- a session: device_sessions.started_at, written by the gateway that accepted the session (its own clock);
- an acknowledged command: commands.updated_at of a SUCCEEDED command, written when the acknowledgement was stored
  (as P4-2 times submission to acknowledgement), and, when the runner supplies them, the client's first observation
  of SUCCEEDED for the device after the kill.
All clocks are the one host's clock (the containers share its kernel clock).

A device counts as affected when a session of it on the killed gateway was open at the kill (started at or before
it, not ended before it). For each affected device the result gives reconnect_ms (kill to the first session started
after the kill on another gateway) and ack_ms (kill to the first command acknowledged after the kill whose last
attempt went to another gateway); a device without either is listed as incomplete, and the run is complete only when
no affected device is incomplete and at least one device was affected.
"""
import math

US = 1_000_000


def sessions_query():
    """Every session row: device_id|gateway_id|session_generation|started_us|ended_us (empty when open)."""
    return ("SELECT device_id, gateway_id, session_generation,"
            " (EXTRACT(EPOCH FROM started_at)*1000000)::bigint,"
            " CASE WHEN ended_at IS NULL THEN NULL ELSE (EXTRACT(EPOCH FROM ended_at)*1000000)::bigint END"
            " FROM device_sessions ORDER BY device_id, session_generation")


def acks_query(since_us):
    """SUCCEEDED commands updated at or after since_us: device_id|command_id|updated_us|last attempt's gateway."""
    if not isinstance(since_us, int) or isinstance(since_us, bool) or since_us < 0:
        raise ValueError(f"since_us must be a non-negative integer, got {since_us!r}")
    return ("SELECT c.device_id, c.command_id::text, (EXTRACT(EPOCH FROM c.updated_at)*1000000)::bigint,"
            " a.target_gateway_id"
            " FROM commands c LEFT JOIN command_attempts a ON a.command_id=c.command_id"
            " AND a.attempt=(SELECT MAX(attempt) FROM command_attempts WHERE command_id=c.command_id)"
            f" WHERE c.status='SUCCEEDED' AND c.updated_at >= to_timestamp({since_us} / 1000000.0)"
            " ORDER BY c.updated_at, c.command_id")


def _cell(value):
    value = value.strip()
    return None if value == "" else value


def parse_rows(text, columns):
    """Rows of `psql -At` output (| separated) with the given column count; ValueError on any other row."""
    rows = []
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        parts = line.split("|")
        if len(parts) != columns:
            raise ValueError(f"expected {columns} columns, got {line!r}")
        rows.append([_cell(p) for p in parts])
    return rows


def parse_sessions(text):
    return [{"device": r[0], "gateway": r[1], "generation": int(r[2]), "started_us": int(r[3]),
             "ended_us": None if r[4] is None else int(r[4])} for r in parse_rows(text, 5)]


def parse_acks(text):
    return [{"device": r[0], "command": r[1], "updated_us": int(r[2]), "gateway": r[3]} for r in parse_rows(text, 4)]


def _ms(delta_us):
    return round(delta_us / 1000.0, 3)


def _percentile(values, q):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(1, math.ceil(round(q * len(ordered) / 100.0, 9))) - 1]


def summary(values):
    return {"count": len(values), "max": max(values) if values else None, "p50": _percentile(values, 50),
            "p90": _percentile(values, 90), "p99": _percentile(values, 99)}


def failover_times(kill_us, killed_gateway, sessions, acks, client_acks=None):
    """Per-device failover times and their summary (see the module text). client_acks: {device: microseconds of the
    client's first SUCCEEDED observation after the kill}, optional."""
    affected = sorted({s["device"] for s in sessions
                       if s["gateway"] == killed_gateway and s["started_us"] <= kill_us
                       and (s["ended_us"] is None or s["ended_us"] >= kill_us)})
    devices = []
    for device in affected:
        later = sorted((s for s in sessions if s["device"] == device and s["started_us"] > kill_us
                        and s["gateway"] != killed_gateway), key=lambda s: (s["started_us"], s["generation"]))
        acked = sorted((a for a in acks if a["device"] == device and a["updated_us"] > kill_us
                        and a["gateway"] is not None and a["gateway"] != killed_gateway),
                       key=lambda a: (a["updated_us"], a["command"]))
        record = {"device": device,
                  "session": later[0] if later else None,
                  "reconnect_ms": _ms(later[0]["started_us"] - kill_us) if later else None,
                  "ack_command": acked[0]["command"] if acked else None,
                  "ack_ms": _ms(acked[0]["updated_us"] - kill_us) if acked else None,
                  "client_ack_ms": None}
        if client_acks and client_acks.get(device) is not None:
            record["client_ack_ms"] = _ms(client_acks[device] - kill_us)
        record["complete"] = record["reconnect_ms"] is not None and record["ack_ms"] is not None
        devices.append(record)
    incomplete = [d["device"] for d in devices if not d["complete"]]
    return {"kill_us": kill_us, "killed_gateway": killed_gateway, "affected": affected, "devices": devices,
            "incomplete": incomplete, "complete": bool(affected) and not incomplete,
            "reconnect_ms": summary([d["reconnect_ms"] for d in devices if d["reconnect_ms"] is not None]),
            "ack_ms": summary([d["ack_ms"] for d in devices if d["ack_ms"] is not None]),
            "client_ack_ms": summary([d["client_ack_ms"] for d in devices if d["client_ack_ms"] is not None])}


# --- the perf side: closed load, kill, tables (P5-1 scope 6) -----------------------------------------------------

import contextlib as _contextlib
import json as _json
import os as _os
import pathlib as _pathlib
import subprocess as _subprocess
import sys as _sys
import threading as _threading
import time as _time
import uuid as _uuid

RESULT_FILE = "failover.json"
PG_USER = "fleetrelay"  # tests/docker/compose.yml POSTGRES_USER and POSTGRES_DB
PG_DB = "fleetrelay"
GATEWAYS = ("gateway-a", "gateway-b")
# perfkit runs a measure callback on the runner's CPUs (28-31); a load the callback starts runs on 20-27.
LOAD_CPUS = tuple(range(20, 28))


@_contextlib.contextmanager
def load_cpus(cpus=LOAD_CPUS, get=None, put=None):
    """The block runs with the calling thread on `cpus` (threads it starts inherit them); yields the affinity read
    back, and puts the thread's own affinity back afterwards."""
    get = get or (lambda: _os.sched_getaffinity(0))
    put = put or (lambda wanted: _os.sched_setaffinity(0, wanted))
    before = set(get())
    put(set(cpus))
    try:
        yield sorted(int(cpu) for cpu in get())
    finally:
        put(before)


def container_state(container, run=None):
    """docker inspect's State of a container (Status, ExitCode, OOMKilled, StartedAt, FinishedAt), or the error."""
    code, out, err = (run or _docker)(["docker", "inspect", "--format", "{{json .State}}", container])
    if code != 0:
        return {"error": f"docker inspect exited {code}: {str(err).strip()}"}
    try:
        state = _json.loads(out)
    except ValueError:
        return {"error": f"docker inspect printed {str(out).strip()[:200]!r}"}
    if not isinstance(state, dict):
        return {"error": "docker inspect printed no State"}
    return {key: state.get(key) for key in ("Status", "ExitCode", "OOMKilled", "StartedAt", "FinishedAt")}


def _closedloop():
    """java/perf/closedloop/closedloop.py: P4-2's workload constants and HTTP helper (lease, submit, poll)."""
    directory = str(_pathlib.Path(__file__).resolve().parent / "closedloop")
    if directory not in _sys.path:
        _sys.path.insert(0, directory)
    import closedloop
    return closedloop


def _docker(argv, timeout=120):
    proc = _subprocess.run(argv, stdin=_subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr


def psql(postgres_container, sql, run=None):
    """`psql -At` in the PostgreSQL container; RuntimeError on a non-zero exit."""
    code, out, err = (run or _docker)(["docker", "exec", postgres_container, "psql", "-U", PG_USER, "-d", PG_DB,
                                       "-At", "-v", "ON_ERROR_STOP=1", "-c", sql])
    if code != 0:
        raise RuntimeError(f"psql in {postgres_container} exited {code}: {str(err).strip()}")
    return out


class CommandLoop:
    """The closed load the failover timer runs under: every device keeps one command in flight (lease, submit,
    poll to a terminal status or the per-command limit, then the next), with P4-2's request body, token, paths and
    limits, against control-api's container address. Each command's outcome and the client's wall clock (microseconds)
    of each SUCCEEDED it saw are kept; a failed submit or command is recorded and the device goes on."""

    def __init__(self, base_url, devices=None, *, http=None, sql=None, wall_us=None, sleep=None, monotonic=None,
                 poll_s=None, command_timeout_s=None):
        cl = _closedloop()
        self.cl = cl
        self.base = base_url
        self.devices = tuple(devices or cl.DEVICE_IDS)
        self.http = http or cl.default_http
        self.sql = sql
        self.wall_us = wall_us or (lambda: _time.time_ns() // 1000)
        self.sleep = sleep or _time.sleep
        self.monotonic = monotonic or _time.monotonic
        self.poll_s = cl.POLL_INTERVAL_SECONDS if poll_s is None else poll_s
        self.command_timeout_s = cl.COMMAND_TIMEOUT_SECONDS if command_timeout_s is None else command_timeout_s
        self.stopping = _threading.Event()
        self.rows = []
        self.errors = []
        self._lock = _threading.Lock()
        self._threads = []

    def lease(self, device):
        cl = self.cl
        code, body = self.http(self.base, cl.LEASE_ACQUIRE_PATH, {"device_id": device}, cl.OPERATOR_TOKEN, 3)
        if code not in (200, 201) or not isinstance(body, dict) or "lease_id" not in body:
            raise RuntimeError(f"lease acquire failed for {device}: {(code, body)!r}")
        if self.sql is not None:
            self.sql(cl.LEASE_SQL.format(lease_id=cl.canonical_uuid(body["lease_id"])))
        return body["lease_id"]

    def one(self, device, lease_id):
        cl = self.cl
        import datetime as dt
        request = {"device_id": device, "lease_id": lease_id, "idempotency_key": str(_uuid.uuid4()),
                   "command_type": cl.COMMAND_TYPE, "payload": dict(cl.PAYLOAD),
                   "delivery_policy": cl.DELIVERY_POLICY,
                   "expires_at": (dt.datetime.now(dt.timezone.utc) + cl.COMMAND_EXPIRES_IN).isoformat()}
        row = {"device": device, "command": None, "submitted_us": self.wall_us(), "status": None,
               "observed_us": None, "error": None}
        try:
            code, body = self.http(self.base, cl.COMMANDS_PATH, request, cl.OPERATOR_TOKEN, 3)
        except Exception as exc:  # a failed submit is a recorded row
            row["error"] = f"submit: {type(exc).__name__}: {exc}"
            return row
        command = body.get("command_id") if isinstance(body, dict) else None
        if not (200 <= code < 300) or not command:
            row["error"] = f"submit: {code}"
            return row
        row["command"] = command
        deadline = self.monotonic() + self.command_timeout_s
        while self.monotonic() < deadline:
            try:
                code, body = self.http(self.base, cl.COMMAND_PATH_PREFIX + command, None, cl.OPERATOR_TOKEN, 3)
            except Exception:
                code, body = None, None
            status = body.get("status") if code == 200 and isinstance(body, dict) else None
            if status == cl.TERMINAL_SUCCESS or status in cl.TERMINAL_FAILURES:
                row.update(status=status, observed_us=self.wall_us())
                return row
            self.sleep(self.poll_s)
        row["error"] = "timeout"
        return row

    def _worker(self, device):
        try:
            lease_id = self.lease(device)
            while not self.stopping.is_set():
                row = self.one(device, lease_id)
                with self._lock:
                    self.rows.append(row)
                if row["error"] and row["command"] is None:
                    self.sleep(self.poll_s)
        except Exception as exc:
            with self._lock:
                self.errors.append(f"{device}: {type(exc).__name__}: {exc}")

    def start(self):
        for device in self.devices:
            thread = _threading.Thread(target=self._worker, args=(device,), name=f"failover-{device}", daemon=True)
            self._threads.append(thread)
            thread.start()

    def stop(self, timeout_s=None):
        self.stopping.set()
        limit = self.command_timeout_s + 10 if timeout_s is None else timeout_s
        for thread in self._threads:
            thread.join(limit)
        return [t.name for t in self._threads if t.is_alive()]

    def first_success_after(self, kill_us):
        """{device: wall microseconds of the client's first SUCCEEDED observation after kill_us}."""
        found = {}
        for row in sorted(self.rows, key=lambda r: r["observed_us"] or 0):
            if row["status"] == self.cl.TERMINAL_SUCCESS and row["observed_us"] and row["observed_us"] > kill_us:
                found.setdefault(row["device"], row["observed_us"])
        return found


def measure(gateway, warmup_s=30.0, settle_s=60.0, *, load=None, run=None, wall_us=None, sleep=None, affinity=None):
    """A measure callback for perfkit.run_measurement (P5-1 scope 6, the perf side; for P5-9): with the stack under
    the closed load (CommandLoop against control-api's container address), after warmup_s the gateway's container
    is killed with SIGKILL (`docker kill --signal KILL`; kill_us is the host clock just before the call); the load
    goes on for settle_s, then stops; device_sessions and the acknowledged commands are read with psql in the
    PostgreSQL container and failover_times computes the per-device times. The load's threads run on the load
    generators' CPUs (load_cpus; `affinity` replaces it in tests). Writes failover.json (the times, the load's rows
    and errors, the session and acknowledgement rows) in the attempt directory and the summary, with the killed
    container's State (its FinishedAt is the die time; ExitCode 137 for SIGKILL), to run.json as failover. Returns 0
    when the result is complete (at least one affected device, none incomplete), the load had no worker error and
    every load thread ended, else 1."""
    if gateway not in GATEWAYS:
        raise ValueError(f"gateway must be one of {', '.join(GATEWAYS)}")
    for name, value in (("warmup_s", warmup_s), ("settle_s", settle_s)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"{name} must be a positive number of seconds")
    run = run or _docker
    wall_us = wall_us or (lambda: _time.time_ns() // 1000)
    sleep = sleep or _time.sleep

    def callback(attempt, records):
        api = (records.get("control-api") or {}).get("address")
        postgres = (records.get("postgres") or {}).get("container_id")
        target = (records.get(gateway) or {}).get("container_id")
        if not api or not postgres or not target:
            raise RuntimeError("control-api address, postgres and gateway containers are required")
        host = f"[{api}]" if ":" in api else api
        loop = (load or CommandLoop)(f"http://{host}:8080", sql=lambda text: psql(postgres, text, run=run))
        try:
            with (affinity or load_cpus)() as cpus:
                loop.start()
            sleep(warmup_s)
            kill_us = wall_us()
            code, _out, err = run(["docker", "kill", "--signal", "KILL", target])
            if code != 0:
                raise RuntimeError(f"docker kill {gateway} exited {code}: {str(err).strip()}")
            killed_us = wall_us()
            sleep(settle_s)
        finally:
            alive = loop.stop()
        sessions = parse_sessions(psql(postgres, sessions_query(), run=run))
        acks = parse_acks(psql(postgres, acks_query(kill_us), run=run))
        result = failover_times(kill_us, gateway, sessions, acks, client_acks=loop.first_success_after(kill_us))
        result.update(kill_call_us=killed_us - kill_us, warmup_s=warmup_s, settle_s=settle_s,
                      load_errors=list(loop.errors), load_threads_alive=alive, load_cpus=cpus,
                      commands=len(loop.rows), killed_state=container_state(target, run=run))
        document = dict(result, load_rows=loop.rows, sessions=sessions, acks=acks)
        (attempt.out / RESULT_FILE).write_text(_json.dumps(document, indent=2, sort_keys=True) + "\n")
        attempt.record["failover"] = dict({k: v for k, v in result.items() if k != "devices"},
                                          file=RESULT_FILE, gateway=gateway)
        attempt.save()
        return 0 if result["complete"] and not loop.errors and not alive else 1
    return callback


PAIR_PARAMETERS = ("gateway", "warmup_s", "settle_s")


def measure_from_parameters(parameters):
    """P5-15 pairs: the measure callback of a failover cell's parameters (exactly PAIR_PARAMETERS)."""
    if sorted(parameters) != sorted(PAIR_PARAMETERS):
        raise ValueError(f"a failover cell's parameters are {', '.join(PAIR_PARAMETERS)} (with mode, side, pairs "
                         f"and first), got {sorted(parameters)}")
    return measure(parameters["gateway"], parameters["warmup_s"], parameters["settle_s"])


def main(argv=None):
    """`run`: one failover attempt; `pairs` (P5-15): the AB/BA schedule of one prereg cell (see the module text)."""
    import argparse
    argv = list(_sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="failover.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run", help="one failover attempt")
    pairs_p = sub.add_parser("pairs", help="P5-15: the AB/BA schedule of one prereg cell")
    here = str(_pathlib.Path(__file__).resolve().parent)
    if here not in _sys.path:
        _sys.path.insert(0, here)
    import modecli
    modecli.add_arguments(run_p)
    run_p.add_argument("--gateway", choices=GATEWAYS, default="gateway-a")
    run_p.add_argument("--warmup", type=float, default=30.0, help="seconds of load before the kill")
    run_p.add_argument("--settle", type=float, default=60.0, help="seconds of load after the kill")
    modecli.add_pair_arguments(pairs_p)
    args = parser.parse_args(argv)
    if args.cmd == "pairs":
        return modecli.run_pairs(args, "failover", measure_from_parameters)
    try:
        callback = measure(args.gateway, args.warmup, args.settle)
    except ValueError as exc:
        print(f"failover: {exc}", file=_sys.stderr)
        return 2
    return modecli.run(args, "failover", {"gateway": args.gateway, "warmup_s": args.warmup,
                                          "settle_s": args.settle}, callback)


if __name__ == "__main__":
    _sys.exit(main())
