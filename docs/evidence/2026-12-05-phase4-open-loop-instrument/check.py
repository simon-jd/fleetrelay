"""Check a published loadgen self-test directory.

Locate every file from this module's path, so ``python3 -B check.py`` works from any
working directory after this file is copied next to ``checker.py``, ``plan.json`` and
``jar.json``. ``tables.render`` is the only writer of ``README.md``.
"""

from __future__ import annotations

import gzip
import importlib.util
import json
import os
import re
import sys
from pathlib import Path


class tables:
    @staticmethod
    def render(model: dict) -> str:
        lines = [
            "# Loadgen self-test",
            "",
            f"plan {model.get('plan_sha256', '')}",
            f"jar {model.get('jar_sha256', '')}",
            f"fingerprint {model.get('fingerprint', '')}",
            "",
            "Instrument checks at low rates, not service results. Each attempt directory holds the raw files:",
            "run.json (git SHA, git status, code fingerprint, image ids, cpusets and limits, the stack overrides,",
            "the exact loadgen argv and CPU pin, the cause of a failure), host-state-before.txt and",
            "host-state-after.txt (machine, CPU topology, load), samplers/ (the stack's cgroup, host and",
            "PostgreSQL samplers) and loadgen/ (summary.json, the HdrHistogram interval logs, cpu.csv, conn.csv,",
            "gc.log, loadgen.log and check.json) and services/ (events.jsonl: the oom, kill, die, start and restart",
            "events of the attempt's service containers while the loadgen ran; state.json: each container's restart",
            "count and OOM flag afterwards). jar.json records the JDK and every jar's SHA-256, images.json the image",
            "builds. check.py recomputes every figure and verdict below from those files. The instrument column is",
            "within or beyond for a run that reached its measured window, not_reached for one that ended before it,",
            "beyond for one that reached it without writing summary.json, and unknown when nothing dates the window.",
            "",
            "## Plan",
            "",
            "| cell | mode | sessions | rate | warmup_s | steady_s | duration_s | timeout_ms | clients | rest_read | gateway_mem_limit_mib |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for row in model.get("plan_rows") or []:
            lines.append(
                "| {cell} | {mode} | {sessions} | {rate} | {warmup_s} | {steady_s} | {duration_s} | {timeout_ms} | {clients} | {rest_read} | {gateway_mem_limit_mib} |".format(
                    **row
                )
            )
        lines += [
            "",
            "## Attempts",
            "",
            "| label | side | device_side | cell | start | result | cause | instrument | service events |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for row in model.get("attempts") or []:
            lines.append(
                "| {label} | {side} | {device_side} | {cell} | {start} | {listed} | {cause} | {instrument} | {services} |".format(
                    **row
                )
            )
        lines += [
            "",
            "## Superseded attempts",
            "",
            "Attempts made on earlier code. They are published and listed here, and they are not counted.",
            "",
            "| label | side | cell | start | result | cause | fingerprint |",
            "| --- | --- | --- | --- | --- | --- | --- |",
        ]
        for row in model.get("superseded") or []:
            lines.append(
                "| {label} | {side} | {cell} | {start} | {listed} | {cause} | {fingerprint} |".format(**row)
            )
        lines += ["", "## Levels", ""]
        for row in model.get("levels") or []:
            lines.append(f"{row['cell']}: {row['phrase']}")
        lines += ["", "## Figures", ""]
        for row in model.get("figures") or []:
            lines.append(f"{row['label']} {row['kind']} {row['text']}")
        lines.append("")
        return "\n".join(lines) + "\n"


def evidence_root() -> Path:
    return Path(__file__).resolve().parent


def load_checker():
    here = evidence_root()
    sibling = here / "checker.py"
    packaged = here.parent / "check" / "checker.py"
    path = sibling if sibling.is_file() else packaged
    spec = importlib.util.spec_from_file_location("frj_evidence_checker", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"checker.py is not available beside {here}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CHECKED_IMAGE_SERVICES = (
    "control-api",
    "gateway-a",
    "gateway-b",
    "dispatcher",
    "device-1",
    "device-2",
    "device-3",
    "device-4",
)


def absolute_path_value(value) -> bool:
    """True when any JSON value is an absolute path."""
    if isinstance(value, str):
        return os.path.isabs(value)
    if isinstance(value, dict):
        return any(absolute_path_value(item) for item in value.values())
    if isinstance(value, list):
        return any(absolute_path_value(item) for item in value)
    return False


def _images_key(service: str, side: str) -> tuple[str, str]:
    if service in ("device-1", "device-2", "device-3", "device-4"):
        return ("device-sim", "go")
    if service in ("gateway-a", "gateway-b"):
        return ("stream-gateway", side)
    return (service, side)


def _images_index(data) -> dict[tuple[str, str], dict]:
    index: dict[tuple[str, str], dict] = {}
    if not isinstance(data, list):
        return index
    for rec in data:
        if isinstance(rec, dict) and isinstance(rec.get("service"), str) and isinstance(rec.get("side"), str):
            index[(rec["service"], rec["side"])] = rec
    return index


def _sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _compressed_or_archive(data: bytes) -> bool:
    if data.startswith(b"\x1f\x8b"):
        return True
    if data.startswith(b"\xfd7zXZ\x00"):
        return True
    if data.startswith(b"BZh"):
        return True
    if data.startswith(b"\x28\xb5\x2f\xfd"):
        return True
    if data.startswith((b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")):
        return True
    if data.startswith(b"7z\xbc\xaf\x27\x1c"):
        return True
    if len(data) >= 262 and data[257:262] == b"ustar":
        return True
    return False


def _magic_problem(path: Path, shown: str) -> str | None:
    data = path.read_bytes()
    if data.startswith(b"\x1f\x8b"):
        try:
            inner = gzip.decompress(data)
        except (OSError, EOFError, gzip.BadGzipFile):
            return f"{shown}: gzip cannot be read"
        if _compressed_or_archive(inner):
            return f"{shown}: gzip of compressed content"
        return None
    if _compressed_or_archive(data):
        return f"{shown}: compressed or archive content"
    return None


def _walk_problems(root: Path) -> list[str]:
    problems = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        for name in list(dirnames) + list(filenames):
            path = here / name
            shown = str(path.relative_to(root))
            if path.is_symlink():
                problems.append(f"symlink: {shown}")
                if name in dirnames:
                    dirnames.remove(name)
                continue
            if path.is_file():
                found = _magic_problem(path, shown)
                if found:
                    problems.append(found)
    return problems


def _cause(record: dict) -> str:
    cause = record.get("cause")
    if isinstance(cause, str) and cause.strip():
        return cause.strip()
    failure = record.get("failure")
    if isinstance(failure, dict):
        error = failure.get("error")
        if isinstance(error, str) and error.strip():
            return error.strip()
    return ""


def _listed(record: dict) -> str:
    if record.get("void") is True:
        return "void"
    verdict = record.get("verdict")
    if verdict in ("passed", "failed"):
        return verdict
    return str(verdict or "missing")


def _jar_sha(record: dict):
    jar = record.get("jar")
    if isinstance(jar, dict):
        return jar.get("jar_sha256")
    return None


def _loadgen_dir(attempt: Path) -> Path:
    nested = attempt / "loadgen"
    if (nested / "summary.json").is_file():
        return nested
    return attempt


def _attempts(root: Path) -> list[tuple[Path, dict]]:
    found = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [name for name in dirnames if name != "superseded" and not (Path(dirpath) / name).is_symlink()]
        if "run.json" not in filenames:
            continue
        path = Path(dirpath)
        if path.resolve() == root.resolve():
            continue
        try:
            record = json.loads((path / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            found.append((path, {"_error": str(exc)}))
            continue
        found.append((path, record))
    return found


def _superseded(root: Path) -> list[tuple[Path, dict]]:
    """Every run.json below ``superseded/``."""
    found = []
    base = root / "superseded"
    if not base.is_dir() or base.is_symlink():
        return found
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = [name for name in dirnames if not (Path(dirpath) / name).is_symlink()]
        if "run.json" not in filenames:
            continue
        path = Path(dirpath)
        try:
            record = json.loads((path / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            found.append((path, {"_error": str(exc)}))
            continue
        found.append((path, record))
    return found


def _blank(value) -> str:
    if value is None or value == "":
        return ""
    return str(value)


def _plan_rows(plan: dict) -> list[dict]:
    rows = []
    for cell in plan.get("cells") or []:
        rows.append(
            {
                "cell": _blank(cell.get("name")),
                "mode": _blank(cell.get("mode")),
                "sessions": _blank(cell.get("sessions")),
                "rate": _blank(cell.get("rate")),
                "warmup_s": _blank(cell.get("warmup_seconds")),
                "steady_s": _blank(cell.get("steady_seconds")),
                "duration_s": _blank(cell.get("duration_seconds")),
                "timeout_ms": _blank(cell.get("timeout_ms")),
                "clients": _blank(cell.get("clients")),
                "rest_read": "true" if cell.get("rest_read") else "",
                "gateway_mem_limit_mib": _blank(cell.get("gateway_mem_limit_mib")),
            }
        )
    return rows


def _cell_definition(plan: dict, side: str, cell: str):
    """The plan cell named ``cell`` for ``side``, or None."""
    for item in plan.get("cells") or []:
        if str(item.get("name") or "").replace("{side}", side) == cell:
            return item
    return None


def _figure(checker, loadgen: Path, summary: dict) -> tuple[str, str]:
    mode = summary.get("mode")
    if mode == "rest-throughput":
        intervals = checker.read_hlog(loadgen / "rest.hlog")
        merged = None
        elapsed = 0.0
        for interval in intervals:
            merged = interval.histogram if merged is None else merged.add(interval.histogram)
            elapsed = max(elapsed, interval.start_sec + interval.length_sec)
        got = checker.figures(merged if merged is not None else checker.Histogram(1, 60_000_000, 3))
        count = int(got["count"] or 0)
        rps = (count / elapsed) if elapsed > 0 else 0.0
        return "rest", f"requests_per_second={rps:.6f} p50={got['p50']} count={count} elapsed_seconds={elapsed:.6f}"
    if mode == "idle":
        devices = (summary.get("parameters") or {}).get("devices")
        return "idle", f"sessions={devices}"
    warmup = int((summary.get("parameters") or {}).get("warmup_seconds"))
    intervals = checker.read_hlog(loadgen / "receipt.hlog")
    histogram = checker.merge_window(intervals, warmup, steady=True)
    got = checker.figures(histogram)
    return "open", f"steady_receipt_count={got['count']} steady_receipt_p99={got['p99']}"


def _phrase(listed: str, cause: str, instrument: str) -> str:
    if listed == "void":
        return f"void: {cause}"
    if listed != "passed":
        return f"failed: {cause}"
    if instrument == "beyond":
        return "beyond the instrument"
    return "within"


def _cell_in_line(cell: str, line: str) -> bool:
    return re.search(rf"(?<![0-9]){re.escape(cell)}(?![0-9])", line) is not None


def inspect(evidence) -> tuple[list[str], dict]:
    root = Path(evidence)
    problems = _walk_problems(root)
    checker_path = root / "checker.py"
    plan_path = root / "plan.json"
    jar_path = root / "jar.json"
    checker_sha = ""
    plan_sha = ""
    jar_sha = ""
    plan = {"sides": [], "cells": []}
    if not checker_path.is_file():
        problems.append("checker.py: missing")
    else:
        checker_sha = _sha256(checker_path)
    if not plan_path.is_file():
        problems.append("plan.json: missing")
    else:
        plan_bytes = plan_path.read_bytes()
        plan_sha = _sha256(plan_path)
        try:
            plan = json.loads(plan_bytes)
        except json.JSONDecodeError as exc:
            problems.append(f"plan.json: {exc}")
    if not jar_path.is_file():
        problems.append("jar.json: missing")
    else:
        try:
            jar_doc = json.loads(jar_path.read_text(encoding="utf-8"))
            jar_sha = str(jar_doc.get("jar_sha256") or "")
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"jar.json: {exc}")
    try:
        checker = load_checker()
    except Exception as exc:
        problems.append(f"checker.py: {exc}")
        checker = None

    images_path = root / "images.json"
    images_sha = ""
    images_index: dict[tuple[str, str], dict] = {}
    images_ready = False
    if not images_path.is_file():
        problems.append("images.json: missing")
    else:
        try:
            images_bytes = images_path.read_bytes()
            images_doc = json.loads(images_bytes)
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"images.json: {exc}")
        else:
            images_sha = _sha256(images_path)
            images_ready = True
            if absolute_path_value(images_doc):
                problems.append("images.json: absolute path")
            if not isinstance(images_doc, list):
                problems.append("images.json: must be a list")
                images_ready = False
            else:
                images_index = _images_index(images_doc)

    attempts = []
    by_cell: dict[tuple[str, str], list[dict]] = {}
    fingerprints = []
    jar_shas = []
    images_by_side: dict[str, list[tuple[str, str]]] = {}
    for path, record in _attempts(root):
        label = str(record.get("label") or path.name)
        if record.get("_error"):
            problems.append(f"{label}: run.json {record['_error']}")
            continue
        if not label.startswith("p4-3-"):
            problems.append(f"{label}: label does not start with p4-3-")
        parameters = record.get("parameters") if isinstance(record.get("parameters"), dict) else {}
        side = str(parameters.get("side") or "")
        cell = str(parameters.get("cell") or "")
        listed = _listed(record)
        cause = _cause(record)
        verdict = record.get("verdict")
        if verdict not in ("passed", "failed"):
            problems.append(f"{label}: verdict {verdict} is not passed or failed")
        if listed in ("failed", "void") and not cause:
            problems.append(f"{label}: failed attempt has no cause")
        recorded_checker = record.get("checker_sha256")
        if checker_sha and recorded_checker != checker_sha:
            problems.append(f"{label}: checker_sha256 does not match checker.py")
        recorded_plan = record.get("plan_sha256")
        if plan_sha and recorded_plan != plan_sha:
            problems.append(f"{label}: plan_sha256 does not match plan.json")
        recorded_jar = _jar_sha(record)
        jar_shas.append(recorded_jar)
        if jar_sha and recorded_jar != jar_sha:
            problems.append(f"{label}: jar sha256 does not match jar.json")
        fingerprint = record.get("fingerprint")
        fingerprints.append(fingerprint)
        image_ids = record.get("image_ids") if isinstance(record.get("image_ids"), dict) else None
        cell_def = _cell_definition(plan, side, cell)
        # Every attempt carries the images.json it used (published form). A plan-cell attempt must also use the
        # top-level images.json and the same image ids as its side; an attempt outside the plan (a diagnostic run)
        # is checked against its own copy only and does not count toward a level.
        own_images = path / "images.json"
        own_index: dict[tuple[str, str], dict] = {}
        if not own_images.is_file():
            problems.append(f"{label}: images.json is missing from the attempt")
        else:
            if _sha256(own_images) != record.get("images_sha256"):
                problems.append(f"{label}: the attempt's images.json does not match its images_sha256")
            try:
                own_index = _images_index(json.loads(own_images.read_bytes()))
            except (OSError, json.JSONDecodeError) as exc:
                problems.append(f"{label}: the attempt's images.json: {exc}")
        if not isinstance(image_ids, dict):
            problems.append(f"{label}: image_ids is missing")
            image_key = ""
        else:
            image_key = json.dumps(image_ids, sort_keys=True, separators=(",", ":"))
            if cell_def is not None:
                images_by_side.setdefault(side, []).append((label, image_key))
        if cell_def is not None and images_ready:
            if record.get("images_sha256") != images_sha:
                problems.append(f"{label}: images_sha256 does not match images.json")
        reference = images_index if cell_def is not None else own_index
        if isinstance(image_ids, dict) and (images_ready or cell_def is None):
            name = "images.json" if cell_def is not None else "the attempt's images.json"
            for service in CHECKED_IMAGE_SERVICES:
                expected = reference.get(_images_key(service, side), {}).get("image_id")
                if image_ids.get(service) != expected:
                    problems.append(f"{label}: {service} image_id does not match {name}")
        if cell_def is not None:
            overrides = record.get("overrides") if isinstance(record.get("overrides"), dict) else {}
            if overrides.get("gateway_mem_limit_mib") != cell_def.get("gateway_mem_limit_mib"):
                problems.append(
                    f"{label}: gateway_mem_limit_mib {overrides.get('gateway_mem_limit_mib')} is not the plan's "
                    f"{cell_def.get('gateway_mem_limit_mib')}"
                )
        instrument = str(record.get("instrument_verdict") or "")
        if instrument not in ("within", "beyond", "not_reached", "unknown"):
            problems.append(f"{label}: instrument_verdict {instrument} is not within, beyond, not_reached or unknown")
        services_note = ""
        if checker is not None:
            try:
                events, state = checker.read_service_files(path / "services")
                observed = checker.service_summary(events, state)
            except ValueError as exc:
                problems.append(f"{label}: {exc}")
            else:
                services_note = checker.service_note(observed)
                if record.get("services_observed") != observed:
                    problems.append(f"{label}: services_observed does not match services/")
            nested = path / "loadgen"
            try:
                state, state_note = checker.measured_window_state(nested if nested.is_dir() else path)
            except Exception as exc:
                state, state_note = "unknown", str(exc)
            if state == "not_reached" and instrument != "not_reached":
                problems.append(f"{label}: the run ended before its measured window but instrument_verdict is {instrument}")
            elif state in ("reached", "reached_unsealed") and instrument in ("not_reached", "unknown"):
                problems.append(f"{label}: instrument_verdict is {instrument} but the run reached its measured window")
            elif state == "reached_unsealed" and instrument != "beyond":
                problems.append(f"{label}: {state_note} but instrument_verdict is {instrument}, not beyond")
            elif state == "unknown" and instrument != "unknown":
                problems.append(f"{label}: {state_note} but instrument_verdict is {instrument}")
        row = {
            "label": label,
            "side": side,
            "device_side": str(record.get("device_side") or ""),
            "cell": cell,
            "start": str(record.get("start") or ""),
            "listed": listed,
            "cause": cause,
            "instrument": instrument,
            "services": services_note,
            "path": path,
            "record": record,
        }
        attempts.append(row)
        if side and cell:
            by_cell.setdefault((side, cell), []).append(row)

        if listed != "passed" or checker is None:
            continue
        loadgen = _loadgen_dir(path)
        try:
            summary = checker.load_summary(loadgen)
        except Exception as exc:
            problems.append(f"{label}: summary.json: {exc}")
            continue
        mode = summary.get("mode")
        try:
            result = checker.check_result(loadgen)
        except Exception as exc:
            problems.append(f"{label}: check_result: {exc}")
            result = None
        if result is not None and result.problems:
            problems.append(f"{label}: check_result problems: {result.problems[0]}")
        if mode == "rest-throughput":
            try:
                rest_problems = checker.check_rest(loadgen, summary)
            except Exception as exc:
                rest_problems = [str(exc)]
            if rest_problems:
                problems.append(f"{label}: {rest_problems[0]}")
        elif mode in ("open-loop", "idle", None):
            try:
                conn = checker.check_connection_file(loadgen, summary)
            except Exception as exc:
                conn = [str(exc)]
            if conn:
                problems.append(f"{label}: {conn[0]}")
            try:
                clocks = checker.check_clocks(summary)
            except Exception as exc:
                clocks = [str(exc)]
            if clocks:
                problems.append(f"{label}: {clocks[0]}")
        recomputed = "within"
        if result is not None and result.beyond_instrument:
            recomputed = "beyond"
        if instrument != recomputed:
            problems.append(f"{label}: instrument_verdict is {instrument}, recomputed {recomputed}")

    distinct_jars = {item for item in jar_shas if item}
    if len(distinct_jars) > 1:
        problems.append("jar sha256 differs across attempts")
    distinct_fp = {item for item in fingerprints if item}
    if len(distinct_fp) > 1:
        problems.append("fingerprint differs across attempts")
    if any(item is None or item == "" for item in fingerprints):
        problems.append("fingerprint is missing from an attempt")
    for side, pairs in images_by_side.items():
        keys = {key for _label, key in pairs}
        if len(keys) > 1:
            problems.append(f"image id differs within side {side}")

    counted_fp = sorted(distinct_fp)[0] if len(distinct_fp) == 1 else ""
    superseded_rows = []
    for path, record in _superseded(root):
        label = str(record.get("label") or path.name)
        if record.get("_error"):
            problems.append(f"superseded {label}: run.json {record['_error']}")
            continue
        if not label.startswith("p4-3-"):
            problems.append(f"superseded {label}: label does not start with p4-3-")
        parameters = record.get("parameters") if isinstance(record.get("parameters"), dict) else {}
        listed = _listed(record)
        cause = _cause(record)
        if record.get("verdict") not in ("passed", "failed"):
            problems.append(f"superseded {label}: verdict {record.get('verdict')} is not passed or failed")
        if listed in ("failed", "void") and not cause:
            problems.append(f"superseded {label}: failed attempt has no cause")
        fingerprint = record.get("fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            fingerprint = ""
        elif counted_fp and fingerprint == counted_fp:
            problems.append(f"superseded {label}: records the counted fingerprint; it belongs under runs/")
        superseded_rows.append(
            {
                "label": label,
                "side": str(parameters.get("side") or ""),
                "cell": str(parameters.get("cell") or ""),
                "start": str(record.get("start") or ""),
                "listed": listed,
                "cause": cause,
                "fingerprint": fingerprint[:12],
            }
        )
    superseded_rows.sort(key=lambda item: (item["start"], item["label"]))

    levels = []
    for side in plan.get("sides") or []:
        for cell in plan.get("cells") or []:
            name = str(cell.get("name") or "").replace("{side}", side)
            rows = by_cell.get((side, name), [])
            if not rows:
                problems.append(f"missing latest attempt for {name}")
                levels.append(
                    {
                        "cell": name,
                        "label": "",
                        "listed": "missing",
                        "phrase": "failed: missing",
                    }
                )
                continue
            latest = max(rows, key=lambda item: item["start"])
            phrase = _phrase(latest["listed"], latest["cause"], latest["instrument"])
            levels.append(
                {
                    "cell": name,
                    "label": latest["label"],
                    "listed": latest["listed"],
                    "phrase": phrase,
                }
            )

    figures = []
    if checker is not None:
        for row in attempts:
            if row["listed"] != "passed":
                continue
            loadgen = _loadgen_dir(row["path"])
            try:
                summary = checker.load_summary(loadgen)
                kind, text = _figure(checker, loadgen, summary)
            except Exception:
                continue
            figures.append({"label": row["label"], "kind": kind, "text": text})
    figures.sort(key=lambda item: item["label"])
    attempt_rows = [
        {
            "label": row["label"],
            "side": row["side"],
            "device_side": row["device_side"],
            "cell": row["cell"],
            "start": row["start"],
            "listed": row["listed"],
            "cause": row["cause"],
            "instrument": row["instrument"],
            "services": row["services"],
        }
        for row in sorted(attempts, key=lambda item: (item["start"], item["label"]))
    ]
    model = {
        "plan_sha256": plan_sha,
        "jar_sha256": jar_sha,
        "fingerprint": sorted(distinct_fp)[0] if len(distinct_fp) == 1 else "",
        "plan_rows": _plan_rows(plan),
        "attempts": attempt_rows,
        "superseded": superseded_rows,
        "levels": levels,
        "figures": figures,
    }
    readme_path = root / "README.md"
    if readme_path.is_file():
        text = readme_path.read_text(encoding="utf-8")
        for level in levels:
            if level["listed"] == "passed":
                continue
            # Only the level line ("<cell>: <phrase>"). An attempt row may say "within" in its instrument column
            # for a failed attempt, and a superseded row may hold an earlier passed attempt of the same cell.
            for line in text.splitlines():
                if line.startswith(f"{level['cell']}: ") and re.search(r"\bwithin\b", line):
                    problems.append(
                        f"{level['cell']}: latest attempt is {level['listed']} but README says within"
                    )
                    break
    else:
        problems.append("README.md: missing")
    return problems, model


def check(evidence) -> list[str]:
    problems, model = inspect(evidence)
    path = Path(evidence) / "README.md"
    if path.is_file():
        rendered = tables.render(model).encode("utf-8")
        if path.read_bytes() != rendered:
            problems.append("README.md does not match tables.render")
    return problems


def main(argv: list[str] | None = None) -> int:
    _ = argv
    problems = check(evidence_root())
    for problem in problems:
        print(problem)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
