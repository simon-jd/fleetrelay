#!/usr/bin/env python3
"""Check the phase-3 verification report and the documents P3-9 merged.

Run from the repository root: python3 -B docs/evidence/<date>-phase3-verify/check.py

"Tracked" below means listed by `git ls-files --cached --others --exclude-standard` (committable and not ignored),
the rule the phase-3 evidence checks use, so the package's own uncommitted files count before the commit.

  ids         I1: every deviation id a phase-3 package doc names (D-n, D-HTTP-n, FU-n, Fnn, P3-2-Dn anywhere in
              docs/java-port/phase3/P3-*.md; kebab-case ids in its deviation and behaviour-difference sections and the
              first column of their tables) has a row in inventory §16, or is named in the status of a §16 row (a
              follow-up or finding closed with that row); every §16 row whose package column names a phase-3 package
              is named by that package's doc, or is listed in NAMED_HERE with a sentence of that doc it records;
              §16 ids are unique; every id in a "Java deviations (§16):" line of §1-§15 is a §16 id.
  section-2.1 the §2.1 "Unknown path" row states Go's 307 for `//` paths, the Go golden
              java/fleetrelay-runtime/src/test/resources/go-fixtures/control-api.tsv holds `//healthz` → 307, and
              P3-10's Go captures of `GET //healthz` on the dispatcher and the gateway start with `HTTP/1.1 307`.
  section-1.1 the §1.1 "Command payload conversion" line has P3-5's wording (nil for an out-of-range number, the
              other keys kept) and not the phase-2 "errors ignored → empty map".
  section-d24 inventory §3.1 and §4 cross-reference §16 D-24.
  paths       I3: every relative link and every backticked docs/ path (package docs, evidence) in the report,
              docs/java-port/phase3/README.md and docs/adr/020-java-port.md resolves to a tracked file, or to a
              directory holding tracked files; links with a #fragment name a heading of the target.
  adr         ADR-020's phase-3 section links the package doc of each phase-3 package it names, and its phase-2
              section links docs/java-port/commit-ids.md (AM1).
  index       docs/java-port/phase3/README.md links every docs/java-port/phase3/P3-*.md and the report.
  numbers     I3: for P3-6, P3-7 and P3-8, the one evidence directory's `check.py --summary-json` exits 0 with
              "ok"; the three summaries carry one fingerprint, equal to this tree's (labkit.fingerprint) and stated in
              the report; each "### P3-n results" section's table rows equal the rows formatted here from the summary,
              and every number in the section's prose is a summary value (numbers are written as digits: a number
              word from zero to twenty in that prose is a problem).
  items       I3: the item table's rows for P3-6, P3-7 and P3-8 quote, as digits, exactly the counts derived here from
              the summaries (P3-6 lab reliability: the scenarios of the `java` cell's latest attempt and the Java
              image checks; cross matrix: the race-built runtime-matrix combinations and the Go image checks; P3-7:
              the lab cells and the failover runs; P3-8: none), use no number word, and say "Passed" exactly when
              every cell, scenario and check the row covers passed; "passed on its first attempt" holds only when
              every cell has one attempt, passed, and nothing is superseded.
  differences every §16 row whose package or status names a phase-3 package is named in the report's behaviour
              difference sections; every id heading a row of those tables is a §16 id or named in a §16 status;
              every test class (Class or Class.method) those sections name is a tracked test source under
              java/*/src/test/java and holds the method (or inherits it); every package doc with residual risks is
              named in the report's residual-risk list.
  verify      this evidence directory holds the clean verify summary of this tree (verify-summary.txt: exit 0,
              BUILD SUCCESS, the fingerprint equal to this tree's, the totals equal to the per-class rows, no failure,
              error or skip, and RealServicesDeliverCommandToSimulatorIT, TestMappingTest and TestMappingReportsIT
              ran in fleetrelay-it), the report quotes its tree, test and class counts, and tested-sources.sha256
              lists exactly the mapping inputs (every tracked file of java/fleetrelay-it,
              docs/java-port/test-mapping.md and java/pom.xml; acceptance checks the hashes).
  todo        no TODO( marker is left in the report, the index, the inventory, the test mapping, ADR-020 or the
              README.
Exit 0 when every check holds, 1 otherwise.
"""
import json
import pathlib
import re
import subprocess
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path.cwd()
if sys.argv[1:]:
    print("usage: check.py", file=sys.stderr)
    sys.exit(2)

