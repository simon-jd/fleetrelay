"""Diagnostic records. The trace has per-invocation events; timing has per-method aggregates."""
import gzip
import hashlib
import json
import re
import tempfile
from pathlib import Path

import jvmrec

EVENTS = ("jdk.MethodTrace", "jdk.MethodTiming")


def requested(options):
    return any(re.search(r'(?:^|[,: +])(?:jdk\.Method(?:Trace|Timing)[#=]|method-(?:trace|timing)=)', opt)
               for opt in (options or {}).values())


def diagnostic_cell(view, options):
    diagnostic = view.get("diagnostic", False)
    if type(diagnostic) is not bool:
        raise ValueError("diagnostic must be a JSON boolean")
    if requested(options) and not diagnostic:
        raise ValueError("method tracing requires a preregistered diagnostic cell")
    return diagnostic


def require_countable(run):
    if run.get("diagnostic", False) is not False or requested(run["overrides"].get("java_opts_append")):
        raise ValueError("diagnostic attempt in counted table")


def summary(document):
    lines = []
    for event in document["recording"]["events"]:
        kind = event["type"]
        if kind not in EVENTS:
            continue
        value = event["values"]
        method = value["method"]
        thread = value.get("eventThread")
        row = {"event": kind, "method": method["type"]["name"] + "::" + method["name"],
               "descriptor": method.get("descriptor"), "start": value["startTime"],
               "thread": None if thread is None else thread.get("javaName") or thread.get("osName"),
               "duration": value.get("duration")}
        if kind == "jdk.MethodTiming":
            row["timing"] = {k: v for k, v in value.items() if k not in
                             ("method", "eventThread", "stackTrace", "startTime", "duration")}
        lines.append(json.dumps(row, sort_keys=True))
    if not lines:
        raise jvmrec.RecordError("no method events emitted by the diagnostic runtime and filter")
    return "\n".join(lines) + "\n"


def read_recording(directory, entry):
    data = gzip.decompress((directory / entry["file"]).read_bytes())
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise jvmrec.RecordError("method recording SHA-256 differs")
    with tempfile.NamedTemporaryFile(suffix=".jfr") as raw:
        raw.write(data)
        raw.flush()
        doc, version = jvmrec.jfr_print(raw.name, EVENTS)
    return summary(doc), version


def collect(directory, records, options):
    for service, opt in options.items():
        if requested({service: opt}):
            entry = records[service]
            text, version = read_recording(directory, entry["jfr"])
            entry["method_summary"] = dict(jvmrec.store(text, directory / f"{service}-methods.jsonl.gz"),
                                           jfr_version=version)
