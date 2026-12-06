"""evidence_check on a synthetic evidence tree, plus the self-test dry-run."""
import gzip
import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

import scriptload

HERE = pathlib.Path(__file__).resolve().parent
PERF = HERE.parent
evidence_check = scriptload.load("evidence_check", str(PERF / "evidence_check.py"))
quiet = scriptload.load("quiet_groups", str(PERF / "quiet.py"))
selftest = scriptload.load("perf_selftest", str(PERF / "selftest"))

LABEL = "p4-1-sample"
CONTAINER = "frj-p4-1-sample-cpu"
IMAGE = "-XX:MaxRAMPercentage=50 -Xss512k"
APPENDED = "-Dfrj.selftest=appended"
DAY = "2026-01-01-phase4-instruments"


def write_text(path, text):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)


def write_json(path, payload):
    write_text(path, json.dumps(payload, indent=2) + "\n")


def write_gzip_table(path, header, rows):
    lines = [",".join(header)]
    for row in rows:
        lines.append(",".join(str(row.get(name, "")) for name in header))
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(("\n".join(lines) + "\n").encode(), compresslevel=1))
    path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)


def write_gzip_csv(path, rows):
    header = ["mono_ns", "utc", "container", "service", "usage_usec", "memory_current"]
    lines = [",".join(header)]
    for row in rows:
        lines.append(",".join(str(row.get(name, "")) for name in header))
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(gzip.compress(("\n".join(lines) + "\n").encode()))
    path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)


def utc_at(second):
    if second < 60:
        return f"2026-01-01T00:00:{second:02d}.000000Z"
    return f"2026-01-01T00:01:{second - 60:02d}.000000Z"


def host_state_text(label):
    return (
        f"label: {label}\n"
        "utc: 2026-01-01T00:00:00Z\n"
        "git_sha: abc\n"
        "machine: sample\n"
        "java: openjdk 25.0.5\n"
        "go: go version go1.22\n"
        "docker: 27.0.0\n"
    )


def write_host_state(directory, label):
    text = host_state_text(label)
    write_text(directory / "host-state-before.txt", text)
    write_text(directory / "host-state-after.txt", text)


def run_record(finger, **extra):
    payload = {
        "runner": "perf",
        "label": LABEL,
        "verdict": "passed",
        "exit_code": 0,
        "fingerprint": finger,
        "failure": None,
        "steps": [],
        "runner_cpus": [28, 29, 30, 31],
    }
    payload.update(extra)
    return payload


def repetition(value, ready=False):
    value = float(value)
    return {
        "started_at_to_ready_ms": value,
        "start_call_to_ready_ms": value + 1,
        "first_log_line_ms": value + 2,
        "address_known_ms": {"from_started_at": value - 2, "from_start_call": value - 1},
        "first_poll_ms": {"from_started_at": value, "from_start_call": value + 1},
        "docker_start_return_ms": value + 3,
        "ready_on_first_poll": ready,
        "polls": 1 if ready else 2,
    }


def quiet_row(second, hits):
    return {
        "utc": utc_at(second),
        "lock_held": False,
        "foreign_frj_containers": hits,
        "testcontainers": 0,
        "foreign_builds": 0,
        "foreign_ledger_lines": 0,
        "hits": hits,
    }


