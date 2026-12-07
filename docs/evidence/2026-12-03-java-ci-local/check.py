#!/usr/bin/env python3
"""Check the java-ci-local evidence directory.

    python3 -B check.py
    python3 -B check.py --tree ROOT

The evidence directory is the directory that contains this file. Archive checks
read only that directory. --tree also reads ROOT's workflows, code fingerprint,
jcstress class list and git history.

Current and negative-control logs carry the README Tree, or one of the README's
optional "Earlier trees". Every log must still carry the README Fingerprint, so
the code each job ran is the same; an earlier tree only differs from Tree in
documentation, which --tree verifies with git (ancestor, diff only under docs/
or README.md).
"""

import importlib.machinery
import importlib.util
import itertools
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
PACKAGE_DOC = (HERE / ".." / ".." / "java-port" / "phase8" / "P8-1.md").resolve()

HEADER_KEYS = (
    "workflow",
    "job",
    "matrix",
    "run-id",
    "run-attempt",
    "tree",
    "uncommitted",
    "fingerprint",
)
ATTEMPT_HEADER = ["#", "log", "workflow", "job", "matrix", "run id", "fingerprint", "exit", "status", "cause"]
NEGATIVE_HEADER = ["workflow", "log", "diff", "run id", "fingerprint", "exit"]
TRIVY_HEADER = ["service", "critical", "high"]
WORKFLOWS = (".github/workflows/java.yml", ".github/workflows/java-nightly.yml")
NEG_STEMS = ("java", "java-nightly")
SUFFIXES = {".log", ".txt", ".md", ".py", ".diff"}
LABEL_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
RUN_ID_RE = re.compile(r"^[0-9a-z-]{1,12}$")
TREE_RE = re.compile(r"^Tree: ([0-9a-f]{40})$", re.M)
EARLIER_RE = re.compile(r"^Earlier trees: (.*)$", re.M)
UNCOMMITTED_RE = re.compile(r"^Uncommitted: (yes|no)$", re.M)
FINGERPRINT_RE = re.compile(r"^Fingerprint: ([0-9a-f]{64})$", re.M)
JOB_RE = re.compile(r"^JOB (\S+) (\S+) exit ([0-9]+)$")
RESULT_RE = re.compile(r"^\.* ?\[([A-Z][A-Z ]*)\] (\S+\.\S+)\s*$", re.M)
STEP_RE = re.compile(r"^step [0-9]+: ")
TOTAL_RE = {
    "CRITICAL": re.compile(r"Total:\s*(\d+)\s*\(\s*CRITICAL:\s*(\d+)\s*\)\s*$"),
    "HIGH": re.compile(r"Total:\s*(\d+)\s*\(\s*HIGH:\s*(\d+)\s*\)\s*$"),
}
CALL_RE = re.compile(r"java/scripts/(lab-run|lab-failover|console-e2e)\b")
EXPR_RE = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)
EXPR_RUN_ID = re.compile(r"\$\{\{\s*github\.run_id\s*\}\}")
EXPR_ATTEMPT = re.compile(r"\$\{\{\s*github\.run_attempt\s*\}\}")
EXPR_MATRIX = re.compile(r"\$\{\{\s*matrix\.([A-Za-z_][A-Za-z0-9_-]*)\s*\}\}")
SEPARATOR_RE = re.compile(r"^:?-+:?$")


class Report:
    def __init__(self):
        self.failed = False

    def ok(self, text):
        print(text)

    def fail(self, text):
        self.failed = True
        print(f"FAIL: {text}")


def once(report, text, pattern, label):
    found = pattern.findall(text)
    if len(found) != 1:
        report.fail(f"README {label} appears {len(found)} times")
        return None
    return found[0]


def section(report, text, start, end):
    lines = text.splitlines()
    marks_start = [index for index, line in enumerate(lines) if line.strip() == start]
    marks_end = [index for index, line in enumerate(lines) if line.strip() == end]
    if len(marks_start) != 1 or len(marks_end) != 1 or marks_end[0] < marks_start[0]:
        report.fail(f"README missing a single {start} ... {end} section")
        return None
    return lines[marks_start[0] + 1:marks_end[0]]


def table_rows(report, lines, header, what):
    raw = [line.strip() for line in lines if line.strip().startswith("|")]
    if not raw:
        report.fail(f"{what} table is missing")
        return []
    cells = [split_row(line) for line in raw]
    if cells[0] != header:
        report.fail(f"{what} table header is {cells[0]!r}")
        return []
    rows = []
    for row in cells[1:]:
        if row and all(SEPARATOR_RE.fullmatch(cell) for cell in row):
            continue
        if len(row) != len(header):
            report.fail(f"{what} row has {len(row)} cells: {row!r}")
            continue
        rows.append(row)
    return rows


def split_row(line):
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def read_text(path):
    return path.read_text(encoding="utf-8")