INVENTORY = "docs/java-port/contract-inventory.md"
REPORT = "docs/java-port/phase3/verification-report.md"
INDEX = "docs/java-port/phase3/README.md"
ADR = "docs/adr/020-java-port.md"
MAPPING = "docs/java-port/test-mapping.md"
README = "README.md"
PHASE3 = "docs/java-port/phase3"
VERIFY_PACKAGES = {"P3-6": "lab-matrix", "P3-7": "mixed-gateways", "P3-8": "console-e2e"}

# §16 rows a phase-3 package doc describes without naming an id; the sentence must appear in that doc.
NAMED_HERE = {
    "device-sim-image-healthcheck": ("P3-19", "The device-sim image healthcheck is an image-level difference"),
    "dispatcher-store-bounds": ("P3-3", "New for the dispatcher: the login bound"),
    "store-pool-internals": ("P3-3", "Not client-visible, recorded: Hikari `validationTimeout` 2 s"),
    "verify-full-common-name": ("P3-2", "In `verify-full`, Go (1.15 and later) matches the host name only against the "
                                        "server certificate's subject alternative names"),
}
# Tokens that look like ids in a package doc's deviation sections but are not deviation ids.
NOT_IDS = {
    "number-int-1048577": "a golden row name (P3-4)",
    "closed-jdbc-url": "a golden row name (P3-2)",
}

ATTEMPT_LABEL = re.compile(r"p3-\d+-[a-z0-9-]*\d")

problems = []


def problem(text):
    problems.append(text)


def later(text):
    problems.append(text)


def read(rel):
    return (ROOT / rel).read_text()


def tracked():
    out = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
                         capture_output=True, check=True).stdout.decode()
    return {p for p in out.split("\0") if p and (ROOT / p).exists()}


TRACKED = tracked()


def anchor(heading):
    """GitHub's heading anchor."""
    text = re.sub(r"[`*_\[\]()]", "", heading.strip().lower())
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(rel):
    out, fence = set(), False
    for line in read(rel).splitlines():
        if line.startswith("```"):
            fence = not fence
        m = None if fence else re.match(r"^#{1,6}\s+(.*)$", line)
        if m:
            out.add(anchor(m.group(1)))
    return out


# ---------------------------------------------------------------- inventory §16
def section16():
    lines = read(INVENTORY).splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith("## 16.")), None)
    if start is None:
        problem("inventory has no §16")
        return {}, lines
    rows, header = {}, None
    for l in lines[start:]:
        if not l.startswith("|"):
            continue
        cells = [c.strip() for c in l.strip().strip("|").split(" | ")]
        if header is None:
            header = cells
            continue
        if set(l) <= set("|- "):
            continue
        if len(cells) != len(header):
            problem(f"§16 row with {len(cells)} cells: {cells[0]}")
            continue
        row = dict(zip(header, cells))
        if row["id"] in rows:
            problem(f"§16 id {row['id']} appears twice")
        rows[row["id"]] = row
    return rows, lines


ID_PATTERN = re.compile(r"(?<![\w-])(P3-2-D\d+|D-HTTP-\d+|D-\d+(?:-[a-z]+)?|FU-\d+|F\d\d)(?![\w-])")
KEBAB = re.compile(r"`([a-z0-9]+(?:-[a-z0-9]+)+)`")
DEVIATION_HEADINGS = re.compile(r"^##\s+(Deviation|Deviations|Behaviour differences)", re.I)


BULLET_HEAD = re.compile(r"^- `?([a-z0-9]+(?:-[a-z0-9]+)+)`?(?=[:,( ]|$)")


