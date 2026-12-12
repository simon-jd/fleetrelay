"""Self-test runner for one loadgen attempt and for the fixed plan.

The measurement stack is the repository's ``java/perf/perfkit.py``, loaded when an attempt
starts. A missing module is an error, not a skipped test.

``publish`` copies every attempt of a prefix. An attempt whose recorded code fingerprint is
the worktree's current fingerprint goes to ``runs/<label>``; any other attempt goes to
``superseded/<label>``, so attempts made on earlier code stay published but are not counted.

P4-16 options (each defaults to the P4-3 behaviour): labels ``p4-5-`` and ``p4-16-`` besides ``p4-3-``
(a ``p4-5-`` label other than ``p4-5-cal-`` needs ``--prereg``); ``--prereg``/``--cell`` (prereg.json's
digest read before the schedule and handed to perfkit, which compares the run with the cell before compose;
perf ``parameters`` then hold only the preregistered values and the runner's own record goes to
``loadgen_parameters``); ``pairs`` (the AB/BA schedule of one prereg cell through ``perfkit.run_pairs``, with
``--only-pair`` for a single-pair repeat); ``--control-api-mem-limit-mib``; ``idle --sessions 0`` (a hold
without a load generator, ``hold/hold.json``); ``--pre-idle-seconds`` (a hold after the service records and the
connection sampler start, before the load); and ``scrape`` (``scrape.py``, ``scrape/``).

P5-1 options (each refused with a phase-3 or phase-4 label, so those labels run exactly as before): labels ``p5-``,
``p6-`` and ``p7-`` (labkit's later phases; a label that labkit.manifest_required names, every one but
``p<n>-<k>-cal-`` and ``p<n>-<k>-st-``, needs ``--prereg``); ``--java-opts SERVICE=OPTIONS`` and ``--jvm-record
SERVICE=KIND[,KIND]`` (perfkit's ``java_opts_append``; the record options are java/perf/jvmrec.py's, so perfkit reads
the GC log, JFR recording and native-memory summary out of the running containers before teardown);
``--experiment-parameter NAME`` (a JVM flag whose final value may change); ``--dispatcher-mem-limit-mib`` and
``--gateway-cpus`` (with its cpuset plan); ``--variant A|B`` (a single run of one variant of a Java-only prereg
cell); and ``sweep`` (open-loop levels up a session schedule until one does not hold, ``sweep.py``).

P5-15 option (later-phase labels only, like the P5-1 options): ``--pids-limit N`` (perfkit's ``pids_limit`` override,
an int from 128 to 65536 applied to every application service and checked against HostConfig.PidsLimit and the
cgroup's pids.max; refused before an attempt starts when out of range); ``--jvm-record SERVICE=nmt,native`` (the
native-memory JFR events under load; native without nmt is refused) with ``--native-period S``; ``--jvm-settings
SERVICE=PATH`` (a committed, repository-relative .jfc for that service's ``jfr`` record instead of P5-1's default
file; its path and SHA-256 go to perfkit's ``jvm_settings`` override, so run.json records them and prereg.json's
cell names them in ``overrides.jvm_settings``); ``--jvm-record SERVICE=classload`` (the class-load log, P5-15 AM5.1;
its tag set follows the Java feature of the run's images, so it needs ``--images``). A prereg cell's variant key may be
an option group ``java_opts_append[<service>,...]`` (perfkit), whose value is one string or a mapping of its services:
``pairs`` hands each variant the cell's overrides with that variant's value on every named service, as for a
single-service key.
"""

from __future__ import annotations

import sys

sys.dont_write_bytecode = True

import argparse
import contextlib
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
LABEL_PREFIXES = ("p4-3-", "p4-5-", "p4-16-", "p4-7-", "p4-17-")
# P5-1: phase-5 to phase-7 labels (labkit's reserved later phases). Which of them need --prereg is labkit's one rule,
# manifest_required: every such label except p<n>-<k>-cal-... and p<n>-<k>-st-....
LATER_LABEL_PREFIXES = ("p5-", "p6-", "p7-")
PREREG_REQUIRED_PREFIX = "p4-5-"
PREREG_EXEMPT_PREFIX = "p4-5-cal-"
# (counted prefix, calibration prefix): a counted label needs --prereg, its calibration labels do not (P4-17).
PREREG_RULES = ((PREREG_REQUIRED_PREFIX, PREREG_EXEMPT_PREFIX), ("p4-7-", "p4-7-cal-"))
# Labels whose images path perfkit gets as the frozen P4-3/P4-16 runner gives it: resolved to an absolute path.
ABSOLUTE_IMAGES_PREFIXES = ("p4-3-", "p4-16-")
IMAGE_SETS = ("go", "java")
MODES = ("open", "idle", "rest", "scrape", "reads")
# Parameters a prereg.json cell may hold for the loadgen runner. pairs and first are the pair schedule
# (perfkit.run_pairs); the memory limits are overrides and live in the cell's overrides.
CELL_PARAMETER_KEYS = (
    "mode", "sessions", "rate", "warmup_seconds", "steady_seconds", "duration_seconds", "timeout_ms", "clients",
    "rest_read", "pre_idle_seconds", "scrape_rate_per_endpoint", "window_seconds", "settle_seconds",
    "scrape_order", "per_command_records", "hop_readout", "read_ids", "observers", "observer_rate",
    "adapter_delay_ms",
)
# The parameters only a reads cell has (java/loadgen CacheProbe): the number of finished commands it reads, and the
# console sockets with their request rate.
READS_KEYS = ("read_ids", "observers", "observer_rate", "adapter_delay_ms")
# CacheProbe's own pauses: four counter readings, each after its settle time, and one command created per second and
# device, at most 50 per second.
READS_PAUSE_S = 4 * 12
READS_CREATE_RATE = 50
SCHEDULE_KEYS = ("pairs", "first")
OVERRIDE_FIELDS = ("gateway_mem_limit_mib", "control_api_mem_limit_mib")
# P5-1 single-run options, accepted only with a later-phase label (I1: p3-/p4- invocations are unchanged).
LATER_FIELDS = ("java_opts", "jvm_records", "experiment_parameters", "dispatcher_mem_limit_mib", "gateway_cpus",
                "variant", "sweep", "pids_limit", "native_period_s", "jvm_settings", "thread_prefixes", "expect")
# P5-15: perfkit's pids_limit range (perfkit.PIDS_LIMIT_MIN/MAX; a test keeps the two equal).
PIDS_LIMIT_RANGE = (128, 65536)
# gateway_cpus value -> its cpuset plan (perfkit.GATEWAY_CPU_PLANS; a test keeps the two equal).
GATEWAY_CPU_PLANS = {1: "lab", 2: "gateways-2cpu"}
VARIANTS = ("A", "B")
JAVA_KINDS = ("java-only", "java-aa")
# The CloseWatch carry-over scrapes these services' /metrics and /readyz (control-api is not scraped).
SCRAPE_SERVICES = (("dispatcher", 8082), ("gateway-a", 8081), ("gateway-b", 8081))
SCRAPE_PATHS = ("/metrics", "/readyz")


def label_problem(label: str, prereg) -> str | None:
    """Why the runner refuses ``label`` (or a label prefix), or None."""
    label = str(label)
    if not label.startswith(LABEL_PREFIXES + LATER_LABEL_PREFIXES):
        return f"label {label} must start with " + ", ".join(LABEL_PREFIXES + LATER_LABEL_PREFIXES)
    if prereg_required(label) and not prereg:
        if later_label(label):
            return (f"label {label} is a counted label (p5-, p6-, p7- other than p<n>-<k>-cal- and p<n>-<k>-st-) "
                    "and needs --prereg")
        counted = "P4-5" if label.startswith(PREREG_REQUIRED_PREFIX) else "P4-7"
        return f"label {label} is a counted {counted} label and needs --prereg"
    return None


def later_label(label: str) -> bool:
    """A phase-5, -6 or -7 label (P5-1)."""
    return str(label).startswith(LATER_LABEL_PREFIXES)


def prereg_required(label: str) -> bool:
    """True for a counted label (p4-5-, p4-7-) that is not one of its calibration labels (p4-5-cal-, p4-7-cal-), and
    for a p5-, p6- or p7- label that labkit.manifest_required names (P5-1)."""
    label = str(label)
    if later_label(label):
        return bool(load_labkit(repo_root()).manifest_required(label))
    return any(label.startswith(counted) and not label.startswith(calibration)
               for counted, calibration in PREREG_RULES)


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


