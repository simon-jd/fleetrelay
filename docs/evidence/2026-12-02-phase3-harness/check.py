#!/usr/bin/env python3
"""Recompute every verdict of the P3-1 Go reference runs from the published raw files in this directory.

Run from the repository root: python3 -B docs/evidence/2026-12-02-phase3-harness/check.py

For each published attempt it applies the committed pass/fail functions to the raw files:
  lab-run        lab-run's evaluate() over raw/reliability.json, the selected image ids and the provenance
                 observations recorded in run.json (mismatches recomputed with labkit.provenance_mismatches);
  lab-failover   lab-failover's decide() over the input rebuilt from submissions.json, sessions-after.json,
                 sessions-at-kill.json, journals-before.json, journals-after.json and run.json (crossing counts and
                 provenance recomputed);
  console-e2e    console-e2e's judge() and evaluate() over checks.json, index.served.html, index.built.html and the
                 two probe logs;
  runtime-matrix runtime-matrix's classify() over go-test.log, and the race binaries it ran.
Then it compares the README's attempt tables with the published attempts and applies the rules of "Common to phase 3":
the latest counted attempt of every cell passes; every other counted attempt passed, was interrupted, or is host
interference (the README names the file and line and java/scripts/lab_signatures.py confirms the signature there);
at most three interrupted or host-interference attempts per cell; counted lab runs were made with --build; every
counted attempt carries the same code fingerprint. Exit 0 when everything holds, 1 otherwise.
"""
import importlib.machinery
import importlib.util
import json
import pathlib
import re
import sys

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
SCRIPTS = ROOT / "java" / "scripts"
sys.path.insert(0, str(SCRIPTS))


def load(name, filename):
    loader = importlib.machinery.SourceFileLoader(name, str(SCRIPTS / filename))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


labkit = load("labkit", "labkit.py")
sigs = load("lab_signatures", "lab_signatures.py")
lab_run = load("lab_run", "lab-run")
failover = load("lab_failover", "lab-failover")
console = load("console_e2e", "console-e2e")
matrix = load("runtime_matrix", "runtime-matrix")

PREFIX = "p3-1-"
CELLS = ("lab-run", "lab-failover", "console-e2e", "runtime-matrix")
BUILD_REQUIRED = {"lab-run", "lab-failover", "console-e2e"}
problems = []


def problem(text):
    problems.append(text)


def jload(path):
    return json.loads(pathlib.Path(path).read_text())


def ids_of(run):
    return {v["name"]: v["id"] for v in (run.get("images") or {}).values()}


def provenance(run):
    prov = run.get("provenance") or {}
    mismatches = labkit.provenance_mismatches(ids_of(run), prov.get("tags_at_start"), prov.get("tags_before_cleanup"),
                                              prov.get("containers"))
    if mismatches != (prov.get("mismatches") or []):
        problem(f"{run['runner']} {run['label']}: recorded provenance mismatches differ from the recomputed ones")
    return mismatches


def recompute(runner, d, run):
    """(problems, details) recomputed from the raw files of one attempt."""
    if runner == "lab-run":
        mismatches = provenance(run)
        rel = d / "raw" / "reliability.json"
        records = jload(rel) if rel.is_file() else None
        images = {service: v["name"] for service, v in (run.get("images") or {}).items()}
        found = lab_run.evaluate(run.get("lab_exit"), records, images, ids_of(run), mismatches)
        return found, {"scenarios_passed": sum(1 for r in records or [] if r.get("status") == "passed"),
                       "provenance_mismatches": len(mismatches)}
    if runner == "lab-failover":
        data = failover.rebuild(run, jload(d / "submissions.json"), jload(d / "sessions-after.json"),
                                jload(d / "sessions-at-kill.json"), jload(d / "journals-before.json"),
                                jload(d / "journals-after.json"))
        provenance(run)
        decision = failover.decide(data)
        recorded = run.get("decision") or {}
        if (recorded.get("kind1"), recorded.get("kind2")) != (decision["kind1"], decision["kind2"]):
            problem(f"lab-failover {run['label']}: recorded crossing counts {recorded.get('kind1')}/"
                    f"{recorded.get('kind2')} differ from the recomputed {decision['kind1']}/{decision['kind2']}")
        if len(data["submissions"]) != run.get("n"):
            problem(f"lab-failover {run['label']}: N={run.get('n')} but submissions.json holds {len(data['submissions'])}")
        return decision["problems"], {"n": run.get("n"), "kind1": decision["kind1"], "kind2": decision["kind2"],
                                      "killed": (run.get("kill") or {}).get("gateway"),
                                      "provenance_mismatches": len(data["provenance_mismatches"])}
    if runner == "console-e2e":
        mismatches = provenance(run)
        checks = jload(d / "checks.json")
        raw = {name: {k: v for k, v in value.items() if k not in ("ok", "detail", "equal_to_built")}
               for name, value in checks.items()}
        built = (d / "index.built.html").read_bytes() if checks["index"].get("built_read_exit") == 0 else None
        judged = console.judge(raw, (d / "index.served.html").read_bytes(), built)
        if {k: v.get("ok") for k, v in judged.items()} != {k: v.get("ok") for k, v in checks.items()}:
            problem(f"console-e2e {run['label']}: recorded check results differ from the recomputed ones")
        probes = {name: console.probe_result((d / f"probe-{name}.log").read_text(), run["probes"][name]["exit_code"])
                  for name in ("go", "java") if (d / f"probe-{name}.log").is_file()}
        return console.evaluate(judged, probes, mismatches), {"probes": {n: p["exit_code"] for n, p in probes.items()},
                                                              "provenance_mismatches": len(mismatches)}
    if runner == "runtime-matrix":
        log = d / "go-test.log"
        code = matrix.classify(log.read_text(errors="replace") if log.is_file() else "", run.get("go_exit"),
                               bool(run.get("started")))
        found = [] if code == 0 else [f"go test classified {code}"]
        if run.get("race"):
            build = run.get("go_build") or {}
            if run.get("go_bin_dir") != "build/go-bin-race" or not build.get("race"):
                found.append(f"race run did not use build/go-bin-race (go_bin_dir {run.get('go_bin_dir')})")
            links = [s for s in (run.get("published") or {}).get("skipped", []) if s.get("path", "").startswith("bin/")]
            go_links = [s for s in links if s.get("target", "").startswith("<repo>/build/go-bin")]
            if not go_links or any(not s["target"].startswith("<repo>/build/go-bin-race/") for s in go_links):
                found.append("bin/ links do not all point into build/go-bin-race")
        return found, {"exit": code, "race": run.get("race"), "go_bin_dir": run.get("go_bin_dir")}
    return [f"unknown runner {runner}"], {}


