#!/usr/bin/env python3
"""Phase-4 report check (P4-8).

Checks docs/java-port/phase4/report.md, and the numbers in docs/java-port/phase4/P4-8.md and README.md, against the
evidence of the packages the report draws on. Run with `python3 -B` from anywhere; exit 0 when every check holds.

Sources (P4-8 AM1 items 1 and 2): every source package's own committed check.py is run in a separate Python process
(`--extract`), so the packages' same-named helper modules never collide, on that package's committed evidence
directory; nothing of their code is copied or edited here. A source whose own check reports a problem fails this
check.

    p4-2  docs/evidence/*-phase4-closed-loop-instrument   check(evidence); the A/A noise tables of its README,
                                                            which that check holds equal to the raw files
    p4-4  docs/evidence/*-phase4-closed-loop               check(evidence); attempts from its load_groups,
                                                            check_window, classify_tries and attempt_rows
    p4-5  docs/evidence/*-phase4-open-loop                 evaluate(evidence): (problems, results), results
                                                            holding the attempts and the calibration (P4-5 AM3)
    p4-7  docs/evidence/*-phase4-storebound                evaluate(evidence, "all", inventory): results holding
                                                            the attempts and the window

Window figures (P4-8 AM2 item 3) come from the source's check output when it returns them (p4-7). For p4-4 and p4-5
they are counted here from the window files the source's own check validates, and only when that check passed:
p4-4 window.json, quiet/summary.jsonl and hostyield/summary.jsonl (its check_window); p4-5 window/window.json,
window/quiet-<segment>.jsonl and window/hostyield-<segment>.jsonl (its check_window, check_hostyield and
quiet_summary).

Invariants:
- I1: every number in the checked documents carries a figure marker; the marker names a source and a path into
  that source's recomputed results, its prereg.json, the window figures or (p4-2) its noise tables; the printed
  number must equal the figure after the marker's unit conversion, rounded to the printed decimals. Text markers
  hold a source's text value (a verdict, a time, a commit) and must equal it as printed (a boolean prints as yes or
  no, a missing value as -). A number with no marker fails, a number with a unit or a suffix written onto it (4x,
  37ms, 37-ms) and a number alone in backquotes included, apart from structural numbers (phase 4, item 3,
  ordered-list numbers), the unit phrase "per 1,000" and numbers inside identifiers (p50, P4-5, AM6, §16, dates and
  times, a commit, a backquoted name, path or option). Every section that uses a source links that source's
  evidence directory.
- I2 (AM1 item 4): every section of report.md carries a class marker, GJ (Go against Java), JO (Java only) or N
  (neutral); a figure's class is its source package's (p4-2, p4-4, p4-5: GJ; p4-7: JO). A JO figure in a GJ section,
  a GJ figure in a JO section, or one table holding both, fails. P4-8.md and README.md need no class markers (their
  sections count as N, AM2 item 2).
- I3 (AM1 item 3, AM2 item 1): the limits section of report.md holds, per source and group, the counts of valid,
  void, failed, superseded and calibration-not-held attempts (attempt-counts block) and one row per void, failed or
  superseded try with its cause (attempts block); the calibration steps that did not hold are rows of the
  calibration-steps block, which stands with the calibration results (not in a JO section). Every block is compared
  row by row with the source's own attempt list.
- AM1 item 5: the commits P4-4's and P4-5's images were built from differ only under java/perf/, java/loadgen/,
  docs/ and .gitignore; the Java-only section names P4-7's two commits; a section quoting the CloseWatch (scrape)
  cost says it was measured before P4-10.
- Files of this directory: no symbolic link, no executable bit, no compressed or archive content, no absolute home
  path.

Markers (written right after the number; units after the marker, in the text):
    250.46<!--f p4-4 results/comparison[statistic=median_of_per_run,timing=client_submit_to_succeeded_s,percentile=p50]/go ms_s--> ms
    <!--t p4-4 results/comparison[statistic=median_of_per_run,timing=client_submit_to_succeeded_s,percentile=p50]/verdict-->within noise<!--/t-->
Path roots: results/, prereg/, window/, noise/ (p4-2). List selectors: [key=value,...] or [index].
Units: raw, ms_s (s to ms), ms_us (us to ms), s_ms (ms to s), mib_b (bytes to MiB), kib_b (bytes to KiB),
mib_kib (KiB to MiB), gib_b (bytes to GiB), cpus_nano (nano-CPUs to CPUs), pct (fraction to %).
Cause cells of the attempt blocks hold the source's cause; a cause longer than CAUSE_MAX characters is cut there,
after its clauses naming a service killed at or exited on its memory limit are moved to the front, so the cut never
drops that reason (the full text is in the source's evidence README).

usage: check.py                       check (exit 0 / 1)
       check.py --figures SRC         print every figure path of a source with its value (authoring aid)
       check.py --render-blocks       print the attempt-counts, attempts and calibration-steps blocks
       check.py --extract SRC DIR     (internal) print one source's recomputed figures as JSON
"""
import importlib.util
import json
import re
import stat
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2] if len(HERE.parents) >= 3 else HERE
REPORT = "docs/java-port/phase4/report.md"
DOCS = (REPORT, "docs/java-port/phase4/P4-8.md", "docs/java-port/phase4/README.md")
SOURCES = {
    # name: (evidence glob under docs/evidence, figure class)
    "p4-2": ("*-phase4-closed-loop-instrument", "GJ"),
    "p4-4": ("*-phase4-closed-loop", "GJ"),
    "p4-5": ("*-phase4-open-loop", "GJ"),
    "p4-7": ("*-phase4-storebound", "JO"),
}
MEASURING = ("p4-4", "p4-5", "p4-7")
UNITS = {"raw": 1.0, "ms_s": 1000.0, "ms_us": 0.001, "s_ms": 0.001, "mib_b": 1 / 1048576, "kib_b": 1 / 1024,
         "mib_kib": 1 / 1024, "gib_b": 1 / 1073741824, "cpus_nano": 1e-9, "pct": 100.0}
