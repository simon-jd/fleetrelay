"""Shared helpers for the phase-2 harness scripts.

Exit codes used by those scripts: 0 the checked thing passed, 1 it failed, 2 the harness or setup failed.
Docker resources are named frj-<label>-* and removed on every exit path. Host binds stay off the reserved ports.
"""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import signal
import socket
import subprocess
import time
import urllib.error
import urllib.request

REPO = pathlib.Path(__file__).resolve().parents[2]
SERVICES = ["control-api", "dispatcher", "stream-gateway", "device-sim"]
LAUNCHERS = SERVICES + ["wsprobe"]
POSTGRES_IMAGE = "postgres:17.6-alpine"
FORBIDDEN_PORTS = {8080, 8081, 8082, 8083, 9090, 3001}
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
GO_DEFAULTS_DROPPED = (
    "INTERNAL_SHARED_TOKEN",
    "DEV_OPERATOR_TOKEN",
    "DEV_VIEWER_TOKEN",
    "GATEWAY_ID",
    "DEVICE_ID",
    "ADAPTER_DELAY_MS",
    "DROP_FIRST_ACK",
)


def require_label(label):
    if not label or not LABEL_RE.match(label):
        raise SystemExit(f"harness: label must match {LABEL_RE.pattern}, got {label!r}")
    return label


def prefix(label):
    return f"frj-{label}"


def name_matches(resource, label):
    base = prefix(label)
    return resource == base or resource.startswith(base + "-")


def docker(*args, timeout=180):
    return subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)


def _rows(proc):
    if proc.returncode != 0:
        return []
    rows = []
    for line in proc.stdout.splitlines():
        ident, _, name = line.partition(" ")
        ident, name = ident.strip(), name.strip()
        if ident and name:
            rows.append((ident, name))
    return rows


def cleanup(label):
    """Remove containers and networks whose names are frj-<label> or frj-<label>-*."""
    require_label(label)
    listed = docker("ps", "-a", "--format", "{{.ID}} {{.Names}}", timeout=60)
    ids = [ident for ident, name in _rows(listed) if name_matches(name, label)]
    if ids:
        docker("rm", "-fv", *ids, timeout=120)
    nets = docker("network", "ls", "--format", "{{.ID}} {{.Name}}", timeout=60)
    for ident, name in _rows(nets):
        if name_matches(name, label):
            docker("network", "rm", ident, timeout=60)


def pid_alive(pid):
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def descendants(pid):
    """Every descendant of pid, read from /proc/<pid>/task/*/children (and recursively) before anything is signalled.

    A child that outlives its parent is re-parented, so it must be collected while the parent still lists it.
    """
    found = []
    stack = [int(pid)]
    while stack:
        current = stack.pop()
        try:
            tasks = os.listdir(f"/proc/{current}/task")
        except OSError:
            continue
        for task in tasks:
            try:
                with open(f"/proc/{current}/task/{task}/children") as handle:
                    children = handle.read().split()
            except OSError:
                continue
            for token in children:
                child = int(token)
                if child != int(pid) and child not in found:
                    found.append(child)
                    stack.append(child)
    return found


def _running(pid):
    """Alive and not a zombie (a zombie has exited; only its parent's wait is missing)."""
    if not pid_alive(pid):
        return False
    try:
        with open(f"/proc/{pid}/stat") as handle:
            state = handle.read().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return pid_alive(pid)
    return state not in ("Z", "X")


def _signal_tree(pid, sig, tree=None):
    """Signal the process group of pid and every process of the tree (pid and its descendants, collected first).

    killpg alone misses descendants that left the group (setsid, setpgid) and fails when pid leads no group; the
    explicit list reaches them as well.
    """
    pid = int(pid)
    tree = [pid] + descendants(pid) if tree is None else list(tree)
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    for target in tree:
        try:
            os.kill(target, sig)
        except (ProcessLookupError, PermissionError):
            pass
    return tree


def terminate_on_signals():
    """Turn SIGTERM and SIGHUP into SystemExit(128 + signum) so finally blocks still remove frj-<label>-*
    and stop child process groups when a runner or a terminal stops the script."""
    def _exit(signum, frame):
        raise SystemExit(128 + signum)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _exit)


def kill_group(pgid, sig):
    """Signal a process group whose leader we started with start_new_session; never falls back to a bare pid."""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def stop_pid(pid, grace=10.0):
    """SIGTERM the process group and every descendant, then SIGKILL whatever of that tree still runs after grace
    seconds. The tree is collected before the first signal, so a child that survives its parent is still stopped."""
    pid = int(pid)
    if not _running(pid):
        return
    tree = [pid] + descendants(pid)
    _signal_tree(pid, signal.SIGTERM, tree)
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        if not any(_running(p) for p in tree):
            return
        time.sleep(0.05)
    tree += [p for p in descendants(pid) if p not in tree]
    _signal_tree(pid, signal.SIGKILL, tree)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and any(_running(p) for p in tree):
        time.sleep(0.05)


