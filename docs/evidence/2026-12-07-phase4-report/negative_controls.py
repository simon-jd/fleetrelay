#!/usr/bin/env python3
"""Negative and positive controls of the phase-4 report check (P4-8).

usage: python3 -B docs/evidence/2026-12-07-phase4-report/negative_controls.py [-j N]

Builds a base copy in a temporary directory, never in the repository: the committed java/ and docs/ trees (git
archive HEAD, so every source check runs in its repository mode, as in an acceptance run) with the working tree's
report documents and check.py on top, and a .git file naming the repository's git directory (git also runs with
GIT_DIR set to it). Each control hard-links the base (every write first unlinks the file, so the base is never
changed), changes one thing, runs the copied check.py and requires exit 1 with the named text (positive controls:
exit 0 and PASS). Writes negative-controls.json beside this file and exits 0 when every control gave its required
result.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
WT = HERE.parents[2]
JOBS = int(sys.argv[sys.argv.index("-j") + 1]) if "-j" in sys.argv else 4
OUT = HERE / "negative-controls.json"
REPORT = "docs/java-port/phase4/report.md"
P48DOC = "docs/java-port/phase4/P4-8.md"
README = "docs/java-port/phase4/README.md"
RDIR = "docs/evidence/" + HERE.name
CHECK = RDIR + "/check.py"


def evidence(glob):
    dirs = sorted((WT / "docs/evidence").glob(glob))
    if not dirs:
        raise SystemExit(f"no docs/evidence/{glob}")
    return "docs/evidence/" + dirs[-1].name


P42 = evidence("*-phase4-closed-loop-instrument")
P44 = evidence("*-phase4-closed-loop")
P45 = evidence("*-phase4-open-loop")
P47 = evidence("*-phase4-storebound")
GIT_DIR = subprocess.run(["git", "-C", str(WT), "rev-parse", "--absolute-git-dir"], capture_output=True,
                         text=True, check=True).stdout.strip()
NEG = Path(tempfile.mkdtemp(prefix="p4-8-controls-"))
BASE = NEG / "base"


def build_base():
    """The committed java/ and docs/ trees with the report's working-tree files on top. With java/ present every
    source check runs in its repository mode (module copies against java/, document blocks against
    docs/java-port/phase4/); P4-7's evaluate() finds its repository by the .git entry."""
    BASE.mkdir(parents=True)
    archive = subprocess.run(["git", "-C", str(WT), "archive", "--format=tar", "HEAD", "--", "java", "docs"],
                             capture_output=True, check=True).stdout
    subprocess.run(["tar", "-x", "-C", str(BASE)], input=archive, check=True)
    for rel in (REPORT, P48DOC, README, CHECK):
        (BASE / rel).parent.mkdir(parents=True, exist_ok=True)
        if (BASE / rel).exists():
            (BASE / rel).unlink()
        shutil.copy2(WT / rel, BASE / rel)
    for rel in (P42, P44, P45, P47):
        if not (BASE / rel).is_dir():
            raise SystemExit(f"{rel} is not committed at HEAD")
    (BASE / ".git").write_text(f"gitdir: {GIT_DIR}\n", encoding="utf-8")


def write(path, data):
    path = Path(path)
    if path.exists() or path.is_symlink():
        path.unlink()
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data, encoding="utf-8")


def edit(root, rel, fn):
    path = root / rel
    text = path.read_text(encoding="utf-8")
    new = fn(text)
    if new == text:
        raise RuntimeError(f"control did not change {rel}")
    write(path, new)


def once(old, new):
    def fn(text):
        if old not in text:
            raise RuntimeError(f"anchor not found: {old[:60]}")
        return text.replace(old, new, 1)
    return fn


def region(start, stop, fn):
    def inner(text):
        i = text.index(start)
        j = text.index(stop, i)
        return text[:i] + fn(text[i:j]) + text[j:]
    return inner


def after_heading(heading, line):
    """Inserts a paragraph after the first paragraph that follows the heading."""
    def fn(text):
        i = text.index(heading)
        j = text.index("\n\n", text.index("\n\n", i) + 2) + 2
        return text[:j] + line + "\n\n" + text[j:]
    return fn


