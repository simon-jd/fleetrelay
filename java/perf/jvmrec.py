"""JVM records for phase-5 cells: GC log, JFR recording and native-memory summary of a service container.

The collector has three parts, each usable on its own:

- Options. `options_for(records, settings)` returns the JVM options a cell appends to a service's
  JAVA_TOOL_OPTIONS through the preregistered `java_opts_append` override, so the options are visible in prereg.json
  and in PrintFlagsFinal. Records are written only to the container's /tmp (the lab's only writable path: a noexec
  tmpfs charged to the container's memory, gone when the container stops):
    gc   unified logging of gc* and safepoint at info to /tmp/frj-gc.log, decorated utctime,uptime,level,tags,
         rotated by size (filecount and filesize bounded; the defaults keep at most 3 x 4 MiB);
    jfr  a JFR recording named frj with settings=none and the event settings of a committed .jfc file translated to
         +<event>#<setting>=<value> options, a bounded maxsize, its repository in /tmp/frj-jfr;
    nmt  -XX:NativeMemoryTracking=summary with -XX:+PrintNMTStatistics (diagnostic), so the JVM prints the summary
         to its standard output when it exits.
- Read-out. `read_gc` and `read_jfr` read a record out of the running container with `docker exec` before teardown
  (`docker cp` cannot read a tmpfs mount, and a stopped container's tmpfs is gone); `read_nmt` reads the summary
  from the container log after a SIGTERM stop, taken after the stack's gRPC clients (the device simulators) are
  stopped, so the summary is the one at exit, not a snapshot under load. JFR: when the runtime image has jcmd, JFR.dump writes the recording;
  otherwise the chunk files of the repository are read and the chunk JFR is still writing is sealed at its last
  flush (JFR flushes once a second): the copy is cut to the chunk size the header gives and its state byte set to
  finished. Each read compares the bytes received with the size the container listed. A requested record that is
  missing, shorter than listed, or that lost its start (the GC log's first lines rotated away, JFR chunks dropped by
  maxsize) raises RecordError, which fails the attempt. `store` gzip-compresses a record (one level, mtime 0) and
  returns the SHA-256 and sizes run.json records; `tmpfs_used` gives the bytes the container's /tmp holds.
- Parsers. `parse_gc_log` (Serial, G1 and generational ZGC: pause phases, counts, sum, max, percentiles; ZGC's
  concurrent phases and its collection summaries are not pauses), `parse_safepoints`, `parse_jfr` over the JSON of
  the build JDK's `jfr print --json` (jdk.GCPhasePause, jdk.GarbageCollection, jdk.VirtualThreadPinned with each
  event's top frame outside the JDK's parking code, its pinned reason and blocking operation where the JDK records
  them, jdk.ThreadStart/jdk.ThreadEnd counts and jdk.JavaThreadStatistics), and `parse_nmt` (every
  category of the summary; NIO direct buffers are allocated with Unsafe and fall in NMT's Other category).

Command line (the parsers, for evidence check scripts and by hand):
  java/perf/jvmrec.py gc FILE...        GC pauses as JSON (files in any order; rotated files are ordered by uptime)
  java/perf/jvmrec.py safepoints FILE...
  java/perf/jvmrec.py nmt FILE          the last summary in FILE
  java/perf/jvmrec.py jfr FILE.jfr      runs `jfr print --json` with the build JDK, then the JFR summary
  java/perf/jvmrec.py options gc,jfr,nmt [--settings FILE.jfc] [--gc-filecount N] [--gc-filesize MIB]
                                        [--jfr-maxsize MIB]
Exit 0, or 2 on unreadable input. Gzip input (by magic bytes) is decompressed.
"""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import pathlib
import re
import shutil
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET

RECORD_KINDS = ("gc", "jfr", "nmt")
GC_LOG = "/tmp/frj-gc.log"
GC_DECORATORS = "utctime,uptime,level,tags"
GC_FILECOUNT = 2
GC_FILESIZE_MIB = 4
JFR_REPOSITORY = "/tmp/frj-jfr"
JFR_NAME = "frj"
JFR_MAXSIZE_MIB = 16
JFR_DUMP = "/tmp/frj-jfr-dump.jfr"
JFR_START_SLACK_S = 60.0
DEFAULT_SETTINGS = pathlib.Path(__file__).resolve().parent / "jvmrec-default.jfc"
NMT_OPTIONS = ["-XX:NativeMemoryTracking=summary", "-XX:+UnlockDiagnosticVMOptions", "-XX:+PrintNMTStatistics"]
# Categories the phase-5 memory budget names, by the label NMT prints. NIO direct buffers are in Other (mtOther).
NMT_NAMED = {"java_heap": "Java Heap", "class": "Class", "metaspace": "Metaspace", "thread": "Thread",
             "code": "Code", "gc": "GC", "internal": "Internal", "other": "Other", "nio_direct": "Other"}
CHUNK_MAGIC = b"FLR\x00"
CHUNK_HEADER_BYTES = 68
CHUNK_STATE_OFFSET = 64
CHUNK_UPDATING = 255


class RecordError(Exception):
    """A requested record is missing, truncated or unreadable; the attempt fails."""


# --- options ----------------------------------------------------------------------------------------------------

