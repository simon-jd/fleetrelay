#!/usr/bin/env python3
"""Check the README's two Java sections.

Run from anywhere with `python3 -B docs/java-port/phase8/readme-check.py --base <commit>`.

The two sections are bounded by rendered top-level headings. Check their tracked links, the
inventory row and source fingerprint of each deviation, the module list, and the measurement
matrix: a phase-4 cell quotes the phase-4 report under the report's figure markers, a later cell
links to its phase's documents, and --final accepts no pending cell and no open place. Compare
the original bytes outside those sections to the base README.

--print-table writes a draft with TODO summaries for new or changed inventory text and exits
1 until each TODO is replaced. It preserves summaries whose source fingerprints still match.
"""

import argparse
import hashlib
from html.parser import HTMLParser
import re
import subprocess
import sys
import unicodedata
import urllib.parse
from pathlib import Path

from markdown_it import MarkdownIt

# Block parsing supplies source lines even for Setext headings and GFM pipe tables.
BLOCKS = MarkdownIt("commonmark").enable("table").disable("inline")
MARKDOWN = MarkdownIt("commonmark", {"linkify": True}).enable(["table", "linkify"])

SECTIONS = ("## Java implementation and harness", "## Java service image")
INVENTORY = "docs/java-port/contract-inventory.md"
RESULTS_NOTE = (
    "Each filled cell links to the document its figures come from. The first eleven rows compare Go with Java (phase 4). "
    "The other rows compare variants of the Java services with each other (phases 5 to 7). "
    "The Go results earlier in this README come from other runs and are not repeated here."
)
RESULTS_BY_PHASE = {
    4: (
        "Closed-loop submission-to-acknowledgement p95 (4 devices x 25 commands, AB/BA pairs), Go and Java",
        "Closed-loop submission-to-acknowledgement p99, Go and Java",
        "Open-loop p99 at 100 device sessions, Go and Java",
        "Open-loop p99.9 at 100 device sessions, Go and Java",
        "Open-loop p99 at 1,000 device sessions, Go and Java",
        "Open-loop p99.9 at 1,000 device sessions, Go and Java",
        "Open-loop p99 at 5,000 device sessions, Go and Java",
        "Open-loop p99.9 at 5,000 device sessions, Go and Java",
        "Memory per device session, Go and Java",
        "CPU seconds per 1,000 commands, Go and Java",
        "Start to `/readyz`, Go and Java",
    ),
    5: (
        "Garbage collector: G1 against generational ZGC (p99/p99.9, pauses)",
        "Threads: virtual against platform threads (memory per session, sessions before the p99 limit)",
        "Virtual-thread pinning: Java 21 against Java 25",
        "Container memory at 1,000 device sessions: smallest limits, and a heap that fits 256 MiB",
        "Startup: plain JVM, CDS and AOT cache (start to `/readyz`, first command)",
        "JMH micro-benchmarks: Struct/JSON conversion, command fingerprint, outbound queue under contention",
    ),
    6: (
        "Per-hop latency breakdown, accept to acknowledgement commit",
        "Candidate A: PostgreSQL LISTEN/NOTIFY wakes the dispatcher",
        "Candidate B: gateway callbacks over pooled HTTP/1.1 keep-alive connections",
        "Candidate C: XAUTOCLAIM on its own schedule, off the stream read path",
    ),
    7: (
        "Terminal-command cache in control-api (hit rate, database queries per second, read p99)",
        "Gateway status polling with 1,000 observers, before and after the cache",
    ),
}
STATUS_CLASSES = ("accepted", "documented", "option", "closed", "open")
# Reports whose figure markers a filled Results cell must quote, by phase: the report and the figure sources its cells
# may cite. Phase 4: the Go-against-Java sources of the report's check (docs/evidence/2026-12-07-phase4-report/check.py,
# `SOURCES` of class GJ); its Java-only StoreBound source (p4-7) never fills a Go-and-Java row. A filled cell of a
# phase that is not listed needs only a link to its phase's documents.
REPORTS = {
    4: ("docs/java-port/phase4/report.md", ("p4-2", "p4-4", "p4-5")),
}
# The figure-marker grammar of the report checks, copied from docs/evidence/2026-12-07-phase4-report/check.py
# (test_readme_check.py keeps the copies equal): a number followed by the marker naming its source figure, and a
# verdict text between a text marker and its end.
F_MARK = re.compile(r"(?P<num>[−+-]?\d[\d,]*(?:\.\d+)?)<!--f (?P<src>\S+) (?P<path>\S+?) (?P<unit>\S+?)-->")
T_MARK = re.compile(r"<!--t (?P<src>\S+) (?P<path>\S+?)-->(?P<text>.*?)<!--/t-->")
ANY_MARK = re.compile(r"<!--[ft] ")
LINK_TARGET = re.compile(r"\]\(([^)\s]*)\)")
# A marked place for a figure whose measurement has not finished, for example `__P5-9 CDS saving__`.
OPEN_PLACE = re.compile(r"__[^_|]+__")