CLASSES = ("GJ", "JO", "N")
F_MARK = re.compile(r"(?P<num>[−+-]?\d[\d,]*(?:\.\d+)?)<!--f (?P<src>\S+) (?P<path>\S+?) (?P<unit>\S+?)-->")
T_MARK = re.compile(r"<!--t (?P<src>\S+) (?P<path>\S+?)-->(?P<text>.*?)<!--/t-->")
ANY_MARK = re.compile(r"<!--[ft] ")
CLASS_MARK = re.compile(r"<!-- class: (?P<cls>\S+) -->")
ATT_BEGIN, ATT_END = "<!-- attempts:begin -->", "<!-- attempts:end -->"
ATT_HEAD = "| Package | Group | Pair | Try | Runs | Status | Cause |"
CNT_BEGIN, CNT_END = "<!-- attempt-counts:begin -->", "<!-- attempt-counts:end -->"
CNT_HEAD = "| Package | Group | Valid | Void | Failed | Superseded | Calibration not held |"
CAL_BEGIN, CAL_END = "<!-- calibration-steps:begin -->", "<!-- calibration-steps:end -->"
CAL_HEAD = "| Package | Level | Step | Side | Runs | Gateways MiB | Control-api MiB | Cause |"
BLOCKS = ((ATT_BEGIN, ATT_END), (CNT_BEGIN, CNT_END), (CAL_BEGIN, CAL_END))
CATEGORY = {"valid": "valid", "used": "valid", "calibration held": "valid", "void": "void",
            "superseded": "superseded", "calibration not held": "not held"}   # anything else: failed (AM2 item 1)
CAUSE_MAX = 200
CLOSEWATCH_PATH = "results/scrape"
CLOSEWATCH_TEXT = "before P4-10"
# A number, with any letters written onto it (4x, 37ms, 37-ms: still a number); digits followed by letters and more
# digits (a commit such as 5661ca7a23e6) are an identifier. A number before "-", "/" or ":" is still a number (the
# first of 3-4, 20/s, 4:1); dates and clock times are removed before the scan (DATE_TIME).
NUMBER = re.compile(r"(?<![\w.§/:−+-])[−+-]?\d[\d,]*(?:\.\d+)?(?:-?[A-Za-zµ]+)?(?!\w)")
SCIENTIFIC = re.compile(r"(?<![\w.])\d+(?:\.\d+)?[eE][−+-]?\d+(?!\w)")     # 1e3 is a number, not a commit
DATE_TIME = re.compile(r"(?<![\w.:-])(?:\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}(?::\d{2})?Z?)?|\d{1,2}:\d{2}(?::\d{2})?Z?)"
                       r"(?![\w:]|-\d)")
# Backquotes keep their numbers in the scan; only these shapes inside them are dropped: an option (-XX:..., --flag,
# -B) or name=value, an HTTP status line (200 OK), and the required failure message quoted in a negative-control row.
BQ_DROP = re.compile(r"(?<!\S)(?:--?[A-Za-z][\w.:-]*(?:=\S*)?|[A-Za-z_][\w.-]*=\S*)(?!\S)")
HTTP_STATUS = re.compile(r"[1-5]\d\d(?: [A-Z][A-Za-z]*)+")
CONTROL_MESSAGE = re.compile(r"^\| [\w-]+ \| [^|`]* \| fail with `[^`]*` \|$")
KILLED = re.compile(r"killed|memory limit")
STRUCTURAL = re.compile(r"\b(?:[Pp]hase|[Pp]hases|item|items|Scope|step|section|rule|AM\d*)\s+\d+(?:\s*(?:to|-|and)\s*\d+)?")
UNIT_PHRASE = re.compile(r"\bper 1,000\b")   # the unit of the CPU figures, not a figure
SERVICE_PATHS = ("java/perf/", "java/loadgen/", "docs/", ".gitignore")
MAGIC = ((b"\x1f\x8b", "gzip"), (b"PK\x03\x04", "zip"), (b"\xfd7zXZ\x00", "xz"), (b"BZh", "bzip2"),
         (b"\x28\xb5\x2f\xfd", "zstd"), (b"7z\xbc\xaf\x27\x1c", "7z"))
