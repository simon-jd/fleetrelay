#!/usr/bin/env python3
"""Recompute the P4-1 instrument self-test from a published evidence directory.

This file is copied to docs/evidence/<UTC date>-phase4-instruments/check.py and run there:

    python3 -B check.py

The evidence directory is the directory that contains this file. It does not import the
java/ tree. Helpers it needs, including voided_groups, are copied here.

Layout. An attempt is a directory that holds run.json. Publish either:

    <case>/<label>/run.json
    <case>/<label>/selftest.json

or a flat directory of attempts. <case> is selftest.json's "case" field when that file
exists, otherwise the first path component under this directory. Case names:

    accuracy-cpu, accuracy-mem, cpuset, startup, interrupt, overrides, quiet, hostyield, samplers

superseded/ is still checked for file rules. run.json files under superseded/ are not
required to carry the current code fingerprint.

File rules (every file, by magic bytes, not by name): no symbolic link, no executable
bit, no .jar, gzip only and only one level. A gzip whose decompressed bytes are gzip,
zip, xz, bzip2, zstd, 7z or tar is refused, and so is any file whose own bytes are one
of those formats other than a single gzip.

accuracy-cpu recomputes cpu_cores from cgroup.csv.gz (usage_usec delta over the monotonic
window of the rows) and requires 0.45 to 0.55 and a window of 27 to 35 seconds.
accuracy-mem recomputes the idle mean and the post-allocation mean from memory.csv.gz
and requires a difference of at least 67108864 bytes (the contract's 64 MiB) and at most
MEM_HIGH, 10 % above the 65 MiB the case writes. The case writes 1 MiB more than 64 MiB
because the idle baseline itself moves by some KiB between the two windows.

cpuset compares each positive attempt's inspect and cgroup cpusets with the lab plan
copied below. When java/perf/compose.perf.yml is present at the repository root (this
directory's parents[2] when the tree is the repository), that file's cpusets are compared
with the same plan. migrate may omit a cgroup reading (the one-shot has exited). The
negative control's run.json verdict is failed, its failure step names the cpuset check,
and it has no services and no sampler step.

interrupt: the child run (role interrupt-child, or a label ending in -child) has verdict
interrupted, exit code 2, and empty project and name residual lists.

overrides: gateway memory 201326592, control-api NanoCpus 2000000000 with cpuset
0-1,14-15, cpu.max 200000 100000 and the same effective cpuset, and a JAVA_TOOL_OPTIONS
line equal to the image value, a space, and the appended option. Eight negative controls
(neg-mismatch, neg-jto, neg-second, neg-hand, neg-xmx, neg-oom, neg-direct, neg-nocs) are
refused with no services recorded and project_empty true. neg-xmx, neg-oom, neg-direct and
neg-nocs are refused at flags-check, record flags_removed true, and the refusal names
MaxHeapSize, ExitOnOutOfMemoryError, MaxDirectMemorySize and MaxHeapSize. Every current
attempt that has a flags record has limits for each service in it, matching the service memory, CPU quota and cpuset for this configuration.

Every current run.json outside superseded/ (perf attempts, startup attempts and the
self-test cases) records runner_cpus [28, 29, 30, 31] and has host-state-before.txt and
host-state-after.txt. Each file has the header lines label:, utc:, git_sha: and machine:
in that order, and its label: line equals the attempt's label. The java:, go: and docker:
lines found in those files are printed.

quiet: summary (a) has no hit; summary (b) has hits only inside the noise span;
voided_groups of the three published groups returns exactly the noise group.

startup: three repetitions per service (control-api, gateway-a, dispatcher) and side,
and one first-command per side. The table is min, median and max. Beside that table,
each service and side prints how many repetitions were ready on the first poll and the
median first_poll_ms (the runner's floor, from State.StartedAt). A true
ready_on_first_poll is an upper bound: the service was ready before the runner could
ask. There is no pass/fail threshold on the times. gateway-b is recorded as the same
image and code as gateway-a. Each current single-service repetition (startup.json rows
with mode service) has image_id and expected_image_id equal to images/images.json for
that service's image and side (gateway-a and gateway-b use the stream-gateway image),
and verified contains the service and its dependencies. Every startup service has such
rows for both sides.

hostyield: each summary line has exactly the neutral keys and private_log_sha256.

samplers: from cgroup.csv.gz, cgroup.csv.gz.procs.json, pgconn.csv.gz, host.csv.gz
and each kind's .overhead.json (under the attempt or its samplers/ directory). Every
running service has at least 15 cgroup rows, non-decreasing usage_usec, memory_current
and rss_kib above 0. App and device processes are children of docker-init; their cmdline
is /usr/local/bin/fleetrelay or java with -jar /app/app.jar, following side and
device_side. postgres and redis use State.Pid. The recorded cgroup directory matches
selftest.json. pgconn has at least 3 samples, control-api and dispatcher addresses map
to those names, and each sample's client connections sum to more than 0. Each host tick
has 32 cpuN rows and the loadavg fields. The overhead table is cpu seconds and that
amount divided by wall seconds.

When this directory sits inside the repository, every run.json outside superseded/
records the current fingerprint: SHA-256 over the sorted "<path> <sha256>" lines of
git ls-files --cached --others --exclude-standard, docs/ and README.md excluded.

Exit 0 when every check passes, 1 otherwise. Each check prints its numbers.
"""
import hashlib
import gzip
import json
import math
import os
import pathlib
import stat
import subprocess
import sys
from datetime import datetime, timezone

sys.dont_write_bytecode = True

CASES = (
    "accuracy-cpu",
    "accuracy-mem",
    "cpuset",
    "startup",
    "interrupt",
    "overrides",
    "quiet",
    "hostyield",
    "samplers",
)
CPU_LOW = 0.45
CPU_HIGH = 0.55
WINDOW_MIN_S = 27.0
WINDOW_MAX_S = 35.0
MEM_DELTA = 67108864
MEM_ALLOC_MIB = 65
MEM_HIGH = int(MEM_ALLOC_MIB * 1048576 * 1.10)
GATEWAY_MEMORY = 201326592
CONTROL_NANO = 2000000000
CONTROL_CPUSET = "0-1,14-15"
CONTROL_CPU_MAX = "200000 100000"
STARTUP_SERVICES = ("control-api", "gateway-a", "dispatcher")
SIDES = ("go", "java")
GATEWAY_B_NOTE = "gateway-b is the same image and code as gateway-a"
OVERRIDE_ROLES = (
    "mem", "cpu", "jto", "neg-mismatch", "neg-jto", "neg-second", "neg-hand", "neg-xmx",
    "neg-oom", "neg-direct", "neg-nocs",
)
NEGATIVE_ROLES = (
    "neg-mismatch", "neg-jto", "neg-second", "neg-hand", "neg-xmx", "neg-oom", "neg-direct",
    "neg-nocs",
)
FLAG_REFUSALS = {
    "neg-xmx": "MaxHeapSize",
    "neg-oom": "ExitOnOutOfMemoryError",
    "neg-direct": "MaxDirectMemorySize",
    "neg-nocs": "MaxHeapSize",
}
# Compose service to the images.json service. gateway-a and gateway-b share stream-gateway.
STARTUP_IMAGE = {
    "control-api": "control-api",
    "dispatcher": "dispatcher",
    "gateway-a": "stream-gateway",
    "gateway-b": "stream-gateway",
}
RUNNER_CPUS = [28, 29, 30, 31]
HOST_STATE_HEADERS = ("label:", "utc:", "git_sha:", "machine:")
HOSTYIELD_KEYS = (
    "utc",
    "other_build_lock_free",
    "gpu_lock_free",
    "other_worker_idle",
    "other_containers",
    "private_log_sha256",
)
LAB_PLAN = {
    "control-api": "0-1",
    "dispatcher": "2-3",
    "gateway-a": "4-5",
    "gateway-b": "6-7",
    "postgres": "8-11",
    "migrate": "8-11",
    "redis": "12-13",
    "device-1": "16",
    "device-2": "17",
    "device-3": "18",
    "device-4": "19",
}
# Copied from quiet.py so this file does not import the java/ tree.
PUBLIC_QUIET_KEYS = (
    "utc",
    "lock_held",
    "foreign_frj_containers",
    "testcontainers",
    "foreign_builds",
    "foreign_ledger_lines",
    "hits",
)
SAMPLER_SERVICES = (
    "postgres",
    "redis",
    "control-api",
    "dispatcher",
    "gateway-a",
    "gateway-b",
    "device-1",
    "device-2",
    "device-3",
    "device-4",
)
SAMPLER_CHILD_SERVICES = (
    "control-api",
    "dispatcher",
    "gateway-a",
    "gateway-b",
    "device-1",
    "device-2",
    "device-3",
    "device-4",
)
SAMPLER_KINDS = ("cgroup", "pgconn", "host")
SAMPLER_MIN_ROWS = 15
SAMPLER_MIN_PG = 3
SAMPLER_HOST_CPUS = 32
SAMPLER_LOAD_FIELDS = ("load1", "load5", "load15", "running", "total")
SAMPLER_PG_SERVICES = ("control-api", "dispatcher")