def doc_ids(text, known):
    """Pattern ids anywhere; in deviation sections the kebab-case ids that head a bullet or a table row, and any
    backticked token that is a known §16 id."""
    ids = set(ID_PATTERN.findall(text))
    section = False
    for line in text.splitlines():
        if line.startswith("## "):
            section = bool(DEVIATION_HEADINGS.match(line))
            continue
        if not section:
            continue
        ids.update(t for t in KEBAB.findall(line) if t in known)
        m = BULLET_HEAD.match(line)
        if m:
            ids.add(m.group(1))
        if line.startswith("|") and not set(line) <= set("|- "):
            first = line.strip().strip("|").split("|")[0].strip()
            # A backticked id may be followed by a second id or a note; a bare id must fill the cell, so a
            # hyphenated word that starts a sentence ("re-routing of ...") is not taken for an id.
            m = (re.fullmatch(r"`([a-z0-9]+(?:-[a-z0-9]+)+)`(?:,\s*`([a-z0-9-]+)`)?(?:\s.*)?", first)
                 or re.fullmatch(r"([a-z0-9]+(?:-[a-z0-9]+)+)", first))
            if m:
                ids.update(x for x in m.groups() if x)
    # Attempt labels (p3-6-go-1 and the like) head the rows of the verification packages' tables; they are not ids.
    return {i for i in ids if i not in NOT_IDS and not ATTEMPT_LABEL.fullmatch(i)}


def check_ids(rows, lines):
    statuses = " ".join(r.get("status", "") for r in rows.values())
    docs = sorted(ROOT.glob(f"{PHASE3}/P3-*.md"))
    named = {}
    for doc in docs:
        pkg = doc.stem
        text = doc.read_text()
        ids = doc_ids(text, rows)
        named[pkg] = ids
        for i in sorted(ids):
            if i in rows:
                continue
            if re.search(r"(?<![\w-])" + re.escape(i) + r"(?![\w-])", statuses):
                continue
            problem(f"I1: {doc.relative_to(ROOT)} names {i}, which has no §16 row and no §16 status naming it")
    for rid, row in rows.items():
        pkgs = re.findall(r"P3-\d+", row.get("package", ""))
        for pkg in pkgs:
            if rid in named.get(pkg, set()):
                continue
            if rid in NAMED_HERE and NAMED_HERE[rid][0] == pkg:
                sentence = NAMED_HERE[rid][1]
                if sentence not in read(f"{PHASE3}/{pkg}.md"):
                    problem(f"I1: {pkg}.md no longer says {sentence!r} (the basis of §16 row {rid})")
                continue
            problem(f"I1: §16 row {rid} names {pkg}, but {pkg}.md does not name {rid}")
    for rid, (pkg, _) in NAMED_HERE.items():
        if rid not in rows:
            problem(f"I1: NAMED_HERE row {rid} is not in §16")
    for i, l in enumerate(lines, 1):
        if l.startswith("## 16."):
            break
        if l.startswith("Java deviations (§16): "):
            for rid in l[len("Java deviations (§16): "):].rstrip(".").split(", "):
                if rid not in rows:
                    problem(f"inventory line {i}: {rid} in a 'Java deviations' line has no §16 row")
    print(f"ids: {len(rows)} §16 rows; ids named by {len(docs)} phase-3 package docs: "
          f"{sum(len(v) for v in named.values())}")


