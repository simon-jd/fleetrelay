"""Shared pieces of the phase-3 runners: lab-run, lab-failover, console-e2e, runtime-matrix, service-image-check.

- Host lock: an exclusive flock on /tmp/frj-docker-lab.lock (--lock PATH or FRJ_LAB_LOCK), waited for at most
  --lock-timeout seconds, held until cleanup and the residual check are done.
- Attempts: every run writes its own directory and refuses one that already holds run.json or result.json. The file
  is written with verdict "incomplete" before anything is built or started and rewritten at the end. A failed step is
  recorded (step, error, output file) as soon as it fails. SIGINT, SIGTERM and SIGHUP rewrite the file and append the
  ledger end line first, then the runner cleans up; the verdict becomes "interrupted" only when no step has failed.
- Attempt ledger: one JSON line when an attempt starts and one when it ends, appended under an flock on the ledger.
  The default ledger is .local/state/frj-docker-lab/attempts.jsonl in the home directory of the password database
  (not $HOME). Labels starting with p3- use only the default ledger, are unique in it, and keep their output under
  build/<runner>/. Labels starting with p4- follow the same ledger rules and keep their output under build/perf/.
  Labels starting with p5-, p6- or p7- (phases 5 to 7) follow the same ledger rules and keep their output under
  build/perf/ whichever runner makes them (a phase-5 lab-run included). manifest_required(label) is the one rule that
  says which of those labels must run inside a quiet window's manifest (FRJ_PERF_MANIFEST); phase-4 labels keep the
  list in java/perf/perfkit.py.
- Code fingerprint: SHA-256 over the sorted lines "<path> <SHA-256 of the file>" for every file git lists
  (cached, others, exclude-standard) except docs/ and the root README.md; deleted files are skipped.
- Compose cleanup and residual check by the com.docker.compose.project label; image provenance by docker inspect.
- publish: copy an attempt directory for committing, without links, executables, jars, local paths or local names.

Exit codes of the runners: 0 pass, 1 the checked thing failed, 2 harness or setup error. An attempt that handles a
signal also exits 2: its file names the signal and says "interrupted" when no step failed; a failed attempt keeps its
verdict and failure record. The process exit code, the run file's exit_code and the ledger end line's exit code are
the same on every path. Anything left of the run's project after cleanup exits 2 and records exit code 2, whatever the
verdict. The ledger is only appended to: the end line written at a signal already says 2, so residue found by the
cleanup that follows never needs a second or a changed end line.
"""
import contextlib
import datetime as dt
import errno
import fcntl
import hashlib
import json
import os
import pathlib
import pwd
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

import harness

DEFAULT_LOCK = "/tmp/frj-docker-lab.lock"
LEDGER_RELATIVE = pathlib.Path(".local/state/frj-docker-lab/attempts.jsonl")
LATER_PHASES = ("p5-", "p6-", "p7-")
RESERVED = ("p3-", "p4-") + LATER_PHASES
# Kinds of phase-5..7 label that run without a quiet window's manifest: p<phase>-<package>-cal-... is an A/A
# calibration, p<phase>-<package>-st-... a self-test of a tooling or code package.
MANIFEST_EXEMPT_KINDS = ("cal", "st")
# The measuring packages of phase 5 (P5-6 to P5-11, PLAN-P5): their self-test infix exempts nothing, so a counted
# phase-5 measurement cannot run without the quiet window's manifest under a -st- label. Phases 6 and 7 are not
# planned yet; their measuring packages' evidence checks refuse -st- labels (docs/java-port/phase5/P5-1.md).
MEASURING_PACKAGES = {"5": frozenset(range(6, 12))}
LATER_LABEL = re.compile(r"^p([5-7])-([1-9][0-9]*)-([a-z0-9]+)-")
RESULT_FILE = {
    "lab-run": "run.json",
    "lab-failover": "run.json",
    "console-e2e": "run.json",
    "runtime-matrix": "result.json",
    "service-image-check": "result.json",
    "perf": "run.json",
}
RUNNERS = tuple(RESULT_FILE)
RUN_FILES = ("run.json", "result.json")
INCOMPLETE = "incomplete"
INTERRUPTED = "interrupted"
PASSED = "passed"
FAILED = "failed"
ERROR = "error"


class SetupError(Exception):
    """Harness or setup problem: exit 2."""


class CheckFailed(Exception):
    """The checked thing failed: exit 1."""