def parse_utc(text):
    """UTC strings with a Z suffix, with or without seconds or microseconds."""
    raw = str(text).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    if len(raw) >= 16 and raw[16] in "+-" and raw[13] == ":":
        raw = raw[:16] + ":00" + raw[16:]
    if "." in raw:
        left, right = raw.split(".", 1)
        tz_at = None
        for index, char in enumerate(right):
            if char in "+-" and index > 0:
                tz_at = index
                break
        if tz_at is None:
            frac, tz = right, "+00:00"
        else:
            frac, tz = right[:tz_at], right[tz_at:]
        raw = f"{left}.{(frac + '000000')[:6]}{tz}"
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _infer_interval(times):
    """The sampling period: the median of gaps near the smallest positive gap."""
    ordered = sorted(times)
    gaps = []
    for left, right in zip(ordered, ordered[1:]):
        gap = (right - left).total_seconds()
        if gap > 0:
            gaps.append(gap)
    if not gaps:
        return None
    minimum = min(gaps)
    typical = sorted(gap for gap in gaps if gap <= minimum * 1.5)
    if not typical:
        typical = sorted(gaps)
    return typical[len(typical) // 2]


def voided_groups(summary_rows, groups):
    """Names of groups that contain a hit, a sample gap larger than 3 intervals, or no sample.

    `groups` are `{name, start, end}` UTC strings. The span is inclusive.
    """
    parsed = []
    for row in summary_rows or []:
        parsed.append((parse_utc(row["utc"]), int(row.get("hits") or 0)))
    parsed.sort(key=lambda item: item[0])
    interval = _infer_interval([moment for moment, _hits in parsed])
    voided = []
    for group in groups or []:
        start = parse_utc(group["start"])
        end = parse_utc(group["end"])
        inside = [(moment, hits) for moment, hits in parsed if start <= moment <= end]
        if not inside:
            voided.append(group["name"])
            continue
        if any(hits > 0 for _moment, hits in inside):
            voided.append(group["name"])
            continue
        if interval is not None and len(inside) >= 2:
            for left, right in zip(inside, inside[1:]):
                if (right[0] - left[0]).total_seconds() > 3 * interval:
                    voided.append(group["name"])
                    break
    return voided


def cpu_set(text):
    """The CPUs named by a cpuset string. "0-1" and "0,1" are the same set."""
    if text is None:
        return frozenset()
    raw = str(text).strip()
    if raw == "":
        return frozenset()
    found = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            left, right = part.split("-", 1)
            lo, hi = int(left), int(right)
            if hi < lo:
                raise ValueError(f"cpuset range {part} is empty")
            found.update(range(lo, hi + 1))
        else:
            found.add(int(part))
    return frozenset(found)


def parse_compose_cpusets(text):
    """Service cpuset values from compose.perf.yml. Comments and other keys are ignored."""
    current = None
    found = {}
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        row = raw.strip()
        if indent == 2 and row.endswith(":") and not row.startswith("-"):
            current = row[:-1].strip()
            found.setdefault(current, "")
            continue
        if current and row.startswith("cpuset:"):
            value = row.split(":", 1)[1].strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            found[current] = value
    return found


def compression_kind(data):
    """gzip, zip, xz, bzip2, zstd, 7z, tar, or None. Decided by magic bytes."""
    if data.startswith(b"\x1f\x8b"):
        return "gzip"
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return "zip"
    if data.startswith(b"\xfd7zXZ\x00"):
        return "xz"
    if data.startswith(b"BZh"):
        return "bzip2"
    if data.startswith(b"\x28\xb5\x2f\xfd"):
        return "zstd"
    if data.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if len(data) >= 262 and data[257:262] == b"ustar":
        return "tar"
    return None


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fingerprint_paths(root):
    proc = subprocess.run(
        ["git", "-C", str(root), "-c", "safe.directory=*", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise OSError(proc.stderr.decode(errors="replace").strip() or "git ls-files failed")
    names = {name.decode("utf-8", "surrogateescape") for name in proc.stdout.split(b"\0") if name}
    return sorted(name for name in names if not (name.startswith("docs/") or name == "README.md"))


def fingerprint(root):
    """SHA-256 over the sorted "<path> <sha256>" lines. docs/ and README.md are excluded."""
    root = pathlib.Path(root)
    lines = []
    for name in fingerprint_paths(root):
        path = root / name
        if path.is_symlink():
            digest = hashlib.sha256(os.readlink(path).encode("utf-8", "surrogateescape")).hexdigest()
        elif path.is_file():
            digest = sha256_file(path)
        else:
            continue
        lines.append(f"{name} {digest}\n")
    return hashlib.sha256("".join(lines).encode("utf-8", "surrogateescape")).hexdigest()


def discover_repo(evidence_dir):
    """The repository root when evidence lives at docs/evidence/<name>/, else None."""
    try:
        candidate = pathlib.Path(evidence_dir).resolve().parents[2]
    except IndexError:
        return None
    if (candidate / ".git").exists() or (candidate / "java" / "perf" / "compose.perf.yml").is_file():
        return candidate
    return None


def _load_json(path):
    return json.loads(pathlib.Path(path).read_text())


def _read_jsonl(path):
    rows = []
    for line in pathlib.Path(path).read_text().splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def _read_csv_gz(path):
    import csv
    with gzip.open(path, "rt", newline="") as handle:
        return list(csv.DictReader(handle))


def _rel(path, evidence):
    try:
        return str(pathlib.Path(path).resolve().relative_to(pathlib.Path(evidence).resolve()))
    except ValueError:
        return str(path)


def _under_superseded(path, evidence):
    try:
        parts = pathlib.Path(path).resolve().relative_to(pathlib.Path(evidence).resolve()).parts
    except ValueError:
        parts = pathlib.Path(path).parts
    return "superseded" in parts


def _case_of(directory, evidence):
    selftest = directory / "selftest.json"
    if selftest.is_file() and not selftest.is_symlink():
        try:
            data = _load_json(selftest)
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("case"):
            return str(data["case"])
    try:
        parts = directory.resolve().relative_to(pathlib.Path(evidence).resolve()).parts
    except ValueError:
        parts = ()
    if not parts:
        return ""
    return parts[0]


def _fmt(number):
    if isinstance(number, float):
        return f"{number:.3f}"
    return str(number)


def _median(values):
    ordered = sorted(values)
    count = len(ordered)
    mid = count // 2
    if count % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def check_evidence(evidence_dir, repo_root=None):
    """Run every check. Return (0 or 1, list of problem strings)."""
    evidence = pathlib.Path(evidence_dir)
    problems = []

    def problem(text):
        problems.append(text)
        print(f"FAIL {text}")

    def ok(text):
        print(f"PASS {text}")

    if repo_root is None:
        repo_root = discover_repo(evidence)
    repo_root = pathlib.Path(repo_root) if repo_root else None

    _check_files(evidence, problem, ok)
    attempts = _attempts(evidence)
    by_case = {}
    for directory, run, selftest in attempts:
        if _under_superseded(directory, evidence):
            continue
        case = _case_of(directory, evidence)
        by_case.setdefault(case, []).append((directory, run, selftest))

    _check_accuracy_cpu(by_case.get("accuracy-cpu") or [], problem, ok)
    _check_accuracy_mem(by_case.get("accuracy-mem") or [], problem, ok)
    _check_cpuset(by_case.get("cpuset") or [], repo_root, problem, ok)
    _check_interrupt(by_case.get("interrupt") or [], problem, ok)
    _check_overrides(by_case.get("overrides") or [], problem, ok)
    _check_quiet(by_case.get("quiet") or [], problem, ok)
    _check_startup(by_case.get("startup") or [], evidence, problem, ok)
    _check_hostyield(by_case.get("hostyield") or [], problem, ok)
    _check_samplers(by_case.get("samplers") or [], problem, ok)
    _check_runner_records(attempts, evidence, problem, ok)
    _check_flag_limits(attempts, evidence, problem, ok)
    _check_fingerprint(evidence, attempts, repo_root, problem, ok)

    if problems:
        print(f"fail {len(problems)}")
        return 1, problems
    print("pass 0")
    return 0, problems


def _check_files(evidence, problem, ok):
    if not evidence.is_dir():
        problem(f"{evidence} is not a directory")
        return
    files = 0
    gzip_files = 0
    for dirpath, dirnames, filenames in os.walk(evidence, followlinks=False):
        for name in list(dirnames) + list(filenames):
            path = pathlib.Path(dirpath) / name
            rel = _rel(path, evidence)
            try:
                st = path.lstat()
            except OSError as exc:
                problem(f"{rel}: {exc}")
                continue
            if stat.S_ISLNK(st.st_mode):
                problem(f"{rel}: symbolic link")
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            files += 1
            if st.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
                problem(f"{rel}: executable bit")
            if name.endswith(".jar"):
                problem(f"{rel}: jar")
            try:
                data = path.read_bytes()
            except OSError as exc:
                problem(f"{rel}: {exc}")
                continue
            kind = compression_kind(data)
            if kind == "gzip":
                gzip_files += 1
                try:
                    plain = gzip.decompress(data)
                except (OSError, EOFError, gzip.BadGzipFile) as exc:
                    problem(f"{rel}: gzip does not decompress ({exc})")
                    continue
                inner = compression_kind(plain)
                if inner:
                    problem(f"{rel}: decompressed content is {inner}")
            elif kind:
                problem(f"{rel}: {kind} content")
    ok(f"files {files} gzip {gzip_files}")


def _attempts(evidence):
    found = []
    if not evidence.is_dir():
        return found
    for dirpath, _dirnames, filenames in os.walk(evidence, followlinks=False):
        directory = pathlib.Path(dirpath)
        if directory.is_symlink():
            continue
        names = set(filenames)
        if "run.json" not in names and "selftest.json" not in names:
            continue
        run = None
        selftest = None
        if "run.json" in names and not (directory / "run.json").is_symlink():
            try:
                run = _load_json(directory / "run.json")
            except (OSError, ValueError):
                run = None
        if "selftest.json" in names and not (directory / "selftest.json").is_symlink():
            try:
                selftest = _load_json(directory / "selftest.json")
            except (OSError, ValueError):
                selftest = None
        if run is None and selftest is None:
            continue
        found.append((directory, run if isinstance(run, dict) else None, selftest if isinstance(selftest, dict) else None))
    return found


def _check_accuracy_cpu(rows, problem, ok):
    if not rows:
        problem("accuracy-cpu: no attempt")
        return
    for directory, _run, selftest in rows:
        label = (selftest or {}).get("label") or directory.name
        csv_name = (selftest or {}).get("csv") or "cgroup.csv.gz"
        container = (selftest or {}).get("container")
        path = directory / csv_name
        if not path.is_file():
            problem(f"accuracy-cpu {label}: missing {csv_name}")
            continue
        if not container:
            problem(f"accuracy-cpu {label}: no container name")
            continue
        try:
            table = [row for row in _read_csv_gz(path) if row.get("container") == container]
            cores, window_s = _cpu_cores(table)
        except (OSError, ValueError, KeyError, gzip.BadGzipFile) as exc:
            problem(f"accuracy-cpu {label}: {exc}")
            continue
        recorded = (selftest or {}).get("cpu_cores")
        match = recorded is None or abs(float(recorded) - cores) <= 1e-9
        inside = CPU_LOW <= cores <= CPU_HIGH and WINDOW_MIN_S <= window_s <= WINDOW_MAX_S
        text = f"accuracy-cpu {label}: cpu_cores {cores:.6f} window_s {window_s:.3f} recorded {recorded}"
        if inside and match:
            ok(text)
        else:
            problem(text + (" recorded differs" if not match else " outside 0.45-0.55 or the 30 s window"))


def _cpu_cores(rows):
    if len(rows) < 2:
        raise ValueError("cpu_cores needs two rows")
    first, last = rows[0], rows[-1]
    used = int(last["usage_usec"]) - int(first["usage_usec"])
    window_ns = int(last["mono_ns"]) - int(first["mono_ns"])
    if window_ns <= 0:
        raise ValueError("cpu_cores window is not positive")
    window_s = window_ns / 1_000_000_000
    cores = (used / 1_000_000) / window_s
    return cores, window_s


def _check_accuracy_mem(rows, problem, ok):
    if not rows:
        problem("accuracy-mem: no attempt")
        return
    for directory, _run, selftest in rows:
        label = (selftest or {}).get("label") or directory.name
        csv_name = (selftest or {}).get("csv") or "memory.csv.gz"
        path = directory / csv_name
        if selftest is None or "before_mono_ns_max" not in selftest or "after_mono_ns_min" not in selftest:
            problem(f"accuracy-mem {label}: missing window bounds")
            continue
        before_max = int(selftest["before_mono_ns_max"])
        after_min = int(selftest["after_mono_ns_min"])
        if before_max >= after_min:
            problem(f"accuracy-mem {label}: windows overlap")
            continue
        if not path.is_file():
            problem(f"accuracy-mem {label}: missing {csv_name}")
            continue
        try:
            table = _read_csv_gz(path)
            before_mean, after_mean = _memory_means(table, before_max, after_min)
        except (OSError, ValueError, KeyError, gzip.BadGzipFile) as exc:
            problem(f"accuracy-mem {label}: {exc}")
            continue
        delta = after_mean - before_mean
        recorded_before = selftest.get("mean_before")
        recorded_after = selftest.get("mean_after")
        match = True
        if recorded_before is not None and abs(float(recorded_before) - before_mean) > 1e-6:
            match = False
        if recorded_after is not None and abs(float(recorded_after) - after_mean) > 1e-6:
            match = False
        text = (f"accuracy-mem {label}: mean_before {before_mean:.3f} mean_after {after_mean:.3f} "
                f"delta {delta:.3f}")
        in_bounds = MEM_DELTA <= delta <= MEM_HIGH
        if in_bounds and match:
            ok(text)
        else:
            reason = "" if delta >= MEM_DELTA else " below 64 MiB"
            if delta > MEM_HIGH:
                reason = f" above {MEM_HIGH}"
            problem(text + ("" if match else " recorded means differ") + reason)


def _memory_means(rows, before_max, after_min):
    before, after = [], []
    for row in rows:
        mono = int(row["mono_ns"])
        if row.get("memory_current") in (None, ""):
            raise ValueError("memory_current is empty")
        value = int(row["memory_current"])
        if mono <= before_max:
            before.append(value)
        if mono >= after_min:
            after.append(value)
    if not before or not after:
        raise ValueError("a memory window has no rows")
    return sum(before) / len(before), sum(after) / len(after)


def _check_cpuset(rows, repo_root, problem, ok):
    compose = None
    if repo_root is not None:
        path = pathlib.Path(repo_root) / "java" / "perf" / "compose.perf.yml"
        if path.is_file():
            compose = parse_compose_cpusets(path.read_text())
            for service, expected in LAB_PLAN.items():
                if cpu_set(compose.get(service)) != cpu_set(expected):
                    problem(f"cpuset plan: compose.perf.yml {service} is {compose.get(service)!r}, plan is {expected}")
            if not any(cpu_set(compose.get(service)) != cpu_set(expected) for service, expected in LAB_PLAN.items()):
                ok("cpuset plan matches compose.perf.yml")
        else:
            ok("compose.perf.yml absent, plan table only")
    positives = []
    refusals = []
    for directory, run, selftest in rows:
        if (selftest or {}).get("expected_refusal"):
            refusals.append((directory, run, selftest))
        else:
            positives.append((directory, run, selftest))
    if not positives:
        problem("cpuset: no positive attempt")
    for directory, run, selftest in positives:
        label = (selftest or {}).get("label") or directory.name
        containers = (selftest or {}).get("containers") or []
        by_service = {row.get("service"): row for row in containers}
        bad = []
        for service, expected in LAB_PLAN.items():
            row = by_service.get(service)
            if not row:
                bad.append(f"{service} missing")
                continue
            if cpu_set(row.get("inspect_cpuset")) != cpu_set(expected):
                bad.append(f"{service} inspect {row.get('inspect_cpuset')}")
            cgroup = row.get("cgroup_cpuset")
            if cgroup is None:
                if service != "migrate":
                    bad.append(f"{service} cgroup missing")
            elif cpu_set(cgroup) != cpu_set(expected):
                bad.append(f"{service} cgroup {cgroup}")
        if run is not None and run.get("verdict") not in (None, "passed"):
            bad.append(f"verdict {run.get('verdict')}")
        if bad:
            problem(f"cpuset {label}: {', '.join(bad)}")
        else:
            ok(f"cpuset {label}: {len(LAB_PLAN)} services match the lab plan")
    if not refusals:
        problem("cpuset: no negative control")
    for directory, run, selftest in refusals:
        label = (selftest or {}).get("label") or directory.name
        failure = (run or {}).get("failure") or {}
        step = str(failure.get("step") or "")
        steps = [item.get("step") for item in (run or {}).get("steps") or []]
        services = (run or {}).get("services") or {}
        measured = bool(services) or any(name in ("sampler", "measure") for name in steps)
        refused = (run or {}).get("verdict") == "failed" and "cpuset" in step and not measured
        text = f"cpuset refusal {label}: verdict {(run or {}).get('verdict')} step {step or '-'}"
        if refused:
            ok(text)
        else:
            problem(text + " (wanted failed at the cpuset check before measurement)")


def _empty_lists(node):
    if not isinstance(node, dict):
        return False
    for key in ("containers", "networks", "volumes"):
        if node.get(key) not in ([], ()):
            return False
    return True


def _check_interrupt(rows, problem, ok):
    children = []
    for directory, run, selftest in rows:
        role = (run or {}).get("role") or (selftest or {}).get("role")
        label = (run or {}).get("label") or (selftest or {}).get("label") or directory.name
        if role == "interrupt-child" or str(label).endswith("-child"):
            children.append((directory, run, selftest, label))
    if not children:
        problem("interrupt: no child attempt")
        return
    for directory, run, _selftest, label in children:
        lists = (run or {}).get("residual_lists") or {}
        empty = _empty_lists(lists.get("project")) and _empty_lists(lists.get("name"))
        verdict = (run or {}).get("verdict")
        code = (run or {}).get("exit_code")
        text = f"interrupt {label}: verdict {verdict} exit {code} residual_empty {empty}"
        if verdict == "interrupted" and code == 2 and empty:
            ok(text)
        else:
            problem(text)


def _check_overrides(rows, problem, ok):
    found = {}
    for directory, run, selftest in rows:
        role = (selftest or {}).get("role")
        if role in (None, "aggregate"):
            continue
        found.setdefault(role, []).append((directory, run, selftest))
    for role in OVERRIDE_ROLES:
        if role not in found:
            problem(f"overrides: missing {role}")
    for role, items in found.items():
        if role not in OVERRIDE_ROLES:
            problem(f"overrides: unknown role {role}")
            continue
        for directory, run, selftest in items:
            label = (selftest or {}).get("label") or directory.name
            if role == "mem":
                _check_mem_override(label, selftest, run, problem, ok)
            elif role == "cpu":
                _check_cpu_override(label, selftest, run, problem, ok)
            elif role == "jto":
                _check_jto_override(directory, label, selftest, run, problem, ok)
            elif role in NEGATIVE_ROLES:
                _check_negative_override(directory, label, role, selftest, run, problem, ok)


def _passed_run(run):
    return run is not None and run.get("verdict") == "passed"


def _check_mem_override(label, selftest, run, problem, ok):
    gateways = (selftest or {}).get("gateways") or {}
    bad = []
    if not _passed_run(run):
        bad.append(f"verdict {(run or {}).get('verdict')}")
    for name in ("gateway-a", "gateway-b"):
        row = gateways.get(name) or {}
        if int(row.get("memory") or -1) != GATEWAY_MEMORY:
            bad.append(f"{name} Memory {row.get('memory')}")
        if str(row.get("memory_max")).strip() != str(GATEWAY_MEMORY):
            bad.append(f"{name} memory.max {row.get('memory_max')}")
    text = f"overrides mem {label}: Memory and memory.max {GATEWAY_MEMORY}"
    if bad:
        problem(text + " " + ", ".join(bad))
    else:
        ok(text)


def _cpu_max_ok(value):
    return str(value or "").split() == CONTROL_CPU_MAX.split()


def _check_cpu_override(label, selftest, run, problem, ok):
    row = (selftest or {}).get("control-api") or {}
    bad = []
    if not _passed_run(run):
        bad.append(f"verdict {(run or {}).get('verdict')}")
    if int(row.get("nano_cpus") or -1) != CONTROL_NANO:
        bad.append(f"NanoCpus {row.get('nano_cpus')}")
    if cpu_set(row.get("cpuset")) != cpu_set(CONTROL_CPUSET):
        bad.append(f"CpusetCpus {row.get('cpuset')}")
    if not _cpu_max_ok(row.get("cpu_max")):
        bad.append(f"cpu.max {row.get('cpu_max')}")
    if cpu_set(row.get("cpuset_effective")) != cpu_set(CONTROL_CPUSET):
        bad.append(f"cpuset.cpus.effective {row.get('cpuset_effective')}")
    text = f"overrides cpu {label}: NanoCpus {CONTROL_NANO} cpuset {CONTROL_CPUSET} cpu.max {CONTROL_CPU_MAX}"
    if bad:
        problem(text + " " + ", ".join(bad))
    else:
        ok(text)


def _jto_expected(image_value, appended):
    return f"{image_value} {appended}"


def _starts_with_caps(value, image_value):
    image_tokens = str(image_value).split()
    value_tokens = str(value).split()
    return value_tokens[:len(image_tokens)] == image_tokens and str(value).startswith(str(image_value) + " ")


def _check_jto_override(directory, label, selftest, run, problem, ok):
    appended = (selftest or {}).get("appended") or ""
    image_path = directory / ((selftest or {}).get("image_value_file") or "image-java-tool-options.txt")
    log_path = directory / ((selftest or {}).get("log_file") or "container.log")
    env_path = directory / ((selftest or {}).get("environ_file") or "environ.txt")
    bad = []
    if not _passed_run(run):
        bad.append(f"verdict {(run or {}).get('verdict')}")
    if not appended:
        bad.append("no appended option")
    try:
        image_value = image_path.read_text().strip()
        log_text = log_path.read_text()
        env_text = env_path.read_text()
    except OSError as exc:
        problem(f"overrides jto {label}: {exc}")
        return
    expected = _jto_expected(image_value, appended)
    options = None
    for line in log_text.splitlines():
        marker = "Picked up JAVA_TOOL_OPTIONS:"
        if marker in line:
            options = line.split(marker, 1)[1].strip()
            break
    if options != expected:
        bad.append(f"log {options!r}")
    elif not _starts_with_caps(options, image_value):
        bad.append("log does not start with every image cap")
    env_value = None
    for line in env_text.splitlines():
        if line.startswith("JAVA_TOOL_OPTIONS="):
            env_value = line.split("=", 1)[1]
            break
    if env_value != expected:
        bad.append(f"environ {env_value!r}")
    text = f"overrides jto {label}: image value plus {appended!r}"
    if bad:
        problem(text + " " + ", ".join(bad))
    else:
        ok(text)


def _host_state_headers(text):
    """The header lines in order, or None. Other lines may sit between them."""
    found = []
    index = 0
    for line in text.splitlines():
        if index < len(HOST_STATE_HEADERS) and line.startswith(HOST_STATE_HEADERS[index]):
            found.append(line)
            index += 1
    if index != len(HOST_STATE_HEADERS):
        return None
    return found


def _check_runner_records(attempts, evidence, problem, ok):
    """runner_cpus and host-state files on every current attempt. Print version lines."""
    versions = []
    for directory, run, _selftest in attempts:
        if _under_superseded(directory, evidence):
            continue
        if run is None or not (directory / "run.json").is_file():
            continue
        label = run.get("label") or directory.name
        if run.get("runner_cpus") != RUNNER_CPUS:
            problem(f"runner_cpus {label}: {run.get('runner_cpus')}")
        else:
            ok(f"runner_cpus {label}: {RUNNER_CPUS}")
        for when in ("before", "after"):
            path = directory / f"host-state-{when}.txt"
            if not path.is_file():
                problem(f"host-state {label}: missing host-state-{when}.txt")
                continue
            try:
                text = path.read_text()
            except OSError as exc:
                problem(f"host-state {label}: {exc}")
                continue
            headers = _host_state_headers(text)
            if headers is None:
                problem(f"host-state {label}: host-state-{when}.txt missing header lines")
                continue
            value = headers[0].split(":", 1)[1].strip()
            if value != label:
                problem(f"host-state {label}: host-state-{when}.txt label {value}")
                continue
            ok(f"host-state {label}: {when} label {value}")
            for line in text.splitlines():
                if line.startswith(("java:", "go:", "docker:")) and line not in versions:
                    versions.append(line)
    for line in versions:
        print(line)


def _check_negative_override(directory, label, role, selftest, run, problem, ok):
    failure = (run or {}).get("failure") or {}
    services = (run or {}).get("services") or {}
    verdict = (run or {}).get("verdict")
    step = failure.get("step")
    refused = verdict in ("failed", "error") and not services and step
    project_empty = (selftest or {}).get("project_empty") is True
    flags_ok = True
    if role in FLAG_REFUSALS:
        flags_ok = (selftest or {}).get("flags_removed") is True and step == "flags-check"
        blob = str(failure.get("error") or "") + "\n" + str((selftest or {}).get("refusal") or "")
        if FLAG_REFUSALS[role] not in blob:
            flags_ok = False
    text = (f"overrides {role} {label}: verdict {verdict} step {step} "
            f"project_empty {project_empty}")
    if refused and project_empty and flags_ok:
        ok(text)
    else:
        problem(text + " (wanted a refusal before the project started)")


def _span_contains(span, moment):
    return parse_utc(span["start"]) <= moment <= parse_utc(span["end"])


def _check_quiet(rows, problem, ok):
    if not rows:
        problem("quiet: no attempt")
        return
    for directory, _run, selftest in rows:
        if selftest is None:
            problem(f"quiet {directory.name}: no selftest.json")
            continue
        label = selftest.get("label") or directory.name
        summary_a = directory / (selftest.get("summary_a") or "summary-a.jsonl")
        summary_b = directory / (selftest.get("summary_b") or "summary-b.jsonl")
        groups_path = directory / (selftest.get("groups_file") or "groups.json")
        noise_name = selftest.get("noise_group") or "noise"
        try:
            rows_a = _read_jsonl(summary_a)
            rows_b = _read_jsonl(summary_b)
            groups_doc = _load_json(groups_path)
        except (OSError, ValueError) as exc:
            problem(f"quiet {label}: {exc}")
            continue
        groups = groups_doc.get("groups") if isinstance(groups_doc, dict) else None
        if not isinstance(groups, list) or not groups:
            problem(f"quiet {label}: groups missing")
            continue
        hits_a = sum(int(row.get("hits") or 0) for row in rows_a)
        noise = next((group for group in groups if group.get("name") == noise_name), None)
        outside = []
        noise_hits = 0
        if noise is None:
            outside.append("no noise span")
        else:
            for row in rows_b:
                moment = parse_utc(row["utc"])
                hits = int(row.get("hits") or 0)
                if _span_contains(noise, moment):
                    noise_hits += hits
                elif hits:
                    outside.append(row["utc"])
                for group in groups:
                    if group.get("name") == noise_name:
                        continue
                    if _span_contains(group, moment) and hits:
                        outside.append(f"{group.get('name')} {row['utc']}")
        voided = voided_groups(rows_b, groups)
        text = f"quiet {label}: summary_a hits {hits_a} noise_hits {noise_hits} voided {voided}"
        if hits_a == 0 and noise_hits > 0 and not outside and voided == [noise_name]:
            ok(text)
        else:
            detail = ""
            if hits_a:
                detail += " summary (a) has hits"
            if noise_hits <= 0:
                detail += " noise span has no hit"
            if outside:
                detail += f" outside {outside}"
            if voided != [noise_name]:
                detail += f" voided {voided}"
            problem(text + detail)


def _repetition_times(repetitions, key):
    values = []
    for row in repetitions:
        if key not in row:
            raise KeyError(key)
        if row[key] is not None:
            values.append(float(row[key]))
    return values


def _as_float(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        return float(value)
    return None


def _clock_numbers(repetitions, clock):
    """first_poll_ms readings for one clock. A bare number is the StartedAt clock."""
    numbers = []
    for row in repetitions:
        if not isinstance(row, dict):
            continue
        raw = row.get("first_poll_ms")
        if isinstance(raw, dict):
            raw = raw.get(clock)
        elif clock != "from_started_at":
            raw = None
        try:
            number = _as_float(raw)
        except (TypeError, ValueError):
            number = None
        if number is not None:
            numbers.append(number)
    return numbers


def _fmt_stat(values):
    if not values:
        return "n/a"
    return _fmt(_median(values))


def startup_floor_text(repetitions):
    """Count of ready-on-first-poll and the median first_poll_ms floor.

    median_first_poll_ms is from State.StartedAt. The start-call median is printed beside it.
    ready_on_first_poll true is an upper bound, not a pass or a fail.
    """
    rows = list(repetitions or [])
    ready = sum(1 for row in rows if isinstance(row, dict) and row.get("ready_on_first_poll") is True)
    started = _clock_numbers(rows, "from_started_at")
    called = _clock_numbers(rows, "from_start_call")
    return (f"ready_on_first_poll={ready}/{len(rows)} "
            f"median_first_poll_ms={_fmt_stat(started)} "
            f"median_first_poll_from_start_call_ms={_fmt_stat(called)}")


def print_startup_side(label, service, side, repetitions):
    """Print the min/median/max table and the first-poll floor. Return problem fragments."""
    problems = []
    repetitions = list(repetitions or [])
    for key in ("started_at_to_ready_ms", "start_call_to_ready_ms", "first_log_line_ms"):
        try:
            values = _repetition_times(repetitions, key)
        except (KeyError, TypeError, ValueError) as exc:
            problems.append(f"{service} {side} {key} {exc}")
            continue
        if not values:
            print(f"startup {label} {service} {side} {key}: n=0")
            continue
        print(f"startup {label} {service} {side} {key}: n={len(values)} "
              f"min={_fmt(_min(values))} median={_fmt(_median(values))} max={_fmt(_max(values))}")
    print(f"startup {label} {service} {side} floor: {startup_floor_text(repetitions)}")
    return problems


def _startup_dependencies(service):
    """postgres, redis, migrate, and control-api when the measured service is not control-api."""
    deps = ["postgres", "redis", "migrate"]
    if service != "control-api":
        deps.append("control-api")
    return deps


def _published_image_ids(evidence):
    path = pathlib.Path(evidence) / "images" / "images.json"
    data = _load_json(path)
    if not isinstance(data, list):
        raise ValueError("images.json must be a list")
    found = {}
    for rec in data:
        if not isinstance(rec, dict) or "service" not in rec or "side" not in rec or "image_id" not in rec:
            raise ValueError("images.json record is missing service, side or image_id")
        found[(rec["service"], rec["side"])] = rec["image_id"]
    return found


def _startup_row_problems(row, index):
    service = row.get("service")
    side = row.get("side")
    bad = []
    image_service = STARTUP_IMAGE.get(service)
    if image_service is None:
        bad.append(f"service {service}")
        return bad
    wanted = index.get((image_service, side))
    if wanted is None:
        bad.append(f"images.json has no {image_service} {side}")
    else:
        if row.get("image_id") != wanted:
            bad.append(f"image_id {row.get('image_id')!r}")
        if row.get("expected_image_id") != wanted:
            bad.append(f"expected_image_id {row.get('expected_image_id')!r}")
    verified = row.get("verified")
    needed = [service, *_startup_dependencies(service)]
    if not isinstance(verified, list):
        bad.append("verified missing")
    else:
        missing = [name for name in needed if name not in verified]
        if missing:
            bad.append("verified missing " + ",".join(missing))
    return bad


def _check_startup_images(rows, evidence, problem, ok):
    """Single-service startup.json rows match images/images.json and name their dependencies."""
    index = None
    covered = set()
    for directory, run, _selftest in rows:
        path = directory / "startup.json"
        if not path.is_file() or path.is_symlink():
            continue
        label = (run or {}).get("label") or directory.name
        try:
            body = _load_json(path)
        except (OSError, ValueError) as exc:
            problem(f"startup {label}: startup.json {exc}")
            continue
        if not isinstance(body, list):
            problem(f"startup {label}: startup.json is not a list")
            continue
        service_rows = [row for row in body if isinstance(row, dict) and row.get("mode") == "service"]
        if not service_rows:
            continue
        if index is None:
            try:
                index = _published_image_ids(evidence)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                problem(f"startup {label}: images.json {exc}")
                return
        for row in service_rows:
            service = row.get("service")
            covered.add((service, row.get("side")))
            bad = _startup_row_problems(row, index)
            text = f"startup {label} {service}: image id and verified"
            if bad:
                problem(text + " " + ", ".join(bad))
            else:
                ok(text)
    if not rows:
        return
    missing = [f"{service} {side}" for service in STARTUP_SERVICES for side in SIDES
               if (service, side) not in covered]
    if missing:
        problem("startup: no single-service startup.json rows for " + ", ".join(missing))
    else:
        ok("startup: single-service startup.json rows for every service and side")


def _check_flag_limits(attempts, evidence, problem, ok):
    """Compare helper limits with the service configuration recorded for each current attempt."""
    for directory, run, _selftest in attempts:
        if _under_superseded(directory, evidence):
            continue
        if not isinstance(run, dict) or "flags" not in run:
            continue
        label = run.get("label") or directory.name
        flags = run.get("flags")
        services = flags.get("services") if isinstance(flags, dict) else None
        if not isinstance(services, dict) or not services:
            problem(f"flags {label}: no service limits")
            continue
        bad = []
        for service, row in services.items():
            limits = row.get("limits") if isinstance(row, dict) else None
            if not isinstance(limits, dict):
                bad.append(f"{service} limits missing")
                continue
            prereg_path = directory / "prereg.json"
            try:
                config = _load_json(prereg_path) if prereg_path.is_file() else run
                overrides = config.get("overrides") or {}
                cpuset = LAB_PLAN[service]
                if service == "control-api" and (config.get("cpuset_plan") or overrides.get("cpuset_plan")) == "control-api-2cpu":
                    cpuset = CONTROL_CPUSET
                cpus = overrides.get("control_api_cpus", 1) if service == "control-api" else 1
                mib = overrides.get("gateway_mem_limit_mib", 256) if service in ("gateway-a", "gateway-b") else 256
                expected = {"memory": mib * 1024**2, "nano_cpus": cpus * 10**9, "cpuset": cpuset}
            except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
                bad.append(f"{service} configuration: {exc}")
                continue
            for key, value in expected.items():
                if limits.get(key) != value:
                    bad.append(f"{service} {key} {limits.get(key)!r}, expected {value!r}")
        text = f"flags {label}: limits"
        if bad:
            problem(text + " " + ", ".join(bad))
        else:
            ok(text)


STARTUP_FIELDS = ("started_at_to_ready_ms", "start_call_to_ready_ms", "first_log_line_ms",
                  "address_known_ms", "first_poll_ms", "docker_start_return_ms", "ready_on_first_poll", "polls")
FIRST_COMMAND_FIELDS = ("submit_to_succeeded_ms", "all_ready_to_succeeded_ms")


def _raw_startup_series(directory, service):
    first = service == "first-command"
    child = "first" if first else service
    path = directory.parent / f"{directory.name}-{child}" / "startup.json"
    data = _load_json(path)
    order = ("go", "java") if first else ("go", "java", "java", "go", "go", "java")
    if not isinstance(data, list) or len(data) != len(order):
        raise ValueError(f"{child} needs {len(order)} raw repetitions")
    grouped = {side: [] for side in SIDES}
    for ordinal, (row, side) in enumerate(zip(data, order)):
        if (not isinstance(row, dict) or row.get("side") != side or row.get("pair") != ordinal // 2
                or row.get("repetition") != ordinal or row.get("mode") != ("first-command" if first else "service")
                or (not first and row.get("service") != service)):
            raise ValueError(f"{child} wrong raw repetition {ordinal} for {side}")
        fields = FIRST_COMMAND_FIELDS if first else STARTUP_FIELDS
        required_times = FIRST_COMMAND_FIELDS if first else ("started_at_to_ready_ms", "start_call_to_ready_ms")
        if any(type(row[key]) not in (int, float) or not math.isfinite(row[key]) for key in required_times):
            raise ValueError(f"{child} invalid raw time at repetition {ordinal}")
        grouped[side].append({key: row[key] for key in fields})
    return grouped


def _check_startup(rows, evidence, problem, ok):
    _check_startup_images(rows, evidence, problem, ok)
    aggregates = [(directory, selftest) for directory, _run, selftest in rows
                  if selftest and selftest.get("services") and selftest.get("first_command")]
    if not aggregates:
        problem("startup: no aggregate selftest.json")
        return
    for directory, selftest in aggregates:
        label = directory.name
        if selftest.get("gateway_b") != GATEWAY_B_NOTE:
            problem(f"startup {label}: gateway-b note is {selftest.get('gateway_b')!r}")
        else:
            ok(f"startup {label}: {GATEWAY_B_NOTE}")
        bad = []
        for service in (*STARTUP_SERVICES, "first-command"):
            try:
                grouped = _raw_startup_series(directory, service)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                bad.append(f"{service} raw rows: {exc}")
                continue
            for side, repetitions in grouped.items():
                if service == "first-command":
                    row = repetitions[0]
                    if selftest["first_command"].get(side) != row:
                        bad.append(f"first-command {side} summary differs from raw")
                    print(f"startup {label} first-command {side}: "
                          f"submit_to_succeeded_ms={_fmt(row['submit_to_succeeded_ms'])} "
                          f"all_ready_to_succeeded_ms={_fmt(row['all_ready_to_succeeded_ms'])}")
                else:
                    summary = (selftest["services"].get(service) or {}).get(side) or {}
                    if summary.get("repetitions") != repetitions:
                        bad.append(f"{service} {side} summary differs from raw")
                    bad.extend(print_startup_side(label, service, side, repetitions))
        if bad:
            problem(f"startup {label}: {', '.join(bad)}")
        else:
            ok(f"startup {label}: 3 repetitions per service and side, first-command per side")


def _min(values):
    return min(values)


def _max(values):
    return max(values)


def _check_hostyield(rows, problem, ok):
    if not rows:
        problem("hostyield: no attempt")
        return
    for directory, _run, selftest in rows:
        label = (selftest or {}).get("label") or directory.name
        name = (selftest or {}).get("summary") or "summary.jsonl"
        path = directory / name
        if not path.is_file():
            problem(f"hostyield {label}: missing {name}")
            continue
        try:
            lines = _read_jsonl(path)
        except (OSError, ValueError) as exc:
            problem(f"hostyield {label}: {exc}")
            continue
        if not lines:
            problem(f"hostyield {label}: summary is empty")
            continue
        bad = []
        for index, row in enumerate(lines):
            if set(row) != set(HOSTYIELD_KEYS):
                bad.append(f"line {index} keys {sorted(row)}")
                continue
            digest = row.get("private_log_sha256")
            if not isinstance(digest, str) or len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
                bad.append(f"line {index} private_log_sha256")
            for key in ("other_build_lock_free", "gpu_lock_free", "other_worker_idle"):
                if type(row.get(key)) is not bool:
                    bad.append(f"line {index} {key}")
            if type(row.get("other_containers")) is not int:
                bad.append(f"line {index} other_containers")
            if not isinstance(row.get("utc"), str) or not row.get("utc"):
                bad.append(f"line {index} utc")
        text = f"hostyield {label}: {len(lines)} summary line(s) keys {', '.join(HOSTYIELD_KEYS)}"
        if bad:
            problem(text + " " + ", ".join(bad))
        else:
            ok(text)


def _sampler_root(directory):
    directory = pathlib.Path(directory)
    nested = directory / "samplers"
    if (nested / "cgroup.csv.gz").is_file() or (nested / "cgroup.csv.gz.procs.json").is_file():
        return nested
    return directory


def _go_cmdline(words):
    return bool(words) and words[0] == "/usr/local/bin/fleetrelay"


def _java_cmdline(words):
    if not words or os.path.basename(str(words[0])) != "java":
        return False
    return "-jar" in words and "/app/app.jar" in words


def _docker_init_cmdline(words):
    return any(os.path.basename(str(word)) == "docker-init" for word in (words or []))


def _service_expects_java(service, side, device_side):
    if service in ("device-1", "device-2", "device-3", "device-4"):
        return device_side == "java"
    return side == "java"


def _counter(value):
    if value is None or value == "":
        raise ValueError("empty")
    return int(value)


def _cpu_row(row):
    name = str(row.get("id") or "")
    return row.get("kind") == "cpu" and len(name) > 3 and name.startswith("cpu") and name[3:].isdigit()


def format_overhead_table(label, overhead):
    """CPU seconds and the share of one CPU (cpu seconds / wall seconds) for each sampler."""
    lines = [f"samplers {label} overhead", f"{'kind':<8} {'cpu_seconds':>12} {'share':>12}"]
    for kind in SAMPLER_KINDS:
        item = (overhead or {}).get(kind) or {}
        cpu = item.get("cpu_seconds")
        share = item.get("share")
        cpu_text = f"{cpu:.6f}" if isinstance(cpu, (int, float)) else "-"
        share_text = f"{share:.6f}" if isinstance(share, (int, float)) else "-"
        lines.append(f"{kind:<8} {cpu_text:>12} {share_text:>12}")
    return "\n".join(lines)


def evaluate_sampler_attempt(directory, *, side, device_side="go", cgroup_dirs=None):
    """Recompute the sampler pass rules from the published sampler files.

    Returns (problems, summary). `cgroup_dirs` is the directory derived from each
    container's State.Pid; it must equal the directory the cgroup sampler recorded.
    """
    problems = []
    summary = {"overhead": {}, "cgroup_rows": {}, "pg_samples": 0, "host_cpus": None}
    if side not in ("go", "java"):
        problems.append(f"side {side!r}")
        return problems, summary
    if device_side not in ("go", "java"):
        problems.append(f"device_side {device_side!r}")
        return problems, summary
    root = _sampler_root(directory)
    for kind in SAMPLER_KINDS:
        path = root / f"{kind}.csv.gz.overhead.json"
        if not path.is_file():
            problems.append(f"missing {kind} overhead")
            continue
        try:
            body = _load_json(path)
            cpu = float(body["cpu_seconds"])
            wall = float(body["wall_seconds"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            problems.append(f"{kind} overhead {exc}")
            continue
        share = None
        if wall <= 0:
            problems.append(f"{kind} wall_seconds {wall}")
        else:
            share = cpu / wall
        summary["overhead"][kind] = {"cpu_seconds": cpu, "wall_seconds": wall, "share": share}
    cgroup_path = root / "cgroup.csv.gz"
    rows = []
    if not cgroup_path.is_file():
        problems.append("missing cgroup.csv.gz")
    else:
        try:
            rows = _read_csv_gz(cgroup_path)
        except (OSError, ValueError, gzip.BadGzipFile) as exc:
            problems.append(f"cgroup csv {exc}")
    by_service = {}
    for row in rows:
        by_service.setdefault(row.get("service") or "", []).append(row)
    for service in SAMPLER_SERVICES:
        group = by_service.get(service) or []
        summary["cgroup_rows"][service] = len(group)
        if len(group) < SAMPLER_MIN_ROWS:
            problems.append(f"{service} rows {len(group)}")
            continue
        previous = None
        for row in group:
            try:
                usage = _counter(row.get("usage_usec"))
                memory = _counter(row.get("memory_current"))
                rss = _counter(row.get("rss_kib"))
            except (TypeError, ValueError):
                problems.append(f"{service} blank counter")
                break
            if previous is not None and usage < previous:
                problems.append(f"{service} usage_usec decreased")
                break
            previous = usage
            if memory <= 0:
                problems.append(f"{service} memory_current {memory}")
                break
            if rss <= 0:
                problems.append(f"{service} rss_kib {rss}")
                break
    if not isinstance(cgroup_dirs, dict) or not cgroup_dirs:
        problems.append("cgroup directories not recorded")
        recorded_dirs = {}
    else:
        recorded_dirs = cgroup_dirs
        for service in SAMPLER_SERVICES:
            if not recorded_dirs.get(service):
                problems.append(f"{service} cgroup directory not recorded")
    procs_path = root / "cgroup.csv.gz.procs.json"
    processes = []
    if not procs_path.is_file():
        problems.append("missing procs.json")
    else:
        try:
            processes = (_load_json(procs_path).get("processes") or [])
        except (OSError, ValueError) as exc:
            problems.append(f"procs {exc}")
    by_proc = {}
    for item in processes:
        if isinstance(item, dict) and item.get("service"):
            by_proc[item["service"]] = item
    for service in SAMPLER_SERVICES:
        item = by_proc.get(service)
        if not item:
            problems.append(f"{service} missing from procs")
            continue
        directory_text = str(item.get("cgroup_dir") or "")
        if not directory_text:
            problems.append(f"{service} cgroup directory missing")
        elif recorded_dirs.get(service) and str(recorded_dirs[service]) != directory_text:
            problems.append(f"{service} cgroup directory differs")
        cmdline = item.get("cmdline") or []
        if not isinstance(cmdline, list):
            cmdline = []
        try:
            if _counter(item.get("rss_kib")) <= 0:
                problems.append(f"{service} rss_kib is not positive")
        except (TypeError, ValueError):
            problems.append(f"{service} rss_kib is not positive")
        if service in ("postgres", "redis"):
            try:
                if int(item.get("pid")) != int(item.get("state_pid")):
                    problems.append(f"{service} pid is not State.Pid")
            except (TypeError, ValueError):
                problems.append(f"{service} pid is not State.Pid")
            continue
        try:
            if int(item.get("ppid")) != int(item.get("state_pid")):
                problems.append(f"{service} pid is not a child of State.Pid")
        except (TypeError, ValueError):
            problems.append(f"{service} pid is not a child of State.Pid")
        if not _docker_init_cmdline(item.get("state_cmdline") or []):
            problems.append(f"{service} parent is not docker-init")
        if _service_expects_java(service, side, device_side):
            if not _java_cmdline(cmdline):
                problems.append(f"{service} cmdline is not java -jar /app/app.jar")
        elif not _go_cmdline(cmdline):
            problems.append(f"{service} cmdline is not /usr/local/bin/fleetrelay")
    pg_path = root / "pgconn.csv.gz"
    pg_rows = []
    if not pg_path.is_file():
        problems.append("missing pgconn.csv.gz")
    else:
        try:
            pg_rows = _read_csv_gz(pg_path)
        except (OSError, ValueError, gzip.BadGzipFile) as exc:
            problems.append(f"pgconn csv {exc}")
    spec_path = root / "sampler-containers.json"
    addresses = {}
    if not spec_path.is_file():
        problems.append("missing sampler-containers.json")
    else:
        try:
            addresses = (_load_json(spec_path).get("addresses") or {})
        except (OSError, ValueError) as exc:
            problems.append(f"sampler spec {exc}")
    wanted = {name: set() for name in SAMPLER_PG_SERVICES}
    for addr, name in addresses.items():
        if name in wanted:
            wanted[name].add(str(addr))
    for name in SAMPLER_PG_SERVICES:
        if not wanted[name]:
            problems.append(f"pg address for {name} missing")
            continue
        matched = [row for row in pg_rows if str(row.get("client_addr") or "") in wanted[name]]
        if not matched:
            problems.append(f"pg has no row for {name}")
        elif any(row.get("service") != name for row in matched):
            problems.append(f"pg {name} address mapped to unknown")
    by_tick = {}
    for row in pg_rows:
        by_tick.setdefault(row.get("mono_ns"), []).append(row)
    summary["pg_samples"] = len(by_tick)
    if len(by_tick) < SAMPLER_MIN_PG:
        problems.append(f"pg samples {len(by_tick)}")
    for tick, group in by_tick.items():
        total = 0
        try:
            for row in group:
                total += int(row.get("connections") or 0)
        except (TypeError, ValueError):
            problems.append(f"pg connections at {tick}")
            continue
        if total <= 0:
            problems.append(f"pg connections at {tick} are 0")
    host_path = root / "host.csv.gz"
    host_rows = []
    if not host_path.is_file():
        problems.append("missing host.csv.gz")
    else:
        try:
            host_rows = _read_csv_gz(host_path)
        except (OSError, ValueError, gzip.BadGzipFile) as exc:
            problems.append(f"host csv {exc}")
    host_ticks = {}
    for row in host_rows:
        host_ticks.setdefault(row.get("mono_ns"), []).append(row)
    counts = []
    if not host_ticks:
        problems.append("host csv empty")
    for tick, group in host_ticks.items():
        cpus = [row for row in group if _cpu_row(row)]
        counts.append(len(cpus))
        if len(cpus) != SAMPLER_HOST_CPUS:
            problems.append(f"host tick cpus {len(cpus)}")
        loads = [row for row in group if row.get("kind") == "load" or row.get("id") == "loadavg"]
        if not loads:
            problems.append("host loadavg missing")
            continue
        for field in SAMPLER_LOAD_FIELDS:
            if str(loads[0].get(field) or "") == "":
                problems.append(f"host {field} missing")
    summary["host_cpus"] = counts[0] if counts else 0
    return problems, summary


def _check_samplers(rows, problem, ok):
    if not rows:
        problem("samplers: no attempt")
        return
    for directory, _run, selftest in rows:
        label = (selftest or {}).get("label") or directory.name
        side = (selftest or {}).get("side")
        device_side = (selftest or {}).get("device_side") or "go"
        found, summary = evaluate_sampler_attempt(
            directory, side=side, device_side=device_side,
            cgroup_dirs=(selftest or {}).get("cgroup_dirs"),
        )
        print(format_overhead_table(label, summary.get("overhead")))
        overhead = summary.get("overhead") or {}
        bits = []
        for kind in SAMPLER_KINDS:
            item = overhead.get(kind) or {}
            share = item.get("share")
            share_text = f"{share:.6f}" if isinstance(share, (int, float)) else "-"
            bits.append(f"{kind} cpu_seconds {item.get('cpu_seconds')} share {share_text}")
        text = (f"samplers {label}: rows {summary.get('cgroup_rows')} "
                f"pg_samples {summary.get('pg_samples')} host_cpus {summary.get('host_cpus')} "
                + " ".join(bits))
        if found:
            problem(text + " " + "; ".join(found))
        else:
            ok(text)


def _check_fingerprint(evidence, attempts, repo_root, problem, ok):
    if repo_root is None or not (pathlib.Path(repo_root) / ".git").exists():
        ok("fingerprint skipped (not inside a repository)")
        return
    try:
        current = fingerprint(repo_root)
    except OSError as exc:
        problem(f"fingerprint: {exc}")
        return
    seen = 0
    mismatched = 0
    for directory, run, _selftest in attempts:
        if run is None or "fingerprint" not in run and not (directory / "run.json").is_file():
            continue
        if not (directory / "run.json").is_file():
            continue
        if _under_superseded(directory, evidence):
            continue
        seen += 1
        recorded = run.get("fingerprint") if run else None
        if recorded != current:
            mismatched += 1
            problem(f"fingerprint {_rel(directory, evidence)}: {recorded} != {current}")
    if mismatched == 0:
        ok(f"fingerprint {current} attempts {seen}")


def main(argv=None):
    evidence = pathlib.Path(__file__).resolve().parent
    code, _problems = check_evidence(evidence)
    return code


if __name__ == "__main__":
    sys.exit(main())