def check_inventory_sections(lines):
    text = "\n".join(lines)
    row = next((l for l in lines if l.startswith("| Unknown path / wrong method |")), "")
    if not re.search(r"Paths with `//`[^|]*307", row):
        problem("section-2.1: the Unknown path row does not state Go's 307 for `//` paths")
    golden = ROOT / "java/fleetrelay-runtime/src/test/resources/go-fixtures/control-api.tsv"
    if not any(re.match(r"^GET\t//healthz\t307\t", l) for l in golden.read_text().splitlines()):
        problem("section-2.1: the Go golden control-api.tsv has no GET //healthz 307 row")
    for service in ("dispatcher", "gateway"):
        capture = ROOT / f"docs/evidence/2026-12-03-phase3-http-defaults/{service}/go/redirect-307.http"
        if not capture.is_file() or not capture.read_text(errors="replace").startswith("HTTP/1.1 307 "):
            problem(f"section-2.1: {capture.relative_to(ROOT)} is not a Go 307 reply")
    line = next((l for l in lines if l.startswith("Command payload conversion")), "")
    if "errors ignored → empty map" in line or "stored as nil and the other keys remain" not in line:
        problem("section-1.1: the Command payload conversion line does not have P3-5's wording")
    for heading in ("### 3.1 ", "## 4. "):
        m = re.search(r"^" + re.escape(heading) + r".*?(?=^#{2,3} )", text, re.S | re.M)
        if not m or "§16 D-24" not in m.group(0):
            problem(f"section-d24: inventory '{heading.strip()}' does not cross-reference §16 D-24")
    print("sections: §2.1 307, §1.1 payload line and the D-24 cross-references checked")


# ---------------------------------------------------------------- paths in the report, index and ADR
LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)\)")
REPO_PATH = re.compile(r"`(docs/[^`\s*<>]+)`")


def check_paths(rel):
    text = read(rel)
    base = (ROOT / rel).parent
    count = 0
    for target in LINK.findall(text):
        if re.match(r"^[a-z]+:", target):
            problem(f"paths: {rel} links outside the repository: {target}")
            continue
        path, _, frag = target.partition("#")
        dest = (base / path).resolve() if path else (ROOT / rel).resolve()
        count += 1
        check_target(rel, target, dest, frag)
    for path in REPO_PATH.findall(text):
        if "TODO" in path or "<" in path:
            continue
        path = path.rstrip(".,;:")
        count += 1
        check_target(rel, path, (ROOT / path).resolve(), "")
    return count


def check_target(rel, target, dest, frag):
    try:
        relpath = dest.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        problem(f"paths: {rel}: {target} leaves the repository")
        return
    if relpath in TRACKED:
        if frag and relpath.endswith(".md") and frag not in anchors(relpath):
            problem(f"paths: {rel}: {target}: no heading #{frag} in {relpath}")
        return
    if dest.is_dir() and any(p.startswith(relpath.rstrip("/") + "/") for p in TRACKED):
        return
    if re.search(r"\*", relpath):
        return
    problem(f"paths: {rel}: {target} is not a tracked file or a directory of tracked files")


def check_adr_and_index():
    adr = read(ADR)
    m = re.search(r"^## Phase 3 decisions.*?(?=^## )", adr, re.S | re.M)
    if not m:
        problem("adr: no '## Phase 3 decisions' section")
    else:
        for name in sorted(set(re.findall(r"\bP3-\d+\b(?!-)", m.group(0)))):
            if f"../java-port/phase3/{name}.md" not in m.group(0):
                problem(f"adr: the phase-3 section names {name} but does not link its package doc")
    m2 = re.search(r"^## Phase 2 decisions.*?(?=^## )", adr, re.S | re.M)
    if not m2 or "(../java-port/commit-ids.md)" not in m2.group(0):
        problem("adr: the phase-2 section does not link docs/java-port/commit-ids.md (AM1)")
    index = read(INDEX)
    for doc in sorted(ROOT.glob(f"{PHASE3}/P3-*.md")):
        if f"]({doc.name})" not in index:
            problem(f"index: {INDEX} does not link {doc.name}")
    if "](verification-report.md)" not in index:
        problem(f"index: {INDEX} does not link the report")
    for pkg in ("P3-6", "P3-7", "P3-8", "P3-20"):
        if not (ROOT / f"{PHASE3}/{pkg}.md").is_file():
            later(f"index: {pkg}.md is not in the tree yet")


