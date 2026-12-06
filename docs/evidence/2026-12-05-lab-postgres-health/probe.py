#!/usr/bin/env python3
"""Reproduce the lab PostgreSQL health-check race and show which probe excludes it (P4-14).

On a fresh data directory the postgres image's entrypoint first runs a temporary server that
listens only on the Unix socket (listen_addresses='') while it runs initdb and the scripts in
/docker-entrypoint-initdb.d/, stops it, and then starts the real server. This script starts one
container of the lab compose file's postgres image with the file's POSTGRES_* environment and an
init script that holds the temporary server open for --hold seconds, then polls three commands
inside the container every --interval-ms with `docker exec`, each on its own thread, timed by one
monotonic clock:

  old      pg_isready -U fleetrelay -d fleetrelay                      (the health check before P4-14)
  compose  the postgres healthcheck.test the compose file declares     (read from --compose)
  tcp      psql -h 127.0.0.1 -U fleetrelay -d fleetrelay -c 'select 1' (a real query over TCP)

A sample is (start, end, exit code). "X reported ready while TCP still failed" means: some X
sample succeeded, and a tcp sample that *started after that X sample ended* failed. That is the
situation in which compose starts `migrate` and `migrate` cannot connect.

Verdict (exit 0 only when all hold):
  - the init script ran (its begin and end markers are in the container log);
  - `old` first succeeded at least --hold seconds (less 1 s of slack) before the first successful tcp sample, so it
    answered for the whole hold, not by a timing accident;
  - race reproduced: `old` reported ready while TCP still failed;
  - `compose` never reported ready while TCP still failed;
  - `compose` and `tcp` each succeeded at least once.
Exit 1: the verdict failed (the negative control, the unmodified file, ends here). Exit 2: the
probe could not reach a verdict (Docker error, timeout, missing tool).

Output in --out: poll.log (every sample), container.log (the container's output) and result.json.
The container (frj-p414-<random>, no network, no published port) and its anonymous data volume
are removed on every exit path, including Ctrl-C, SIGTERM and errors. No host file is mounted:
the init script is copied into the created container before it starts.

Run with `python3 -B`. Needs Docker and PyYAML.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import secrets
import signal
import subprocess
import sys
import tarfile
import threading
import time

OLD_COMMAND = "pg_isready -U fleetrelay -d fleetrelay"
TCP_COMMAND = "psql -h 127.0.0.1 -U fleetrelay -d fleetrelay -c 'select 1'"
HOLD_BEGIN = "p414-hold begin"
HOLD_END = "p414-hold end"
DATA_DIR = "/var/lib/postgresql/data"
EXEC_TIMEOUT_S = 5.0
SETTLE_S = 1.0
MIN_HOLD_S = 5.0
LEAD_SLACK_MS = 1000.0

REPO = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
DEFAULT_COMPOSE = os.path.join(REPO, "tests", "docker", "compose.yml")


class ProbeError(Exception):
    """The probe could not reach a verdict."""


class Interrupted(BaseException):
    """SIGTERM or SIGHUP; raised in the main thread so the cleanup in `finally` runs."""


def public_path(path: str) -> str:
    """A path for the output files: relative to the repository, never a home or absolute path."""
    absolute = os.path.abspath(path)
    rel = os.path.relpath(absolute, REPO)
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return "<outside the repository>/" + os.path.basename(absolute)
    return rel


def one_line(text: str, limit: int = 300) -> str:
    line = " | ".join(part.strip() for part in text.strip().splitlines() if part.strip())
    return line.replace("\t", " ")[:limit]


def docker(*args: str, stdin: bytes | None = None, timeout: float = 120.0, check: bool = True) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run(["docker", *args], input=stdin, capture_output=True, timeout=timeout)
    except FileNotFoundError as exc:
        raise ProbeError("docker is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise ProbeError(f"docker {args[0]} timed out after {timeout:.0f} s") from exc
    if check and proc.returncode != 0:
        raise ProbeError(f"docker {args[0]} exited {proc.returncode}: {one_line(proc.stderr.decode(errors='replace'))}")
    return proc


def read_compose(path: str) -> dict:
    """The postgres service's image, POSTGRES_* environment and health-check argv, from the file."""
    try:
        import yaml  # PyYAML; the probe only reads one service, so no compose interpolation is needed
    except ImportError as exc:
        raise ProbeError("PyYAML is not installed") from exc
    with open(path, "rb") as fh:
        raw = fh.read()
    doc = yaml.safe_load(raw)
    try:
        service = doc["services"]["postgres"]
        image = service["image"]
        test = service["healthcheck"]["test"]
    except (KeyError, TypeError) as exc:
        raise ProbeError(f"{public_path(path)}: no services.postgres image/healthcheck.test") from exc
    env = service.get("environment") or {}
    if isinstance(env, list):
        env = dict(item.split("=", 1) for item in env)
    env = {str(k): str(v) for k, v in env.items() if str(k).startswith("POSTGRES_")}
    for key in ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"):
        if key not in env:
            raise ProbeError(f"{public_path(path)}: postgres environment has no {key}")
    if isinstance(test, str):
        argv, shown = ["sh", "-c", test], test
    elif isinstance(test, list) and len(test) >= 2 and test[0] == "CMD-SHELL":
        argv, shown = ["sh", "-c", str(test[1])], str(test[1])
    elif isinstance(test, list) and len(test) >= 2 and test[0] == "CMD":
        argv = [str(part) for part in test[1:]]
        shown = " ".join(argv)
    else:
        raise ProbeError(f"{public_path(path)}: unsupported healthcheck.test {test!r}")
    limits = []
    if service.get("cpus") is not None:
        limits += ["--cpus", str(service["cpus"])]
    if service.get("mem_limit") is not None:
        limits += ["--memory", str(service["mem_limit"])]
    return {
        "image": str(image),
        "env": env,
        "limits": limits,
        "health_argv": argv,
        "health_command": shown,
        "healthcheck_test": test,
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def hold_script_tar(hold_s: float) -> bytes:
    """A tar stream holding /docker-entrypoint-initdb.d/00-p414-hold.sh (root:root, 0755)."""
    body = (
        "#!/bin/sh\n"
        "# P4-14 probe: keep the entrypoint's socket-only temporary server running.\n"
        f"echo '{HOLD_BEGIN}'\n"
        f"sleep {hold_s:g}\n"
        f"echo '{HOLD_END}'\n"
    ).encode()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("00-p414-hold.sh")
        info.size = len(body)
        info.mode = 0o755
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(body))
    return buf.getvalue()


