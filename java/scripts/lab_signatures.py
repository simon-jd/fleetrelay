"""The fixed host-interference signatures of phase 3, and the rule that decides an interrupted attempt.

Host interference is decided by this list only, never by judgement: an attempt counts as host interference when its
failure record contains one of these signatures. The failure record is
  - the error of the failed step in run.json (result.json),
  - the output file of the failed step that run.json names,
  - the lab's *-failure.json files (scripts/verify-docker-lab.py writes <phase>-failure.json).
Nothing else is searched: the same line in another file (for example the compose log of a passing service) does not
count.

An attempt is interrupted when its run.json says "interrupted", or says "incomplete" and its ledger lines have no end
line; in both cases no failed step may be recorded.

Every phase-3 check.py loads this file by path instead of carrying its own rules.
"""
import json
import pathlib
import re

SIGNATURES = (
    ("host-port-in-use", re.compile(r"address already in use", re.I)),
    ("host-port-allocated", re.compile(r"port is already allocated", re.I)),
    ("docker-daemon-unreachable", re.compile(r"Cannot connect to the Docker daemon", re.I)),
    ("disk-full", re.compile(r"no space left on device", re.I)),
    ("image-pull-denied", re.compile(r"pull access denied", re.I)),
    ("registry-rate-limit", re.compile(r"toomanyrequests", re.I)),
    ("registry-manifest-unknown", re.compile(r"manifest unknown", re.I)),
    ("registry-resolve-failed", re.compile(r"failed to resolve reference", re.I)),
    ("registry-unreachable", re.compile(r"error pulling image|Error response from daemon: Get \"https://", re.I)),
    ("runner-host-port-in-use", re.compile(r"host port in use", re.I)),
)
RUN_FILES = ("run.json", "result.json")


def run_file(attempt_dir):
    attempt_dir = pathlib.Path(attempt_dir)
    for name in RUN_FILES:
        if (attempt_dir / name).is_file():
            return attempt_dir / name
    return None


def load_record(attempt_dir):
    path = run_file(attempt_dir)
    return json.loads(path.read_text()) if path else None


def match_line(text):
    for name, pattern in SIGNATURES:
        if pattern.search(text):
            return name
    return None


def failure_files(attempt_dir, record):
    """The files of the failure record, relative to the attempt directory, in search order."""
    attempt_dir = pathlib.Path(attempt_dir)
    files = []
    failure = (record or {}).get("failure") or {}
    output = failure.get("output")
    if output:
        candidate = pathlib.Path(output)
        if not candidate.is_absolute() and (attempt_dir / candidate).is_file():
            files.append(candidate)
    for path in sorted(attempt_dir.rglob("*-failure.json")):
        relative = path.relative_to(attempt_dir)
        if relative not in files:
            files.append(relative)
    return files


def find_signature(attempt_dir):
    """{'file', 'line', 'signature', 'text'} for the first signature in the failure record, or None."""
    attempt_dir = pathlib.Path(attempt_dir)
    path = run_file(attempt_dir)
    if path is None:
        return None
    record = json.loads(path.read_text())
    failure = record.get("failure")
    if not failure:
        return None
    error = str(failure.get("error") or "")
    name = match_line(error)
    if name:
        encoded = json.dumps(error)[1:-1]
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if '"error":' in line and encoded in line:
                return {"file": path.name, "line": number, "signature": name, "text": line.strip()}
        return {"file": path.name, "line": None, "signature": name, "text": error}
    for relative in failure_files(attempt_dir, record):
        try:
            text = (attempt_dir / relative).read_text(errors="replace")
        except OSError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            name = match_line(line)
            if name:
                return {"file": str(relative), "line": number, "signature": name, "text": line.strip()}
    return None


def line_has_signature(attempt_dir, file, line, signature):
    """check.py's confirmation of a README entry: that line of that file of the failure record holds the signature."""
    attempt_dir = pathlib.Path(attempt_dir)
    record = load_record(attempt_dir) or {}
    allowed = {str(p) for p in failure_files(attempt_dir, record)} | {run_file(attempt_dir).name}
    if file not in allowed:
        return False
    lines = (attempt_dir / file).read_text(errors="replace").splitlines()
    if not isinstance(line, int) or not 1 <= line <= len(lines):
        return False
    text = lines[line - 1]
    if file in RUN_FILES and '"error":' not in text:
        return False
    return dict(SIGNATURES)[signature].search(text) is not None if signature in dict(SIGNATURES) else False


def has_end_line(ledger_lines):
    return any(line.get("event") == "end" for line in ledger_lines or [])


def is_interrupted(record, ledger_lines):
    """Interrupted: 'interrupted', or 'incomplete' without a ledger end line; never when a failed step is recorded."""
    if not record or record.get("failure"):
        return False
    verdict = record.get("verdict")
    if verdict == "interrupted":
        return True
    return verdict == "incomplete" and not has_end_line(ledger_lines)


def read_ledger_copy(attempt_dir):
    path = pathlib.Path(attempt_dir) / "ledger.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