class Interrupted(BaseException):
    """Raised once from the signal handler; BaseException so ordinary except clauses do not swallow it."""

    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


def utc_now():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def write_json(path, payload):
    """Write through a temporary file and rename, so a reader never sees half a file."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w") as handle:
        handle.write(json.dumps(payload, indent=2, sort_keys=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


# --- host lock --------------------------------------------------------------------------------------------------

def lock_path(cli_value, env=None):
    env = os.environ if env is None else env
    return pathlib.Path(cli_value or env.get("FRJ_LAB_LOCK") or DEFAULT_LOCK)


@contextlib.contextmanager
def host_lock(path, timeout_s, poll_s=0.2, sleeper=time.sleep, clock=time.monotonic):
    """Exclusive flock on path, waited for at most timeout_s seconds; SetupError after that."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        deadline = clock() + max(0.0, float(timeout_s))
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                    raise SetupError(f"host lock {path}: {exc}") from exc
            if clock() >= deadline:
                raise SetupError(f"host lock {path} still held after {timeout_s} s")
            sleeper(poll_s)
        yield handle
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()


# --- ledger -----------------------------------------------------------------------------------------------------

def default_ledger():
    """The default ledger in the home directory the password database gives; a changed HOME does not move it."""
    return pathlib.Path(pwd.getpwuid(os.getuid()).pw_dir) / LEDGER_RELATIVE


def reserved(label):
    return label.startswith(RESERVED)


def reserved_prefix(label):
    """The reserved prefix of label (p3- to p7-), or None."""
    for prefix in RESERVED:
        if label.startswith(prefix):
            return prefix
    return None


def resolve_ledger(label, cli_ledger=None, env=None):
    """The ledger an attempt (or, for evidence-complete, a prefix) uses. p3- to p7- labels take only the default one."""
    env = os.environ if env is None else env
    env_ledger = env.get("FRJ_LAB_LEDGER")
    prefix = reserved_prefix(label)
    if prefix:
        if cli_ledger:
            raise SetupError(f"labels starting with {prefix} use the default ledger; --ledger is refused")
        if env_ledger:
            raise SetupError(f"labels starting with {prefix} use the default ledger; FRJ_LAB_LEDGER is refused")
        return default_ledger()
    if cli_ledger:
        return pathlib.Path(cli_ledger)
    if env_ledger:
        return pathlib.Path(env_ledger)
    return default_ledger()


def read_ledger(path, missing_ok=True):
    """Every JSON line of the ledger. A missing ledger is empty when missing_ok, a SetupError otherwise."""
    path = pathlib.Path(path)
    try:
        text = path.read_text()
    except FileNotFoundError:
        if missing_ok:
            return []
        raise SetupError(f"ledger {path} is missing")
    except OSError as exc:
        raise SetupError(f"ledger {path} is unreadable: {exc}")
    records = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except ValueError as exc:
            raise SetupError(f"ledger {path} line {number} is not JSON: {exc}")
    return records


@contextlib.contextmanager
def _locked_ledger(path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield handle
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _append_line(handle, record):
    handle.seek(0, os.SEEK_END)
    handle.write(json.dumps(record, sort_keys=True) + "\n")
    handle.flush()
    os.fsync(handle.fileno())


def ledger_start(path, record):
    """Append a start line; for a p3- to p7- label refuse (SetupError) a label the ledger already holds.

    One lock covers both."""
    with _locked_ledger(path) as handle:
        if reserved(record["label"]):
            handle.seek(0)
            for line in handle.read().splitlines():
                try:
                    if json.loads(line).get("label") == record["label"]:
                        raise SetupError(f"label {record['label']} is already in the ledger {path}")
                except ValueError:
                    raise SetupError(f"ledger {path} holds a line that is not JSON")
        _append_line(handle, record)


def ledger_end(path, record):
    with _locked_ledger(path) as handle:
        _append_line(handle, record)


def label_in_ledger(path, label):
    return any(r.get("label") == label for r in read_ledger(path))


def attempt_lines(records, runner, label, start):
    return [r for r in records if r.get("runner") == runner and r.get("label") == label and r.get("start") == start]


# --- fingerprint ------------------------------------------------------------------------------------------------

def fingerprint_paths(root):
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
    )
    if proc.returncode != 0:
        raise SetupError("git ls-files failed: " + proc.stderr.decode(errors="replace").strip())
    names = {name.decode("utf-8", "surrogateescape") for name in proc.stdout.split(b"\0") if name}
    return sorted(name for name in names if not (name.startswith("docs/") or name == "README.md"))