# ---------------------------------------------------------------- numbers from P3-6, P3-7, P3-8
def summaries():
    out = {}
    for pkg, topic in VERIFY_PACKAGES.items():
        dirs = sorted(ROOT.glob(f"docs/evidence/*-phase3-{topic}"))
        if len(dirs) != 1:
            later(f"numbers: {len(dirs)} evidence directories docs/evidence/*-phase3-{topic} for {pkg}")
            continue
        proc = subprocess.run([sys.executable, "-B", str(dirs[0] / "check.py"), "--summary-json"], cwd=ROOT,
                              capture_output=True, text=True)
        try:
            summary = json.loads(proc.stdout)
        except ValueError:
            problem(f"numbers: {dirs[0].relative_to(ROOT)}/check.py --summary-json printed no JSON "
                    f"(exit {proc.returncode})")
            continue
        if proc.returncode != 0 or not summary.get("ok") or summary.get("package") != pkg:
            problem(f"numbers: {pkg} check.py exit {proc.returncode}, ok {summary.get('ok')}, "
                    f"problems {summary.get('problems', [])[:3]}")
        out[pkg] = (dirs[0], summary)
    return out


def result_rows(pkg, summary):
    """The rows of the report's '### <pkg> results' table, formatted from the summary."""
    rows = []
    for cell, c in sorted(summary.get("cells", {}).items()):
        counts = ", ".join(f"{k} {v}" for k, v in sorted(c.get("outcomes", {}).items()))
        rows.append(f"| {cell} | {c.get('attempts')} | {counts} | {c.get('latest')} | {c.get('latest_outcome')} |")
    if pkg == "P3-7":
        for label, f in sorted(summary.get("failover", {}).items()):
            moves = summary.get("device_moves", {}).get(label, {})
            moved = sum(1 for m in moves.values() if m.get("first_on_surviving"))
            rows.append(f"| {label} | N {f.get('n')} | killed {f.get('killed')}, surviving {f.get('surviving')} | "
                        f"kind 1 {f.get('kind1')}, kind 2 {f.get('kind2')} | devices moved {moved} of {len(moves)} |")
    return rows


def section(text, heading):
    m = re.search(r"^### " + re.escape(heading) + r"\n(.*?)(?=^#{2,3} |\Z)", text, re.S | re.M)
    return m.group(1) if m else None


def check_numbers():
    sums = summaries()
    report = read(REPORT)
    fingerprints = set()
    for pkg, (d, summary) in sums.items():
        fps = summary.get("fingerprints", [])
        if len(fps) != 1:
            problem(f"numbers: {pkg} counted attempts carry {len(fps)} fingerprints")
        fingerprints.update(fps)
        body = section(report, f"{pkg} results")
        if body is None:
            problem(f"numbers: the report has no '### {pkg} results' section")
            continue
        want = result_rows(pkg, summary)
        have = [l.strip() for l in body.splitlines()
                if l.startswith("|") and not set(l.strip()) <= set("|- ") and not l.startswith("| Cell")
                and not l.startswith("| Run")]
        if sorted(have) != sorted(want):
            problem(f"numbers: the report's {pkg} rows differ from its check.py summary: "
                    f"missing {sorted(set(want) - set(have))[:3]}, extra {sorted(set(have) - set(want))[:3]}")
        values = set(re.findall(r"\d+(?:\.\d+)?", json.dumps(summary)))
        prose = "\n".join(l for l in body.splitlines() if not l.startswith("|"))
        for n in re.findall(r"(?<![\w.-])\d+(?:\.\d+)?(?![\w.-])", prose):
            if n not in values:
                problem(f"numbers: the report's {pkg} section quotes {n}, which its check.py summary does not hold")
        for w in NUMBER_WORDS.findall(prose):
            problem(f"numbers: the report's {pkg} section writes the number '{w}' as a word")
        rel = d.relative_to(ROOT).as_posix()
        if rel not in report:
            problem(f"numbers: the report does not cite {rel}")
    if len(sums) == len(VERIFY_PACKAGES):
        if len(fingerprints) != 1:
            problem(f"numbers: P3-6, P3-7 and P3-8 carry {len(fingerprints)} fingerprints, not one")
        else:
            sys.path.insert(0, str(ROOT / "java" / "scripts"))
            import labkit  # noqa: E402
            fp = next(iter(fingerprints))
            if fp != labkit.fingerprint(ROOT):
                problem(f"numbers: the counted runs' fingerprint {fp} is not this tree's {labkit.fingerprint(ROOT)}")
            if fp not in report:
                problem(f"numbers: the report does not state the fingerprint {fp}")
    return sums


