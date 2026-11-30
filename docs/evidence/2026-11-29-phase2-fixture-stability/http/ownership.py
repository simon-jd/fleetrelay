"""Lifetime of the Docker and host processes for one private measurement."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import time
import uuid


def docker(*args):
    return sp.check_output(["docker", *map(str, args)], text=True, start_new_session=True, timeout=30).strip()


def inspect(kind, name, fmt):
    result = sp.run(["docker", kind, "inspect", "--format", fmt, name],
                    capture_output=True, text=True, start_new_session=True, timeout=15)
    if result.returncode == 0:
        return result.stdout.strip()
    if re.search("no such (network|container|object)|network .* not found", result.stderr, re.I):
        return None
    raise RuntimeError(result.stderr.strip())


class Cancelled(Exception):
    pass


class Lap:
    def __init__(self, out):
        self.out = out
        self.key = uuid.uuid4().hex
        self.name = "frj-p213-ns-" + self.key
        self.label = "fleetrelay.p213.lap"
        self.fixture = self.build = None
        self.signal = None
        self.resources = {}
        self.previous = {}

    def cancel(self, signum, frame):
        self.signal = signum

    def check(self):
        if self.signal:
            raise Cancelled(signal.Signals(self.signal).name)

    def __enter__(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            self.previous[sig] = signal.signal(sig, self.cancel)
        self.log("registered", network=self.name, containers=[self.name+"-"+r for r in ("pg","redis","load")],
                 token=self.key, pid=os.getpid())
        return self

    def log(self, event, **fields):
        with (self.out/"lifetime.jsonl").open("a") as stream:
            print(json.dumps(dict(event=event, ns=time.monotonic_ns(), **fields)), file=stream)

    def remember(self, role, ident):
        if not re.fullmatch("[a-f0-9]{64}", ident):
            raise ValueError("invalid Docker ID for " + role)
        if role in self.resources and self.resources[role] != ident:
            raise ValueError("replaced Docker resource: " + role)
        if role not in self.resources:
            self.resources[role] = ident
            self.log("created", role=role, id=ident)
        return ident

    def discover(self, role):
        kind = "network" if role == "network" else "container"
        if role == "ryuk":
            path = self.out/"session"
            if not path.exists():
                return None
            session = str(uuid.UUID(path.read_text().strip()))
            name = "testcontainers-ryuk-" + session
            fmt = '{{.Id}} {{.Name}} {{index .Config.Labels "org.testcontainers.ryuk"}} {{index .Config.Labels "org.testcontainers.lang"}}'
        else:
            name = self.name if role == "network" else self.name+"-"+role
            labels = ".Labels" if role == "network" else ".Config.Labels"
            fmt = '{{.Id}} {{index '+labels+' "'+self.label+'"}}'
        value = inspect(kind, name, fmt)
        if value is None:
            return None
        if role != "ryuk":
            ident, tag = value.split()
            if tag != self.key:
                raise ValueError("unowned Docker resource: " + name)
        else:
            ident, actual_name, reaper, language = value.split()
            if (actual_name, reaper, language) != ("/" + name, "true", "java"):
                raise ValueError("unowned session reaper: " + name)
        return self.remember(role, ident)

    def remove(self, role):
        kind = "network" if role == "network" else "container"
        ident = self.discover(role)
        if ident:
            try:
                docker(kind, "rm", *([] if kind=="network" else ["-f","-v"]), ident)
            except sp.CalledProcessError:
                if inspect(kind, ident, "{{.Id}}") is not None:
                    raise

    def wait_child(self, child, name):
        if child is None:
            return
        try:
            child.wait(timeout=10)
        except sp.TimeoutExpired:
            child.terminate()
            try:
                child.wait(timeout=8)
            except sp.TimeoutExpired:
                child.kill()
                child.wait(timeout=5)
        self.log("reaped", child=name, pid=child.pid, exit=child.returncode)

    def finish_reaper(self):
        ident = self.discover("ryuk")
        if ident is None:
            return
        # Other Testcontainers clients can register with this JVM's reaper. Let it
        # finish processing their filters before removing the stopped container.
        try:
            sp.run(["docker", "container", "wait", ident], check=True, capture_output=True,
                   start_new_session=True, timeout=660)
        except sp.CalledProcessError:
            if inspect("container", ident, "{{.Id}}") is not None:
                raise
            return
        # Docker may already be auto-removing it when wait reports the exit.
        result = sp.run(["docker", "container", "rm", "-v", ident], capture_output=True,
                        text=True, start_new_session=True, timeout=30)
        deadline = time.monotonic() + 10
        while inspect("container", ident, "{{.Id}}") is not None:
            if time.monotonic() >= deadline:
                raise RuntimeError("session reaper still present: " + ident + " " + result.stderr.strip())
            time.sleep(.2)

    def __exit__(self, exc_type, exc, tb):
        errors = []
        def attempt(fn, *args):
            try:
                return fn(*args)
            except Exception as failure:
                errors.append(str(failure))
        try:
            # Remove the workload before waiting on its docker exec client.
            attempt(self.remove, "load")
            attempt(self.wait_child, self.build, "workload")
            for role in ("pg", "redis", "ryuk"):
                attempt(self.discover, role)
            if self.fixture:
                attempt(self.fixture.stdin.close)
            attempt(self.wait_child, self.fixture, "fixtures")
            for role in ("pg", "redis"):
                attempt(self.remove, role)
            attempt(self.remove, "network")
            attempt(self.finish_reaper)
            for role, ident in self.resources.items():
                kind = "network" if role == "network" else "container"
                if attempt(inspect, kind, ident, "{{.Id}}") is not None:
                    errors.append("surviving "+role+" "+ident)
            self.log("closed", ids=self.resources, signal=self.signal, errors=errors)
        finally:
            for sig, prior in self.previous.items():
                signal.signal(sig, prior)
        if errors:
            raise RuntimeError("lap cleanup: " + ", ".join(errors))
        if self.signal:
            raise SystemExit(128+self.signal)