def fingerprint(root):
    """SHA-256 over the sorted "<path> <sha256>" lines; files deleted in the worktree are skipped."""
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


def git_head(root):
    proc = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True)
    if proc.returncode != 0:
        raise SetupError("git rev-parse HEAD failed: " + proc.stderr.strip())
    return proc.stdout.strip()


def git_status(root):
    proc = subprocess.run(["git", "-C", str(root), "status", "--porcelain"], capture_output=True, text=True)
    if proc.returncode != 0:
        raise SetupError("git status failed: " + proc.stderr.strip())
    return proc.stdout


# --- attempts ---------------------------------------------------------------------------------------------------

def rel(root, path):
    """A path inside the repository relative to its root; anything else as given."""
    path = pathlib.Path(path)
    try:
        return str(path.resolve().relative_to(pathlib.Path(root).resolve()))
    except ValueError:
        return str(path)


def later_phase(label):
    """True for a label of phases 5 to 7 (p5-, p6-, p7-)."""
    return str(label).startswith(LATER_PHASES)


def manifest_required(label):
    """Whether an attempt with this label must run with a quiet window's manifest (FRJ_PERF_MANIFEST).

    One rule for every phase-5, phase-6 and phase-7 label, so that later packages never edit it: a label starting
    with p5-, p6- or p7- requires the manifest unless it has the form p<phase>-<package>-cal-<rest> (an A/A
    calibration) or p<phase>-<package>-st-<rest> (a self-test of a tooling or code package; the -st- form exempts
    no phase-5 measuring package, P5-6 to P5-11, MEASURING_PACKAGES). Every other p5-, p6- or p7- label, a malformed
    one included, requires it. Labels of phases 3 and 4 return False here: phase 4 keeps its own list
    (java/perf/perfkit.py COUNTED_LABEL_PREFIXES)."""
    label = str(label)
    if not later_phase(label):
        return False
    match = LATER_LABEL.match(label)
    if not match or match.group(3) not in MANIFEST_EXEMPT_KINDS:
        return True
    if match.group(3) == "st" and int(match.group(2)) in MEASURING_PACKAGES.get(match.group(1), ()):
        return True
    return False


def default_out(root, runner, label):
    """build/<runner>/<label>; build/perf/<label> for a phase-5, -6 or -7 label, whichever runner makes it."""
    if later_phase(label):
        return pathlib.Path(root) / "build" / "perf" / label
    return pathlib.Path(root) / "build" / runner / label


def check_out_dir(root, runner, label, out):
    """Refuse (SetupError) a directory that already holds a run, a p3- output outside build/<runner>/, a p4- output
    outside build/perf/ or of a runner other than perf, and a p5-, p6- or p7- output outside build/perf/."""
    out = pathlib.Path(out)
    prefix = reserved_prefix(label)
    if prefix == "p3-":
        base = (pathlib.Path(root) / "build" / runner).resolve()
        resolved = out.resolve()
        if resolved == base or base not in resolved.parents:
            raise SetupError(f"a p3- label keeps its output under build/{runner}/, not {out}")
    elif prefix == "p4-":
        base = (pathlib.Path(root) / "build" / "perf").resolve()
        resolved = out.resolve()
        if runner != "perf" or resolved == base or base not in resolved.parents:
            raise SetupError(f"a p4- label keeps its output under build/perf/, not {out}")
    elif prefix in LATER_PHASES:
        base = (pathlib.Path(root) / "build" / "perf").resolve()
        resolved = out.resolve()
        if resolved == base or base not in resolved.parents:
            raise SetupError(f"a {prefix} label keeps its output under build/perf/, not {out}")
    for name in RUN_FILES:
        if (out / name).exists():
            raise SetupError(f"{out} already holds {name}; use a new label")