class Poller(threading.Thread):
    def __init__(self, role: str, argv: list[str], interval_s: float, t0: float, stop: threading.Event, sink: list, lock: threading.Lock):
        super().__init__(name=f"poll-{role}", daemon=True)
        self.role, self.argv, self.interval_s, self.t0 = role, argv, interval_s, t0
        self.stop, self.sink, self.lock = stop, sink, lock

    def run(self) -> None:
        tick = 0
        while not self.stop.is_set():
            start = time.monotonic()
            try:
                proc = subprocess.run(self.argv, capture_output=True, timeout=EXEC_TIMEOUT_S)
                code: int | str = proc.returncode
                out = (proc.stdout + proc.stderr).decode(errors="replace")
            except subprocess.TimeoutExpired:
                code, out = "timeout", f"no answer within {EXEC_TIMEOUT_S:g} s"
            end = time.monotonic()
            sample = {
                "role": self.role,
                "start_ms": round((start - self.t0) * 1000, 1),
                "end_ms": round((end - self.t0) * 1000, 1),
                "exit": code,
                "output": one_line(out),
            }
            with self.lock:
                self.sink.append(sample)
            tick = max(tick + 1, int((time.monotonic() - self.t0) / self.interval_s))
            delay = self.t0 + tick * self.interval_s - time.monotonic()
            if delay > 0:
                self.stop.wait(delay)


def ok(sample: dict) -> bool:
    return sample["exit"] == 0


def ready_while_tcp_failed(samples: list[dict], role: str) -> tuple[dict, dict] | None:
    """The first (role success, later tcp failure) pair: role said ready, then a tcp query still failed."""
    successes = sorted((s for s in samples if s["role"] == role and ok(s)), key=lambda s: s["end_ms"])
    tcp_failures = sorted((s for s in samples if s["role"] == "tcp" and not ok(s)), key=lambda s: s["start_ms"])
    if not successes:
        return None
    first = successes[0]
    for failure in reversed(tcp_failures):
        if failure["start_ms"] >= first["end_ms"]:
            # report the last tcp failure that started after the role's first success
            return first, failure
    return None


