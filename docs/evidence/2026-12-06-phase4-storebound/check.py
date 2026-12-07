#!/usr/bin/env python3
"""P4-7 evidence check: control-api request throughput before and after P4-6, Java only.

Recomputes every published figure and verdict from the raw files and checks every attempt against design.json and
the three preregistrations.

usage: python3 -B check.py [--evidence DIR] [--stage sweep|aa|counted|all] [--render] [--json] [--inventory FILE]

  --evidence  the evidence directory (default: the directory of this file)
  --stage     sweep, aa and counted check what exists up to that stage (used inside the measurement window);
              all (the default) is the acceptance check
  --render    write results.json and README.md, print the P4-7.md results block and the D-30 sentence
  --json      print the results

Exit 0 when every check passes, 1 otherwise; every problem is printed on its own line.

Layout: design.json; calibration/sweep-prereg.json, calibration/aa-prereg.json, prereg.json; images/images-before.json,
images/images-after.json, images/build-before/ and images/build-after/ (the raw build records), images/provenance.json;
calibration/runs/<label>/ (sweep and A/A), runs/<label>/ (counted), superseded/<label>/ (attempts of a cut window, and
attempts on other code), superseded/window-<m>/ (the files and cut.json of cut window m); window/window.json,
window/hostyield.jsonl, window/quiet.jsonl, window/manifest.jsonl; copies of java/loadgen/check/checker.py,
java/perf/quiet.py and java/scripts/lab_signatures.py.

What is checked:
- files: no symbolic link, no compression other than one level of gzip; the three copied modules equal the
  repository's;
- rule fixed before counting: design.json's SHA-256 equals window.json's and the design_sha256 of all three
  preregistrations; design.json was written before the first run; each preregistration was written (window.json
  prereg_written: time and SHA-256, equal to the file and to its created_utc) before the first run of its group and
  after the last run of the group before it; aa-prereg.json records the sweep preregistration's SHA-256 and
  prereg.json both calibration preregistrations' SHA-256; K and the A/A spreads in the later preregistrations equal
  check.py's recomputation; no placeholder is left;
- the two commits (P4-7 AM1 items 2 and 3), from git, not from the records: before_commit is an ancestor of
  after_commit, `git diff --name-only` between them is P4-6's allowed paths only and equals provenance.json's list,
  the code fingerprint of after_commit's tree equals every preregistration's and every run's, the D-30 row of
  after_commit's inventory equals provenance.json's copy, and the load generator at after_commit hands the read flag
  to the REST cycle;
- images: images-after.json is the after build, images-before.json is the same records with the control-api Java
  record replaced by the before build's; every record's commit, tag and fingerprint; the two control-api image ids
  differ; the preregistrations' image ids are each file's {tag: image id};
- every run: prereg SHA-256, cell, kind, variant, pair, order, parameters, overrides, limits, cpusets, fingerprint,
  device side, images path (repository-relative) and image ids against its preregistration; the attempt's
  images.json copy; the control-api image, cpuset and cpu.max the stack ran (verified_stack); the load generator's
  mode, clients, duration, warm-up and --rest-read; the copied checker.py's checks and instrument verdict; service
  events; reads issued (above 0 in the steady window); steady requests/s recomputed from rest.hlog;
- pairs: validity, classification of every failed or void try, at most three repeats, no try after a valid one,
  the stop rules of design.json (a stop must be recorded when its condition holds and must name a run that meets
  it; the time budget: no pair try starts with less than PAIR_BUDGET_S left before window.json time_budget_end; a
  time-budget stop names the run that ended a whole pair try, comes at most STOP_AFTER_RUN_MAX_S after it with less
  than FITS_S left, no gap between pair tries exceeded PAIR_GAP_MAX_S or PAIR_GAP_PREREG_MAX_S, and the gaps without
  a preregistration add up to at most PAIR_GAP_TOTAL_MAX_S);
- windows (design.json labels and stop session_cut): every run's label is a label of window.json window_number; each
  earlier window m was cut and is published whole under superseded/ (window-<m>/ with the same design.json, its
  window.json, manifest and cut.json with the reason; each of its attempts as superseded/<label>/); a superseded
  attempt on the preregistered code that no cut.json lists fails; a manifest label whose attempt never began is
  listed as not_started and has no copy; cut_utc is recorded, and the cut window could not be closed by a later
  session at cut_utc (a counted pair without a valid try in its copies, or the marker had expired);
- results: the sweep's K, the A/A spreads, the counted medians, ratios and verdicts; the D-30 row of the working
  tree's inventory is after_commit's row with only its cost texts replaced (the rendered cost sentence, the
  watchdog sentence and the status text, which follows the verdicts);
- window: marker, host-yield summaries, quiet-window coverage, shared tags, manifest; every attempt of the
  evidence and of the manifest has an entry in results["attempts"].
"""
import argparse
import gzip
import hashlib
import importlib.util
import json
import math
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
PREFIX = "p4-7-"
SETTINGS = ("c1", "c2")
CELL_LABELS = {"c1": "on 1 CPU, the lab limit", "c2": "on 2 CPUs"}
VERIFIED = {"c1": ("0-1", "100000 100000", 1_000_000_000), "c2": ("0-1,14-15", "200000 100000", 2_000_000_000)}
C2_OVERRIDES = {"control_api_cpus": 2, "cpuset_plan": "control-api-2cpu"}
SWEEP_LEVELS = {"c1": [8, 16, 32, 64], "c2": [16, 32, 64, 128]}
PAIRS = {"sweep": 1, "aa": 3, "counted": 5}
DURATIONS = {"sweep": (120, 60), "aa": (180, 60), "counted": (180, 60)}
MAX_TRIES = 4                     # the first try and at most three repeats
# design.json decision.not_measurable: per setting, the phase-2 figure of that setting (about 14-20 % on 1 CPU,
# about 8 % on 2 CPUs); a wider A/A spread could hide any plausible cost of that setting.
NOT_MEASURABLE = {"c1": 0.20, "c2": 0.08}
SWEEP_KEEP = 0.95
YIELD_KEYS = {"utc", "other_build_lock_free", "gpu_lock_free", "other_worker_idle", "other_containers",
              "private_log_sha256"}
YIELD_MAX_GAP_S = 330
YIELD_MAX_SPAN_S = 4 * 3600
MARKER_MAX_S = 48 * 3600
P46_PATHS = (re.compile(r"^java/control-api/src/main/"), re.compile(r"^java/control-api/src/test/"),
             re.compile(r"^docs/java-port/contract-inventory\.md$"), re.compile(r"^docs/java-port/phase4/P4-6\.md$"))
LOADGEN_SOURCE = "java/loadgen/src/main/java/dev/fleetrelay/loadgen/Loadgen.java"
READ_WIRING = re.compile(r"restCycle\(\s*control\s*,\s*config\.restRead\s*,")
INVENTORY = "docs/java-port/contract-inventory.md"
COST_TAIL = "(P2-3.md:123)."
# design.json reporting: besides the cost sentence ("Cost of the bound" ... COST_TAIL), the two texts of P4-6's row
# that speak about the cost figure are cost text too and are replaced; each must occur exactly once in after_commit's
# row, and the rest of the row stays byte for byte.
D30_REPLACEMENTS = (
    ("The cost line is phase 2's single observations of `STORE_BOUND` alone; the watchdog's per-call cost on "
     "control-api is not observed.",
     "The store's watchdog runs in both P4-7 variants, so its per-call cost is in both figures and is not "
     "separated."),
    ("measuring the cost is P4-7", None),   # None: d30_status(results), the status text follows the verdicts
)
D30_STATUS_DONE = "P4-7 measured the cost"
SETTING_SHORT = {"c1": "1 CPU", "c2": "2 CPUs"}
# Texts that must not survive in the rendered row (they describe the phase-2 cost line or a pending measurement).
D30_STALE = ("phase 2's single observations", "is not observed", "measuring the cost is P4-7",
             "Cost of the bound (memory mode")
# design.json labels: the first window's labels carry no window number; window n >= 2 (window.json window_number)
# inserts w<n>- after p4-7-cal- (calibration) or p4-7- (counted), so a later window never reuses a cut window's label
# (labkit refuses an out directory that holds a run) and every attempt keeps its own published copy.
LABEL_RES = {
    "counted": re.compile(r"^p4-7-(?:w([2-9])-)?(c[12])-t([1-9])-p([0-4])-([ab])$"),
    "aa": re.compile(r"^p4-7-cal-(?:w([2-9])-)?aa-(c[12])-t([1-9])-p([0-2])-([ab])$"),
    "sweep": re.compile(r"^p4-7-cal-(?:w([2-9])-)?sw-(c[12])-k([0-9]+)-t([1-9])-p(0)-([ab])$"),
}
CUT_DIR = re.compile(r"^window-([1-9])$")      # superseded/window-<m>/: the files of cut window m (design.json stop)
CUT_REASON = "window cut by the session's end"
NOT_PREREGISTERED = "counted stage not preregistered"
LATE_CLOSE_NOTE = "closed by a later session"   # design.json stop session_cut, the late close's window note
PREREG_FILES = {"sweep": "calibration/sweep-prereg.json", "aa": "calibration/aa-prereg.json",
                "counted": "prereg.json"}
RUN_DIRS = {"sweep": "calibration/runs", "aa": "calibration/runs", "counted": "runs"}
STAGES = ("sweep", "aa", "counted")
COPIES = (("checker.py", "java/loadgen/check/checker.py"), ("quiet.py", "java/perf/quiet.py"),
          ("lab_signatures.py", "java/scripts/lab_signatures.py"))
PLACEHOLDER = re.compile(r"@[A-Z0-9_]+@")
ERROR_KIND = re.compile(r"^(http_(io|bad_body|[0-9]{3})|read_(http_(io|[0-9]{3})|bad_body)|above_histogram_max"
                        r"|grpc_[A-Z_]+|status_[A-Z_]+)$")
