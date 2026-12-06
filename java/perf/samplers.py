#!/usr/bin/env python3
"""Cgroup, PostgreSQL connection and host samplers.

Each sampler is its own process:

    python3 java/perf/samplers.py <cgroup|pgconn|host> --out <csv.gz>

The process pins itself to efficiency cores, writes a gzip CSV (one gzip level) and,
on SIGTERM, SIGINT or the end of --duration, writes <csv>.overhead.json.
Reads go through --root (default /) so a recorded tree can stand in for /proc and /sys.
"""
import argparse
import csv
import gzip
import json
import os
import pathlib
import resource
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone

DEFAULT_CPUS = (28, 29, 30, 31)
DEFAULT_INTERVAL = {"cgroup": 1.0, "pgconn": 5.0, "host": 1.0}
CGROUP_HEADER = (
    "mono_ns", "utc", "container", "service", "usage_usec", "user_usec", "system_usec",
    "nr_throttled", "throttled_usec", "memory_current", "anon", "file", "memory_peak",
    "rss_kib", "rss_pid",
)
PG_HEADER = ("mono_ns", "utc", "service", "client_addr", "connections")
HOST_HEADER = (
    "mono_ns", "utc", "kind", "id", "user", "nice", "system", "idle", "iowait", "irq",
    "softirq", "steal", "load1", "load5", "load15", "running", "total",
)
PG_SQL = (
    "select coalesce(host(client_addr), 'local'), count(*) "
    "from pg_stat_activity where backend_type = 'client backend' group by 1"
)
CPU_STAT_KEYS = ("usage_usec", "user_usec", "system_usec", "nr_throttled", "throttled_usec")


def stamp():
    """monotonic nanoseconds and UTC ISO-8601 with microseconds and a Z suffix."""
    mono = str(time.monotonic_ns())
    utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    return mono, utc


def pin(cpus):
    """Pin this process to the given logical CPUs. The default is 28-31."""
    os.sched_setaffinity(0, set(cpus))


def parse_cpus(text):
    found = []
    for part in str(text).split(","):
        part = part.strip()
        if part:
            found.append(int(part))
    if not found:
        raise SystemExit("cpus is empty")
    return found


def _under(root, absolute):
    return pathlib.Path(root) / str(absolute).lstrip("/")


def read_text(path):
    return pathlib.Path(path).read_text()


def parse_cpu_stat(text):
    """cpu.stat fields used by the cgroup sampler. Missing keys stay empty strings."""
    found = {key: "" for key in CPU_STAT_KEYS}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in found:
            found[parts[0]] = parts[1]
    return found


def parse_memory_stat(text):
    """anon and file from memory.stat. Other keys are ignored."""
    found = {"anon": "", "file": ""}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in found:
            found[parts[0]] = parts[1]
    return found


def parse_vmrss(text):
    """VmRSS in KiB from /proc/<pid>/status, or '' when the line is absent."""
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2:
                return parts[1]
    return ""


def parse_proc_stat(text):
    """pid, comm, state, ppid and starttime (field 22) from a /proc/<pid>/stat line.

    comm is the last parenthesised field, so a comm that contains spaces or parentheses
    does not shift ppid or starttime.
    """
    text = text.strip()
    pid_text, _, rest = text.partition(" ")
    start = rest.find("(")
    end = rest.rfind(")")
    if start < 0 or end < start:
        raise ValueError("stat line has no comm field")
    comm = rest[start + 1:end]
    fields = rest[end + 1:].split()
    if len(fields) < 2:
        raise ValueError("stat line has no ppid")
    starttime = fields[19] if len(fields) >= 20 else ""
    return {
        "pid": int(pid_text),
        "comm": comm,
        "state": fields[0],
        "ppid": int(fields[1]),
        "starttime": starttime,
    }


