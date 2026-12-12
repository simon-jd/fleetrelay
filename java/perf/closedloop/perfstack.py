"""Adapter from the closed-loop runner to perfkit.

``load_perfkit`` imports ``java/perf/perfkit.py`` from a repository root.
``make_run_side`` returns the ``run_side(side, run_label, body)`` callback
``closedloop.run_attempt`` calls. The callback calls
``perfkit.run_measurement`` and, inside ``measure``, builds the ``Stack`` the
workload drives. It does not start or stop the stack itself.
"""

from __future__ import annotations

import importlib.util
import inspect
import os
import subprocess
import time
from pathlib import Path

import closedloop

# After the workload, the stack stays up this long before ``measure`` returns,
# so every sampler (pgconn samples every 5 s, cgroup every 1 s) has a sample at
# or after the counted window's end before perfkit stops the samplers.
SAMPLER_TAIL_SECONDS = 6.0

# Record fields read from what ``perfkit.up`` returns. The signature test
# checks that each name appears in ``up``'s source.
RECORD_FIELDS = (
    'address',
    'name',
    'image_id',
    'started_at',
    'ready_monotonic',
    'ready_wall_ns',
)

READYZ_SERVICES = ('control-api', 'gateway-a', 'gateway-b', 'dispatcher')
STARTED_AT_SERVICES = (
    'postgres',
    'redis',
    'control-api',
    'dispatcher',
    'gateway-a',
    'gateway-b',
)
DEVICE_SERVICES = ('device-1', 'device-2', 'device-3', 'device-4')

# The workload's cores. Devices use 16-19. perfkit pins the attempt process,
# its samplers and its monitor to 28-31 and asks a load generator started from
# ``measure`` to use 20-27, so ``measure`` moves this process there for the
# workload and moves it back afterwards.
RUNNER_CPUS = tuple(range(20, 28))


# Affinity calls, module-level so tests replace them with a fake.
_getaffinity = os.sched_getaffinity
_setaffinity = os.sched_setaffinity
_sleep = time.sleep


class PerfkitNotFound(ImportError):
    """``java/perf/perfkit.py`` is not in the repository root that was asked for."""


def default_root() -> Path:
    """Repository root: three levels above this file's directory."""
    return Path(__file__).resolve().parents[3]


def record_fields():
    """Field names the adapter reads from a perfkit service record."""
    return RECORD_FIELDS


def load_perfkit(root=None):
    """Import ``<root>/java/perf/perfkit.py``.

    ``root`` defaults to the repository root. A missing file raises
    ``PerfkitNotFound`` and the message names that path.
    """
    root = default_root() if root is None else Path(root)
    path = (root / 'java' / 'perf' / 'perfkit.py').resolve()
    if not path.is_file():
        raise PerfkitNotFound(f'perfkit is not at {path}')
    spec = importlib.util.spec_from_file_location('fleetrelay_perfkit', path)
    if spec is None or spec.loader is None:
        raise PerfkitNotFound(f'perfkit is not at {path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def measurement_arguments(run_label, *, side, root, kind, images, measure, prereg_path=None, parameters=None,
                          planned_digest=None):
    """The positional and keyword arguments passed to ``run_measurement``.

    ``side`` is ``go`` or ``java``. ``kind`` is ``aa`` or ``go-vs-java``.
    ``device_side`` is ``go``: the device simulators are the Go images.

    With ``prereg_path``, perfkit also gets ``prereg_path``, ``parameters``
    (``closedloop.measurement_parameters``) and, when given, the
    ``planned_digest`` the attempt read before pair 0: perfkit then records
    prereg.json's SHA-256 when the run starts, refuses the run when that
    digest is not the planned one, and compares fingerprint, image ids,
    cpusets, limits, overrides and parameters with prereg.json before the
    stack is started. Without ``prereg_path`` the keywords are the six above.
    """
    args = (run_label,)
    kwargs = {
        'side': side,
        'root': root,
        'kind': kind,
        'device_side': 'go',
        'images': images,
        'measure': measure,
    }
    if prereg_path is not None and closedloop.RULES['prereg_arguments']:
        kwargs['prereg_path'] = prereg_path
        kwargs['parameters'] = dict(parameters or {})
        if planned_digest is not None:
            kwargs['planned_digest'] = planned_digest
    return args, kwargs


