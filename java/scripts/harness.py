"""Shared helpers for the phase-2 harness scripts.

Exit codes used by those scripts: 0 the checked thing passed, 1 it failed, 2 the harness or setup failed.
Docker resources are named frj-<label>-* and removed on every exit path. Host binds stay off the reserved ports.
"""
import contextlib
import errno
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import select
import signal
import socket
import subprocess
import threading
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


def _start_ticks(pid):
    """starttime from /proc/<pid>/stat (clock ticks after boot), or None when it cannot be read."""
    try:
        with open(f"/proc/{pid}/stat") as handle:
            fields = handle.read().rsplit(")", 1)[1].split()
        return fields[19]
    except (OSError, IndexError):
        return None


def _still_same(pid, start_ticks):
    """Require a live process and positive identification before signalling it again."""
    return start_ticks is not None and _running(pid) and _start_ticks(pid) == start_ticks


def terminate_on_signals():
    """Turn SIGTERM and SIGHUP into SystemExit(128 + signum) so finally blocks still remove frj-<label>-*
    and stop child process groups when a runner or a terminal stops the script."""
    def _exit(signum, frame):
        raise SystemExit(128 + signum)
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, _exit)


@contextlib.contextmanager
def registering_child():
    """Deliver termination after Popen and its owner's registration. Children keep their normal signal mask."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    pending = []
    previous = {}
    try:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            handler = signal.getsignal(sig)
            if handler != signal.SIG_IGN:
                previous[sig] = signal.signal(sig, lambda signum, frame: pending.append(signum))
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        if pending:
            signal.raise_signal(pending[0])


def kill_group(pgid, sig):
    """Signal a process group whose leader we started with start_new_session; never falls back to a bare pid."""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass


def _pin_process(pid, handles):
    """Hold a Linux process identity across the grace period, including after its numeric PID becomes reusable."""
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return None
    handles.callback(os.close, fd)
    return fd


def _pidfd_running(fd):
    if fd is None:
        return False
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    return not poll.poll(0)


def _in_group(pid, pgid):
    try:
        return os.getpgid(pid) == pgid
    except ProcessLookupError:
        return False


def _group_members(pgid):
    with os.scandir("/proc") as entries:
        return [int(e.name) for e in entries if e.name.isdecimal() and _in_group(int(e.name), pgid)]


# linux/pidfd.h. A group probe through the leader's pidfd addresses the original
# kernel process group even after its leader is reaped and its number is reused.
_PIDFD_SIGNAL_PROCESS_GROUP = 1 << 2
_READ_CURRENT_START = object()


class _ChildGroup:
    """The process group a child led, pinned by a pidfd opened before it can be reaped."""

    def __init__(self, pid, sid, fd, start):
        self.pid = pid
        self.sid = sid
        self.start = start
        self._fd = fd

    def close(self):
        fd = self._fd
        self._fd = None
        if fd is not None:
            os.close(fd)

    def signal(self, sig):
        signal_child_group(self._fd, self.pid, self.sid, sig, self.start)


@contextlib.contextmanager
def child_group(pid):
    """Pin pid's process group before a wait can reap it, and close the pidfd on every path.

    A child started with start_new_session leads the group, so the group's id is pid.
    The pidfd keeps naming the original group (its struct pid) after the leader is
    reaped; it does not reserve the number. The leader's start time is read here, while
    the child is not yet reaped, so the numeric fallback can tell the leader from a reuser.
    """
    pid = int(pid)
    fd = None
    group = None
    try:
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            fd = None
        # Popen returns only after setsid and exec, so a live child's session is already its own.
        # A child that is gone keeps pid, which is the session start_new_session gives it.
        try:
            sid = os.getsid(pid)
        except OSError:
            sid = pid
        group = _ChildGroup(pid, sid, fd, _start_ticks(pid))
        fd = None
        yield group
    finally:
        if group is not None:
            group.close()
        elif fd is not None:
            os.close(fd)


def signal_child_group(fd, pgid, sid, sig, leader_start):
    """Signal the group the child led.

    PIDFD_SIGNAL_PROCESS_GROUP addresses the original group, including after the
    leader is reaped, and never a group that later reused the number. A kernel
    that rejects the flag (EINVAL), or a child whose pidfd could not be opened,
    may use the number only when no other process holds it as its pid and a live
    member of that group still has the child's session. Any other error is
    ignored, as kill_group ignores it, and is not reported as a failure.
    """
    if fd is not None:
        try:
            signal.pidfd_send_signal(fd, sig, None, _PIDFD_SIGNAL_PROCESS_GROUP)
            return
        except OSError as exc:
            if exc.errno != errno.EINVAL:
                return
    if _number_not_reused(pgid, leader_start) and _live_session_member(pgid, sid):
        kill_group(pgid, sig)


def _number_not_reused(pgid, leader_start):
    """No process other than the leader holds pgid as its pid.

    A pid number is not handed out again while any process still uses it as a
    process group or session id. So a task at /proc/<pgid> that is not the leader
    (a different start time) means the original group is already empty and the
    number names someone else's group. An unreadable leader start time is treated
    the same way. With no task at that number the /proc scan is the only check.
    """
    current = _start_ticks(pgid)
    if current is None:
        return True
    return leader_start is not None and current == leader_start


def _live_session_member(pgid, sid):
    """A live member of pgid whose session is the child's, found by a /proc scan of numbers.

    Unlike stop_pid's witnesses, the member is not pinned by a pidfd beforehand."""
    for member in _group_members(pgid):
        if not _running(member):
            continue
        try:
            if os.getsid(member) == sid:
                return True
        except ProcessLookupError:
            continue
    return False