def parse_loadavg(text):
    """The three averages plus running/total from /proc/loadavg."""
    parts = text.split()
    if len(parts) < 4 or "/" not in parts[3]:
        raise ValueError("loadavg line is short")
    running, total = parts[3].split("/", 1)
    return {
        "load1": parts[0],
        "load5": parts[1],
        "load15": parts[2],
        "running": running,
        "total": total,
    }


def parse_host_cpus(text):
    """Every cpuN line of /proc/stat. The aggregate `cpu` line is not included."""
    rows = []
    keys = ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal")
    for line in text.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith("cpu"):
            continue
        name = parts[0]
        if not name[3:].isdigit():
            continue
        nums = parts[1:9]
        while len(nums) < 8:
            nums.append("0")
        rows.append({"cpu": name, **dict(zip(keys, nums))})
    return rows


def cgroup_relative(text):
    """The cgroup v2 path from a /proc/<pid>/cgroup file (`0::/system.slice/...`)."""
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(":", 2)
        if len(parts) == 3 and parts[0] == "0" and parts[1] == "":
            path = parts[2] or "/"
            if not path.startswith("/"):
                path = "/" + path
            return path
    raise ValueError("cgroup file has no cgroup v2 line")


def cgroup_dir(pid, root="/"):
    """Host cgroup directory of pid, from <root>/proc/<pid>/cgroup.

    `0::/system.slice/docker-<id>.scope` becomes `<root>/sys/fs/cgroup/system.slice/docker-<id>.scope`.
    """
    relative = cgroup_relative(read_text(_under(root, f"/proc/{pid}/cgroup")))
    return str(_under(root, "/sys/fs/cgroup" + relative.rstrip("/")))


def cmdline_words(root, pid):
    raw = _under(root, f"/proc/{pid}/cmdline").read_bytes()
    return [part.decode("utf-8", "surrogateescape") for part in raw.split(b"\0") if part]


def is_docker_init(words):
    """True when the cmdline is docker-init (`/sbin/docker-init` or `docker-init`)."""
    return any(os.path.basename(word) == "docker-init" for word in words)


def is_service_cmdline(words):
    """Go image (`/usr/local/bin/fleetrelay`) or Java image (`java -jar /app/app.jar`)."""
    if not words:
        return False
    if words[0] == "/usr/local/bin/fleetrelay" or os.path.basename(words[0]) == "fleetrelay":
        return True
    if os.path.basename(words[0]) == "java" and "-jar" in words and "/app/app.jar" in words:
        return True
    return False


def _children_from_task(root, pid):
    task = _under(root, f"/proc/{pid}/task")
    if not task.is_dir():
        return []
    found = []
    for tid in sorted(task.iterdir()):
        children = tid / "children"
        if not children.is_file():
            continue
        for part in children.read_text().split():
            if part.isdigit():
                found.append(int(part))
    return found


def _children_from_stat(root, pid):
    proc = _under(root, "/proc")
    if not proc.is_dir():
        return []
    found = []
    for entry in sorted(proc.iterdir(), key=lambda item: item.name):
        if not entry.name.isdigit():
            continue
        stat_path = entry / "stat"
        if not stat_path.is_file():
            continue
        try:
            parsed = parse_proc_stat(stat_path.read_text())
        except (OSError, ValueError):
            continue
        if parsed["ppid"] == int(pid):
            found.append(int(entry.name))
    return found


def child_pids(root, pid):
    """Child pids from /proc/<pid>/task/*/children, or from /proc/*/stat ppid when that is empty."""
    found = _children_from_task(root, pid)
    if found:
        return found
    return _children_from_stat(root, pid)


def find_service_pid(root, state_pid):
    """Return (pid, cmdline words) of the service process for a container's State.Pid.

    With `init: true`, State.Pid is docker-init and the service is the child whose cmdline
    matches the image. postgres and redis are not docker-init, so State.Pid itself is used.
    """
    words = cmdline_words(root, state_pid)
    if not is_docker_init(words):
        return int(state_pid), words
    matches = []
    for child in child_pids(root, state_pid):
        child_words = cmdline_words(root, child)
        if is_service_cmdline(child_words):
            matches.append((child, child_words))
    if not matches:
        raise LookupError(f"no service child of {state_pid}")
    matches.sort(key=lambda item: item[0])
    return matches[0]


