"""Self-test runner for one loadgen attempt and for the fixed plan.

The measurement stack is the repository's ``java/perf/perfkit.py``, loaded when an attempt
starts. A missing module is an error, not a skipped test.

``publish`` copies every attempt of a prefix. An attempt whose recorded code fingerprint is
the worktree's current fingerprint goes to ``runs/<label>``; any other attempt goes to
``superseded/<label>``, so attempts made on earlier code stay published but are not counted.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import hashlib
import importlib.util
import json
import os
import re
import resource
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PIN_CPUS = list(range(20, 28))
WALL_GRACE_S = 120
# Session start, the ONLINE wait, one lease per device and the outbox drain grow with the session count.
WALL_PER_SESSION_S = 0.1
KILL_WAIT_S = 10
SAMPLE_INTERVAL_S = 1.0


def repo_root() -> Path:
    return HERE.parents[2]


def rel(root: Path, path: Path) -> str:
    path = Path(path)
    try:
        return str(path.resolve().relative_to(Path(root).resolve()))
    except ValueError:
        return str(path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_perfkit():
    """Load the repository's ``java/perf/perfkit.py``. None when the module is missing."""
    path = repo_root() / "java" / "perf" / "perfkit.py"
    if not path.is_file():
        return None
    spec = importlib.util.spec_from_file_location("frj_perfkit", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_checker():
    path = HERE.parent / "check" / "checker.py"
    spec = importlib.util.spec_from_file_location("frj_loadgen_checker", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"checker is not available at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_labkit(root: Path):
    """Load ``java/scripts/labkit.py`` from ``root``, or from this repository when that copy is absent.

    The module imports ``harness`` from the same directory, so that directory is on
    ``sys.path`` for the import.
    """
    path = Path(root) / "java" / "scripts" / "labkit.py"
    if not path.is_file():
        path = HERE.parents[2] / "java" / "scripts" / "labkit.py"
    spec = importlib.util.spec_from_file_location("frj_labkit", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"labkit is not available at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    scripts = str(path.parent)
    added = scripts not in sys.path
    if added:
        sys.path.insert(0, scripts)
    try:
        spec.loader.exec_module(module)
    finally:
        if added and scripts in sys.path:
            sys.path.remove(scripts)
    return module


def publishable_images(raw: bytes, root) -> bytes:
    """images.json after the attempt publisher's path rewrite. Bytes are not re-serialised."""
    return load_labkit(root).rewrite_text(raw, root)[0]


def jar_json_path(root: Path) -> Path:
    return Path(root) / "build" / "loadgen-selftest" / "jar.json"


def plan_file() -> Path:
    return HERE / "plan.json"


def checker_file() -> Path:
    return HERE.parent / "check" / "checker.py"


class AttemptSpec:
    def __init__(
        self,
        *,
        label: str,
        side: str,
        mode: str,
        cell: str | None = None,
        sessions: int | None = None,
        rate: float | None = None,
        warmup_seconds: float | None = None,
        steady_seconds: float | None = None,
        duration_seconds: float | None = None,
        timeout_ms: int | None = None,
        clients: int | None = None,
        rest_read: bool = False,
        gateway_mem_limit_mib: int | None = None,
    ):
        self.label = label
        self.side = side
        self.mode = mode
        self.cell = cell
        self.sessions = sessions
        self.rate = rate
        self.warmup_seconds = warmup_seconds
        self.steady_seconds = steady_seconds
        self.duration_seconds = duration_seconds
        self.timeout_ms = timeout_ms
        self.clients = clients
        self.rest_read = rest_read
        self.gateway_mem_limit_mib = gateway_mem_limit_mib

    def parameters(self) -> dict:
        data = {"label": self.label, "side": self.side, "mode": self.mode}
        if self.cell is not None:
            data["cell"] = self.cell
        for key in (
            "sessions",
            "rate",
            "warmup_seconds",
            "steady_seconds",
            "duration_seconds",
            "timeout_ms",
            "clients",
        ):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        if self.rest_read:
            data["rest_read"] = True
        if self.gateway_mem_limit_mib is not None:
            data["gateway_mem_limit_mib"] = self.gateway_mem_limit_mib
        return data


def _number(value: float) -> str:
    number = float(value)
    if number == int(number):
        return str(int(number))
    return str(number)


def parse_compose(text: str) -> dict:
    """First occurrence of each key. The first HTTP_ADDR in the lab file is control-api."""
    found: dict[str, str] = {}
    for match in re.finditer(r"^[ \t]*([A-Za-z0-9_]+):[ \t]*(\S+)", text, re.M):
        key, value = match.group(1), match.group(2).strip("'\"")
        found.setdefault(key, value)
    missing = [
        key
        for key in (
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "POSTGRES_DB",
            "DEV_OPERATOR_TOKEN",
            "HTTP_ADDR",
            "GRPC_ADDR",
            "DATABASE_URL",
        )
        if key not in found
    ]
    if missing:
        raise RuntimeError("compose.yml is missing " + ", ".join(missing))

    def port_of(addr: str) -> str:
        if addr.startswith(":"):
            return addr[1:]
        if ":" in addr:
            return addr.rsplit(":", 1)[1]
        return addr

    url = found["DATABASE_URL"]
    port_match = re.search(r":(\d+)/", url)
    if port_match is None:
        raise RuntimeError("DATABASE_URL has no port")
    return {
        "user": found["POSTGRES_USER"],
        "password": found["POSTGRES_PASSWORD"],
        "db": found["POSTGRES_DB"],
        "token": found["DEV_OPERATOR_TOKEN"],
        "http_port": port_of(found["HTTP_ADDR"]),
        "grpc_port": port_of(found["GRPC_ADDR"]),
        "pg_port": port_match.group(1),
    }


def _host_address(records: dict, name: str) -> str:
    row = records.get(name)
    if not isinstance(row, dict) or not row.get("address"):
        raise RuntimeError(f"{name} has no container address")
    address = str(row["address"])
    lowered = address.lower()
    if "127.0.0.1" in address or "localhost" in lowered or address.startswith("0.0.0.0"):
        raise RuntimeError(f"{name} address {address} is a published host address")
    return address


def jdbc_url(address: str, cfg: dict) -> str:
    return (
        f"jdbc:postgresql://{address}:{cfg['pg_port']}/{cfg['db']}"
        f"?user={cfg['user']}&password={cfg['password']}&sslmode=disable"
    )


def build_addresses(records: dict, cfg: dict) -> dict:
    gateway_a = _host_address(records, "gateway-a")
    gateway_b = _host_address(records, "gateway-b")
    control = _host_address(records, "control-api")
    postgres = _host_address(records, "postgres")
    gateways = f"{gateway_a}:{cfg['grpc_port']},{gateway_b}:{cfg['grpc_port']}"
    return {
        "gateways": gateways,
        "control_api": f"http://{control}:{cfg['http_port']}",
        "database_url": jdbc_url(postgres, cfg),
        "operator_token": cfg["token"],
        "gateway-a": gateway_a,
        "gateway-b": gateway_b,
        "control-api": control,
        "postgres": postgres,
        "grpc_port": cfg["grpc_port"],
    }


def load_jar_record(root: Path) -> dict:
    path = jar_json_path(root)
    if not path.is_file():
        raise RuntimeError(f"missing {rel(root, path)}; run the build subcommand first")
    return json.loads(path.read_text(encoding="utf-8"))


def resolve_jar(root: Path, record: dict) -> Path:
    jar = Path(record["jar"])
    if not jar.is_absolute():
        jar = Path(root) / jar
    return jar


def pin_loadgen() -> None:
    os.sched_setaffinity(0, PIN_CPUS)
    _soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))


def spawn_loadgen(argv, *, cwd, env, stdout, preexec_fn):
    return subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdout=stdout,
        stderr=subprocess.STDOUT,
        preexec_fn=preexec_fn,
        start_new_session=True,
    )