class Attempt:
    """One runner attempt: its run file, its ledger lines and its signal handling."""

    def __init__(self, runner, label, out, root, ledger, extra=None):
        self.runner = runner
        self.label = label
        self.out = pathlib.Path(out)
        self.root = pathlib.Path(root)
        self.ledger = pathlib.Path(ledger)
        self.path = self.out / RESULT_FILE[runner]
        self.record = {
            "runner": runner,
            "label": label,
            "out": rel(root, out),
            "worktree": str(self.root.resolve()),
            "start": None,
            "end": None,
            "verdict": INCOMPLETE,
            "exit_code": None,
            "failure": None,
            "signal": None,
        }
        self.record.update(extra or {})
        self.ended = False
        self.finalizing = False
        self.can_interrupt = True
        self.signals = []
        self._previous = {}
        self.step = "setup"
        self.step_output = None

    @contextlib.contextmanager
    def stage(self, name, output=None):
        """Name the current step and the file that holds its output, for the failure record.

        The step is saved before the body runs, so an attempt killed during the step still shows it.
        """
        previous = (self.step, self.step_output)
        self.step, self.step_output = name, output
        self.record.setdefault("steps", []).append({"step": name, "at": utc_now()})
        self.save()
        yield
        self.step, self.step_output = previous

    # file and ledger
    def save(self):
        write_json(self.path, self.record)

    def begin(self):
        """Fingerprint, git state, the incomplete run file and the ledger start line, before anything is built."""
        check_out_dir(self.root, self.runner, self.label, self.out)
        self.out.mkdir(parents=True, exist_ok=True)
        self.record["fingerprint"] = fingerprint(self.root)
        self.record["git_sha"] = git_head(self.root)
        self.record["git_status"] = git_status(self.root)
        self.record["ledger"] = "default" if self.ledger == default_ledger() else str(self.ledger)
        self.record["start"] = utc_now()
        ledger_start(self.ledger, self._ledger_line("start"))
        self.save()

    def _ledger_line(self, event):
        line = {
            "event": event,
            "runner": self.runner,
            "label": self.label,
            "out": str(self.out.resolve()),
            "worktree": str(self.root.resolve()),
            "start": self.record["start"],
            "fingerprint": self.record.get("fingerprint"),
        }
        if event == "end":
            line.update(end=self.record["end"], exit_code=self.record["exit_code"], verdict=self.record["verdict"],
                        signal=self.record["signal"])
        return line

    def relative_output(self, path):
        """A file of the attempt relative to the attempt directory, so the record also holds in a published copy."""
        path = pathlib.Path(path)
        try:
            return str(path.resolve().relative_to(self.out.resolve()))
        except ValueError:
            return rel(self.root, path)

    def fail_step(self, step=None, error="", output=None, exit_code=1):
        """Record the first failed step at once (before logs are collected or anything is cleaned up)."""
        with self.defer_signals():
            step = step or self.step
            output = output if output is not None else self.step_output
            if self.record["failure"] is None:
                failure = {
                    "step": step,
                    "error": str(error)[-4000:],
                    "output": self.relative_output(output) if output else None,
                    "at": utc_now(),
                }
                self.record.update(failure=failure, verdict=FAILED if exit_code == 1 else ERROR, exit_code=exit_code)
                self.save()

    def end(self, exit_code, verdict=None):
        """Rewrite the run file with the end time and verdict, and append the ledger end line (once)."""
        if self.ended:
            return
        # Once the outcome is chosen, a signal at save, fsync or lock release
        # must let the single append and the caller's return finish together.
        self.finalizing = True
        if self.record["failure"] is not None:
            verdict = self.record["verdict"]
            exit_code = self.record["exit_code"] if exit_code == 0 else exit_code
        self.record["end"] = utc_now()
        self.record["exit_code"] = exit_code
        self.record["verdict"] = verdict or (PASSED if exit_code == 0 else FAILED if exit_code == 1 else ERROR)
        self.save()
        ledger_end(self.ledger, self._ledger_line("end"))
        self.ended = True

    def interrupted(self, signum):
        """First reaction to a signal: record it, keep a failed verdict, else 'interrupted'; end line before cleanup.

        The exit code is 2 either way, so residue found by the cleanup that follows (also 2) agrees with the end line
        already in the ledger.
        """
        self.record["signal"] = signal.Signals(signum).name
        if self.ended:
            self.save()
            return
        if self.record["failure"] is None:
            self.end(2, INTERRUPTED)
        else:
            self.end(2)

    # signals
    @contextlib.contextmanager
    def defer_signals(self):
        """Finish recording an observed result before delivering a pending interruption to the body."""
        resume = self.can_interrupt
        self.can_interrupt = False
        try:
            yield
        finally:
            self.can_interrupt = resume
        if resume and self.signals and not self.finalizing:
            raise Interrupted(signal.Signals[self.signals[0]])

    @contextlib.contextmanager
    def interruptible(self):
        """Allow a signal to stop external work. Between these sections the handler only records it."""
        try:
            self.can_interrupt = True
            if self.signals and not self.ended:
                raise Interrupted(signal.Signals[self.signals[0]])
            yield
        finally:
            self.can_interrupt = False

    def install_signals(self):
        def handler(signum, frame):
            if self.finalizing and not self.signals:
                return
            self.signals.append(signal.Signals(signum).name)
            if self.can_interrupt and len(self.signals) == 1:
                raise Interrupted(signum)
            # Later signals are recorded only; cleanup must finish.
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self._previous[sig] = signal.signal(sig, handler)

    def restore_signals(self):
        for sig, previous in self._previous.items():
            signal.signal(sig, previous)
        self._previous = {}