def sampler_bundle(side="java", device_side="go", cmdline_for=None):
    """Published sampler files for one side. cmdline_for replaces one service's command."""
    services = evidence_check.SAMPLER_SERVICES
    dirs = {service: f"/x/cgroup/{service}" for service in services}
    cgroup_header = [
        "mono_ns", "utc", "container", "service", "usage_usec", "user_usec", "system_usec",
        "nr_throttled", "throttled_usec", "memory_current", "anon", "file", "memory_peak",
        "rss_kib", "rss_pid",
    ]
    cgroup_rows = []
    for tick in range(evidence_check.SAMPLER_MIN_ROWS):
        for index, service in enumerate(services):
            cgroup_rows.append({
                "mono_ns": tick * 1_000_000_000,
                "utc": utc_at(tick),
                "container": f"box-{service}",
                "service": service,
                "usage_usec": tick * 1000 + index,
                "user_usec": tick * 100,
                "system_usec": 0,
                "nr_throttled": 0,
                "throttled_usec": 0,
                "memory_current": 1000 + index,
                "anon": 800,
                "file": 200,
                "memory_peak": 2000,
                "rss_kib": 10 + index,
                "rss_pid": 3000 + index,
            })
    processes = []
    for index, service in enumerate(services):
        state_pid = 4000 + index
        if service in ("postgres", "redis"):
            cmdline = ["postgres"] if service == "postgres" else ["redis-server"]
            pid = state_pid
            ppid = 1
            state_cmdline = list(cmdline)
        else:
            pid = 5000 + index
            ppid = state_pid
            state_cmdline = ["docker-init", "--"]
            java = evidence_check._service_expects_java(service, side, device_side)
            if java:
                cmdline = ["java", "--enable-native-access=ALL-UNNAMED", "-jar", "/app/app.jar"]
            else:
                cmdline = ["/usr/local/bin/fleetrelay", service]
        if cmdline_for and service in cmdline_for:
            cmdline = list(cmdline_for[service])
        processes.append({
            "container": f"box-{service}",
            "service": service,
            "state_pid": state_pid,
            "pid": pid,
            "ppid": ppid,
            "cmdline": cmdline,
            "cgroup_dir": dirs[service],
            "state_cmdline": state_cmdline,
            "rss_kib": 10 + index,
        })
    pg_header = ["mono_ns", "utc", "service", "client_addr", "connections"]
    pg_rows = []
    for tick in range(evidence_check.SAMPLER_MIN_PG):
        pg_rows.append({
            "mono_ns": tick * 5_000_000_000, "utc": utc_at(tick * 5),
            "service": "control-api", "client_addr": "10.0.0.2", "connections": 2,
        })
        pg_rows.append({
            "mono_ns": tick * 5_000_000_000, "utc": utc_at(tick * 5),
            "service": "dispatcher", "client_addr": "10.0.0.3", "connections": 1,
        })
    host_header = [
        "mono_ns", "utc", "kind", "id", "user", "nice", "system", "idle", "iowait", "irq",
        "softirq", "steal", "load1", "load5", "load15", "running", "total",
    ]
    host_rows = []
    for tick in range(2):
        for cpu in range(evidence_check.SAMPLER_HOST_CPUS):
            host_rows.append({
                "mono_ns": tick * 1_000_000_000, "utc": utc_at(tick), "kind": "cpu", "id": f"cpu{cpu}",
                "user": 1, "nice": 0, "system": 1, "idle": 10, "iowait": 0, "irq": 0,
                "softirq": 0, "steal": 0, "load1": "", "load5": "", "load15": "",
                "running": "", "total": "",
            })
        host_rows.append({
            "mono_ns": tick * 1_000_000_000, "utc": utc_at(tick), "kind": "load", "id": "loadavg",
            "user": "", "nice": "", "system": "", "idle": "", "iowait": "", "irq": "",
            "softirq": "", "steal": "", "load1": "0.10", "load5": "0.20", "load15": "0.30",
            "running": "1", "total": "40",
        })
    overhead = {
        kind: {"cpu_seconds": 0.02, "wall_seconds": 20.0, "rows": 10, "kind": kind}
        for kind in evidence_check.SAMPLER_KINDS
    }
    # kind is not part of the overhead file; drop it.
    for body in overhead.values():
        body.pop("kind", None)
    files = {}
    root = "samplers"

    def remember(name, content):
        files[f"{root}/{name}"] = content

    # gzip files are filled by the caller via paths; return structured pieces too.
    return {
        "dirs": dirs,
        "files": files,
        "cgroup_header": cgroup_header,
        "cgroup_rows": cgroup_rows,
        "pg_header": pg_header,
        "pg_rows": pg_rows,
        "host_header": host_header,
        "host_rows": host_rows,
        "processes": processes,
        "overhead": overhead,
        "addresses": {"10.0.0.2": "control-api", "10.0.0.3": "dispatcher"},
    }


def write_sampler_attempt(evidence, name, finger, side="java", device_side="go", cmdline_for=None):
    bundle = sampler_bundle(side, device_side, cmdline_for)
    directory = add_case(evidence, "samplers", name, finger, {
        "side": side,
        "device_side": device_side,
        "cgroup_dirs": bundle["dirs"],
    })
    base = directory / "samplers"
    write_gzip_table(base / "cgroup.csv.gz", bundle["cgroup_header"], bundle["cgroup_rows"])
    write_gzip_table(base / "pgconn.csv.gz", bundle["pg_header"], bundle["pg_rows"])
    write_gzip_table(base / "host.csv.gz", bundle["host_header"], bundle["host_rows"])
    write_json(base / "cgroup.csv.gz.procs.json", {"processes": bundle["processes"]})
    write_json(base / "sampler-containers.json", {
        "containers": [],
        "addresses": bundle["addresses"],
    })
    for kind, body in bundle["overhead"].items():
        write_json(base / f"{kind}.csv.gz.overhead.json", body)
    return directory


def git_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    write_text(path / "keep.txt", "sample\n")
    lines = ["services:"]
    for service, cpuset in evidence_check.LAB_PLAN.items():
        lines.append(f"  {service}:")
        lines.append(f'    cpuset: "{cpuset}"')
    write_text(path / "java" / "perf" / "compose.perf.yml", "\n".join(lines) + "\n")
    return path


def add_case(evidence, case, name, finger, selftest_body, run_extra=None, files=None):
    directory = evidence / case / name
    write_json(directory / "run.json", run_record(finger, label=name, **(run_extra or {})))
    body = {"case": case, "label": name}
    body.update(selftest_body)
    write_json(directory / "selftest.json", body)
    write_host_state(directory, name)
    for rel, content in (files or {}).items():
        target = directory / rel
        if isinstance(content, bytes):
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            target.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        else:
            write_text(target, content)
    return directory