def _spec_version(java_bin):
    proc = subprocess.run([java_bin, "-XshowSettings:properties", "-version"], capture_output=True, text=True)
    for line in (proc.stdout + proc.stderr).splitlines():
        if "java.specification.version" in line and "=" in line:
            return line.split("=", 1)[1].strip()
    return ""


def _home_ok(home):
    if not home:
        return False
    java_bin = pathlib.Path(home) / "bin" / "java"
    if not os.access(java_bin, os.X_OK):
        return False
    spec = _spec_version(str(java_bin))
    try:
        return int(spec.split(".", 1)[0]) >= 25
    except ValueError:
        return False


def resolve_java():
    """Absolute java binary for a JDK >= 25, chosen the way java/scripts/mvn chooses it."""
    home = os.environ.get("JAVA_HOME", "")
    if _home_ok(home):
        return str(pathlib.Path(home) / "bin" / "java")
    proc = subprocess.run(["java", "-XshowSettings:properties", "-version"], capture_output=True, text=True)
    candidate = ""
    for line in (proc.stdout + proc.stderr).splitlines():
        if "java.home" in line and "=" in line:
            candidate = line.split("=", 1)[1].strip()
            break
    if not _home_ok(candidate):
        raise SystemExit("harness: no JDK >= 25 found (JAVA_HOME=%s)" % (home or "unset"))
    return str(pathlib.Path(candidate) / "bin" / "java")


def git_sha():
    proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(proc.stderr.strip() or "git rev-parse HEAD failed")
    return proc.stdout.strip()


def go_version():
    proc = subprocess.run(["go", "version"], capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(proc.stderr.strip() or "go version failed")
    return proc.stdout.strip()


def java_version_line():
    proc = subprocess.run([resolve_java(), "-version"], capture_output=True, text=True)
    text = (proc.stderr or proc.stdout).strip()
    return text.splitlines()[0] if text else ""


def free_port():
    for _ in range(64):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in FORBIDDEN_PORTS:
            return port
    raise SystemExit("harness: no ephemeral port outside the reserved set")


def wait_http(url, timeout_s, opener=None):
    open_url = opener or urllib.request.urlopen
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with open_url(url, timeout=1) as response:
                if getattr(response, "status", None) == 200 or getattr(response, "code", None) == 200:
                    return True
        except (OSError, urllib.error.URLError):
            pass
        time.sleep(0.25)
    return False


def redis_image_from(text):
    in_redis = False
    for raw in text.split("\n"):
        line = raw.rstrip()
        if line == "  redis:":
            in_redis = True
            continue
        if not in_redis:
            continue
        if line.startswith("  ") and not line.startswith("   "):
            break
        trimmed = line.strip()
        if trimmed.startswith("image:"):
            image = trimmed[len("image:"):].strip()
            if not image or image[0] in "$\"'":
                raise SystemExit(f"harness: unsupported redis image line: {trimmed}")
            return image
    raise SystemExit("harness: redis image not found in compose")


def redis_image(root=None):
    root = pathlib.Path(root) if root else REPO
    return redis_image_from((root / "tests/integration/compose.yml").read_text())


def parse_java_list(text):
    """none, all, or a comma list of the four services. Returns the services that must be Java launchers."""
    text = (text or "").strip()
    if text == "none":
        return []
    if text == "all":
        return list(SERVICES)
    parts = [part.strip() for part in text.split(",") if part.strip()]
    unknown = [part for part in parts if part not in SERVICES]
    if not parts or unknown:
        raise SystemExit(f"harness: --java must be none, all, or a comma list of {SERVICES}, got {text!r}")
    return parts


def parse_services(text):
    if text is None or text.strip() == "":
        return list(SERVICES)
    parts = [part.strip() for part in text.split(",") if part.strip()]
    unknown = [part for part in parts if part not in SERVICES]
    if not parts or unknown:
        raise SystemExit(f"harness: --services must list {SERVICES}, got {text!r}")
    return parts


def published_port(container, container_port):
    proc = docker("port", container, f"{container_port}/tcp")
    if proc.returncode != 0:
        return None
    for line in proc.stdout.splitlines():
        line = line.strip()
        if ":" in line:
            return line.rsplit(":", 1)[1]
    return None


def wait_exec(container, args, timeout_s=60):
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        proc = docker("exec", container, *args, timeout=20)
        if proc.returncode == 0:
            return True
        time.sleep(0.3)
    return False


def write_json(path, payload):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n")


def load_script(name):
    path = pathlib.Path(__file__).resolve().parent / name
    loader = importlib.machinery.SourceFileLoader(name.replace("-", "_"), str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def go_env_without_defaults(base=None):
    """Child environment whose unset token and id variables fall through to the Go defaults."""
    env = dict(os.environ if base is None else base)
    for key in GO_DEFAULTS_DROPPED:
        env.pop(key, None)
    return env
