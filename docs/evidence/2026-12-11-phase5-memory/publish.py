#!/usr/bin/env python3
"""Publish the P5-11 window into its evidence directory (no Docker, safe to repeat).

  publish.py --evidence E --window WINDOWDIR --perf build/perf --manifest MANIFEST [--log LOGDIR] [--dry-run]

- every p5-11- attempt directory under --perf through `java/scripts/lab-run publish`: the attempts of the ledger to
  E/runs/<label>, any other to E/superseded/<label>;
- an attempt that was started and left no run record, whatever its place in the schedule: E/window/records/<label>.json
  with the runner's last output line. It stops nothing: every other attempt is still published;
- every JFR record of a passed attempt: E/derived/<label>/<service>.jfr.json.gz, `jfr print --json` of its
  native-memory events, bound to the stored record by SHA-256 (the driver has written most of them already);
- the window files: ledgers, events, host-yield and quiet-window summaries, window.json when present, and the manifest
  reduced to label and project.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile

WINDOW_FILES = ("attempts.jsonl", "invocations.jsonl", "events.jsonl", "hostyield-*.jsonl", "quiet-*.jsonl",
                "window.json")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def read_jsonl(path):
    path = pathlib.Path(path)
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.is_file() else []


def private_free(text, root):
    """The repository root to <repo>, the home directory to ~ (the records/ last line and the window files)."""
    for prefix in sorted({str(root), str(pathlib.Path(root).resolve())}, key=len, reverse=True):
        text = text.replace(prefix, "<repo>")
    return text.replace(str(pathlib.Path.home()), "~")


def derived_documents(root, evidence, label, directory, run, dry_run=False):
    jvmrec = load("p511_jvmrec_pub", pathlib.Path(root) / "java" / "perf" / "jvmrec.py")
    events = list(jvmrec.NATIVE_EVENTS)
    written = []
    for service, entry in sorted((run.get("jvm_records") or {}).items()):
        item = (entry or {}).get("jfr")
        if not item:
            continue
        source = directory / run.get("jvm_records_dir", "jvm") / item["file"]
        raw = gzip.decompress(source.read_bytes())
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            raise SystemExit(f"{label} {service}: the JFR record does not match run.json")
        target = pathlib.Path(evidence) / "derived" / label / f"{service}.jfr.json.gz"
        written.append(target)
        if dry_run or target.exists():
            continue
        with tempfile.TemporaryDirectory(prefix="p511-jfr-") as tmp:
            plain = pathlib.Path(tmp) / "record.jfr"
            plain.write_bytes(raw)
            document, version = jvmrec.jfr_print(plain, events=events)
        doc = {"tool_version": version, "events": events, "document": document,
               "record": {"file": item["file"], "sha256": item["sha256"], "gzip_sha256": item["gzip_sha256"]}}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(gzip.compress(json.dumps(doc, sort_keys=True).encode(), compresslevel=9, mtime=0))
    return written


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
    root = pathlib.Path(os.environ.get("P511_ROOT") or ".").resolve()
    evidence, perf, window = pathlib.Path(args.evidence), pathlib.Path(args.perf), pathlib.Path(args.window)
    if not pathlib.Path(args.manifest).is_file():
        raise SystemExit("the runner manifest is missing")
    counted = {row["label"] for row in read_jsonl(window / "attempts.jsonl")}
    published, failed = set(), False
    for directory in sorted(perf.glob("p5-11-*")):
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
        run = json.loads((directory / "run.json").read_text())
        if run.get("verdict") == "passed":
            derived_documents(root, evidence, label, directory, run)
    projects = {str(row.get("label")): row.get("project") for row in read_jsonl(args.manifest)
                if str(row.get("label", "")).startswith("p5-11-")}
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