def run_attempt(attempt, body, cleanup, lock=None, lock_timeout=3600, before_begin=None):
    """The common skeleton: lock, begin, body (returns the exit code), cleanup on every path, end.

    body(attempt) raises SetupError (exit 2) or CheckFailed (exit 1) after recording the failed step, or returns 0/1.
    cleanup(attempt) returns a list of problems (residual resources). Any residue makes the run exit 2; a failure
    already recorded keeps its verdict and failure record. The returned code, run.json's exit_code and the ledger
    end line's exit code are equal, including when a signal arrives during cleanup.
    """
    attempt.install_signals()
    code = 2
    try:
        context = host_lock(lock, lock_timeout) if lock is not None else contextlib.nullcontext()
        with context:
            attempt.can_interrupt = False
            if before_begin is not None:
                before_begin(attempt)
            attempt.begin()
            try:
                with attempt.interruptible():
                    code = body(attempt)
                if code != 0:
                    attempt.fail_step(error=f"exit {code}", exit_code=1 if code == 1 else 2)
            except SetupError as exc:
                attempt.fail_step(error=exc, exit_code=2)
                code = 2
            except CheckFailed as exc:
                attempt.fail_step(error=exc, exit_code=1)
                code = 1
            except Interrupted as exc:
                attempt.interrupted(exc.signum)
                code = 2
            except Exception as exc:
                attempt.fail_step(error=f"{type(exc).__name__}: {exc}", exit_code=2)
                code = 2
            finally:
                problems = _cleanup_safely(attempt, cleanup)

            # Cleanup has returned. Complete its result and the end record under the same lock.
            attempt.finalizing = True
            if attempt.signals and not attempt.ended:
                attempt.interrupted(signal.Signals[attempt.signals[0]])
            if problems:
                attempt.record["residual"] = problems
                if attempt.record["failure"] is None and attempt.record.get("verdict") != INTERRUPTED:
                    attempt.fail_step("residual-check", "; ".join(problems), None, exit_code=2)
                code = 2
            elif attempt.ended:
                code = attempt.record["exit_code"]
            if attempt.signals:
                attempt.record["signals_during_cleanup"] = attempt.signals[1:]
            if not attempt.ended:
                attempt.end(code)
            elif attempt.signals or problems:
                attempt.save()
    except Interrupted:  # still acquiring the lock, before begin()
        code = 2
    except SetupError as exc:  # lock timeout, refused directory or label: no attempt was started
        print(f"{attempt.runner}: {exc}", file=sys.stderr)
        code = 2
    finally:
        attempt.restore_signals()
    return code


def _cleanup_safely(attempt, cleanup):
    """Run cleanup even if a signal arrives; a second signal is recorded and ignored by the handler."""
    while True:
        try:
            with attempt.interruptible():
                return list(cleanup(attempt) or [])
        except Interrupted as exc:
            attempt.interrupted(exc.signum)
            # the handler only raises for the first signal, so the retry runs to the end
        except Exception as exc:
            return [f"cleanup raised {type(exc).__name__}: {exc}"]


# --- processes --------------------------------------------------------------------------------------------------

_RUNNER_SIGNALS = frozenset({signal.SIGINT, signal.SIGTERM, signal.SIGHUP})


def ended_by_signal(code):
    """A child stopped by a signal: a negative Popen code, or a shell's 128 + n for a signal the runners handle."""
    return code is not None and (code < 0 or code - 128 in _RUNNER_SIGNALS)