HOME_PATH = re.compile(r"/home/[A-Za-z0-9_.-]+|/Users/[A-Za-z0-9_.-]+")


class Problems:
    def __init__(self):
        self.items, self.notes = [], []

    def add(self, text):
        if text not in self.items:
            self.items.append(text)

    def note(self, text):
        if text not in self.notes:
            self.notes.append(text)


# ------------------------------------------------------------------ extraction (runs inside a subprocess)

def _load(evidence, name="pkgcheck"):
    sys.dont_write_bytecode = True
    spec = importlib.util.spec_from_file_location(name, evidence / "check.py")
    module = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(evidence))
    spec.loader.exec_module(module)
    return module


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _jsonl(path):
    try:
        return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return []


def _utc_seconds(text):
    from datetime import datetime
    return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()


def _yielded(row):
    return (row.get("other_build_lock_free") is True and row.get("gpu_lock_free") is True
            and row.get("other_worker_idle") is True and int(row.get("other_containers") or 0) == 0)


def _quiet(rows):
    times = sorted(_utc_seconds(r["utc"]) for r in rows if "utc" in r)
    gaps = [b - a for a, b in zip(times, times[1:])]
    return {"quiet_samples": len(rows), "quiet_hits": sum(1 for r in rows if r.get("hits")),
            "quiet_largest_gap_s": round(max(gaps), 3) if gaps else None}


def window_p44(evidence):
    """From the files P4-4's check_window validates; called only after its check passed."""
    doc = _json(evidence / "window.json") or {}
    yields = _jsonl(evidence / "hostyield" / "summary.jsonl")
    out = {"window_start": doc.get("window_start"), "window_end": doc.get("window_end"),
           "background_load": doc.get("background_load"), "yield_checks": len(yields),
           "yield_last_yielded": bool(yields) and _yielded(yields[-1])}
    out.update(_quiet(_jsonl(evidence / "quiet" / "summary.jsonl")))
    return out


def window_p45(evidence):
    """From the files P4-5's check_window, check_hostyield and quiet_summary validate; called only after its
    evaluate() returned no problem. One entry per segment (segment_start .. segment_end of window/window.json)."""
    doc = _json(evidence / "window" / "window.json") or {}
    starts, segments = {}, []
    for row in doc.get("segments") or []:
        if row.get("event") == "segment_start":
            starts[row["segment"]] = row["utc"]
        elif row.get("event") == "segment_end":
            name = row["segment"]
            quiet = _jsonl(evidence / "window" / f"quiet-{name}.jsonl")
            yields = _jsonl(evidence / "window" / f"hostyield-{name}.jsonl")
            entry = {"segment": name, "start": starts.get(name), "end": row["utc"], "yield_checks": len(yields),
                     "yield_last_yielded": bool(yields) and _yielded(yields[-1])}
            entry.update(_quiet(quiet))
            segments.append(entry)
    gaps = [s["quiet_largest_gap_s"] for s in segments if s["quiet_largest_gap_s"] is not None]
    return {"segments": segments, "background_load": doc.get("background_load"),
            "marker_deleted": doc.get("marker_deleted"),
            "quiet_samples": sum(s["quiet_samples"] for s in segments),
            "quiet_hits": sum(s["quiet_hits"] for s in segments),
            "quiet_largest_gap_s": max(gaps) if gaps else None,
            "yield_checks": sum(s["yield_checks"] for s in segments)}


def extract_p44(evidence):
    m = _load(evidence)
    problems, rendered = m.check(evidence)
    out = {"problems": [str(p) for p in problems], "results": rendered[1] if rendered else None}
    p = m.Problems()
    prereg, _digest = m.load_prereg(evidence, p)
    m.images_index(evidence, prereg, p)
    groups, runs = m.load_groups(evidence, prereg, p)
    _window_doc, quiet_rows = m.check_window(evidence, runs, prereg, p)
    m.classify_tries(groups, quiet_rows, p)
    out["problems"] += [f"attempt list: {item}" for item in p if str(item) not in out["problems"]]
    out["attempts"] = [{"group": g, "pair": k, "try": t, "runs": r, "status": s, "cause": c or ""}
                       for g, k, t, _name, r, s, c in m.attempt_rows(groups)]
    out["prereg"] = _json(evidence / "prereg.json")
    out["window"] = window_p44(evidence) if not out["problems"] else None
    built = (out["prereg"] or {}).get("images_built_from")
    out["commit"] = built.get("value") if isinstance(built, dict) else built
    return out


