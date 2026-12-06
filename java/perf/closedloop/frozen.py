"""One frozen-script differential attempt.

The attempt is a labkit ``perf`` attempt labelled ``<prefix>frozen``. It holds
the host lab lock for the whole attempt, retags the shared lab tags to the Go
image ids in images.json, runs ``scripts/verify-docker-lab.py --phase
performance``, and on every exit path brings that compose project down and
restores the tags.

``python3 -I`` help for the self-test does not import this module. Labkit is
imported from this file's repository (``java/scripts/labkit.py``), and only
when an attempt is started.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import closedloop

DEFAULT_TIMEOUT_SECONDS = 3600
KILL_GRACE_SECONDS = 30
FROZEN_SCRIPT = Path('scripts') / 'verify-docker-lab.py'
COMPOSE_FILE = 'tests/docker/compose.yml'

# Shared tag -> images.json service whose Go image id the tag is pointed at.
TAG_SERVICE = {
    'fleetrelay-lab-control-api:candidate': 'control-api',
    'fleetrelay-lab-stream-gateway:candidate': 'stream-gateway',
    'fleetrelay-lab-dispatcher:candidate': 'dispatcher',
    'fleetrelay-lab-device-sim:candidate': 'device-sim',
    'fleetrelay-lab-dispatcher:baseline': 'dispatcher',
}
GO_SERVICES = ('control-api', 'stream-gateway', 'dispatcher', 'device-sim')
STACK_SERVICES = {
    'control-api': 'control-api',
    'dispatcher': 'dispatcher',
    'gateway-a': 'stream-gateway',
    'gateway-b': 'stream-gateway',
    'device-1': 'device-sim',
    'device-2': 'device-sim',
    'device-3': 'device-sim',
    'device-4': 'device-sim',
}

_LOADED = {}


class LabkitNotFound(ImportError):
    """The stack library's labkit.py is not available, or it has no perf runner."""


def repo_root():
    """Repository root: three levels above this file."""
    return Path(__file__).resolve().parents[3]


def library_root():
    """Root that holds ``java/scripts/labkit.py`` and ``java/perf/perfkit.py``.

    It is always this file's repository, so an attempt runs the stack library of
    the tree whose fingerprint it records. The path is not written into attempt
    files.
    """
    return repo_root()


def load_labkit():
    """Import labkit from ``library_root`` (the same root as perfkit).

    A missing file, or a labkit that has no ``perf`` runner, raises
    ``LabkitNotFound``. Callers do not skip that case.
    """
    root = library_root()
    scripts = (root / 'java' / 'scripts').resolve()
    path = scripts / 'labkit.py'
    key = str(path)
    if key in _LOADED:
        return _LOADED[key]
    if not path.is_file():
        raise LabkitNotFound(f'labkit is not at {path}')
    inserted = str(scripts) not in sys.path
    if inserted:
        sys.path.insert(0, str(scripts))
    name = 'frj_closedloop_labkit'
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise LabkitNotFound(f'labkit is not at {path}')
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    previous = sys.modules.pop('harness', None)
    try:
        spec.loader.exec_module(module)
    finally:
        if previous is not None:
            sys.modules['harness'] = previous
        else:
            sys.modules.pop('harness', None)
        if inserted:
            try:
                sys.path.remove(str(scripts))
            except ValueError:
                pass
    if 'perf' not in getattr(module, 'RESULT_FILE', {}):
        raise LabkitNotFound(f'labkit at {path} has no perf runner')
    _LOADED[key] = module
    return module


def prefix_error(prefix):
    """``None`` when ``prefix`` is ``p4-2-...-``. Otherwise a short reason."""
    if not isinstance(prefix, str) or not prefix.startswith('p4-2-') or not prefix.endswith('-'):
        return 'prefix must start with p4-2- and end with -'
    return None


def frozen_label(prefix):
    return prefix + 'frozen'


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as handle:
        while True:
            block = handle.read(1 << 16)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def load_images_document(path):
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(document, list):
        raise ValueError('images.json must be a list')
    return document