def build_tree(root):
    repo = git_repo(root / "repo")
    finger = evidence_check.fingerprint(repo)
    evidence = repo / "docs" / "evidence" / DAY
    write_text(evidence / "readme.txt", "sample evidence\n")
    cpu_dir = evidence / "accuracy-cpu" / LABEL
    cpu_dir.mkdir(parents=True)
    write_gzip_csv(cpu_dir / "cgroup.csv.gz", [
        {"mono_ns": 0, "utc": utc_at(0), "container": CONTAINER, "service": "cpu",
         "usage_usec": 0, "memory_current": 0},
        {"mono_ns": 30_000_000_000, "utc": utc_at(30), "container": CONTAINER, "service": "cpu",
         "usage_usec": 15_000_000, "memory_current": 0},
    ])
    write_json(cpu_dir / "run.json", run_record(finger, label=LABEL))
    write_host_state(cpu_dir, LABEL)
    write_json(cpu_dir / "selftest.json", {
        "case": "accuracy-cpu", "label": LABEL, "container": CONTAINER,
        "csv": "cgroup.csv.gz", "cpu_cores": 0.5,
    })
    mem_dir = evidence / "accuracy-mem" / LABEL
    base = 1000
    after = base + evidence_check.MEM_DELTA
    write_gzip_csv(mem_dir / "memory.csv.gz", [
        {"mono_ns": 1_000_000_000, "utc": utc_at(1), "container": "frj-p4-1-sample-mem",
         "service": "mem", "usage_usec": 0, "memory_current": base},
        {"mono_ns": 2_000_000_000, "utc": utc_at(2), "container": "frj-p4-1-sample-mem",
         "service": "mem", "usage_usec": 0, "memory_current": base},
        {"mono_ns": 5_000_000_000, "utc": utc_at(5), "container": "frj-p4-1-sample-mem",
         "service": "mem", "usage_usec": 0, "memory_current": after},
        {"mono_ns": 6_000_000_000, "utc": utc_at(6), "container": "frj-p4-1-sample-mem",
         "service": "mem", "usage_usec": 0, "memory_current": after},
    ])
    write_json(mem_dir / "run.json", run_record(finger, label=LABEL))
    write_host_state(mem_dir, LABEL)
    write_json(mem_dir / "selftest.json", {
        "case": "accuracy-mem", "label": LABEL, "csv": "memory.csv.gz",
        "before_mono_ns_max": 3_000_000_000, "after_mono_ns_min": 4_000_000_000,
        "mean_before": base, "mean_after": after,
    })
    containers = [
        {"service": service, "inspect_cpuset": cpuset, "cgroup_cpuset": cpuset}
        for service, cpuset in evidence_check.LAB_PLAN.items()
    ]
    add_case(evidence, "cpuset", LABEL, finger, {"containers": containers, "expected_refusal": False})
    add_case(
        evidence, "cpuset", LABEL + "-refusal", finger,
        {"expected_refusal": True, "refusal": "cpuset-check: control-api stack cpuset differs from the lab plan"},
        {"verdict": "failed", "exit_code": 1, "services": {},
         "failure": {"step": "cpuset-check", "error": "cpuset-check: control-api"},
         "steps": [{"step": "cpuset-check"}]},
    )
    services = {}
    for service in evidence_check.STARTUP_SERVICES:
        services[service] = {
            side: {"repetitions": [repetition(10, ready=True), repetition(20), repetition(30)]}
            for side in evidence_check.SIDES
        }
    add_case(evidence, "startup", LABEL, finger, {
        "gateway_b": evidence_check.GATEWAY_B_NOTE,
        "services": services,
        "first_command": {
            "go": {"submit_to_succeeded_ms": 100, "all_ready_to_succeeded_ms": 80},
            "java": {"submit_to_succeeded_ms": 110, "all_ready_to_succeeded_ms": 90},
        },
    })
    startup_images, startup_rows = service_startup_rows()
    write_json(evidence / "images" / "images.json", startup_images)
    for child in (*evidence_check.STARTUP_SERVICES, "first"):
        label = LABEL + "-" + child
        directory = add_case(evidence, "startup", label, finger, {})
        write_json(directory / "startup.json", [row for row in startup_rows if row.get("service", "first") == child])
    empty = {"containers": [], "networks": [], "volumes": []}
    add_case(
        evidence, "interrupt", LABEL + "-child", finger,
        {"role": "interrupt-child"},
        {"role": "interrupt-child", "verdict": "interrupted", "exit_code": 2,
         "residual_lists": {"project": empty, "name": dict(empty)}},
    )
    add_case(evidence, "overrides", LABEL + "-mem", finger, {
        "role": "mem",
        "gateways": {
            "gateway-a": {"memory": evidence_check.GATEWAY_MEMORY, "memory_max": evidence_check.GATEWAY_MEMORY},
            "gateway-b": {"memory": evidence_check.GATEWAY_MEMORY, "memory_max": str(evidence_check.GATEWAY_MEMORY)},
        },
    })
    add_case(evidence, "overrides", LABEL + "-cpu", finger, {
        "role": "cpu",
        "control-api": {
            "nano_cpus": evidence_check.CONTROL_NANO,
            "cpuset": evidence_check.CONTROL_CPUSET,
            "cpu_max": evidence_check.CONTROL_CPU_MAX,
            "cpuset_effective": evidence_check.CONTROL_CPUSET,
        },
    })
    expected = f"{IMAGE} {APPENDED}"
    add_case(evidence, "overrides", LABEL + "-jto", finger, {
        "role": "jto", "appended": APPENDED,
    }, files={
        "image-java-tool-options.txt": IMAGE + "\n",
        "container.log": f"Picked up JAVA_TOOL_OPTIONS: {expected}\n",
        "environ.txt": f"PATH=/usr/bin\nJAVA_TOOL_OPTIONS={expected}\n",
    })
    for role, verdict, step, error in (
        ("neg-mismatch", "failed", "override-check", "refused"),
        ("neg-jto", "failed", "override-check", "refused"),
        ("neg-second", "failed", "override-check", "refused"),
        ("neg-hand", "error", "override-check", "refused"),
        ("neg-xmx", "error", "flags-check", "flag MaxHeapSize final value differs"),
        ("neg-oom", "error", "flags-check", "flag ExitOnOutOfMemoryError final value differs"),
        ("neg-direct", "error", "flags-check", "flag MaxDirectMemorySize final value differs"),
        ("neg-nocs", "error", "flags-check", "flag MaxHeapSize final value differs"),
    ):
        body = {"role": role, "expected_refusal": True, "project_empty": True, "refusal": error}
        if role in ("neg-xmx", "neg-oom", "neg-direct", "neg-nocs"):
            body["flags_removed"] = True
        add_case(
            evidence, "overrides", f"{LABEL}-{role}", finger, body,
            {"verdict": verdict, "exit_code": 1 if verdict == "failed" else 2,
             "services": {}, "failure": {"step": step, "error": error}},
        )
    groups = {
        "groups": [
            {"name": "m1", "start": utc_at(0), "end": utc_at(12)},
            {"name": "noise", "start": utc_at(20), "end": utc_at(40)},
            {"name": "m2", "start": utc_at(50), "end": utc_at(62)},
        ],
        "noise_group": "noise",
    }
    rows_b = []
    for second in range(0, 65, 5):
        hits = 1 if 20 <= second <= 35 else 0
        rows_b.append(json.dumps(quiet_row(second, hits)))
    add_case(evidence, "quiet", LABEL, finger, {
        "summary_a": "summary-a.jsonl",
        "summary_b": "summary-b.jsonl",
        "groups_file": "groups.json",
        "noise_group": "noise",
    }, files={
        "summary-a.jsonl": "".join(json.dumps(quiet_row(second, 0)) + "\n" for second in (0, 5, 10)),
        "summary-b.jsonl": "\n".join(rows_b) + "\n",
        "groups.json": json.dumps(groups, indent=2) + "\n",
    })
    summary = {
        "utc": utc_at(0),
        "other_build_lock_free": True,
        "gpu_lock_free": True,
        "other_worker_idle": False,
        "other_containers": 0,
        "private_log_sha256": "ab" * 32,
    }
    add_case(evidence, "hostyield", LABEL, finger, {"summary": "summary.jsonl"}, files={
        "summary.jsonl": json.dumps(summary) + "\n",
    })
    write_sampler_attempt(evidence, LABEL + "-java", finger, side="java", device_side="go")
    write_json(evidence / "superseded" / "old" / "run.json", run_record("0" * 64, label="old"))
    return repo, evidence, finger