def jfc_settings(path):
    """[(event, setting, value)] from a .jfc file, in file order. Refuses a value with white space (the options
    travel in JAVA_TOOL_OPTIONS, which the JVM splits at white space), a control element, and an empty file."""
    root = ET.parse(path).getroot()
    found = []
    for event in root.iter("event"):
        name = event.get("name") or ""
        if not re.fullmatch(r"[A-Za-z0-9_.]+", name):
            raise ValueError(f"{path}: bad event name {name!r}")
        for setting in event.findall("setting"):
            key = setting.get("name") or ""
            value = (setting.text or "").strip()
            if setting.get("control"):
                raise ValueError(f"{path}: {name}#{key} uses a control; write the value itself")
            if not re.fullmatch(r"[A-Za-z0-9_]+", key) or not value or re.search(r"[\s,]", value):
                raise ValueError(f"{path}: {name}#{key}={value!r} is not a single token")
            found.append((name, key, value))
    if not found:
        raise ValueError(f"{path}: no event settings")
    return found


def options_for(records, settings=None, gc_filecount=GC_FILECOUNT, gc_filesize_mib=GC_FILESIZE_MIB,
                jfr_maxsize_mib=JFR_MAXSIZE_MIB):
    """The JVM options (a list of tokens) that make the JVM write the named records."""
    kinds = list(records)
    unknown = [k for k in kinds if k not in RECORD_KINDS]
    if unknown or not kinds or len(set(kinds)) != len(kinds):
        raise ValueError(f"records must be distinct names from {RECORD_KINDS}, got {kinds}")
    for name, value in (("gc_filecount", gc_filecount), ("gc_filesize_mib", gc_filesize_mib),
                        ("jfr_maxsize_mib", jfr_maxsize_mib)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1 or value > 64:
            raise ValueError(f"{name} must be an integer from 1 to 64, got {value!r}")
    tokens = []
    for kind in RECORD_KINDS:
        if kind not in kinds:
            continue
        if kind == "gc":
            tokens.append(f"-Xlog:gc*=info,safepoint=info:file={GC_LOG}:{GC_DECORATORS}"
                          f":filecount={gc_filecount},filesize={gc_filesize_mib}m")
        elif kind == "jfr":
            events = ",".join(f"+{e}#{k}={v}" for e, k, v in jfc_settings(settings or DEFAULT_SETTINGS))
            tokens.append(f"-XX:FlightRecorderOptions:repository={JFR_REPOSITORY}")
            tokens.append(f"-XX:StartFlightRecording:name={JFR_NAME},settings=none,maxsize={jfr_maxsize_mib}m,"
                          + events)
        else:
            tokens.extend(NMT_OPTIONS)
    return tokens


def options_text(records, **kwargs):
    return " ".join(options_for(records, **kwargs))


def bounds(records, gc_filecount=GC_FILECOUNT, gc_filesize_mib=GC_FILESIZE_MIB, jfr_maxsize_mib=JFR_MAXSIZE_MIB):
    """Upper bounds, in bytes, of what each record can hold in /tmp (GC log: the current file plus the archives)."""
    out = {}
    if "gc" in records:
        out["gc"] = (gc_filecount + 1) * gc_filesize_mib * 1024 * 1024
    if "jfr" in records:
        out["jfr"] = jfr_maxsize_mib * 1024 * 1024
    return out


# --- read-out ---------------------------------------------------------------------------------------------------

def docker_runner(command, timeout=120):
    """(exit code, stdout bytes, stderr text) of a docker command. Tests pass their own runner."""
    proc = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", "replace")


def _exec(run, container, script):
    return run(["docker", "exec", container, "sh", "-c", script])


def _listing(run, container, script, what):
    """[(path, size)] from a script printing '<size> <path>' lines."""
    code, out, err = _exec(run, container, script)
    if code != 0:
        raise RecordError(f"{what}: listing in {container} exited {code}: {err.strip()}")
    found = []
    for line in out.decode("utf-8", "replace").splitlines():
        size, _, path = line.strip().partition(" ")
        if not path or not size.isdigit():
            raise RecordError(f"{what}: unexpected listing line {line!r}")
        found.append((path, int(size)))
    return found


def _cat(run, container, path, listed, what):
    code, data, err = run(["docker", "exec", container, "cat", path])
    if code != 0:
        raise RecordError(f"{what}: cat {path} in {container} exited {code}: {err.strip()}")
    if len(data) < listed:
        raise RecordError(f"{what}: read {len(data)} bytes of {path}, the container listed {listed}")
    return data


def gc_files_script(log=GC_LOG):
    return (f'for f in {log} {log}.*; do [ -f "$f" ] && printf "%s %s\\n" "$(stat -c %s "$f")" "$f"; done; true')


def _first_uptime(text):
    match = re.search(r"\]\[(\d+(?:\.\d+)?)s\]", text)
    return float(match.group(1)) if match else math.inf


def order_gc_files(files):
    """[(name, text)] ordered oldest first: archives by their first uptime, the current file (no suffix) last."""
    current = [f for f in files if not re.search(r"\.\d+$", f[0])]
    archives = sorted((f for f in files if re.search(r"\.\d+$", f[0])), key=lambda f: _first_uptime(f[1]))
    return archives + current


def read_gc(container, run=docker_runner, log=GC_LOG):
    """{"files": [{"path", "bytes", "data"}], "text": the files joined oldest first}. RecordError when there is no
    file, a file reads short, or no file holds the collector's start line (rotation dropped the start)."""
    listed = _listing(run, container, gc_files_script(log), "gc log")
    if not listed:
        raise RecordError(f"gc log: no {log} in {container}")
    files = []
    for path, size in listed:
        data = _cat(run, container, path, size, "gc log")
        files.append({"path": path, "bytes": len(data), "data": data})
    ordered = order_gc_files([(f["path"], f["data"].decode("utf-8", "replace")) for f in files])
    text = "".join(t if t.endswith("\n") or i == len(ordered) - 1 else t + "\n" for i, (_, t) in enumerate(ordered))
    if not GC_START.search(text):
        raise RecordError("gc log: no 'Using <collector>' line; the start of the log was rotated away or never written")
    by_path = {f["path"]: f for f in files}
    return {"files": [by_path[p] for p, _ in ordered], "text": text}


def chunk_header(data):
    """(chunk size, start nanoseconds since the epoch, state byte) of the JFR chunk at the start of data."""
    if len(data) < CHUNK_HEADER_BYTES or data[:4] != CHUNK_MAGIC:
        raise RecordError("jfr: not a JFR chunk")
    size = struct.unpack(">q", data[8:16])[0]
    start = struct.unpack(">q", data[32:40])[0]
    return size, start, data[CHUNK_STATE_OFFSET]


def seal_chunk(data):
    """(sealed bytes, sealed?) for one chunk file: a finished chunk is returned as it is; a chunk still being written
    is cut to the size its header gives (its last flush) and marked finished. RecordError when the header is being
    updated, or when the file is shorter than the header's size."""
    size, _start, state = chunk_header(data)
    if state == CHUNK_UPDATING:
        raise RecordError("jfr: chunk header is being updated")
    if size < CHUNK_HEADER_BYTES or len(data) < size:
        raise RecordError(f"jfr: chunk holds {len(data)} bytes, its header says {size}")
    if state == 0:
        return data[:size], False
    sealed = bytearray(data[:size])
    sealed[CHUNK_STATE_OFFSET] = 0
    return bytes(sealed), True


def java_pid_script():
    return 'for p in /proc/[0-9]*; do [ "$(cat "$p/comm" 2>/dev/null)" = java ] && echo "${p#/proc/}"; done; true'


JFR_RETRY_PAUSE_S = 0.15


def read_jfr(container, run=docker_runner, started_at=None, slack_s=JFR_START_SLACK_S, attempts=5, sleep=None):
    """{"method", "data" (one .jfr file), "chunks", "sealed"}. started_at: the container's start (an aware datetime);
    when given, a recording whose first chunk starts more than slack_s later lost its start (maxsize) and fails.
    A chunk read while JFR is updating its header is read again, up to `attempts` times, JFR_RETRY_PAUSE_S apart."""
    import time
    sleep = time.sleep if sleep is None else sleep
    code, out, _ = _exec(run, container, "command -v jcmd || true")
    jcmd = out.decode().strip()
    if jcmd:
        code, out, err = _exec(run, container, java_pid_script())
        pids = out.decode().split()
        if code != 0 or len(pids) != 1:
            raise RecordError(f"jfr: expected one java process in {container}, found {pids}")
        code, out, err = run(["docker", "exec", container, jcmd, pids[0], "JFR.dump", f"name={JFR_NAME}",
                              f"filename={JFR_DUMP}"])
        if code != 0:
            raise RecordError(f"jfr: JFR.dump exited {code}: {err.strip()}")
        listed = _listing(run, container, f'printf "%s %s\\n" "$(stat -c %s {JFR_DUMP})" {JFR_DUMP}', "jfr")
        data = _cat(run, container, JFR_DUMP, listed[0][1], "jfr")
        chunks = []
        offset = 0
        while offset < len(data):
            size, start, state = chunk_header(data[offset:])
            if state != 0 or size < CHUNK_HEADER_BYTES:
                raise RecordError("jfr: dump holds an unfinished chunk")
            chunks.append({"bytes": size, "start_ns": start, "sealed": False})
            offset += size
        result = {"method": "jcmd JFR.dump", "data": data, "chunks": chunks, "sealed": False}
    else:
        script = (f'find {JFR_REPOSITORY} -type f -name "*.jfr" 2>/dev/null | sort | '
                  'while read -r f; do printf "%s %s\\n" "$(stat -c %s "$f")" "$f"; done')
        listed = _listing(run, container, script, "jfr")
        if not listed:
            raise RecordError(f"jfr: no chunk under {JFR_REPOSITORY} in {container}")
        parts, chunks = [], []
        for index, (path, size) in enumerate(listed):
            for attempt in range(attempts):
                data = _cat(run, container, path, size, "jfr")
                try:
                    if index == len(listed) - 1 and len(data) < CHUNK_HEADER_BYTES:
                        raise RecordError("jfr: the newest chunk has no header yet")
                    sealed, was_sealed = seal_chunk(data)
                    break
                except RecordError:
                    if attempt == attempts - 1:
                        raise
                    sleep(JFR_RETRY_PAUSE_S)
            _size, start, _state = chunk_header(sealed)
            parts.append(sealed)
            chunks.append({"path": path, "bytes": len(sealed), "start_ns": start, "sealed": was_sealed})
        sealed_any = [c for c in chunks if c["sealed"]]
        if len(sealed_any) > 1 or (sealed_any and sealed_any[0] is not chunks[-1]):
            raise RecordError("jfr: an unfinished chunk that is not the newest")
        result = {"method": "repository chunks", "data": b"".join(parts), "chunks": chunks,
                  "sealed": bool(sealed_any)}
    if started_at is not None and result["chunks"]:
        first = dt.datetime.fromtimestamp(result["chunks"][0]["start_ns"] / 1e9, dt.timezone.utc)
        late = (first - started_at).total_seconds()
        result["first_chunk_after_start_s"] = round(late, 3)
        if late > slack_s:
            raise RecordError(f"jfr: the first chunk starts {late:.1f} s after the container started; "
                              "older chunks were dropped (maxsize)")
    return result


NMT_HEADER = "Native Memory Tracking:"


def read_nmt(log_text):
    """The last native-memory summary in a container log (printed at exit). RecordError when there is none or it
    has no Total line."""
    index = log_text.rfind(NMT_HEADER)
    if index < 0:
        raise RecordError("nmt: no native-memory summary in the container log (the JVM did not exit normally?)")
    summary = log_text[index:]
    parsed = parse_nmt(summary)
    if parsed["total"] is None:
        raise RecordError("nmt: the summary has no Total line (truncated)")
    return summary


def tmpfs_used(container, run=docker_runner):
    """Bytes in use on the container's /tmp (df), or RecordError."""
    code, out, err = _exec(run, container, "df -P -B1 /tmp")
    lines = out.decode("utf-8", "replace").strip().splitlines()
    if code != 0 or len(lines) < 2:
        raise RecordError(f"df /tmp in {container} exited {code}: {err.strip()}")
    fields = lines[-1].split()
    if len(fields) < 4 or not fields[2].isdigit():
        raise RecordError(f"df /tmp: unexpected line {lines[-1]!r}")
    return int(fields[2])


def store(data, path):
    """Write data gzip-compressed (one level, no name, mtime 0) to path; return the run.json entry."""
    path = pathlib.Path(path)
    raw = data if isinstance(data, bytes) else data.encode("utf-8")
    packed = gzip.compress(raw, compresslevel=9, mtime=0)
    path.write_bytes(packed)
    return {"file": path.name, "bytes": len(raw), "gzip_bytes": len(packed),
            "sha256": hashlib.sha256(raw).hexdigest(), "gzip_sha256": hashlib.sha256(packed).hexdigest()}


# --- collection before teardown (the perf runners call this) ---------------------------------------------------

STOP_GRACE_S = 30


def requested(appended):
    """The record kinds an appended options string asks for, by the exact tokens options_for writes: gc (unified
    logging to GC_LOG), jfr (the recording named JFR_NAME), nmt (summary tracking and PrintNMTStatistics). Any other
    option, and a partial set of NMT options, requests nothing. Returns a list in RECORD_KINDS order."""
    tokens = str(appended or "").split()
    found = set()
    for token in tokens:
        if token.startswith("-Xlog:") and f":file={GC_LOG}:" in token:
            found.add("gc")
        if token.startswith(f"-XX:StartFlightRecording:name={JFR_NAME},"):
            found.add("jfr")
    if all(option in tokens for option in NMT_OPTIONS):
        found.add("nmt")
    return [kind for kind in RECORD_KINDS if kind in found]


SIZE_TOKENS = (("gc", re.compile(r":filecount=(\d+),filesize=(\d+)m$")),
               ("jfr", re.compile(r",maxsize=(\d+)m,")))


def bounds_for(appended):
    """bounds() of the records an appended options string asks for, with the rotation and size values read from the
    tokens options_for wrote (a preregistered cell may set gc_filecount, gc_filesize_mib and jfr_maxsize_mib), so
    run.json records the /tmp upper bound the run actually had. A requested record whose size cannot be read from
    its token raises ValueError."""
    kinds = requested(appended)
    sizes = {}
    for token in str(appended or "").split():
        if "gc" in kinds and token.startswith("-Xlog:") and f":file={GC_LOG}:" in token:
            match = SIZE_TOKENS[0][1].search(token)
            if not match:
                raise ValueError(f"gc: no filecount/filesize in {token!r}")
            sizes.update(gc_filecount=int(match.group(1)), gc_filesize_mib=int(match.group(2)))
        if "jfr" in kinds and token.startswith(f"-XX:StartFlightRecording:name={JFR_NAME},"):
            match = SIZE_TOKENS[1][1].search(token + ",")
            if not match:
                raise ValueError(f"jfr: no maxsize in {token!r}")
            sizes["jfr_maxsize_mib"] = int(match.group(1))
    return bounds(kinds, **sizes)


def plan_for(java_opts_append):
    """{service: [kinds]} for every service whose appended options request a record (requested)."""
    plan = {}
    for service, appended in sorted((java_opts_append or {}).items()):
        kinds = requested(appended)
        if kinds:
            plan[service] = kinds
    return plan


def docker_time(value):
    """Docker's RFC 3339 time (nanosecond fraction allowed) as an aware datetime, or None."""
    match = re.fullmatch(r"(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)", str(value or "").strip())
    if not match:
        return None
    stamp = dt.datetime.fromisoformat(match.group(1) + "." + ((match.group(2) or "") + "000000")[:6]
                                      + ("+00:00" if match.group(3) == "Z" else match.group(3)))
    return None if stamp.year < 2000 else stamp


def _stop_and_logs(container, run, grace_s):
    """docker stop (SIGTERM, then SIGKILL after grace_s), the exit code, and the container log text."""
    code, _out, err = run(["docker", "stop", "-t", str(grace_s), container], timeout=grace_s + 60)
    if code != 0:
        raise RecordError(f"nmt: docker stop {container} exited {code}: {err.strip()}")
    code, out, err = run(["docker", "inspect", "--format", "{{.State.ExitCode}} {{.State.OOMKilled}}", container])
    fields = out.decode("utf-8", "replace").split()
    if code != 0 or len(fields) != 2 or not fields[0].lstrip("-").isdigit():
        raise RecordError(f"nmt: docker inspect {container} exited {code}: {err.strip()}")
    code, out, err = run(["docker", "logs", container], timeout=120)
    if code != 0:
        raise RecordError(f"nmt: docker logs {container} exited {code}: {err.strip()}")
    return int(fields[0]), fields[1] == "true", out.decode("utf-8", "replace"), err


def _container_of(containers, service):
    record = containers.get(service) if isinstance(containers, dict) else None
    container = record.get("container_id") if isinstance(record, dict) else record
    name = record.get("name") if isinstance(record, dict) else None
    return container, name


def stop_clients(clients, containers, run=docker_runner, grace_s=STOP_GRACE_S, clock=None):
    """Stop the client containers (docker stop: SIGTERM, SIGKILL after grace_s) in order; return one row per client
    {service, container, exit_code, stop_seconds}. A client the containers map does not hold, or a docker stop or
    inspect that fails, raises RecordError."""
    import time
    clock = clock or time.monotonic
    rows = []
    for service in clients:
        container, name = _container_of(containers, service)
        if not container:
            raise RecordError(f"nmt: client {service} has no container to stop")
        before = clock()
        code, _out, err = run(["docker", "stop", "-t", str(grace_s), container], timeout=grace_s + 60)
        if code != 0:
            raise RecordError(f"nmt: docker stop {container} (client {service}) exited {code}: {err.strip()}")
        took = clock() - before
        code, out, err = run(["docker", "inspect", "--format", "{{.State.ExitCode}} {{.State.OOMKilled}}", container])
        fields = out.decode("utf-8", "replace").split()
        if code != 0 or not fields or not fields[0].lstrip("-").isdigit():
            raise RecordError(f"nmt: docker inspect {container} (client {service}) exited {code}: {err.strip()}")
        rows.append({"service": service, "container": name, "exit_code": int(fields[0]),
                     "stop_seconds": round(took, 3)})
    return rows


def collect(out_dir, plan, containers, run=docker_runner, grace_s=STOP_GRACE_S, clock=None, clients=(), appended=None):
    """Read every planned record out of the running containers and store it under out_dir; return run.json's
    jvm_records entry {service: {...}}.

    plan is plan_for(...); containers maps a service to the record perfkit.up returns (container_id, name,
    started_at). First, for each service, the bytes in use on /tmp, the GC log (all rotated files) and the JFR
    recording are read while the container runs. Then, when any service has nmt, the client containers named in
    clients are stopped first (stop_clients): a gateway's gRPC server waits for every open call when it stops, and
    the device simulators hold their Connect streams open, so a gateway stopped under them would not exit within
    grace_s and would print no summary. Then each service with nmt is stopped with SIGTERM (docker stop, SIGKILL
    after grace_s) and the summary read from its log; each nmt entry records clients_stopped_first. Every file is
    stored gzip-compressed (store) with its SHA-256 and sizes. A requested record that is missing or truncated
    raises RecordError; so does a service the plan names without a container. appended ({service: the appended
    options string}, as run.json's overrides.java_opts_append) gives each entry's bounds from the sizes actually
    appended (bounds_for); without it the bounds are those of the default sizes."""
    import time
    clock = clock or time.monotonic
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    entries = {}
    for service, kinds in plan.items():
        record = containers.get(service) if isinstance(containers, dict) else None
        container = (record or {}).get("container_id") if isinstance(record, dict) else record
        if not container:
            raise RecordError(f"{service}: no container to read records from")
        entry = {"container": (record or {}).get("name") if isinstance(record, dict) else None,
                 "records": list(kinds),
                 "bounds": bounds_for(appended[service]) if appended and appended.get(service) else bounds(kinds)}
        entry["tmpfs_used_bytes"] = tmpfs_used(container, run=run)
        if "gc" in kinds:
            gc = read_gc(container, run=run)
            entry["gc"] = store(gc["text"], out_dir / f"{service}-gc.log.gz")
            entry["gc"]["files"] = [{"path": f["path"], "bytes": f["bytes"]} for f in gc["files"]]
        if "jfr" in kinds:
            started = docker_time(record.get("started_at")) if isinstance(record, dict) else None
            jfr = read_jfr(container, run=run, started_at=started)
            entry["jfr"] = store(jfr["data"], out_dir / f"{service}.jfr.gz")
            entry["jfr"].update({key: jfr[key] for key in ("method", "chunks", "sealed", "first_chunk_after_start_s")
                                 if key in jfr})
        entries[service] = entry
    clients_stopped = []
    if any("nmt" in kinds for kinds in plan.values()):
        clients_stopped = stop_clients(clients or (), containers, run=run, grace_s=grace_s, clock=clock)
    for service, kinds in plan.items():
        if "nmt" not in kinds:
            continue
        record = containers[service]
        container = record.get("container_id") if isinstance(record, dict) else record
        before = clock()
        exit_code, oom, out, err = _stop_and_logs(container, run, grace_s)
        stopped = clock() - before
        try:
            summary = read_nmt(out)
        except RecordError:
            summary = read_nmt(err)
        entry = entries[service]
        entry["nmt"] = store(summary, out_dir / f"{service}-nmt.txt.gz")
        entry["nmt"].update({"stop": "SIGTERM", "stop_grace_s": grace_s, "stop_seconds": round(stopped, 3),
                             "exit_code": exit_code, "oom_killed": oom, "summary": parse_nmt(summary),
                             "clients_stopped_first": clients_stopped})
    return entries


# --- parsers ----------------------------------------------------------------------------------------------------

LINE = re.compile(r"^\[(?P<utc>[^\]]+)\]\[(?P<up>\d+(?:\.\d+)?)s\]\[(?P<level>\w+)\s*\]\[(?P<tags>[^\]]+?)\s*\] "
                  r"(?P<msg>.*)$")
GC_START = re.compile(r"\]\[gc\s*\] Using (Serial|G1|Parallel|Shenandoah|The Z Garbage Collector)\s*$", re.M)
COLLECTOR = {"Serial": "serial", "G1": "g1", "Parallel": "parallel", "Shenandoah": "shenandoah",
             "The Z Garbage Collector": "zgc"}
# Serial, Parallel and G1: the [gc] line that ends a pause carries the heap transition and the pause time.
STW_PAUSE = re.compile(r"^GC\((?P<gc>\d+)\) (?P<name>Pause .+?) \d+[KMGT]->\d+[KMGT]\(\d+[KMGT]\) "
                       r"(?P<ms>\d+(?:\.\d+)?)ms$")
# Generational ZGC: the [gc,phases] lines of its three short pauses per generation (y: the young collection of a
# minor GC; Y and O: the young and old generation of a major GC). Concurrent phases are not pauses.
Z_PAUSE = re.compile(r"^GC\((?P<gc>\d+)\) (?P<gen>[yYO]): (?P<name>Pause Mark Start|Pause Mark End|"
                     r"Pause Relocate Start)(?: \((?P<cause>[^)]*)\))? (?P<ms>\d+(?:\.\d+)?)ms$")
Z_COLLECTION = re.compile(r"^GC\((?P<gc>\d+)\) (?P<name>(?:Minor|Major) Collection) \((?P<cause>[^)]*)\) .*"
                          r" (?P<s>\d+(?:\.\d+)?)s$")
SAFEPOINT = re.compile(r'^Safepoint "(?P<name>[^"]+)", Time since last: (?P<since>\d+) ns, '
                       r"Reaching safepoint: (?P<reach>\d+) ns, (?:Cleanup: (?P<cleanup>\d+) ns, )?"
                       r"At safepoint: (?P<at>\d+) ns, (?:Leaving safepoint: (?P<leave>\d+) ns, )?"
                       r"Total: (?P<total>\d+) ns")


def percentile(sorted_values, q):
    """Nearest-rank percentile (q in 0..100) of an ascending list; None for an empty list."""
    if not sorted_values:
        return None
    rank = max(1, math.ceil(round(q * len(sorted_values) / 100.0, 9)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


def summarize(values):
    ordered = sorted(values)
    return {"count": len(ordered), "sum": round(sum(ordered), 6), "max": ordered[-1] if ordered else None,
            "p50": percentile(ordered, 50), "p90": percentile(ordered, 90), "p99": percentile(ordered, 99),
            "p99.9": percentile(ordered, 99.9)}


def log_lines(text):
    for raw in text.splitlines():
        match = LINE.match(raw)
        if match:
            yield match


def parse_gc_log(text):
    """Pauses of one JVM's unified GC log (lines of any rotated file, in any order: sorted by uptime here).

    Returns {"collector", "pauses": [{"gc", "name", "generation", "cause", "ms", "uptime_s"}], "summary_ms",
    "by_name": {name: summary}, "collections", "unmatched_pause_lines"}. ZGC's collection lines
    ("Minor Collection ... 0.004s") and every "Concurrent ..." phase measure work the application runs alongside;
    they are not pauses.
    """
    collector = None
    pauses, collections, skipped = [], [], 0
    for match in sorted(log_lines(text), key=lambda m: float(m.group("up"))):
        tags, msg, up = match.group("tags"), match.group("msg").rstrip(), float(match.group("up"))
        if tags == "gc":
            start = re.fullmatch(r"Using (.+)", msg)
            if start and start.group(1) in COLLECTOR:
                collector = COLLECTOR[start.group(1)]
                continue
            pause = STW_PAUSE.match(msg)
            if pause:
                pauses.append({"gc": int(pause.group("gc")), "name": _pause_name(pause.group("name")),
                               "generation": None, "cause": _pause_cause(pause.group("name")),
                               "ms": float(pause.group("ms")), "uptime_s": up})
                continue
            coll = Z_COLLECTION.match(msg)
            if coll:
                collections.append({"gc": int(coll.group("gc")), "name": coll.group("name"),
                                    "cause": coll.group("cause"), "ms": float(coll.group("s")) * 1000.0,
                                    "uptime_s": up})
                continue
            if re.match(r"GC\(\d+\) Pause ", msg) and re.search(r"\d ?ms$", msg):
                skipped += 1  # a pause line this parser does not read: a format it does not know
        elif tags == "gc,phases":
            zp = Z_PAUSE.match(msg)
            if zp:
                pauses.append({"gc": int(zp.group("gc")), "name": zp.group("name"), "generation": zp.group("gen"),
                               "cause": zp.group("cause"), "ms": float(zp.group("ms")), "uptime_s": up})
            elif re.match(r"GC\(\d+\) [yYO]: Pause ", msg):
                skipped += 1  # a ZGC pause line this parser does not read
    if collector is None:
        raise ValueError("no 'Using <collector>' line: the log lost its start or is not a unified GC log")
    if collector != "zgc":
        pauses = [p for p in pauses if p["generation"] is None]
    else:
        pauses = [p for p in pauses if p["generation"] is not None]
    by_name = {}
    for p in pauses:
        key = (p["generation"] + ": " if p["generation"] else "") + p["name"]
        by_name.setdefault(key, []).append(p["ms"])
    return {"collector": collector, "pauses": pauses, "summary_ms": summarize([p["ms"] for p in pauses]),
            "by_name": {k: summarize(v) for k, v in sorted(by_name.items())},
            "collections": len({c["gc"] for c in collections} | {p["gc"] for p in pauses}),
            "unmatched_pause_lines": skipped}


def _groups(text):
    """Top-level parenthesised groups: 'Pause Full (System.gc())' -> ['System.gc()']."""
    groups, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char == "(":
            if depth == 0:
                start = index + 1
            depth += 1
        elif char == ")" and depth:
            depth -= 1
            if depth == 0:
                groups.append(text[start:index])
    return groups


def _pause_name(text):
    """'Pause Young (Normal) (G1 Evacuation Pause)' -> 'Pause Young'; 'Pause Remark' -> 'Pause Remark'."""
    return text.split(" (", 1)[0]


def _pause_cause(text):
    causes = _groups(text)
    return " / ".join(causes) if causes else None


def parse_safepoints(text):
    """Safepoint operations from the [safepoint] lines: {"operations": [...], "summary_ns": {"total", "reaching",
    "at"}, "by_name": {name: summary of total}}."""
    ops = []
    for match in sorted(log_lines(text), key=lambda m: float(m.group("up"))):
        if match.group("tags") != "safepoint":
            continue
        sp = SAFEPOINT.match(match.group("msg"))
        if sp:
            ops.append({"name": sp.group("name"), "reaching_ns": int(sp.group("reach")), "at_ns": int(sp.group("at")),
                        "total_ns": int(sp.group("total")), "uptime_s": float(match.group("up"))})
    by_name = {}
    for op in ops:
        by_name.setdefault(op["name"], []).append(op["total_ns"])
    return {"operations": ops,
            "summary_ns": {"total": summarize([o["total_ns"] for o in ops]),
                           "reaching": summarize([o["reaching_ns"] for o in ops]),
                           "at": summarize([o["at_ns"] for o in ops])},
            "by_name": {k: summarize(v) for k, v in sorted(by_name.items())}}


NMT_UNIT = {"": 1, "B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}
NMT_PAIR = r"reserved=(?P<r>\d+)(?P<ru>KB|MB|GB|B)?, committed=(?P<c>\d+)(?P<cu>KB|MB|GB|B)?"


def parse_nmt(text):
    """{"total": {"reserved", "committed"} in bytes or None, "categories": {label: {...}}, "named": {...}} from the
    last native-memory summary in text. Values printed in KB/MB/GB are converted to bytes."""
    index = text.rfind(NMT_HEADER)
    body = text[index:] if index >= 0 else text
    total = None
    cats = {}
    for line in body.splitlines():
        line = line.strip()
        tm = re.match(r"Total: " + NMT_PAIR, line)
        if tm and total is None:
            total = _nmt_pair(tm)
            continue
        cm = re.match(r"-\s+(?P<name>[A-Za-z][A-Za-z ]*?) \(" + NMT_PAIR, line)
        if cm:
            cats[cm.group("name")] = _nmt_pair(cm)
    named = {key: cats.get(label) for key, label in NMT_NAMED.items()}
    return {"total": total, "categories": cats, "named": named}


def _nmt_pair(match):
    return {"reserved": int(match.group("r")) * NMT_UNIT[match.group("ru") or ""],
            "committed": int(match.group("c")) * NMT_UNIT[match.group("cu") or ""]}


ISO_DURATION = re.compile(r"^PT(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?$")


def duration_ms(text):
    """Milliseconds of an ISO-8601 duration as `jfr print --json` writes it (PT0.000022093S)."""
    match = ISO_DURATION.match(str(text))
    if not match:
        raise ValueError(f"not a JFR duration: {text!r}")
    return (int(match.group("h") or 0) * 3600 + int(match.group("m") or 0) * 60
            + float(match.group("s") or 0)) * 1000.0


# Frames of the JDK's own parking and sleeping code; the pinned event's stack starts inside them.
RUNTIME_FRAME_PREFIXES = ("java.lang.VirtualThread", "java.lang.Thread.", "jdk.internal.",
                          "java.util.concurrent.locks.LockSupport.")


def _frame_name(frame):
    method = frame.get("method") or {}
    owner = ((method.get("type") or {}).get("name") or "?").replace("/", ".")
    line = frame.get("lineNumber")
    return f"{owner}.{method.get('name', '?')}" + (f":{line}" if line not in (None, -1) else "")


def top_frame(event, skip_runtime=True):
    """The first frame of the event's stack trace; with skip_runtime, the first one outside the JDK's own parking,
    sleeping and continuation code (RUNTIME_FRAME_PREFIXES), or the deepest frame when every frame is inside it (the
    walk can stop at a VM call such as a class initializer; the event's pinned reason then names the cause)."""
    frames = ((event.get("values") or {}).get("stackTrace") or {}).get("frames") or []
    if not frames:
        return None
    names = [_frame_name(f) for f in frames]
    if skip_runtime:
        for name in names:
            if not name.startswith(RUNTIME_FRAME_PREFIXES):
                return name
        return names[-1]
    return names[0]


def _count(table, key):
    table[key] = table.get(key, 0) + 1


def _ranked(table):
    return dict(sorted(table.items(), key=lambda kv: (-kv[1], kv[0])))


def parse_jfr(document):
    """Summary of the events this collector records, from the parsed JSON of `jfr print --json`."""
    events = ((document or {}).get("recording") or {}).get("events")
    if not isinstance(events, list):
        raise ValueError("not the JSON of jfr print --json")
    pauses, gcs, pinned = [], [], []
    frames, raw_frames, reasons, operations = {}, {}, {}, {}
    starts = ends = 0
    stats = []
    for event in events:
        kind = event.get("type")
        values = event.get("values") or {}
        if kind == "jdk.GCPhasePause":
            pauses.append(duration_ms(values["duration"]))
        elif kind == "jdk.GarbageCollection":
            gcs.append({"name": values.get("name"), "cause": values.get("cause"),
                        "sum_of_pauses_ms": duration_ms(values["sumOfPauses"]),
                        "longest_pause_ms": duration_ms(values["longestPause"])})
        elif kind == "jdk.VirtualThreadPinned":
            pinned.append(duration_ms(values["duration"]))
            _count(frames, top_frame(event) or "(no stack trace)")
            _count(raw_frames, top_frame(event, skip_runtime=False) or "(no stack trace)")
            _count(reasons, values.get("pinnedReason") or "(not recorded)")
            _count(operations, values.get("blockingOperation") or "(not recorded)")
        elif kind == "jdk.ThreadStart":
            starts += 1
        elif kind == "jdk.ThreadEnd":
            ends += 1
        elif kind == "jdk.JavaThreadStatistics":
            stats.append({k: values.get(k) for k in ("activeCount", "daemonCount", "accumulatedCount", "peakCount")})
    return {
        "gc_phase_pause_ms": summarize(pauses),
        "garbage_collections": {"count": len(gcs), "sum_of_pauses_ms": summarize([g["sum_of_pauses_ms"] for g in gcs]),
                                "longest_pause_ms": summarize([g["longest_pause_ms"] for g in gcs])},
        "virtual_thread_pinned": {"duration_ms": summarize(pinned), "top_frames": _ranked(frames),
                                  "first_frames": _ranked(raw_frames), "reasons": _ranked(reasons),
                                  "blocking_operations": _ranked(operations)},
        "threads": {"started": starts, "ended": ends,
                    "peak": max((s["peakCount"] for s in stats if isinstance(s.get("peakCount"), int)), default=None),
                    "max_active": max((s["activeCount"] for s in stats if isinstance(s.get("activeCount"), int)),
                                      default=None),
                    "samples": len(stats)},
    }


# --- the host's jfr tool ----------------------------------------------------------------------------------------

def _java_spec(java):
    try:
        out = subprocess.run([java, "-XshowSettings:properties", "-version"], capture_output=True, text=True,
                             timeout=60).stderr
    except OSError:
        return None
    match = re.search(r"^\s*java\.specification\.version = (\d+)", out, re.M)
    return int(match.group(1)) if match else None


def build_java(env=None):
    """The build JDK's java (JAVA_HOME when it is 25 or later, else java on PATH), as java/scripts/mvn picks it."""
    env = os.environ if env is None else env
    home = env.get("JAVA_HOME")
    candidates = [str(pathlib.Path(home) / "bin" / "java")] if home else []
    on_path = shutil.which("java", path=env.get("PATH"))
    if on_path:
        candidates.append(on_path)
    for java in candidates:
        if os.access(java, os.X_OK) and (_java_spec(java) or 0) >= 25:
            return java
    raise RecordError("no JDK 25 or later for jfr print (JAVA_HOME or java on PATH)")


def jfr_command(java):
    """The jfr tool of that JDK: bin/jfr when the JDK has it, else the jdk.jfr module's main class."""
    tool = pathlib.Path(java).resolve().parent / "jfr"
    if os.access(tool, os.X_OK):
        return [str(tool)]
    return [java, "-m", "jdk.jfr/jdk.jfr.internal.tool.Main"]


def jfr_print(path, events=("jdk.GCPhasePause", "jdk.GarbageCollection", "jdk.VirtualThreadPinned",
                            "jdk.ThreadStart", "jdk.ThreadEnd", "jdk.JavaThreadStatistics"), java=None):
    """(parsed JSON, tool version) of `jfr print --json --events ...` on path with the build JDK."""
    java = java or build_java()
    command = jfr_command(java)
    version = subprocess.run(command + ["version"], capture_output=True, text=True, timeout=120)
    proc = subprocess.run(command + ["print", "--json", "--events", ",".join(events), str(path)],
                          capture_output=True, text=True, timeout=600)
    if proc.returncode != 0:
        raise RecordError(f"jfr print exited {proc.returncode}: {proc.stderr.strip()[:500]}")
    return json.loads(proc.stdout), (version.stdout or version.stderr).strip()


# --- command line -----------------------------------------------------------------------------------------------

def read_text(path):
    data = pathlib.Path(path).read_bytes()
    while data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8", "replace")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("gc", "safepoints"):
        sub.add_parser(name).add_argument("files", nargs="+")
    sub.add_parser("nmt").add_argument("file")
    sub.add_parser("jfr").add_argument("file")
    opt = sub.add_parser("options")
    opt.add_argument("records")
    opt.add_argument("--settings", default=None)
    opt.add_argument("--gc-filecount", type=int, default=GC_FILECOUNT)
    opt.add_argument("--gc-filesize", type=int, default=GC_FILESIZE_MIB)
    opt.add_argument("--jfr-maxsize", type=int, default=JFR_MAXSIZE_MIB)
    args = parser.parse_args(argv)
    try:
        if args.command in ("gc", "safepoints"):
            files = order_gc_files([(f, read_text(f)) for f in args.files])
            text = "\n".join(t for _, t in files)
            result = parse_gc_log(text) if args.command == "gc" else parse_safepoints(text)
        elif args.command == "nmt":
            result = parse_nmt(read_text(args.file))
        elif args.command == "jfr":
            src = pathlib.Path(args.file)
            data = src.read_bytes()
            if data[:2] == b"\x1f\x8b":
                import tempfile
                with tempfile.TemporaryDirectory() as tmp:
                    plain = pathlib.Path(tmp) / "recording.jfr"
                    plain.write_bytes(gzip.decompress(data))
                    document, version = jfr_print(plain)
            else:
                document, version = jfr_print(src)
            result = dict(parse_jfr(document), jfr_tool_version=version)
        else:
            result = {"options": options_for(args.records.split(","), settings=args.settings,
                                             gc_filecount=args.gc_filecount, gc_filesize_mib=args.gc_filesize,
                                             jfr_maxsize_mib=args.jfr_maxsize)}
    except (OSError, ValueError, RecordError) as exc:
        print(f"jvmrec: {exc}", file=sys.stderr)
        return 2
    json.dump(result, sys.stdout, indent=2, sort_keys=True)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
