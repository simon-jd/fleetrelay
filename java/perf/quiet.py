"""Quiet-window classification and group voiding.

`classify` and `voided_groups` are pure. A check can load this file by path.
The public summary built from `public_row` has counts and a lock boolean, never a name or a path.
"""
import os
from datetime import datetime, timezone

PUBLIC_KEYS = (
    "utc",
    "lock_held",
    "foreign_frj_containers",
    "testcontainers",
    "foreign_builds",
    "foreign_ledger_lines",
    "hits",
)


def parse_utc(text):
    """UTC strings with a Z suffix, with or without seconds or microseconds."""
    raw = str(text).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    # YYYY-MM-DDTHH:MM+00:00 has the offset at index 16.
    if len(raw) >= 16 and raw[16] in "+-" and raw[13] == ":":
        raw = raw[:16] + ":00" + raw[16:]
    if "." in raw:
        left, right = raw.split(".", 1)
        tz_at = None
        for index, char in enumerate(right):
            if char in "+-" and index > 0:
                tz_at = index
                break
        if tz_at is None:
            frac, tz = right, "+00:00"
        else:
            frac, tz = right[:tz_at], right[tz_at:]
        raw = f"{left}.{(frac + '000000')[:6]}{tz}"
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_label_string(text):
    found = {}
    for part in str(text).split(","):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        found[key] = value
    return found


def container_labels(container):
    labels = container.get("labels")
    if labels is None:
        labels = container.get("Labels")
    if isinstance(labels, str):
        return parse_label_string(labels)
    if isinstance(labels, dict):
        return labels
    return {}


def container_name(container):
    name = container.get("name")
    if not name:
        name = container.get("Names") or ""
    if isinstance(name, list):
        name = name[0] if name else ""
    return str(name).lstrip("/")


def container_project(container):
    return container_labels(container).get("com.docker.compose.project") or ""


def container_running(container):
    status = str(container.get("status") or container.get("Status") or container.get("State") or "")
    if not status:
        return True
    lowered = status.lower()
    if lowered.startswith("exited") or lowered.startswith("created") or lowered.startswith("dead"):
        return False
    return True


def is_build_command(cmdline):
    """mvn/mvnw, java mentioning surefire or failsafe, go test, docker build, buildx build, compose build."""
    if not cmdline:
        return False
    words = [str(word) for word in cmdline]
    base = os.path.basename(words[0])
    if base in ("mvn", "mvnw"):
        return True
    if base == "java" or words[0].endswith("/java"):
        text = " ".join(words)
        if "surefire" in text or "failsafe" in text:
            return True
    if base == "go" and any(word == "test" for word in words[1:]):
        return True
    if base == "docker" or words[0].endswith("/docker"):
        args = words[1:]
        if args[:1] == ["build"]:
            return True
        if len(args) >= 2 and args[0] == "buildx" and "build" in args[1:]:
            return True
        if "compose" in args and "build" in args:
            return True
    return False


def in_checkouts(cwd, checkouts):
    """True when cwd starts with a checkout entry. The entry is a plain string prefix, not a path boundary."""
    cwd = str(cwd or "")
    for entry in checkouts or []:
        if entry and cwd.startswith(entry):
            return True
    return False


def manifest_views(manifest):
    labels = set()
    projects = set()
    runners = set()
    for row in manifest or []:
        if row.get("label") is not None:
            labels.add(str(row["label"]))
        if row.get("project"):
            projects.add(str(row["project"]))
        if row.get("pid") is not None and row.get("starttime") is not None:
            runners.add((int(row["pid"]), str(row["starttime"])))
    return labels, projects, runners


def descends_from_runner(pid, by_pid, runners):
    """True when pid or an ancestor matches a manifest runner's pid and starttime together.

    A reused pid whose starttime differs does not match.
    """
    seen = set()
    current = int(pid)
    while current and current not in seen:
        seen.add(current)
        proc = by_pid.get(current)
        if proc is None:
            return False
        if (current, str(proc.get("starttime", ""))) in runners:
            return True
        parent = proc.get("ppid")
        if parent is None:
            return False
        parent = int(parent)
        if parent <= 0:
            return False
        current = parent
    return False


def foreign_project(name, project, manifest_projects, prefix):
    """A running frj- container whose compose project is not in the manifest, or a project/name with the prefix."""
    if project and project in manifest_projects:
        return False
    if name.startswith("frj-") or project.startswith("frj-"):
        return True
    if prefix and (prefix in project or prefix in name):
        return True
    return False


def _processes_by_pid(processes):
    found = {}
    for proc in processes or []:
        if proc.get("pid") is None:
            continue
        found[int(proc["pid"])] = proc
    return found


def _normalize_containers(docker_ps):
    rows = []
    for item in docker_ps or []:
        if isinstance(item, str):
            import json
            item = json.loads(item)
        if container_running(item):
            rows.append(item)
    return rows