def readme_tables():
    text = (HERE / "README.md").read_text()
    tables = {}
    current = None
    for line in text.splitlines():
        heading = re.match(r"^##\s+(.*)$", line)
        if heading:
            current = heading.group(1).strip()
            continue
        if current and line.startswith("|") and not re.match(r"^\|\s*-", line):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            tables.setdefault(current, []).append(cells)
    return {name: rows[1:] for name, rows in tables.items() if rows}


def main():
    published = [(d, rec, lines, sup) for d, rec, lines, sup in _published()]
    tables = readme_tables()
    counted_rows = {(r[0], r[1], r[2]): r for r in tables.get("Attempts", [])}
    superseded_rows = {(r[0], r[1], r[2]): r for r in tables.get("Superseded attempts", [])}
    fingerprints = set()
    by_cell = {}
    for d, run, lines, superseded in published:
        rel = d.relative_to(HERE)
        if run is None:
            problem(f"{rel}: no run.json or result.json")
            continue
        key = (run.get("runner"), run.get("label"), run.get("start"))
        if superseded:
            if key not in superseded_rows:
                problem(f"{rel}: superseded attempt missing from the README's superseded table")
            continue
        runner, label = run.get("runner"), run.get("label") or ""
        if not label.startswith(PREFIX):
            problem(f"{rel}: label {label} lacks the prefix {PREFIX}")
        fingerprints.add(run.get("fingerprint"))
        if runner in BUILD_REQUIRED and not run.get("build"):
            problem(f"{rel}: counted {runner} attempt was made without --build")
        row = counted_rows.get(key)
        if row is None:
            problem(f"{rel}: attempt missing from the README's attempt table")
        elif row[3] != run.get("verdict"):
            problem(f"{rel}: README verdict {row[3]} differs from run.json {run.get('verdict')}")
        interrupted = sigs.is_interrupted(run, lines)
        found, details = ([], {}) if interrupted else recompute(runner, d, run)
        outcome = "interrupted" if interrupted else ("passed" if run.get("verdict") == "passed" else "failed")
        if outcome == "passed":
            residual = (run.get("cleanup") or {}).get("residual") or run.get("residual")
            if found or residual or run.get("failure") or run.get("exit_code") != 0:
                problem(f"{rel}: recorded pass, but recomputed problems {found[:5]} residual {residual}")
        elif outcome == "failed":
            cause = row[4] if row else ""
            match = re.match(r"host interference: (\S+):(\d+) (\S+)$", cause or "")
            if not match:
                problem(f"{rel}: failed attempt without a host-interference cause in the README ({cause!r})")
            elif not sigs.line_has_signature(d, match.group(1), int(match.group(2)), match.group(3)):
                problem(f"{rel}: README cause {cause!r} is not a signature line of the failure record")
            else:
                outcome = "host-interference"
        by_cell.setdefault(runner, []).append((run.get("start"), outcome, rel))
        print(f"{runner:15} {label:24} {outcome:17} {json.dumps(details, sort_keys=True)}")
    for key in counted_rows:
        if not any((r.get("runner"), r.get("label"), r.get("start")) == key for _, r, _, s in published if r and not s):
            problem(f"README lists {key} but no such counted attempt is published")
    for key in superseded_rows:
        if not any((r.get("runner"), r.get("label"), r.get("start")) == key for _, r, _, s in published if r and s):
            problem(f"README lists superseded {key} but it is not under superseded/")
    if len(fingerprints) > 1:
        problem(f"counted attempts carry {len(fingerprints)} different fingerprints")
    for cell in CELLS:
        attempts = sorted(by_cell.get(cell, []))
        if not attempts:
            problem(f"cell {cell}: no counted attempt")
            continue
        if attempts[-1][1] != "passed":
            problem(f"cell {cell}: the latest counted attempt {attempts[-1][2]} is {attempts[-1][1]}")
        if sum(1 for a in attempts if a[1] in ("interrupted", "host-interference")) > 3:
            problem(f"cell {cell}: more than three interrupted or host-interference attempts")
    for p in problems:
        print("PROBLEM:", p)
    print(f"check.py: {sum(len(v) for v in by_cell.values())} counted attempt(s), {len(problems)} problem(s)")
    return 1 if problems else 0


def _published():
    markers = {"ledger.jsonl", *labkit.RUN_FILES}
    for d in sorted(p for p in HERE.rglob("*") if p.is_dir() and not p.is_symlink()):
        names = {c.name for c in d.iterdir()}
        if not names & markers:
            continue
        run = None
        for name in labkit.RUN_FILES:
            if name in names:
                run = jload(d / name)
                break
        lines = sigs.read_ledger_copy(d)
        yield d, run, lines, d.relative_to(HERE).parts[0] == "superseded"


if __name__ == "__main__":
    sys.exit(main())
