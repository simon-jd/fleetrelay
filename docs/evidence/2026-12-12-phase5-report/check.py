#!/usr/bin/env python3
"""Check of the phase-5 report (P5-13). Run from anywhere: python3 -B docs/evidence/<date>-phase5-report/check.py

1. Every decimal number and every marked whole number in report.md, README.md and P5-13.md matches the results of the
   package it names (marks.py).
2. Every section of report.md says what it holds: JO (results of the Java services only), N (neutral) or CTX (phase 4).
   Phase-4 links stand only in a CTX section, a CTX section has no table, and no table row names Go as a side.
3. attempts.csv lists every attempt of P5-6 to P5-11, and the table in report.md counts them. Both are rendered here
   and compared.

check.py --write renders 3 again.
"""
import collections
import csv
import io
import pathlib
import re
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import marks  # noqa: E402

PACKAGES = ("p5-6", "p5-7", "p5-8", "p5-9", "p5-10", "p5-11")
DOCS = "docs/java-port/phase5"
NAMES = ("report.md", "README.md", "P5-13.md")
BEGIN, END = "<!-- attempts:begin -->", "<!-- attempts:end -->"
CLASS = re.compile(r"<!-- class: (JO|N|CTX) -->")
PHASE4 = re.compile(r"phase4/report\.md|-phase4-")
GO = re.compile(r"(?<![\w-])Go(?![\w-])")


def sections(text):
    """[(heading, class or None, body)] of the ## sections."""
    out = []
    for part in re.split(r"^## ", text, flags=re.M)[1:]:
        heading, _, body = part.partition("\n")
        first = body.partition("\n")[0]
        found = CLASS.fullmatch(first.strip())
        out.append((heading, found.group(1) if found else None, body))
    return out


def class_problems(text):
    problems = []
    lead = text.split("\n## ", 1)[0]
    if PHASE4.search(lead):
        problems.append("report.md: a phase-4 link before the first section")
    for heading, kind, body in sections(text):
        rows = [x for x in body.splitlines() if x.startswith("|")]
        if kind is None:
            problems.append(f"report.md: section '{heading}' has no class")
        if kind == "CTX" and rows:
            problems.append(f"report.md: the context section '{heading}' has a table")
        if kind != "CTX" and PHASE4.search(body):
            problems.append(f"report.md: '{heading}' links phase-4 results outside the context section")
        if kind != "CTX" and any(GO.search(re.sub(r"<!--.*?-->", "", x)) for x in rows):
            problems.append(f"report.md: a table row in '{heading}' names Go")
    return problems


def attempts_csv(data):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["package", "label", "kind", "status", "cause"])
    for name in PACKAGES:
        for row in sorted(data[name]["attempts"], key=lambda r: (r["kind"], r["label"], str(r["status"]))):
            writer.writerow([name.upper(), row["label"], row["kind"], row["status"], " ".join(row["cause"].split())])
    return out.getvalue()


def attempts_table(data):
    rows = []
    for name in PACKAGES:
        counts = collections.Counter((r["kind"], str(r["status"])) for r in data[name]["attempts"])
        rows += [f"| {name.upper()} | {kind} | {status} | {n} |" for (kind, status), n in sorted(counts.items())]
        rows.append(f"| {name.upper()} | all | | {sum(counts.values())} |")
    return "\n".join(["| package | kind | status | attempts |", "|---|---|---|---|"] + rows)


def with_table(text, data):
    head, rest = text.split(BEGIN, 1)
    return f"{head}{BEGIN}\n{attempts_table(data)}\n{END}{rest.split(END, 1)[1]}"


def check(directory, docs, data, write=False):
    missing = [name for name in marks.SOURCES if name not in data]
    if missing:
        return [f"no evidence directory of {', '.join(missing)}"]
    report, listing = docs / "report.md", directory / "attempts.csv"
    if write:
        report.write_text(with_table(report.read_text(encoding="utf-8"), data), encoding="utf-8")
        listing.write_text(attempts_csv(data), encoding="utf-8")
    problems = marks.file_problems(directory)
    for name in NAMES:
        problems += marks.check_text(name, (docs / name).read_text(encoding="utf-8"), data)
    text = report.read_text(encoding="utf-8")
    problems += class_problems(text)
    if with_table(text, data) != text:
        problems.append("report.md: the attempts table is not the one check.py renders")
    if not listing.is_file() or listing.read_text(encoding="utf-8") != attempts_csv(data):
        problems.append("attempts.csv is not the one check.py renders")
    for name in PACKAGES:
        bad = [r["label"] for r in data[name]["attempts"] if not r["label"] or not r["status"]]
        if bad or not data[name]["attempts"]:
            problems.append(f"{name}: an attempt without a label or status, or no attempts: {bad[:3]}")
    return problems


def main():
    root = next(p for p in HERE.parents if (p / DOCS).is_dir())
    problems = check(HERE, root / DOCS, marks.load(root), write="--write" in sys.argv[1:])
    print("\n".join(problems) if problems else "PASS")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