def extract_p45(evidence):
    """P4-5 AM3 item 1: evaluate() returns (problems, results) and writes nothing; results["attempts"] (item 3) is
    the attempt list and results["calibration"] (item 2) the calibration steps."""
    m = _load(evidence)
    prereg = _json(evidence / "prereg.json")
    if not hasattr(m, "evaluate"):
        return {"problems": ["check.py has no evaluate() (P4-5 AM3 item 1)"], "results": None, "attempts": None,
                "prereg": prereg, "window": None, "commit": None}
    problems, res = m.evaluate(evidence)
    out = {"problems": [str(p) for p in problems], "results": res, "prereg": prereg}
    if res is not None and not isinstance(res.get("attempts"), list):
        out["problems"].append("results has no attempts list (P4-5 AM3 item 3)")
    rows, cal_rows = [], []
    for e in (res or {}).get("attempts") or []:
        group = e["group"] if e["kind"] != "calibration" else f"calibration {e['group']}"
        if e["kind"] == "superseded":
            group = f"superseded {e['group']}"
        rows.append({"group": group, "pair": e["pair"], "try": e["try"], "runs": ", ".join(e["labels"]),
                     "status": e["status"], "cause": e["cause"]})
    for level, body in sorted(((res or {}).get("calibration") or {}).get("levels", {}).items()):
        for step in body["steps"]:
            if not step["held"]:
                cal_rows.append({"level": level, "step": step["step"], "side": step["side"],
                                 "runs": ", ".join(step["labels"]), "gateways": step["gateway_mem_limit_mib"],
                                 "control_api": step["control_api_mem_limit_mib"], "cause": step["cause"]})
    out["attempts"], out["calibration_not_held"] = rows, cal_rows
    out["window"] = window_p45(evidence) if not out["problems"] else None
    out["commit"] = (prereg or {}).get("git_sha")
    return out


def extract_p47(evidence, root):
    # P4-7's check.py: evaluate(evidence, stage, inventory) returns (problems with .items, results);
    # results["attempts"] entries carry kind, group, pair, try, labels, status and cause; results["window"] holds the
    # window figures; images/provenance.json holds before_commit/after_commit.
    m = _load(evidence)
    inventory = root / "docs/java-port/contract-inventory.md"
    problems, res = m.evaluate(evidence, "all", str(inventory))
    items = problems.items if hasattr(problems, "items") and not callable(problems.items) else list(problems)
    out = {"problems": [str(p) for p in items], "results": res, "prereg": _json(evidence / "prereg.json")}
    if not isinstance((res or {}).get("attempts"), list):
        out["problems"].append("results has no attempts list")
        out["attempts"] = None
    else:
        out["attempts"] = [{"group": e["group"] or e["kind"], "pair": e["pair"], "try": e["try"],
                            "runs": ", ".join(e["labels"]), "status": e["status"], "cause": e["cause"]}
                           for e in res["attempts"]]
    out["window"] = (res or {}).get("window")
    prov = _json(evidence / "images" / "provenance.json") or {}
    out["commit"] = prov.get("after_commit")
    out["commits"] = [prov.get("before_commit"), prov.get("after_commit")]
    return out


def extract_p42(evidence):
    """P4-2 is a tooling package: its check(evidence) holds its README equal to the raw files, and the A/A noise
    figures are read from the README's two noise sections (P4-8 AM1 item 1)."""
    m = _load(evidence)
    problems = m.check(evidence)
    noise = {}
    text = (evidence / "README.md").read_text(encoding="utf-8")
    for title, key in (("## A/A noise", "go"), ("## Java A/A noise", "java")):
        start = text.find(title + "\n")
        if start < 0:
            continue
        body = text[start + len(title) + 1:].split("\n## ", 1)[0]
        entry = {}
        for line in body.splitlines():
            if ":" not in line:
                continue
            name, value = line.split(":", 1)
            name = name.strip().replace(" ", "_")
            values = [v.strip() for v in value.split(",")]
            try:
                nums = [float(v) for v in values]
            except ValueError:
                entry[name] = value.strip()
                continue
            entry[name] = nums if len(nums) > 1 or name.startswith("per-pair") else nums[0]
        noise[key] = entry
    if set(noise) != {"go", "java"}:
        problems = list(problems or []) + ["README.md: the A/A noise sections are missing"]
    return {"problems": [str(p) for p in (problems or [])], "results": None, "noise": noise, "attempts": None,
            "prereg": _json(evidence / "prereg.json"), "window": None, "commit": None}