def stop_pid(pid, grace=10.0, *, expected_start=_READ_CURRENT_START, child=None):
    """Stop the launch's group and known descendants using identity-checked process handles."""
    pid = int(pid)
    # A Popen retained by its sole waiter reserves the child's PID until wait/reap,
    # even if the child has exited. A PID read from disk needs the saved start time.
    if child is not None:
        if child.pid != pid or child.returncode is not None:
            return
    else:
        if expected_start is _READ_CURRENT_START:
            expected_start = _start_ticks(pid)
        if expected_start is None or not _running(pid):
            return
    with contextlib.ExitStack() as handles:
        root_fd = _pin_process(pid, handles)
        if root_fd is None:
            return
        pinned = {pid: root_fd}
        born = {pid: expected_start}

        def surviving(p):
            if p == pid and child is not None:
                return _pidfd_running(root_fd)
            return _still_same(p, born[p]) and _pidfd_running(pinned[p])

        group_leader = _in_group(pid, pid)
        if child is None and not surviving(pid):
            return

        group_seen = {(pid, _start_ticks(pid))}

        def collect(candidates, is_member, anchored, seen):
            # Check membership after opening the handle, then verify the source of
            # that membership is still the original parent or process group.
            # Returns whether the scan listed any process identity not seen before,
            # pinned or not: one that exited before it could be pinned may have
            # forked first, so only a scan with nothing new proves the group quiet.
            found = False
            for child in candidates:
                if child in pinned and _pidfd_running(pinned[child]):
                    continue
                identity = (child, _start_ticks(child))
                if identity in seen:
                    continue
                seen.add(identity)
                found = True
                with contextlib.ExitStack() as candidate:
                    fd = _pin_process(child, candidate)
                    if _pidfd_running(fd) and is_member(child) and anchored():
                        pinned[child] = fd
                        born[child] = _start_ticks(child)
                        seen.add((child, born[child]))
                        handles.enter_context(candidate.pop_all())
            return found

        def collect_tree(parent):
            if surviving(parent):
                collect(descendants(parent), lambda p: p in descendants(parent), lambda: surviving(parent), set())

        def original_group():
            try:
                signal.pidfd_send_signal(root_fd, 0, None, _PIDFD_SIGNAL_PROCESS_GROUP)
                return True
            except ProcessLookupError:
                return False
            except OSError as exc:
                if exc.errno != errno.EINVAL:
                    raise
                # Older kernels lack the group probe. A verified live member
                # of this launch's session still reserves its leader's number.
                for member in pinned:
                    try:
                        if os.getsid(member) == pid and surviving(member):
                            return True
                    except ProcessLookupError:
                        continue
                raise RuntimeError("cannot confirm the identity of the remaining process group") from exc

        def collect_group():
            if group_leader:
                return collect(_group_members(pid), lambda p: _in_group(p, pid), original_group, group_seen)
            return False

        def send(p, sig):
            try:
                signal.pidfd_send_signal(pinned[p], sig)
            except ProcessLookupError:
                pass

        collect_tree(pid)
        collect_group()
        for p in pinned:
            if surviving(p):
                send(p, signal.SIGTERM)

        deadline = time.monotonic() + grace
        while time.monotonic() < deadline:
            if not any(surviving(p) for p in pinned):
                if not collect_group():
                    return
            time.sleep(0.05)

        for parent in list(pinned):
            collect_tree(parent)
        deadline = time.monotonic() + 5
        while True:
            # A member can fork on TERM, exit and leave an orphan in the group.
            # Rescan after escalation too, in case it forked while signals went out.
            collect_group()
            alive = [p for p in pinned if surviving(p)]
            if not alive:
                # The last known parent may have forked *after* the scan above.
                # Scan from this quiescent point. Any process the scan lists for
                # the first time, even one that exited before it was pinned,
                # warrants another generation check.
                if not collect_group():
                    return
            for p in alive:
                send(p, signal.SIGKILL)
            if time.monotonic() >= deadline:
                raise TimeoutError("processes still running after escalation")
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