NUMBER_WORDS = re.compile(r"\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|"
                          r"fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty)\b", re.I)


def item_expectations(sums):
    """Item row -> (digits the Result cell must quote, whether every cell, scenario and check it covers passed)."""
    out = {}
    if "P3-6" in sums:
        s = sums["P3-6"][1]
        cells = s.get("cells", {})
        checks = list(s.get("image_checks", {}).values())
        latest = cells.get("java", {}).get("latest")
        scen = {k: v for k, v in s.get("lab_matrix", {}).items() if k.startswith(f"{latest} ")}
        java_img = [c for c in checks if c.get("set") == "java"]
        go_img = [c for c in checks if c.get("set") == "go"]
        rm = list(s.get("runtime_matrix", {}).values())
        lab_ok = (bool(scen) and all(v == "passed" for v in scen.values())
                  and s.get("backup_comparison", {}).get(latest) == "yes"
                  and all(c.get("verdict") == "passed" for c in java_img)
                  and all(cells[c].get("latest_outcome") == "passed" for c in cells
                          if c == "java" or (c.startswith("img-") and not c.endswith("-go"))))
        out["Lab reliability with Java images"] = (sorted([len(scen), len(java_img)]), lab_ok)
        race = [r for r in rm if r.get("race") == "true" and r.get("classify") == "PASS"]
        cross_ok = (len(race) == len(rm) and all(c.get("verdict") == "passed" for c in go_img)
                    and all(cells[c].get("latest_outcome") == "passed" for c in cells
                            if c.startswith(("cp-", "rm-")) or (c.startswith("img-") and c.endswith("-go"))))
        out["Go/Java cross matrix"] = (sorted([len(race), len(go_img)]), cross_ok)
    if "P3-7" in sums:
        s = sums["P3-7"][1]
        cells = s.get("cells", {})
        moves = [m for d in s.get("device_moves", {}).values() for m in d.values()]
        ok = (all(c.get("latest_outcome") == "passed" for c in cells.values())
              and all(m.get("first_on_surviving") for m in moves))
        lab = [c for c in cells if not c.startswith("fo-")]
        out["Mixed gateways with failover"] = (sorted([len(lab), len(s.get("failover", {}))]), ok)
    if "P3-8" in sums:
        cells = sums["P3-8"][1].get("cells", {})
        out["Console e2e"] = ([], bool(cells) and all(c.get("latest_outcome") == "passed" for c in cells.values()))
    return out


def check_items(sums):
    report = read(REPORT)
    m = re.search(r"^## Phase-3 items and where each is proven\n(.*?)(?=^## )", report, re.S | re.M)
    if not m:
        problem("items: the report has no '## Phase-3 items and where each is proven' section")
        return
    table = {}
    for l in m.group(1).splitlines():
        if l.startswith("|") and not set(l.strip()) <= set("|- "):
            cells = [c.strip() for c in l.strip().strip("|").split(" | ")]
            table[cells[0]] = cells[1] if len(cells) > 1 else ""
    for item, (digits, ok) in item_expectations(sums).items():
        result = table.get(item)
        if result is None:
            problem(f"items: the item table has no row '{item}'")
            continue
        have = sorted(int(n) for n in re.findall(r"(?<![\w.-])\d+(?![\w.-])", result))
        if have != digits:
            problem(f"items: '{item}' quotes {have}; its check.py summaries give {digits}")
        for w in NUMBER_WORDS.findall(result):
            problem(f"items: '{item}' writes the number '{w}' as a word")
        if result.startswith("Passed") != ok:
            problem(f"items: '{item}' says {result.split(':')[0]!r}, but its summaries say "
                    f"{'every part passed' if ok else 'not every part passed'}")
    if "passed on its first\nattempt" in report or "passed on its first attempt" in report:
        for pkg, (_, s) in sums.items():
            bad = [c for c, v in s.get("cells", {}).items()
                   if v.get("attempts") != 1 or v.get("outcomes") != {"passed": 1}]
            if bad or s.get("superseded"):
                problem(f"items: the report says every counted attempt passed on its first attempt, but {pkg} has "
                        f"{bad[:3]} and superseded {s.get('superseded')}")