def summarize(samples: list[dict], hold_ran: bool, hold_s: float) -> dict:
    roles = {}
    for role in ("old", "compose", "tcp"):
        mine = [s for s in samples if s["role"] == role]
        good = [s for s in mine if ok(s)]
        roles[role] = {
            "samples": len(mine),
            "successes": len(good),
            "first_success_end_ms": min((s["end_ms"] for s in good), default=None),
        }
    race = ready_while_tcp_failed(samples, "old")
    violation = ready_while_tcp_failed(samples, "compose")
    first_tcp = roles["tcp"]["first_success_end_ms"]
    old_before_tcp = [s for s in samples if s["role"] == "old" and ok(s) and first_tcp is not None and s["end_ms"] < first_tcp]
    lead = None if first_tcp is None or roles["old"]["first_success_end_ms"] is None \
        else round(first_tcp - roles["old"]["first_success_end_ms"], 1)
    checks = {
        "hold_ran": hold_ran,
        # old answered from the start of the hold: the window is the init script's, not a timing accident
        "old_lead_covers_hold": lead is not None and lead >= hold_s * 1000 - LEAD_SLACK_MS,
        "race_reproduced": race is not None,
        "compose_never_ready_before_tcp": violation is None,
        "compose_succeeded": roles["compose"]["successes"] > 0,
        "tcp_succeeded": roles["tcp"]["successes"] > 0,
    }
    return {
        "roles": roles,
        "checks": checks,
        "race_witness": None if race is None else {"old_success": race[0], "later_tcp_failure": race[1]},
        "compose_violation_witness": None if violation is None else {"compose_success": violation[0], "later_tcp_failure": violation[1]},
        "old_successes_before_first_tcp_success": len(old_before_tcp),
        "old_lead_ms": lead,
        "passed": all(checks.values()),
    }