def go_records(document):
    """Go images.json rows for the four services the shared tags select."""
    found = {}
    for record in document:
        if not isinstance(record, dict) or record.get('side') != 'go':
            continue
        service = record.get('service')
        if service not in GO_SERVICES:
            continue
        if service in found and found[service].get('image_id') != record.get('image_id'):
            raise ValueError(f'images.json has two Go image ids for {service}')
        found.setdefault(service, record)
    missing = [service for service in GO_SERVICES if service not in found]
    if missing:
        raise ValueError('images.json has no Go image for ' + ', '.join(missing))
    for service, record in found.items():
        if not record.get('tag') or not record.get('image_id'):
            raise ValueError(f'images.json Go {service} record has no tag or image_id')
    return found


def retag_map(records):
    """``closedloop.SHARED_TAGS`` to the Go image id each tag is retagged to."""
    mapping = {tag: records[service]['image_id'] for tag, service in TAG_SERVICE.items()}
    missing = [tag for tag in closedloop.SHARED_TAGS if tag not in mapping]
    if missing:
        raise ValueError(f'retag map is missing {missing}')
    return mapping


def service_image_map(records):
    """Stack service name to the Go image id perf run.json records."""
    services = {}
    for stack_service, image_service in STACK_SERVICES.items():
        services[stack_service] = {'image_id': records[image_service]['image_id']}
    return services


def verify_go_image_ids(docker, records):
    """Each Go tag's inspected id must equal images.json. Nothing is retagged here."""
    problems = []
    seen = set()
    for service in GO_SERVICES:
        record = records[service]
        tag = record['tag']
        if tag in seen:
            continue
        seen.add(tag)
        code, out, _err = docker(['docker', 'image', 'inspect', '--format', '{{.Id}}', tag])
        actual = (out or '').strip() if code == 0 else ''
        expected = record['image_id']
        if code != 0 or actual != expected:
            shown = actual or 'missing'
            problems.append(f'{service} tag {tag} id {shown} != images.json {expected}')
    return problems


def compose_down_argv(project):
    return [
        'docker', 'compose', '-p', project, '-f', COMPOSE_FILE,
        '--profile', 'fault', 'down', '-v', '--remove-orphans',
    ]


def residual_problems(project, docker):
    """Containers, networks, and volumes still labelled for ``project``.

    The messages match labkit's residual check: ``<kind> left after cleanup``.
    """
    query = f'label=com.docker.compose.project={project}'
    commands = (
        ('containers', ['docker', 'ps', '-a', '--filter', query, '--format', '{{.Names}}']),
        ('networks', ['docker', 'network', 'ls', '--filter', query, '--format', '{{.Name}}']),
        ('volumes', ['docker', 'volume', 'ls', '--filter', query, '--format', '{{.Name}}']),
    )
    problems = []
    for kind, argv in commands:
        code, out, err = docker(argv)
        if code != 0:
            detail = (err or out or '').strip()
            problems.append(f"{' '.join(argv)}: {detail}")
            continue
        names = sorted(line.strip() for line in (out or '').splitlines() if line.strip())
        if names:
            problems.append(f"{kind} left after cleanup: {', '.join(names)}")
    return problems


def cleanup_project(project, log_path, docker):
    """Compose down, then the residual check. Returns residual problems."""
    argv = compose_down_argv(project)
    code, out, err = docker(argv)
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open('ab') as handle:
        handle.write(('$ ' + ' '.join(argv) + '\n').encode())
        handle.write((out or '').encode())
        if err:
            handle.write(err.encode())
    problems = []
    if code != 0:
        problems.append(f'compose down exited {code}')
    problems.extend(residual_problems(project, docker))
    return problems


def _signal_group(killpg, proc, sig):
    try:
        killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        return