# ---------------------------------------------------------------- the report's behaviour-difference tables
TEST_NAME = re.compile(r"(?<![\w.])([A-Z][A-Za-z0-9]*(?:Test|IT))(?:\.([a-z][A-Za-z0-9]*))?(?![\w])")
ROW_ID = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+(-\*)?")


def has_method(sources, cls, method, seen=()):
    """The method is declared in the class or in a test superclass it extends."""
    for s in sources.get(cls, []):
        text = read(s)
        if re.search(r"\b" + re.escape(method) + r"\s*\(", text):
            return True
        m = re.search(r"\bclass\s+" + re.escape(cls) + r"\b[^{]*?\bextends\s+(\w+)", text)
        if m and m.group(1) not in seen and has_method(sources, m.group(1), method, seen + (cls,)):
            return True
    return False


def check_differences(rows):
    report = read(REPORT)
    m = re.search(r"^## Behaviour differences\n.*?(?=^## What phase 3 does not prove)", report, re.S | re.M)
    if not m:
        problem("differences: the report has no '## Behaviour differences' section before 'What phase 3 does not prove'")
        return
    body = m.group(0)
    statuses = " ".join(r.get("status", "") for r in rows.values())
    for rid, row in rows.items():
        if re.search(r"\bP3-\d+\b", row.get("package", "") + " " + row.get("status", "")) and \
                not re.search(r"(?<![\w-])" + re.escape(rid) + r"(?![\w-])", body):
            problem(f"differences: §16 row {rid} names a phase-3 package but is not in the report's difference tables")
    heads = 0
    for l in body.splitlines():
        if not l.startswith("|") or set(l.strip()) <= set("|- ") or l.startswith("| id ") or \
                l.startswith("| Package "):
            continue
        first = l.strip().strip("|").split(" | ")[0]
        for tok in ROW_ID.finditer(first):
            name = tok.group(0)
            if re.fullmatch(r"P3-\d+", name) or re.fullmatch(r"\d+(-\d+)*", name):
                continue
            heads += 1
            if name.endswith("-*"):
                if not any(r.startswith(name[:-1]) for r in rows):
                    problem(f"differences: no §16 id starts with {name[:-1]}")
            elif name not in rows and not re.search(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])", statuses):
                problem(f"differences: the table row id {name} is not a §16 id and no §16 status names it")
    sources = {}
    for path in TRACKED:
        if re.match(r"java/[^/]+/src/test/java/.*\.java$", path):
            sources.setdefault(path.rsplit("/", 1)[1][:-5], []).append(path)
    names = 0
    for cls, method in TEST_NAME.findall(body):
        names += 1
        if cls not in sources:
            problem(f"differences: the report names test class {cls}, which is not a tracked test source")
        elif method and not has_method(sources, cls, method):
            problem(f"differences: {cls} has no method {method}")
    print(f"differences: {heads} table row ids and {names} test names checked")
    m = re.search(r"^## Residual risks carried from the package docs\n(.*?)(?=^## )", report, re.S | re.M)
    risks = m.group(1) if m else ""
    for doc in sorted(ROOT.glob(f"{PHASE3}/P3-*.md")):
        r = re.search(r"^## Residual risks\n(.*?)(?=^## |\Z)", doc.read_text(), re.S | re.M)
        if r and r.group(1).strip() and not re.search(r"(?<![\w-])" + re.escape(doc.stem) + r"(?![\w-])", risks):
            problem(f"differences: {doc.stem}.md has residual risks, but the report's residual-risk list does not "
                    f"name {doc.stem}")