def parse_pg_activity(text, addresses):
    """Rows of (service, client_addr, connections) from the psql -At -F , output.

    A known container address maps to that service. Any other address is `unknown`.
    The psql session's own `local` row stays `local`.
    """
    addresses = addresses or {}
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line or "," not in line:
            continue
        addr, _, count = line.partition(",")
        addr = addr.strip()
        count = count.strip()
        if addr == "local":
            service = "local"
        else:
            service = addresses.get(addr, "unknown")
        rows.append((service, addr, count))
    return rows


def cpu_cores(rows, container):
    """Average CPUs of one container over the window from the first row to the last.

    usage_usec is cumulative CPU microseconds. The result is delta usage seconds divided
    by the monotonic window. Rows for other containers are ignored.
    """
    chosen = [row for row in rows if str(row.get("container")) == str(container)]
    if len(chosen) < 2:
        raise ValueError("cpu_cores needs two rows")
    first, last = chosen[0], chosen[-1]
    used = int(last["usage_usec"]) - int(first["usage_usec"])
    window_ns = int(last["mono_ns"]) - int(first["mono_ns"])
    if window_ns <= 0:
        raise ValueError("cpu_cores window is not positive")
    return (used / 1_000_000) / (window_ns / 1_000_000_000)


def _optional_text(path):
    path = pathlib.Path(path)
    if not path.is_file():
        return ""
    return path.read_text().strip()


def sample_cgroup(root, containers):
    """One tick: a CSV row per container and the process record written to procs.json."""
    mono, utc = stamp()
    rows = []
    procs = []
    for item in containers:
        pid = int(item.get("pid") or 0)
        if pid <= 0:
            continue
        try:
            directory = cgroup_dir(pid, root)
        except (OSError, ValueError):
            continue
        base = pathlib.Path(directory)
        try:
            cpu = parse_cpu_stat(read_text(base / "cpu.stat"))
            memory = parse_memory_stat(read_text(base / "memory.stat"))
            current = _optional_text(base / "memory.current")
        except OSError:
            continue
        peak = _optional_text(base / "memory.peak")
        service_pid = ""
        words = []
        rss = ""
        ppid = ""
        try:
            state_words = cmdline_words(root, pid)
        except OSError:
            state_words = []
        try:
            service_pid, words = find_service_pid(root, pid)
            rss = parse_vmrss(read_text(_under(root, f"/proc/{service_pid}/status")))
            ppid = parse_proc_stat(read_text(_under(root, f"/proc/{service_pid}/stat")))["ppid"]
        except (OSError, LookupError, ValueError):
            service_pid = ""
            words = []
            ppid = ""
        rows.append([
            mono, utc, item.get("name") or "", item.get("service") or "",
            cpu["usage_usec"], cpu["user_usec"], cpu["system_usec"],
            cpu["nr_throttled"], cpu["throttled_usec"],
            current, memory["anon"], memory["file"], peak, rss, service_pid,
        ])
        procs.append({
            "container": item.get("name") or "",
            "service": item.get("service") or "",
            "state_pid": pid,
            "pid": service_pid,
            "ppid": ppid,
            "cmdline": words,
            "cgroup_dir": directory,
            "state_cmdline": state_words,
            "rss_kib": rss,
        })
    return rows, procs


def sample_host(root):
    """One tick of /proc/stat cpuN lines plus one /proc/loadavg row."""
    mono, utc = stamp()
    rows = []
    for cpu in parse_host_cpus(read_text(_under(root, "/proc/stat"))):
        rows.append([
            mono, utc, "cpu", cpu["cpu"], cpu["user"], cpu["nice"], cpu["system"], cpu["idle"],
            cpu["iowait"], cpu["irq"], cpu["softirq"], cpu["steal"], "", "", "", "", "",
        ])
    load = parse_loadavg(read_text(_under(root, "/proc/loadavg")))
    rows.append([
        mono, utc, "load", "loadavg", "", "", "", "", "", "", "", "",
        load["load1"], load["load5"], load["load15"], load["running"], load["total"],
    ])
    return rows