def load_jvmrec():
    """java/perf/jvmrec.py of this repository (the record options perfkit recognises)."""
    path = repo_root() / "java" / "perf" / "jvmrec.py"
    spec = importlib.util.spec_from_file_location("frj_jvmrec", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"jvmrec is not available at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_sweep():
    path = HERE / "sweep.py"
    spec = importlib.util.spec_from_file_location("frj_loadgen_sweep", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"sweep.py is not available at {path}")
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


def load_cachereads():
    """java/perf/cachereads.py: the checks and figures of a reads attempt."""
    directory = str(HERE.parents[1] / "perf")
    if directory not in sys.path:
        sys.path.insert(0, directory)
    import cachereads
    return cachereads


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
        control_api_mem_limit_mib: int | None = None,
        pre_idle_seconds: float | None = None,
        scrape_rate_per_endpoint: float | None = None,
        window_seconds: float | None = None,
        settle_seconds: float | None = None,
        scrape_order: str | None = None,
        prereg: str | None = None,
        prereg_cell: str | None = None,
        pair: int | None = None,
        java_opts: dict | None = None,
        jvm_records: dict | None = None,
        experiment_parameters: list | None = None,
        dispatcher_mem_limit_mib: int | None = None,
        gateway_cpus: int | None = None,
        variant: str | None = None,
        sweep: dict | None = None,
        pids_limit: int | None = None,
        native_period_s: int | None = None,
        jvm_settings: dict | None = None,
        thread_prefixes: list | None = None,
        expect: dict | None = None,
        classload_features: list | None = None,
        per_command_records: bool | None = None,
        hop_readout: bool | None = None,
        read_ids: int | None = None,
        observers: int | None = None,
        observer_rate: float | None = None,
        adapter_delay_ms: int | None = None,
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
        self.control_api_mem_limit_mib = control_api_mem_limit_mib
        self.pre_idle_seconds = pre_idle_seconds
        self.scrape_rate_per_endpoint = scrape_rate_per_endpoint
        self.window_seconds = window_seconds
        self.settle_seconds = settle_seconds
        self.scrape_order = scrape_order
        self.prereg = prereg
        self.prereg_cell = prereg_cell
        self.pair = pair
        # P5-1 (later-phase labels only): java_opts {service: options}, jvm_records {service: [kinds]},
        # experiment_parameters [flag names], the two overrides, the variant of a Java-only prereg cell, and the
        # sweep this attempt is a level of ({schedule, threshold_us, metric, rate_per_session, index}).
        self.java_opts = java_opts
        self.jvm_records = jvm_records
        self.experiment_parameters = experiment_parameters
        self.dispatcher_mem_limit_mib = dispatcher_mem_limit_mib
        self.gateway_cpus = gateway_cpus
        self.variant = variant
        self.sweep = sweep
        # P5-15 (later-phase labels only): perfkit's pids_limit override.
        self.pids_limit = pids_limit
        # P5-15: the period of the native-memory record (--jvm-record SERVICE=...,native); None is jvmrec's default.
        self.native_period_s = native_period_s
        # P5-15 item 5a: {service: repository-relative .jfc} for that service's jfr record; None is jvmrec's default.
        self.jvm_settings = jvm_settings
        # P5-15 item 1a: thread-name prefixes counted on every Java application service, and the expectations that
        # void the attempt when not met (perfkit's thread_prefixes and expect overrides).
        self.thread_prefixes = thread_prefixes
        self.expect = expect
        # P5-15 AM5.1: the Java features of the run's images (jvmrec.java_features), for the classload record's tags.
        self.classload_features = classload_features
        self.per_command_records = per_command_records
        self.hop_readout = hop_readout
        self.read_ids = read_ids
        self.observers = observers
        self.observer_rate = observer_rate
        self.adapter_delay_ms = adapter_delay_ms

    def copy(self, **changes) -> "AttemptSpec":
        values = dict(vars(self))
        values.update(changes)
        return AttemptSpec(**values)

    def hold(self) -> bool:
        """Idle with no session: no load generator, a timed hold (P4-16 item 7)."""
        return self.mode == "idle" and self.sessions == 0

    def starts_loadgen(self) -> bool:
        return self.mode in ("open", "idle", "rest", "reads") and not self.hold()

    def output_dir(self) -> str:
        if self.mode == "scrape":
            return "scrape"
        if self.hold():
            return "hold"
        return "loadgen"

    def prereg_parameters(self) -> dict:
        """The run parameters compared with prereg.json: no label, side, cell or override.

        A sweep level (P5-1) is compared with the sweep's preregistered parameters, the same for every level: the
        schedule, threshold and metric in place of the level's session count (and the per-session rate in place of
        the level's rate when the sweep scales it).
        """
        data = {"mode": self.mode}
        for key in CELL_PARAMETER_KEYS[1:]:
            value = getattr(self, key)
            if self.sweep is not None and (key == "sessions" or (
                    key == "rate" and self.sweep.get("rate_per_session") is not None)):
                continue
            if key == "rest_read":
                if value:
                    data[key] = True
            elif value is not None:
                data[key] = value
        if self.sweep is not None:
            data.update(sweep_schedule=list(self.sweep["schedule"]), sweep_threshold_us=self.sweep["threshold_us"],
                        sweep_metric=self.sweep["metric"])
            if self.sweep.get("rate_per_session") is not None:
                data["sweep_rate_per_session"] = self.sweep["rate_per_session"]
        return data

    def later_values(self) -> dict:
        """The P5-1 options this spec sets (empty for every phase-3 and phase-4 invocation)."""
        return {key: getattr(self, key) for key in LATER_FIELDS if getattr(self, key) not in (None, {}, [])}

    def java_opts_append(self) -> dict:
        """perfkit's java_opts_append: --java-opts, then the record options jvmrec writes for --jvm-record."""
        appended = {service: str(opts) for service, opts in (self.java_opts or {}).items()}
        if self.jvm_records:
            jvmrec = load_jvmrec()
            period = {} if self.native_period_s is None else {"native_period_s": self.native_period_s}
            for service, kinds in self.jvm_records.items():
                settings = {}
                if (self.jvm_settings or {}).get(service):
                    settings = {"settings": str(repo_root() / self.jvm_settings[service])}
                if "classload" in kinds:
                    settings["classload_features"] = self.classload_features
                options = jvmrec.options_text(list(kinds), **period, **settings)
                appended[service] = f"{appended[service]} {options}" if appended.get(service) else options
        return appended

    def jvm_settings_record(self) -> dict | None:
        """perfkit's jvm_settings override: {service: {"path", "sha256"}} of each --jvm-settings file (jvmrec's
        check_settings_file), or None."""
        if not self.jvm_settings:
            return None
        jvmrec = load_jvmrec()
        return {service: jvmrec.check_settings_file(path, root=repo_root())
                for service, path in sorted(self.jvm_settings.items())}

    def override_kwargs(self) -> dict | None:
        """The perfkit overrides this spec names, or None (the frozen P4-3 call)."""
        override = None
        if self.gateway_mem_limit_mib is not None:
            override = {"gateway_mem_limit_mib": self.gateway_mem_limit_mib}
        if self.control_api_mem_limit_mib is not None:
            override = dict(override or {}, control_api_mem_limit_mib=self.control_api_mem_limit_mib)
        if self.dispatcher_mem_limit_mib is not None:
            override = dict(override or {}, dispatcher_mem_limit_mib=self.dispatcher_mem_limit_mib)
        if self.gateway_cpus is not None:
            override = dict(override or {}, gateway_cpus=self.gateway_cpus,
                            cpuset_plan=GATEWAY_CPU_PLANS.get(self.gateway_cpus))
        if self.pids_limit is not None:
            override = dict(override or {}, pids_limit=self.pids_limit)
        appended = self.java_opts_append()
        if appended:
            override = dict(override or {}, java_opts_append=appended)
        settings = self.jvm_settings_record()
        if settings:
            override = dict(override or {}, jvm_settings=settings)
        if self.thread_prefixes is not None:
            override = dict(override or {}, thread_prefixes=list(self.thread_prefixes))
        if self.expect is not None:
            override = dict(override or {}, expect=dict(self.expect))
        return override

    def later_problem(self) -> str | None:
        """Why the P5-1 options cannot run as given, or None."""
        values = self.later_values()
        if not values:
            return None
        if not later_label(self.label):
            return f"{', '.join(sorted(values))} need a p5-, p6- or p7- label"
        for key in ("dispatcher_mem_limit_mib", "gateway_cpus"):
            value = getattr(self, key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                return f"{key} must be an int greater than 0"
        if self.gateway_cpus is not None and self.gateway_cpus not in GATEWAY_CPU_PLANS:
            return "gateway_cpus must be 1 or 2"
        if self.pids_limit is not None and (
                isinstance(self.pids_limit, bool) or not isinstance(self.pids_limit, int)
                or not PIDS_LIMIT_RANGE[0] <= self.pids_limit <= PIDS_LIMIT_RANGE[1]):
            return f"pids_limit must be an int from {PIDS_LIMIT_RANGE[0]} to {PIDS_LIMIT_RANGE[1]}"
        if self.variant is not None and self.variant not in VARIANTS:
            return "variant must be A or B"
        if self.variant is not None and not self.prereg:
            return "--variant needs --prereg (the variant of a Java-only prereg cell)"
        if (self.java_opts or self.jvm_records) and self.side != "java":
            return "--java-opts and --jvm-record need side java"
        for service, opts in (self.java_opts or {}).items():
            if not isinstance(opts, str) or not opts.strip() or opts != opts.strip():
                return f"--java-opts for {service} must be a non-empty options string"
        if self.native_period_s is not None and not any(
                "native" in kinds for kinds in (self.jvm_records or {}).values()):
            return "--native-period goes with --jvm-record SERVICE=...,native"
        if self.thread_prefixes is not None or self.expect is not None:
            kit = load_perfkit()
            try:
                kit.check_jvm_expectations(self.thread_prefixes, self.expect)
            except kit.SetupError as exc:
                return f"--thread-prefix/--expect: {exc}"
        for service, path in sorted((self.jvm_settings or {}).items()):
            # P5-15 item 5a: a settings file goes with that service's jfr record, and must be a committed file.
            if "jfr" not in (self.jvm_records or {}).get(service, []):
                return f"--jvm-settings {service} goes with --jvm-record {service}=jfr[,...]"
            try:
                load_jvmrec().check_settings_file(path, root=repo_root())
            except ValueError as exc:
                return f"--jvm-settings {service}: {exc}"
        if self.jvm_records:
            jvmrec = load_jvmrec()
            period = {} if self.native_period_s is None else {"native_period_s": self.native_period_s}
            for service, kinds in self.jvm_records.items():
                settings = {}
                if (self.jvm_settings or {}).get(service):
                    settings = {"settings": str(repo_root() / self.jvm_settings[service])}
                if "classload" in kinds:
                    settings["classload_features"] = self.classload_features
                try:
                    jvmrec.options_for(list(kinds), **period, **settings)
                except ValueError as exc:
                    return f"--jvm-record {service}: {exc}"
        if self.java_opts or self.jvm_records:
            # P5-15: the JFR native-memory events need native memory tracking in the same service's options.
            jvmrec = load_jvmrec()
            for service, appended in self.java_opts_append().items():
                try:
                    jvmrec.requested(appended)
                except ValueError as exc:
                    return f"{service}: {exc}"
        if self.experiment_parameters is not None and not all(
                isinstance(name, str) and name for name in self.experiment_parameters):
            return "experiment parameters must be flag names"
        if self.sweep is not None and self.mode != "open":
            return "a sweep level is an open-loop attempt"
        return None

    def problem(self) -> str | None:
        """A new option with a value the runner cannot run, or None. Frozen P4-3 invocations are not checked."""
        for key in ("per_command_records", "hop_readout"):
            value = getattr(self, key)
            if value is not None and (type(value) is not bool or self.mode != "open"):
                return f"{key} must be a boolean on an open-loop command cell"
        if self.mode not in MODES:
            return f"mode {self.mode} is not one of {', '.join(MODES)}"
        later = self.later_problem()
        if later:
            return later
        if self.pre_idle_seconds is not None and (_not_number(self.pre_idle_seconds) or self.pre_idle_seconds < 0):
            return "pre_idle_seconds must be a number of seconds >= 0"
        for key in OVERRIDE_FIELDS:
            value = getattr(self, key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value <= 0):
                return f"{key} must be an int greater than 0"
        if self.mode == "idle" and self.sessions is not None and (
                isinstance(self.sessions, bool) or not isinstance(self.sessions, int) or self.sessions < 0):
            return "idle sessions must be an int >= 0"
        if self.hold() and (_not_number(self.duration_seconds) or self.duration_seconds <= 0):
            return "idle with 0 sessions needs duration_seconds > 0"
        reads = self.reads_problem()
        if reads:
            return reads
        if self.mode == "scrape":
            scrape = _load_scrape()
            for key in ("scrape_rate_per_endpoint", "window_seconds", "settle_seconds"):
                value = getattr(self, key)
                if _not_number(value) or value <= 0:
                    return f"scrape needs {key} > 0"
            if self.scrape_order not in scrape.ORDERS:
                return f"scrape_order must be one of {', '.join(scrape.ORDERS)}"
            if self.settle_seconds < 2 * scrape.REQUEST_TIMEOUT_S:
                return f"settle_seconds must be at least {2 * scrape.REQUEST_TIMEOUT_S} s (twice the request timeout)"
            try:
                scrape.per_endpoint(self.scrape_rate_per_endpoint, self.window_seconds)
            except ValueError as exc:
                return str(exc)
        return None

    def reads_problem(self) -> str | None:
        """Why a reads cell cannot run as given, or why another mode may not have its parameters. CacheProbe has the
        same rules; here they refuse the cell before a stack is started."""
        given = [key for key in READS_KEYS if getattr(self, key) is not None]
        if self.mode != "reads":
            return f"{given[0]} goes with mode reads" if given else None
        whole = ["sessions", "warmup_seconds", "steady_seconds", "read_ids"]
        whole += [key for key in ("observers", "adapter_delay_ms") if key in given]
        for key in whole:
            value = getattr(self, key)
            if _not_number(value) or value != int(value) or value < 1:
                return f"reads needs {key} as a whole number of at least 1"
        if _not_number(self.rate) or self.rate <= 0:
            return "reads needs rate > 0"
        if self.rate * self.warmup_seconds < self.read_ids:
            return "the warm-up reads fewer than read_ids commands"
        if (self.observers is None) != (self.observer_rate is None):
            return "observers and observer_rate go together"
        if self.observers is not None and self.observers > self.sessions:
            return "observers must not exceed sessions"
        if self.observer_rate is not None and (_not_number(self.observer_rate) or self.observer_rate <= 0):
            return "observer_rate must be above 0"
        return None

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
        # P4-16 keys appear only when set, so a P4-3 invocation keeps its frozen record.
        for key in ("control_api_mem_limit_mib", "pre_idle_seconds", "scrape_rate_per_endpoint", "window_seconds",
                    "settle_seconds", "scrape_order", "per_command_records", "hop_readout", *READS_KEYS):
            value = getattr(self, key)
            if value is not None:
                data[key] = value
        # P5-1 keys appear only when set (later-phase labels only).
        for key, value in self.later_values().items():
            data[key] = value
        return data


def _not_number(value) -> bool:
    return isinstance(value, bool) or not isinstance(value, (int, float))


def _load_scrape():
    path = HERE / "scrape.py"
    spec = importlib.util.spec_from_file_location("frj_loadgen_scrape", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"scrape.py is not available at {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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
    """Run length plus WALL_GRACE_S plus WALL_PER_SESSION_S per device session, plus the pre-load idle hold."""
    sessions = spec.clients if spec.mode == "rest" and spec.clients is not None else spec.sessions
    grace = float(WALL_GRACE_S) + float(WALL_PER_SESSION_S) * float(sessions or 0)
    pre_idle = float(spec.pre_idle_seconds or 0)
    if spec.mode in ("open", "reads"):
        own = 0.0
        if spec.mode == "reads":
            own = READS_PAUSE_S + float(spec.read_ids) / min(READS_CREATE_RATE, spec.sessions)
        return float(spec.warmup_seconds or 0) + float(spec.steady_seconds or 0) + grace + pre_idle + own
    if spec.mode == "scrape":
        scrape = _load_scrape()
        run = 2 * float(spec.window_seconds or 0) + float(spec.settle_seconds or 0) + scrape.LEAD_S
        return run + grace + pre_idle
    return float(spec.duration_seconds or 0) + grace + pre_idle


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
        "dev.fleetrelay.loadgen." + ("CacheProbe" if spec.mode == "reads" else "Loadgen"),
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
        if spec.per_command_records:
            argv += ["--per-command-out", rel(root, run_dir / "per-command.csv.gz")]
        if spec.timeout_ms is not None:
            argv += ["--timeout-ms", str(spec.timeout_ms)]
        argv.append("--conn-csv-required")
    elif spec.mode == "reads":
        argv += [
            "--control-api",
            addresses["control_api"],
            "--database-url",
            addresses["database_url"],
            "--operator-token",
            addresses["operator_token"],
            "--ids",
            str(spec.read_ids),
            "--rate",
            _number(spec.rate),
            "--warmup",
            _number(spec.warmup_seconds),
            "--steady",
            _number(spec.steady_seconds),
        ]
        for flag, value in (("--timeout-ms", spec.timeout_ms), ("--adapter-delay-ms", spec.adapter_delay_ms)):
            if value is not None:
                argv += [flag, str(value)]
        if spec.observers is not None:
            ports = dict(SCRAPE_SERVICES)
            argv += ["--observers", str(spec.observers), "--observer-rate", _number(spec.observer_rate), "--consoles",
                     ",".join(f"{addresses[name]}:{ports[name]}" for name in ("gateway-a", "gateway-b"))]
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


def perfkit_images(images, label: str, root: Path) -> tuple[str | None, str | None]:
    """(the images path perfkit is handed, or None; why the runner refuses it, or None). P4-17 item 3.

    p4-3-/p4-16- labels keep the frozen absolute path. Every other label hands perfkit the path relative to the
    repository root when the file lies inside the repository: perfkit compares a run's images with prereg.json and
    records it verbatim, so neither carries the account's home directory (perfkit opens it from the root, in_root).
    A counted label that needs a prereg refuses a file outside the repository; other labels keep the absolute path.
    """
    absolute = images_argument(images)
    if str(label).startswith(ABSOLUTE_IMAGES_PREFIXES):
        return absolute, None
    try:
        relative = Path(absolute).relative_to(Path(root).resolve())
    except ValueError:
        if prereg_required(label):
            return None, (f"label {label} is counted and images.json {absolute} lies outside the repository; "
                          "prereg.json names it by its repository-relative path")
        return absolute, None
    return relative.as_posix(), None


@contextlib.contextmanager
def in_root(root: Path, handed):
    """perfkit opens a relative images path as given: while it runs, the working directory is the repository root."""
    if all(Path(path).is_absolute() for path in handed):
        yield
        return
    before = os.getcwd()
    os.chdir(Path(root))
    try:
        yield
    finally:
        os.chdir(before)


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
    run_dir = Path(attempt.out) / spec.output_dir()
    run_dir.mkdir(parents=True, exist_ok=True)
    cause = ""
    code = 1
    try:
        with attempt.stage(spec.output_dir()):
            code = _measure_body(spec, attempt, records, root, run_dir, images_path)
            if spec.hop_readout:
                sys.path.insert(0, str(root / "java" / "perf"))
                import hops
                clients = {}
                if spec.per_command_records:
                    clients = hops.client_rows(run_dir / "per-command.csv.gz",
                                               json.loads((run_dir / "summary.json").read_text()))
                hops.collect(Path(attempt.out), hops.postgres_reader(records["postgres"]["name"]), clients)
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


def scrape_endpoints(records: dict) -> list[dict]:
    """dispatcher, gateway-a and gateway-b /metrics and /readyz at their container addresses."""
    endpoints = []
    for service, port in SCRAPE_SERVICES:
        address = _host_address(records, service)
        for path in SCRAPE_PATHS:
            endpoints.append({"name": f"{service}{path}", "url": f"http://{address}:{port}{path}"})
    return endpoints


def spawn_scrape(argv, *, cwd, env, stdout, preexec_fn):
    return spawn_loadgen(argv, cwd=cwd, env=env, stdout=stdout, preexec_fn=preexec_fn)


def hold_for(seconds: float, clock=time.monotonic_ns, sleep=time.sleep) -> tuple[int, int]:
    """Hold ``seconds`` on CLOCK_MONOTONIC. Returns (from_ns, until_ns)."""
    start = clock()
    end = start + int(round(float(seconds) * 1e9))
    while True:
        now = clock()
        if now >= end:
            return start, now
        sleep(min((end - now) / 1e9, 0.5))


def _service_events_problem(attempt, checker) -> str:
    """Why the service records show an event (P4-16 item 7: a hold passes only without one), or ''."""
    observed = attempt.record.get("services_observed")
    if not isinstance(observed, dict):
        return ""
    if observed.get("events") or observed.get("restart_count") or observed.get("oom_killed"):
        return "service event during the hold: " + checker.service_note(observed)
    return ""


def _measure_body(spec: AttemptSpec, attempt, records: dict, root: Path, run_dir: Path, images_path: Path) -> int:
    if spec.prereg:
        # perfkit wrote the preregistered parameters it compared; the runner's own record goes beside them.
        attempt.record["loadgen_parameters"] = spec.parameters()
    else:
        attempt.record["parameters"] = spec.parameters()
    plan_bytes = plan_file().read_bytes()
    checker_bytes = checker_file().read_bytes()
    attempt.record["plan_sha256"] = sha256_bytes(plan_bytes)
    attempt.record["checker_sha256"] = sha256_bytes(checker_bytes)
    attempt.record["pin"] = {"sched_setaffinity": list(PIN_CPUS), "rlimit_nofile": "soft=hard"}
    if spec.sweep is not None:
        # P5-1: the level's place in the sweep, so each level's attempt is read on its own.
        attempt.record["sweep"] = dict(spec.sweep, sessions=spec.sessions, rate=spec.rate)
    images_raw = Path(images_path).read_bytes()
    images_published = publishable_images(images_raw, root)
    attempt.record["images_sha256"] = sha256_bytes(images_published)
    # The attempt keeps the images.json it used, so it can be checked on its own once published.
    (Path(attempt.out) / "images.json").write_bytes(images_published)
    attempt.record["images_ids"] = images_ids_for(json.loads(images_raw), spec.side)
    attempt.record["device_side"] = DEVICE_SIDE
    if spec.starts_loadgen():
        jar_record = load_jar_record(root)
        attempt.record["jar"] = jar_record
        jar_path = resolve_jar(root, jar_record)
        actual = sha256_file(jar_path)
        if actual != jar_record.get("jar_sha256"):
            cause = f"jar sha256 {actual} does not match jar.json {jar_record.get('jar_sha256')}"
            _remember(attempt, cause)
            attempt.save()
            return 1
    else:
        jar_record = None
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
    if spec.prereg:
        # perfkit's image_ids (tag to id, compared with prereg.json) stay; the started containers' ids go beside.
        attempt.record["service_image_ids"] = _image_ids(records)
    else:
        attempt.record["image_ids"] = _image_ids(records)
    scrape_argv = None
    if spec.starts_loadgen():
        argv = build_argv(spec, run_dir, root, jar_record, addresses)
        attempt.record["loadgen_argv"] = argv
    else:
        argv = None
        attempt.record["loadgen_argv"] = None
    if spec.mode == "scrape":
        endpoints = scrape_endpoints(records)
        order = _load_scrape().order_for_pair(spec.scrape_order, spec.pair)
        scrape_spec = {
            "out": rel(root, run_dir),
            "endpoints": endpoints,
            "rate_per_endpoint": spec.scrape_rate_per_endpoint,
            "window_seconds": spec.window_seconds,
            "settle_seconds": spec.settle_seconds,
            "order": order,
        }
        (run_dir / "spec.json").write_text(json.dumps(scrape_spec, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        scrape_argv = [sys.executable, "-I", rel(root, HERE / "scrape.py"), rel(root, run_dir / "spec.json")]
        attempt.record["scrape"] = {"argv": scrape_argv, "order": order, "endpoints": endpoints}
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
    log_handle = (run_dir / ("scrape.log" if spec.mode == "scrape" else "loadgen.log")).open("w", encoding="utf-8")
    proc = None
    timed_out = False
    limit = wall_limit(spec)
    exit_code = None
    held = None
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
        # wall_limit counts the pre-load idle hold, so the limit runs from here, not from the spawn.
        limit_from = time.monotonic()
        if spec.pre_idle_seconds:
            # P4-16 item 8: service records and the connection sampler run; nothing loads the stack yet.
            from_ns, until_ns = hold_for(spec.pre_idle_seconds)
            attempt.record["pre_idle"] = {"seconds": spec.pre_idle_seconds, "from_ns": from_ns, "until_ns": until_ns}
            attempt.save()
        if spec.hold():
            from_ns, until_ns = hold_for(spec.duration_seconds)
            held = {"mode": "idle", "sessions": 0, "duration_seconds": spec.duration_seconds,
                    "hold_from_ns": from_ns, "hold_until_ns": until_ns}
            (run_dir / "hold.json").write_text(json.dumps(held, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            attempt.record["hold"] = held
            exit_code = 0
        else:
            proc = (spawn_scrape if scrape_argv else spawn_loadgen)(
                scrape_argv or argv,
                cwd=str(root),
                env=os.environ.copy(),
                stdout=log_handle,
                preexec_fn=pin_loadgen,
            )
        try:
            exit_code = exit_code if proc is None else proc.wait(
                timeout=max(0.0, limit - (time.monotonic() - limit_from)))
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

    if spec.starts_loadgen():
        attempt.record["loadgen_exit_code"] = exit_code
    checker = load_checker()
    service_problem = watch.error
    try:
        events, state = checker.read_service_files(Path(attempt.out) / "services")
        attempt.record["services_observed"] = checker.service_summary(events, state)
    except ValueError as exc:
        service_problem = service_problem or str(exc)
    if not spec.starts_loadgen():
        return _finish_without_loadgen(spec, attempt, run_dir, checker, exit_code, timed_out, limit,
                                       service_problem, held)
    result = (load_cachereads() if spec.mode == "reads" else checker).check_result(run_dir)
    if spec.mode == "reads" and not result.problems:
        (run_dir / "reads.json").write_text(
            json.dumps(load_cachereads().figures(run_dir), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    conn_problems = []
    summary_path = run_dir / "summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if spec.mode != "reads":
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


def scrape_lag_limit_ns(checker) -> int:
    """The scrape sender's lag limit: P4-3's load generator limit (checker.LAG_LIMIT_US), in ns."""
    return checker.LAG_LIMIT_US * 1000


def _finish_without_loadgen(spec, attempt, run_dir, checker, exit_code, timed_out, limit, service_problem, held):
    """The verdict of a hold (idle 0) or a scrape attempt: no load generator ran, so the P4-3 checks do not apply."""
    causes = []
    if spec.hold():
        complete = isinstance(held, dict) and (
            held["hold_until_ns"] - held["hold_from_ns"] >= int(round(float(spec.duration_seconds) * 1e9)))
        attempt.record["instrument_verdict"] = "within" if complete else "unknown"
        if not complete:
            causes.append("the hold did not complete")
        events_problem = _service_events_problem(attempt, checker)
        if events_problem:
            causes.append(events_problem)
    else:
        attempt.record["scrape_exit_code"] = exit_code
        scrape = _load_scrape()
        summary = scrape.summarize(
            run_dir,
            endpoints=[row["name"] for row in attempt.record["scrape"]["endpoints"]],
            rate=spec.scrape_rate_per_endpoint,
            window_s=spec.window_seconds,
            lag_limit_ns=scrape_lag_limit_ns(checker),
            cpus=PIN_CPUS,
        )
        (run_dir / "summary.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        attempt.record["scrape_summary"] = {
            key: summary.get(key)
            for key in ("order", "cpu_affinity", "requests_per_endpoint", "errors_per_endpoint", "lag_ns")}
        lag_p99 = (summary.get("lag_ns") or {}).get("p99")
        if lag_p99 is None:
            attempt.record["instrument_verdict"] = "unknown"
        elif lag_p99 > scrape_lag_limit_ns(checker):
            attempt.record["instrument_verdict"] = "beyond"
        else:
            attempt.record["instrument_verdict"] = "within"
        if timed_out:
            causes.append(f"wall-clock limit exceeded ({_number(limit)}s)")
        elif exit_code not in (0, None):
            causes.append(f"scrape exit {exit_code}")
        causes.extend(summary.get("problems") or [])
    if service_problem:
        causes.append(f"service watch: {service_problem}")
    if causes:
        _remember(attempt, "; ".join(causes))
        attempt.save()
        return 1
    attempt.save()
    return 0


def read_prereg(path) -> tuple[dict, str]:
    """prereg.json and the SHA-256 of its bytes, read once before the schedule."""
    raw = Path(path).read_bytes()
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("prereg.json is not an object")
    return data, sha256_bytes(raw)


def prereg_cell_problem(prereg: dict, cell) -> str | None:
    """perfkit.cell_view's rule, checked before anything starts."""
    cells = prereg.get("cells")
    if cell is None:
        return "prereg.json has cells; name one with --cell" if cells is not None else None
    if not isinstance(cells, dict) or not isinstance(cells.get(cell), dict):
        return f"prereg.json has no cell {cell}"
    return None


def execute_attempt(spec: AttemptSpec, *, measurement=None, root: Path | None = None, images=None,
                    planned=None) -> int:
    """One attempt. With --prereg the digest is read here, once, unless the caller already read prereg.json before
    its schedule and passes ``planned`` = (document, digest): a multi-cell schedule (``plan``) reads it once, so a file
    changed after the schedule began is refused by perfkit before compose for every later cell."""
    refused = label_problem(spec.label, spec.prereg) or spec.problem()
    if refused is None and spec.prereg_cell is not None and not spec.prereg:
        refused = "--cell needs --prereg"
    if refused is None and planned is not None and not spec.prereg:
        refused = "a planned digest needs --prereg"
    if refused:
        print(refused, file=sys.stderr)
        return 2
    if spec.prereg:
        if planned is None:
            try:
                planned = read_prereg(spec.prereg)
            except (OSError, ValueError) as exc:
                print(f"prereg.json is unreadable: {exc}", file=sys.stderr)
                return 2
        prereg_doc, planned = planned
        refused = prereg_cell_problem(prereg_doc, spec.prereg_cell)
        if refused:
            print(refused, file=sys.stderr)
            return 2
    root = Path(root) if root is not None else repo_root()
    rejected = reject_images(images, spec.side)
    if rejected:
        print(rejected, file=sys.stderr)
        return 2
    images_path = images_argument(images)
    handed, rejected = perfkit_images(images, spec.label, root)
    if rejected:
        print(rejected, file=sys.stderr)
        return 2
    setup_errors = ()
    if measurement is None:
        kit = load_perfkit()
        if kit is None:
            print("perfkit.py is not available", file=sys.stderr)
            return 2
        measurement = kit.run_measurement
        setup_errors = (kit.SetupError,)
    override = spec.override_kwargs()

    def measure(attempt, records):
        return run_measure(spec, attempt, records, root, Path(images_path))

    extra = {}
    if spec.prereg:
        # The digest read above is the planned one: perfkit refuses the run before compose when the file changed.
        extra = {"prereg_path": str(Path(spec.prereg).expanduser().resolve()), "planned_digest": planned}
        if spec.prereg_cell is not None:
            extra["prereg_cell"] = spec.prereg_cell
    kind = single_run_kind(spec, prereg_doc if spec.prereg else None)
    if spec.variant is not None:
        extra["variant"] = spec.variant
    if spec.experiment_parameters is not None:
        extra["experiment_parameters"] = list(spec.experiment_parameters)
    with in_root(root, [handed]):
        try:
            code = measurement(
                spec.label,
                side=spec.side,
                kind=kind,
                device_side=DEVICE_SIDE,
                override_kwargs=override,
                parameters=spec.prereg_parameters() if spec.prereg else spec.parameters(),
                images=handed,
                root=root,
                measure=measure,
                **extra,
            )
        except setup_errors as exc:
            # A refusal perfkit raises before compose (for example FRJ_PERF_MANIFEST unset for a counted label) is
            # one line on stderr instead of a traceback with local paths; the exit code stays 1, as before.
            print(f"run refused: {exc}", file=sys.stderr)
            return 1
    return 0 if code is None else int(code)


def single_run_kind(spec: AttemptSpec, prereg_doc) -> str:
    """The attempt kind of a single run: the frozen go-vs-java, unless the run is one variant of a Java-only prereg
    cell (that cell's kind) or appends JVM options (java-only: perfkit refuses java_opts_append on go-vs-java)."""
    if isinstance(prereg_doc, dict):
        cells = prereg_doc.get("cells")
        view = cells.get(spec.prereg_cell) if isinstance(cells, dict) and spec.prereg_cell is not None else prereg_doc
        if isinstance(view, dict) and view.get("kind", prereg_doc.get("kind")) in JAVA_KINDS and spec.later_values():
            return view.get("kind", prereg_doc.get("kind"))
    if spec.variant is not None or spec.java_opts or spec.jvm_records:
        return "java-only"
    return "go-vs-java"


def spec_from_prereg_cell(parameters: dict, cell: str | None, overrides: dict | None) -> AttemptSpec:
    """The spec a ``pairs`` run measures, from the cell's preregistered parameters.

    Every key must be one the runner knows, and the spec's prereg_parameters() must give the cell's parameters back
    (pairs and first aside), so no preregistered value is silently ignored. Label and side are filled per run.
    """
    if not isinstance(parameters, dict):
        raise ValueError("the cell has no parameters")
    unknown = sorted(set(parameters) - set(CELL_PARAMETER_KEYS) - set(SCHEDULE_KEYS))
    if unknown:
        raise ValueError(f"cell parameter {unknown[0]} is not a loadgen runner parameter")
    values = {key: parameters[key] for key in CELL_PARAMETER_KEYS if key in parameters}
    if "mode" not in values:
        raise ValueError("the cell names no mode")
    values["rest_read"] = bool(values.get("rest_read", False))
    overrides = overrides or {}
    for key in OVERRIDE_FIELDS:
        if overrides.get(key) is not None:
            values[key] = overrides[key]
    spec = AttemptSpec(label="", side="go", cell=cell, prereg="prereg", prereg_cell=cell, **values)
    expected = {key: value for key, value in parameters.items() if key not in SCHEDULE_KEYS}
    if spec.prereg_parameters() != expected:
        raise ValueError("the cell's parameters do not round-trip through the runner")
    problem = spec.problem()
    if problem:
        raise ValueError(problem)
    return spec


def _guarded(call):
    """A pair half that raises is a failed run (exit 2); the schedule goes on."""
    def run(label, **kwargs):
        try:
            code = call(label, **kwargs)
        except Exception as exc:
            print(f"{label}: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 2
        return 0 if code is None else int(code)
    return run


def cmd_pairs(prereg, cell, prefix: str, *, images=None, only_pairs=None, measurement=None, kit=None,
              root: Path | None = None, images_a=None, images_b=None, image_set_a: str = "go",
              image_set_b: str = "java") -> int:
    """The AB/BA schedule of one prereg.json cell. By default A is the Go image set and B the Java one of one
    images.json, devices Go.

    perfkit.run_pairs reads prereg.json once, checks every planned run against the cell (identical parameters,
    overrides and limits on both halves) before the first one, and runs pair k in pairs(n, first) order.
    ``only_pairs`` repeats single pairs with their real index and order. A failed half does not stop the schedule.

    P4-17: ``images_a``/``images_b`` (each defaulting to ``images``) and ``image_set_a``/``image_set_b`` give each
    variant its own images.json and image set. Each file is checked against its own variant's image set, and each
    half runs on, and records, its own variant's file. The runner declares no kind: perfkit derives it from the two
    variants (go-vs-java; java-only for two Java files; aa for one file twice) and refuses a prereg.json that
    disagrees.
    """
    refused = label_problem(prefix, prereg)
    if refused:
        print(refused, file=sys.stderr)
        return 2
    root = Path(root) if root is not None else repo_root()
    chosen = {"A": (images if images_a is None else images_a, image_set_a),
              "B": (images if images_b is None else images_b, image_set_b)}
    variants = {}
    own_images = {}
    for letter, (path, image_set) in chosen.items():
        if image_set not in IMAGE_SETS:
            print(f"variant {letter} image set must be go or java, got {image_set!r}", file=sys.stderr)
            return 2
        rejected = reject_images(path, image_set)
        if rejected:
            print(f"variant {letter}: {rejected}", file=sys.stderr)
            return 2
        handed, rejected = perfkit_images(path, prefix, root)
        if rejected:
            print(f"variant {letter}: {rejected}", file=sys.stderr)
            return 2
        variants[letter] = {"image_set": image_set, "images": handed}
        own_images[letter] = images_argument(path)
    try:
        prereg_doc, digest = read_prereg(prereg)
    except (OSError, ValueError) as exc:
        print(f"prereg.json is unreadable: {exc}", file=sys.stderr)
        return 2
    refused = prereg_cell_problem(prereg_doc, cell)
    if refused:
        print(refused, file=sys.stderr)
        return 2
    entry = prereg_doc["cells"][cell] if cell is not None else prereg_doc
    parameters = entry.get("parameters", prereg_doc.get("parameters"))
    overrides = entry.get("overrides", prereg_doc.get("overrides"))
    try:
        template = spec_from_prereg_cell(parameters, cell, overrides)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    template.prereg = str(Path(prereg).expanduser().resolve())
    n, first = parameters.get("pairs"), parameters.get("first")
    if kit is None:
        kit = load_perfkit()
        if kit is None:
            print("perfkit.py is not available", file=sys.stderr)
            return 2
    cell_kind = entry.get("kind", prereg_doc.get("kind"))
    variant_key = entry.get("variant_key", prereg_doc.get("variant_key"))
    variant_values = entry.get("variants", prereg_doc.get("variants"))
    if cell_kind in JAVA_KINDS and variant_key not in (None, "image_set"):
        # P5-1 Scope 2: a Java-only cell whose variant key is an override (java_opts_append.<service>, a memory
        # limit, gateway_cpus) hands each variant the cell's overrides with that variant's value, as perfkit's prereg
        # comparison expects them; run_pairs takes a variant's overrides from the variant when it names them.
        view = kit.cell_view(prereg_doc, cell)
        for letter in variants:
            try:
                variants[letter]["overrides"] = kit._with_variant(view, {"variant": letter}, "overrides")
            except kit.CheckFailed as exc:
                print(f"pairs refused: {exc}", file=sys.stderr)
                return 2
    inner = _guarded(measurement if measurement is not None else kit._run_pair_measurement)

    def runner_call(label, **kwargs):
        # The measured spec comes from this runner's read of prereg.json; run_pairs read it again for the digest
        # every half carries. A file changed between the two reads refuses every half.
        if kwargs.get("planned_digest") != digest:
            print(f"{label}: prereg.json changed after the runner read it", file=sys.stderr)
            return 2
        return inner(label, **kwargs)

    def measure(attempt, records):
        spec = template.copy(label=attempt.label, side=attempt.record["side"], pair=attempt.record.get("pair"))
        letter = attempt.record.get("variant")
        if (cell_kind in JAVA_KINDS and variant_key in OVERRIDE_FIELDS and isinstance(variant_values, dict)
                and letter in variant_values):
            # P5-1: the runner's own record of a Java-only half carries that variant's memory limit, as perfkit's.
            spec = spec.copy(**{variant_key: variant_values[letter]})
        return run_measure(spec, attempt, records, root, Path(variant_images(attempt)))

    def variant_images(attempt):
        # The half measures with the images.json of the variant perfkit recorded for it.
        letter = attempt.record.get("variant")
        if letter in own_images:
            return own_images[letter]
        if own_images["A"] == own_images["B"]:
            return own_images["A"]
        raise RuntimeError(f"{attempt.label}: the attempt records no variant, so its images.json is unknown")

    try:
        with in_root(root, [variant["images"] for variant in variants.values()]):
            codes = kit.run_pairs(
                template.prereg, variants, n, first, label_prefix=prefix, run_measurement=runner_call, root=root,
                measure=measure, cell=cell, only_pairs=only_pairs,
            )
    except (kit.SetupError, kit.CheckFailed) as exc:
        print(f"pairs refused: {exc}", file=sys.stderr)
        return 2
    labels = [f"{prefix}p{k}-{letter.lower()}" for k, letter in kit.pairs(n, first)
              if only_pairs is None or k in only_pairs]
    print(f"{'label':<44} {'exit':>6}  verdict")
    for label, code in zip(labels, codes):
        print(f"{label:<44} {code:6d}  {'passed' if code == 0 else 'failed'}")
    return 0 if all(code == 0 for code in codes) else 1


def sweep_summary_path(root: Path, prefix: str) -> Path:
    """build/perf/<prefix>sweep.json: beside the level attempts, not an attempt itself."""
    return Path(root) / "build" / "perf" / f"{prefix}sweep.json"


def level_summary(root: Path, label: str):
    """The level attempt's loadgen summary.json, or None."""
    path = load_labkit(root).default_out(root, "perf", label) / "loadgen" / "summary.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cmd_sweep(template: AttemptSpec, prefix: str, schedule, threshold_us, *, metric="receipt",
              rate_per_session=None, images=None, measurement=None, root: Path | None = None, summary_of=None,
              out=None) -> int:
    """P5-1 Scope 5: open-loop levels up ``schedule`` (session counts), one attempt per level labelled
    ``<prefix>s<sessions>``, until the first level that does not hold (sweep.py's rule: exit 0, summary not void and
    without failure, steady-window p99 of ``metric`` at most ``threshold_us``, no timeout, receipt-less failure or
    error). Every level run is an attempt. The rate is the same at every level, or ``rate_per_session`` times the
    level's sessions. With --prereg the digest is read once, before the first level, and every level is compared
    with the sweep's preregistered parameters (AttemptSpec.prereg_parameters). The decision goes to
    build/perf/<prefix>sweep.json (or ``out``) and is printed; exit 0 when the sweep ran (whatever level held), 2
    when nothing could start, 1 when a level could not be run at all."""
    sweep = load_sweep()
    try:
        levels = sweep.check_plan(schedule, threshold_us, metric)
    except sweep.SweepError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if rate_per_session is not None and (_not_number(rate_per_session) or rate_per_session <= 0):
        print("rate_per_session must be a number greater than 0", file=sys.stderr)
        return 2
    if (rate_per_session is None) == (template.rate is None):
        print("a sweep needs exactly one of --rate and --rate-per-session", file=sys.stderr)
        return 2
    # A phase-3 or phase-4 prefix is refused below: the sweep record is a P5-1 option (later_problem).
    refused = label_problem(prefix, template.prereg)
    if refused:
        print(refused, file=sys.stderr)
        return 2
    root = Path(root) if root is not None else repo_root()
    plan = {"schedule": levels, "threshold_us": threshold_us, "metric": metric, "rate_per_session": rate_per_session}
    first = template.copy(label=sweep.level_label(prefix, levels[0]), mode="open", sessions=levels[0],
                          rate=template.rate if rate_per_session is None else rate_per_session * levels[0],
                          sweep=dict(plan, index=0))
    problem = first.problem()
    if problem:
        print(problem, file=sys.stderr)
        return 2
    planned = None
    if template.prereg:
        try:
            planned = read_prereg(template.prereg)
        except (OSError, ValueError) as exc:
            print(f"prereg.json is unreadable: {exc}", file=sys.stderr)
            return 2
        refused = prereg_cell_problem(planned[0], template.prereg_cell)
        if refused:
            print(refused, file=sys.stderr)
            return 2
    summary_of = summary_of or (lambda label: level_summary(root, label))
    broken = []

    def run_level(index, sessions, label):
        spec = first.copy(label=label, sessions=sessions,
                          rate=template.rate if rate_per_session is None else rate_per_session * sessions,
                          sweep=dict(plan, index=index))
        try:
            code = execute_attempt(spec, measurement=measurement, root=root, images=images, planned=planned)
        except Exception as exc:
            print(f"{label}: {type(exc).__name__}: {exc}", file=sys.stderr)
            code = 1
        if code == 2:
            broken.append(label)
        return code, summary_of(label)

    result = sweep.run_sweep(levels, threshold_us, run_level, prefix, metric)
    result.update(label_prefix=prefix, rate=template.rate, rate_per_session=rate_per_session,
                  prereg_sha256=planned[1] if planned else None, prereg_cell=template.prereg_cell,
                  variant=template.variant)
    path = Path(out) if out is not None else sweep_summary_path(root, prefix)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{'label':<44} {'exit':>6} {'p99_us':>10}  verdict")
    for row in result["levels"]:
        print(f"{row['label']:<44} {row['exit_code']:6d} {str(row['p99_us']):>10}  "
              f"{'holds' if row['holds'] else 'stops: ' + '; '.join(row['reasons'])}")
    print(f"held sessions: {result['held_sessions']} ({result['stop_reason']})")
    return 1 if broken else 0


def load_plan() -> tuple[dict, str]:
    raw = plan_file().read_bytes()
    return json.loads(raw), sha256_bytes(raw)


def plan_prereg_cell(cell: dict) -> str:
    """The prereg.json cell of a plan cell under ``plan --prereg``: its name without the side, shared by both sides."""
    return str(cell["name"]).replace("{side}-", "").replace("{side}", "")


def spec_from_cell(cell: dict, side: str, prefix: str, prereg=None) -> AttemptSpec:
    name = str(cell["name"]).replace("{side}", side)
    mode = cell["mode"]
    extra = {}
    if prereg:
        extra = {"prereg": prereg, "prereg_cell": plan_prereg_cell(cell)}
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
        **extra,
    )


def cmd_plan(side: str, prefix: str, *, measurement=None, root: Path | None = None, images=None, cells=None,
             prereg=None) -> int:
    """One attempt per plan cell for ``side``. ``cells`` (names with ``{side}`` replaced) limits the run to those
    cells, for example to repeat one cell; an earlier attempt of that cell stays published and listed.
    With ``prereg`` each plan cell is compared with the prereg.json cell named by plan_prereg_cell."""
    refused = label_problem(prefix, prereg)
    if refused:
        print(f"label prefix {prefix}: {refused}", file=sys.stderr)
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
    specs = [spec_from_cell(cell, side, prefix, prereg) for cell in plan["cells"]]
    specs = [spec for spec in specs if not cells or spec.cell in cells]
    planned = None
    if prereg:
        # P4-16 item 2: the digest is read once, before the first run of the schedule, and every cell is checked
        # against this read before anything starts; perfkit refuses a later cell whose file no longer matches it.
        try:
            planned = read_prereg(prereg)
        except (OSError, ValueError) as exc:
            print(f"prereg.json is unreadable: {exc}", file=sys.stderr)
            return 2
        for spec in specs:
            refused = prereg_cell_problem(planned[0], spec.prereg_cell)
            if refused:
                print(f"{spec.label}: {refused}", file=sys.stderr)
                return 2
    rows = []
    failed = False
    for spec in specs:
        try:
            code = execute_attempt(spec, measurement=measurement, root=root, images=images, planned=planned)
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
    _add_new(parser)


def _add_prereg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--prereg", default=None, metavar="PATH",
                        help="prereg.json: digest read before the run, compared by perfkit before compose")
    parser.add_argument("--cell", dest="prereg_cell", default=None, help="the prereg.json cell of this run")


def _add_new(parser: argparse.ArgumentParser, *, memory=True) -> None:
    """P4-16 options. Each defaults to the P4-3 behaviour."""
    if memory:
        parser.add_argument("--control-api-mem-limit-mib", type=int, default=None)
    parser.add_argument("--pre-idle-seconds", type=float, default=None,
                        help="hold this long after the service records and the connection sampler start")
    parser.add_argument("--per-command-records", action="store_true", default=None)
    parser.add_argument("--hop-readout", action="store_true", default=None)
    _add_prereg(parser)
    _add_later(parser)


def _service_value(text: str) -> tuple[str, str]:
    service, sep, value = str(text).partition("=")
    if not sep or not service or not value:
        raise argparse.ArgumentTypeError(f"expected SERVICE=VALUE, got {text!r}")
    return service, value


def _add_later(parser: argparse.ArgumentParser) -> None:
    """P5-1 options, accepted only with a p5-, p6- or p7- label."""
    parser.add_argument("--java-opts", type=_service_value, action="append", default=None, metavar="SERVICE=OPTIONS",
                        help="JVM options appended to SERVICE's JAVA_TOOL_OPTIONS (repeatable)")
    parser.add_argument("--jvm-record", type=_service_value, action="append", default=None,
                        metavar="SERVICE=KIND[,KIND]", help="JVM records of SERVICE: gc, jfr, nmt (repeatable)")
    parser.add_argument("--experiment-parameter", action="append", default=None, metavar="FLAG",
                        help="a JVM flag whose final value may change (repeatable; with --prereg, prereg.json's list)")
    parser.add_argument("--dispatcher-mem-limit-mib", type=int, default=None)
    parser.add_argument("--gateway-cpus", type=int, default=None, help="1 (plan lab) or 2 (plan gateways-2cpu)")
    parser.add_argument("--variant", default=None, choices=VARIANTS,
                        help="the variant of the Java-only --prereg cell this run measures")
    parser.add_argument("--pids-limit", type=int, default=None,
                        help="pids_limit of every application service (128 to 65536; P5-15)")
    parser.add_argument("--native-period", type=int, default=None, dest="native_period_s",
                        help="period in seconds of the native-memory record (--jvm-record SERVICE=...,native)")
    parser.add_argument("--jvm-settings", type=_service_value, action="append", default=None,
                        metavar="SERVICE=PATH",
                        help="committed, repository-relative .jfc for SERVICE's jfr record (repeatable; P5-15)")
    parser.add_argument("--thread-prefix", action="append", default=None, dest="thread_prefixes", metavar="PREFIX",
                        help="thread-name prefix counted on every Java application service (repeatable; P5-15)")
    parser.add_argument("--expect", type=_service_value, action="append", default=None, metavar="KEY=VALUE",
                        help="cgroup_root.<service>=TEXT or threads.<service>.<prefix>=N (or a JSON per-variant "
                             "count); an unmet expectation voids the attempt (repeatable; P5-15)")


def _later_values(args) -> dict:
    java_opts = None
    if args.java_opts:
        java_opts = {}
        for service, value in args.java_opts:
            java_opts[service] = f"{java_opts[service]} {value}" if service in java_opts else value
    jvm_records = None
    if args.jvm_record:
        jvm_records = {}
        for service, value in args.jvm_record:
            jvm_records.setdefault(service, []).extend(kind for kind in value.split(",") if kind)
    jvm_settings = None
    if getattr(args, "jvm_settings", None):
        jvm_settings = {}
        for service, path in args.jvm_settings:
            if service in jvm_settings:
                raise SystemExit(f"--jvm-settings names {service} twice")
            jvm_settings[service] = path
    expect = None
    if getattr(args, "expect", None):
        expect = {}
        for key, text in args.expect:
            try:
                expect[key] = json.loads(text)
            except ValueError:
                expect[key] = text
            if isinstance(expect[key], (float, list)) or expect[key] is None:
                expect[key] = text
    classload_features = None
    if jvm_records and any("classload" in kinds for kinds in jvm_records.values()) and getattr(args, "images", None):
        # P5-15 AM5.1: the classload record's tag set follows the Java features of the run's images.
        try:
            classload_features = load_jvmrec().java_features([args.images])
        except (OSError, ValueError) as exc:
            raise SystemExit(f"--jvm-record SERVICE=classload: {exc}")
    return {"java_opts": java_opts, "jvm_records": jvm_records, "experiment_parameters": args.experiment_parameter,
            "dispatcher_mem_limit_mib": args.dispatcher_mem_limit_mib, "gateway_cpus": args.gateway_cpus,
            "variant": args.variant, "pids_limit": args.pids_limit, "native_period_s": args.native_period_s,
            "jvm_settings": jvm_settings, "thread_prefixes": getattr(args, "thread_prefixes", None),
            "expect": expect, "classload_features": classload_features}


def _new_values(args) -> dict:
    values = {"pre_idle_seconds": args.pre_idle_seconds, "prereg": args.prereg, "prereg_cell": args.prereg_cell}
    if hasattr(args, "control_api_mem_limit_mib"):
        values["control_api_mem_limit_mib"] = args.control_api_mem_limit_mib
    for key in ("per_command_records", "hop_readout"):
        if getattr(args, key, None) is not None:
            values[key] = getattr(args, key)
    values.update(_later_values(args))
    return values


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
    _add_new(rest_p, memory=False)
    _add_images(rest_p)

    scrape_p = sub.add_parser("scrape", help="one scrape-load attempt (control window and scrape window)")
    _add_common(scrape_p)
    scrape_p.add_argument("--rate-per-endpoint", type=float, required=True)
    scrape_p.add_argument("--window", type=float, required=True, help="seconds of each window")
    scrape_p.add_argument("--settle", type=float, required=True, help="seconds between the two windows")
    scrape_p.add_argument("--order", required=True, choices=("control-first", "scrape-first"))
    _add_images(scrape_p)

    reads_p = sub.add_parser("reads", help="one attempt of reads of finished commands at a fixed rate")
    _add_common(reads_p)
    reads_p.add_argument("--sessions", type=int, required=True)
    reads_p.add_argument("--read-ids", type=int, required=True, help="finished commands the reads go through in turn")
    reads_p.add_argument("--rate", type=float, required=True, help="reads per second")
    reads_p.add_argument("--warmup", type=int, required=True)
    reads_p.add_argument("--steady", type=int, required=True)
    reads_p.add_argument("--timeout-ms", type=int, default=None)
    reads_p.add_argument("--observers", type=int, default=None, help="console sockets, at most one per session")
    reads_p.add_argument("--observer-rate", type=float, default=None, help="command requests per second and socket")
    reads_p.add_argument("--adapter-delay-ms", type=int, default=None)
    _add_images(reads_p)

    pairs_p = sub.add_parser("pairs", help="the AB/BA pair schedule of one prereg.json cell (default: A Go, B Java)")
    pairs_p.add_argument("--prereg", required=True, metavar="PATH")
    pairs_p.add_argument("--cell", required=True)
    pairs_p.add_argument("--label-prefix", required=True)
    pairs_p.add_argument("--only-pair", type=int, action="append", default=None,
                         help="run only this pair index, in its own order (repeatable)")
    pairs_p.add_argument("--images", default=None, metavar="PATH",
                         help="images.json of both variants unless --images-a/--images-b name their own")
    pairs_p.add_argument("--images-a", default=None, metavar="PATH", help="variant A's images.json (default --images)")
    pairs_p.add_argument("--images-b", default=None, metavar="PATH", help="variant B's images.json (default --images)")
    pairs_p.add_argument("--image-set-a", default="go", choices=IMAGE_SETS, help="variant A's image set (default go)")
    pairs_p.add_argument("--image-set-b", default="java", choices=IMAGE_SETS,
                         help="variant B's image set (default java)")

    sweep_p = sub.add_parser("sweep", help="open-loop levels up a session schedule until one does not hold (P5-1)")
    sweep_p.add_argument("--side", required=True, choices=("go", "java"))
    sweep_p.add_argument("--gateway-mem-limit-mib", type=int, default=None)
    _add_new(sweep_p)
    sweep_p.add_argument("--label-prefix", required=True, help="each level is <prefix>s<sessions>")
    sweep_p.add_argument("--schedule", required=True, help="strictly increasing session counts, comma-separated")
    sweep_p.add_argument("--threshold-us", type=int, required=True, help="steady-window p99 limit in microseconds")
    sweep_p.add_argument("--metric", default="receipt", choices=("receipt", "ack"))
    rate = sweep_p.add_mutually_exclusive_group(required=True)
    rate.add_argument("--rate", type=float, default=None, help="commands per second, the same at every level")
    rate.add_argument("--rate-per-session", type=float, default=None,
                      help="commands per second per session (the level's rate is this times its sessions)")
    sweep_p.add_argument("--warmup", type=float, required=True)
    sweep_p.add_argument("--steady", type=float, required=True)
    sweep_p.add_argument("--timeout-ms", type=int, default=None)
    sweep_p.add_argument("--out", default=None, metavar="PATH", help="the decision (default build/perf/<prefix>sweep.json)")
    _add_images(sweep_p)

    plan_p = sub.add_parser("plan", help="every self-test cell for one side")
    plan_p.add_argument("--side", required=True, choices=("go", "java"))
    plan_p.add_argument("--label-prefix", required=True)
    plan_p.add_argument("--cell", action="append", default=None, help="run only this cell (repeatable)")
    plan_p.add_argument("--prereg", default=None, metavar="PATH",
                        help="prereg.json whose cells are the plan cells without the side")
    _add_images(plan_p)

    publish_p = sub.add_parser("publish", help="publish attempts and write the evidence README")
    publish_p.add_argument("--prefix", required=True)
    publish_p.add_argument("--to", required=True)
    _add_images(publish_p)

    args = parser.parse_args(argv)
    if args.cmd == "build":
        return cmd_build(repo_root())
    if args.cmd == "plan":
        if args.prereg is not None:
            return cmd_plan(args.side, args.label_prefix, images=args.images, cells=args.cell, prereg=args.prereg)
        return cmd_plan(args.side, args.label_prefix, images=args.images, cells=args.cell)
    if args.cmd == "pairs":
        if args.images is None and (args.images_a is None or args.images_b is None):
            parser.error("pairs needs --images, or both --images-a and --images-b")
        return cmd_pairs(args.prereg, args.cell, args.label_prefix, images=args.images, only_pairs=args.only_pair,
                         images_a=args.images_a, images_b=args.images_b, image_set_a=args.image_set_a,
                         image_set_b=args.image_set_b)
    if args.cmd == "publish":
        return publish_main(["--prefix", args.prefix, "--to", args.to, "--images", args.images])
    if args.cmd == "sweep":
        try:
            schedule = [int(part) for part in args.schedule.split(",")]
        except ValueError:
            parser.error(f"--schedule must list integers, got {args.schedule!r}")
        template = AttemptSpec(
            label=args.label_prefix,
            side=args.side,
            mode="open",
            cell=None,
            rate=args.rate,
            warmup_seconds=args.warmup,
            steady_seconds=args.steady,
            timeout_ms=args.timeout_ms,
            gateway_mem_limit_mib=args.gateway_mem_limit_mib,
            **_new_values(args),
        )
        return cmd_sweep(template, args.label_prefix, schedule, args.threshold_us, metric=args.metric,
                         rate_per_session=args.rate_per_session, images=args.images, out=args.out)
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
            **_new_values(args),
        )
    elif args.cmd == "reads":
        spec = AttemptSpec(
            label=args.label,
            side=args.side,
            mode="reads",
            sessions=args.sessions,
            rate=args.rate,
            warmup_seconds=args.warmup,
            steady_seconds=args.steady,
            timeout_ms=args.timeout_ms,
            gateway_mem_limit_mib=args.gateway_mem_limit_mib,
            read_ids=args.read_ids,
            observers=args.observers,
            observer_rate=args.observer_rate,
            adapter_delay_ms=args.adapter_delay_ms,
            **_new_values(args),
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
            **_new_values(args),
        )
    elif args.cmd == "scrape":
        spec = AttemptSpec(
            label=args.label,
            side=args.side,
            mode="scrape",
            cell=None,
            scrape_rate_per_endpoint=args.rate_per_endpoint,
            window_seconds=args.window,
            settle_seconds=args.settle,
            scrape_order=args.order,
            gateway_mem_limit_mib=args.gateway_mem_limit_mib,
            **_new_values(args),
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
            **_new_values(args),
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