def check_verify():
    dirs = sorted(ROOT.glob("docs/evidence/*-phase3-verify"))
    if len(dirs) != 1:
        later(f"verify: {len(dirs)} evidence directories docs/evidence/*-phase3-verify")
        return
    d = dirs[0]
    rel = d.relative_to(ROOT).as_posix()
    files = tracked()
    for name in ("README.md", "check.py", "tested-sources.sha256", "verify-summary.txt", "require-tests.txt",
                 "test-mapping-check.tsv", "test-mapping-reports.tsv"):
        if f"{rel}/{name}" not in files:
            later(f"verify: {rel}/{name} is missing or not tracked")
    summary = d / "verify-summary.txt"
    if summary.is_file():
        text = summary.read_text()
        head = dict(re.findall(r"^(\w+): (.*)$", text, re.M))
        sys.path.insert(0, str(ROOT / "java" / "scripts"))
        import labkit  # noqa: E402
        fp = labkit.fingerprint(ROOT)
        if head.get("Exit") != "0" or head.get("Maven") != "BUILD SUCCESS":
            problem(f"verify: the clean verify ended with exit {head.get('Exit')}, {head.get('Maven')}")
        if not head.get("Fingerprint", "").startswith(fp + " "):
            problem(f"verify: verify-summary.txt records fingerprint {head.get('Fingerprint', '')[:64]}, "
                    f"this tree's is {fp}")
        rows = [l.split("\t") for l in text.splitlines() if l.count("\t") == 6 and not l.startswith("module\t")]
        tot = [sum(int(r[i]) for r in rows) for i in range(3, 7)]
        classes = len({(r[0], r[2]) for r in rows})
        want = f"{classes} test classes, {tot[0]} tests, {tot[1]} failures, {tot[2]} errors, {tot[3]} skipped"
        if head.get("Reports") != want:
            problem(f"verify: the Reports line '{head.get('Reports')}' is not the sum of the class rows ({want})")
        if tot[1] or tot[2] or tot[3]:
            problem(f"verify: the clean verify has failures, errors or skips: {tot}")
        for cls in ("RealServicesDeliverCommandToSimulatorIT", "TestMappingTest", "TestMappingReportsIT"):
            if not any(r[0] == "fleetrelay-it" and r[2].endswith("." + cls) and int(r[3]) > 0 for r in rows):
                problem(f"verify: {cls} did not run in fleetrelay-it")
        report = read(REPORT)
        sha = head.get("Tree", "").split(" ")[0]
        for quote in (f"{tot[0]} tests", f"{classes} test classes", sha[:7]):
            if not sha or quote not in report:
                problem(f"verify: the report does not quote '{quote}' from {rel}/verify-summary.txt")
        if rel not in report:
            problem(f"verify: the report does not cite {rel}")
    pin = d / "tested-sources.sha256"
    if pin.is_file():
        have = sorted(l.split("  ", 1)[1] for l in pin.read_text().splitlines() if l.strip())
        out = subprocess.run(["git", "ls-files", "java/fleetrelay-it"], cwd=ROOT, capture_output=True, text=True)
        want = sorted(set(out.stdout.split()) | {"docs/java-port/test-mapping.md", "java/pom.xml"})
        if have != want:
            problem(f"verify: tested-sources.sha256 lists {sorted(set(have) ^ set(want))[:3]} differently from the "
                    f"mapping inputs")


def check_todo():
    for rel in (REPORT, INDEX, INVENTORY, MAPPING, ADR, README):
        for i, line in enumerate(read(rel).splitlines(), 1):
            if "TODO(" in line:
                later(f"todo: {rel}:{i}: {line.strip()[:120]}")


def main():
    rows, lines = section16()
    check_ids(rows, lines)
    check_inventory_sections(lines)
    n = sum(check_paths(rel) for rel in (REPORT, INDEX, ADR))
    print(f"paths: {n} links and repository paths in the report, the index and ADR-020")
    check_adr_and_index()
    check_items(check_numbers())
    check_differences(rows)
    check_verify()
    check_todo()
    for p in problems:
        print("PROBLEM:", p)
    print(f"check.py: {len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