class UsageError(Exception):
    pass


def git(repo, *args, binary=False):
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if proc.returncode != 0:
        raise UsageError(f"git {' '.join(args)}: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout if binary else proc.stdout.decode("utf-8")


# ---------------------------------------------------------------- Markdown structure


def headings(lines):
    """Source line, level and inline source for each top-level Markdown heading."""
    tokens = BLOCKS.parse("\n".join(lines))
    return [(t.map[0], int(t.tag[1:]), tokens[i + 1].content)
            for i, t in enumerate(tokens) if t.type == "heading_open" and t.level == 0]


def slug(text):
    """GitHub's heading anchor."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.lower()
    text = "".join(c for c in text if c in "-_ " or unicodedata.category(c)[0] in "LNM")
    return text.replace(" ", "-")


def anchors(text):
    seen, out = {}, set()
    for _, _, h in headings(text.split("\n")):
        s = slug(h)
        n = seen.get(s, 0)
        seen[s] = n + 1
        out.add(s if n == 0 else f"{s}-{n}")
    return out


class SectionHTMLParser(HTMLParser):
    """Reject raw HTML section headings so Markdown source spans remain authoritative."""

    def handle_starttag(self, tag, attrs):
        if tag in ("h1", "h2"):
            raise CheckFailure(f"outside: raw HTML <{tag}> heading in a Java section; use Markdown")


def check_section_html(text):
    for token in MARKDOWN.parse(text):
        for child in token.children or [token]:
            if child.type in ("html_inline", "html_block"):
                parser = SectionHTMLParser()
                parser.feed(child.content)
                parser.close()


def split_sections(data, where):
    """Split README bytes into [before, S1, between, S2, after] at the two Java level-2 headings.

    A section runs from its heading line to the next level-1 or level-2 heading (or the end)."""
    text = data.decode("utf-8")
    lines = text.split("\n")
    offsets, pos = [], 0
    for line in lines:
        offsets.append(pos)
        pos += len(line.encode("utf-8")) + 1
    hs = headings(lines)
    spans = []
    for title in SECTIONS:
        found = [k for k, (_, lvl, h) in enumerate(hs) if lvl == 2 and h == title[3:]]
        if len(found) != 1:
            raise CheckFailure(f"outside: {where} has {len(found)} '{title}' headings (want 1)")
        k = found[0]
        start = offsets[hs[k][0]]
        end = len(data)
        for idx, lvl, _ in hs[k + 1:]:
            if lvl <= 2:
                end = offsets[idx]
                break
        spans.append((start, end))
    (a0, a1), (b0, b1) = spans
    if not a1 <= b0:
        raise CheckFailure(f"outside: in {where} '{SECTIONS[0]}' must come before '{SECTIONS[1]}'")
    for start, end in spans:
        check_section_html(data[start:end].decode("utf-8"))
    return [data[:a0], data[a0:a1], data[a1:b0], data[b0:b1], data[b1:]]


class CheckFailure(Exception):
    pass


def subsection(section_text, title):
    """Lines of the level-3 subsection `### title` inside a section (heading excluded)."""
    lines = section_text.split("\n")
    hs = headings(lines)
    found = [k for k, (_, lvl, h) in enumerate(hs) if lvl == 3 and h == title]
    if len(found) != 1:
        return None, len(found)
    k = found[0]
    start = hs[k][0] + 1
    end = len(lines)
    for idx, lvl, _ in hs[k + 1:]:
        if lvl <= 3:
            end = idx
            break
    return lines[start:end], 1


def split_row(line):
    """Cells of a pipe-table row, split as GitHub does: on every pipe not escaped with a backslash."""
    s = line.strip()
    if s.startswith("|"):
        s = s[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        s = s[:-1]
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", s)]


def tables(lines):
    """[(header_cells, [row_cells...], first_line_index)] for pipe tables in lines (fences skipped)."""
    result = []
    for t in BLOCKS.parse("\n".join(lines)):
        if t.type == "table_open":
            start, end = t.map
            result.append((split_row(lines[start]), [split_row(row) for row in lines[start + 2:end]], start))
    return result


# ---------------------------------------------------------------- inventory section 16


def inventory_rows(repo):
    source = repo / INVENTORY
    if not source.is_file():
        raise UsageError(f"{INVENTORY} is missing or not a file in the working tree")
    text = source.read_text(encoding="utf-8")
    lines = text.split("\n")
    hs = headings(lines)
    found = [k for k, (_, lvl, h) in enumerate(hs) if lvl == 2 and re.match(r"16\.\s", h)]
    if len(found) != 1:
        raise UsageError(f"{INVENTORY}: {len(found)} '## 16.' headings (want 1)")
    k = found[0]
    title = hs[k][2]
    start, end = hs[k][0] + 1, len(lines)
    for idx, lvl, _ in hs[k + 1:]:
        if lvl <= 2:
            end = idx
            break
    rows, ids = [], set()
    for header, body, at in tables(lines[start:end]):
        cols = [c.lower() for c in header]
        if "id" not in cols:
            continue
        for need in ("package", "go", "java", "status"):
            if need not in cols:
                raise UsageError(f"{INVENTORY} section 16: table without a '{need}' column")
        for line, cells in enumerate(body, start + at + 3):
            if len(cells) != len(cols):
                raise UsageError(f"{INVENTORY} section 16: row with {len(cells)} cells, header has {len(cols)}: "
                                 f"{cells[:1]}")
            row = dict(zip(cols, cells))
            if row["id"] in ids:
                raise UsageError(f"{INVENTORY} section 16: id {row['id']!r} appears twice")
            row["target"] = f"{INVENTORY}?plain=1#L{line}"
            ids.add(row["id"])
            rows.append(row)
    if not rows:
        raise UsageError(f"{INVENTORY} section 16: no table with an 'id' column")
    return title, rows


def status_class(status):
    s = status.strip().lower()
    # A row recorded as "documented (open, ...)" is still to be fixed: the word "open" first in the
    # parenthesis that follows the status word wins over the status word.
    if re.match(r"\w+ \(open\b", s):
        return "open"
    for c in ("closed", "accepted", "documented", "option"):
        if s.startswith(c):
            return c
    if s.startswith("open") or re.search(r"\bopen\b", s):
        return "open"
    raise UsageError(f"{INVENTORY} section 16: status {status!r} fits none of {', '.join(STATUS_CLASSES)}; "
                     f"extend status_class()")


def id_link(cell):
    """(id, target) from an id cell written as [`id`](target)."""
    m = re.fullmatch(r"\[`([^`]+)`\]\(([^)\s]+)\)", cell)
    return (m.group(1), m.group(2)) if m else (None, None)


def differences_table(section_text):
    sub, n = subsection(section_text, "Behaviour differences")
    if sub is None:
        return None, f"differences: {n} '### Behaviour differences' subsections in the Java sections (want 1)"
    ts = tables(sub)
    if len(ts) != 1:
        return None, f"differences: {len(ts)} tables under '### Behaviour differences' (want 1)"
    return ts[0], None


# ---------------------------------------------------------------- links


class HtmlLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.targets = []

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value is not None and (tag, key) in {("a", "href"), ("img", "src")}:
                self.targets.append(value)


def links_in(text):
    """Use the full document so references can be defined outside the Java sections."""
    env = {}
    tokens = MARKDOWN.parse(text, env)
    for definition in env.get("references", {}).values():
        yield definition["map"][0], definition["href"]
    for token in tokens:
        if token.type not in ("inline", "html_block"):
            continue
        line = token.map[0]
        children = list(token.children or []) if token.type == "inline" else [token]
        while children:
            child = children.pop()
            if child.type == "link_open":
                yield line, child.attrGet("href")
            elif child.type == "image":
                yield line, child.attrGet("src")
            elif child.type in ("html_inline", "html_block"):
                parser = HtmlLinks()
                parser.feed(child.content)
                for target in parser.targets:
                    yield line, target
            children.extend(child.children or [])


def check_link(repo, tracked, target, anchor_cache):
    if not target:
        return "empty link target"
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) or target.startswith("//") or target.startswith("www."):
        return "not a repository file (external URL)"
    path, _, frag = target.partition("#")
    path, query_mark, query = path.partition("?")
    path = urllib.parse.unquote(path)
    if path.startswith("/"):
        return "absolute path"
    if path == "":
        path = "README.md"
    parts = []
    for p in path.split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            if not parts:
                return "leaves the repository"
            parts.pop()
        else:
            parts.append(p)
    norm = "/".join(parts)
    if norm not in tracked:
        if any(t.startswith(norm + "/") for t in tracked):
            return f"{norm} is a directory, not a tracked file"
        return f"{norm} is not a tracked file"
    if not (repo / norm).is_file():
        return f"{norm} is tracked but missing or not a file in the working tree"
    if query_mark:
        if norm != INVENTORY or query != "plain=1" or not re.fullmatch(r"L[1-9]\d*", frag):
            return "invalid Markdown source-line link"
        if ("lines", norm) not in anchor_cache:
            anchor_cache["lines", norm] = len((repo / norm).read_bytes().splitlines())
        if int(frag[1:]) > anchor_cache["lines", norm]:
            return "source line beyond end of file"
        return None
    if frag:
        if not norm.endswith(".md"):
            return f"fragment #{frag} on a non-Markdown file"
        if norm not in anchor_cache:
            anchor_cache[norm] = anchors((repo / norm).read_text(encoding="utf-8"))
        if urllib.parse.unquote(frag) not in anchor_cache[norm]:
            return f"{norm} has no heading for #{frag}"
    return None


# ---------------------------------------------------------------- the checks


def check_outside(base_readme, readme):
    try:
        base = split_sections(base_readme, "the base README")
        cur = split_sections(readme, "README.md")
    except CheckFailure as e:
        return [str(e)], None
    errors = []
    for k, name in ((0, "before the Java sections"), (2, "between the two Java sections"),
                    (4, "after the Java sections")):
        if base[k] != cur[k]:
            a, b = base[k], cur[k]
            i = next((j for j in range(min(len(a), len(b))) if a[j] != b[j]), min(len(a), len(b)))
            line = sum(seg.count(b"\n") for seg in cur[:k]) + b[:i].count(b"\n") + 1
            errors.append(f"outside: README.md differs from the base {name} "
                          f"(first difference at README.md line {line}; base {len(a)} bytes, now {len(b)})")
    first_lines = [sum(seg.count(b"\n") for seg in cur[:k]) + 1 for k in (1, 3)]
    java = [(cur[1].decode("utf-8"), first_lines[0]), (cur[3].decode("utf-8"), first_lines[1])]
    return errors, java


def source_marker(row):
    source = "\0".join(row[key] for key in ("id", "go", "java", "status"))
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return f" <!-- source-sha256:{digest} -->"


def summary_current(cell, row):
    marker = source_marker(row)
    if not cell.endswith(marker):
        return False
    summary = cell[:-len(marker)].strip()
    return bool(summary) and not summary.upper().startswith("TODO")


def check_differences(repo, java):
    errors = []
    try:
        _, rows = inventory_rows(repo)
    except UsageError as e:
        return [f"differences: {e}"]
    table, err = differences_table(java)
    if err:
        return [err]
    header, body, _ = table
    cols = [c.lower() for c in header]
    expected_cols = ["id", "package", "what a client could notice", "status"]
    if cols != expected_cols:
        return [f"differences: header is {header}, want {expected_cols}"]
    inv = {r["id"]: r for r in rows}
    seen = {}
    for cells in body:
        if len(cells) != len(cols):
            errors.append(f"differences: row {cells[:1]} has {len(cells)} cells, want {len(cols)}")
            continue
        rid, target = id_link(cells[0])
        if rid is None:
            errors.append(f"differences: id cell {cells[0]!r} is not a linked inventory id")
            continue
        seen[rid] = seen.get(rid, 0) + 1
        if rid not in inv:
            errors.append(f"differences: {rid}: no such id in {INVENTORY} section 16")
            continue
        if target != inv[rid]["target"]:
            errors.append(f"differences: {rid}: links to {target}, want {inv[rid]['target']}")
        if cells[1] != inv[rid]["package"]:
            errors.append(f"differences: {rid}: package {cells[1]!r}, inventory says {inv[rid]['package']!r}")
        try:
            want_status = status_class(inv[rid]["status"])
        except UsageError as e:
            errors.append(f"differences: {e}")
            continue
        if cells[3] != want_status:
            errors.append(f"differences: {rid}: status {cells[3]!r}, inventory status "
                          f"{inv[rid]['status']!r} is {want_status!r}")
        if not summary_current(cells[2], inv[rid]):
            errors.append(f"differences: {rid}: missing, TODO or stale summary")
    for rid, n in seen.items():
        if n > 1:
            errors.append(f"differences: {rid}: {n} rows (want 1)")
    for r in rows:
        if r["id"] not in seen:
            errors.append(f"differences: {r['id']}: in {INVENTORY} section 16 but not in the README table")
    return errors


def check_links(repo, readme, sections):
    tracked = set(git(repo, "ls-files", "-z").split("\0")) - {""}
    spans = [(start - 1, start - 1 + len(text.splitlines())) for text, start in sections]
    errors, cache, count = [], {}, 0
    for line, target in links_in(readme.decode("utf-8")):
        if any(start <= line < end for start, end in spans):
            count += 1
            why = check_link(repo, tracked, target, cache)
            if why:
                errors.append(f"links: README.md line {line + 1}: {target}: {why}")
    return errors, count


def report_marks(repo, report, cache):
    """{("f", source, path, unit) or ("t", source, path): the strings the report prints there}, or None."""
    if report not in cache:
        source = repo / report
        marks = None
        if source.is_file():
            marks = {}
            for line in source.read_text(encoding="utf-8").split("\n"):
                for m in F_MARK.finditer(line):
                    marks.setdefault(("f", m["src"], m["path"], m["unit"]), set()).add(m["num"])
                for m in T_MARK.finditer(line):
                    marks.setdefault(("t", m["src"], m["path"]), set()).add(m["text"])
        cache[report] = marks
    return cache[report]


def check_filled(repo, label, phase, cell, cache):
    """Failures of a filled Results cell. A cell of a phase in REPORTS quotes that report: every number in it is
    followed by the report's figure marker and is a string the report prints under that marker (the report's own
    check recomputes the report's numbers from the raw files; this check does not), every verdict is a text marker
    with the report's text, every marker names a source the phase may cite, and the cell links to the report or to
    evidence. A cell of another phase links to that phase's documents or to evidence."""
    where = f"results: {label!r}"
    targets = [t.partition("#")[0].partition("?")[0] for t in LINK_TARGET.findall(cell)]
    if phase not in REPORTS:
        own = f"docs/java-port/phase{phase}/"
        if any(t.startswith((own, "docs/evidence/")) for t in targets):
            return []
        return [f"{where}: a filled cell links to a file under {own} or docs/evidence/"]
    report, sources = REPORTS[phase]
    marks = report_marks(repo, report, cache)
    if marks is None:
        return [f"{where}: {report} is missing or not a file in the working tree"]
    errors = []
    found = [("f", m) for m in F_MARK.finditer(cell)] + [("t", m) for m in T_MARK.finditer(cell)]
    if len(ANY_MARK.findall(cell)) != len(found):
        errors.append(f"{where}: a figure marker does not parse "
                      f"(want <number><!--f source path unit--> or <!--t source path-->text<!--/t-->)")
    if not any(kind == "f" for kind, _ in found):
        errors.append(f"{where}: a filled cell quotes at least one marked number from {report}")
    for kind, m in found:
        if m["src"] not in sources:
            errors.append(f"{where}: marker source {m['src']} is not one phase {phase} may cite "
                          f"({', '.join(sources)})")
            continue
        key = ("f", m["src"], m["path"], m["unit"]) if kind == "f" else ("t", m["src"], m["path"])
        value = m["num"] if kind == "f" else m["text"]
        printed = marks.get(key)
        if printed is None:
            errors.append(f"{where}: {report} has no marker {' '.join(key[1:])}")
        elif value not in printed:
            errors.append(f"{where}: {value!r} under {' '.join(key[1:])}, but {report} prints "
                          f"{' or '.join(repr(p) for p in sorted(printed))} there")
    rest = LINK_TARGET.sub("]", T_MARK.sub(" ", F_MARK.sub(" ", cell)))
    if re.search(r"\d", rest):
        errors.append(f"{where}: a number without a figure marker")
    if not any(t == report or t.startswith("docs/evidence/") for t in targets):
        errors.append(f"{where}: a filled cell links to {report} or to a file under docs/evidence/")
    return errors


def check_results(repo, java, final=False):
    """Each Results cell is 'pending (phase N)' or filled (check_filled). A filled cell with an open place counts as
    pending. --final: none pending."""
    counts = {"rows": 0, "filled": 0, "pending": 0}
    sub, n = subsection(java, "Results")
    if sub is None:
        return [f"results: {n} '### Results' subsections in the Java sections (want 1)"], counts
    ts = tables(sub)
    if len(ts) != 1:
        return [f"results: {len(ts)} tables under '### Results' (want 1)"], counts
    header, body, at = ts[0]
    counts["rows"] = len(body)
    expected = {label: phase for phase, labels in RESULTS_BY_PHASE.items() for label in labels}
    errors, cache = [], {}
    if header != ["measurement", "result"]:
        errors.append(f"results: unexpected header {header}")
    for cells in body:
        phase = expected.pop(cells[0], None)
        if phase is None:
            errors.append(f"results: duplicate or unexpected measurement {cells[0]!r}")
            continue
        pending = f"pending (phase {phase})"
        if len(cells) != 2 or not cells[1] or (cells[1] != pending and cells[1].startswith("pending")):
            errors.append(f"results: {cells[0]!r} requires exactly one value, {pending!r} "
                          f"or figures with a link to their source")
        elif cells[1] == pending:
            counts["pending"] += 1
            if final:
                errors.append(f"results: {cells[0]!r} is pending (phase {phase}); --final requires every cell filled")
        else:
            places = OPEN_PLACE.findall(cells[1])
            counts["pending" if places else "filled"] += 1
            if places and final:
                errors.append(f"results: {cells[0]!r} has open places: {', '.join(places)}")
            errors += check_filled(repo, cells[0], phase, cells[1], cache)
    for label in expected:
        errors.append(f"results: missing measurement {label!r}")
    prose = sub[:at] + sub[at + 2 + len(body):]
    if " ".join(" ".join(prose).split()) != RESULTS_NOTE:
        errors.append("results: only the results note and the planned measurements belong here")
    return errors, counts


def check_modules(repo, java):
    pom = (repo / "java/pom.xml").read_text(encoding="utf-8")
    pom = re.sub(r"<!--.*?-->", "", pom, flags=re.S)
    modules = re.findall(r"<module>\s*([^<\s]+)\s*</module>", pom)
    sub, n = subsection(java, "Module layout")
    if sub is None:
        return [f"modules: {n} '### Module layout' subsections in the Java sections (want 1)"]
    ts = tables(sub)
    if len(ts) != 1:
        return [f"modules: {len(ts)} tables under '### Module layout' (want 1)"]
    listed = []
    for cells in ts[0][1]:
        m = re.fullmatch(r"`java/([^`/]+)/?`(?: \(.*\))?", cells[0])
        if not m:
            return [f"modules: first cell {cells[0]!r} is not `java/<module>`"]
        listed.append(m.group(1))
    errors = []
    for m in sorted(set(listed)):
        if listed.count(m) > 1:
            errors.append(f"modules: java/{m} listed {listed.count(m)} times")
    for m in modules:
        if m not in listed:
            errors.append(f"modules: java/pom.xml module {m} is not listed")
    for m in listed:
        if m not in modules:
            errors.append(f"modules: java/{m} is not a module of java/pom.xml")
    return errors


def print_table(repo, readme):
    _, rows = inventory_rows(repo)
    known = {}
    try:
        java = b"".join(split_sections(readme, "README.md")[1::2][:2]).decode("utf-8")
        table, _ = differences_table(java)
        if table:
            for cells in table[1]:
                rid, _ = id_link(cells[0]) if cells else (None, None)
                if rid and len(cells) >= 3:
                    known[rid] = cells[2]
    except CheckFailure:
        pass
    print("| id | package | what a client could notice | status |")
    print("|---|---|---|---|")
    incomplete = False
    for r in rows:
        target = r["target"]
        summary = known.get(r["id"], "")
        if not summary_current(summary, r):
            summary = "TODO" + source_marker(r)
            incomplete = True
        summary = summary.replace("|", r"\|")
        package = r["package"].replace("|", r"\|")
        print(f"| [`{r['id']}`]({target}) | {package} | {summary} | {status_class(r['status'])} |")
    return int(incomplete)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--base", help="commit whose README.md the text outside the Java sections must equal")
    ap.add_argument("--repo", help="repository root (default: the checkout holding this script)")
    ap.add_argument("--print-table", action="store_true",
                    help="print the Behaviour differences table generated from the inventory and exit")
    ap.add_argument("--final", action="store_true",
                    help="also require every Results cell to be filled (for the package that fills the last rows)")
    args = ap.parse_args()
    repo = Path(args.repo).resolve() if args.repo else Path(__file__).resolve().parents[3]
    try:
        readme = (repo / "README.md").read_bytes()
        if args.print_table:
            return print_table(repo, readme)
        if not args.base:
            raise UsageError("--base is required")
        base_readme = git(repo, "show", f"{args.base}:README.md", binary=True)
        errors, sections = check_outside(base_readme, readme)
        counts = {}
        if sections is not None:
            java = "".join(text for text, _ in sections)
            errors += check_differences(repo, java)
            link_errors, counts["links"] = check_links(repo, readme, sections)
            errors += link_errors
            result_errors, counts["results"] = check_results(repo, java, args.final)
            errors += result_errors
            errors += check_modules(repo, java)
    except UsageError as e:
        print(f"readme-check: {e}", file=sys.stderr)
        return 2
    for e in errors:
        print(f"FAIL {e}")
    if errors:
        print(f"readme-check: {len(errors)} failure(s)")
        return 1
    _, rows = inventory_rows(repo)
    r = counts["results"]
    print(f"readme-check: ok (outside the Java sections equal to {args.base}; {len(rows)} section-16 ids, "
          f"{counts['links']} links, {r['rows']} results rows ({r['filled']} filled, {r['pending']} pending), "
          f"modules match java/pom.xml)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