def pin_runner(setaffinity=None, getaffinity=None):
    """Pin the calling thread to logical CPUs 20-27 and return the affinity it got.

    Threads and subprocesses started afterwards inherit it.

    ``setaffinity`` and ``getaffinity`` default to ``os.sched_setaffinity`` and
    ``os.sched_getaffinity`` (through ``_setaffinity`` and ``_getaffinity``).
    Tests pass fakes. The return value is a sorted list of CPU ids, which each
    run.json records as ``runner_cpus``.
    """
    cpus = set(RUNNER_CPUS) if closedloop.RULES['runner_cpus'] else set()
    setaffinity = setaffinity or _setaffinity
    getaffinity = getaffinity or _getaffinity
    setaffinity(0, cpus)
    return sorted(int(cpu) for cpu in getaffinity(0))


def _default_run_process(argv):
    return subprocess.run(list(argv), capture_output=True, text=True)


def _psql_argv(container_name, query):
    argv = [
        'docker', 'exec', container_name,
        'psql', '-X', '-U', 'fleetrelay', '-d', 'fleetrelay',
        '-At', '--set', 'ON_ERROR_STOP=1', '-c', query,
    ]
    if not closedloop.RULES['psql_argv']:
        argv = [item for item in argv if item != '-X']
    return argv


def _sql_runner(container_name, run_process):
    def sql(query: str) -> str:
        completed = run_process(_psql_argv(container_name, query))
        code = completed.returncode
        if code != 0:
            err = completed.stderr
            text = err.strip() if isinstance(err, str) else str(err)
            raise closedloop.RunFailed(text or f'psql exited {code}')
        out = completed.stdout or ''
        return out.strip()

    return sql


def _numeric(service, key, value, *, wall):
    if wall:
        ok = isinstance(value, int) and not isinstance(value, bool)
    else:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if ok:
        return value
    if closedloop.RULES['require_ready_fields']:
        raise closedloop.RunFailed(f'{service}: {key} is missing or not numeric')
    return 0


def _readiness(records):
    best_mono = None
    best_wall = None
    for service in READYZ_SERVICES:
        row = records.get(service)
        if not isinstance(row, dict):
            if closedloop.RULES['require_ready_fields']:
                raise closedloop.RunFailed(f'{service}: ready record is missing')
            row = {}
        mono = _numeric(service, 'ready_monotonic', row.get('ready_monotonic'), wall=False)
        wall = _numeric(service, 'ready_wall_ns', row.get('ready_wall_ns'), wall=True)
        if best_mono is None:
            best_mono, best_wall = mono, wall
            continue
        if closedloop.RULES['readiness_latest']:
            replace = mono > best_mono
        else:
            # Removed rule: readiness is the earliest service, not the latest.
            replace = mono < best_mono
        if replace:
            best_mono, best_wall = mono, wall
    return best_mono, best_wall


def _started_at(records):
    started = {}
    for service in STARTED_AT_SERVICES:
        row = records.get(service)
        value = row.get('started_at') if isinstance(row, dict) else None
        if value is None or value == '':
            if closedloop.RULES['require_ready_fields']:
                raise closedloop.RunFailed(f'{service}: started_at is missing')
            value = '1970-01-01T00:00:00Z'
        started[service] = value
    return started


def _device_image_ids(records):
    images = {}
    for service in DEVICE_SERVICES:
        row = records.get(service)
        image_id = row.get('image_id') if isinstance(row, dict) else None
        if not isinstance(image_id, str) or image_id == '':
            raise closedloop.RunFailed(f'{service}: image_id is missing')
        images[service] = image_id
    return images


