#!/usr/bin/env python3
"""Header load: N idle HTTP/1.1 connections to one service, each having sent a request head of a preregistered size,
held open while the caller samples the service's memory (the per-connection memory fit of phase 5, P5-11).

A head is exactly --head-bytes bytes: a GET request line, a Host header and one X-Frj-Pad header padded with 'a' to
the size. --mode partial leaves out the blank line that ends the head, so the server keeps reading it (the
connection stays in header parsing, its header buffer allocated); --mode complete sends the blank line, so the server
answers and the connection then idles in keep-alive. The size is at most 65536 bytes (the services' 64 KiB header
limit, AM11) and at least the size of the fixed lines.

Connections are opened one after another (--pace seconds apart) to the address given (the container's address on
the compose network, never a published port), each with a connect timeout. During --hold seconds every connection is
watched: a server that closes it or answers (for example 400, 408, 431) is recorded with the time, the bytes received
and the status line. The result (JSON on stdout or --out) lists every connection: opened or the connect error, bytes
sent, closed by the server or still open at the end, and the counts. Exit 0 when every connection was opened, sent
its head and was still open at the end of the hold (for --mode complete: answered once and still open); 1 otherwise;
2 on bad arguments. The caller decides what a closed connection means for its cell.

Usage:
  java/perf/headerload.py --host ADDRESS --port PORT --connections N --head-bytes SIZE [--mode partial|complete]
                          [--hold SECONDS] [--path /healthz] [--pace SECONDS] [--connect-timeout SECONDS] [--out FILE]
  java/perf/headerload.py perf --label LABEL --images IMAGES --service SERVICE --connections N --head-bytes SIZE
                          [--side go|java] [--mode partial|complete] [--hold SECONDS] [--path /healthz]
                          [--pace SECONDS] [--connect-timeout SECONDS] [--prereg P [--cell C] [--variant A|B]]
                          [overrides]
  java/perf/headerload.py pairs --label-prefix P --prereg F [--cell C] --images-a A --images-b B   (P5-15)

The first form is the bare client. `perf` is the runner entry (for P5-11): one perfkit attempt
(java/perf/modecli.py: the phase-4 runner rules, the phase-5 label and prereg rules, the overrides) in which the
stack comes up, the header load runs against SERVICE's container address while perfkit's samplers record its memory,
and headerload.json is written in the attempt directory (measure). Its parameters (mode headerload, side, service,
connections, head_bytes, head_mode, hold_s, path, pace_s, connect_timeout_s) are recorded in run.json and compared
with prereg.json.
"""
import argparse
import contextlib
import json
import os
import selectors
import socket
import sys
import time

MAX_HEAD = 65536
PAD_HEADER = "X-Frj-Pad"


def request_head(size, path="/healthz", host="frj-headerload", complete=False):
    """Exactly size bytes of request head; the blank line that ends it only when complete."""
    start = f"GET {path} HTTP/1.1\r\nHost: {host}\r\n{PAD_HEADER}: ".encode("ascii")
    end = b"\r\n\r\n" if complete else b"\r\n"
    pad = size - len(start) - len(end)
    if size > MAX_HEAD:
        raise ValueError(f"head size {size} is above the {MAX_HEAD}-byte header limit")
    if pad < 1:
        raise ValueError(f"head size {size} is below the {len(start) + len(end) + 1} bytes of the fixed lines")
    return start + b"a" * pad + end


def status_line(data):
    first = data.split(b"\r\n", 1)[0]
    return first.decode("ascii", "replace") if first.startswith(b"HTTP/") else None