def wait_for_result(proc, wait, timeout, attempt):
    """While signals are deferred, cancel a running child or return its completed result for recording.

    A child that ended on its own keeps its result even when a signal reaches the runner just after; the caller records
    it and the signal is delivered afterwards. A child that a signal stopped while the runner also holds a signal was
    stopped together with the runner (a session's whole process tree is signalled): that is an interruption, not a
    failed step, as in P3-1.
    """
    if attempt is None:
        return wait(timeout=timeout)
    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        remaining = .2 if deadline is None else min(.2, max(0, deadline - time.monotonic()))
        try:
            result = wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            if attempt.signals and proc.poll() is None:
                raise Interrupted(signal.Signals[attempt.signals[0]])
            if deadline is not None and time.monotonic() >= deadline:
                raise
            continue
        if attempt.signals and ended_by_signal(proc.returncode):
            raise Interrupted(signal.Signals[attempt.signals[0]])
        return result


def run_logged(command, log_path, cwd, env=None, timeout=None, input_bytes=None, attempt=None):
    """Run command in its own session with output to log_path; any exception (signal, timeout) kills the group."""
    log_path = pathlib.Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "ab") as log:
        log.write(("$ " + " ".join(str(c) for c in command) + "\n").encode())
        log.flush()
        group = None
        proc = subprocess.Popen([str(c) for c in command], cwd=str(cwd), env=env, stdout=log, stderr=subprocess.STDOUT,
                                stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
                                start_new_session=True)
        try:
            # Open the pidfd before any wait. After a reap the leader's number can be reused, and a
            # numeric group signal would no longer name the group this child led.
            with harness.child_group(proc.pid) as group:
                try:
                    if input_bytes is not None:
                        proc.stdin.write(input_bytes)
                        proc.stdin.close()
                    return wait_for_result(proc, proc.wait, timeout, attempt)
                except subprocess.TimeoutExpired:
                    stop_group(proc, group)
                    log.write(f"\n[timed out after {timeout} s]\n".encode())
                    return 124
                except BaseException:
                    stop_group(proc, group)
                    raise
        except BaseException:
            if group is None:
                # A signal landed while the pin was being opened. Nothing has waited on the child yet,
                # so a new pin still names its group; stop the group the same way.
                with harness.child_group(proc.pid) as group:
                    stop_group(proc, group)
            raise


def stop_group(proc, group, grace=10.0):
    """TERM, then up to grace seconds, then KILL, then up to 10 seconds, for a group that still has members.

    group is the pidfd pin opened before this child could be reaped. A group that is already
    empty is not signalled by number. Waiting is on the leader, as before: a leader that is
    already reaped returns at once, and a leader that ignores TERM holds the grace timeout.
    """
    group.signal(signal.SIGTERM)
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        pass
    group.signal(signal.SIGKILL)
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def capture(command, cwd=None, timeout=120, env=None, attempt=None):
    try:
        with subprocess.Popen([str(c) for c in command], cwd=cwd, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, env=env) as proc:
            try:
                stdout, stderr = wait_for_result(proc, proc.communicate, timeout, attempt)
            except BaseException:
                proc.kill()
                raise
            return proc.returncode, stdout, stderr
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", str(exc)


def tool_versions():
    _, docker_v, _ = capture(["docker", "version", "--format", "{{.Server.Version}}"])
    _, compose_v, _ = capture(["docker", "compose", "version", "--short"])
    return {"docker": docker_v.strip(), "compose": compose_v.strip()}


def save_host_state(root, label, path):
    code = run_logged([sys.executable, str(pathlib.Path(root) / "java/scripts/host-state"), label], path, root,
                      timeout=180)
    return code


# --- compose resources ------------------------------------------------------------------------------------------

def project_name(label):
    return f"frj-{harness.require_label(label)}"


def project_resources(project):
    """{'containers': [...], 'networks': [...], 'volumes': [...]} labelled com.docker.compose.project=project."""
    flt = f"label=com.docker.compose.project={project}"
    found = {}
    for kind, command in (
        ("containers", ["docker", "ps", "-a", "--filter", flt, "--format", "{{.Names}}"]),
        ("networks", ["docker", "network", "ls", "--filter", flt, "--format", "{{.Name}}"]),
        ("volumes", ["docker", "volume", "ls", "--filter", flt, "--format", "{{.Name}}"]),
    ):
        code, out, err = capture(command, timeout=60)
        if code != 0:
            raise SetupError(f"{' '.join(command)}: {err.strip()}")
        found[kind] = sorted(line.strip() for line in out.splitlines() if line.strip())
    return found


def residual_problems(project):
    try:
        found = project_resources(project)
    except SetupError as exc:
        return [str(exc)]
    return [f"{kind} left after cleanup: {', '.join(names)}" for kind, names in found.items() if names]