def _service_maps(records):
    addresses = {}
    image_ids = {}
    for service, row in records.items():
        if not isinstance(row, dict):
            continue
        address = row.get('address')
        if isinstance(address, str) and address != '':
            addresses[service] = address
        image_id = row.get('image_id')
        if isinstance(image_id, str) and image_id != '':
            image_ids[service] = image_id
    return addresses, image_ids


def _control_api_url(records):
    row = records.get('control-api')
    address = row.get('address') if isinstance(row, dict) else None
    if not isinstance(address, str) or address == '':
        raise closedloop.RunFailed('control-api: address is missing')
    port = 8080 if closedloop.RULES['container_address'] else 18080
    return f'http://{address}:{port}'


def _perf_attempt(attempt, root):
    out = Path(getattr(attempt, 'out'))
    try:
        return out.resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError as error:
        raise closedloop.RunFailed(
            f'perf attempt directory is outside the repository root: {out}'
        ) from error


class PerfStack:
    """Stack built from one ``run_measurement`` record map."""

    def __init__(
        self,
        *,
        control_api_url,
        readiness_monotonic,
        readiness_wall_ns,
        started_at,
        device_side_image_ids,
        addresses,
        image_ids,
        perf_attempt,
        sql,
        runner_cpus=None,
    ):
        self.control_api_url = control_api_url
        self.readiness_monotonic = readiness_monotonic
        self.readiness_wall_ns = readiness_wall_ns
        self.started_at = started_at
        self.device_side_image_ids = device_side_image_ids
        self.addresses = addresses
        self.image_ids = image_ids
        self.perf_attempt = perf_attempt
        self._sql = sql
        self.runner_cpus = runner_cpus

    def sql(self, query: str) -> str:
        return self._sql(query)


def _attempt_record(attempt):
    record = getattr(attempt, 'record', None)
    return record if isinstance(record, dict) else {}


def read_run_config(perfkit, attempt, records, *, inspect_container=None, read_text=None):
    """Limits, cpusets, plan and overrides of the running stack, for run.json.

    ``limits`` and ``cpusets`` are read from each container perfkit started
    (``docker inspect`` HostConfig, and for a running container its cgroup's
    ``cpuset.cpus.effective``, ``cpu.max`` and ``memory.max``, through
    perfkit's own readers). ``cpuset_plan``, ``overrides`` and
    ``override_sha256`` are what perfkit recorded for the attempt. Container
    ids are not part of the result, so the two sides of a pair compare equal
    when they ran with the same limits and cpusets.
    """
    inspect_container = inspect_container or perfkit.docker_inspect_container
    read_text = read_text or perfkit.read_host_text
    limits = {}
    cpusets = {}
    for service in sorted(records):
        row = records[service]
        container_id = row.get('container_id') if isinstance(row, dict) else None
        if not isinstance(container_id, str) or container_id == '':
            raise closedloop.RunFailed(f'{service}: container_id is missing')
        info = inspect_container(container_id)
        if isinstance(info, list):
            info = info[0]
        host = info.get('HostConfig') or {}
        pid = (info.get('State') or {}).get('Pid')
        live = perfkit.read_cgroup_limits(pid, read_text) if pid else {}
        limits[service] = {
            'nano_cpus': int(host.get('NanoCpus') or 0),
            'memory': int(host.get('Memory') or 0),
            'pids_limit': int(host.get('PidsLimit') or 0),
            'cpu.max': live.get('cpu.max'),
            'memory.max': live.get('memory.max'),
        }
        cpusets[service] = {
            'configured': host.get('CpusetCpus') or '',
            'effective': live.get('cpuset.cpus.effective'),
        }
    record = _attempt_record(attempt)
    return {
        'limits': limits,
        'cpusets': cpusets,
        'cpuset_plan': record.get('cpuset_plan'),
        'overrides': record.get('overrides'),
        'override_sha256': record.get('override_sha256'),
    }