def run_check(evidence, repo):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code, problems = evidence_check.check_evidence(evidence, repo)
    return code, problems, buffer.getvalue()



def service_startup_rows():
    """images.json records and one verified single-service row per startup service and side."""
    images = []
    for service in ("control-api", "dispatcher", "stream-gateway"):
        for side in ("go", "java"):
            images.append({
                "service": service,
                "side": side,
                "tag": f"{service}-{side}",
                "image_id": f"sha256:{service}-{side}",
            })
    image_of = {"control-api": "control-api", "gateway-a": "stream-gateway", "dispatcher": "dispatcher"}
    rows = []
    for service in evidence_check.STARTUP_SERVICES:
        for ordinal, side in enumerate(("go", "java", "java", "go", "go", "java")):
            pair = ordinal // 2
            deps = ["migrate", "postgres", "redis"] + ([] if service == "control-api" else ["control-api"])
            image_id = f"sha256:{image_of[service]}-{side}"
            rows.append({
                "mode": "service", "service": service, "side": side, "repetition": ordinal, "pair": pair,
                "image_id": image_id, "expected_image_id": image_id,
                "verified": sorted([service, *deps]), **repetition(10 * (1 + pair), ready=pair == 0),
            })
    for ordinal, side in enumerate(("go", "java")):
        rows.append({"mode": "first-command", "pair": 0, "repetition": ordinal, "side": side,
                     "submit_to_succeeded_ms": 100 + 10 * ordinal, "all_ready_to_succeeded_ms": 80 + 10 * ordinal})
    return images, rows

class EvidenceCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo, self.evidence, self.finger = build_tree(pathlib.Path(self.tmp.name))

    def test_startup_floor_is_printed_beside_the_table(self):
        # Fails when the first-poll floor is dropped from the startup table.
        code, problems, text = run_check(self.evidence, self.repo)
        self.assertEqual(problems, [], text)
        self.assertEqual(code, 0)
        self.assertEqual(text.count("ready_on_first_poll=1/3"), 3 * len(evidence_check.SIDES))
        self.assertIn(
            "startup p4-1-sample control-api go floor: "
            "ready_on_first_poll=1/3 median_first_poll_ms=20.000 "
            "median_first_poll_from_start_call_ms=21.000",
            text,
        )
        self.assertIn(
            "startup p4-1-sample control-api go started_at_to_ready_ms: "
            "n=3 min=10.000 median=20.000 max=30.000",
            text,
        )

    def test_passing_tree(self):
        # Fails when a complete synthetic tree is rejected or a superseded fingerprint is required.
        code, problems, text = run_check(self.evidence, self.repo)
        self.assertEqual(problems, [], text)
        self.assertEqual(code, 0)
        self.assertIn("pass 0", text)
        self.assertIn("java: openjdk 25.0.5", text)
        self.assertIn("go: go version go1.22", text)
        self.assertIn("docker: 27.0.0", text)
        self.assertIn(self.finger, text)
        self.assertIn("samplers", text)
        self.assertIn("share", text)

    def test_missing_host_state_file_fails(self):
        # Fails when a current attempt is accepted without host-state-before.txt or host-state-after.txt.
        before = self.evidence / "accuracy-cpu" / LABEL / "host-state-before.txt"
        before.unlink()
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("missing host-state-before.txt" in item for item in problems))
        write_host_state(before.parent, LABEL)
        after = before.parent / "host-state-after.txt"
        after.unlink()
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("missing host-state-after.txt" in item for item in problems))

    def test_host_state_label_mismatch_fails(self):
        # Fails when a host-state file's label: line is not the attempt label.
        path = self.evidence / "accuracy-mem" / LABEL / "host-state-before.txt"
        write_text(path, host_state_text(LABEL).replace(f"label: {LABEL}", "label: other", 1))
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("label other" in item for item in problems))

    def test_runner_cpus_must_be_the_reserved_cores(self):
        # Fails when a current attempt is accepted with runner_cpus other than 28-31.
        path = self.evidence / "accuracy-cpu" / LABEL / "run.json"
        record = json.loads(path.read_text())
        record["runner_cpus"] = [0]
        write_json(path, record)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("runner_cpus" in item and "[0]" in item for item in problems))

    def test_neg_nocs_refusal_must_name_max_heap_size(self):
        # Fails when neg-nocs is accepted without a flags-check refusal that names MaxHeapSize.
        directory = self.evidence / "overrides" / f"{LABEL}-neg-nocs"
        run = json.loads((directory / "run.json").read_text())
        run["failure"]["error"] = "flag ExitOnOutOfMemoryError final value differs"
        write_json(directory / "run.json", run)
        selftest_body = json.loads((directory / "selftest.json").read_text())
        selftest_body["refusal"] = "flag ExitOnOutOfMemoryError final value differs"
        write_json(directory / "selftest.json", selftest_body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("neg-nocs" in item for item in problems), problems)

    def _startup_file(self, child):
        return self.evidence / "startup" / (LABEL + "-" + child) / "startup.json"

    def test_startup_service_image_ids_match_published_images(self):
        # Fails when a startup.json copy that matches images.json is rejected.
        code, problems, text = run_check(self.evidence, self.repo)
        self.assertEqual(problems, [], text)
        self.assertEqual(code, 0)

    def test_changed_startup_image_id_fails(self):
        # Fails when a repetition whose image_id is not the published id is accepted.
        path = self._startup_file("control-api")
        body = json.loads(path.read_text())
        body[0]["image_id"] = "sha256:changed"
        write_json(path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any(
            "startup p4-1-sample-control-api control-api" in item for item in problems), problems)

    def test_startup_verified_missing_a_dependency_fails(self):
        # Fails when verified can omit a dependency of the measured service.
        path = self._startup_file("gateway-a")
        body = json.loads(path.read_text())
        body[0]["verified"] = ["gateway-a", "migrate", "postgres", "redis"]
        write_json(path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any(
            "startup p4-1-sample-gateway-a gateway-a" in item and "control-api" in item
            for item in problems), problems)

    def test_startup_without_rows_for_a_service_and_side_fails(self):
        # Fails when a startup service and side with no single-service rows is accepted.
        path = self._startup_file("dispatcher")
        body = json.loads(path.read_text())
        body = [row for row in body if not (row.get("service") == "dispatcher" and row.get("side") == "java")]
        write_json(path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("dispatcher java" in item for item in problems), problems)

    def test_startup_rejects_missing_repetitions_reordering_and_summary_drift(self):
        path = self._startup_file("control-api")
        rows = json.loads(path.read_text())
        for changed in (rows[:2], [rows[1], rows[0], *rows[2:]], [rows[0], *rows[:-1]]):
            write_json(path, changed)
            code, problems, _ = run_check(self.evidence, self.repo)
            self.assertEqual(code, 1)
            self.assertTrue(any("control-api raw rows" in p for p in problems), problems)
        write_json(path, rows)
        summary_path = self.evidence / "startup" / LABEL / "selftest.json"
        summary = json.loads(summary_path.read_text())
        summary["services"]["control-api"]["go"]["repetitions"][0]["started_at_to_ready_ms"] = 98765
        write_json(summary_path, summary)
        self.assertTrue(any("summary differs" in p for p in run_check(self.evidence, self.repo)[1]))

    def test_first_command_requires_both_raw_rows_and_matching_summary(self):
        path = self._startup_file("first")
        rows = json.loads(path.read_text())
        write_json(path, rows[:1])
        self.assertTrue(any("first-command raw rows" in p for p in run_check(self.evidence, self.repo)[1]))
        rows[1]["submit_to_succeeded_ms"] += 1
        write_json(path, rows)
        self.assertTrue(any("first-command java summary differs" in p for p in run_check(self.evidence, self.repo)[1]))

    def test_flags_follow_the_two_cpu_override(self):
        directory = self.evidence / "overrides" / f"{LABEL}-jto"
        overrides = {"cpuset_plan": "control-api-2cpu", "control_api_cpus": 2}
        write_json(directory / "prereg.json", {"overrides": overrides})
        limits = {"cpuset": "0-1,14-15", "nano_cpus": 2000000000, "memory": 268435456}
        record = {"flags": {"services": {"control-api": {"limits": limits}}}}
        for cpuset, valid in (("0-1,14-15", True), ("0-1", False)):
            limits["cpuset"] = cpuset
            errors = []
            evidence_check._check_flag_limits([(directory, record, None)], self.evidence, errors.append, lambda _: None)
            self.assertEqual(not errors, valid, errors)

    def test_flags_record_needs_service_limits(self):
        # Fails when a flags record without memory and a cpuset is accepted.
        path = self.evidence / "overrides" / f"{LABEL}-jto" / "run.json"
        record = json.loads(path.read_text())
        record["flags"] = {"services": {
            "control-api": {"limits": {
                "cpuset": "0-1", "nano_cpus": 1000000000, "memory": 268435456,
            }},
        }}
        write_json(path, record)
        code, problems, text = run_check(self.evidence, self.repo)
        self.assertEqual(problems, [], text)
        self.assertEqual(code, 0)
        limits = record["flags"]["services"]["control-api"]["limits"]
        for key, wrong in (("cpuset", "31"), ("memory", 1), ("nano_cpus", None), ("nano_cpus", 2)):
            altered = dict(limits)
            if wrong is None:
                del altered[key]
            else:
                altered[key] = wrong
            record["flags"]["services"]["control-api"]["limits"] = altered
            write_json(path, record)
            self.assertTrue(any(key in p for p in run_check(self.evidence, self.repo)[1]))
        record["flags"]["services"]["control-api"].pop("limits")
        write_json(path, record)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("flags p4-1-sample-jto" in item for item in problems), problems)
        record["flags"]["services"]["control-api"]["limits"] = {
            "cpuset": "", "nano_cpus": 1000000000, "memory": 0,
        }
        write_json(path, record)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any(
            "flags p4-1-sample-jto" in item and "memory" in item and "cpuset" in item
            for item in problems), problems)

    def test_flag_refusal_must_name_its_flag(self):
        # Fails when a flags-check refusal is accepted although it names another flag than the control's.
        directory = self.evidence / "overrides" / f"{LABEL}-neg-oom"
        run = json.loads((directory / "run.json").read_text())
        run["failure"]["error"] = "flag MaxHeapSize final value differs"
        write_json(directory / "run.json", run)
        selftest = json.loads((directory / "selftest.json").read_text())
        selftest["refusal"] = "flag MaxHeapSize final value differs"
        write_json(directory / "selftest.json", selftest)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("neg-oom" in item for item in problems), problems)

    def test_java_sampler_rejects_a_non_java_cmdline(self):
        # Fails when a Java service whose recorded cmdline is not java is accepted.
        path = self.evidence / "samplers" / (LABEL + "-java") / "samplers" / "cgroup.csv.gz.procs.json"
        body = json.loads(path.read_text())
        for item in body["processes"]:
            if item["service"] == "control-api":
                item["cmdline"] = ["/bin/other", "app"]
        write_json(path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("control-api" in item and "cmdline" in item for item in problems))

    def test_voided_groups_matches_quiet(self):
        # Fails when the copied voided_groups drifts from quiet.voided_groups.
        rows = [quiet_row(second, 1 if second == 25 else 0) for second in range(0, 40, 5)]
        groups = [
            {"name": "m1", "start": utc_at(0), "end": utc_at(12)},
            {"name": "noise", "start": utc_at(20), "end": utc_at(30)},
        ]
        self.assertEqual(evidence_check.voided_groups(rows, groups), quiet.voided_groups(rows, groups))
        self.assertEqual(evidence_check.voided_groups(rows, groups), ["noise"])

    def test_accuracy_outside_ten_percent(self):
        # Fails when cpu_cores outside 0.45-0.55 is accepted.
        write_gzip_csv(self.evidence / "accuracy-cpu" / LABEL / "cgroup.csv.gz", [
            {"mono_ns": 0, "utc": utc_at(0), "container": CONTAINER, "service": "cpu",
             "usage_usec": 0, "memory_current": 0},
            {"mono_ns": 30_000_000_000, "utc": utc_at(30), "container": CONTAINER, "service": "cpu",
             "usage_usec": 3_000_000, "memory_current": 0},
        ])
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("accuracy-cpu" in item for item in problems))

    def test_accuracy_above_ten_percent(self):
        # Fails when cpu_cores above 0.55 is accepted (0.6 CPU over 30 s).
        write_gzip_csv(self.evidence / "accuracy-cpu" / LABEL / "cgroup.csv.gz", [
            {"mono_ns": 0, "utc": utc_at(0), "container": CONTAINER, "service": "cpu",
             "usage_usec": 0, "memory_current": 0},
            {"mono_ns": 30_000_000_000, "utc": utc_at(30), "container": CONTAINER, "service": "cpu",
             "usage_usec": 18_000_000, "memory_current": 0},
        ])
        # The recorded value agrees with the CSV, so only the 0.55 bound can refuse it.
        write_json(self.evidence / "accuracy-cpu" / LABEL / "selftest.json", {
            "case": "accuracy-cpu", "label": LABEL, "container": CONTAINER,
            "csv": "cgroup.csv.gz", "cpu_cores": 0.6,
        })
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("accuracy-cpu" in item for item in problems))

    def test_memory_below_64_mib(self):
        # Fails when a memory delta under 67108864 is accepted.
        base = 1000
        write_gzip_csv(self.evidence / "accuracy-mem" / LABEL / "memory.csv.gz", [
            {"mono_ns": 1_000_000_000, "utc": utc_at(1), "container": "mem",
             "service": "mem", "usage_usec": 0, "memory_current": base},
            {"mono_ns": 5_000_000_000, "utc": utc_at(5), "container": "mem",
             "service": "mem", "usage_usec": 0, "memory_current": base + 1000},
        ])
        selftest_path = self.evidence / "accuracy-mem" / LABEL / "selftest.json"
        body = json.loads(selftest_path.read_text())
        body["mean_before"] = base
        body["mean_after"] = base + 1000
        write_json(selftest_path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("below 64 MiB" in item for item in problems))

    def test_memory_above_ten_percent_over_the_allocation(self):
        # Fails when a memory delta more than 10 % above the 65 MiB the case writes is accepted.
        self.assertEqual(evidence_check.MEM_ALLOC_MIB, 65)
        self.assertEqual(evidence_check.MEM_HIGH, int(65 * 1048576 * 1.10))
        base = 1000
        high = base + evidence_check.MEM_HIGH + 4096
        write_gzip_csv(self.evidence / "accuracy-mem" / LABEL / "memory.csv.gz", [
            {"mono_ns": 1_000_000_000, "utc": utc_at(1), "container": "mem",
             "service": "mem", "usage_usec": 0, "memory_current": base},
            {"mono_ns": 5_000_000_000, "utc": utc_at(5), "container": "mem",
             "service": "mem", "usage_usec": 0, "memory_current": high},
        ])
        selftest_path = self.evidence / "accuracy-mem" / LABEL / "selftest.json"
        body = json.loads(selftest_path.read_text())
        body["mean_before"] = base
        body["mean_after"] = high
        write_json(selftest_path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any(f"above {evidence_check.MEM_HIGH}" in item for item in problems), problems)

    def test_cpuset_differs_from_plan(self):
        # Fails when an inspect cpuset other than the lab plan is accepted.
        path = self.evidence / "cpuset" / LABEL / "selftest.json"
        body = json.loads(path.read_text())
        body["containers"][0]["inspect_cpuset"] = "9-10"
        write_json(path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("inspect" in item and "cpuset" in item for item in problems))

    def test_interrupt_with_residue(self):
        # Fails when a non-empty residual list is accepted.
        path = self.evidence / "interrupt" / (LABEL + "-child") / "run.json"
        body = json.loads(path.read_text())
        body["residual_lists"]["project"]["containers"] = ["frj-p4-1-sample-child-left"]
        write_json(path, body)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("interrupt" in item for item in problems))

    def test_hit_outside_noise_span(self):
        # Fails when a hit outside the noise span is accepted.
        path = self.evidence / "quiet" / LABEL / "summary-b.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        for row in rows:
            if row["utc"] == utc_at(15):
                row["hits"] = 1
        write_text(path, "".join(json.dumps(row) + "\n" for row in rows))
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("quiet" in item and "outside" in item for item in problems))

    def test_double_gzip(self):
        # Fails when a gzip whose contents are gzip is accepted.
        path = self.evidence / "nested.csv.gz"
        path.write_bytes(gzip.compress(gzip.compress(b"abc\n")))
        path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("decompressed content is gzip" in item for item in problems))

    def test_xz_renamed_gz(self):
        # Fails when xz bytes stored under a .gz name are accepted.
        path = self.evidence / "renamed.gz"
        path.write_bytes(b"\xfd7zXZ\x00" + b"\x00" * 8)
        path.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("xz content" in item for item in problems))

    def test_symlink(self):
        # Fails when a symbolic link in the evidence tree is accepted.
        os.symlink("readme.txt", self.evidence / "link.txt")
        code, problems, _text = run_check(self.evidence, self.repo)
        self.assertEqual(code, 1)
        self.assertTrue(any("symbolic link" in item for item in problems))

    def test_standalone_check_py(self):
        # Fails when check.py cannot run from the evidence directory without importing java/.
        target = self.evidence / "check.py"
        shutil.copyfile(PERF / "evidence_check.py", target)
        target.chmod(stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH)
        proc = subprocess.run(
            [sys.executable, "-B", "check.py"],
            cwd=self.evidence, capture_output=True, text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("pass 0", proc.stdout)


class SelftestDryRunTest(unittest.TestCase):
    def test_dry_run_does_not_call_docker_or_read_private(self):
        # Fails when --dry-run starts a process, calls docker, or opens the private file.
        calls = []

        def boom(*_args, **_kwargs):
            calls.append("called")
            raise AssertionError("dry-run called a process")

        saved = (selftest.subprocess.run, selftest.subprocess.Popen, selftest.labkit.capture)
        selftest.subprocess.run = boom
        selftest.subprocess.Popen = boom
        selftest.labkit.capture = boom
        try:
            code = selftest.main([
                "--dry-run", "all",
                "--label-prefix", "p4-1-sample-",
                "--images", "images.json",
                "--private", "private.json",
            ])
            self.assertEqual(code, 0)
            self.assertEqual(calls, [])
            self.assertEqual(selftest.main(["accuracy-cpu", "--label", "nope"]), 2)
            with self.assertRaises(SystemExit) as raised:
                selftest.main(["--help"])
            self.assertIn(raised.exception.code, (0, None))
            self.assertEqual(selftest.main([]), 2)
        finally:
            selftest.subprocess.run, selftest.subprocess.Popen, selftest.labkit.capture = saved


def _quiet_public(second, hits):
    return {
        "utc": utc_at(second),
        "lock_held": False,
        "foreign_frj_containers": 0,
        "testcontainers": 0,
        "foreign_builds": hits,
        "foreign_ledger_lines": 0,
        "hits": hits,
    }


class WaitQuietTest(unittest.TestCase):
    def test_six_clear_samples_end_the_wait(self):
        # Fails when a hit does not reset the streak, or when a sample keeps a name or a path.
        sequence = [1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0]
        state = {"n": 0, "now": 0.0}
        sleeps = []

        def sample():
            hits = sequence[state["n"]]
            state["n"] += 1
            return _quiet_public(state["n"], hits)

        def clock():
            return state["now"]

        def sleep(seconds):
            sleeps.append(seconds)
            state["now"] += seconds

        record = selftest.wait_for_quiet(
            30, sample, sleep=sleep, clock=clock, utc=lambda: "2026-01-01T00:00:00.000000Z",
        )
        self.assertTrue(record["quiet"])
        self.assertEqual(state["n"], len(sequence))
        self.assertEqual(record["host_not_quiet"], None)
        for row in record["samples"]:
            self.assertEqual(set(row), set(evidence_check.PUBLIC_QUIET_KEYS))
            self.assertNotIn("detail", row)

    def test_deadline_records_public_counts(self):
        # Fails when the wait continues after the deadline, or when host_not_quiet drops the counts.
        state = {"now": 0.0}

        def sample():
            return _quiet_public(1, 4)

        def clock():
            return state["now"]

        def sleep(seconds):
            state["now"] += seconds

        record = selftest.wait_for_quiet(
            0.05, sample, sleep=sleep, clock=clock, utc=lambda: "2026-01-01T00:00:00.000000Z",
        )
        self.assertFalse(record["quiet"])
        self.assertEqual(record["host_not_quiet"]["hits"], 4)
        self.assertEqual(record["host_not_quiet"]["foreign_builds"], 4)
        self.assertEqual(set(record["host_not_quiet"]), set(evidence_check.PUBLIC_QUIET_KEYS))
        self.assertLess(state["now"], 60)


if __name__ == "__main__":
    unittest.main()