def json_edit(rel, fn):
    def apply(root):
        path = root / rel
        doc = json.loads(path.read_text(encoding="utf-8"))
        fn(doc)
        write(path, json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return apply


def remove(rel):
    def apply(root):
        target = root / rel
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    return apply


def drop_jsonl_line(rel, needle):
    def apply(root):
        path = root / rel
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if needle not in line]
        if len(kept) == len(lines):
            raise RuntimeError(f"{needle} not in {rel}")
        write(path, "".join(kept))
    return apply


def p44_result_edit(doc):
    doc["comparison"][0]["go"] += 0.001


def p45_result_edit(doc):
    doc["open"]["open-100"]["tables"]["receipt.steady.p50"]["go"]["median"] += 1000


LINK4 = "[`2026-12-05-phase4-closed-loop/`](../../evidence/2026-12-05-phase4-closed-loop/)"
CL_P50 = ("250.46<!--f p4-4 results/comparison[statistic=median_of_per_run,timing=client_submit_to_succeeded_s,"
          "percentile=p50]/go ms_s-->")

CONTROLS = [
    # (name, invariant, pass expected, change, expected text)
    ("baseline (P4-8.md and README without class markers)", "-", True, lambda r: None, "PASS"),
    # I1
    ("number changed", "I1", False, lambda r: edit(r, REPORT, once(CL_P50, CL_P50.replace("250.46", "250.47", 1))),
     "250.47 but"),
    ("number rounded wrongly", "I1", False, lambda r: edit(r, REPORT, once("91.5<!--f p4-2", "91.4<!--f p4-2")),
     "91.4 but p4-2 noise/go/range gives 91.5"),
    ("(positive) more decimals, correctly rounded", "I1", True,
     lambda r: edit(r, REPORT, once("91.5<!--f p4-2", "91.47<!--f p4-2")), "PASS"),
    ("wrong unit conversion", "I1", False,
     lambda r: edit(r, REPORT, once("91.5<!--f p4-2 noise/go/range ms_s", "91.5<!--f p4-2 noise/go/range raw")),
     "91.5 but p4-2 noise/go/range gives 0.1"),
    ("unknown unit", "I1", False,
     lambda r: edit(r, REPORT, once("91.5<!--f p4-2 noise/go/range ms_s", "91.5<!--f p4-2 noise/go/range ms_x")),
     "unknown unit ms_x"),
    ("verdict text changed", "I1", False,
     lambda r: edit(r, REPORT, once("-->within noise<!--/t-->", "-->difference<!--/t-->")), "'difference' but"),
    ("text marker on a commit changed", "I1", False,
     lambda r: edit(r, REPORT, once("-->280a7452a6b06413d8699a935b7e93d2d4b09cc3<!--/t-->",
                                    "-->280a7452a6b06413d8699a935b7e93d2d4b09cc4<!--/t-->")), "but p4-5 prereg/git_sha"),
    ("unmarked number in prose", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "Java was 12.5 ms faster at the tail.")),
     "number 12.5 has no figure marker"),
    ("unmarked number in a table cell", "I1", False,
     lambda r: edit(r, REPORT, once("| 4.00<!--f p4-4", "| 4.00 |  4.00<!--f p4-4")), "number 4.00 has no figure"),
    ("unmarked number in a heading", "I1", False,
     lambda r: edit(r, REPORT, once("### open-100\n", "### open-100 at 20 commands per second\n")),
     "number 20 has no figure marker"),
    ("unmarked number in the lead", "I1", False,
     lambda r: edit(r, REPORT, once("It makes no new measurement.", "It makes no new measurement in 3 windows.")),
     "number 3 has no figure marker"),
    ("unmarked number in backquotes", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "Java was `12.5` ms faster at the tail.")),
     "number 12.5 has no figure marker"),
    ("unmarked number with a suffix written onto it", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "Java was 4x faster at the tail.")),
     "number 4x has no figure marker"),
    ("unmarked number with its unit written onto it", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "A 37ms gap at the tail.")),
     "number 37ms has no figure marker"),
    ("unmarked number joined to its unit by a hyphen", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "A 37-ms gap at the tail.")),
     "number 37-ms has no figure marker"),
    ("unmarked number with its unit in backquotes", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "Java was `12.5 ms` faster at the tail.")),
     "number 12.5 has no figure marker"),
    ("unmarked range", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "A 3-4 ms gap at the tail.")),
     "number 3 has no figure marker"),
    ("unmarked rate written with a slash", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "About 20/s more at the tail.")),
     "number 20 has no figure marker"),
    ("unmarked ratio written with a colon", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "A ratio of 4:1 at the tail.")),
     "number 4 has no figure marker"),
    ("unmarked number with an exponent", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "About 1e3 commands at the tail.")),
     "number 1e3 has no figure marker"),
    ("unmarked number in a backquoted path-like text", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "Counts `1/0/4/0/0` at the tail.")),
     "number 1 has no figure marker"),
    ("(positive) a date with a clock time, a clock time, an HTTP status line and a backquoted path in prose", "I1",
     True,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "At 2026-12-06T08:05Z and at 08:05 the probe got "
                                                               "`200 OK` from "
                                                               "`docs/evidence/2026-12-06-phase4-open-loop/results.json`.")),
     "PASS"),
    ("(positive) a commit, a date and a backquoted option in prose", "I1", True,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "Built from 5661ca7a23e6 on 2026-12-06 with "
                                                               "`-XX:MaxRAMPercentage=50`.")), "PASS"),
    ("boolean text marker printed as Python prints it", "I1", False,
     lambda r: edit(r, REPORT, once("-->yes<!--/t-->", "-->True<!--/t-->")), "'True' but"),
    ("unmarked number in P4-8.md", "I1", False,
     lambda r: edit(r, P48DOC, once("## Residual risks\n\n", "## Residual risks\n\n- About 40 controls.\n")),
     "P4-8.md:"),
    ("unmarked number in the README", "I1", False,
     lambda r: edit(r, README, once("## Package documents\n", "## Package documents\n\nSeventeen packages, 17 docs.\n")),
     "README.md:"),
    ("unknown figure path", "I1", False,
     lambda r: edit(r, REPORT, once("results/comparison[statistic=median_of_per_run,timing=client_submit_to_succeeded_s,"
                                    "percentile=p50]/go ms_s", "results/comparison[statistic=median_of_per_run,"
                                    "timing=client_submit_to_succeeded_s,percentile=p50]/gox ms_s")),
     "no figure p4-4"),
    ("selector matching no row", "I1", False,
     lambda r: edit(r, REPORT, once("percentile=p50]/go ms_s", "percentile=p51]/go ms_s")), "no figure p4-4"),
    ("unknown source", "I1", False,
     lambda r: edit(r, REPORT, once("91.5<!--f p4-2 noise", "91.5<!--f p4-9 noise")), "unknown source p4-9"),
    ("malformed marker", "I1", False,
     lambda r: edit(r, REPORT, after_heading("## Closed loop", "Broken 3<!--f p4-4 results/figures-->.")),
     "malformed figure marker"),
    ("section does not link its source", "I1", False,
     lambda r: edit(r, REPORT, once("Source: [`2026-12-05-phase4-closed-loop/results.json`]"
                                    "(../../evidence/2026-12-05-phase4-closed-loop/results.json)", "Source: P4-4")),
     "uses p4-4 figures but does not link 2026-12-05-phase4-closed-loop"),
    # I2
    ("section without a class", "I2", False,
     lambda r: edit(r, REPORT, once("## Closed loop (Go against Java)\n<!-- class: GJ -->\n",
                                    "## Closed loop (Go against Java)\n")), "section has no class marker"),
    ("unknown class", "I2", False,
     lambda r: edit(r, REPORT, once("## Closed loop (Go against Java)\n<!-- class: GJ -->\n",
                                    "## Closed loop (Go against Java)\n<!-- class: GO -->\n")),
     "section has no class marker"),
    ("class marker not under its heading", "I2", False,
     lambda r: edit(r, REPORT, once("## Closed loop (Go against Java)\n<!-- class: GJ -->\n",
                                    "## Closed loop (Go against Java)\nText.\n<!-- class: GJ -->\n")),
     "class marker not directly under its heading"),
    ("Go/Java figure in the Java-only section", "I2", False,
     lambda r: edit(r, REPORT, after_heading("## StoreBound", f"Go {CL_P50} ms ({LINK4}).")),
     "GJ figure p4-4"),
    ("calibration block in the Java-only section", "I2", False,
     lambda r: edit(r, REPORT, lambda t: (lambda blk: t.replace(blk, "").replace(
         "\n## Limits", "\n" + blk + "\n\n## Limits", 1))(
         t[t.index("<!-- calibration-steps:begin -->"):t.index("<!-- calibration-steps:end -->") +
           len("<!-- calibration-steps:end -->")])),
     "the calibration block stands in a Java-only section"),
    # I3
    ("failed attempt row removed", "I3", False,
     lambda r: edit(r, REPORT, lambda t: "".join(l for l in t.splitlines(True)
                                                 if not l.startswith("| p4-5 | idle-1000 | 1 | 2 |"))),
     "p4-5 idle-1000 pair 1 try 2 (failed) is not accounted for"),
    ("phantom attempt row", "I3", False,
     lambda r: edit(r, REPORT, once("<!-- attempts:end -->",
                                    "| p4-5 | open-100 | 2 | 2 | p4-5-o100-t2-p2-a, p4-5-o100-t2-p2-b | void | quiet hit |\n"
                                    "<!-- attempts:end -->")), "is not in the evidence"),
    ("attempt try number changed", "I3", False,
     lambda r: edit(r, REPORT, once("| p4-5 | idle-1000 | 3 | 1 |", "| p4-5 | idle-1000 | 3 | 4 |")),
     "pair 3 try 1 (failed) is not accounted for"),
    ("attempt status changed", "I3", False,
     lambda r: edit(r, REPORT, once("| p4-5-sc-p0-a, p4-5-sc-p0-b | failed |", "| p4-5-sc-p0-a, p4-5-sc-p0-b | void |")),
     "p4-5 scrape pair 0 try 1 (failed) is not accounted for"),
    ("attempt cause changed", "I3", False,
     lambda r: edit(r, REPORT, once("dispatcher die, dispatcher start; pair escalated (AM5 item 3) |",
                                    "dispatcher die; pair escalated (AM5 item 3) |")), "is not accounted for"),
    ("duplicate attempt row", "I3", False,
     lambda r: edit(r, REPORT, lambda t: t.replace(
         [l for l in t.splitlines(True) if l.startswith("| p4-5 | scrape | 2 | 1 |")][0],
         [l for l in t.splitlines(True) if l.startswith("| p4-5 | scrape | 2 | 1 |")][0] * 2, 1)), "duplicate row"),
    ("attempt count changed", "I3", False,
     lambda r: edit(r, REPORT, once("| p4-5 | scrape | 1 | 0 | 4 | 0 | 0 |", "| p4-5 | scrape | 2 | 0 | 3 | 0 | 0 |")),
     "p4-5 scrape counts 1/0/4/0/0 is not accounted for"),
    ("P4-4 group missing from the counts", "I3", False,
     lambda r: edit(r, REPORT, lambda t: "".join(l for l in t.splitlines(True) if not l.startswith("| p4-4 | p4-4-gj |"))),
     "p4-4 p4-4-gj counts"),
    ("attempt-counts block missing", "I3", False,
     lambda r: edit(r, REPORT, lambda t: t[:t.index("<!-- attempt-counts:begin -->")] +
                    t[t.index("<!-- attempt-counts:end -->") + len("<!-- attempt-counts:end -->"):]),
     "no attempt counts block"),
    ("attempts block outside the limits section", "I3", False,
     lambda r: edit(r, REPORT, lambda t: (lambda blk: t.replace(blk, "").replace(
         "\n## Closed loop", "\n" + blk + "\n\n## Closed loop", 1))(
         t[t.index("<!-- attempts:begin -->"):t.index("<!-- attempts:end -->") + len("<!-- attempts:end -->")])),
     "the attempts block is not inside the limits section"),
    ("not-held calibration row removed", "I3", False,
     lambda r: edit(r, REPORT, lambda t: "".join(l for l in t.splitlines(True)
                                                 if not l.startswith("| p4-5 | open-5000 | 1 | go |"))),
     "p4-5 open-5000 step 1 go (not held) is not accounted for"),
    ("calibration-steps block missing", "I3", False,
     lambda r: edit(r, REPORT, lambda t: t[:t.index("<!-- calibration-steps:begin -->")] +
                    t[t.index("<!-- calibration-steps:end -->") + len("<!-- calibration-steps:end -->"):]),
     "no calibration steps block"),
    # sources
    ("P4-5 evidence: a not-held calibration step dropped from cal-steps.jsonl", "I3", False,
     drop_jsonl_line(P45 + "/window/cal-steps.jsonl", "p4-5-cal-o5000-s1-go"), "p4-5 (2026-12-06-phase4-open-loop):"),
    ("P4-5 evidence: a failed try's run directories removed", "I3", False,
     lambda r: (remove(P45 + "/runs/p4-5-i1000-t2-p1-a")(r), remove(P45 + "/runs/p4-5-i1000-t2-p1-b")(r)),
     "p4-5 (2026-12-06-phase4-open-loop):"),
    ("P4-5 evidence: a published result edited", "I1", False, json_edit(P45 + "/results.json", p45_result_edit),
     "results.json: differs from the numbers recomputed"),
    ("P4-5 check.py without evaluate()", "I1", False,
     lambda r: edit(r, P45 + "/check.py", once("def evaluate(", "def evaluate_old(")),
     "check.py has no evaluate() (P4-5 AM3 item 1)"),
    ("P4-4 evidence: a published result edited", "I1", False, json_edit(P44 + "/results.json", p44_result_edit),
     "p4-4 (2026-12-05-phase4-closed-loop):"),
    ("P4-2 evidence: the noise section of its README edited", "I1", False,
     lambda r: edit(r, P42 + "/README.md", lambda t: t.replace("## A/A noise\n", "## A/A noise (edited)\n", 1)),
     "p4-2 (2026-12-05-phase4-closed-loop-instrument):"),
    ("P4-4 evidence directory missing", "I1", False, remove(P44), "p4-4: no evidence directory"),
    ("P4-5 evidence directory missing", "I1", False, remove(P45), "p4-5: no evidence directory"),
    ("report.md missing", "I1", False, remove(REPORT), "report.md: missing"),
    ("P4-8.md missing", "I1", False, remove(P48DOC), "P4-8.md: missing"),
    # AM1 item 5
    ("service-code rule narrowed (java/perf/ not allowed): the P4-4/P4-5 diff then fails", "AM1-5", False,
     lambda r: edit(r, CHECK, once('SERVICE_PATHS = ("java/perf/", ', 'SERVICE_PATHS = (')),
     "differ outside the instruments"),
    ("CloseWatch figures without 'before P4-10'", "AM1-5", False,
     lambda r: edit(r, REPORT, region("### CloseWatch under a scrape load", "### The health-check scan",
                                      lambda s: s.replace("before P4-10", "earlier"))),
     "quotes the CloseWatch cost but does not say"),
    # files of the report directory
    ("symbolic link in the report directory", "files", False,
     lambda r: os.symlink("check.py", r / RDIR / "link.py"), "symbolic link"),
    ("executable bit on check.py", "files", False,
     lambda r: (write(r / CHECK, (r / CHECK).read_bytes()), os.chmod(r / CHECK, 0o755)), "executable bit"),
    ("gzip file in the report directory", "files", False,
     lambda r: write(r / RDIR / "extra.json", b"\x1f\x8b\x08\x00" + b"\x00" * 16), "gzip content"),
    ("absolute home path in the report directory", "files", False,
     lambda r: write(r / RDIR / "notes.md", "see " + "/".join(("", "home", "someone", "x")) + "\n"), "an absolute home path"),
]