def write_outputs(out: str, samples: list[dict], container_log: str, result: dict) -> None:
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "poll.log"), "w", encoding="utf-8") as fh:
        fh.write(f"# P4-14 probe poll log; started {result['started_utc']}; times in ms from one monotonic clock\n")
        fh.write("start_ms\tend_ms\trole\texit\toutput\n")
        for s in sorted(samples, key=lambda s: (s["start_ms"], s["role"])):
            fh.write(f"{s['start_ms']:.1f}\t{s['end_ms']:.1f}\t{s['role']}\t{s['exit']}\t{s['output']}\n")
    with open(os.path.join(out, "container.log"), "w", encoding="utf-8") as fh:
        fh.write(container_log)
    with open(os.path.join(out, "result.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, indent=2, sort_keys=True)
        fh.write("\n")


def git_state() -> dict:
    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True)
    head = run("rev-parse", "HEAD")
    dirty = run("status", "--porcelain", "--untracked-files=no")
    return {
        "head": head.stdout.strip() if head.returncode == 0 else None,
        "tracked_changes": [line[3:] for line in dirty.stdout.splitlines()] if dirty.returncode == 0 else None,
    }


def cleanup(name: str, volumes: list[str], notes: list[str]) -> None:
    """Remove our container and its anonymous volumes; repeated in case a create raced an interrupt."""
    for _ in range(3):
        docker("rm", "-f", "-v", name, timeout=60, check=False)
        left = docker("ps", "-a", "-q", "--filter", f"name=^/{name}$", timeout=30, check=False)
        if left.returncode == 0 and not left.stdout.strip():
            break
        time.sleep(1)
    else:
        notes.append(f"container {name} could not be confirmed removed")
    for volume in volumes:
        if docker("volume", "inspect", volume, timeout=30, check=False).returncode == 0:
            docker("volume", "rm", volume, timeout=60, check=False)
            if docker("volume", "inspect", volume, timeout=30, check=False).returncode == 0:
                notes.append(f"volume {volume[:12]} could not be removed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", required=True, help="directory for poll.log, container.log and result.json")
    parser.add_argument("--compose", default=DEFAULT_COMPOSE, help="compose file to read (default: tests/docker/compose.yml)")
    parser.add_argument("--hold", type=float, default=6.0, help=f"seconds the init script holds the temporary server (>= {MIN_HOLD_S:g})")
    parser.add_argument("--interval-ms", type=int, default=100, help="poll period of each command")
    parser.add_argument("--timeout", type=float, default=180.0, help="seconds to wait for the real server")
    args = parser.parse_args(argv)
    if args.hold < MIN_HOLD_S:
        parser.error(f"--hold must be at least {MIN_HOLD_S:g} s")

    def on_signal(signum, _frame):
        raise Interrupted(signal.Signals(signum).name)

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGHUP, on_signal)

    name = "frj-p414-" + secrets.token_hex(4)
    started = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    t0 = time.monotonic()
    samples: list[dict] = []
    lock = threading.Lock()
    stop = threading.Event()
    pollers: list[Poller] = []
    volumes: list[str] = []
    notes: list[str] = []
    container_log = ""
    result: dict = {
        "schema": "p414-probe/1",
        "started_utc": started,
        "container": name,
        "compose_file": public_path(args.compose),
        "hold_s": args.hold,
        "interval_ms": args.interval_ms,
        "timeout_s": args.timeout,
        "git": git_state(),
        "python": sys.version.split()[0],
    }
    exit_code = 2
    try:
        compose = read_compose(args.compose)
        result.update({
            "compose_sha256": compose["sha256"],
            "image": compose["image"],
            "limits": compose["limits"],
            "compose_healthcheck_test": compose["healthcheck_test"],
            "commands": {"old": OLD_COMMAND, "compose": compose["health_command"], "tcp": TCP_COMMAND},
        })
        server = docker("version", "--format", "{{.Server.Version}}", timeout=30)
        result["docker_server"] = server.stdout.decode().strip()
        env_args: list[str] = []
        for key, value in sorted(compose["env"].items()):
            env_args += ["-e", f"{key}={value}"]
        docker("create", "--name", name, "--label", "frj.p414.probe=1", "--network", "none",
               *compose["limits"], *env_args, compose["image"], timeout=600)
        inspect = json.loads(docker("inspect", name, timeout=30).stdout)[0]
        volumes = [m["Name"] for m in inspect.get("Mounts", []) if m.get("Type") == "volume" and m.get("Name")]
        result["image_id"] = inspect.get("Image")
        result["data_mount"] = [m.get("Destination") for m in inspect.get("Mounts", [])]
        docker("cp", "-", f"{name}:/docker-entrypoint-initdb.d/", stdin=hold_script_tar(args.hold), timeout=60)

        password = compose["env"]["POSTGRES_PASSWORD"]
        exec_base = ["docker", "exec"]
        commands = {
            "old": exec_base + [name, "sh", "-c", OLD_COMMAND],
            "compose": exec_base + [name, *compose["health_argv"]],
            "tcp": exec_base + ["-e", f"PGPASSWORD={password}", "-e", "PGCONNECT_TIMEOUT=2", name, "sh", "-c", TCP_COMMAND],
        }
        t0 = time.monotonic()
        docker("start", name, timeout=60)
        result["container_started_ms"] = round((time.monotonic() - t0) * 1000, 1)
        for role, argv_ in commands.items():
            poller = Poller(role, argv_, args.interval_ms / 1000.0, t0, stop, samples, lock)
            pollers.append(poller)
            poller.start()

        settle_at = None
        while True:
            time.sleep(0.05)
            now = time.monotonic()
            with lock:
                have = {s["role"] for s in samples if ok(s)}
            if settle_at is None and {"compose", "tcp"} <= have:
                settle_at = now + SETTLE_S
            if settle_at is not None and now >= settle_at:
                break
            if now - t0 > args.timeout:
                raise ProbeError(f"no successful compose and tcp sample within {args.timeout:g} s")
        stop.set()
        for poller in pollers:
            poller.join(EXEC_TIMEOUT_S + 2)
        logs = docker("logs", name, timeout=60, check=False)
        container_log = (logs.stdout + logs.stderr).decode(errors="replace")
        hold_ran = HOLD_BEGIN in container_log and HOLD_END in container_log
        version = docker("exec", name, "postgres", "--version", timeout=30, check=False)
        result["postgres_version"] = one_line(version.stdout.decode(errors="replace"))
        with lock:
            snapshot = list(samples)
        result["summary"] = summarize(snapshot, hold_ran, args.hold)
        exit_code = 0 if result["summary"]["passed"] else 1
        result["verdict"] = "pass" if exit_code == 0 else "fail"
    except ProbeError as exc:
        result["verdict"] = "error"
        result["error"] = str(exc)
        exit_code = 2
    except (KeyboardInterrupt, Interrupted) as exc:
        result["verdict"] = "error"
        result["error"] = f"interrupted ({type(exc).__name__} {exc})".strip()
        exit_code = 130
    except Exception as exc:  # anything unexpected still ends in cleanup and a result.json
        result["verdict"] = "error"
        result["error"] = f"{type(exc).__name__}: {one_line(str(exc))}"
        exit_code = 2
    finally:
        # Ignore further SIGINT/SIGTERM/SIGHUP until the container and its volume are gone.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, signal.SIG_IGN)
        stop.set()
        for poller in pollers:
            poller.join(EXEC_TIMEOUT_S + 2)
        try:
            if not container_log:
                logs = docker("logs", name, timeout=60, check=False)
                container_log = (logs.stdout + logs.stderr).decode(errors="replace")
        except ProbeError as exc:
            notes.append(f"logs: {exc}")
        try:
            cleanup(name, volumes, notes)
        except ProbeError as exc:
            notes.append(f"cleanup: {exc}")
        if notes:
            result["cleanup_problems"] = notes
            if exit_code == 0:
                exit_code = 2
                result["verdict"] = "error"
        result["exit_code"] = exit_code
        result["duration_s"] = round(time.monotonic() - t0, 3)
        with lock:
            snapshot = list(samples)
        write_outputs(args.out, snapshot, container_log, result)
    summary = result.get("summary", {})
    print(json.dumps({"verdict": result.get("verdict"), "exit_code": exit_code, "checks": summary.get("checks"),
                      "old_lead_ms": summary.get("old_lead_ms"), "error": result.get("error")}, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
