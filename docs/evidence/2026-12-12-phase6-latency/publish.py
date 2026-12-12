#!/usr/bin/env python3
"""Publish the P6-2 window into its evidence directory (no Docker, safe to repeat).

  publish.py --evidence E --window WINDOWDIR --perf build/perf --manifest MANIFEST [--log LOGDIR] [--dry-run]

- every p6-2- attempt directory under --perf through `java/scripts/lab-run publish`: the attempts of the ledger to
  E/runs/<label>, any other to E/superseded/<label>;
- an attempt that was started and left no run record, whatever its place in the schedule: E/window/records/<label>.json
  with the runner's last output line. It stops nothing: every other attempt is still published;
- the window files: ledgers, events, host-yield and quiet-window summaries, window.json when present, and the manifest
  reduced to label and project.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import subprocess
import sys

WINDOW_FILES = ("attempts.jsonl", "invocations.jsonl", "events.jsonl", "hostyield-*.jsonl", "quiet-*.jsonl",
                "window.json")


def read_jsonl(path):
    path = pathlib.Path(path)
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.is_file() else []


def private_free(text, root):
    """The repository root to <repo>, the home directory to ~ (the records/ last line and the window files)."""
    for prefix in sorted({str(root), str(pathlib.Path(root).resolve())}, key=len, reverse=True):
        text = text.replace(prefix, "<repo>")
    return text.replace(str(pathlib.Path.home()), "~")


def missing_record(label, project, log, root):
    record = {"label": label, "project": project, "published": False, "cause": "the attempt left no run record"}
    logs = sorted(pathlib.Path(log).rglob(f"{label}.out")) if log else []
    lines = [line for line in (logs[0].read_text(errors="replace").splitlines() if logs else []) if line.strip()]
    if lines:
        record["last_line"] = private_free(lines[-1], root)
    return record


def main(argv=None):
    parser = argparse.ArgumentParser(prog="publish.py")
    parser.add_argument("--evidence", required=True)
    parser.add_argument("--window", required=True)
    parser.add_argument("--perf", default="build/perf")
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--log", default=None, help="the private log directory (runner outputs), for records/")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    root = pathlib.Path(os.environ.get("P62_ROOT") or ".").resolve()
    evidence, perf, window = pathlib.Path(args.evidence), pathlib.Path(args.perf), pathlib.Path(args.window)
    if not pathlib.Path(args.manifest).is_file():
        raise SystemExit("the runner manifest is missing")
    counted = {row["label"] for row in read_jsonl(window / "attempts.jsonl")}
    published, failed = set(), False
    for directory in sorted(perf.glob("p6-2-*")):
        label = directory.name
        if not (directory / "run.json").is_file():
            continue
        target = evidence / ("runs" if label in counted else "superseded") / label
        print(f"{label} -> {target.parent.name}/")
        published.add(label)
        if args.dry_run:
            continue
        if not target.exists():
            code = subprocess.run([sys.executable, "-B", "java/scripts/lab-run", "publish", "--from", str(directory),
                                   "--to", str(target)], cwd=str(root)).returncode
            failed |= code != 0
    projects = {str(row.get("label")): row.get("project") for row in read_jsonl(args.manifest)
                if str(row.get("label", "")).startswith("p6-2-")}
    for row in read_jsonl(window / "invocations.jsonl"):
        projects.setdefault(row["label"], None)
    if args.dry_run:
        return 0
    out = evidence / "window"
    out.mkdir(parents=True, exist_ok=True)
    (out / "manifest.jsonl").write_text("".join(json.dumps({"label": label, "project": project}, sort_keys=True) + "\n"
                                                for label, project in projects.items()))
    for pattern in WINDOW_FILES:
        for path in sorted(window.glob(pattern)):
            (out / path.name).write_text(private_free(path.read_text(), root))
    for label, project in projects.items():
        if label not in published:
            (out / "records").mkdir(exist_ok=True)
            (out / "records" / f"{label}.json").write_text(
                json.dumps(missing_record(label, project, args.log, root), indent=2, sort_keys=True) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main())