def run_in_group(argv, *, cwd, log_path, timeout, grace=KILL_GRACE_SECONDS, popen=None, killpg=None):
    """Run ``argv`` in its own process group.

    On wall-clock expiry, SIGTERM the group, wait ``grace`` seconds, then
    SIGKILL. Returns ``(exit_code, cause)``. ``cause`` is set only on expiry.
    """
    popen = popen or subprocess.Popen
    killpg = killpg or os.killpg
    log_path = Path(log_path)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open('ab') as log:
        log.write(('$ ' + ' '.join(str(part) for part in argv) + '\n').encode())
        log.flush()
        proc = popen(
            [str(part) for part in argv],
            cwd=str(cwd),
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            code = proc.wait(timeout=timeout)
            return code, None
        except subprocess.TimeoutExpired:
            cause = f'timed out after {timeout} s'
            _signal_group(killpg, proc, signal.SIGTERM)
            try:
                proc.wait(timeout=grace)
            except subprocess.TimeoutExpired:
                _signal_group(killpg, proc, signal.SIGKILL)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            code = proc.returncode if proc.returncode is not None else 124
            return code, cause


def performance_problems(path):
    """10 runs, 5 pairs of baseline and candidate, 100 samples each."""
    path = Path(path)
    if not path.is_file():
        return ['raw/performance.json is missing']
    try:
        document = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return ['raw/performance.json is not a JSON list']
    if not isinstance(document, list):
        return ['raw/performance.json is not a JSON list']
    problems = []
    if len(document) != 10:
        problems.append(f'raw/performance.json has {len(document)} runs, expected 10')
    seen = []
    for index, run in enumerate(document):
        if not isinstance(run, dict):
            problems.append(f'raw/performance.json row {index} is not an object')
            continue
        samples = run.get('samples')
        if not isinstance(samples, list) or len(samples) != 100:
            count = len(samples) if isinstance(samples, list) else None
            problems.append(
                f"raw/performance.json row {index} pair {run.get('pair')} {run.get('variant')} "
                f"has {count} samples, expected 100"
            )
        seen.append((run.get('pair'), run.get('variant')))
    expected = [(pair, variant) for pair in range(1, 6) for variant in ('baseline', 'candidate')]
    if sorted(seen, key=lambda item: (str(item[0]), str(item[1]))) != sorted(expected):
        problems.append('raw/performance.json is not 5 pairs of baseline and candidate')
    return problems


def write_frozen_tag_file(path, evidence, go_image_ids, images_sha256):
    """``shared-tags.json`` plus the Go ids and the images.json SHA-256."""
    closedloop.write_shared_tag_evidence(path, evidence)
    document = json.loads(Path(path).read_text(encoding='utf-8'))
    document['go_image_ids'] = {tag: go_image_ids[tag] for tag in sorted(go_image_ids)}
    document['images_sha256'] = images_sha256
    Path(path).write_text(json.dumps(document, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def publishable_images(raw, root):
    """Images.json bytes with the repository root and home prefixes rewritten.

    ``root`` is the repository root. The bytes are ``load_labkit().rewrite_text(raw, root)``
    and nothing else: no re-serialisation.
    """
    return load_labkit().rewrite_text(raw, root)[0]


def real_docker(argv):
    completed = subprocess.run(
        [str(part) for part in argv],
        capture_output=True,
        text=True,
    )
    return completed.returncode, completed.stdout, completed.stderr


def frozen_attempt(
    prefix,
    images,
    *,
    timeout=DEFAULT_TIMEOUT_SECONDS,
    root=None,
    docker=None,
    popen=None,
    killpg=None,
    grace=KILL_GRACE_SECONDS,
    host_state=None,
    run_attempt_fn=None,
    labkit_module=None,
    ledger=None,
):
    """Run one frozen differential attempt. Returns the process exit code.

    Tests pass ``docker``, ``popen``, ``host_state``, and ``run_attempt_fn``.
    The lock argument of ``run_attempt`` is ``labkit.DEFAULT_LOCK``.
    """
    root = repo_root() if root is None else Path(root)
    error = prefix_error(prefix)
    if error:
        print(f'frozen: {error}', file=sys.stderr)
        return 2
    images_path = Path(images)
    if not images_path.is_file():
        print('frozen: images.json is missing', file=sys.stderr)
        return 2
    try:
        labkit = labkit_module or load_labkit()
    except LabkitNotFound as exc:
        print(f'frozen: {exc}', file=sys.stderr)
        return 2
    label = frozen_label(prefix)
    out = root / 'build' / 'perf' / label
    try:
        ledger_path = Path(ledger) if ledger is not None else labkit.resolve_ledger(label)
    except labkit.SetupError as exc:
        print(f'frozen: {exc}', file=sys.stderr)
        return 2
    try:
        project = labkit.project_name(label)
    except SystemExit:
        print(f'frozen: label {label} is not a compose project suffix', file=sys.stderr)
        return 2
    attempt = labkit.Attempt('perf', label, out, root, ledger_path, extra={
        'kind': 'frozen',
        'side': 'go',
        'device_side': 'go',
    })
    docker = docker or real_docker
    state = {'residual': []}

    def guard_docker(argv):
        code, out_text, err = docker(argv)
        if code != 0:
            raise RuntimeError((err or out_text or f'exit {code}').strip())
        return out_text or ''

    def cleanup(_attempt):
        return list(state['residual'])

    def body(current):
        saver = host_state or labkit.save_host_state
        out.mkdir(parents=True, exist_ok=True)
        before = out / 'host-state-before.txt'
        with current.stage('host-state-before', before):
            if saver(root, f'{label}-before', before) != 0:
                raise labkit.SetupError('java/scripts/host-state failed')
        try:
            raw_images = images_path.read_bytes()
            document = json.loads(raw_images)
            if not isinstance(document, list):
                raise ValueError('images.json must be a list')
            records = go_records(document)
            published = publishable_images(raw_images, root)
        except (OSError, json.JSONDecodeError, ValueError, LabkitNotFound) as exc:
            raise labkit.SetupError(f'images.json: {exc}') from exc
        mapping = retag_map(records)
        digest = hashlib.sha256(published).hexdigest()
        current.record['images_sha256'] = digest
        current.record['go_image_ids'] = {tag: mapping[tag] for tag in sorted(mapping)}
        current.record['images_json'] = 'images.json'
        current.record['timeout'] = timeout
        current.record['project'] = project
        current.record['services'] = service_image_map(records)
        (out / 'images.json').write_bytes(published)
        mismatches = verify_go_image_ids(docker, records)
        if mismatches:
            current.record['cause'] = '; '.join(mismatches)
            current.save()
            raise labkit.CheckFailed(current.record['cause'])
        raw_rel = f'build/perf/{label}/raw'
        argv = [
            'python3', str(FROZEN_SCRIPT),
            '--phase', 'performance',
            '--project', project,
            '--output', raw_rel,
        ]
        current.record['frozen_argv'] = argv
        current.save()
        holder = {}
        caught = None
        try:
            with closedloop.shared_tag_guard(guard_docker, mapping) as evidence:
                holder['evidence'] = evidence
                try:
                    during_problems = []
                    for tag in closedloop.SHARED_TAGS:
                        actual = evidence.during.get(tag)
                        if actual != mapping[tag]:
                            during_problems.append(f'{tag} during {actual} != {mapping[tag]}')
                    if during_problems:
                        raise labkit.CheckFailed('; '.join(during_problems))
                    code, cause = run_in_group(
                        argv,
                        cwd=root,
                        log_path=out / 'frozen.log',
                        timeout=timeout,
                        grace=grace,
                        popen=popen,
                        killpg=killpg,
                    )
                    current.record['frozen_exit'] = code
                    if cause:
                        current.record['frozen_cause'] = cause
                        current.record['cause'] = cause
                    current.save()
                finally:
                    state['residual'] = cleanup_project(project, out / 'cleanup.log', docker)
                    current.record['cleanup'] = {'residual': list(state['residual'])}
                    current.save()
        except BaseException as exc:  # noqa: BLE001 — record, write the tag file, then re-raise
            caught = exc
        evidence = holder.get('evidence')
        if evidence is not None:
            write_frozen_tag_file(out / closedloop.SHARED_TAG_EVIDENCE_FILENAME, evidence, mapping, digest)
        after = out / 'host-state-after.txt'
        if saver(root, f'{label}-after', after) != 0 and caught is None:
            caught = labkit.SetupError('java/scripts/host-state failed')
        if isinstance(caught, closedloop.SharedTagRestoreError):
            current.record['restore_errors'] = [f'{tag}: {item}' for tag, item in caught.errors]
            current.record['cause'] = str(caught)
            current.save()
        if caught is not None:
            raise caught
        problems = []
        script_code = current.record.get('frozen_exit')
        if script_code != 0:
            problems.append(current.record.get('frozen_cause') or f'frozen script exited {script_code}')
        problems.extend(performance_problems(root / raw_rel / 'performance.json'))
        if evidence is not None and evidence.after is not None:
            for diff in closedloop.compare_shared_tags(evidence.before, evidence.after):
                problems.append(
                    f"tag {diff['tag']} after {diff['after']!r} != before {diff['before']!r}"
                )
        if problems:
            current.record['cause'] = '; '.join(problems)
            current.save()
            raise labkit.CheckFailed(current.record['cause'])
        return 0

    runner = run_attempt_fn or labkit.run_attempt
    return runner(attempt, body, cleanup, lock=labkit.DEFAULT_LOCK)