def parse_log(report, path, rel, filename_rule):
    try:
        text = read_text(path)
    except OSError as exc:
        report.fail(f"{rel} cannot be read: {exc}")
        return None
    lines = text.splitlines()
    if len(lines) < 9:
        report.fail(f"{rel} has no 8-line header and JOB line")
        return None
    header = {}
    for index, key in enumerate(HEADER_KEYS):
        line = lines[index]
        prefix = key + ": "
        if not line.startswith(prefix) or not line[len(prefix):]:
            report.fail(f"{rel} header line {index + 1} is {line!r}, expected {key}")
            return None
        header[key] = line[len(prefix):]
    if not RUN_ID_RE.fullmatch(header["run-id"]):
        report.fail(f"{rel} run-id {header['run-id']!r} is not a run id")
        return None
    if not re.fullmatch(r"[0-9a-f]{40}", header["tree"]):
        report.fail(f"{rel} tree is not a 40-hex sha")
        return None
    if header["uncommitted"] not in {"yes", "no"}:
        report.fail(f"{rel} uncommitted is {header['uncommitted']!r}")
        return None
    if not re.fullmatch(r"[0-9a-f]{64}", header["fingerprint"]):
        report.fail(f"{rel} fingerprint is not 64 hex characters")
        return None
    match = JOB_RE.fullmatch(lines[-1])
    if not match:
        report.fail(f"{rel} final line is {lines[-1]!r}")
        return None
    job, matrix, exit_code = match.group(1), match.group(2), int(match.group(3))
    if job != header["job"] or matrix != header["matrix"]:
        report.fail(
            f"{rel} JOB line {job} {matrix} does not match header "
            f"{header['job']} {header['matrix']}"
        )
        return None
    if filename_rule:
        expected = log_filename(header["run-id"], header["job"], header["matrix"])
        if path.name != expected:
            report.fail(f"{rel} file name is {path.name}, expected {expected}")
            return None
    return {
        "path": rel,
        "text": text,
        "header": header,
        "job": job,
        "matrix": matrix,
        "exit": exit_code,
        "lines": lines,
    }


def log_filename(run_id, job, matrix):
    if matrix == "-":
        return f"{run_id}-{job}.log"
    values = []
    for part in matrix.split(","):
        if "=" not in part:
            values.append(part)
        else:
            values.append(part.split("=", 1)[1])
    return f"{run_id}-{job}-{'-'.join(values)}.log"