def sample_pg_text(text, addresses):
    mono, utc = stamp()
    return [[mono, utc, service, addr, count] for service, addr, count in parse_pg_activity(text, addresses)]


def read_pg(postgres, run=None):
    argv = ["docker", "exec", postgres, "psql", "-U", "fleetrelay", "-d", "fleetrelay",
            "-At", "-F", ",", "-c", PG_SQL]
    if run is None:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            return ""
        return proc.stdout
    code, out, _err = run(argv)
    return out if code == 0 else ""


def load_spec(path):
    if not path:
        return {"containers": [], "addresses": {}}
    data = json.loads(pathlib.Path(path).read_text())
    data.setdefault("containers", [])
    data.setdefault("addresses", {})
    return data


def write_overhead(csv_path, start_mono, rows):
    usage = resource.getrusage(resource.RUSAGE_SELF)
    payload = {
        "cpu_seconds": usage.ru_utime + usage.ru_stime,
        "wall_seconds": time.monotonic() - start_mono,
        "rows": rows,
    }
    path = pathlib.Path(str(csv_path) + ".overhead.json")
    path.write_text(json.dumps(payload, sort_keys=True) + "\n")


def write_procs(csv_path, procs):
    path = pathlib.Path(str(csv_path) + ".procs.json")
    path.write_text(json.dumps({"processes": procs}, sort_keys=True) + "\n")


def _sleep_until(deadline, stopped):
    while not stopped["flag"] and time.monotonic() < deadline:
        try:
            time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        except InterruptedError:
            stopped["flag"] = True
            return


def run_sampler(kind, out, interval, root, spec, postgres, duration, cpus, run_pg=None):
    pin(cpus)
    out = pathlib.Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    header = {"cgroup": CGROUP_HEADER, "pgconn": PG_HEADER, "host": HOST_HEADER}[kind]
    stopped = {"flag": False}

    def handle(signum, frame):
        stopped["flag"] = True

    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)
    start = time.monotonic()
    rows = 0
    try:
        with gzip.open(out, "wt", compresslevel=1, newline="") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(header)
            handle.flush()
            while not stopped["flag"]:
                if kind == "cgroup":
                    tick, procs = sample_cgroup(root, spec.get("containers") or [])
                    write_procs(out, procs)
                elif kind == "host":
                    tick = sample_host(root)
                else:
                    text = read_pg(postgres, run_pg)
                    tick = sample_pg_text(text, spec.get("addresses") or {})
                for row in tick:
                    writer.writerow(row)
                    rows += 1
                handle.flush()
                if duration is not None and time.monotonic() - start >= duration:
                    break
                _sleep_until(time.monotonic() + interval, stopped)
    finally:
        write_overhead(out, start, rows)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("cgroup", "pgconn", "host"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--interval", type=float, default=None)
    parser.add_argument("--root", default="/")
    parser.add_argument("--cpus", default=",".join(str(cpu) for cpu in DEFAULT_CPUS))
    parser.add_argument("--spec", default=None)
    parser.add_argument("--postgres", default=None)
    parser.add_argument("--duration", type=float, default=None)
    args = parser.parse_args(argv)
    interval = DEFAULT_INTERVAL[args.kind] if args.interval is None else args.interval
    if interval <= 0:
        print("interval must be positive", file=sys.stderr)
        return 2
    if args.kind == "pgconn" and not args.postgres:
        print("pgconn requires --postgres", file=sys.stderr)
        return 2
    spec = load_spec(args.spec)
    try:
        cpus = parse_cpus(args.cpus)
        run_sampler(args.kind, args.out, interval, args.root, spec, args.postgres, args.duration, cpus)
    except OSError as exc:
        print(f"sampler: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