# ------------------------------------------------------------------ P4-7
P47_BEFORE = json.loads((WT / P47 / "images/provenance.json").read_text(encoding="utf-8"))["before_commit"]


def jo_section(text):
    return text[text.index("## StoreBound"):text.index("\n## Limits")]


def first_jo_mark(text):
    return re.search(r"[−+-]?\d[\d,]*(?:\.\d+)?<!--f p4-7 \S+? \S+?-->", jo_section(text)).group(0)


def p47_result_edit(doc):
    doc["counted"]["c1"]["med_A"] += 1


def count_row_bump(t):
    line = next(l for l in t.splitlines(True) if l.startswith("| p4-7 | counted c1 |"))
    cells = line.split(" | ")
    cells[2] = str(int(cells[2]) + 1)
    return t.replace(line, " | ".join(cells), 1)


CONTROLS += [
    ("Java-only figure in a Go/Java section", "I2", False,
     lambda r: edit(r, REPORT, lambda t: after_heading("## Closed loop", f"StoreBound {first_jo_mark(t)} "
                                                       f"requests/s.")(t)), "JO figure p4-7"),
    ("one table holding Go/Java and Java-only figures (neutral section)", "I2", False,
     lambda r: edit(r, REPORT, lambda t: after_heading("## Limits", f"| Go p50 | StoreBound |\n|---|---|\n"
                                                       f"| {CL_P50} | {first_jo_mark(t)} |")(t)),
     "a table mixes Go/Java and Java-only figures"),
    ("Java-only section does not name the before commit", "AM1-5", False,
     lambda r: edit(r, REPORT, once(f"`{P47_BEFORE[:12]}`", "`the base`")),
     "does not name P4-7's before commit"),
    ("P4-7 evidence: a published result edited", "I1", False, json_edit(P47 + "/results.json", p47_result_edit),
     "results.json differs from the recomputed results"),
    ("P4-7 evidence directory missing", "I1", False, remove(P47), "p4-7: no evidence directory"),
    ("P4-7 attempt count changed", "I3", False, lambda r: edit(r, REPORT, count_row_bump),
     "p4-7 counted c1 counts"),
]