def build_stack(records, attempt, root, run_process):
    """Build a ``PerfStack`` from perfkit's service records."""
    postgres = records.get('postgres') if isinstance(records, dict) else None
    name = postgres.get('name') if isinstance(postgres, dict) else None
    if not isinstance(name, str) or name == '':
        raise closedloop.RunFailed('postgres: name is missing')
    readiness_monotonic, readiness_wall_ns = _readiness(records)
    addresses, image_ids = _service_maps(records)
    return PerfStack(
        control_api_url=_control_api_url(records),
        readiness_monotonic=readiness_monotonic,
        readiness_wall_ns=readiness_wall_ns,
        started_at=_started_at(records),
        device_side_image_ids=_device_image_ids(records),
        addresses=addresses,
        image_ids=image_ids,
        perf_attempt=_perf_attempt(attempt, root),
        sql=_sql_runner(name, run_process),
    )


def make_run_side(perfkit, *, root, images, aa, run_process=None, pin=None, getaffinity=None,
                  setaffinity=None, sleep=None, inspect_container=None, read_text=None, prereg=None,
                  parameters=None, aa_image_set=None, java_kind=None, cell=None, hop_readout=False,
                  pair_count=None, first=None):
    """Return ``run_side(side, run_label, body, planned_digest=None) -> WorkloadResult``.

    The callback calls ``perfkit.run_measurement`` and nothing that brings the
    stack up or down around it. ``body`` runs inside ``measure``, while the
    stack is up. A non-zero ``run_measurement`` result fails the run, including
    when ``body`` already returned. An exception from ``body`` is raised again
    after ``run_measurement`` returns, so the attempt records that cause.

    ``run_measurement`` pins the process to its runner CPUs (28-31) before it
    calls ``measure``. ``measure`` first calls ``pin`` (default ``pin_runner``)
    so the workload runs on CPUs 20-27, stores the affinity ``pin`` read back
    as the stack's ``runner_cpus`` (each run.json records it), and on every
    exit path restores the affinity it found, so perfkit's cleanup runs where
    perfkit put it. After a workload that returned, the stack stays up for
    ``SAMPLER_TAIL_SECONDS`` so the samplers cover the counted window's end.
    Before the workload, ``read_run_config`` reads the stack's limits and
    cpusets; the stack carries them to run.json.

    With ``prereg`` (prereg.json's path) and ``parameters``, each call passes
    them and its ``planned_digest`` to ``run_measurement``
    (``measurement_arguments``), and the stack carries the ``prereg_sha256``
    perfkit recorded for the attempt. ``aa_image_set`` (A/A only, default go)
    is the perfkit side both A/A halves drive; the devices stay Go.
    """
    run_process = run_process or _default_run_process
    sleep = sleep or _sleep
    pin = pin or pin_runner
    getaffinity = getaffinity or _getaffinity
    setaffinity = setaffinity or _setaffinity
    root = Path(root)
    aa_set = closedloop.validate_aa_image_set(aa_image_set, aa)

    halves = {}

    def run_side(side, run_label, body, planned_digest=None, pair=None):
        state = {}

        def measure(attempt, records):
            previous = set(getaffinity(0))
            try:
                cpus = pin()
                stack = build_stack(records, attempt, root, run_process)
                stack.runner_cpus = list(cpus)
                recorded_digest = _attempt_record(attempt).get('prereg_sha256')
                if recorded_digest is not None:
                    stack.prereg_sha256 = recorded_digest
                if closedloop.RULES['record_limits']:
                    config = read_run_config(
                        perfkit, attempt, records, inspect_container=inspect_container, read_text=read_text,
                    )
                    for name, value in config.items():
                        setattr(stack, name, value)
                if java_kind and image_proof:
                    attempt.record["comparison_images"] = image_proof
                state['stack'] = stack
                state['result'] = body(stack)
                if hop_readout:
                    import sys
                    sys.path.insert(0, str(root / "java" / "perf"))
                    import hops
                    clients = {r.command_id: {
                        "window": "steady", "outcome": r.failure_kind or r.final_status,
                        "sent_us": None if r.wall_submit_start_ns is None else r.wall_submit_start_ns // 1000,
                        "answered_us": None if r.wall_submit_response_ns is None else r.wall_submit_response_ns // 1000,
                    } for r in state['result'].counted if r.command_id}
                    hops.collect(attempt.out, stack.sql, clients)
                if java_kind:
                    halves[side] = {**attempt.record, "image_set": "java"}
                    if len(halves) == 2:
                        perfkit.check_pair(halves["A"], halves["B"], view)
                        halves.clear()
                if closedloop.RULES['sampler_tail']:
                    sleep(SAMPLER_TAIL_SECONDS)
                return 0
            except BaseException as error:
                state['error'] = error
                raise
            finally:
                if closedloop.RULES['restore_affinity']:
                    setaffinity(0, previous)

        image_side = closedloop.perfkit_side(side, aa, aa_set)
        kind = closedloop.attempt_kind(aa)
        args, kwargs = measurement_arguments(
            run_label,
            side=image_side,
            root=root,
            kind=kind,
            images=images,
            measure=measure,
            prereg_path=prereg,
            parameters=parameters,
            planned_digest=planned_digest,
        )
        image_proof = None
        if cell is not None:
            kwargs["prereg_cell"] = cell
        if java_kind:
            document, digest = perfkit.read_prereg(prereg)
            if digest != planned_digest:
                raise closedloop.RunFailed("preregistration changed before the pair")
            view = perfkit.cell_view(document, cell)
            if view.get("kind") != java_kind:
                raise closedloop.RunFailed("preregistered kind differs")
            key, values = view["variant_key"], view["variants"]
            perfkit.check_variant_key(key)
            if java_kind == "java-only":
                perfkit.check_group_variants(key, values)
            if key != "image_set" and not perfkit._key_services(key):
                raise closedloop.RunFailed("closed-loop Java variant needs Java options or image_set")
            if view.get("two_commits", False) is not False:
                if view["two_commits"] is not True or key != "image_set" or java_kind != "java-only":
                    raise closedloop.RunFailed("two_commits requires a Java image_set comparison")
                import json
                docs = []
                for letter in ("A", "B"):
                    name = Path(values[letter]["images"])
                    if name.is_absolute() or ".." in name.parts:
                        raise closedloop.RunFailed("images must be repository relative")
                    docs.append(json.loads((root / name).read_bytes()))
                image_proof = perfkit._variants().check_images_variants(*docs, two_commits=True)
            if key == "image_set":
                source = Path(values[side]["images"])
                if source.is_absolute() or ".." in source.parts:
                    raise closedloop.RunFailed("images must be repository relative")
            else:
                source = Path(images)
            kwargs.update(side="java", images=str(source), kind=java_kind, variant=side, pair=pair,
                          n=pair_count, first=first,
                          parameters=dict(parameters, pairs=pair_count, first=first),
                          override_kwargs=perfkit._with_variant(view, {"variant": side}, "overrides"))
        try:
            code = perfkit.run_measurement(*args, **kwargs)
        except BaseException as error:
            if 'error' not in state:
                state['error'] = error
            code = 1
        if state.get('error') is not None:
            raise state['error']
        if code not in (0, None):
            if closedloop.RULES['measurement_exit']:
                raise closedloop.RunFailed(f'run_measurement returned {code}')
            # Removed rule: a non-zero measurement exit is ignored.
        if 'result' not in state:
            raise closedloop.RunFailed('run_measurement returned without a workload result')
        return state['result']

    return run_side


def bind_measurement(perfkit, args, kwargs):
    """Bind ``args`` and ``kwargs`` to ``perfkit.run_measurement``. Used by tests."""
    return inspect.signature(perfkit.run_measurement).bind(*args, **kwargs)