def extract(name, evidence, root):
    evidence, root = Path(evidence), Path(root)
    if name == "p4-4":
        return extract_p44(evidence)
    if name == "p4-5":
        return extract_p45(evidence)
    if name == "p4-7":
        return extract_p47(evidence, root)
    if name == "p4-2":
        return extract_p42(evidence)
    raise SystemExit(f"unknown source {name}")


# ------------------------------------------------------------------ sources (parent process)

def source_dirs(root, problems):
    found = {}
    for name, (pattern, _cls) in SOURCES.items():
        dirs = sorted(p for p in (root / "docs" / "evidence").glob(pattern) if p.is_dir())
        if not dirs:
            problems.add(f"{name}: no evidence directory docs/evidence/{pattern}")
            continue
        found[name] = dirs[-1]
    return found


def load_sources(root, problems):
    data = {}
    for name, directory in source_dirs(root, problems).items():
        proc = subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--extract", name,
                               str(directory), str(root)], capture_output=True, text=True, timeout=900)
        if proc.returncode != 0:
            problems.add(f"{name}: its check code could not run: {proc.stderr.strip().splitlines()[-1:]}")
            continue
        doc = json.loads(proc.stdout)
        for item in doc.get("problems") or []:
            problems.add(f"{name} ({directory.name}): {item}")
        if name in MEASURING and not isinstance(doc.get("attempts"), list):
            problems.add(f"{name}: no attempt list (I3)")
        doc["dir"] = directory
        data[name] = doc
    return data


def resolve(doc, path):
    node = {"results": doc.get("results"), "prereg": doc.get("prereg"), "window": doc.get("window"),
            "noise": doc.get("noise")}
    for part in path.split("/"):
        select = re.fullmatch(r"(?P<key>[^\[]*)\[(?P<sel>[^\]]*)\]", part)
        key, sel = (select.group("key"), select.group("sel")) if select else (part, None)
        if key:
            if not isinstance(node, dict) or key not in node:
                raise KeyError(path)
            node = node[key]
        if sel is not None:
            if re.fullmatch(r"\d+", sel):
                if not isinstance(node, list) or int(sel) >= len(node):
                    raise KeyError(path)
                node = node[int(sel)]
            else:
                want = dict(item.split("=", 1) for item in sel.split(","))
                hits = [item for item in node if isinstance(item, dict)
                        and all(str(item.get(k)) == v for k, v in want.items())] if isinstance(node, list) else []
                if len(hits) != 1:
                    raise KeyError(path)
                node = hits[0]
    return node


def figure_class(src):
    """AM1 item 4: by source package, whatever the path."""
    return SOURCES[src][1]


# ------------------------------------------------------------------ document parsing

def sections(text):
    """[{heading, level, cls, line, lines}] for every ## / ### heading; a ### without a marker inherits its ##."""
    out, current, parent_cls = [], None, None
    for number, line in enumerate(text.splitlines(), 1):
        heading = re.match(r"^(#{2,3}) (.*)$", line)
        if heading:
            level = len(heading.group(1))
            if level == 2:
                parent_cls = None
            current = {"heading": heading.group(2), "level": level, "cls": None, "line": number, "lines": [],
                       "inherited": parent_cls if level == 3 else None}
            out.append(current)
            continue
        if current is None:
            continue
        found = CLASS_MARK.search(line)
        if found and current["cls"] is None and not [x for x in current["lines"] if x[1].strip()]:
            current["cls"] = found.group("cls")
            if current["level"] == 2:
                parent_cls = current["cls"]
            continue
        if found:
            current.setdefault("misplaced", []).append(number)
        current["lines"].append((number, line))
    for sec in out:
        if sec["cls"] is None and sec["level"] == 3:
            sec["cls"] = sec["inherited"]
    return out


def shown(value):
    """How a text marker prints a source's value."""
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def normalise(num):
    return num.replace("−", "-").replace(",", "")


def rounded(value, printed):
    digits = len(printed.split(".", 1)[1]) if "." in printed else 0
    text = f"{value:.{digits}f}"
    if re.fullmatch(r"-0(?:\.0+)?", text):
        text = text[1:]
    return text


def backquoted(match):
    inner = match.group(1)
    if HTTP_STATUS.fullmatch(inner):
        return " "
    return " " + BQ_DROP.sub(" ", inner) + " "


def strip_for_scan(line):
    line = F_MARK.sub(" ", line)
    line = T_MARK.sub(" ", line)          # the text of a text marker is checked verbatim against its source
    if CONTROL_MESSAGE.match(line):        # the message check.py must print, quoted from negative-controls.json
        line = line[:line.index("| fail with `")]
    line = re.sub(r"`([^`]*)`", backquoted, line)
    line = DATE_TIME.sub(" ", line)
    line = re.sub(r"\]\([^)]*\)", "] ", line)
    line = re.sub(r"<!--.*?-->", " ", line)
    line = re.sub(r"^\s*\d+\.\s", " ", line)
    line = STRUCTURAL.sub(" ", line)
    line = UNIT_PHRASE.sub(" ", line)
    return line