def refuse_existing_project(project):
    found = project_resources(project)
    if any(found.values()):
        raise SetupError(f"compose project {project} already has resources: {json.dumps(found)}")


# --- image provenance -------------------------------------------------------------------------------------------

def image_id(name, output=None):
    code, out, err = capture(["docker", "image", "inspect", "--format", "{{.Id}}", name], timeout=60)
    if output is not None:
        print(f"docker image inspect {name} exit={code}\nstdout: {out.rstrip()}\nstderr: {err.rstrip()}",
              file=output, flush=True)
    return out.strip() if code == 0 and out.strip() else None


def observe_tags(images):
    """{image name: id the tag resolves to now (None when missing)}."""
    return {name: image_id(name) for name in sorted(images)}


def observe_containers(project):
    """[{container, image, id}] for every container of the project, with the image name it was created from."""
    code, out, err = capture(["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
                              "--format", "{{.ID}}"], timeout=60)
    if code != 0:
        raise SetupError(f"docker ps: {err.strip()}")
    ids = [line.strip() for line in out.splitlines() if line.strip()]
    if not ids:
        return []
    code, out, err = capture(["docker", "inspect", *ids], timeout=120)
    if code != 0:
        raise SetupError(f"docker inspect: {err.strip()}")
    rows = []
    for item in json.loads(out):
        rows.append({
            "container": item.get("Name", "").lstrip("/"),
            "service": (item.get("Config", {}).get("Labels") or {}).get("com.docker.compose.service"),
            "image": item.get("Config", {}).get("Image"),
            "id": item.get("Image"),
        })
    return sorted(rows, key=lambda r: r["container"])


def provenance_mismatches(images, tags_at_start, tags_before_cleanup, containers):
    """Pure check: tags still resolve to the recorded ids, and every fleetrelay-* container runs its recorded id."""
    problems = []
    for when, observed in (("topology start", tags_at_start), ("before cleanup", tags_before_cleanup)):
        if observed is None:
            problems.append({"when": when, "error": "not observed"})
            continue
        for name, expected in sorted(images.items()):
            if observed.get(name) != expected:
                problems.append({"when": when, "image": name, "expected": expected, "actual": observed.get(name)})
    for row in containers or []:
        image = row.get("image") or ""
        if not image.startswith("fleetrelay-"):
            continue
        expected = images.get(image)
        if expected is None or row.get("id") != expected:
            problems.append({"when": "before cleanup", "container": row.get("container"), "image": image,
                             "expected": expected, "actual": row.get("id")})
    return problems


class TopologyWatch:
    """Polls until the first container of the project exists, then records what the tags resolve to."""

    def __init__(self, project, images, interval=0.25):
        import threading
        self.project = project
        self.images = images
        self.interval = interval
        self.tags = None
        self.seen_at = None
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def _run(self):
        while not self._stop.is_set():
            code, out, _ = capture(["docker", "ps", "-a", "-q", "--filter",
                                    f"label=com.docker.compose.project={self.project}"], timeout=30)
            if code == 0 and out.strip():
                self.seen_at = utc_now()
                self.tags = observe_tags(self.images)
                return
            self._stop.wait(self.interval)

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=60)


# --- publish ----------------------------------------------------------------------------------------------------

ELF = b"\x7fELF"
HOME_RE = re.compile(rb"/home/[^/\s\"'<>:;,)\]}]+")


def local_names():
    """The host name and the account name, the two strings no published file may contain."""
    names = []
    for value in (socket.gethostname(), pwd.getpwuid(os.getuid()).pw_name):
        if value and value not in names:
            names.append(value)
    return names


def is_text(data):
    if b"\0" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def rewrite_text(data, repo_root):
    """Repository root to <repo>, every other /home/<user> prefix to ~. Returns (bytes, number of rewrites)."""
    count = 0
    for root in sorted({str(pathlib.Path(repo_root)), str(pathlib.Path(repo_root).resolve())}, key=len, reverse=True):
        token = root.encode()
        count += data.count(token)
        data = data.replace(token, b"<repo>")
    data, n = HOME_RE.subn(b"~", data)
    return data, count + n


def contains_name(data, names):
    low = data.lower()
    return [n for n in names if n.lower().encode() in low]


def _skip_reason(path, data_head, mode):
    if path.name.endswith(".jar"):
        return "jar"
    if data_head.startswith(ELF):
        return "elf"
    if mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH) and not is_text(path.read_bytes()):
        return "executable"
    return None


