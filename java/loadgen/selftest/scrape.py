"""Fixed-rate scrape load for the CloseWatch carry-over (P4-16 item 9).

Two windows of ``window_seconds`` on the attempt's stack, separated by ``settle_seconds``: a control window in
which nothing is sent and a scrape window in which one fixed-rate schedule per endpoint sends GETs to the
endpoint's container address. The order of the two windows is ``control-first`` or ``scrape-first``.

The schedule is open loop: endpoint e's request i is due at ``scrape.from_ns + offset_e + i * period_ns``
(offset_e spreads the endpoints over one period). One scheduler thread hands each request to a pool of pre-started
workers at its due time; a slow or failed response never moves a later due time. Each request opens its own
connection and has one deadline of ``request_timeout_seconds`` for the whole exchange (connect, request, status,
headers, body): the connect waits at most that long and every later send and receive at most what is left of it, so
a server answering byte by byte cannot keep a request open longer. ``sent_ns - intended_ns`` is the sender's lag.

Writes ``requests.csv.gz`` (endpoint, intended_ns, sent_ns, done_ns, status, bytes, error) and ``windows.json``
(control and scrape ``from_ns``/``until_ns`` in CLOCK_MONOTONIC, the clock of the samplers' ``mono_ns``, and the
time each window was seen to end, and ``cpu_affinity``, the CPUs the sender process was allowed to run on). Run as
``python3 -I scrape.py <spec.json>``; the runner starts it pinned to the load generator's CPUs and fails the attempt
when ``cpu_affinity`` is not that set.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import csv
import gzip
import http.client
import io
import json
import math
import os
import queue
import socket
import threading
import time
from pathlib import Path

ORDERS = ("control-first", "scrape-first")
REQUEST_TIMEOUT_S = 1.0
LEAD_S = 1.0
FIELDS = ("endpoint", "intended_ns", "sent_ns", "done_ns", "status", "bytes", "error")


def other_order(order: str) -> str:
    return ORDERS[1] if order == ORDERS[0] else ORDERS[0]


def order_for_pair(order: str, pair) -> str:
    """The window order of one run: ``order`` for a single run and for even pairs, the other one for odd pairs."""
    if order not in ORDERS:
        raise ValueError(f"scrape order must be one of {', '.join(ORDERS)}, got {order!r}")
    if pair is None or int(pair) % 2 == 0:
        return order
    return other_order(order)


def per_endpoint(rate: float, window_s: float) -> int:
    """Requests per endpoint in one scrape window. rate x window must be a whole number."""
    count = float(rate) * float(window_s)
    if count <= 0 or abs(count - round(count)) > 1e-9:
        raise ValueError(f"scrape rate {rate} x window {window_s} is not a whole number of requests")
    return int(round(count))


def windows(t0_ns: int, window_s: float, settle_s: float, order: str) -> dict:
    window_ns = int(round(float(window_s) * 1e9))
    settle_ns = int(round(float(settle_s) * 1e9))
    first = {"from_ns": t0_ns, "until_ns": t0_ns + window_ns}
    second = {"from_ns": t0_ns + window_ns + settle_ns, "until_ns": t0_ns + 2 * window_ns + settle_ns}
    if order == "control-first":
        return {"control": first, "scrape": second}
    if order == "scrape-first":
        return {"scrape": first, "control": second}
    raise ValueError(f"scrape order must be one of {', '.join(ORDERS)}, got {order!r}")


def schedule(endpoints: list[str], rate: float, window_s: float, scrape_window: dict) -> list[tuple[int, int]]:
    """Sorted (intended_ns, endpoint index). Every due time lies inside the scrape window."""
    count = per_endpoint(rate, window_s)
    period_ns = 1e9 / float(rate)
    rows = []
    for index, _name in enumerate(endpoints):
        offset = period_ns * index / len(endpoints)
        for i in range(count):
            due = scrape_window["from_ns"] + int(round(offset + i * period_ns))
            if not scrape_window["from_ns"] <= due < scrape_window["until_ns"]:
                raise ValueError("a due time falls outside the scrape window")
            rows.append((due, index))
    rows.sort()
    return rows


DEADLINE_ERROR = "TimeoutError"


class _DeadlineSocket(socket.socket):
    """A connected socket whose every send and receive may only use what is left of one deadline, so the whole
    request (status line, headers, body) ends by then however slowly the server answers."""

    deadline_s = 0.0
    clock = staticmethod(time.monotonic)

    @classmethod
    def wrap(cls, sock: socket.socket, deadline_s: float, clock) -> "_DeadlineSocket":
        wrapped = cls(sock.family, sock.type, sock.proto, fileno=sock.detach())
        wrapped.deadline_s = deadline_s
        wrapped.clock = clock
        return wrapped

    def _left(self) -> None:
        left = self.deadline_s - self.clock()
        if left <= 0:
            raise TimeoutError("request deadline passed")
        self.settimeout(left)

    def recv_into(self, buffer, nbytes=0, flags=0):
        self._left()
        return super().recv_into(buffer, nbytes, flags)

    def recv(self, bufsize, flags=0):
        self._left()
        return super().recv(bufsize, flags)

    def sendall(self, data, flags=0):
        self._left()
        return super().sendall(data, flags)


def get(url: str, timeout: float, clock=time.monotonic) -> tuple[int | str, int, str]:
    """(status, body bytes, error class). A failed request has status "" and names its error.

    ``timeout`` is the deadline of the whole request, not of one socket operation: the connect waits at most
    ``timeout``, and every later send and receive waits at most what is left of it. A request that reaches its deadline
    fails with TimeoutError, also when its body is close-delimited and was cut there."""
    deadline = clock() + float(timeout)
    rest = url.split("://", 1)[1]
    hostport, _, path = rest.partition("/")
    host, _, port = hostport.rpartition(":")
    connection = http.client.HTTPConnection(host, int(port), timeout=timeout)
    try:
        connection.connect()
        connection.sock = _DeadlineSocket.wrap(connection.sock, deadline, clock)
        connection.request("GET", "/" + path, headers={"Connection": "close"})
        response = connection.getresponse()
        body = response.read()
        return response.status, len(body), ""
    except TimeoutError:
        return "", 0, DEADLINE_ERROR
    except Exception as exc:  # every failure is counted, not fatal
        return "", 0, type(exc).__name__
    finally:
        connection.close()


def _sleep_until(target_ns: int) -> None:
    while True:
        left = target_ns - time.monotonic_ns()
        if left <= 0:
            return
        time.sleep(min(left / 1e9, 0.05) if left > 2_000_000 else left / 1e9)


def run(spec: dict, *, getter=None, clock=time.monotonic_ns) -> int:
    out = Path(spec["out"])
    out.mkdir(parents=True, exist_ok=True)
    endpoints = [row["name"] for row in spec["endpoints"]]
    urls = [row["url"] for row in spec["endpoints"]]
    rate = float(spec["rate_per_endpoint"])
    window_s = float(spec["window_seconds"])
    settle_s = float(spec["settle_seconds"])
    timeout = float(spec.get("request_timeout_seconds", REQUEST_TIMEOUT_S))
    order = spec["order"]
    if settle_s < 2 * timeout:
        raise ValueError("settle_seconds must be at least twice the request timeout")
    getter = getter or get
    workers = max(16, int(math.ceil(rate * len(endpoints) * 2 * timeout)) + 8)
    jobs: queue.SimpleQueue = queue.SimpleQueue()
    results: list[tuple] = []
    lock = threading.Lock()

    def worker() -> None:
        while True:
            job = jobs.get()
            if job is None:
                return
            due, index = job
            sent = clock()
            status, size, error = getter(urls[index], timeout)
            done = clock()
            with lock:
                results.append((endpoints[index], due, sent, done, status, size, error))

    threads = [threading.Thread(target=worker, name=f"frj-scrape-{n}", daemon=True) for n in range(workers)]
    for thread in threads:
        thread.start()
    t0 = clock() + int(LEAD_S * 1e9)
    plan = windows(t0, window_s, settle_s, order)
    due_list = schedule(endpoints, rate, window_s, plan["scrape"])
    document = {
        "order": order,
        "rate_per_endpoint": rate,
        "window_seconds": window_s,
        "settle_seconds": settle_s,
        "request_timeout_seconds": timeout,
        "endpoints": [{"name": name, "url": url} for name, url in zip(endpoints, urls)],
        "workers": workers,
        "cpu_affinity": sorted(os.sched_getaffinity(0)),
        "control": dict(plan["control"]),
        "scrape": dict(plan["scrape"]),
        "complete": False,
    }
    (out / "windows.json").write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    ordered = sorted(("control", "scrape"), key=lambda name: plan[name]["from_ns"])
    for name in ordered:
        window = plan[name]
        _sleep_until(window["from_ns"])
        document[name]["seen_from_ns"] = clock()
        if name == "scrape":
            for due, index in due_list:
                _sleep_until(due)
                jobs.put((due, index))
        _sleep_until(window["until_ns"])
        document[name]["seen_until_ns"] = clock()
    for _thread in threads:
        jobs.put(None)
    for thread in threads:
        thread.join(timeout=4 * timeout + 5)
    alive = [thread.name for thread in threads if thread.is_alive()]
    results.sort(key=lambda row: (row[1], row[0]))
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(FIELDS)
    for row in results:
        writer.writerow(row)
    (out / "requests.csv.gz").write_bytes(gzip.compress(buffer.getvalue().encode("utf-8"), mtime=0))
    document["complete"] = not alive and len(results) == len(due_list)
    document["requests"] = len(results)
    document["planned_requests"] = len(due_list)
    (out / "windows.json").write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0 if document["complete"] else 1


def read_requests(path: Path) -> list[dict]:
    rows = []
    with gzip.open(path, "rt", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError(f"{path.name} header is {reader.fieldnames}")
        for row in reader:
            rows.append({
                "endpoint": row["endpoint"],
                "intended_ns": int(row["intended_ns"]),
                "sent_ns": int(row["sent_ns"]),
                "done_ns": int(row["done_ns"]),
                "status": int(row["status"]) if row["status"] else None,
                "bytes": int(row["bytes"]),
                "error": row["error"],
            })
    return rows


def nearest_rank(values: list[int], fraction: float) -> int | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, int(math.ceil(fraction * len(ordered))))
    return ordered[rank - 1]


def summarize(out: Path, *, endpoints: list[str], rate: float, window_s: float, lag_limit_ns: int,
              cpus=None) -> dict:
    """Counts per endpoint, errors, the sender's lag and every reason the run fails, from the raw files.
    ``cpus``: the CPUs the sender must have been pinned to (windows.json ``cpu_affinity``); None skips that check."""
    out = Path(out)
    problems = []
    try:
        document = json.loads((out / "windows.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"problems": [f"scrape windows.json is missing or unreadable: {exc}"], "lag_ns": {}}
    try:
        rows = read_requests(out / "requests.csv.gz")
    except (OSError, ValueError, KeyError) as exc:
        return {"problems": [f"scrape requests.csv.gz is missing or unreadable: {exc}"], "lag_ns": {}}
    window_ns = int(round(float(window_s) * 1e9))
    for name in ("control", "scrape"):
        window = document.get(name) or {}
        if window.get("until_ns", 0) - window.get("from_ns", 0) != window_ns:
            problems.append(f"scrape {name} window is not {window_s} s long")
        if "seen_until_ns" not in window or window["seen_until_ns"] < window.get("until_ns", 0):
            problems.append(f"scrape {name} window was cut short")
    if document.get("complete") is not True:
        problems.append("the scrape sender did not complete")
    if cpus is not None and document.get("cpu_affinity") != sorted(cpus):
        problems.append(f"the scrape sender ran on CPUs {document.get('cpu_affinity')}, not the load generator's "
                        f"{sorted(cpus)}")
    expected = per_endpoint(rate, window_s)
    counts = {name: 0 for name in endpoints}
    errors = {name: 0 for name in endpoints}
    statuses: dict[str, dict[str, int]] = {name: {} for name in endpoints}
    control = document.get("control") or {}
    scrape = document.get("scrape") or {}
    in_control = 0
    outside = 0
    lags = []
    for row in rows:
        name = row["endpoint"]
        if name not in counts:
            problems.append(f"scrape request to unknown endpoint {name}")
            continue
        counts[name] += 1
        if row["error"] or row["status"] is None:
            errors[name] += 1
        key = str(row["status"]) if row["status"] is not None else (row["error"] or "error")
        statuses[name][key] = statuses[name].get(key, 0) + 1
        if not scrape.get("from_ns", 0) <= row["intended_ns"] < scrape.get("until_ns", 0):
            outside += 1
        if row["sent_ns"] < control.get("until_ns", 0) and row["done_ns"] > control.get("from_ns", 0):
            in_control += 1
        lags.append(row["sent_ns"] - row["intended_ns"])
    for name, count in counts.items():
        if count != expected:
            problems.append(f"scrape {name}: {count} requests, expected {expected}")
    if outside:
        problems.append(f"{outside} scrape requests were due outside the scrape window")
    if in_control:
        problems.append(f"{in_control} scrape requests overlap the control window")
    lag = {
        "p50": nearest_rank(lags, 0.50),
        "p99": nearest_rank(lags, 0.99),
        "max": max(lags) if lags else None,
        "min": min(lags) if lags else None,
    }
    if lag["p99"] is None or lag["p99"] > lag_limit_ns:
        problems.append(f"scrape sender lag p99 {lag['p99']} ns exceeds {lag_limit_ns} ns")
    return {
        "order": document.get("order"),
        "cpu_affinity": document.get("cpu_affinity"),
        "requests_per_endpoint": counts,
        "expected_per_endpoint": expected,
        "errors_per_endpoint": errors,
        "status_per_endpoint": statuses,
        "requests_in_control_window": in_control,
        "lag_ns": lag,
        "lag_limit_ns": lag_limit_ns,
        "control": control,
        "scrape": scrape,
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: scrape.py <spec.json>", file=sys.stderr)
        return 2
    spec = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    try:
        return run(spec)
    except ValueError as exc:
        print(f"scrape: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