def check_marks(rel, number, line, data, problems, used_figures):
    """Checks every marker of one line; returns [(src, path)] of the figures it holds."""
    marks = [(m.group("src"), m.group("path"), m, True) for m in F_MARK.finditer(line)] + \
            [(m.group("src"), m.group("path"), m, False) for m in T_MARK.finditer(line)]
    if len(ANY_MARK.findall(line)) != len(marks):
        problems.add(f"{rel}:{number}: malformed figure marker")
    held = []
    for src, path, match, is_number in marks:
        if src not in SOURCES:
            problems.add(f"{rel}:{number}: unknown source {src}")
            continue
        if src not in data:
            problems.add(f"{rel}:{number}: source {src} is not loaded")
            continue
        held.append((src, path))
        try:
            value = resolve(data[src], path)
        except KeyError:
            problems.add(f"{rel}:{number}: no figure {src} {path}")
            continue
        used_figures.add((src, path))
        if is_number:
            unit = match.group("unit")
            if unit not in UNITS:
                problems.add(f"{rel}:{number}: unknown unit {unit}")
                continue
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                problems.add(f"{rel}:{number}: figure {src} {path} is not a number")
                continue
            printed = normalise(match.group("num"))
            want = rounded(value * UNITS[unit], printed)
            if printed.lstrip("+") != want:
                problems.add(f"{rel}:{number}: {match.group('num')} but {src} {path} gives {want} (I1)")
        elif match.group("text") != shown(value):
            problems.add(f"{rel}:{number}: '{match.group('text')}' but {src} {path} is '{value}' (I1)")
    scan = strip_for_scan(line)
    for bare in NUMBER.findall(scan) + SCIENTIFIC.findall(scan):
        problems.add(f"{rel}:{number}: number {bare} has no figure marker (I1)")
    return held


def check_doc(rel, text, data, problems, used_figures, require_class=True):
    secs = sections(text)
    if not secs:
        problems.add(f"{rel}: no sections")
    for number, line in enumerate(text.splitlines(), 1):
        if secs and number >= secs[0]["line"]:
            break
        check_marks(rel, number, line, data, problems, used_figures)     # title and lead before the first ##
    in_block = None
    parent_links = set()
    for sec in secs:
        where = f"{rel}:{sec['line']} ({sec['heading']})"
        cls = sec["cls"]
        if cls is None and not require_class:
            cls = "N"
        if cls not in CLASSES:
            problems.add(f"{where}: section has no class marker (GJ, JO or N)")
        for number in sec.get("misplaced", []):
            problems.add(f"{rel}:{number}: class marker not directly under its heading")
        check_marks(rel, sec["line"], sec["heading"], data, problems, used_figures)
        sources_used, linked = set(), set()
        table, table_classes = [], set()
        quotes_closewatch = False

        def close_table():
            if {"GJ", "JO"} <= table_classes:
                problems.add(f"{rel}:{table[0]}: a table mixes Go/Java and Java-only figures (I2)")

        for number, line in sec["lines"]:
            for begin, end in BLOCKS:
                if begin in line:
                    in_block = end
                    if begin == CAL_BEGIN and cls == "JO":
                        problems.add(f"{rel}:{number}: the calibration block stands in a Java-only section (I2)")
            if in_block:
                if in_block in line:
                    in_block = None
                continue
            for target in re.findall(r"\]\(([^)]*)\)", line):
                for name, doc in data.items():
                    if doc["dir"].name in target:
                        linked.add(name)
            is_row = line.lstrip().startswith("|")
            if not is_row and table:
                close_table()
                table, table_classes = [], set()
            for src, path in check_marks(rel, number, line, data, problems, used_figures):
                sources_used.add(src)
                if src == "p4-5" and path.startswith(CLOSEWATCH_PATH):
                    quotes_closewatch = True
                fcls = figure_class(src)
                if is_row:
                    if not table:
                        table.append(number)
                    table_classes.add(fcls)
                if {cls, fcls} == {"GJ", "JO"}:
                    problems.add(f"{rel}:{number}: {fcls} figure {src} {path} in a {cls} section (I2)")
        if table:
            close_table()
        if sec["level"] == 2:
            parent_links = set(linked)
        else:
            linked |= parent_links
        for src in sorted(sources_used - linked):
            problems.add(f"{where}: uses {src} figures but does not link {data[src]['dir'].name} (I1)")
        if quotes_closewatch and CLOSEWATCH_TEXT not in "\n".join(line for _n, line in sec["lines"]):
            problems.add(f"{where}: quotes the CloseWatch cost but does not say it was measured {CLOSEWATCH_TEXT} "
                         f"(P4-8 AM1 item 5)")
    if in_block:
        problems.add(f"{rel}: a block is not closed ({in_block})")