def _inside(path, root):
    try:
        pathlib.Path(path).resolve().relative_to(pathlib.Path(root).resolve())
        return True
    except ValueError:
        return False


def publish(source, dest, repo_root, ledger_path=None, names=None):
    """Copy an attempt directory to dest for committing. Returns (exit code, report)."""
    source, dest = pathlib.Path(source), pathlib.Path(dest)
    names = local_names() if names is None else names
    run_name = next((n for n in RUN_FILES if (source / n).is_file()), None)
    if run_name is None:
        return 2, {"error": f"{source} holds no run.json or result.json"}
    record = json.loads((source / run_name).read_text())
    dest.parent.mkdir(parents=True, exist_ok=True)
    repo_root = pathlib.Path(repo_root).resolve()
    inside = _inside(dest, repo_root)
    # Stage outside the evidence directory (same file system), so a failed or killed publish leaves it as it was.
    stage_parent = repo_root / "build" / ".publish" if inside else dest.parent.parent
    stage_parent.mkdir(parents=True, exist_ok=True)
    staging = pathlib.Path(tempfile.mkdtemp(prefix="publish-", dir=str(stage_parent)))
    skipped, rewrites, problems = [], {}, []
    try:
        for dirpath, dirnames, filenames in os.walk(source, followlinks=False):
            here = pathlib.Path(dirpath)
            for name in sorted(dirnames + filenames):
                path = here / name
                relpath = path.relative_to(source)
                if path.is_symlink():
                    target = os.readlink(path)
                    shown, _ = rewrite_text(target.encode(), repo_root)
                    entry = {"path": str(relpath), "kind": "symlink", "target": shown.decode()}
                    resolved = path.resolve()
                    if resolved.is_file():
                        entry.update(size=resolved.stat().st_size, sha256=sha256_file(resolved))
                    skipped.append(entry)
                    continue
                if path.is_dir():
                    (staging / relpath).mkdir(parents=True, exist_ok=True)
                    continue
                if not path.is_file():
                    continue
                with open(path, "rb") as handle:
                    head = handle.read(4)
                reason = _skip_reason(path, head, path.stat().st_mode)
                if reason:
                    skipped.append({"path": str(relpath), "kind": reason, "target": None,
                                    "size": path.stat().st_size, "sha256": sha256_file(path)})
                    continue
                data = path.read_bytes()
                if is_text(data):
                    data, n = rewrite_text(data, repo_root)
                    if n:
                        rewrites[str(relpath)] = n
                target = staging / relpath
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        # the attempt's ledger lines, rewritten like text
        lines = []
        if ledger_path is not None:
            for line in attempt_lines(read_ledger(ledger_path), record.get("runner"), record.get("label"),
                                      record.get("start")):
                data, _ = rewrite_text(json.dumps(line, sort_keys=True).encode(), repo_root)
                lines.append(data.decode())
        (staging / "ledger.jsonl").write_text("".join(line + "\n" for line in lines))
        copy = json.loads((staging / run_name).read_text())
        copy["published"] = {"at": utc_now(), "from": rel(repo_root, source), "skipped": skipped,
                             "rewrites": rewrites, "ledger_lines": len(lines)}
        write_json(staging / run_name, copy)
        # names: content (bytes, every file), paths below the evidence directory, recorded link targets
        shown_root = repo_root if inside else dest.parent
        for dirpath, dirnames, filenames in os.walk(staging):
            for name in dirnames + filenames:
                path = pathlib.Path(dirpath) / name
                shown = str(dest.resolve() / path.relative_to(staging))
                relative = os.path.relpath(shown, shown_root)
                if contains_name(relative.encode(), names):
                    problems.append(f"path {relative} contains a local name")
                if path.is_file() and contains_name(path.read_bytes(), names):
                    problems.append(f"file {relative} contains a local name")
        for entry in skipped:
            if entry.get("target") and contains_name(entry["target"].encode(), names):
                problems.append(f"link target of {entry['path']} contains a local name")
        if problems:
            return 1, {"problems": problems}
        backup = None
        if dest.exists():
            backup = dest.with_name(dest.name + ".publish-old")
            if backup.exists():
                shutil.rmtree(backup)
            os.replace(dest, backup)
        os.replace(staging, dest)
        staging = None
        if backup is not None:
            shutil.rmtree(backup)
        return 0, {"dest": str(dest), "skipped": len(skipped), "rewrites": sum(rewrites.values()),
                   "ledger_lines": len(lines)}
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging)