def collect_named_logs(report, folder, filename_rule):
    directory = HERE / folder
    parsed = []
    if not directory.exists():
        if folder == "logs":
            report.fail("logs/ is missing")
        return parsed
    if directory.is_symlink():
        report.fail(f"{folder}/ is a symlink")
        return parsed
    for path in sorted(directory.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(HERE).as_posix()
        if path.parent != directory or path.suffix != ".log":
            report.fail(f"{rel} is not a {folder}/*.log file")
            continue
        item = parse_log(report, path, rel, filename_rule)
        if item is not None:
            parsed.append(item)
    return parsed


def check_unique_run_ids(report, logs):
    seen = {}
    for item in logs:
        run_id = item["header"]["run-id"]
        if run_id in seen:
            report.fail(f"run id {run_id} appears in {seen[run_id]} and {item['path']}")
        else:
            seen[run_id] = item["path"]


def check_files(report):
    count = 0
    failed = False
    for dirpath, dirnames, filenames in os.walk(HERE, followlinks=False):
        for name in dirnames:
            path = Path(dirpath) / name
            if path.is_symlink():
                failed = True
                report.fail(f"{path.relative_to(HERE).as_posix()} is a symlink")
        for name in filenames:
            count += 1
            path = Path(dirpath) / name
            rel = path.relative_to(HERE).as_posix()
            if path.is_symlink():
                failed = True
                report.fail(f"{rel} is a symlink")
                continue
            if Path(name).suffix not in SUFFIXES:
                failed = True
                report.fail(f"{rel} suffix is not .log, .txt, .md, .py or .diff")
    if not failed:
        report.ok(f"files: {count} files, no symlinks")


def attempt_records(report, rows):
    records = []
    for row in rows:
        number, log, workflow, job, matrix, run_id, fingerprint, exit_text, status, cause = row
        if status not in {"current", "superseded"}:
            report.fail(f"attempts status for {log} is {status!r}")
            continue
        if not re.fullmatch(r"[0-9]+", exit_text):
            report.fail(f"attempts exit for {log} is {exit_text!r}")
            continue
        exit_code = int(exit_text)
        if exit_code == 0:
            if cause == "":
                report.fail(f"attempts cause for {log} is empty")
        elif cause in {"", "-"}:
            report.fail(f"attempts cause for {log} is required because exit is {exit_code}")
        rel = log
        if rel.startswith("/") or ".." in Path(rel).parts:
            report.fail(f"attempts log path escapes the evidence dir: {rel}")
            continue
        records.append({
            "number": number,
            "log": rel,
            "workflow": workflow,
            "job": job,
            "matrix": matrix,
            "run_id": run_id,
            "fingerprint": fingerprint,
            "exit": exit_code,
            "status": status,
            "cause": cause,
        })
    return records


def check_attempts(report, records, by_path):
    seen = {}
    for record in records:
        rel = record["log"]
        if rel in seen:
            report.fail(f"attempts table lists {rel} more than once")
        seen[rel] = record
        item = by_path.get(rel)
        if item is None:
            report.fail(f"attempts log {rel} does not exist")
            continue
        header = item["header"]
        pairs = (
            ("workflow", record["workflow"], header["workflow"]),
            ("job", record["job"], header["job"]),
            ("matrix", record["matrix"], header["matrix"]),
            ("run id", record["run_id"], header["run-id"]),
            ("fingerprint", record["fingerprint"], header["fingerprint"]),
            ("exit", str(record["exit"]), str(item["exit"])),
        )
        for label, got, expected in pairs:
            if got != expected:
                report.fail(f"attempts {label} for {rel} is {got} but the log says {expected}")
        under_superseded = rel.startswith("superseded/")
        if under_superseded != (record["status"] == "superseded"):
            report.fail(f"attempts status for {rel} is {record['status']}")
    for rel in sorted(by_path):
        if rel not in seen:
            report.fail(f"log {rel} is not in the attempts table")


def check_current_identity(report, records, by_path, trees, dirty, fingerprint):
    for record in records:
        if record["status"] != "current":
            continue
        item = by_path.get(record["log"])
        if item is None:
            continue
        header = item["header"]
        if header["fingerprint"] != fingerprint:
            report.fail(f"current log {record['log']} fingerprint differs from README")
        if header["tree"] not in trees:
            report.fail(f"current log {record['log']} tree is neither the README Tree nor an earlier tree")
        if header["uncommitted"] != dirty:
            report.fail(f"current log {record['log']} uncommitted differs from README")
    for record in records:
        if record["status"] != "superseded":
            continue
        item = by_path.get(record["log"])
        if item is None:
            continue
        header = item["header"]
        if header["fingerprint"] == fingerprint and header["tree"] in trees:
            report.fail(f"superseded log {record['log']} has the README fingerprint and tree")


def latest_current(records):
    latest = {}
    order = []
    for record in records:
        if record["status"] != "current":
            continue
        key = (record["workflow"], record["job"], record["matrix"])
        if key not in latest:
            order.append(key)
        latest[key] = record
    return latest, order


def check_latest_exit(report, records):
    latest, order = latest_current(records)
    for key in order:
        record = latest[key]
        if record["exit"] != 0:
            workflow, job, matrix = key
            report.fail(f"latest current attempt {workflow} {job} {matrix} exit {record['exit']}")
    return latest


def service_of(matrix):
    found = None
    for part in matrix.split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key == "service":
            found = value
    return found


def step_chunks(text):
    lines = text.splitlines()
    starts = [index for index, line in enumerate(lines) if STEP_RE.match(line)]
    chunks = []
    for number, start in enumerate(starts):
        end = starts[number + 1] if number + 1 < len(starts) else len(lines)
        chunks.append("\n".join(lines[start:end]))
    return chunks


def severity_total(chunk, severity):
    pattern = TOTAL_RE[severity]
    total = 0
    bad = False
    for line in chunk.splitlines():
        match = pattern.search(line.strip())
        if not match:
            continue
        left, right = int(match.group(1)), int(match.group(2))
        if left != right:
            bad = True
        total += right
    return total, bad


def summary_total(chunk):
    """Sum of the Vulnerabilities column of Trivy's "Report Summary" tables in chunk.

    Trivy 0.76 prints the summary table for every scan, and per-target "Total:" lines only for targets
    with findings, so comparing the two keeps a changed "Total:" format from reading as zero findings.
    Returns (total, number of summary tables seen).
    """
    total = 0
    tables = 0
    inside = False
    for line in chunk.splitlines():
        text = line.strip()
        if text == "Report Summary":
            inside = True
            tables += 1
            continue
        if not inside:
            continue
        if text.startswith("Legend:") or text.startswith("└"):
            inside = False
            continue
        cells = text.split("│")
        if len(cells) == 5 and cells[0] == "" and cells[4] == "":
            value = cells[3].strip()
            if re.fullmatch(r"[0-9]+", value):
                total += int(value)
    return total, tables


def check_trivy(report, records, by_path, rows):
    latest, _order = latest_current(records)
    expected = {}
    for key, record in latest.items():
        _workflow, job, matrix = key
        if job != "java-images":
            continue
        service = service_of(matrix)
        if not service:
            report.fail(f"java-images log {record['log']} has no service matrix value")
            continue
        if service in expected:
            report.fail(f"trivy service {service} comes from more than one latest log")
            continue
        item = by_path.get(record["log"])
        if item is None:
            continue
        critical_chunks = []
        high_chunks = []
        for chunk in step_chunks(item["text"]):
            if "--severity CRITICAL" in chunk:
                critical_chunks.append(chunk)
            if "--severity HIGH" in chunk:
                high_chunks.append(chunk)
        if not critical_chunks or not high_chunks:
            report.fail(f"{record['log']} is missing a CRITICAL or HIGH scan step")
            continue
        critical, bad_c = severity_total("\n".join(critical_chunks), "CRITICAL")
        high, bad_h = severity_total("\n".join(high_chunks), "HIGH")
        if bad_c or bad_h:
            report.fail(f"{record['log']} has a Trivy Total line whose counts differ")
        for severity, chunks, counted in (("CRITICAL", critical_chunks, critical), ("HIGH", high_chunks, high)):
            summed, tables = summary_total("\n".join(chunks))
            if tables == 0:
                report.fail(f"{record['log']} {severity} scan has no Trivy Report Summary table")
            elif summed != counted:
                report.fail(
                    f"{record['log']} {severity} Report Summary sums to {summed} "
                    f"but the Total lines sum to {counted}"
                )
        if record["exit"] == 0 and critical != 0:
            report.fail(f"trivy {service} critical {critical} but the job exit is 0")
        expected[service] = (critical, high)
    seen = set()
    for row in rows:
        service, critical_text, high_text = row
        if service in seen:
            report.fail(f"trivy table lists {service} more than once")
            continue
        seen.add(service)
        if not re.fullmatch(r"[0-9]+", critical_text) or not re.fullmatch(r"[0-9]+", high_text):
            report.fail(f"trivy row {service} counts are not integers")
            continue
        if service not in expected:
            report.fail(f"trivy table has {service} with no latest java-images log")
            continue
        critical, high = expected[service]
        if int(critical_text) != critical or int(high_text) != high:
            report.fail(
                f"trivy {service} log critical {critical} high {high} "
                f"table critical {critical_text} high {high_text}"
            )
    for service in sorted(set(expected) - seen):
        report.fail(f"trivy table is missing {service}")
    return expected


def marker_set(report, text, start, end, what):
    lines = section(report, text, start, end)
    if lines is None:
        return None
    return {line.strip() for line in lines if line.strip()}


def check_jcstress(report, records, by_path, doc_text, list_text):
    chosen = None
    for record in records:
        if record["status"] != "current" or record["job"] != "jcstress-quick":
            continue
        chosen = record
    if chosen is None:
        report.fail("no current jcstress-quick log")
        return
    item = by_path.get(chosen["log"])
    if item is None:
        return
    classes = set()
    for match in RESULT_RE.finditer(item["text"]):
        status, name = match.group(1).strip(), match.group(2)
        if status != "OK":
            report.fail(f"{chosen['log']} has [{status}] {name}")
            continue
        classes.add(name)
    listed = {line.strip() for line in list_text.splitlines() if line.strip()}
    documented = marker_set(report, doc_text, "<!-- jcstress-selection -->", "<!-- /jcstress-selection -->", "package doc")
    if documented is None:
        return
    if not classes or not listed or not documented:
        report.fail("jcstress selection is empty")
    for name in sorted(classes | listed | documented):
        if ".selftest." in name:
            report.fail(f"jcstress class {name} is in a selftest package")
    if classes != listed or classes != documented:
        missing_list = sorted(classes - listed)
        extra_list = sorted(listed - classes)
        missing_doc = sorted(classes - documented)
        extra_doc = sorted(documented - classes)
        detail = []
        if missing_list:
            detail.append("jcstress-list.txt missing " + ", ".join(missing_list))
        if extra_list:
            detail.append("jcstress-list.txt extra " + ", ".join(extra_list))
        if missing_doc:
            detail.append("package doc missing " + ", ".join(missing_doc))
        if extra_doc:
            detail.append("package doc extra " + ", ".join(extra_doc))
        report.fail("jcstress sets differ: " + "; ".join(detail))


def stem_of(cell):
    name = cell.strip()
    for stem in NEG_STEMS:
        if name == stem or name == stem + ".yml" or name.endswith("/" + stem + ".yml"):
            return stem
    return None


def diff_change(text):
    minus = []
    plus = []
    for line in text.splitlines():
        if line.startswith("--- ") or line.startswith("+++ ") or line in {"---", "+++"}:
            continue
        if line.startswith("-"):
            minus.append(line[1:])
        elif line.startswith("+"):
            plus.append(line[1:])
    return minus, plus


def check_negative(report, rows, negative_logs, readme_fp, readme_trees):
    by_stem = {}
    for item in negative_logs:
        stem = Path(item["path"]).stem
        if stem in by_stem:
            report.fail(f"negative/{stem}.log appears more than once")
        by_stem[stem] = item
    directory = HERE / "negative"
    names = set()
    if directory.is_dir():
        names = {path.name for path in directory.iterdir() if path.is_file()}
    expected_names = {f"{stem}.log" for stem in NEG_STEMS} | {f"{stem}.diff" for stem in NEG_STEMS}
    if names != expected_names:
        report.fail(f"negative/ files are {sorted(names)}, expected {sorted(expected_names)}")
    listed = {}
    for row in rows:
        workflow, log, diff, run_id, fingerprint, exit_text = row
        stem = stem_of(workflow)
        if stem is None:
            report.fail(f"negative table workflow {workflow!r} is not java or java-nightly")
            continue
        if stem in listed:
            report.fail(f"negative table lists {stem} more than once")
        listed[stem] = row
        if log != f"negative/{stem}.log" or diff != f"negative/{stem}.diff":
            report.fail(f"negative table paths for {stem} are {log} and {diff}")
            continue
        item = by_stem.get(stem)
        if item is None:
            report.fail(f"negative/{stem}.log did not parse")
            continue
        header = item["header"]
        if header["workflow"] != f"build/ci/negative/{stem}.yml":
            report.fail(f"negative/{stem}.log workflow is {header['workflow']!r}")
        if not re.fullmatch(r"[0-9]+", exit_text):
            report.fail(f"negative table exit for {stem} is {exit_text!r}")
            continue
        exit_code = int(exit_text)
        if run_id != header["run-id"] or fingerprint != header["fingerprint"] or exit_code != item["exit"]:
            report.fail(
                f"negative table for {stem} does not match the log "
                f"({run_id}, {fingerprint}, {exit_text})"
            )
        if readme_fp is not None and header["fingerprint"] != readme_fp:
            report.fail(f"negative/{stem}.log fingerprint differs from README")
        if readme_trees is not None and header["tree"] not in readme_trees:
            report.fail(f"negative/{stem}.log tree is neither the README Tree nor an earlier tree")
        if item["exit"] == 0:
            report.fail(f"negative/{stem}.log exit is 0")
        pipeline = "false | tee build/ci/negative.log"
        injected = [step for step in step_chunks(item["text"]) if pipeline in step.splitlines()]
        if len(injected) != 1 or not re.search(r"^exit [1-9][0-9]*(?:\nJOB [^\n]+)?\Z", injected[0], re.M):
            report.fail(f"negative/{stem}.log does not record the injected pipeline failing")
        diff_path = HERE / "negative" / f"{stem}.diff"
        if not diff_path.is_file():
            report.fail(f"negative/{stem}.diff is missing")
            continue
        minus, plus = diff_change(read_text(diff_path))
        if len(minus) != 1 or len(plus) != 1:
            report.fail(
                f"negative/{stem}.diff changes {len(minus)} minus lines and {len(plus)} plus lines"
            )
            continue
        old, new = minus[0], plus[0]
        old_indent = old[:len(old) - len(old.lstrip(" \t"))]
        new_indent = new[:len(new) - len(new.lstrip(" \t"))]
        old_body = old[len(old_indent):]
        new_body = new[len(new_indent):]
        # A one-line step is written `run: <command>`; the control keeps the
        # `run: ` key and replaces only the command. A line of a `run: |`
        # block has no key on either side.
        if old_body.startswith("run: ") != new_body.startswith("run: "):
            report.fail(f"negative/{stem}.diff adds or drops the run: key")
            continue
        if old_body.startswith("run: "):
            old_body = old_body[len("run: "):]
            new_body = new_body[len("run: "):]
        if old_body.startswith("#") or ("java/scripts/" not in old_body and "docker build" not in old_body):
            report.fail(f"negative/{stem}.diff removes a line that is not a runner or docker build command")
        if old_indent != new_indent or new_body != pipeline:
            report.fail(
                f"negative/{stem}.diff plus line is not the same indentation "
                "and false | tee build/ci/negative.log"
            )
    for stem in NEG_STEMS:
        if stem not in listed:
            report.fail(f"negative table is missing {stem}")


def scalar_token(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    raise ValueError(f"matrix value {value!r} is not a scalar")


def job_matrix(job):
    strategy = job.get("strategy")
    if strategy is None:
        return None
    if not isinstance(strategy, dict):
        raise ValueError("strategy is not a mapping")
    extra = set(strategy) - {"fail-fast", "matrix"}
    if extra:
        raise ValueError("unmodelled strategy key: " + ", ".join(sorted(extra)))
    if "matrix" not in strategy:
        return None
    matrix = strategy["matrix"]
    if not isinstance(matrix, dict):
        raise ValueError("matrix is not a mapping")
    spec = {}
    for key, value in matrix.items():
        if key in {"include", "exclude"}:
            raise ValueError(f"matrix {key} is not supported")
        if not isinstance(value, list) or not value:
            raise ValueError(f"matrix.{key} must be a non-empty list")
        spec[key] = [scalar_token(item) for item in value]
    return spec


def matrix_texts(spec):
    if not spec:
        return ["-"]
    keys = sorted(spec)
    lists = [[(key, token) for token in spec[key]] for key in keys]
    texts = []
    for prod in itertools.product(*lists):
        texts.append(",".join(f"{key}={value}" for key, value in prod))
    return texts


def enumerate_workflow(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
        raise ValueError(f"{path.name} has no jobs")
    combos = []
    for name, job in data["jobs"].items():
        if not isinstance(job, dict):
            raise ValueError(f"job {name} is not a mapping")
        for text in matrix_texts(job_matrix(job)):
            combos.append((name, text))
    return data, combos


def load_labkit(root):
    scripts = Path(root) / "java" / "scripts"
    scripts_text = str(scripts)
    if scripts_text not in sys.path:
        sys.path.insert(0, scripts_text)
    name = "fleetrelay_labkit"
    cached = sys.modules.get(name)
    if cached is not None and hasattr(cached, "fingerprint"):
        return cached
    path = scripts / "labkit.py"
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.modules[name] = module
    try:
        loader.exec_module(module)
    except Exception:
        sys.modules.pop(name, None)
        raise
    return module


def tokenize(line):
    tokens = []
    index = 0
    length = len(line)
    while index < length:
        if line[index].isspace():
            index += 1
            continue
        start = index
        while index < length and not line[index].isspace():
            if line.startswith("${{", index):
                end = line.find("}}", index)
                if end < 0:
                    index = length
                    break
                index = end + 2
                continue
            index += 1
        tokens.append(line[start:index])
    return tokens


def line_owners(text, job_names):
    current = None
    owners = []
    for line in text.splitlines():
        match = re.match(r"^  ([A-Za-z_][\w-]*):\s*(?:#.*)?$", line)
        if match and match.group(1) in job_names:
            current = match.group(1)
        owners.append(current)
    return owners


def substituted_label(value, job):
    """Return the label after the allowed substitutions, or an error string."""
    if "'" in value or '"' in value:
        return None, "label value is quoted"
    if not value.startswith("ci-"):
        return None, f"label value {value} does not start with ci-"
    pieces = []
    position = 0
    keys = []
    for match in EXPR_RE.finditer(value):
        gap = value[position:match.start()]
        if not re.fullmatch(r"[a-z0-9-]*", gap):
            return None, f"label value {value} has characters outside ci- and the allowed expressions"
        pieces.append(gap)
        body = match.group(0)
        if EXPR_RUN_ID.fullmatch(body):
            pieces.append("000000000000")
        elif EXPR_ATTEMPT.fullmatch(body):
            pieces.append("99")
        else:
            key_match = EXPR_MATRIX.fullmatch(body)
            if not key_match:
                return None, f"label value has unmodelled expression {body}"
            keys.append(key_match.group(1))
            pieces.append(None)
        position = match.end()
    tail = value[position:]
    if not re.fullmatch(r"[a-z0-9-]*", tail):
        return None, f"label value {value} has characters outside ci- and the allowed expressions"
    pieces.append(tail)
    try:
        spec = job_matrix(job) or {}
    except ValueError as exc:
        return None, str(exc)
    longest = {}
    for key in keys:
        tokens = spec.get(key)
        if not tokens:
            return None, f"label uses matrix.{key} but the job has no such matrix value"
        width = max(len(token) for token in tokens)
        longest[key] = [token for token in tokens if len(token) == width]
    slots = []
    pending = list(keys)
    for piece in pieces:
        if piece is None:
            slots.append(longest[pending.pop(0)])
        else:
            slots.append([piece])
    built = []
    for prod in itertools.product(*slots):
        built.append("".join(prod))
    bad = [label for label in built if LABEL_RE.fullmatch(label) is None]
    if bad:
        return None, f"label {bad[0]} does not match {LABEL_RE.pattern}"
    return built[0], None


def check_runner_line(report, rel, number, line, job):
    tokens = tokenize(line)
    label_at = [index for index, token in enumerate(tokens) if token == "--label"]
    bad_lab = [token for token in tokens if token.startswith("--lab") and token != "--label"]
    if len(label_at) != 1 or bad_lab or (label_at and label_at[0] + 1 >= len(tokens)):
        shown = bad_lab[0] if bad_lab else "--label"
        report.fail(f"label {rel}:{number}: token {shown}")
        return
    value = tokens[label_at[0] + 1]
    _label, error = substituted_label(value, job)
    if error:
        report.fail(f"label {rel}:{number}: {error}")
    ledgers = 0
    for index, token in enumerate(tokens[:-1]):
        if token == "--ledger" and tokens[index + 1] == "build/ci/attempts.jsonl":
            ledgers += 1
    if ledgers != 1:
        report.fail(f"label {rel}:{number}: --ledger build/ci/attempts.jsonl appears {ledgers} times")


def check_labels(report, root):
    total = 0
    for rel in WORKFLOWS:
        path = Path(root) / rel
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(text)
        jobs = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(jobs, dict):
            report.fail(f"{rel} has no jobs")
            continue
        owners = line_owners(text, set(jobs))
        lines = text.splitlines()
        continued = False
        calls = 0
        for index, line in enumerate(lines):
            ends = line.rstrip().endswith("\\")
            if CALL_RE.search(line):
                calls += 1
                if continued or ends:
                    report.fail(f"label {rel}:{index + 1}: runner call is split with \\")
                else:
                    job_name = owners[index]
                    job = jobs.get(job_name) if job_name else None
                    if not isinstance(job, dict):
                        report.fail(f"label {rel}:{index + 1}: runner call is outside a job")
                    else:
                        check_runner_line(report, rel, index + 1, line, job)
            continued = ends
        if rel.endswith("java-nightly.yml") and calls < 1:
            report.fail(f"{rel} has no lab-run, lab-failover, or console-e2e call")
        total += calls
    return total


def earlier_trees(report, readme, tree_sha):
    """The README's optional "Earlier trees:" line: distinct 40-hex commits other than Tree."""
    found = EARLIER_RE.findall(readme)
    if not found:
        return []
    if len(found) != 1:
        report.fail(f"README Earlier trees appears {len(found)} times")
        return []
    shas = found[0].split(" ")
    if not shas or any(not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in shas):
        report.fail(f"README Earlier trees is not a space-separated list of commits: {found[0]!r}")
        return []
    if len(set(shas)) != len(shas) or tree_sha in shas:
        report.fail("README Earlier trees repeats a commit or lists Tree itself")
        return []
    return shas


def check_earlier_trees(report, root, tree_sha, earlier):
    """Each earlier tree is an ancestor of Tree and differs from it only under docs/ or in README.md."""
    for sha in earlier:
        ancestor = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor", sha, tree_sha], capture_output=True, text=True
        )
        if ancestor.returncode != 0:
            report.fail(f"earlier tree {sha} is not an ancestor of {tree_sha}")
            continue
        diff = subprocess.run(
            ["git", "-C", str(root), "diff", "--name-only", "-z", sha, tree_sha], capture_output=True, text=True
        )
        if diff.returncode != 0:
            report.fail(f"git diff {sha} {tree_sha} failed")
            continue
        names = [name for name in diff.stdout.split("\0") if name]
        outside = [name for name in names if not (name.startswith("docs/") or name == "README.md")]
        if outside:
            report.fail(f"earlier tree {sha} differs from {tree_sha} outside docs/: {outside[:3]}")
        else:
            report.ok(f"earlier tree {sha[:12]}: {len(names)} paths differ, all documentation")


def check_tree(report, root, readme_fp, current_logs, negative_logs, records):
    root = Path(root)
    try:
        fingerprint = load_labkit(root).fingerprint(root)
    except Exception as exc:
        report.fail(f"tree fingerprint failed: {exc}")
        fingerprint = None
    if fingerprint is not None and fingerprint != readme_fp:
        report.fail(f"tree fingerprint {fingerprint} differs from README {readme_fp}")
    if fingerprint is not None:
        for item in current_logs + negative_logs:
            got = item["header"]["fingerprint"]
            if got != fingerprint:
                report.fail(f"{item['path']} fingerprint differs from the tree")
    enumerated = {}
    for rel in WORKFLOWS:
        path = root / rel
        if not path.is_file():
            report.fail(f"{rel} is missing under the tree")
            continue
        try:
            _data, combos = enumerate_workflow(path)
        except (yaml.YAMLError, ValueError) as exc:
            report.fail(f"{rel} enumeration failed: {exc}")
            continue
        enumerated[rel] = set(combos)
        report.ok(f"combinations {rel}: {len(combos)}")
    latest, _order = latest_current(records)
    for rel, combos in enumerated.items():
        for job, matrix in sorted(combos):
            record = latest.get((rel, job, matrix))
            if record is None:
                report.fail(f"missing current log for {rel} {job} {matrix}")
            elif record["exit"] != 0:
                report.fail(f"latest current log for {rel} {job} {matrix} exit {record['exit']}")
    for record in records:
        if record["status"] != "current":
            continue
        key = (record["job"], record["matrix"])
        combos = enumerated.get(record["workflow"])
        if combos is None or key not in combos:
            report.fail(
                f"current log {record['log']} is not a workflow combination "
                f"({record['workflow']} {record['job']} {record['matrix']})"
            )
    before_labels = report.failed
    calls = check_labels(report, root)
    if calls and report.failed == before_labels:
        report.ok(f"labels: {calls} runner calls")
    list_path = HERE / "jcstress-list.txt"
    listed = read_text(list_path) if list_path.is_file() else None
    proc = subprocess.run(
        [
            "python3",
            str(root / "java" / "ci" / "run-job"),
            "--list-jcstress",
            str(root / ".github" / "workflows" / "java.yml"),
        ],
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else "no output"
        report.fail(f"list-jcstress exit {proc.returncode}: {tail}")
    elif listed is None:
        report.fail("jcstress-list.txt is missing")
    elif proc.stdout != listed:
        report.fail("list-jcstress output differs from jcstress-list.txt")
    else:
        report.ok("jcstress-list: matches")


def main(argv):
    if len(argv) == 0:
        tree = None
    elif len(argv) == 2 and argv[0] == "--tree":
        tree = Path(argv[1])
        if not tree.is_dir():
            print(f"FAIL: --tree is not a directory: {argv[1]}")
            return 1
    else:
        print("FAIL: usage: check.py [--tree ROOT]")
        return 1

    report = Report()
    readme_path = HERE / "README.md"
    if not readme_path.is_file():
        report.fail("README.md is missing")
        return 1
    readme = read_text(readme_path)
    tree_sha = once(report, readme, TREE_RE, "Tree")
    dirty = once(report, readme, UNCOMMITTED_RE, "Uncommitted")
    fingerprint = once(report, readme, FINGERPRINT_RE, "Fingerprint")
    earlier = earlier_trees(report, readme, tree_sha)
    trees = {tree_sha, *earlier} if tree_sha else None

    before_logs = report.failed
    job_logs = collect_named_logs(report, "logs", True)
    old_logs = collect_named_logs(report, "superseded", True)
    negative_logs = []
    negative_dir = HERE / "negative"
    if negative_dir.is_dir():
        for stem in NEG_STEMS:
            path = negative_dir / f"{stem}.log"
            if path.is_file():
                item = parse_log(report, path, f"negative/{stem}.log", False)
                if item is not None:
                    negative_logs.append(item)
    parsed = [item for item in job_logs + old_logs + negative_logs]
    check_unique_run_ids(report, parsed)
    if report.failed == before_logs and parsed:
        report.ok(f"logs: parsed {len(parsed)}")

    attempt_lines = section(report, readme, "<!-- attempts -->", "<!-- /attempts -->")
    negative_lines = section(report, readme, "<!-- negative -->", "<!-- /negative -->")
    trivy_lines = section(report, readme, "<!-- trivy -->", "<!-- /trivy -->")
    records = []
    by_path = {item["path"]: item for item in job_logs + old_logs}
    if attempt_lines is not None:
        before = report.failed
        rows = table_rows(report, attempt_lines, ATTEMPT_HEADER, "attempts")
        records = attempt_records(report, rows)
        check_attempts(report, records, by_path)
        if report.failed == before:
            report.ok(f"attempts: {len(records)} rows")
        if tree_sha and dirty and fingerprint:
            before = report.failed
            check_current_identity(report, records, by_path, trees, dirty, fingerprint)
            if report.failed == before:
                report.ok("fingerprint: current logs match README")
            before = report.failed
            check_latest_exit(report, records)
            if report.failed == before:
                report.ok("latest: current combinations exit 0")
        if trivy_lines is not None:
            before = report.failed
            trivy_rows = table_rows(report, trivy_lines, TRIVY_HEADER, "trivy")
            found = check_trivy(report, records, by_path, trivy_rows)
            if report.failed == before:
                report.ok(f"trivy: {len(found)} services")
    if negative_lines is not None:
        before = report.failed
        neg_rows = table_rows(report, negative_lines, NEGATIVE_HEADER, "negative")
        check_negative(report, neg_rows, negative_logs, fingerprint, trees)
        if report.failed == before:
            report.ok("negative: java java-nightly")

    list_path = HERE / "jcstress-list.txt"
    list_text = read_text(list_path) if list_path.is_file() else ""
    if not list_path.is_file():
        report.fail("jcstress-list.txt is missing")
    doc_text = ""
    if not PACKAGE_DOC.is_file():
        report.fail(f"package doc is missing: {PACKAGE_DOC.name}")
    else:
        doc_text = read_text(PACKAGE_DOC)
    if list_path.is_file() and doc_text:
        before = report.failed
        check_jcstress(report, records, by_path, doc_text, list_text)
        if report.failed == before:
            report.ok("jcstress: selection matches")

    check_files(report)

    if earlier:
        used = {item["header"]["tree"] for item in job_logs + negative_logs}
        for sha in earlier:
            if sha not in used:
                report.fail(f"earlier tree {sha} is not the tree of any current or negative-control log")

    if tree is not None and fingerprint:
        by_path_current = [item for item in job_logs]
        check_tree(report, tree, fingerprint, by_path_current, negative_logs, records)
        if tree_sha:
            check_earlier_trees(report, tree, tree_sha, earlier)

    if report.failed:
        return 1
    report.ok("check.py: OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