# ------------------------------------------------------------------ I3 attempts

def category(status):
    return CATEGORY.get(str(status), "failed")


def cell(value):
    text = str(value if value is not None else "-").replace("|", "/").replace("\n", " ").strip()
    return text or "-"


def cause_cell(value):
    text = cell(value)
    if len(text) <= CAUSE_MAX:
        return text
    clauses = text.split("; ")
    text = "; ".join([c for c in clauses if KILLED.search(c)] + [c for c in clauses if not KILLED.search(c)])
    return text[:CAUSE_MAX].rstrip() + " …"


def attempt_key(name, row):
    return (name, cell(row["group"]), cell(row["pair"]), cell(row["try"]), cell(row["runs"]), cell(row["status"]),
            cause_cell(row.get("cause")))


def count_rows(data):
    counts = {}
    for name in MEASURING:
        for row in (data.get(name) or {}).get("attempts") or []:
            entry = counts.setdefault((name, cell(row["group"])), {"valid": 0, "void": 0, "failed": 0,
                                                                   "superseded": 0, "not held": 0})
            entry[category(row["status"])] += 1
    return [(name, group) + tuple(str(v[k]) for k in ("valid", "void", "failed", "superseded", "not held"))
            for (name, group), v in sorted(counts.items())]


def attempt_rows_wanted(data):
    return [attempt_key(name, row) for name in MEASURING for row in (data.get(name) or {}).get("attempts") or []
            if category(row["status"]) in ("void", "failed", "superseded")]


def cal_rows_wanted(data):
    return [("p4-5", cell(r["level"]), cell(r["step"]), cell(r["side"]), cell(r["runs"]), cell(r["gateways"]),
             cell(r["control_api"]), cause_cell(r["cause"]))
            for r in (data.get("p4-5") or {}).get("calibration_not_held") or []]


def block(begin, head, rows, end):
    return "\n".join([begin, head, "|" + "---|" * (head.count(" | ") + 1)] +
                     ["| " + " | ".join(r) + " |" for r in rows] + [end])


def render_attempts(data):
    return block(CNT_BEGIN, CNT_HEAD, count_rows(data), CNT_END) + "\n\n" + \
        block(ATT_BEGIN, ATT_HEAD, attempt_rows_wanted(data), ATT_END)


def render_calibration(data):
    return block(CAL_BEGIN, CAL_HEAD, cal_rows_wanted(data), CAL_END)


def block_rows(text, begin, end, head, width, label, problems):
    start, stop = text.find(begin), text.find(end)
    if start < 0 or stop < start:
        problems.add(f"report.md: no {label} block (I3)")
        return None, start
    if text.count(begin) != 1:
        problems.add(f"report.md: more than one {label} block (I3)")
    rows = []
    for line in text[start:stop].splitlines():
        if line.startswith("| ") and line != head:
            cells = tuple(c.strip() for c in line.strip()[2:-2].split(" | "))
            if len(cells) != width:
                problems.add(f"report.md {label}: malformed row {line}")
                continue
            if cells in rows:
                problems.add(f"report.md {label}: duplicate row {line}")
            rows.append(cells)
    return rows, start


def compare_rows(label, got, want, describe, problems):
    got_set, want_set = set(got), set(want)
    for row in sorted(want_set - got_set):
        problems.add(f"report.md {label}: {describe(row)} is not accounted for (I3)")
    for row in sorted(got_set - want_set):
        problems.add(f"report.md {label}: row {' | '.join(row)} is not in the evidence (I3)")


def check_attempts(text, data, problems):
    secs = sections(text)
    limits = [s for s in secs if s["level"] == 2 and s["heading"].lower().startswith("limits")]
    if not limits:
        problems.add("report.md: no limits section")
    next_h2 = [s["line"] for s in secs if s["level"] == 2 and limits and s["line"] > limits[0]["line"]]
    for begin, end, head, width, label, want, describe in (
            (ATT_BEGIN, ATT_END, ATT_HEAD, 7, "attempts", attempt_rows_wanted(data),
             lambda r: f"{r[0]} {r[1]} pair {r[2]} try {r[3]} ({r[5]})"),
            (CNT_BEGIN, CNT_END, CNT_HEAD, 7, "attempt counts", count_rows(data),
             lambda r: f"{r[0]} {r[1]} counts {'/'.join(r[2:])}")):
        rows, start = block_rows(text, begin, end, head, width, label, problems)
        if rows is None:
            continue
        line = text[:start].count("\n") + 1
        if limits and not (limits[0]["line"] <= line and (not next_h2 or line < next_h2[0])):
            problems.add(f"report.md: the {label} block is not inside the limits section (I3)")
        compare_rows(label, rows, want, describe, problems)
    rows, _start = block_rows(text, CAL_BEGIN, CAL_END, CAL_HEAD, 8, "calibration steps", problems)
    if rows is not None:
        compare_rows("calibration steps", rows, cal_rows_wanted(data),
                     lambda r: f"{r[0]} {r[1]} step {r[2]} {r[3]} (not held)", problems)