def open_all(host, port, count, head, pace_s=0.0, connect_timeout=5.0, clock=time.monotonic, sleep=time.sleep):
    """[(record, socket or None)] in opening order. Each record: index, opened, error, sent, opened_at_s."""
    t0 = clock()
    found = []
    for index in range(count):
        record = {"index": index, "opened": False, "error": None, "sent": 0, "opened_at_s": None}
        sock = None
        try:
            sock = socket.create_connection((host, port), timeout=connect_timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.sendall(head)
            record.update(opened=True, sent=len(head), opened_at_s=round(clock() - t0, 6))
            sock.setblocking(False)
        except OSError as exc:
            record["error"] = f"{type(exc).__name__}: {exc}"
            if sock is not None:
                sock.close()
                sock = None
        found.append((record, sock))
        if pace_s and index + 1 < count:
            sleep(pace_s)
    return found


def hold(connections, hold_s, clock=time.monotonic):
    """Watch the open sockets for hold_s seconds; record what each server did. Closes every socket at the end."""
    selector = selectors.DefaultSelector()
    received = {}
    for record, sock in connections:
        if sock is not None:
            selector.register(sock, selectors.EVENT_READ, record)
            received[record["index"]] = b""
            record.update(closed_by_server=False, closed_at_s=None, received=0, status=None)
    t0 = clock()
    try:
        while selector.get_map():
            left = hold_s - (clock() - t0)
            if left <= 0:
                break
            for key, _ in selector.select(timeout=min(left, 0.5)):
                record, sock = key.data, key.fileobj
                try:
                    data = sock.recv(65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError as exc:
                    data = b""
                    record["error"] = f"{type(exc).__name__}: {exc}"
                if data:
                    received[record["index"]] += data
                    record["received"] = len(received[record["index"]])
                    record["status"] = status_line(received[record["index"]])
                    continue
                record.update(closed_by_server=True, closed_at_s=round(clock() - t0, 6))
                selector.unregister(sock)
                sock.close()
    finally:
        for key in list(selector.get_map().values()):
            selector.unregister(key.fileobj)
            key.fileobj.close()
        selector.close()
    return [record for record, _ in connections]


def run(host, port, connections, head_bytes, mode="partial", hold_s=30.0, path="/healthz", pace_s=0.0,
        connect_timeout=5.0):
    head = request_head(head_bytes, path=path, complete=(mode == "complete"))
    started = time.time()
    opened = open_all(host, port, connections, head, pace_s=pace_s, connect_timeout=connect_timeout)
    records = hold(opened, hold_s)
    still_open = [r for r in records if r["opened"] and not r.get("closed_by_server")]
    answered = [r for r in records if r.get("status")]
    ok = len(still_open) == connections
    if mode == "complete":
        ok = ok and len(answered) == connections
    elif answered:
        ok = False
    return {
        "tool": "headerload", "host": host, "port": port, "mode": mode, "connections": connections,
        "head_bytes": head_bytes, "hold_s": hold_s, "path": path, "pace_s": pace_s,
        "connect_timeout_s": connect_timeout, "started_unix": round(started, 3),
        "opened": sum(1 for r in records if r["opened"]), "still_open": len(still_open),
        "closed_by_server": sum(1 for r in records if r.get("closed_by_server")),
        "answered": len(answered), "statuses": sorted({r["status"] for r in answered}),
        "ok": ok, "records": records,
    }


SERVICE_PORTS = {"control-api": 8080, "gateway-a": 8081, "gateway-b": 8081, "dispatcher": 8082}
RESULT_FILE = "headerload.json"
# perfkit runs a measure callback on the runner's CPUs (28-31); a load the callback starts runs on 20-27.
LOAD_CPUS = tuple(range(20, 28))


@contextlib.contextmanager
def load_cpus(cpus=LOAD_CPUS, get=None, put=None):
    """The block runs with the calling thread on `cpus` (threads it starts inherit them); yields the affinity read
    back, and puts the thread's own affinity back afterwards."""
    get = get or (lambda: os.sched_getaffinity(0))
    put = put or (lambda wanted: os.sched_setaffinity(0, wanted))
    before = set(get())
    put(set(cpus))
    try:
        yield sorted(int(cpu) for cpu in get())
    finally:
        put(before)


def measure(service, connections, head_bytes, mode="partial", hold_s=30.0, path="/healthz", pace_s=0.0,
            connect_timeout=5.0, runner=None, affinity=None):
    """A measure callback for perfkit.run_measurement (P5-1 scope 6, the perf side): the header load against the
    service's address on the compose project network (the address perfkit.up recorded; the HTTP port the service
    already listens on, never a published port), while perfkit's samplers record the container's memory. Writes
    headerload.json in the attempt directory and the summary (without the per-connection records) to run.json as
    headerload, with the CPUs the client ran on (load_cpus; `affinity` replaces it in tests). Returns 0 when run()
    says ok, else 1; bad parameters raise ValueError before any connection."""
    if service not in SERVICE_PORTS:
        raise ValueError(f"service must be one of {', '.join(SERVICE_PORTS)}")
    if isinstance(connections, bool) or not isinstance(connections, int) or connections < 1:
        raise ValueError("connections must be a positive int")
    for name, value in (("hold_s", hold_s), ("pace_s", pace_s), ("connect_timeout", connect_timeout)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be a number of seconds")
    if mode not in ("partial", "complete") or hold_s < 0 or pace_s < 0 or not str(path).startswith("/"):
        raise ValueError("mode must be partial or complete, hold and pace not negative, path absolute")
    request_head(head_bytes, path=path, complete=(mode == "complete"))
    runner = runner or run

    def callback(attempt, records):
        address = (records.get(service) or {}).get("address")
        if not address:
            raise ValueError(f"{service} has no address on the project network")
        port = SERVICE_PORTS[service]
        with (affinity or load_cpus)() as cpus:
            result = runner(address, port, connections, head_bytes, mode=mode, hold_s=hold_s, path=path,
                            pace_s=pace_s, connect_timeout=connect_timeout)
        out = attempt.out / RESULT_FILE
        out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
        attempt.record["headerload"] = dict({k: v for k, v in result.items() if k != "records"},
                                            service=service, file=RESULT_FILE, load_cpus=cpus)
        attempt.save()
        return 0 if result.get("ok") else 1
    return callback


def perf_main(argv):
    """`perf`: one header-load attempt (see the module text)."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import modecli
    parser = argparse.ArgumentParser(prog="headerload.py perf")
    modecli.add_arguments(parser)
    parser.add_argument("--service", choices=tuple(SERVICE_PORTS), required=True)
    parser.add_argument("--connections", type=int, required=True)
    parser.add_argument("--head-bytes", type=int, required=True)
    parser.add_argument("--mode", choices=("partial", "complete"), default="partial", dest="head_mode")
    parser.add_argument("--hold", type=float, default=30.0)
    parser.add_argument("--path", default="/healthz")
    parser.add_argument("--pace", type=float, default=0.0)
    parser.add_argument("--connect-timeout", type=float, default=5.0)
    args = parser.parse_args(argv)
    try:
        callback = measure(args.service, args.connections, args.head_bytes, mode=args.head_mode, hold_s=args.hold,
                           path=args.path, pace_s=args.pace, connect_timeout=args.connect_timeout)
    except ValueError as exc:
        print(f"headerload: {exc}", file=sys.stderr)
        return 2
    return modecli.run(args, "headerload", {
        "service": args.service, "connections": args.connections, "head_bytes": args.head_bytes,
        "head_mode": args.head_mode, "hold_s": args.hold, "path": args.path, "pace_s": args.pace,
        "connect_timeout_s": args.connect_timeout}, callback)


PAIR_PARAMETERS = ("service", "connections", "head_bytes", "head_mode", "hold_s", "path", "pace_s",
                   "connect_timeout_s")


def measure_from_parameters(parameters):
    """P5-15 pairs: the measure callback of a header-load cell's parameters (exactly PAIR_PARAMETERS)."""
    if sorted(parameters) != sorted(PAIR_PARAMETERS):
        raise ValueError(f"a headerload cell's parameters are {', '.join(PAIR_PARAMETERS)} (with mode, side, pairs "
                         f"and first), got {sorted(parameters)}")
    return measure(parameters["service"], parameters["connections"], parameters["head_bytes"],
                   mode=parameters["head_mode"], hold_s=parameters["hold_s"], path=parameters["path"],
                   pace_s=parameters["pace_s"], connect_timeout=parameters["connect_timeout_s"])


def pairs_main(argv):
    """`pairs` (P5-15): the AB/BA schedule of one prereg cell (java/perf/modecli.py run_pairs)."""
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    import modecli
    parser = argparse.ArgumentParser(prog="headerload.py pairs")
    modecli.add_pair_arguments(parser)
    return modecli.run_pairs(parser.parse_args(argv), "headerload", measure_from_parameters)


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "perf":
        return perf_main(argv[1:])
    if argv and argv[0] == "pairs":
        return pairs_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--connections", type=int, required=True)
    parser.add_argument("--head-bytes", type=int, required=True)
    parser.add_argument("--mode", choices=("partial", "complete"), default="partial")
    parser.add_argument("--hold", type=float, default=30.0)
    parser.add_argument("--path", default="/healthz")
    parser.add_argument("--pace", type=float, default=0.0)
    parser.add_argument("--connect-timeout", type=float, default=5.0)
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    if args.connections < 1 or args.hold < 0 or args.pace < 0 or not args.path.startswith("/"):
        print("headerload: --connections must be at least 1, --hold and --pace not negative, --path absolute",
              file=sys.stderr)
        return 2
    try:
        result = run(args.host, args.port, args.connections, args.head_bytes, args.mode, args.hold, args.path,
                     args.pace, args.connect_timeout)
    except ValueError as exc:
        print(f"headerload: {exc}", file=sys.stderr)
        return 2
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.out:
        with open(args.out, "w") as handle:
            handle.write(text)
    else:
        sys.stdout.write(text)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