READ_KIND = re.compile(r"^read_(http_(io|[0-9]{3})|bad_body)$")
PG_RACE = "the database system is starting up"
READINESS = re.compile(r"compose up exited|did not return 200|has no container", re.I)
IMAGE_FAILURE = re.compile(r"id differs from images\.json|is not in images\.json")
STOP_RULES = ("readiness", "postgres-race-twice", "pair-exhausted", "sweep-empty", "time-budget")
# design.json stop time-budget: no pair try starts when less than this is left before window.json time_budget_end
# (the dev smoke's longest pair, two 180 s runs at about 209 s each, plus margin); time_budget_end is at most
# TIME_BUDGET_MAX_S after window_start.
PAIR_BUDGET_S = 480
TIME_BUDGET_MAX_S = 6 * 3600
# review r3 R2-3: window.py fits lets a pair try start only with at least FITS_S left (the runner records run.json
# start about 0.5 s after the command starts, so a try that fits never starts under PAIR_BUDGET_S); a time-budget stop
# is valid only with less than FITS_S left at stop.utc.
FITS_S = PAIR_BUDGET_S + 60
# review r3 R2-2: a time-budget stop is valid only when stop.utc is at most STOP_AFTER_RUN_MAX_S after the end of the
# pair try it names and no gap between two pair tries of the window (end of the one, start of the next) is longer than
# PAIR_GAP_MAX_S, or PAIR_GAP_PREREG_MAX_S when a preregistration was written in the gap (publish, check, fill).
STOP_AFTER_RUN_MAX_S = 600
PAIR_GAP_MAX_S = 900
PAIR_GAP_PREREG_MAX_S = 1800
# review r4 R3-5: and the gaps without a preregistration in them add up to at most PAIR_GAP_TOTAL_MAX_S (a repeat's
# publish and check take a few minutes; the plan's estimate is eight repeats).
PAIR_GAP_TOTAL_MAX_S = 1800
OTHER_FORMATS = (
    (b"PK\x03\x04", "zip"), (b"\xfd7zXZ\x00", "xz"), (b"BZh", "bzip2"), (b"\x28\xb5\x2f\xfd", "zstd"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
)


class Problems:
    def __init__(self):
        self.items = []

    def add(self, text):
        if text not in self.items:
            self.items.append(text)


# ------------------------------------------------------------------ helpers

def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    return sha256_bytes(Path(path).read_bytes())


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_jsonl(path):
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None
    rows = []
    for line in text.splitlines():
        if line.strip():
            try:
                rows.append(json.loads(line))
            except ValueError:
                rows.append(None)
    return rows


def parse_utc(text):
    if not isinstance(text, str):
        raise ValueError(f"not a UTC time: {text!r}")
    value = text.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    if len(value) >= 17 and value[16] in "+-" and value[13] == ":":   # YYYY-MM-DDTHH:MM+00:00 (marker lines)
        value = value[:16] + ":00" + value[16:]
    moment = datetime.fromisoformat(value)
    if moment.tzinfo is None:
        raise ValueError(f"UTC time without zone: {text!r}")
    return moment.astimezone(timezone.utc)


def utc_or_none(text):
    try:
        return parse_utc(text)
    except (ValueError, TypeError):
        return None


def median(values):
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return None
    if n % 2:
        return ordered[n // 2]
    return (ordered[n // 2 - 1] + ordered[n // 2]) / 2


def pairs_order(n, first):
    other = {"A": "B", "B": "A"}[first]
    order = []
    for k in range(n):
        order += [[k, first], [k, other]] if k % 2 == 0 else [[k, other], [k, first]]
    return order


def placeholders(node):
    if isinstance(node, str):
        return PLACEHOLDER.findall(node)
    if isinstance(node, dict):
        return [p for v in node.values() for p in placeholders(v)]
    if isinstance(node, list):
        return [p for v in node for p in placeholders(v)]
    return []


def repo_root(start):
    for path in [Path(start).resolve(), *Path(start).resolve().parents]:
        if (path / ".git").exists():
            return path
    return None


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def images_view(data):
    if not isinstance(data, list):
        return None
    return {rec["tag"]: rec["image_id"] for rec in data if isinstance(rec, dict) and "tag" in rec}


def setting_of(cell):
    for setting in SETTINGS:
        if cell == setting or cell.startswith(f"aa-{setting}") or cell.startswith(f"sw-{setting}-"):
            return setting
    return None


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


# ------------------------------------------------------------------ git (the two commits, independent of the records)

def git(root, *args, data=None):
    try:
        proc = subprocess.run(["git", "-C", str(root), *args], input=data, capture_output=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def git_ok(root, *args):
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=120).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def tree_fingerprint(root, commit):
    """The phase-3 code fingerprint of a commit's tree: SHA-256 over the sorted "<path> <SHA-256>" lines, docs/ and
    README.md excluded (a symbolic link hashes its target, which is the blob's content)."""
    listing = git(root, "ls-tree", "-r", "-z", "--full-tree", commit)
    if listing is None:
        return None
    entries = []
    for item in listing.split(b"\0"):
        if not item:
            continue
        meta, name = item.split(b"\t", 1)
        _mode, kind, obj = meta.split()
        name = name.decode("utf-8", "surrogateescape")
        if kind != b"blob" or name.startswith("docs/") or name == "README.md":
            continue
        entries.append((name, obj.decode()))
    out = git(root, "cat-file", "--batch", data="".join(f"{obj}\n" for _n, obj in entries).encode())
    if out is None:
        return None
    digests, pos = {}, 0
    for _name, obj in entries:
        end = out.index(b"\n", pos)
        header = out[pos:end].split()
        size = int(header[2])
        digests[obj] = sha256_bytes(out[end + 1:end + 1 + size])
        pos = end + 1 + size + 1
    lines = "".join(f"{name} {digests[obj]}\n" for name, obj in sorted(entries))
    return sha256_bytes(lines.encode("utf-8", "surrogateescape"))


def d30_row(text):
    rows = [line for line in text.splitlines() if line.startswith("| D-30 |")]
    return rows[0] if len(rows) == 1 else None


def check_commits(root, prov, fingerprints, problems):
    """P4-7 AM1 items 2, 3 and 5 from git. Returns after_commit's D-30 row (or None)."""
    before, after = prov.get("before_commit"), prov.get("after_commit")
    if not (isinstance(before, str) and re.fullmatch(r"[0-9a-f]{40}", before)
            and isinstance(after, str) and re.fullmatch(r"[0-9a-f]{40}", after)):
        problems.add("images/provenance.json: before_commit and after_commit are not full commit ids")
        return None
    if root is None:
        problems.add("git: no repository around the evidence directory")
        return None
    for name, commit in (("before_commit", before), ("after_commit", after)):
        if not git_ok(root, "cat-file", "-e", f"{commit}^{{commit}}"):
            problems.add(f"git: {name} {commit[:12]} is not a commit of this repository")
            return None
    if before == after or not git_ok(root, "merge-base", "--is-ancestor", before, after):
        problems.add("git: before_commit is not an ancestor of after_commit")
    names = git(root, "diff", "--name-only", "-z", before, after)
    changed = sorted(n.decode("utf-8", "surrogateescape") for n in (names or b"").split(b"\0") if n)
    if not changed:
        problems.add("git: no file changes between before_commit and after_commit")
    for name in changed:
        if not any(p.match(name) for p in P46_PATHS):
            problems.add(f"git: {name} changes between the two commits and is outside P4-6's paths")
    if prov.get("variant_diff") != changed:
        problems.add("images/provenance.json: variant_diff differs from git diff --name-only before after")
    fingerprint = tree_fingerprint(root, after)
    if fingerprint is None:
        problems.add("git: cannot compute the fingerprint of after_commit")
    else:
        for where, value in sorted(fingerprints.items()):
            if value != fingerprint:
                problems.add(f"{where}: fingerprint differs from after_commit's tree")
    source = git(root, "show", f"{after}:{LOADGEN_SOURCE}")
    if source is None or not READ_WIRING.search(source.decode("utf-8", "replace")):
        problems.add("git: the load generator at after_commit does not hand the read flag to the REST cycle")
    inventory = git(root, "show", f"{after}:{INVENTORY}")
    row = d30_row(inventory.decode("utf-8")) if inventory is not None else None
    if row is None:
        problems.add("git: after_commit's inventory has no single D-30 row")
        return None
    _expected, missing = d30_expected(row, "")
    for text in missing:
        problems.add(f"git: after_commit's D-30 row {text}")
    if missing:
        return None
    if prov.get("d30_row_after") != row:
        problems.add("images/provenance.json: d30_row_after differs from after_commit's inventory")
    return row


# ------------------------------------------------------------------ files, formats, copies

def check_files(e, problems):
    for path in sorted(e.rglob("*")):
        rel = path.relative_to(e).as_posix()
        if path.is_symlink():
            problems.add(f"{rel}: symbolic link")
            continue
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        data = path.read_bytes()
        head = data[:512]
        for magic, name in OTHER_FORMATS:
            if head.startswith(magic):
                problems.add(f"{rel}: {name} content (only gzip is allowed)")
        if len(head) > 262 and head[257:262] == b"ustar":
            problems.add(f"{rel}: tar content (only gzip is allowed)")
        if head[:2] == b"\x1f\x8b":
            try:
                inner = gzip.decompress(data)
            except (OSError, EOFError) as exc:
                problems.add(f"{rel}: unreadable gzip ({exc})")
                continue
            if inner[:2] == b"\x1f\x8b" or any(inner.startswith(m) for m, _ in OTHER_FORMATS) \
                    or (len(inner) > 262 and inner[257:262] == b"ustar"):
                problems.add(f"{rel}: gzip whose content is compressed again")


def check_copies(e, root, problems):
    for name, source in COPIES:
        copy = e / name
        if not copy.is_file():
            problems.add(f"{name} is missing")
            continue
        if root is None or not (root / source).is_file():
            problems.add(f"{name}: repository copy {source} not found")
            continue
        if copy.read_bytes() != (root / source).read_bytes():
            problems.add(f"{name} differs from {source}")


# ------------------------------------------------------------------ design and preregistrations

def load_preregs(e, needed, problems):
    preregs, digests = {}, {}
    for group in STAGES:
        path = e / PREREG_FILES[group]
        preregs[group], digests[group] = None, None
        if not path.is_file():
            if group in needed:
                problems.add(f"{PREREG_FILES[group]} is missing")
            continue
        raw = path.read_bytes()
        try:
            prereg = json.loads(raw)
        except ValueError:
            problems.add(f"{PREREG_FILES[group]} is not JSON")
            continue
        if not isinstance(prereg, dict):
            problems.add(f"{PREREG_FILES[group]} is not a JSON object")
            continue
        left = placeholders(prereg)
        if left:
            problems.add(f"{PREREG_FILES[group]}: placeholders left ({', '.join(sorted(set(left)))})")
        preregs[group], digests[group] = prereg, sha256_bytes(raw)
    return preregs, digests


def check_prereg_shapes(preregs, problems):
    for group, prereg in preregs.items():
        if prereg is None:
            continue
        where = PREREG_FILES[group]
        cells = prereg.get("cells") if isinstance(prereg.get("cells"), dict) else {}
        if group in ("sweep", "aa"):
            if prereg.get("kind") != "aa" or prereg.get("variant_key") is not None:
                problems.add(f"{where}: kind is not aa")
            expected_cells = ([f"sw-{s}-k{k}" for s in SETTINGS for k in SWEEP_LEVELS[s]] if group == "sweep"
                              else [f"aa-{s}" for s in SETTINGS])
        else:
            if prereg.get("kind") != "java-only" or prereg.get("variant_key") != "image_set" \
                    or prereg.get("image_ids") is not None:
                problems.add(f"{where}: kind/variant_key/image_ids are not java-only/image_set/null")
            expected_cells = list(SETTINGS)
        if sorted(cells) != sorted(expected_cells):
            problems.add(f"{where}: cells are not {', '.join(expected_cells)}")
        if prereg.get("device_side") != "go":
            problems.add(f"{where}: device_side is not go")
        duration, warmup = DURATIONS[group]
        for name in expected_cells:
            entry = cells.get(name) or {}
            params = entry.get("parameters") or {}
            setting = setting_of(name)
            want = {"mode": "rest", "rest_read": True, "pairs": PAIRS[group], "first": "A",
                    "duration_seconds": duration, "warmup_seconds": warmup}
            if group == "sweep":
                want["clients"] = int(name.rsplit("-k", 1)[1])
            if set(params) != set(want) | {"clients"} or any(params.get(k) != v for k, v in want.items()) \
                    or not (isinstance(params.get("clients"), int) and params["clients"] > 0):
                problems.add(f"{where}: cell {name} parameters are not the design's")
            overrides = entry.get("overrides")
            if overrides != (C2_OVERRIDES if setting == "c2" else {}):
                problems.add(f"{where}: cell {name} overrides are not the {setting} setting's")
            view = cell_of(prereg, name) or {}
            limits = (view.get("limits") or {}).get("control-api") or {}
            cpuset, _cpu_max, nano = VERIFIED.get(setting, (None, None, None))
            if (view.get("cpusets") or {}).get("control-api") != cpuset or limits.get("cpuset") != cpuset \
                    or limits.get("nano_cpus") != nano:
                problems.add(f"{where}: cell {name} control-api cpuset or CPU limit is not the {setting} setting's")


def check_design_chain(e, preregs, digests, window, problems):
    path = e / "design.json"
    if not path.is_file():
        problems.add("design.json is missing")
        return None
    design = read_json(path)
    if not isinstance(design, dict):
        problems.add("design.json is not a JSON object")
    digest = sha256_file(path)
    if window.get("design_sha256") != digest:
        problems.add("window.json: design_sha256 differs from design.json")
    checker_digest = window.get("check_py_sha256")
    if not (isinstance(checker_digest, str) and re.fullmatch(r"[0-9a-f]{64}", checker_digest)):
        problems.add("window.json: check_py_sha256 (check.py when design.json was written) is missing")
    commits = None
    fingerprints = {}
    for group, prereg in preregs.items():
        if prereg is None:
            continue
        where = PREREG_FILES[group]
        if prereg.get("design_sha256") != digest:
            problems.add(f"{where}: design_sha256 differs from design.json")
        if prereg.get("check_py_sha256") != checker_digest:
            problems.add(f"{where}: check_py_sha256 differs from window.json (check.py changed during the window)")
        if commits is None:
            commits = prereg.get("commits")
        elif prereg.get("commits") != commits:
            problems.add(f"{where}: commits differ from the other preregistrations")
        fingerprints[where] = prereg.get("fingerprint")
        written = (window.get("prereg_written") or {}).get(group) or {}
        if written.get("sha256") != digests[group]:
            problems.add(f"window.json: prereg_written.{group} sha256 differs from {where}")
        if written.get("utc") is None or written.get("utc") != prereg.get("created_utc"):
            problems.add(f"window.json: prereg_written.{group} utc differs from {where} created_utc")
    aa, counted = preregs.get("aa"), preregs.get("counted")
    if aa is not None and (aa.get("calibration") or {}).get("sweep_prereg_sha256") != digests.get("sweep"):
        problems.add("calibration/aa-prereg.json: sweep_prereg_sha256 differs from calibration/sweep-prereg.json")
    if counted is not None:
        calibration = counted.get("calibration") or {}
        if calibration.get("sweep_prereg_sha256") != digests.get("sweep"):
            problems.add("prereg.json: sweep_prereg_sha256 differs from calibration/sweep-prereg.json")
        if calibration.get("aa_prereg_sha256") != digests.get("aa"):
            problems.add("prereg.json: aa_prereg_sha256 differs from calibration/aa-prereg.json")
    return commits, fingerprints


def cell_of(prereg, cell):
    entry = (prereg.get("cells") or {}).get(cell) if isinstance(prereg, dict) else None
    if not isinstance(entry, dict):
        return None
    view = dict(prereg)
    for field in ("parameters", "overrides", "limits", "cpusets"):
        if field in entry:
            view[field] = entry[field]
    return view


# ------------------------------------------------------------------ images

def check_images(e, preregs, commits, problems):
    """Two variant images.json from two commits that differ only in the control-api Java record (AM1 item 2)."""
    before = read_json(e / "images" / "images-before.json")
    after = read_json(e / "images" / "images-after.json")
    build_b = read_json(e / "images" / "build-before" / "images.json")
    build_a = read_json(e / "images" / "build-after" / "images.json")
    prov = read_json(e / "images" / "provenance.json")
    ids = {"before": None, "after": None}
    if not all(isinstance(x, list) for x in (before, after, build_b, build_a)) or not isinstance(prov, dict):
        problems.add("images/: images-before, images-after, build-before, build-after or provenance.json is missing")
        return (prov if isinstance(prov, dict) else {}), ids
    key = lambda rec: (rec.get("service"), rec.get("side")) if isinstance(rec, dict) else None
    ca = ("control-api", "java")
    b_commit, a_commit = prov.get("before_commit"), prov.get("after_commit")
    if commits is not None and commits != {"before": b_commit, "after": a_commit}:
        problems.add("preregistration commits differ from images/provenance.json")
    if after != build_a:
        problems.add("images-after.json is not the after build (images/build-after/images.json)")
    if len(build_a) != 8 or sorted(map(key, build_a)) != sorted(
            (s, side) for s in ("control-api", "device-sim", "dispatcher", "stream-gateway") for side in ("go", "java")):
        problems.add("images/build-after/images.json is not the eight service records")
    base_ca = [r for r in build_b if key(r) == ca]
    if len(build_b) != 1 or len(base_ca) != 1:
        problems.add("images/build-before/images.json is not one control-api Java record")
    else:
        expected_before = [base_ca[0] if key(r) == ca else r for r in build_a]
        if before != expected_before:
            problems.add("images-before.json is not the after build with the before control-api record")
    for rec in base_ca:
        if not (rec.get("git_sha") == b_commit and (rec.get("built_from") or {}) == {"kind": "commit", "value": b_commit}
                and rec.get("tag") == f"fleetrelay-perf-control-api:java-{str(b_commit)[:12]}"):
            problems.add("images/build-before: control-api is not built from before_commit (clean) with its commit tag")
    fingerprint = prov.get("fingerprint")
    for rec in build_a:
        if not isinstance(rec, dict):
            problems.add("images/build-after: a record is not an object")
            continue
        if rec.get("git_sha") != a_commit or (rec.get("built_from") or {}) != {"kind": "commit", "value": a_commit}:
            problems.add(f"images/build-after: {key(rec)} is not built from after_commit (clean)")
        if rec.get("tag") != f"fleetrelay-perf-{rec.get('service')}:{rec.get('side')}-{str(a_commit)[:12]}":
            problems.add(f"images/build-after: {key(rec)} tag is not <side>-<after_commit>")
        if rec.get("fingerprint") != fingerprint:
            problems.add(f"images/build-after: {key(rec)} fingerprint differs from provenance.json")
    for rec in (before or []) + (after or []):
        if not (isinstance(rec, dict) and re.fullmatch(r"sha256:[0-9a-f]{64}", str(rec.get("image_id")))):
            problems.add("images/: an image id is not sha256:<64 hex>")
            break
    ids = {"before": {key(r): r.get("image_id") for r in before if isinstance(r, dict)},
           "after": {key(r): r.get("image_id") for r in after if isinstance(r, dict)}}
    if ids["before"].get(ca) is None or ids["before"].get(ca) == ids["after"].get(ca):
        problems.add("the two control-api images have the same id")
    for name in ids["before"]:
        if name != ca and ids["before"][name] != ids["after"].get(name):
            problems.add(f"images-before.json and images-after.json differ in {name}, not only in control-api Java")
    views = {"before": images_view(before), "after": images_view(after)}
    for group in ("sweep", "aa"):
        prereg = preregs.get(group)
        if prereg is None:
            continue
        if prereg.get("image_ids") != views["before"]:
            problems.add(f"{PREREG_FILES[group]}: image_ids differ from images/images-before.json")
        if prereg.get("images") != f"docs/evidence/{e.name}/images/images-before.json":
            problems.add(f"{PREREG_FILES[group]}: images is not the repository-relative images-before.json")
    counted = preregs.get("counted")
    if counted is not None:
        for letter, name in (("A", "before"), ("B", "after")):
            variant = (counted.get("variants") or {}).get(letter) or {}
            if variant.get("image_ids") != views[name]:
                problems.add(f"prereg.json variant {letter} image_ids differ from images/images-{name}.json")
            if variant.get("images") != f"docs/evidence/{e.name}/images/images-{name}.json":
                problems.add(f"prereg.json variant {letter} images is not the repository-relative images-{name}.json")
    return prov, ids


# ------------------------------------------------------------------ runs

class Run:
    def __init__(self, group, label, path, cell, k, letter, tri, clients=None):
        self.group, self.label, self.path = group, label, path
        self.cell, self.k, self.letter, self.tri, self.clients = cell, k, letter, tri, clients
        self.setting = setting_of(cell)
        self.record = read_json(path / "run.json") or {}
        self.loadgen = path / "loadgen"
        self.summary = read_json(self.loadgen / "summary.json") or {}
        self.figure = None
        self.valid = False
        self.cause = None          # (classification, text) when not valid
        self.start = utc_or_none(self.record.get("start"))
        self.end = utc_or_none(self.record.get("end"))

    def where(self):
        return f"{RUN_DIRS[self.group]}/{self.label}"


def label_window(label):
    """(group, window number) of a P4-7 label (design.json labels), or None."""
    for group in STAGES:
        match = LABEL_RES[group].match(str(label))
        if match:
            return group, int(match.group(1) or 1)
    return None


def label_prefix(group, number, rest):
    """The label prefix of `rest` (for example "sw-c1-k8-t1-") in window `number` (design.json labels)."""
    window = "" if number == 1 else f"w{number}-"
    return f"p4-7-cal-{window}{rest}" if group != "counted" else f"p4-7-{window}{rest}"


def discover(e, problems, number=1):
    runs = []
    for group in STAGES:
        base = e / RUN_DIRS[group]
        if not base.is_dir():
            continue
        for path in sorted(p for p in base.iterdir() if p.is_dir()):
            label = path.name
            if group != "counted" and not label.startswith("p4-7-cal-"):
                if group == "sweep" and not label.startswith(PREFIX):
                    problems.add(f"{RUN_DIRS[group]}/{label}: not a p4-7-cal- attempt")
                continue
            if group == "counted" and label.startswith("p4-7-cal-"):
                problems.add(f"runs/{label}: a calibration attempt among the counted runs")
                continue
            match = LABEL_RES[group].match(label)
            if not match:
                other = [g for g in STAGES if g != group and RUN_DIRS[g] == RUN_DIRS[group]]
                if not any(LABEL_RES[g].match(label) for g in other):
                    problems.add(f"{RUN_DIRS[group]}/{label}: label does not follow the preregistered pattern")
                continue
            if int(match.group(1) or 1) != number:
                problems.add(f"{RUN_DIRS[group]}/{label}: a label of window {int(match.group(1) or 1)} in window "
                             f"{number}'s run directories (an earlier window's attempts go to superseded/)")
                continue
            if group == "sweep":
                _w, setting, kval, tri, k, letter = match.groups()
                runs.append(Run(group, label, path, f"sw-{setting}-k{kval}", int(k), letter.upper(), int(tri),
                                int(kval)))
            else:
                _w, setting, tri, k, letter = match.groups()
                cell = setting if group == "counted" else f"aa-{setting}"
                runs.append(Run(group, label, path, cell, int(k), letter.upper(), int(tri)))
    return runs


def error_counts(node):
    errors = (node or {}).get("errors") if isinstance(node, dict) else None
    return errors if isinstance(errors, dict) else {}


def steady_figures(checker, run_dir, warmup):
    """(steady requests/s, steady seconds, successes, first-half req/s, second-half req/s, start epoch s)."""
    path = run_dir / "rest.hlog"
    intervals = checker.read_hlog(path)
    start = None
    for line in path.read_text(encoding="utf-8").splitlines():
        found = re.match(r"#\[StartTime: ([0-9.]+) ", line)
        if found:
            start = float(found.group(1))
            break
    end = max((i.start_sec + i.length_sec for i in intervals), default=0.0)
    steady = [i for i in intervals if i.start_sec >= warmup]
    seconds = end - warmup
    if seconds <= 0 or not steady:
        raise ValueError("rest.hlog has no steady window")
    count = sum(i.histogram.total for i in steady)
    middle = warmup + seconds / 2
    first = [i for i in steady if i.start_sec + i.length_sec <= middle]
    second = [i for i in steady if i.start_sec >= middle]
    first_s = sum(i.length_sec for i in first)
    second_s = sum(i.length_sec for i in second)
    halves = (sum(i.histogram.total for i in first) / first_s if first_s else None,
              sum(i.histogram.total for i in second) / second_s if second_s else None)
    return count / seconds, seconds, count, halves[0], halves[1], start


def control_api_share(run, start_epoch, warmup, seconds, cpus):
    """control-api cgroup CPU in the steady window, as a share of its CPUs (reported, not a verdict)."""
    path = run.path / "samplers" / "cgroup.csv.gz"
    if start_epoch is None or not path.is_file():
        return None
    lines = gzip.decompress(path.read_bytes()).decode("utf-8").splitlines()
    header = lines[0].split(",")
    ui, si, vi = header.index("utc"), header.index("service"), header.index("usage_usec")
    lo, hi = start_epoch + warmup, start_epoch + warmup + seconds
    rows = []
    for line in lines[1:]:
        cols = line.split(",")
        if len(cols) != len(header) or cols[si] != "control-api" or not cols[vi]:
            continue
        moment = parse_utc(cols[ui]).timestamp()
        if lo <= moment <= hi:
            rows.append((moment, int(cols[vi])))
    if len(rows) < 2 or rows[-1][0] <= rows[0][0]:
        return None
    return (rows[-1][1] - rows[0][1]) / 1e6 / (rows[-1][0] - rows[0][0]) / cpus


def argv_value(argv, flag):
    if flag in argv:
        index = argv.index(flag)
        return argv[index + 1] if index + 1 < len(argv) else None
    return None


def check_run_integrity(run, prereg, digest, e, ids, problems):
    """Every preregistered field (design.json validity.integrity). A mismatch is a problem, never a repeat."""
    rec, where = run.record, run.where()
    view = cell_of(prereg, run.cell) if prereg else None
    if not rec:
        problems.add(f"{where}: run.json is missing")
        return False
    if view is None:
        problems.add(f"{where}: cell {run.cell} is not in {PREREG_FILES[run.group]}")
        return False
    params = view.get("parameters") or {}
    n, first = params.get("pairs"), params.get("first")
    expected = {
        "label": run.label, "prereg_sha256": digest, "fingerprint": prereg.get("fingerprint"),
        "kind": prereg.get("kind"), "prereg_cell": run.cell, "parameters": params,
        "overrides": view.get("overrides"), "limits": view.get("limits"), "cpusets": view.get("cpusets"),
        "variant": run.letter, "pair": run.k, "device_side": "go",
    }
    if isinstance(n, int) and first in ("A", "B"):
        expected["order"] = pairs_order(n, first)
        if run.k >= n:
            problems.add(f"{where}: pair {run.k} is outside the {n} preregistered pairs")
    if prereg.get("variant_key") == "image_set":
        variant = (prereg.get("variants") or {}).get(run.letter) or {}
        expected["image_ids"], expected["images"] = variant.get("image_ids"), variant.get("images")
        image_file = "before" if run.letter == "A" else "after"
    else:
        expected["image_ids"], expected["images"] = prereg.get("image_ids"), prereg.get("images")
        image_file = "before"
    ok = True
    for field, value in expected.items():
        if rec.get(field) != value:
            problems.add(f"{where}: {field} differs from {PREREG_FILES[run.group]}")
            ok = False
    if run.clients is not None and params.get("clients") != run.clients:
        problems.add(f"{where}: label K {run.clients} differs from the cell's clients")
        ok = False
    images_copy = run.path / "images.json"
    source = e / "images" / f"images-{image_file}.json"
    if not images_copy.is_file() or not source.is_file() or images_copy.read_bytes() != source.read_bytes() \
            or rec.get("images_sha256") != sha256_file(source):
        problems.add(f"{where}: the attempt's images.json is not images-{image_file}.json")
        ok = False
    # The stack the run measured (docker inspect and the cgroup, recorded by perfkit after up).
    stack = (rec.get("verified_stack") or {}).get("control-api") or {}
    cpuset, cpu_max, nano = VERIFIED[run.setting]
    want_id = (ids.get(image_file) or {}).get(("control-api", "java"))
    if stack.get("image_id") != want_id or (rec.get("service_image_ids") or {}).get("control-api") != want_id:
        problems.add(f"{where}: control-api ran another image than images-{image_file}.json's")
        ok = False
    host = stack.get("HostConfig") or {}
    cgroup = stack.get("cgroup") or {}
    if host.get("CpusetCpus") != cpuset or host.get("NanoCpus") != nano \
            or cgroup.get("cpuset.cpus.effective") != cpuset or cgroup.get("cpu.max") != cpu_max:
        problems.add(f"{where}: control-api's verified cpuset or CPU limit is not the {run.setting} setting's")
        ok = False
    for service in ("dispatcher", "gateway-a", "gateway-b", "device-1"):
        side = "go" if service.startswith("device") else "java"
        name = "stream-gateway" if service.startswith("gateway") else ("device-sim" if side == "go" else service)
        if (rec.get("service_image_ids") or {}).get(service) != (ids.get("after") or {}).get((name, side)):
            problems.add(f"{where}: {service} did not run the after_commit {side} image")
            ok = False
    # The load generator's own record of what it ran.
    argv = rec.get("loadgen_argv") or []
    if run.summary:
        lp = run.summary.get("parameters") or {}
        if run.summary.get("mode") != "rest-throughput" or lp.get("clients") != params.get("clients") \
                or lp.get("duration_seconds") != params.get("duration_seconds") \
                or lp.get("warmup_seconds") != params.get("warmup_seconds"):
            problems.add(f"{where}: loadgen summary mode, clients, duration or warm-up differ from the cell")
            ok = False
    if "--rest-throughput" not in argv or "--rest-read" not in argv \
            or argv_value(argv, "--clients") != str(params.get("clients")):
        problems.add(f"{where}: load-generator command line is not REST throughput with reads at the cell's clients")
        ok = False
    return ok


def postgres_race(run):
    log = run.path / "compose-up.log"
    try:
        text = log.read_text(errors="replace")
    except OSError:
        return False
    return PG_RACE in text and run.record.get("migrate_exit_code") not in (0, None)


def service_events(run):
    observed = run.record.get("services_observed")
    if not isinstance(observed, dict):
        return "services_observed missing"
    names = sorted(set(observed.get("events") or {}) | set(observed.get("restart_count") or {})
                   | set(observed.get("oom_killed") or []))
    if not names:
        return ""
    memory = sorted(observed.get("oom_killed") or [])
    text = "service events: " + ", ".join(names)
    return text + (f" (memory kill: {', '.join(memory)})" if memory else "")


def reads_of(run, checker, warmup):
    """(reads in the whole run, reads in the steady window) from the run's own records (design.json per_run.reads)."""
    rest = run.summary.get("rest") or {}
    total_errors = error_counts(run.summary.get("counts"))
    steady_errors = error_counts(((run.summary.get("windows") or {}).get("steady") or {}).get("counts"))
    whole = (rest.get("successes") or 0) + sum(v for k, v in total_errors.items() if READ_KIND.match(k))
    intervals = checker.read_hlog(run.loadgen / "rest.hlog")
    steady_ok = sum(i.histogram.total for i in intervals if i.start_sec >= warmup)
    steady = steady_ok + sum(v for k, v in steady_errors.items() if READ_KIND.match(k))
    return whole, steady


def classify_run(run, prereg, checker, signatures):
    """Validity of one run (design.json validity.run) and, when not valid, its classification."""
    rec = run.record
    view = cell_of(prereg, run.cell) or {}
    params = view.get("parameters") or {}
    warmup = params.get("warmup_seconds") or 0
    passed = rec.get("verdict") == "passed" and rec.get("exit_code") == 0 and rec.get("failure") is None
    if not passed:
        if rec.get("failure") and signatures.find_signature(run.path):
            return ("host_interference", "host interference: " + signatures.find_signature(run.path)["signature"])
        if postgres_race(run):
            return ("postgres_start_race", "PostgreSQL start race (migrate exit "
                    f"{rec.get('migrate_exit_code')})")
        steps = [s.get("step") for s in rec.get("steps") or [] if isinstance(s, dict)]
        failure = rec.get("failure") or {}
        error = str(failure.get("error"))
        if "loadgen" not in steps:
            text = f"failed before the load generator ran: {failure.get('step')}: {error[:200]}"
            if failure.get("step") == "flags-check":
                return ("refused", "refused before the stack started: " + error[:200])
            if IMAGE_FAILURE.search(error):
                return ("image", "image ids differ from images.json: " + error[:200])
            if READINESS.search(error):
                return ("readiness", text)
            return ("other", text)
        events = service_events(run)
        if events:
            return ("service_event", events)
        failure = rec.get("failure") or {}
        return ("other", f"{rec.get('verdict')} (exit {rec.get('exit_code')}): {failure.get('step')}: "
                f"{str(failure.get('error'))[:200]}")
    events = service_events(run)
    if events:
        return ("service_event", events)
    if rec.get("instrument_verdict") != "within":
        return ("instrument", f"instrument_verdict {rec.get('instrument_verdict')}")
    result = checker.check_result(run.loadgen)
    if result.problems:
        return ("instrument", "loadgen checks: " + "; ".join(result.problems)[:300])
    if result.beyond_instrument:
        return ("instrument", "beyond the instrument: " + "; ".join(result.beyond_instrument)[:300])
    if run.summary.get("void") or run.summary.get("measured_window") is not True:
        return ("other", "loadgen summary void or measured window not reached")
    for kind in error_counts(run.summary.get("counts")):
        if not ERROR_KIND.match(str(kind)):
            return ("other", f"unknown error kind {kind}")
    try:
        whole, steady = reads_of(run, checker, warmup)
    except (OSError, ValueError) as exc:
        return ("other", f"reads: {exc}")
    if steady <= 0:
        return ("other", "no read request in the steady window")
    try:
        rps, seconds, count, h1, h2, start = steady_figures(checker, run.loadgen, warmup)
    except (OSError, ValueError) as exc:
        return ("other", str(exc))
    errors = error_counts(run.summary.get("counts"))
    steady_errors = error_counts(((run.summary.get("windows") or {}).get("steady") or {}).get("counts"))
    cpus = 2 if run.setting == "c2" else 1
    run.figure = {
        "rps": rps, "steady_seconds": seconds, "successes": count, "first_half_rps": h1, "second_half_rps": h2,
        "reads": whole, "steady_reads": steady,
        "errors": sum(v for v in errors.values() if isinstance(v, int)), "errors_by_kind": errors,
        "steady_errors": sum(v for v in steady_errors.values() if isinstance(v, int)),
        "control_api_cpu_share": control_api_share(run, start, warmup, seconds, cpus),
        "loadgen_cpu_steady_mean": ((run.summary.get("process_cpu") or {}).get("steady") or {}).get("mean"),
    }
    return None


def pair_tries(runs, group, prereg, digest, e, ids, checker, signatures, quiet_rows, quiet, problems, ledger):
    """{cell: {k: (try, A run, B run)}} and the per-try entries (design.json validity, classification, repeat)."""
    by_key = {}
    for run in runs:
        if run.group == group:
            by_key.setdefault((run.cell, run.k), {}).setdefault(run.tri, {})[run.letter] = run
    spans = []
    for (cell, k), per_try in by_key.items():
        for tri, halves in per_try.items():
            times = [(h.start, h.end) for h in halves.values()]
            if set(halves) == {"A", "B"} and all(t[0] and t[1] for t in times):
                spans.append({"name": f"{cell}/{k}/{tri}",
                              "start": min(t[0] for t in times).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
                              "end": max(t[1] for t in times).strftime("%Y-%m-%dT%H:%M:%S.%fZ")})
    voided = set(quiet.voided_groups(quiet_rows, spans)) if quiet is not None else set()
    chosen, tries = {}, {}
    for (cell, k), per_try in sorted(by_key.items()):
        numbers = sorted(per_try)
        if numbers != list(range(1, len(numbers) + 1)):
            problems.add(f"{group} {cell} pair {k}: tries are not numbered 1..n ({numbers})")
        if len(numbers) > MAX_TRIES:
            problems.add(f"{group} {cell} pair {k}: more than three repeats")
        picked = None
        entries = []
        for tri in numbers:
            halves = per_try[tri]
            integrity = True
            for run in halves.values():
                integrity = check_run_integrity(run, prereg, digest, e, ids, problems) and integrity
                run.cause = classify_run(run, prereg, checker, signatures)
                run.valid = run.cause is None and integrity
            causes = []
            if set(halves) != {"A", "B"}:
                causes.append(("other", f"missing half ({', '.join(sorted({'A', 'B'} - set(halves)))})"))
            causes += [run.cause for letter, run in sorted(halves.items()) if run.cause]
            if not causes and f"{cell}/{k}/{tri}" in voided:
                causes.append(("quiet", "quiet window: hit, gap or no sample in the pair's span"))
            ok = not causes and integrity
            klass = "valid" if ok else (causes[0][0] if causes else "integrity")
            entry = {"kind": "counted" if group == "counted" else "calibration", "group": f"{group} {cell}",
                     "pair": k, "try": tri, "labels": sorted(r.label for r in halves.values()),
                     "class": klass, "cause": "; ".join(dict.fromkeys(text for _c, text in causes)) or None,
                     "end": max((r.end for r in halves.values() if r.end), default=None),
                     "last_label": max(((r.end, r.label) for r in halves.values() if r.end), default=(None, None))[1]}
            if picked is not None:
                problems.add(f"{group} {cell} pair {k}: try {tri} follows the valid try {picked[0]}")
                entry["status"] = "after a valid try"
            elif ok:
                picked = (tri, halves["A"], halves["B"])
                entry["status"] = "used"
            else:
                entry["status"] = "void" if klass in ("host_interference", "quiet", "image") else "failed"
            entries.append(entry)
            ledger.append(entry)
        tries[(cell, k)] = entries
        if picked is not None:
            chosen.setdefault(cell, {})[k] = picked
    return chosen, tries


# ------------------------------------------------------------------ stop rules

def exhausted(entries):
    """design.json repeat.limit: four tries, none of them valid."""
    return len(entries) >= MAX_TRIES and all(x["status"] in ("failed", "void") for x in entries[:MAX_TRIES])


def stop_triggers(runs, tries_by_group, sweep_result):
    """[(end time, rule, label)] for every condition of design.json stop, in time order."""
    found = []
    races = []
    for run in sorted((r for r in runs if r.end), key=lambda r: r.end):
        if run.cause and run.cause[0] == "readiness":
            found.append((run.end, "readiness", run.label))
        if run.cause and run.cause[0] == "postgres_start_race":
            races.append(run)
    if len(races) >= 2:
        found.append((races[1].end, "postgres-race-twice", races[1].label))
    for group, tries in tries_by_group.items():
        if group == "sweep":
            continue  # design.json stop pair-exhausted: an exhausted sweep level only does not qualify
        for (_cell, _k), entries in tries.items():
            if exhausted(entries):
                last = entries[MAX_TRIES - 1]
                found.append((last["end"], "pair-exhausted", last["last_label"]))
    if sweep_result is not None:
        sweep_runs = [r for r in runs if r.group == "sweep" and r.end]
        for setting in SETTINGS:
            row = sweep_result.get(setting) or {}
            if row.get("complete") and row.get("clients") is None and sweep_runs:
                last = max(sweep_runs, key=lambda r: r.end)
                found.append((last.end, "sweep-empty", last.label))
    return sorted((t for t in found if t[0] is not None), key=lambda t: t[0])


def check_stop(window, runs, triggers, problems):
    stop = window.get("stop")
    if stop is None:
        for moment, rule, label in triggers:
            if any(r.start and r.start > moment for r in runs):
                problems.add(f"stop rule {rule} held after {label} and the window went on")
            else:
                problems.add(f"stop rule {rule} held after {label} and no stop is recorded in window.json")
            return None
        return None
    if not isinstance(stop, dict) or stop.get("rule") not in STOP_RULES:
        problems.add("window.json: stop does not name a design.json stop rule")
        return None
    at = utc_or_none(stop.get("utc"))
    if stop.get("rule") == "time-budget":
        return check_time_budget_stop(window, stop, at, runs, triggers, problems)
    match = [t for t in triggers if t[1] == stop.get("rule") and t[2] == stop.get("label")]
    if not match:
        problems.add(f"window.json: stop {stop.get('rule')} names {stop.get('label')}, which does not meet the rule")
        return None
    if at is None or at < match[0][0]:
        problems.add("window.json: stop.utc is missing or before the run that triggered it ended")
    earlier = [t for t in triggers if t[0] < match[0][0]]
    if earlier:
        problems.add(f"stop rule {earlier[0][1]} held after {earlier[0][2]}, before the recorded stop")
    if at is not None:
        for run in runs:
            if run.start and run.start > at:
                problems.add(f"{run.where()}: started after the window stopped")
    return stop


def pair_try_spans(runs):
    """{(group, cell, pair, try): (first start, last end or None, runs)} of every pair try that has a run."""
    spans = {}
    for run in runs:
        spans.setdefault((run.group, run.cell, run.k, run.tri), []).append(run)
    out = {}
    for key, members in spans.items():
        starts = [r.start for r in members if r.start]
        ends = [r.end for r in members]
        out[key] = (min(starts) if starts else None,
                    max(ends) if ends and all(x is not None for x in ends) else None, members)
    return out


def check_time_budget_stop(window, stop, at, runs, triggers, problems):
    """design.json stop time-budget: recorded between two pair tries, right after the last one ended, when the next one
    would not fit; names the run that ended that pair try (review r3 R2-2)."""
    budget = utc_or_none(window.get("time_budget_end"))
    if at is None:
        problems.add("window.json: stop.utc is missing")
        return stop
    ended = [r for r in runs if r.end and r.end <= at]
    last = max(ended, key=lambda r: r.end, default=None)
    if last is None or last.label != stop.get("label"):
        problems.add(f"window.json: stop time-budget names {stop.get('label')}, which is not the last run that "
                     "ended before stop.utc")
    else:
        _first, try_end, members = pair_try_spans(runs)[(last.group, last.cell, last.k, last.tri)]
        if len(members) != 2 or try_end is None or try_end != last.end:
            problems.add(f"window.json: stop time-budget names {last.label}, which does not end a whole pair try "
                         f"({last.group} {last.cell} pair {last.k} try {last.tri} needs both runs ended, this one "
                         "last)")
        if (at - last.end).total_seconds() > STOP_AFTER_RUN_MAX_S:
            problems.add(f"window.json: stop time-budget recorded {(at - last.end).total_seconds():.0f} s after the "
                         f"pair try it names ended (at most {STOP_AFTER_RUN_MAX_S} s)")
    if budget is not None and (budget - at).total_seconds() >= FITS_S:
        problems.add(f"window.json: stop time-budget with {(budget - at).total_seconds():.0f} s left before "
                     f"time_budget_end, enough for another pair try ({FITS_S} s)")
    written = [utc_or_none(((window.get("prereg_written") or {}).get(g) or {}).get("utc")) for g in STAGES]
    spans = sorted((v[0], v[1], k) for k, v in pair_try_spans(runs).items() if v[0] is not None)
    total = 0.0
    for (_s0, prev_end, prev), (next_start, _e1, nxt) in zip(spans, spans[1:]):
        if prev_end is None or next_start <= prev_end:
            continue
        gap = (next_start - prev_end).total_seconds()
        prereg_gap = any(w and prev_end <= w <= next_start for w in written)
        allowed = PAIR_GAP_PREREG_MAX_S if prereg_gap else PAIR_GAP_MAX_S
        total += 0 if prereg_gap else gap
        if gap > allowed:
            problems.add(f"window.json: stop time-budget after a {gap:.0f} s gap between {prev[0]} {prev[1]} pair "
                         f"{prev[2]} try {prev[3]} and {nxt[0]} {nxt[1]} pair {nxt[2]} try {nxt[3]} (at most "
                         f"{allowed} s)")
    if total > PAIR_GAP_TOTAL_MAX_S:
        problems.add(f"window.json: stop time-budget after gaps between pair tries adding up to {total:.0f} s "
                     f"without a preregistration in them (at most {PAIR_GAP_TOTAL_MAX_S} s, review r4 R3-5)")
    earlier = [t for t in triggers if t[0] <= at]
    if earlier:
        problems.add(f"stop rule {earlier[0][1]} held after {earlier[0][2]}, before the recorded stop")
    for run in runs:
        if run.start and run.start > at:
            problems.add(f"{run.where()}: started after the window stopped")
    return stop


def check_time_budget(window, runs, w_start, problems):
    """design.json stop time-budget: time_budget_end is recorded with window_start, at most TIME_BUDGET_MAX_S after
    it, and no pair try started with less than PAIR_BUDGET_S left before it."""
    raw = window.get("time_budget_end")
    if raw is None:
        problems.add("window.json: time_budget_end is missing")
        return
    budget = parse_utc(raw)
    if not (w_start < budget <= w_start + timedelta(seconds=TIME_BUDGET_MAX_S)):
        problems.add("window.json: time_budget_end is not within 6 hours after window_start")
    tries = {}
    for run in runs:
        if run.start:
            key = (run.group, run.cell, run.k, run.tri)
            tries[key] = min(run.start, tries.get(key, run.start))
    for (group, cell, k, tri), start in sorted(tries.items(), key=lambda x: x[1]):
        if (budget - start).total_seconds() < PAIR_BUDGET_S:
            problems.add(f"{group} {cell} pair {k} try {tri}: started with less than {PAIR_BUDGET_S} s left before "
                         "time_budget_end (stop rule time-budget)")


# ------------------------------------------------------------------ figures and verdicts

def sweep_choice(chosen, tries):
    """K per setting by design.json sweep."""
    result = {}
    for setting in SETTINGS:
        rows = []
        complete = True
        for level in SWEEP_LEVELS[setting]:
            cell = f"sw-{setting}-k{level}"
            picked = (chosen.get(cell) or {}).get(0)
            if picked is None:
                entries = tries.get((cell, 0)) or []
                done = exhausted(entries)
                if not done:
                    complete = False
                rows.append({"clients": level, "mean_rps": None, "clean": False, "labels": None,
                             "control_api_cpu_share": None,
                             "not_qualifying": "four tries, none valid" if done else "no valid try yet"})
                continue
            _tri, a, b = picked
            rows.append({"clients": level, "mean_rps": (a.figure["rps"] + b.figure["rps"]) / 2,
                         "clean": a.figure["errors"] == 0 and b.figure["errors"] == 0,
                         "labels": [a.label, b.label],
                         "control_api_cpu_share": [a.figure["control_api_cpu_share"], b.figure["control_api_cpu_share"]],
                         "loadgen_cpu": [a.figure["loadgen_cpu_steady_mean"], b.figure["loadgen_cpu_steady_mean"]]})
        eligible = [r for r in rows if r["clean"]]
        best = max((r["mean_rps"] for r in eligible), default=None)
        pick = next((r["clients"] for r in eligible if best is not None and r["mean_rps"] >= SWEEP_KEEP * best), None)
        result[setting] = {"clients": pick, "cells": rows, "complete": complete,
                           "largest_chosen": pick is not None and pick == SWEEP_LEVELS[setting][-1]}
    return result


def aa_spread(chosen):
    out = {}
    for setting in SETTINGS:
        per_pair = chosen.get(f"aa-{setting}") or {}
        ratios = [b.figure["rps"] / a.figure["rps"] for _k, (_t, a, b) in sorted(per_pair.items())]
        complete = len(ratios) == PAIRS["aa"]
        out[setting] = {"ratios": ratios, "spread": max(abs(r - 1) for r in ratios) if complete else None,
                        "labels": [[a.label, b.label] for _k, (_t, a, b) in sorted(per_pair.items())]}
    return out


def counted_results(chosen, spreads, stop):
    out = {}
    for setting in SETTINGS:
        per_pair = chosen.get(setting) or {}
        a_rps = [a.figure["rps"] for _k, (_t, a, _b) in sorted(per_pair.items())]
        b_rps = [b.figure["rps"] for _k, (_t, _a, b) in sorted(per_pair.items())]
        ratios = [b / a for a, b in zip(a_rps, b_rps)]
        med_a, med_b = median(a_rps), median(b_rps)
        spread = ((spreads or {}).get(setting) or {}).get("spread")
        row = {"med_A": med_a, "med_B": med_b, "ratios": ratios,
               "ratio_range": [min(ratios), max(ratios)] if ratios else None,
               "d": (med_b / med_a - 1) if med_a and med_b is not None else None,
               "cost": (1 - med_a / med_b) if med_b and med_a is not None else None,
               "spread": spread,
               "errors": {"A": [a.figure["errors"] for _k, (_t, a, _b) in sorted(per_pair.items())],
                          "B": [b.figure["errors"] for _k, (_t, _a, b) in sorted(per_pair.items())]},
               "halves": {"A": [[a.figure["first_half_rps"], a.figure["second_half_rps"]]
                                for _k, (_t, a, _b) in sorted(per_pair.items())],
                          "B": [[b.figure["first_half_rps"], b.figure["second_half_rps"]]
                                for _k, (_t, _a, b) in sorted(per_pair.items())]},
               "control_api_cpu_share": {
                   "A": [a.figure["control_api_cpu_share"] for _k, (_t, a, _b) in sorted(per_pair.items())],
                   "B": [b.figure["control_api_cpu_share"] for _k, (_t, _a, b) in sorted(per_pair.items())]},
               "labels": [[a.label, b.label] for _k, (_t, a, b) in sorted(per_pair.items())]}
        row["not_measurable_above"] = NOT_MEASURABLE[setting]
        if spread is not None and spread > NOT_MEASURABLE[setting]:
            row["verdict"] = "not measurable on this host"
        elif spread is None or len(ratios) != PAIRS["counted"]:
            row["verdict"] = f"not decided: the window stopped ({stop['rule']})" if stop else "incomplete"
        elif (all(r > 1 for r in ratios) or all(r < 1 for r in ratios)) and abs(row["d"]) > spread:
            row["verdict"] = "cost"
        else:
            row["verdict"] = "within noise"
        out[setting] = row
    return out


def fmt_rps(value):
    return f"{value:,.0f}"


def pct(value):
    return f"{100 * value:.1f}"


def render_d30(results, clients, evidence_rel):
    parts = []
    for setting in SETTINGS:
        row = results[setting]
        label = CELL_LABELS[setting]
        if row["verdict"].startswith("not decided"):
            parts.append(f"{label}, {row['verdict']}")
            continue
        detail = (f"{fmt_rps(row['med_A'])} against {fmt_rps(row['med_B'])} requests/s with and without, pair ratios "
                  f"{row['ratio_range'][0]:.3f}-{row['ratio_range'][1]:.3f}, A/A spread {pct(row['spread'])} %")
        if row["verdict"] == "not measurable on this host":
            parts.append(f"{label}, not measurable on this host (A/A spread {pct(row['spread'])} %, above "
                         f"{pct(NOT_MEASURABLE[setting])} %; {detail})")
        elif row["verdict"] == "cost" and row["cost"] > 0:
            parts.append(f"{label}, {pct(row['cost'])} % ({detail})")
        elif row["verdict"] == "cost":
            # Every pair is slower without the bound, beyond the A/A spread: said in words, never a negative cost.
            parts.append(f"{label}, none: {pct(row['med_A'] / row['med_B'] - 1)} % more requests/s with the bound "
                         f"({detail})")
        else:
            # design.json decision.within_noise: the spread bounds what the method resolves; not "no cost".
            # |d| above the spread but pair ratios on both sides of 1: within noise, and said so.
            sides = "; pair ratios on both sides of 1" if abs(row["d"]) > row["spread"] else ""
            parts.append(f"{label}, within noise: a difference below the A/A spread of {pct(row['spread'])} % "
                         f"cannot be resolved by this method ({detail}{sides})")
    k = lambda s: clients.get(s) if clients.get(s) is not None else "no"
    return ("Cost of the bound (P4-7, Java only: control-api with StoreBound on every store route, at P4-6's base, "
            "against P4-6, where only GET /v1/devices and POST /v1/commands keep it, so the cost is that of the "
            "routes P4-6 unwrapped; full PostgreSQL store, P4-3's REST throughput mode with "
            f"{k('c1')} clients on 1 CPU and {k('c2')} on 2 CPUs, each submitting a command and reading it back; "
            f"median of five AB/BA pairs per setting; {evidence_rel}): " + "; ".join(parts)
            + ". The phase-2 figures (memory mode, 64 keep-alive loops, P2-3.md:123: about 14-20 % on 1 CPU, about "
            "8 % on 2 CPUs) were taken with another method and are not directly comparable.")


def d30_status(results):
    """design.json reporting: the status column's text. D30_STATUS_DONE only when every setting has a cost or is
    within noise; otherwise it names the settings P4-7 did not settle (not decided or not measurable)."""
    open_ = [s for s in SETTINGS
             if ((results or {}).get(s) or {}).get("verdict") not in ("cost", "within noise")]
    if not open_:
        return D30_STATUS_DONE
    return ("P4-7 did not settle the cost on " + " and ".join(SETTING_SHORT[s] for s in open_)
            + " (see the cost sentence)")


def d30_expected(after_row, sentence, status=D30_STATUS_DONE):
    """(expected row, [what is missing]): after_commit's row with its cost texts replaced (design.json reporting).

    The cost sentence runs from "Cost of the bound" to COST_TAIL and becomes `sentence`; each D30_REPLACEMENTS text
    must occur exactly once and is replaced; nothing in D30_STALE may survive. Everything else stays byte for byte."""
    missing = []
    start = after_row.find("Cost of the bound")
    end = after_row.find(COST_TAIL, start) if start >= 0 else -1
    if start < 0 or end < 0 or after_row.count("Cost of the bound") != 1:
        return None, ["has no single phase-2 cost sentence (\"Cost of the bound\" ... \"" + COST_TAIL + "\")"]
    end += len(COST_TAIL)
    head, tail = after_row[:start], after_row[end:]
    for old, new in D30_REPLACEMENTS:
        if (head + tail).count(old) != 1:
            missing.append(f"does not contain exactly once: {old!r} (update check.py's D-30 replacements before "
                           "the window)")
            continue
        new = status if new is None else new
        head, tail = head.replace(old, new), tail.replace(old, new)
    expected = head + sentence + tail
    for text in D30_STALE:
        if text in expected:
            missing.append(f"keeps a stale cost text after the replacements: {text!r}")
    return expected, missing


def check_d30(root, after_row, results, clients, evidence_rel, problems, inventory=None):
    """I3: the working tree's D-30 row is after_commit's row with only its cost texts replaced."""
    if after_row is None:
        return None
    sentence = render_d30(results, clients, evidence_rel)
    expected, missing = d30_expected(after_row, sentence, d30_status(results))
    for text in missing:
        problems.add(f"D-30: after_commit's row {text}")
    if expected is None:
        return sentence
    path = Path(inventory) if inventory else (root / INVENTORY if root else None)
    if path is None or not path.is_file():
        problems.add("contract-inventory.md: not found")
        return sentence
    row = d30_row(path.read_text(encoding="utf-8"))
    if row is None:
        problems.add("contract-inventory.md: not exactly one D-30 row")
    elif row != expected:
        problems.add("contract-inventory.md: the D-30 row is not after_commit's row with the computed cost sentence")
    return sentence


# ------------------------------------------------------------------ window

def check_window(e, window, runs, preregs, problems, final):
    yield_rows = read_jsonl(e / "window" / "hostyield.jsonl")
    quiet_rows = read_jsonl(e / "window" / "quiet.jsonl")
    manifest = read_jsonl(e / "window" / "manifest.jsonl")
    if not yield_rows:
        problems.add("window/hostyield.jsonl is missing or empty")
        yield_rows = []
    if not quiet_rows:
        problems.add("window/quiet.jsonl is missing or empty")
        quiet_rows = []
    if manifest is None:
        problems.add("window/manifest.jsonl is missing")
        manifest = []
    starts = [r.start for r in runs if r.start]
    ends = [r.end for r in runs if r.end]
    for run in runs:
        if run.start is None or run.end is None:
            problems.add(f"{run.where()}: start or end is missing")
    first_start, last_end = min(starts, default=None), max(ends, default=None)
    m_start = None
    if window.get("wp") != "P4-7":
        problems.add("window.json wp is not P4-7")
    try:
        m_start = parse_utc(window.get("marker_start"))
        m_until = parse_utc(window.get("marker_until"))
        w_start = parse_utc(window.get("window_start"))
        if (m_until - m_start).total_seconds() > MARKER_MAX_S:
            problems.add("window.json: the marker governs longer than 48 hours")
        if first_start is not None and not (m_start <= w_start <= first_start):
            problems.add("window.json: the marker and the window do not start before the first run")
        check_time_budget(window, runs, w_start, problems)
        written = parse_utc(window.get("design_written_utc"))
        if first_start is not None and not (w_start <= written <= first_start):
            problems.add("window.json: design.json was not written inside the window before the first run")
        if final:
            w_end = parse_utc(window.get("window_end"))
            m_deleted = parse_utc(window.get("marker_deleted"))
            if last_end is not None and not (last_end <= w_end <= m_deleted and last_end <= m_until):
                problems.add("window.json: the window, the marker deletion and until do not cover the last run")
            elif m_deleted > m_until and not late_close_noted(window):
                # review r5 R4-2: only a late close (design.json stop session_cut) ends after the marker's until
                problems.add("window.json: the marker was deleted after its until and no window note "
                             f"\"{LATE_CLOSE_NOTE}: <cause>\" records a late close")
    except ValueError as exc:
        problems.add(f"window.json: {exc}")
    # Each preregistration before the first run of its group and after the last run of the group before it.
    previous_end = None
    for group in STAGES:
        group_runs = [r for r in runs if r.group == group]
        entry = (window.get("prereg_written") or {}).get(group) or {}
        at = utc_or_none(entry.get("utc"))
        if preregs.get(group) is not None:
            g_first = min((r.start for r in group_runs if r.start), default=None)
            if at is None or (g_first is not None and at > g_first):
                problems.add(f"window.json: {PREREG_FILES[group]} was not written before its first run")
            if at is not None and previous_end is not None and at < previous_end:
                problems.add(f"window.json: {PREREG_FILES[group]} was written before the previous stage ended")
        elif group_runs:
            problems.add(f"{RUN_DIRS[group]}: {group} runs without {PREREG_FILES[group]}")
        previous_end = max((r.end for r in group_runs if r.end), default=previous_end)
    if final:
        tags = window.get("shared_tags") if isinstance(window.get("shared_tags"), dict) else {}
        if not isinstance(tags.get("before"), dict) or tags.get("after") != tags.get("before"):
            problems.add("window.json: shared tags after differ from before (or are not recorded)")
    previous, moments = None, []
    for number, row in enumerate(yield_rows, 1):
        if not isinstance(row, dict) or set(row) != YIELD_KEYS:
            problems.add(f"window/hostyield.jsonl line {number}: keys are not the neutral summary keys")
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", str(row.get("private_log_sha256"))):
            problems.add(f"window/hostyield.jsonl line {number}: private_log_sha256 is not a SHA-256")
        try:
            moment = parse_utc(row["utc"])
        except ValueError as exc:
            problems.add(f"window/hostyield.jsonl line {number}: {exc}")
            continue
        if previous is not None and moment < previous:
            problems.add(f"window/hostyield.jsonl line {number}: out of order")
        if previous is not None and (moment - previous).total_seconds() > YIELD_MAX_GAP_S:
            problems.add(f"window/hostyield.jsonl line {number}: more than 5 min 30 s after the previous check")
        previous = moment
        moments.append(moment)
    if moments:
        if (moments[-1] - moments[0]).total_seconds() > YIELD_MAX_SPAN_S:
            problems.add("hostyield: checks span more than 4 hours")
        if m_start is not None and moments[0] < m_start:
            problems.add("hostyield: first check before the marker was written")
        if first_start is not None and moments[-1] > first_start:
            problems.add("hostyield: last check after the first run started")
        last = yield_rows[-1] if isinstance(yield_rows[-1], dict) else {}
        yielded = (last.get("other_build_lock_free") is True and last.get("gpu_lock_free") is True
                   and last.get("other_worker_idle") is True and last.get("other_containers") == 0)
        statement = window.get("background_load")
        if not yielded and not (isinstance(statement, str) and statement.strip()):
            problems.add("hostyield: the last check did not find the host yielded and no background-load statement")
    q_moments = []
    for row in quiet_rows:
        moment = utc_or_none((row or {}).get("utc"))
        if moment is None:
            problems.add("window/quiet.jsonl: a row has no UTC time")
            break
        q_moments.append(moment)
    q_moments.sort()
    if q_moments and first_start is not None and (q_moments[0] > first_start or q_moments[-1] < last_end):
        problems.add("quiet: the monitor did not run for the whole window")
    registered = {row.get("label") for row in manifest if isinstance(row, dict)}
    published = {run.label for run in runs}
    for label in sorted(published - registered):
        problems.add(f"window/manifest.jsonl: {label} is not registered")
    for label in sorted(x for x in registered - published if isinstance(x, str) and x.startswith(PREFIX)):
        if not (e / "superseded" / label).is_dir():
            problems.add(f"window/manifest.jsonl: {label} is registered but not published")
    return quiet_rows


def late_close_noted(window):
    return any(isinstance(n, dict) and str(n.get("text", "")).startswith(LATE_CLOSE_NOTE + ": ")
               and str(n.get("text"))[len(LATE_CLOSE_NOTE) + 2:].strip() for n in window.get("notes") or [])


def closable(stopped, open_pairs):
    """design.json stop session_cut (review r5 R4-2): a later session closes the window (late close) instead of cutting
    it when a stop was recorded or every counted pair has a valid try; the marker may have expired by the time of the
    close (check_window still requires every run to have ended by its until, which the time budget guarantees: an
    attempt after the stop, or after every counted pair is valid, is never allowed, so it cannot turn a window into a
    cut one)."""
    return stopped or not open_pairs


# ------------------------------------------------------------------ attempts and window figures

def open_counted_pairs(prereg, attempts):
    """design.json stop session_cut: the counted pairs of `prereg` with no used (valid) try among `attempts`
    (results["attempts"] entries); ["counted stage not preregistered"] when there is no counted preregistration. An
    empty list means every counted pair has a valid try, so the window can be closed by a later session (late close)
    while its marker holds, and must not be cut (review r4 R3-3)."""
    if not isinstance(prereg, dict):
        return [NOT_PREREGISTERED]
    used = {(a.get("group"), a.get("pair")) for a in attempts or []
            if a.get("kind") == "counted" and a.get("status") == "used"}
    out = []
    for cell, entry in sorted((prereg.get("cells") or {}).items()):
        for k in range(((entry or {}).get("parameters") or {}).get("pairs") or 0):
            if (f"counted {cell}", k) not in used:
                out.append(f"counted {cell} pair {k}")
    return out


def cut_window_open_pairs(path, m, labels, ctx):
    """open_counted_pairs of cut window m, recomputed from its published copies: its prereg.json, its quiet rows and
    the superseded/<label>/ copies of its counted attempts, classified as in the window itself (design.json validity;
    scratch problems, the window's own checks were never run on the copies) against the cut window's own images/
    (review r5 R4-1: a rebuild for the next window may give other image ids). A str is the reason it cannot be
    recomputed."""
    cut_window = read_json(path / "window" / "window.json") or {}
    if "counted" not in (cut_window.get("prereg_written") or {}):
        return [NOT_PREREGISTERED]
    prereg = read_json(path / PREREG_FILES["counted"])
    if not isinstance(prereg, dict):
        return f"the counted preregistration was written but {PREREG_FILES['counted']} is missing"
    scratch = Problems()
    _prov, ids = check_images(path, {}, None, scratch)
    if not ids.get("before") or not ids.get("after"):
        return "images/ (images-before.json, images-after.json and their builds) is missing"
    for letter, name in (("A", "before"), ("B", "after")):
        variant = (prereg.get("variants") or {}).get(letter) or {}
        if variant.get("image_ids") != images_view(read_json(path / "images" / f"images-{name}.json")):
            return f"{PREREG_FILES['counted']} variant {letter} image_ids differ from its images/images-{name}.json"
    base = path.parent
    runs = []
    for label in labels:
        match = LABEL_RES["counted"].match(label)
        if match and int(match.group(1) or 1) == m and (base / label).is_dir():
            _w, setting, tri, k, letter = match.groups()
            runs.append(Run("counted", label, base / label, setting, int(k), letter.upper(), int(tri)))
    attempts = []
    pair_tries(runs, "counted", prereg, sha256_file(path / PREREG_FILES["counted"]), path, ids,
               ctx["checker"], ctx["signatures"], read_jsonl(path / "window" / "quiet.jsonl") or [], ctx["quiet"],
               scratch, attempts)
    return open_counted_pairs(prereg, attempts)


def check_cut_windows(e, number, window, problems, ctx):
    """design.json stop session_cut: window m < number was cut; superseded/window-<m>/ holds its design.json (equal to
    this window's), window/window.json (window_number m, no stop, no window_end), window/manifest.jsonl, its
    preregistrations and cut.json {window, reason, cut_utc, labels, not_started}; each listed attempt is published as
    superseded/<label>/; a manifest label whose attempt never began (not_started, review r4 R3-2) has no copy and no
    ledger line in any copy; the window could not be closed by a later session (no stop and an open counted pair;
    review r4 R3-3, r5 R4-2). Returns ({label: (m, reason)}, {label: (m, reason)} not started)."""
    out, idle = {}, {}
    base = e / "superseded"
    found = {}
    if base.is_dir():
        for path in base.iterdir():
            match = CUT_DIR.match(path.name)
            if path.is_dir() and match:
                found[int(match.group(1))] = path
    for m in sorted(set(found) | set(range(1, number))):
        where = f"superseded/window-{m}"
        if m >= number:
            problems.add(f"{where}: window {m} is not earlier than this window ({number})")
            continue
        path = found.get(m)
        if path is None:
            problems.add(f"{where} is missing: window {number} follows cut window {m}")
            continue
        cut = read_json(path / "cut.json")
        if not isinstance(cut, dict):
            problems.add(f"{where}/cut.json is missing")
            continue
        reason = cut.get("reason")
        if cut.get("window") != m:
            problems.add(f"{where}/cut.json: window is not {m}")
        if not (isinstance(reason, str) and reason.startswith(CUT_REASON + ": ")
                and reason[len(CUT_REASON) + 2:].strip()):
            problems.add(f"{where}/cut.json: reason is not \"{CUT_REASON}: <cause>\"")
            reason = None
        if not (path / "design.json").is_file() or not (e / "design.json").is_file() \
                or sha256_file(path / "design.json") != sha256_file(e / "design.json"):
            problems.add(f"{where}/design.json differs from this window's design.json (decision.after_data)")
        cut_window = read_json(path / "window" / "window.json")
        if not isinstance(cut_window, dict):
            problems.add(f"{where}/window/window.json is missing")
            cut_window = {}
        if cut_window.get("window_number") != m or cut_window.get("window_start") is None:
            problems.add(f"{where}/window/window.json is not the started window {m}")
        if cut_window.get("window_end") is not None:
            problems.add(f"{where}: window {m} recorded its end, so it is closed, not cut")
        old, new = cut_window.get("check_py_sha256"), window.get("check_py_sha256")
        if old != new:
            token = f"check.py {str(old)[:12]} -> {str(new)[:12]}:"
            notes = [n.get("text", "") for n in window.get("notes") or [] if isinstance(n, dict)]
            if not any(text.startswith(token) and text[len(token):].strip() for text in notes):
                problems.add(f"{where}: check.py changed after cut window {m} and no window note \"{token} "
                             "<reason>\" lists the change")
        labels = cut.get("labels")
        if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels):
            problems.add(f"{where}/cut.json: labels is not a list of labels")
            labels = []
        not_started = cut.get("not_started", [])
        if not isinstance(not_started, list) or not all(isinstance(x, str) for x in not_started):
            problems.add(f"{where}/cut.json: not_started is not a list of labels")
            not_started = []
        manifest = read_jsonl(path / "window" / "manifest.jsonl")
        if manifest is None:
            problems.add(f"{where}/window/manifest.jsonl is missing")
            manifest = []
        in_manifest = {str((row or {}).get("label")) for row in manifest if isinstance(row, dict)}
        for label in sorted(in_manifest - set(labels) - set(not_started)):
            if label.startswith(PREFIX):
                problems.add(f"{where}: {label} is in window {m}'s manifest but not in cut.json")
        for label in labels:
            if (label_window(label) or (None, None))[1] != m:
                problems.add(f"{where}/cut.json: {label} is not a label of window {m}")
            record = read_json(base / label / "run.json")
            if not isinstance(record, dict) or record.get("label") != label:
                problems.add(f"superseded/{label}: an attempt of cut window {m} is not published")
            out[label] = (m, reason)
        copied = set()
        for ledger in sorted(base.rglob("ledger.jsonl")) if base.is_dir() else []:
            for row in read_jsonl(ledger) or []:
                if isinstance(row, dict):
                    copied.add(str(row.get("label")))
        for label in not_started:
            if label in labels or (label_window(label) or (None, None))[1] != m or label not in in_manifest:
                problems.add(f"{where}/cut.json: not_started {label} is not a manifest-only label of window {m}")
            if (base / label).exists() or label in copied:
                problems.add(f"{where}/cut.json: not_started {label} has a published copy or ledger line (an "
                             "attempt began)")
            idle[label] = (m, reason)
        # review r4 R3-3: cut only when a later session could not close the window (decision.after_data).
        cut_at = utc_or_none(cut.get("cut_utc"))
        started_at = utc_or_none(cut_window.get("window_start"))
        ends = [utc_or_none((read_json(base / x / "run.json") or {}).get("end")) for x in labels]
        if cut_at is None:
            problems.add(f"{where}/cut.json: cut_utc is missing")
        elif (started_at and cut_at < started_at) or any(t and cut_at < t for t in ends):
            problems.add(f"{where}/cut.json: cut_utc is before the window's start or an attempt's end")
        else:
            stopped = cut_window.get("stop") is not None
            open_pairs = [] if stopped else cut_window_open_pairs(path, m, labels, ctx)
            if isinstance(open_pairs, str):
                problems.add(f"{where}: {open_pairs}")
            elif closable(stopped, open_pairs):
                why = "a stop was recorded" if stopped else "every counted pair has a valid try"
                problems.add(f"{where}: window {m} could have been closed by a later session ({why}), but it was cut "
                             "(design.json stop session_cut, decision.after_data)")
    return out, idle


def superseded_entries(e, preregs, problems, cut=None, idle=None):
    out = []
    cut = cut or {}
    for label, (m, reason) in sorted((idle or {}).items()):
        out.append({"kind": "superseded", "group": None, "pair": None, "try": None, "labels": [label],
                    "class": "not started", "status": "superseded",
                    "cause": f"window {m}: {reason}; registered in the manifest, the attempt never began", "end": None})
    base = e / "superseded"
    if not base.is_dir():
        return out
    want = (preregs.get("counted") or preregs.get("aa") or preregs.get("sweep") or {}).get("fingerprint")
    for path in sorted(p for p in base.iterdir() if p.is_dir() and not CUT_DIR.match(p.name)):
        record = read_json(path / "run.json") or {}
        if record.get("label") not in (None, path.name):
            problems.add(f"superseded/{path.name}: run.json label {record.get('label')}")
        fingerprint = record.get("fingerprint")
        if path.name in cut:
            m, reason = cut[path.name]
            cause = f"window {m}: {reason}"
        elif fingerprint != want:
            cause = f"recorded on code {str(fingerprint)[:12]}, preregistered code is {str(want)[:12]}"
        else:
            problems.add(f"superseded/{path.name}: on the preregistered code, but no superseded/window-<m>/cut.json "
                         "lists it (no recorded reason)")
            cause = "no recorded reason"
        out.append({"kind": "superseded", "group": None, "pair": None, "try": None, "labels": [path.name],
                    "class": "superseded", "status": "superseded", "cause": cause, "end": None})
    return out


def not_run_entries(preregs, tries_by_group, stop):
    out = []
    if stop is None:
        return out
    for group in STAGES:
        prereg = preregs.get(group)
        cells = (prereg or {}).get("cells") or {}
        for cell in sorted(cells):
            for k in range(((cells[cell] or {}).get("parameters") or {}).get("pairs") or 0):
                if (cell, k) not in tries_by_group.get(group, {}):
                    out.append({"kind": "counted" if group == "counted" else "calibration",
                                "group": f"{group} {cell}", "pair": k, "try": None, "labels": [],
                                "class": "not run", "status": "not run",
                                "cause": f"the window stopped ({stop['rule']})", "end": None})
    return out


def check_attempt_ledger(e, ledger, problems):
    """Every p4-7- attempt directory and manifest line has an entry."""
    listed = {label for entry in ledger for label in entry["labels"]}
    for sub in ("calibration/runs", "runs", "superseded"):
        base = e / sub
        if base.is_dir():
            for path in sorted(p for p in base.iterdir() if p.is_dir()):
                if path.name.startswith(PREFIX) and path.name not in listed:
                    problems.add(f"attempts: {sub}/{path.name} (attempt directory) is missing")
    for row in read_jsonl(e / "window" / "manifest.jsonl") or []:
        label = str((row or {}).get("label") or "")
        if label.startswith(PREFIX) and label not in listed:
            problems.add(f"attempts: {label} (window/manifest.jsonl line) is missing")


def window_figures(window, quiet_rows, yields):
    times = sorted(t for t in (utc_or_none((r or {}).get("utc")) for r in quiet_rows) if t)
    gaps = [(b - a).total_seconds() for a, b in zip(times, times[1:])]
    return {key: window.get(key) for key in ("marker_start", "marker_until", "marker_deleted", "window_start",
                                              "time_budget_end", "window_end", "background_load", "stop")} | {
        "quiet_samples": len(quiet_rows), "quiet_hits": sum(1 for r in quiet_rows if (r or {}).get("hits")),
        "quiet_largest_gap_s": max(gaps) if gaps else None, "yield_checks": len(yields)}


# ------------------------------------------------------------------ main

def evaluate(e, stage="all", inventory=None):
    problems = Problems()
    e = Path(e).resolve()
    root = repo_root(e)
    final = stage == "all"
    check_files(e, problems)
    check_copies(e, root, problems)
    try:
        checker = load_module("p47_checker", e / "checker.py")
        quiet = load_module("p47_quiet", e / "quiet.py")
        signatures = load_module("p47_lab_signatures", e / "lab_signatures.py")
    except Exception as exc:  # the copies are checked above; nothing below can run without them
        problems.add(f"cannot load checker.py, quiet.py or lab_signatures.py: {exc}")
        return problems, None
    window = read_json(e / "window" / "window.json")
    if not isinstance(window, dict):
        problems.add("window/window.json is missing")
        window = {}
    stop_recorded = window.get("stop") is not None
    needed = STAGES[:STAGES.index(stage) + 1] if stage in STAGES else STAGES
    if stop_recorded:
        needed = ("sweep",)
    preregs, digests = load_preregs(e, needed, problems)
    check_prereg_shapes(preregs, problems)
    chain = check_design_chain(e, preregs, digests, window, problems)
    commits, fingerprints = chain if chain else (None, {})
    prov, ids = check_images(e, preregs, commits, problems)
    number = window.get("window_number")
    if not (isinstance(number, int) and not isinstance(number, bool) and 1 <= number <= 9):
        problems.add("window.json: window_number is not a window number (1 for the first window)")
        number = 1
    runs = discover(e, problems, number)
    cut, idle = check_cut_windows(e, number, window, problems,
                                  {"ids": ids, "checker": checker, "signatures": signatures, "quiet": quiet})
    for run in runs:
        fingerprints[run.where()] = run.record.get("fingerprint")
    fingerprints["images/provenance.json"] = prov.get("fingerprint")
    after_row = check_commits(root, prov, fingerprints, problems)
    quiet_rows = check_window(e, window, runs, preregs, problems, final)
    ledger, chosen, tries_by_group = [], {}, {}
    for group in STAGES:
        if preregs.get(group) is None:
            continue
        chosen[group], tries_by_group[group] = pair_tries(runs, group, preregs[group], digests[group], e, ids,
                                                          checker, signatures, quiet_rows, quiet, problems, ledger)
    results = {"sweep": None, "aa": None, "counted": None}
    if "sweep" in chosen:
        results["sweep"] = sweep_choice(chosen["sweep"], tries_by_group["sweep"])
    triggers = stop_triggers(runs, tries_by_group, results["sweep"])
    stop = check_stop(window, runs, triggers, problems)
    if stop_recorded and stop is None:
        stop = window.get("stop")
    if results["sweep"] is not None:
        for group in ("aa", "counted"):
            prereg = preregs.get(group)
            if prereg is None:
                continue
            for setting in SETTINGS:
                cell = f"aa-{setting}" if group == "aa" else setting
                got = (((prereg.get("cells") or {}).get(cell) or {}).get("parameters") or {}).get("clients")
                if got != results["sweep"][setting]["clients"]:
                    problems.add(f"{PREREG_FILES[group]}: {cell} clients {got} is not the sweep's choice "
                                 f"{results['sweep'][setting]['clients']}")
                if ((prereg.get("calibration") or {}).get("sweep") or {}).get(setting) != \
                        results["sweep"][setting]["clients"]:
                    problems.add(f"{PREREG_FILES[group]}: calibration sweep {setting} is not the sweep's choice")
    if "aa" in chosen:
        results["aa"] = aa_spread(chosen["aa"])
        counted = preregs.get("counted")
        if counted is not None:
            stored = (counted.get("calibration") or {}).get("aa_spread") or {}
            for setting in SETTINGS:
                value = results["aa"][setting]["spread"]
                if not (is_number(stored.get(setting)) and value is not None
                        and math.isclose(stored[setting], value, rel_tol=1e-9, abs_tol=1e-12)):
                    problems.add(f"prereg.json: calibration aa_spread {setting} differs from the recomputed spread")
    if "counted" in chosen or (stop is not None and final):
        results["counted"] = counted_results(chosen.get("counted") or {}, results["aa"], stop)
        if final:
            for setting, row in results["counted"].items():
                if row["verdict"] == "incomplete":
                    problems.add(f"counted {setting}: incomplete (no A/A spread or not five valid pairs)")
            if all(row["verdict"] != "incomplete" for row in results["counted"].values()):
                clients = {s: (results["sweep"] or {}).get(s, {}).get("clients") for s in SETTINGS}
                results["d30"] = check_d30(root, after_row, results["counted"], clients, f"docs/evidence/{e.name}",
                                           problems, inventory)
                results["d30_status"] = d30_status(results["counted"])
    if final:
        for group, tries in tries_by_group.items():
            prereg = preregs[group]
            for cell, entry in ((prereg.get("cells") or {}).items()):
                for k in range(((entry or {}).get("parameters") or {}).get("pairs") or 0):
                    if (cell, k) not in tries and stop is None:
                        problems.add(f"{group} {cell} pair {k}: no attempt")
                    elif (cell, k) in tries and k not in (chosen[group].get(cell) or {}) and stop is None \
                            and not (group == "sweep" and exhausted(tries[(cell, k)])):
                        problems.add(f"{group} {cell} pair {k}: no valid try")
    ledger += not_run_entries(preregs, tries_by_group, stop)
    ledger += superseded_entries(e, preregs, problems, cut, idle)
    if final:
        check_attempt_ledger(e, ledger, problems)
    results["runs"] = {run.label: {"figure": run.figure, "valid": run.valid,
                                   "cause": run.cause[1] if run.cause else None} for run in runs}
    order = {"calibration": 0, "counted": 1, "superseded": 2}
    for entry in ledger:
        entry.pop("last_label", None)
        entry["end"] = entry["end"].strftime("%Y-%m-%dT%H:%M:%S.%fZ") if isinstance(entry["end"], datetime) \
            else entry["end"]
    results["attempts"] = sorted(ledger, key=lambda x: (order[x["kind"]], str(x["group"]),
                                                        -1 if x["pair"] is None else x["pair"],
                                                        -1 if x["try"] is None else x["try"], x["labels"]))
    results["stop_triggers"] = [{"utc": t[0].strftime("%Y-%m-%dT%H:%M:%S.%fZ"), "rule": t[1], "label": t[2]}
                                for t in triggers]
    results["window"] = window_figures(window, quiet_rows, read_jsonl(e / "window" / "hostyield.jsonl") or [])
    results["window"]["number"] = number
    results["window"]["cut_windows"] = sorted({m for m, _reason in list(cut.values()) + list(idle.values())})
    results["check_py"] = check_published_checker(e, window, problems, final)
    stored = read_json(e / "results.json")
    if final and stored is not None and stored != json.loads(json.dumps(results)):
        problems.add("results.json differs from the recomputed results")
    readme = e / "README.md"
    if final and readme.is_file() and results.get("counted") \
            and readme.read_text(encoding="utf-8") != render_readme(results):
        problems.add("README.md differs from the rendered results")
    return problems, results


def check_published_checker(e, window, problems, final):
    """design.json design_file: E/check.py is the check.py recorded when design.json was written, or the window log
    has a note "check.py <recorded 12> -> <published 12>: <reason>" (P4-7.md Deviations lists it too)."""
    recorded = window.get("check_py_sha256")
    path = e / "check.py"
    published = sha256_file(path) if path.is_file() else None
    out = {"recorded": recorded, "published": published, "same": published is not None and published == recorded}
    if not final:
        return out
    if published is None:
        problems.add("check.py: the evidence directory has no check.py")
    elif published != recorded:
        token = f"check.py {str(recorded)[:12]} -> {published[:12]}:"
        notes = [n.get("text", "") for n in window.get("notes") or [] if isinstance(n, dict)]
        if not any(text.startswith(token) and text[len(token):].strip() for text in notes):
            problems.add(f"check.py differs from the check.py recorded when design.json was written and no window "
                         f"note \"{token} <reason>\" lists the change")
    return out


def render_block(results):
    lines = ["| Setting | K | median A (before) | median B (after) | pair ratios B/A | A/A spread | verdict |",
             "|---|---|---|---|---|---|---|"]
    for setting in SETTINGS:
        row = results["counted"][setting]
        k = ((results.get("sweep") or {}).get(setting) or {}).get("clients")
        rr = row["ratio_range"]
        cells = [CELL_LABELS[setting], str(k) if k is not None else "-",
                 fmt_rps(row["med_A"]) if row["med_A"] is not None else "-",
                 fmt_rps(row["med_B"]) if row["med_B"] is not None else "-",
                 f"{rr[0]:.3f}-{rr[1]:.3f}" if rr else "-",
                 f"{pct(row['spread'])} %" if row["spread"] is not None else "-",
                 row["verdict"] + (f" ({pct(row['cost'])} %)" if row["verdict"] == "cost" else "")]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def render_readme(results):
    out = ["# P4-7 evidence: control-api request throughput with and without StoreBound (Java only)", "",
           "Written by `check.py --render` from the raw files of this directory; `python3 -B check.py` recomputes "
           "every figure and fails when this file, results.json or the inventory row differ.", "",
           "## Results", "", render_block(results), "",
           f"check.py recorded when design.json was written: `{str((results.get('check_py') or {}).get('recorded'))[:12]}`; "
           f"this directory's check.py is {'the same file' if (results.get('check_py') or {}).get('same') else 'a changed file (see window/window.json notes)'}.", ""]
    if results.get("d30"):
        out += ["D-30 cost sentence:", "", "> " + results["d30"], ""]
    cut = (results.get("window") or {}).get("cut_windows") or []
    if cut:
        out += [f"This is window {results['window']['number']}. Window(s) {', '.join(map(str, cut))} were cut by the "
                "session's end before they finished; their files are in `superseded/window-<m>/` and every attempt "
                "they made is listed below as superseded, outside the results (design.json stop session_cut).", ""]
    out += ["## Attempts", "", "| group | pair | try | labels | status | cause |", "|---|---|---|---|---|---|"]
    for entry in results["attempts"]:
        out.append(f"| {entry['group'] or '-'} | {entry['pair'] if entry['pair'] is not None else '-'} | "
                   f"{entry['try'] if entry['try'] is not None else '-'} | {', '.join(entry['labels']) or '-'} | "
                   f"{entry['status']} | {entry['cause'] or '-'} |")
    out += ["", "## Runs", "", "Second/first is the second half's steady requests/s over the first half's "
            "(descriptive, part of no rule: the acknowledgement backlog of the REST mode grows through a run, so the "
            "method pulls the difference between the variants towards zero; design.json method_limits).", "",
            "| run | steady req/s | first half | second half | second/first | reads (steady) | errors | "
            "control-api CPU share | valid |", "|---|---|---|---|---|---|---|---|---|"]
    for label, run in sorted(results["runs"].items()):
        f = run["figure"] or {}
        num = lambda v, fmt="{:,.0f}": fmt.format(v) if isinstance(v, (int, float)) else "-"
        first, second = f.get("first_half_rps"), f.get("second_half_rps")
        ratio = second / first if isinstance(first, (int, float)) and isinstance(second, (int, float)) and first \
            else None
        out.append(f"| {label} | {num(f.get('rps'))} | {num(first)} | {num(second)} | {num(ratio, '{:.3f}')} | "
                   f"{num(f.get('steady_reads'))} | {num(f.get('errors'))} | "
                   f"{num(f.get('control_api_cpu_share'), '{:.2f}')} | {'yes' if run['valid'] else 'no'} |")
    return "\n".join(out) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--evidence", default=str(HERE))
    parser.add_argument("--stage", choices=("sweep", "aa", "counted", "all"), default="all")
    parser.add_argument("--render", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--inventory", default=None, help="contract-inventory.md to read (default: the repository's)")
    parser.add_argument("--d30-preview", metavar="COMMIT", default=None,
                        help="before the window: print COMMIT's D-30 row with its cost texts replaced (the cost "
                             "sentence as <COST SENTENCE>) and fail when a replacement does not apply")
    parser.add_argument("--repo", default=".", help="repository for --d30-preview (default: the current directory)")
    args = parser.parse_args(argv)
    if args.d30_preview:
        root = repo_root(Path(args.repo).resolve())
        data = git(root, "show", f"{args.d30_preview}:{INVENTORY}") if root else None
        row = d30_row(data.decode("utf-8")) if data is not None else None
        if row is None:
            print(f"FAIL {args.d30_preview}: no single D-30 row in {INVENTORY}")
            return 1
        expected, missing = d30_expected(row, "<COST SENTENCE>", "<STATUS: " + D30_STATUS_DONE + " or P4-7 did not "
                                         "settle the cost on <settings> (see the cost sentence)>")
        print(expected if expected is not None else row)
        for text in missing:
            print(f"FAIL D-30 row {text}")
        return 1 if missing else 0
    e = Path(args.evidence).resolve()
    if args.render:
        (e / "results.json").unlink(missing_ok=True)
    problems, results = evaluate(e, args.stage, args.inventory)
    if args.json and results is not None:
        print(json.dumps(results, indent=2, sort_keys=True, default=str))
    if args.render and results is not None and results.get("counted"):
        (e / "results.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (e / "README.md").write_text(render_readme(results), encoding="utf-8")
        print(render_block(results))
        print()
        print(results.get("d30"))
    for item in problems.items:
        print(f"FAIL {item}")
    if not problems.items:
        print(f"PASS stage {args.stage}")
    return 1 if problems.items else 0


if __name__ == "__main__":
    sys.exit(main())