def check_storebound_commits(text, data, problems):
    """AM1 item 5: the Java-only section names P4-7's two commits (before and after)."""
    if "p4-7" not in data:
        return              # a missing or failing source is already a problem (source_dirs, load_sources)
    commits = data["p4-7"].get("commits") or []
    jo = "\n".join(line for sec in sections(text) if sec["cls"] == "JO" for _n, line in sec["lines"])
    for label, commit in zip(("before", "after"), commits):
        if not commit or not re.fullmatch(r"[0-9a-f]{40}", str(commit)):
            problems.add(f"p4-7: the {label} commit is not recorded in images/provenance.json")
        elif commit[:12] not in jo:
            problems.add(f"report.md: the Java-only section does not name P4-7's {label} commit {commit[:12]} "
                         f"(AM1 item 5)")


def check_same_service_code(root, data, problems):
    """AM1 item 5: P4-4's and P4-5's images come from trees that differ only in the instruments and docs."""
    a, b = (data.get("p4-4") or {}).get("commit"), (data.get("p4-5") or {}).get("commit")
    if not all(re.fullmatch(r"[0-9a-f]{40}", str(c or "")) for c in (a, b)):
        problems.add("the commits P4-4's and P4-5's images were built from are not both recorded (AM1 item 5)")
        return
    proc = subprocess.run(["git", "-C", str(root), "diff", "--name-only", a, b], capture_output=True, text=True)
    if proc.returncode != 0:
        problems.add(f"git diff {a[:12]} {b[:12]} failed: {proc.stderr.strip()}")
        return
    other = [p for p in proc.stdout.split() if not p.startswith(SERVICE_PATHS)]
    if other:
        problems.add(f"P4-4's and P4-5's images come from trees that differ outside the instruments: {other[:5]}")


def check_own_files(directory, problems):
    for path in sorted(directory.rglob("*")):
        rel = path.relative_to(directory)
        if "__pycache__" in rel.parts:
            problems.add(f"{directory.name}/{rel}: __pycache__")
            continue
        if path.is_symlink():
            problems.add(f"{directory.name}/{rel}: symbolic link")
            continue
        if not path.is_file():
            continue
        if path.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
            problems.add(f"{directory.name}/{rel}: executable bit")
        data = path.read_bytes()
        for magic, kind in MAGIC:
            if data.startswith(magic):
                problems.add(f"{directory.name}/{rel}: {kind} content")
        if HOME_PATH.search(data.decode("utf-8", "replace")):
            problems.add(f"{directory.name}/{rel}: an absolute home path")


# ------------------------------------------------------------------ main

def check(root=ROOT):
    problems = Problems()
    check_own_files(HERE, problems)
    data = load_sources(root, problems)
    used = set()
    report = root / REPORT
    if not report.is_file():
        problems.add(f"{REPORT}: missing")
        return problems, data
    for rel in DOCS:
        path = root / rel
        if path.is_file():
            check_doc(rel, path.read_text(encoding="utf-8"), data, problems, used, require_class=(rel == REPORT))
        else:
            problems.add(f"{rel}: missing")
    text = report.read_text(encoding="utf-8")
    check_attempts(text, data, problems)
    check_storebound_commits(text, data, problems)
    check_same_service_code(root, data, problems)
    return problems, data


def flatten(node, prefix=""):
    if isinstance(node, dict):
        for key, value in node.items():
            yield from flatten(value, f"{prefix}/{key}" if prefix else str(key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from flatten(value, f"{prefix}[{index}]")
    else:
        yield prefix, node


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--extract"]:
        print(json.dumps(extract(args[1], args[2], args[3]), default=str))
        return 0
    if args[:1] == ["--figures"]:
        problems = Problems()
        doc = load_sources(ROOT, problems).get(args[1]) or {}
        for root_name in ("results", "prereg", "window", "noise"):
            for path, value in flatten(doc.get(root_name), root_name):
                print(f"{path}\t{value}")
        return 0
    if args[:1] == ["--render-blocks"]:
        problems = Problems()
        data = load_sources(ROOT, problems)
        print(render_attempts(data) + "\n\n" + render_calibration(data))
        return 0
    problems, _data = check()
    for note in problems.notes:
        print(f"NOTE {note}")
    for item in problems.items:
        print(f"FAIL {item}")
    if not problems.items:
        print("PASS")
    return 1 if problems.items else 0


if __name__ == "__main__":
    sys.exit(main())