def run_control(index):
    name, inv, want_pass, change, expect = CONTROLS[index]
    root = NEG / f"c{index:02d}"
    subprocess.run(["cp", "-al", str(BASE), str(root)], check=True)
    try:
        change(root)
        env = dict(os.environ)
        env["GIT_DIR"] = GIT_DIR
        proc = subprocess.run([sys.executable, "-B", str(root / CHECK)], capture_output=True, text=True, env=env,
                              timeout=900)
        out = proc.stdout + proc.stderr
        ok = (proc.returncode == 0 and "PASS" in out) if want_pass else (proc.returncode == 1 and expect in out)
        fails = [line.replace(str(root), "<copy>") for line in out.splitlines() if line.startswith("FAIL")]
        return {"control": name, "invariant": inv, "expect": "pass" if want_pass else f"fail: {expect}",
                "rc": proc.returncode, "ok": ok, "fails": fails[:6]}
    except Exception as exc:     # a control that could not be applied is a failed control
        return {"control": name, "invariant": inv, "expect": expect, "rc": None, "ok": False,
                "fails": [f"control error: {type(exc).__name__}: {exc}".replace(str(root), "<copy>")]}
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main():
    try:
        build_base()
        with ThreadPoolExecutor(max_workers=JOBS) as pool:
            results = list(pool.map(run_control, range(len(CONTROLS))))
    finally:
        shutil.rmtree(NEG, ignore_errors=True)
    OUT.write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
    bad = [r for r in results if not r["ok"]]
    for r in results:
        print(("ok  " if r["ok"] else "BAD ") + f"[{r['invariant']}] {r['control']} (rc={r['rc']})")
        if not r["ok"]:
            for line in r["fails"]:
                print("      " + line[:240])
    print(f"{len(results) - len(bad)} of {len(results)} controls as required")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