def _ledger_records(lines):
    import json
    records = []
    for line in lines or []:
        if isinstance(line, str):
            line = line.strip()
            if not line:
                continue
            records.append(json.loads(line))
        else:
            records.append(line)
    return records


def classify(sample_inputs, manifest, prefix, cfg):
    """Count quiet-window hits from one recorded sample.

    sample_inputs carries `docker_ps` (docker ps JSON objects or JSON lines), `processes`
    (pid, ppid, uid, cwd, cmdline, starttime), `ledger_lines` appended since the monitor
    started, `lock_held` and `uid`. `hits` is the sum of the five conditions.
    """
    labels, projects, runners = manifest_views(manifest)
    checkouts = (cfg or {}).get("checkouts") or []
    uid = sample_inputs.get("uid")
    lock_held = bool(sample_inputs.get("lock_held"))
    foreign_frj = []
    testcontainers = []
    for container in _normalize_containers(sample_inputs.get("docker_ps")):
        name = container_name(container)
        project = container_project(container)
        labels_map = container_labels(container)
        if "org.testcontainers" in labels_map:
            testcontainers.append({"name": name, "project": project})
        if foreign_project(name, project, projects, prefix):
            foreign_frj.append({"name": name, "project": project})
    by_pid = _processes_by_pid(sample_inputs.get("processes"))
    builds = []
    for proc in by_pid.values():
        if uid is not None and int(proc.get("uid", -1)) != int(uid):
            continue
        if not in_checkouts(proc.get("cwd") or "", checkouts):
            continue
        cmdline = proc.get("cmdline") or []
        if not is_build_command(cmdline):
            continue
        if descends_from_runner(proc["pid"], by_pid, runners):
            continue
        builds.append({
            "pid": int(proc["pid"]),
            "cwd": proc.get("cwd") or "",
            "cmdline": list(cmdline),
        })
    ledger_hits = []
    for record in _ledger_records(sample_inputs.get("ledger_lines")):
        label = record.get("label")
        if label is None:
            continue
        if str(label) in labels:
            continue
        ledger_hits.append({"label": str(label)})
    foreign_frj_n = len(foreign_frj)
    testcontainers_n = len(testcontainers)
    builds_n = len(builds)
    ledger_n = len(ledger_hits)
    hits = int(lock_held) + foreign_frj_n + testcontainers_n + builds_n + ledger_n
    return {
        "lock_held": lock_held,
        "foreign_frj_containers": foreign_frj_n,
        "testcontainers": testcontainers_n,
        "foreign_builds": builds_n,
        "foreign_ledger_lines": ledger_n,
        "hits": hits,
        "detail": {
            "foreign_frj": foreign_frj,
            "testcontainers": testcontainers,
            "foreign_builds": builds,
            "foreign_ledger_lines": ledger_hits,
        },
    }


def public_row(utc, classified):
    """The public summary row. It copies only the neutral fields."""
    return {
        "utc": utc,
        "lock_held": bool(classified["lock_held"]),
        "foreign_frj_containers": int(classified["foreign_frj_containers"]),
        "testcontainers": int(classified["testcontainers"]),
        "foreign_builds": int(classified["foreign_builds"]),
        "foreign_ledger_lines": int(classified["foreign_ledger_lines"]),
        "hits": int(classified["hits"]),
    }


def _infer_interval(times):
    """The sampling period: the median of gaps near the smallest positive gap.

    Large holes are not the period, so a gap can still be compared with 3 intervals.
    """
    ordered = sorted(times)
    gaps = []
    for left, right in zip(ordered, ordered[1:]):
        gap = (right - left).total_seconds()
        if gap > 0:
            gaps.append(gap)
    if not gaps:
        return None
    minimum = min(gaps)
    typical = sorted(gap for gap in gaps if gap <= minimum * 1.5)
    if not typical:
        typical = sorted(gaps)
    return typical[len(typical) // 2]


def voided_groups(summary_rows, groups):
    """Names of groups that contain a hit, a sample gap larger than 3 intervals, or no sample.

    `groups` are `{name, start, end}` UTC strings. The span is inclusive.
    """
    parsed = []
    for row in summary_rows or []:
        parsed.append((parse_utc(row["utc"]), int(row.get("hits") or 0)))
    parsed.sort(key=lambda item: item[0])
    interval = _infer_interval([moment for moment, _hits in parsed])
    voided = []
    for group in groups or []:
        start = parse_utc(group["start"])
        end = parse_utc(group["end"])
        inside = [(moment, hits) for moment, hits in parsed if start <= moment <= end]
        if not inside:
            voided.append(group["name"])
            continue
        if any(hits > 0 for _moment, hits in inside):
            voided.append(group["name"])
            continue
        if interval is not None and len(inside) >= 2:
            for left, right in zip(inside, inside[1:]):
                if (right[0] - left[0]).total_seconds() > 3 * interval:
                    voided.append(group["name"])
                    break
    return voided