def sample_established(destination: str) -> int:
    try:
        proc = subprocess.run(
            ["ss", "-H", "-t", "-n", "state", "established", "dst", destination],
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError):
        return -1
    if proc.returncode != 0:
        return -1
    return sum(1 for line in proc.stdout.splitlines() if line.strip())


SERVICE_EVENT_DRAIN_S = 1.0


def service_events_argv(project: str, since_ns: int) -> list[str]:
    """docker events of the compose project's containers from ``since_ns`` on, replayed and then streamed."""
    argv = [
        "docker",
        "events",
        "--format",
        "{{json .}}",
        "--since",
        f"{since_ns // 1_000_000_000}.{since_ns % 1_000_000_000:09d}",
        "--filter",
        "type=container",
        "--filter",
        f"label=com.docker.compose.project={project}",
    ]
    for action in ("oom", "kill", "die", "start", "restart"):
        argv += ["--filter", f"event={action}"]
    return argv


def inspect_container(container_id: str) -> dict | None:
    """Restart count and OOM flag of one container, or None when docker cannot inspect it. Only these fields are
    read: a container's full inspect output holds its environment and mounts."""
    try:
        proc = subprocess.run(
            ["docker", "inspect", "--format", "{{.RestartCount}} {{.State.OOMKilled}} {{.State.Status}} {{.State.ExitCode}}", container_id],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    parts = proc.stdout.split()
    if proc.returncode != 0 or len(parts) != 4:
        return None
    try:
        return {
            "restart_count": int(parts[0]),
            "oom_killed": parts[1] == "true",
            "status": parts[2],
            "exit_code": int(parts[3]),
        }
    except ValueError:
        return None


class ServiceWatch:
    """Container events (oom, kill, die, start, restart) of the attempt's compose project from just before the
    loadgen starts until it has exited, then each service container's restart count and OOM flag. Written to
    ``services/events.jsonl`` and ``services/state.json`` in the attempt directory, keeping only the time, the
    compose service name, the action and the exit code or signal: an event's other attributes name host paths."""

    def __init__(self, project: str, containers: dict, out_dir: Path):
        self.project = project
        self.containers = containers
        self.out_dir = Path(out_dir)
        self.proc = None
        self.thread = None
        self.events: list[dict] = []
        self.error = ""

    def start(self) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        since_ns = time.time_ns() - 1_000_000_000
        try:
            self.proc = subprocess.Popen(
                service_events_argv(self.project, since_ns),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        except OSError as exc:
            self.error = f"docker events did not start: {exc}"
            return
        self.thread = threading.Thread(target=self._read, name="frj-service-events", daemon=True)
        self.thread.start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(raw, dict):
                continue
            actor = raw.get("Actor") if isinstance(raw.get("Actor"), dict) else {}
            attributes = actor.get("Attributes") if isinstance(actor.get("Attributes"), dict) else {}
            action = str(raw.get("Action") or raw.get("status") or "")
            if action not in ("oom", "kill", "die", "start", "restart"):
                continue
            event = {
                "time_ns": int(raw.get("timeNano") or 0),
                "service": str(attributes.get("com.docker.compose.service") or ""),
                "action": action,
            }
            if "exitCode" in attributes:
                try:
                    event["exit_code"] = int(attributes["exitCode"])
                except (TypeError, ValueError):
                    pass
            if "signal" in attributes:
                event["signal"] = str(attributes["signal"])
            self.events.append(event)

    def stop(self) -> None:
        if self.proc is not None:
            time.sleep(SERVICE_EVENT_DRAIN_S)
            early = self.proc.poll()
            if early is not None and early != 0:
                self.error = f"docker events exited {early}"
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
            if self.thread is not None:
                self.thread.join(timeout=5)
            self.proc.stdout.close()
        state = {}
        for service, row in sorted(self.containers.items()):
            container_id = row.get("container_id") if isinstance(row, dict) else None
            if not container_id or row.get("exit_code") is not None:
                continue
            seen = inspect_container(container_id)
            if seen is None:
                self.error = self.error or f"docker inspect failed for {service}"
                continue
            state[service] = seen
        self.events.sort(key=lambda event: (event["time_ns"], event["service"], event["action"]))
        with (self.out_dir / "events.jsonl").open("w", encoding="utf-8") as handle:
            for event in self.events:
                handle.write(json.dumps(event, sort_keys=True) + "\n")
        (self.out_dir / "state.json").write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def watch_services(project: str, containers: dict, out_dir: Path) -> ServiceWatch:
    return ServiceWatch(project, containers, out_dir)


def _signal_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def connection_sampler(stop: threading.Event, started: threading.Event, run_dir: Path, destinations: list[tuple[str, str]]) -> None:
    path = run_dir / "conn.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        # t_ns: monotonic time before the round's first ss; end_ns: after its last. Every count of a round was taken
        # inside [t_ns, end_ns], so a window bound on end_ns cannot include a count taken after the bound.
        handle.write("t_ns,gateway,count,end_ns\n")
        handle.flush()
        while not stop.is_set():
            t_ns = time.monotonic_ns()
            counts = []
            for gateway, destination in destinations:
                try:
                    count = sample_established(destination)
                except Exception:
                    count = -1
                if not isinstance(count, int) or isinstance(count, bool):
                    count = -1
                counts.append((gateway, count))
            end_ns = time.monotonic_ns()
            for gateway, count in counts:
                handle.write(f"{t_ns},{gateway},{count},{end_ns}\n")
            handle.flush()
            started.set()
            if stop.wait(SAMPLE_INTERVAL_S):
                break


def wall_limit(spec: AttemptSpec) -> float:
    """Run length plus WALL_GRACE_S plus WALL_PER_SESSION_S per device session."""
    sessions = spec.clients if spec.mode == "rest" and spec.clients is not None else spec.sessions
    grace = float(WALL_GRACE_S) + float(WALL_PER_SESSION_S) * float(sessions or 0)
    if spec.mode == "open":
        return float(spec.warmup_seconds or 0) + float(spec.steady_seconds or 0) + grace
    return float(spec.duration_seconds or 0) + grace


def build_argv(spec: AttemptSpec, run_dir: Path, root: Path, jar_record: dict, addresses: dict) -> list[str]:
    jar = resolve_jar(root, jar_record)
    dep = jar.parent / "dependency"
    gc = rel(root, run_dir / "gc.log")
    output = rel(root, run_dir)
    classpath = f"{rel(root, jar)}:{rel(root, dep)}/*"
    if spec.mode == "rest":
        devices = spec.clients if spec.clients is not None else spec.sessions
    else:
        devices = spec.sessions
    argv = [
        "java",
        "--enable-native-access=ALL-UNNAMED",
        # ZGC: G1 young pauses reached 75-101 ms while 5 000 channels were dialled (first 5 000-session self-test).
        "-XX:+UseZGC",
        f"-Xlog:gc*:file={gc}",
        "-cp",
        classpath,
        "dev.fleetrelay.loadgen.Loadgen",
        "--gc-log",
        gc,
        "--output",
        output,
        "--gateways",
        addresses["gateways"],
        "--devices",
        str(devices),
        "--run",
        spec.label,
    ]
    if spec.mode == "open":
        duration = float(spec.warmup_seconds or 0) + float(spec.steady_seconds or 0)
        argv += [
            "--control-api",
            addresses["control_api"],
            "--database-url",
            addresses["database_url"],
            "--operator-token",
            addresses["operator_token"],
            "--rate",
            _number(spec.rate if spec.rate is not None else 0),
            "--warmup",
            _number(spec.warmup_seconds or 0),
            "--duration",
            _number(duration),
        ]
        if spec.timeout_ms is not None:
            argv += ["--timeout-ms", str(spec.timeout_ms)]
        argv.append("--conn-csv-required")
    elif spec.mode == "idle":
        argv += ["--idle", "--duration", _number(spec.duration_seconds or 0), "--conn-csv-required"]
    else:
        argv += [
            "--rest-throughput",
            "--control-api",
            addresses["control_api"],
            "--database-url",
            addresses["database_url"],
            "--operator-token",
            addresses["operator_token"],
            "--clients",
            str(spec.clients),
            "--duration",
            _number(spec.duration_seconds or 0),
        ]
        if spec.rest_read:
            argv.append("--rest-read")
    return argv


def _image_ids(records: dict) -> dict:
    images = {}
    for name, row in records.items():
        if isinstance(row, dict) and row.get("image_id"):
            images[name] = row["image_id"]
    return images


IMAGE_SERVICES = ("control-api", "stream-gateway", "dispatcher", "device-sim")
DEVICE_SIDE = "go"


class ImagesRejected(Exception):
    pass


def parse_images(path: Path) -> tuple[bytes, list]:
    """Read images.json. The bytes are the SHA-256 input."""
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ImagesRejected(f"images.json is unreadable: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ImagesRejected(f"images.json is unreadable: {exc}") from exc
    if not isinstance(data, list):
        raise ImagesRejected("images.json is incomplete: expected a list")
    for rec in data:
        if not isinstance(rec, dict):
            raise ImagesRejected("images.json is incomplete: record is not an object")
        for key in ("service", "side", "tag", "image_id"):
            value = rec.get(key)
            if not isinstance(value, str) or value == "":
                raise ImagesRejected(f"images.json is incomplete: record is missing {key}")
    return raw, data


def images_gap(records: list, side: str) -> str | None:
    have = {(rec["service"], rec["side"]) for rec in records}
    for service in IMAGE_SERVICES:
        if (service, side) not in have:
            return f"images.json is incomplete: no {service} {side} record"
    if ("device-sim", DEVICE_SIDE) not in have:
        return f"images.json is incomplete: no device-sim {DEVICE_SIDE} record"
    return None


def reject_images(images, side: str) -> str | None:
    if images is None or (isinstance(images, str) and images.strip() == ""):
        return "images.json is required"
    try:
        _raw, records = parse_images(Path(images).expanduser())
    except ImagesRejected as exc:
        return str(exc)
    return images_gap(records, side)


def images_argument(images) -> str:
    """The path as given, resolved to an absolute path."""
    return str(Path(images).expanduser().resolve())


def images_ids_for(records: list, side: str) -> dict:
    """``{tag: image_id}`` for the records this attempt hands to the stack.

    Application services come from the attempt's side. The device simulators are the
    Go images on either side.
    """
    found = {}
    for rec in records:
        service = rec["service"]
        rec_side = rec["side"]
        if service != "device-sim" and rec_side == side:
            found[rec["tag"]] = rec["image_id"]
        elif service == "device-sim" and rec_side == DEVICE_SIDE:
            found[rec["tag"]] = rec["image_id"]
    return found


def _remember(attempt, cause: str) -> None:
    attempt.record["cause"] = cause
    fail = getattr(attempt, "fail_step", None)
    if fail is not None:
        try:
            fail("loadgen", cause, exit_code=1)
        except Exception:
            pass


def run_measure(spec: AttemptSpec, attempt, records: dict, root: Path, images_path: Path) -> int:
    root = Path(root)
    run_dir = Path(attempt.out) / "loadgen"
    run_dir.mkdir(parents=True, exist_ok=True)
    cause = ""
    code = 1
    try:
        with attempt.stage("loadgen"):
            code = _measure_body(spec, attempt, records, root, run_dir, images_path)
    except Exception as exc:
        cause = str(exc)
        attempt.record["cause"] = cause
        _remember(attempt, cause)
        code = 1
    try:
        attempt.save()
    except Exception:
        pass
    return code


def _measure_body(spec: AttemptSpec, attempt, records: dict, root: Path, run_dir: Path, images_path: Path) -> int:
    attempt.record["parameters"] = spec.parameters()
    plan_bytes = plan_file().read_bytes()
    checker_bytes = checker_file().read_bytes()
    attempt.record["plan_sha256"] = sha256_bytes(plan_bytes)
    attempt.record["checker_sha256"] = sha256_bytes(checker_bytes)
    attempt.record["pin"] = {"sched_setaffinity": list(PIN_CPUS), "rlimit_nofile": "soft=hard"}
    images_raw = Path(images_path).read_bytes()
    images_published = publishable_images(images_raw, root)
    attempt.record["images_sha256"] = sha256_bytes(images_published)
    # The attempt keeps the images.json it used, so it can be checked on its own once published.
    (Path(attempt.out) / "images.json").write_bytes(images_published)
    attempt.record["images_ids"] = images_ids_for(json.loads(images_raw), spec.side)
    attempt.record["device_side"] = DEVICE_SIDE
    jar_record = load_jar_record(root)
    attempt.record["jar"] = jar_record
    jar_path = resolve_jar(root, jar_record)
    actual = sha256_file(jar_path)
    if actual != jar_record.get("jar_sha256"):
        cause = f"jar sha256 {actual} does not match jar.json {jar_record.get('jar_sha256')}"
        _remember(attempt, cause)
        attempt.save()
        return 1
    compose = (root / "tests" / "docker" / "compose.yml").read_text(encoding="utf-8")
    addresses = build_addresses(records, parse_compose(compose))
    attempt.record["addresses"] = {
        "gateways": addresses["gateways"],
        "control_api": addresses["control_api"],
        "database_url": addresses["database_url"],
        "gateway-a": addresses["gateway-a"],
        "gateway-b": addresses["gateway-b"],
        "control-api": addresses["control-api"],
        "postgres": addresses["postgres"],
    }
    attempt.record["image_ids"] = _image_ids(records)
    argv = build_argv(spec, run_dir, root, jar_record, addresses)
    attempt.record["loadgen_argv"] = argv
    attempt.save()

    destinations = [
        (addresses["gateway-a"], f"{addresses['gateway-a']}:{addresses['grpc_port']}"),
        (addresses["gateway-b"], f"{addresses['gateway-b']}:{addresses['grpc_port']}"),
    ]
    stop = threading.Event()
    started = threading.Event()
    thread = threading.Thread(
        target=connection_sampler,
        name="frj-conn-sampler",
        args=(stop, started, run_dir, destinations),
    )
    thread.start()
    log_handle = (run_dir / "loadgen.log").open("w", encoding="utf-8")
    proc = None
    timed_out = False
    limit = wall_limit(spec)
    exit_code = None
    project = str(attempt.record.get("project") or "")
    watch = watch_services(project, records, Path(attempt.out) / "services")
    watching = False
    try:
        if not project:
            raise RuntimeError("the attempt has no compose project to watch")
        if not started.wait(5):
            raise RuntimeError("connection sampler did not start")
        watch.start()
        watching = True
        proc = spawn_loadgen(
            argv,
            cwd=str(root),
            env=os.environ.copy(),
            stdout=log_handle,
            preexec_fn=pin_loadgen,
        )
        try:
            exit_code = proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            timed_out = True
            _signal_group(proc.pid, signal.SIGTERM)
            try:
                exit_code = proc.wait(timeout=KILL_WAIT_S)
            except subprocess.TimeoutExpired:
                _signal_group(proc.pid, signal.SIGKILL)
                exit_code = proc.wait(timeout=5)
    finally:
        stop.set()
        thread.join(timeout=5)
        if thread.is_alive():
            stop.set()
            thread.join(timeout=5)
        log_handle.close()
        if watching:
            watch.stop()
    if thread.is_alive():
        _remember(attempt, "connection sampler did not stop")
        attempt.save()
        return 1

    attempt.record["loadgen_exit_code"] = exit_code
    checker = load_checker()
    service_problem = watch.error
    try:
        events, state = checker.read_service_files(Path(attempt.out) / "services")
        attempt.record["services_observed"] = checker.service_summary(events, state)
    except ValueError as exc:
        service_problem = service_problem or str(exc)
    result = checker.check_result(run_dir)
    conn_problems = []
    summary_path = run_dir / "summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        conn_problems = checker.check_connection_file(run_dir, summary)
        if summary.get("void") is True:
            attempt.record["void"] = True
            void_reason = summary.get("void_reason") or "void"
            attempt.record["cause"] = str(void_reason)
    else:
        summary = {}
    check_doc = {
        "problems": list(result.problems),
        "beyond_instrument": list(result.beyond_instrument),
        "connections": conn_problems,
    }
    (run_dir / "check.json").write_text(json.dumps(check_doc, indent=2) + "\n", encoding="utf-8")
    beyond = bool(result.beyond_instrument)
    # A run that ended before its measured window has nothing the instrument checks could apply to: its missing
    # histograms are not a saturated loadgen, so it is neither within nor beyond the instrument. Without a usable
    # summary.json that is only asserted when nothing says otherwise: a loadgen killed or crashed inside its window
    # is beyond the instrument, and one that left no trace of either is unknown.
    state, state_note = checker.measured_window_state(run_dir)
    reached = state == "reached"
    attempt.record["instrument_verdict"] = checker.instrument_verdict(state, beyond)

    causes = []
    if timed_out:
        causes.append(f"wall-clock limit exceeded ({_number(limit)}s)")
    elif exit_code not in (0, None):
        causes.append(f"loadgen exit {exit_code}")
    if summary.get("failure"):
        causes.append(f"loadgen failure: {summary['failure']}")
    if service_problem:
        causes.append(f"service watch: {service_problem}")
    if state == "not_reached":
        # The checker's other findings (missing histograms, clock checks) follow from this and stay in check.json.
        causes.append("the run ended before its measured window")
    elif not reached:
        causes.append(state_note)
    elif result.problems:
        causes.extend(result.problems)
    if summary.get("void") is True and not causes:
        causes.append(str(attempt.record.get("cause") or "void"))
    if causes:
        cause = "; ".join(causes)
        _remember(attempt, cause)
        attempt.save()
        return 1
    attempt.save()
    return 0


def execute_attempt(spec: AttemptSpec, *, measurement=None, root: Path | None = None, images=None) -> int:
    if not str(spec.label).startswith("p4-3-"):
        print(f"label {spec.label} must start with p4-3-", file=sys.stderr)
        return 2
    root = Path(root) if root is not None else repo_root()
    rejected = reject_images(images, spec.side)
    if rejected:
        print(rejected, file=sys.stderr)
        return 2
    images_path = images_argument(images)
    if measurement is None:
        kit = load_perfkit()
        if kit is None:
            print("perfkit.py is not available", file=sys.stderr)
            return 2
        measurement = kit.run_measurement
    override = None
    if spec.gateway_mem_limit_mib is not None:
        override = {"gateway_mem_limit_mib": spec.gateway_mem_limit_mib}

    def measure(attempt, records):
        return run_measure(spec, attempt, records, root, Path(images_path))

    code = measurement(
        spec.label,
        side=spec.side,
        kind="go-vs-java",
        device_side=DEVICE_SIDE,
        override_kwargs=override,
        parameters=spec.parameters(),
        images=images_path,
        root=root,
        measure=measure,
    )
    return 0 if code is None else int(code)


def load_plan() -> tuple[dict, str]:
    raw = plan_file().read_bytes()
    return json.loads(raw), sha256_bytes(raw)


def spec_from_cell(cell: dict, side: str, prefix: str) -> AttemptSpec:
    name = str(cell["name"]).replace("{side}", side)
    mode = cell["mode"]
    return AttemptSpec(
        label=prefix + name,
        side=side,
        mode=mode,
        cell=name,
        sessions=cell.get("sessions"),
        rate=cell.get("rate"),
        warmup_seconds=cell.get("warmup_seconds"),
        steady_seconds=cell.get("steady_seconds"),
        duration_seconds=cell.get("duration_seconds"),
        timeout_ms=cell.get("timeout_ms"),
        clients=cell.get("clients"),
        rest_read=bool(cell.get("rest_read")),
        gateway_mem_limit_mib=cell.get("gateway_mem_limit_mib"),
    )


def cmd_plan(side: str, prefix: str, *, measurement=None, root: Path | None = None, images=None, cells=None) -> int:
    """One attempt per plan cell for ``side``. ``cells`` (names with ``{side}`` replaced) limits the run to those
    cells, for example to repeat one cell; an earlier attempt of that cell stays published and listed."""
    if not prefix.startswith("p4-3-"):
        print(f"label prefix {prefix} must start with p4-3-", file=sys.stderr)
        return 2
    rejected = reject_images(images, side)
    if rejected:
        print(rejected, file=sys.stderr)
        return 2
    if measurement is None:
        kit = load_perfkit()
        if kit is None:
            print("perfkit.py is not available", file=sys.stderr)
            return 2
        measurement = kit.run_measurement
    plan, _digest = load_plan()
    names = [str(cell["name"]).replace("{side}", side) for cell in plan["cells"]]
    if cells:
        unknown = sorted(set(cells) - set(names))
        if unknown:
            print(f"unknown cell {unknown[0]}", file=sys.stderr)
            return 2
    rows = []
    failed = False
    for cell in plan["cells"]:
        spec = spec_from_cell(cell, side, prefix)
        if cells and spec.cell not in cells:
            continue
        try:
            code = execute_attempt(spec, measurement=measurement, root=root, images=images)
        except Exception as exc:
            print(f"{spec.label}: {exc}", file=sys.stderr)
            code = 1
        verdict = "passed" if code == 0 else "failed"
        rows.append((spec.cell, spec.label, code, verdict))
        if code != 0:
            failed = True
    print(f"{'cell':<20} {'label':<44} {'exit':>6}  verdict")
    for cell, label, code, verdict in rows:
        print(f"{cell:<20} {label:<44} {code:6d}  {verdict}")
    return 1 if failed else 0


def write_jar_record(root: Path) -> dict:
    root = Path(root)
    jar = root / "java" / "loadgen" / "target" / "loadgen.jar"
    if not jar.is_file():
        raise RuntimeError(f"missing {rel(root, jar)}")
    dep_dir = jar.parent / "dependency"
    dependencies = []
    if dep_dir.is_dir():
        for path in sorted(dep_dir.glob("*.jar")):
            dependencies.append({"jar": rel(root, path), "sha256": sha256_file(path)})
    version = subprocess.run(["java", "-version"], capture_output=True, text=True)
    version_text = version.stderr or version.stdout
    version_line = version_text.splitlines()[0] if version_text.splitlines() else ""
    fingerprint = load_labkit(root).fingerprint(root)
    record = {
        "jar": rel(root, jar),
        "jar_sha256": sha256_file(jar),
        "dependencies": dependencies,
        "jdk": version_line,
        "fingerprint": fingerprint,
    }
    path = jar_json_path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return record


def cmd_build(root: Path | None = None) -> int:
    root = Path(root) if root is not None else repo_root()
    mvn = root / "java" / "scripts" / "mvn"
    proc = subprocess.run(
        [str(mvn), "-B", "-q", "-pl", "loadgen", "-am", "package", "-DskipTests"],
        cwd=str(root),
    )
    if proc.returncode != 0:
        return proc.returncode
    write_jar_record(root)
    return 0


def _ledger_dirs(prefix: str, root: Path, ledger_path: Path | None) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []
    seen: set[str] = set()
    perf = Path(root) / "build" / "perf"
    if perf.is_dir():
        for child in sorted(perf.iterdir()):
            if child.is_dir() and child.name.startswith(prefix) and (child / "run.json").is_file():
                found.append((child.name, child))
                seen.add(child.name)
    if ledger_path is not None and Path(ledger_path).is_file():
        for line in Path(ledger_path).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            label = rec.get("label") or ""
            if not label.startswith(prefix) or label in seen:
                continue
            out = rec.get("out")
            if not out:
                continue
            path = Path(out)
            if not path.is_absolute():
                path = Path(root) / path
            if path.is_dir() and (path / "run.json").is_file():
                found.append((label, path))
                seen.add(label)
    return found


def recorded_fingerprint(source: Path):
    """The code fingerprint an attempt directory's run.json (or result.json) records, or None."""
    for name in ("run.json", "result.json"):
        path = Path(source) / name
        if path.is_file():
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return None
            value = record.get("fingerprint") if isinstance(record, dict) else None
            return value if isinstance(value, str) and value else None
    return None


def publish_target(dest: Path, label: str, fingerprint, current: str) -> Path:
    """``runs/<label>`` for an attempt on the current code, ``superseded/<label>`` otherwise."""
    if fingerprint is not None and fingerprint == current:
        return Path(dest) / "runs" / label
    return Path(dest) / "superseded" / label


def publish_prefix(
    prefix: str,
    dest,
    root,
    *,
    ledger_path: Path | None = None,
    run=None,
    images=None,
    current_fingerprint: str | None = None,
) -> int:
    """Publish every attempt with this prefix, then copy the check files and write README.md.

    ``current_fingerprint`` defaults to the worktree's code fingerprint. Attempts that record
    another fingerprint (or none) are published under ``superseded/``; a stale copy of the same
    label under ``runs/`` is removed after its superseded copy is written.
    """
    root = Path(root)
    dest = Path(dest)
    if images is None or (isinstance(images, str) and images.strip() == ""):
        print("images.json is required", file=sys.stderr)
        return 2
    images_path = Path(images).expanduser()
    try:
        images_raw = images_path.read_bytes()
    except OSError as exc:
        print(f"images.json is unreadable: {exc}", file=sys.stderr)
        return 2
    published = publishable_images(images_raw, root)
    try:
        images_doc = json.loads(published)
    except json.JSONDecodeError as exc:
        print(f"images.json is unreadable: {exc}", file=sys.stderr)
        return 2
    import evidence_check

    if evidence_check.absolute_path_value(images_doc):
        print("images.json contains an absolute path", file=sys.stderr)
        return 2
    if run is None:
        run = subprocess.run
    if current_fingerprint is None:
        current_fingerprint = load_labkit(root).fingerprint(root)
    failed = 0
    for label, source in _ledger_dirs(prefix, root, ledger_path):
        target = publish_target(dest, label, recorded_fingerprint(source), current_fingerprint)
        proc = run(
            [
                sys.executable,
                str(root / "java" / "scripts" / "lab-run"),
                "publish",
                "--from",
                str(source),
                "--to",
                str(target),
            ]
        )
        code = proc.returncode if hasattr(proc, "returncode") else int(proc)
        if code != 0:
            failed += 1
            continue
        stale = dest / "runs" / label
        if target.parent.name == "superseded" and stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(checker_file(), dest / "checker.py")
    shutil.copyfile(plan_file(), dest / "plan.json")
    shutil.copyfile(HERE / "evidence_check.py", dest / "check.py")
    (dest / "images.json").write_bytes(published)
    jar = jar_json_path(root)
    if jar.is_file():
        shutil.copyfile(jar, dest / "jar.json")

    _problems, model = evidence_check.inspect(dest)
    (dest / "README.md").write_bytes(evidence_check.tables.render(model).encode("utf-8"))
    return 1 if failed else 0


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--side", required=True, choices=("go", "java"))
    parser.add_argument("--label", required=True)
    parser.add_argument("--gateway-mem-limit-mib", type=int, default=None)


def _add_images(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--images", required=True, metavar="PATH", help="images.json from the stack image builder")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="run", description="Loadgen self-test runner")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build", help="package the loadgen and write build/loadgen-selftest/jar.json")

    open_p = sub.add_parser("open", help="one open-loop attempt")
    _add_common(open_p)
    open_p.add_argument("--sessions", type=int, required=True)
    open_p.add_argument("--rate", type=float, required=True)
    open_p.add_argument("--warmup", type=float, required=True)
    open_p.add_argument("--steady", type=float, required=True)
    open_p.add_argument("--timeout-ms", type=int, default=None)
    _add_images(open_p)

    idle_p = sub.add_parser("idle", help="one idle attempt")
    _add_common(idle_p)
    idle_p.add_argument("--sessions", type=int, required=True)
    idle_p.add_argument("--duration", type=float, required=True)
    _add_images(idle_p)

    rest_p = sub.add_parser("rest", help="one REST throughput attempt")
    rest_p.add_argument("--side", required=True, choices=("go", "java"))
    rest_p.add_argument("--label", required=True)
    rest_p.add_argument("--clients", type=int, required=True)
    rest_p.add_argument("--duration", type=float, required=True)
    rest_p.add_argument("--rest-read", action="store_true")
    _add_images(rest_p)

    plan_p = sub.add_parser("plan", help="every self-test cell for one side")
    plan_p.add_argument("--side", required=True, choices=("go", "java"))
    plan_p.add_argument("--label-prefix", required=True)
    plan_p.add_argument("--cell", action="append", default=None, help="run only this cell (repeatable)")
    _add_images(plan_p)

    publish_p = sub.add_parser("publish", help="publish attempts and write the evidence README")
    publish_p.add_argument("--prefix", required=True)
    publish_p.add_argument("--to", required=True)
    _add_images(publish_p)

    args = parser.parse_args(argv)
    if args.cmd == "build":
        return cmd_build(repo_root())
    if args.cmd == "plan":
        return cmd_plan(args.side, args.label_prefix, images=args.images, cells=args.cell)
    if args.cmd == "publish":
        return publish_main(["--prefix", args.prefix, "--to", args.to, "--images", args.images])
    if args.cmd == "open":
        spec = AttemptSpec(
            label=args.label,
            side=args.side,
            mode="open",
            cell=None,
            sessions=args.sessions,
            rate=args.rate,
            warmup_seconds=args.warmup,
            steady_seconds=args.steady,
            timeout_ms=args.timeout_ms,
            gateway_mem_limit_mib=args.gateway_mem_limit_mib,
        )
    elif args.cmd == "idle":
        spec = AttemptSpec(
            label=args.label,
            side=args.side,
            mode="idle",
            cell=None,
            sessions=args.sessions,
            duration_seconds=args.duration,
            gateway_mem_limit_mib=args.gateway_mem_limit_mib,
        )
    else:
        spec = AttemptSpec(
            label=args.label,
            side=args.side,
            mode="rest",
            cell=None,
            clients=args.clients,
            sessions=args.clients,
            duration_seconds=args.duration,
            rest_read=args.rest_read,
        )
    return execute_attempt(spec, images=args.images)


def publish_main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="publish")
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--to", required=True)
    parser.add_argument("--root", default=None)
    _add_images(parser)
    args = parser.parse_args(argv)
    root = Path(args.root) if args.root else repo_root()
    ledger = None
    try:
        ledger = load_labkit(root).default_ledger()
    except Exception:
        ledger = None
    return publish_prefix(args.prefix, args.to, root, ledger_path=ledger, images=args.images)


if __name__ == "__main__":
    sys.exit(main())
