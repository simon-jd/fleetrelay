#!/usr/bin/env python3
"""Recompute the image-variant proof from this evidence directory (acceptance 4).

    python3 -B check.py              check the published proof
    python3 -B check.py --selftest   negative and positive controls on synthetic inputs

Standard library only; it does not import the java/ tree. run_proof.py imports the plan constants, `coverage` and the
file rules from here.

Layout (written by run_proof.py). The current attempt is at the top level, earlier attempts under
superseded/attempt-<n>/ with the same layout:

    proof.json                 every attempt of the self-test: n, dir, start, end, fingerprint, git_sha, base_sha,
                               outcome, and for each attempt its image sets and runs
    tags.json                  the tag ledger across all attempts (one entry per tag an images-tool call built)
    index.json                 SHA-256 of every file except index.json and the three scripts
    images/<set>/              images.json, build logs, app-classes-<12>.txt.gz, inspect-<service>.json
    default/                   the default-image pair (default_unchanged.py)
    runs/<label>/              published perf, startup and lab-run attempts; a perf attempt holds p52/<container>/
                               (pid.txt, cmdline.txt, maps.txt, jvm.log.gz, ls.txt, cache-sha256.txt,
                               train-flags.txt, train-jvm-<pid>.log.gz, image.txt) written by run_proof.py's measure
                               callback
    mismatch/                  mismatch.json and the four outputs (5.4)
    classver-java21.json       class files above major 65 in the Java 21 image (must be empty)
    archive-coverage.json      application classes loaded from the archive, per run and container (5.3a)

Checks: file rules (no symlink, no executable bit, no jar, gzip only and one level, no other archive format, every
file listed in index.json with its SHA-256); tags.json (AM3: each entry against its own fingerprint and base SHA; the
current attempt's entries agree with proof.json and with every images.json record); per image record: runtime
feature, cache listing, archive digest against the running container; java21/java25 same app digests, class versions
clean; per perf container: the JVM process, the flags-file line rule (warning and error counts reported), the epoll
library (maps, /app/native, the JVM's os line), native access (an AOT cache records ALL-UNNAMED with no
mismatch; any mismatch belongs to the JDK's default archive, AM5 notes in P5-2.md), the archive mapped and used,
the coverage row recomputed exactly
(0 archived application classes without an archive), the five archive-relevant flags of the training equal to the
run's, the archive option in the run's flags, ThreadStackSize 384 for opts, the image JAVA_TOOL_OPTIONS only
appended to; startup: a Java repetition became ready on the variant image; mismatch exit codes; lab-run: passed, the
eight scenarios, both gateways Java, exactly one variant build (the Java stream-gateway with the family's
arguments), both gateway ids equal to it, the default rebuilt. The attempt's runs are exactly one of each planned
perf family, startup pair and lab family; an unknown kind is a problem; every built variant image whose service a
perf container runs was checked in a perf run of its family.
"""
import gzip
import hashlib
import json
import pathlib
import re
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = ("check.py", "default_unchanged.py", "run_proof.py")
SERVICES = ("control-api", "stream-gateway", "dispatcher", "device-sim")
CONTAINER_SERVICE = {"control-api": "control-api", "gateway-a": "stream-gateway", "gateway-b": "stream-gateway",
                     "dispatcher": "dispatcher", "device-1": "device-sim", "device-2": "device-sim",
                     "device-3": "device-sim", "device-4": "device-sim"}
CACHE_FILE = {"cds": "app.jsa", "aot": "app.aot"}
CACHE_FLAG = {"cds": "SharedArchiveFile", "aot": "AOTCache"}
RELEASE_21 = "-Dmaven.compiler.release=21 -Djava.version=21"
RELEASE = "MAVEN_ARGS=" + RELEASE_21
VARIANTS = (
    ("cds", ("control-api", "stream-gateway", "dispatcher", "device-sim"), ("JVM_CACHE=cds",)),
    ("aot", ("control-api", "stream-gateway", "dispatcher", "device-sim"), ("JVM_CACHE=aot",)),
    ("java21", ("stream-gateway",), ("RUNTIME_JAVA_VERSION=21", RELEASE)),
    ("java25", ("stream-gateway",), ("RUNTIME_JAVA_VERSION=25", RELEASE)),
    ("opts", ("stream-gateway",), ("JVM_EXTRA_OPTS=-Xss384k",)),
)
STARTUP_SERVICES = {"cds": ("control-api", "gateway-a", "dispatcher"),
                    "aot": ("control-api", "gateway-a", "dispatcher"),
                    "java21": ("gateway-a",), "java25": ("gateway-a",), "opts": ("gateway-a",)}
LAB_FAMILIES = {"cds": ("JVM_CACHE=cds",), "aot": ("JVM_CACHE=aot",), "java21": ("RUNTIME_JAVA_VERSION=21", RELEASE)}
PERF_FAMILIES = ("plain", "cds", "aot", "java21", "java25", "opts")
LAB_ARGS = {"cds": {"JVM_CACHE": "cds"}, "aot": {"JVM_CACHE": "aot"},
            "java21": {"MAVEN_ARGS": RELEASE_21, "RUNTIME_JAVA_VERSION": "21"}}
LAB_SCENARIOS = (
    "container_deployment_and_idempotency", "simulator_crash_after_persist_before_ack",
    "gateway_sigkill_accepted_command_recovery", "redis_pause_and_recovery",
    "postgres_sigkill_committed_command_recovery", "live_prometheus_and_grafana_provisioning",
    "logical_backup_restore", "live_dispatcher_down_alert",
)
LAB_SERVICES = ("control-api", "gateway-a", "gateway-b", "dispatcher", "device-sim")
LAB_VARIANT_IMAGE = "fleetrelay-java-stream-gateway:candidate"
TRAIN_FLAGS = ("UseSerialGC", "UseG1GC", "UseCompressedOops", "UseCompressedClassPointers", "ObjectAlignmentInBytes")
GENERATED_SOURCES = ("__dynamic_proxy__", "__JVM_LookupDefineClass__", "__JVM_DefineClass__")
CDS_AOT_LINE = re.compile(r"^\[[0-9.]+s\]\[(warning|error)\s*\]\[(cds|aot)(,[a-z]+)*\s*\] ")
CLASS_LOAD_TAG = re.compile(r"\[class,load\s*\]")
CLASS_LOAD = re.compile(r"\[class,load\s*\] (?P<name>\S+) source: (?P<source>.+)$")
EPOLL = "libnetty_transport_native_epoll"
ZIP, XZ, BZ2, ZSTD, SEVENZ = b"PK\x03\x04", b"\xfd7zXZ\x00", b"BZh", b"\x28\xb5\x2f\xfd", b"7z\xbc\xaf\x27\x1c"


class Problems(list):
    def need(self, condition, message):
        if not condition:
            self.append(message)
        return bool(condition)


# --- file rules ----------------------------------------------------------------------------------------------------

def _is_tar(data):
    return len(data) > 262 and data[257:262] == b"ustar"


def _archive_kind(data):
    for magic, name in ((ZIP, "zip"), (XZ, "xz"), (BZ2, "bzip2"), (ZSTD, "zstd"), (SEVENZ, "7z")):
        if data.startswith(magic):
            return name
    return "tar" if _is_tar(data) else None


def file_rules(root, problems):
    """No symlink, no executable bit, no jar, gzip only and one level, no other archive format."""
    root = pathlib.Path(root)
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            problems.append(f"{rel}: symbolic link")
            continue
        if not path.is_file():
            continue
        if path.stat().st_mode & 0o111:
            problems.append(f"{rel}: executable bit")
        if path.name.endswith(".jar"):
            problems.append(f"{rel}: jar")
        data = path.read_bytes()
        if data[:2] == b"\x1f\x8b":
            try:
                inner = gzip.decompress(data)
            except (OSError, EOFError) as exc:
                problems.append(f"{rel}: broken gzip ({exc})")
                continue
            if inner[:2] == b"\x1f\x8b" or _archive_kind(inner):
                problems.append(f"{rel}: compressed twice or an archive inside gzip")
        elif _archive_kind(data):
            problems.append(f"{rel}: {_archive_kind(data)} is not allowed (gzip only)")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_path(path):
    return sha256_bytes(pathlib.Path(path).read_bytes())


def index_rule(root, problems):
    """index.json lists every file but itself and the scripts, each with its SHA-256."""
    root = pathlib.Path(root)
    try:
        listed = json.loads((root / "index.json").read_text())["files"]
    except (OSError, ValueError, KeyError) as exc:
        problems.append(f"index.json unreadable: {exc}")
        return
    present = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file() and not p.is_symlink()}
    present -= set(SCRIPTS) | {"index.json"}
    present = {p for p in present if "__pycache__" not in p.split("/")}
    for rel in sorted(present - set(listed)):
        problems.append(f"{rel}: not listed in index.json")
    for rel in sorted(set(listed) - present):
        problems.append(f"{rel}: listed in index.json but missing")
    for rel in sorted(present & set(listed)):
        if sha256_path(root / rel) != listed[rel]:
            problems.append(f"{rel}: SHA-256 differs from index.json")


def build_index(root):
    root = pathlib.Path(root)
    files = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if not path.is_file() or path.is_symlink() or rel in SCRIPTS or rel == "index.json":
            continue
        if "__pycache__" in rel.split("/"):
            continue
        files[rel] = sha256_path(path)
    return {"files": files}


# --- flags files (design 2.4) ----------------------------------------------------------------------------------

def parse_flags_final(text):
    """{name: value text} of PrintFlagsFinal lines (a line with = and a {...} origin group). Unlike perfkit's parser,
    a flag with an empty value (an unset ccstr such as AOTCache) is kept, with the value "": it is a PrintFlagsFinal
    line, and its presence tells a JDK 25 runtime from a JDK 21 one."""
    found = {}
    for line in text.splitlines():
        if "=" not in line or "{" not in line:
            continue
        left, _, right = line.partition("=")
        tokens = left.split()
        if len(tokens) < 2 or not tokens[-1][:1].isalpha():
            continue
        if not re.search(r"\{[^{}]*\}\s*$", right):
            continue
        found[tokens[-1]] = re.sub(r"(\s*\{[^{}]*\})+\s*$", "", right).strip()
    return found


def flags_lines(text):
    """(warnings, errors) of a PrintFlagsFinal file; ValueError for a line the 2.4 rule does not allow."""
    warnings = errors = 0
    for line in text.splitlines():
        if line == "[Global flags]" or line.strip() == "":
            continue
        if CDS_AOT_LINE.match(line):
            if re.match(r"^\[[0-9.]+s\]\[warning", line):
                warnings += 1
            else:
                errors += 1
            continue
        if parse_flags_final(line):
            continue
        raise ValueError(f"line not allowed in a PrintFlagsFinal file: {line[:120]!r}")
    return warnings, errors


# --- cache listing (design 1.3) -----------------------------------------------------------------------------------

def check_cache_listing(kind, listing, problems, where):
    uid = str(listing.get("uid"))
    lines = list(listing.get("lines") or [])
    problems.need(uid == "100", f"{where}: image user uid {uid}, expected 100")
    if kind == "none":
        problems.need(lines == [], f"{where}: a cache listing on an image without a cache")
        return
    stats = [l for l in lines if not l.startswith("read ")]
    reads = [l for l in lines if l.startswith("read ")]
    if not problems.need(stats and stats[0] == "755 0:0 directory /app/cache",
                         f"{where}: /app/cache is not a root-owned 0755 directory"):
        return
    names = []
    for line in stats[1:]:
        found = re.fullmatch(r"444 0:0 regular file /app/cache/([^/]+)", line)
        if not problems.need(found, f"{where}: {line!r} is not a root-owned 0444 regular file"):
            return
        names.append(found.group(1))
    logs = [n for n in names if re.fullmatch(r"train-jvm-\d+\.log", n)]
    expected = {CACHE_FILE[kind], "train.txt", "train-flags.txt"} | set(logs)
    problems.need(set(names) == expected and len(names) == len(expected) and logs,
                  f"{where}: /app/cache holds {sorted(names)}")
    ok = sorted(l[len("read ok /app/cache/"):] for l in reads if l.startswith("read ok /app/cache/"))
    problems.need(ok == sorted(names) and len(reads) == len(names), f"{where}: a cache file is not readable")


# --- coverage (design 5.3a) ---------------------------------------------------------------------------------------

def source_kind(source):
    if source.startswith("shared objects file"):
        return source
    for prefix in ("jrt:/", "jar:file:", "file:"):
        if source.startswith(prefix):
            return prefix.rstrip(":/")
    return source.split(" ", 1)[0]


def classify(name, source, index):
    if name in index:
        return "app"
    if source in GENERATED_SOURCES or "/0x" in name:
        return "generated"
    if "$$" in name or name.startswith("jdk.proxy") or ".$Proxy" in name:
        return "generated"
    return "jdk"


def _under_app(source):
    return source.startswith("file:/app/") or source.startswith("jar:file:/app/")


def coverage(log_text, index):
    """Counts of one JVM's class+load log against the image's class index. ValueError on a format or sanity break."""
    index = set(index)
    counts = {"app_total": 0, "app_archived": 0, "fr_total": 0, "fr_archived": 0, "jdk_total": 0,
              "jdk_archived": 0, "generated_total": 0, "generated_archived": 0}
    sources = {}
    for line in log_text.splitlines():
        if not CLASS_LOAD_TAG.search(line):
            continue
        found = CLASS_LOAD.search(line)
        if not found:
            raise ValueError(f"class,load line not understood: {line[:160]!r}")
        name, source = found.group("name"), found.group("source").strip()
        archived = source.startswith("shared objects file")
        kind = classify(name, source, index)
        sources[source_kind(source)] = sources.get(source_kind(source), 0) + 1
        if kind == "app" and not archived and not _under_app(source):
            raise ValueError(f"application class {name} from {source}")
        if kind != "app" and _under_app(source):
            raise ValueError(f"{name} loaded from {source} is not in the class index")
        counts[f"{kind}_total"] += 1
        counts[f"{kind}_archived"] += int(archived)
        if kind == "app" and name.startswith("dev.fleetrelay."):
            counts["fr_total"] += 1
            counts["fr_archived"] += int(archived)
    if counts["app_total"] == 0:
        raise ValueError("no application class loaded")
    counts["ratio"] = f"{counts['app_archived'] / counts['app_total']:.6f}"
    counts["fr_ratio"] = f"{counts['fr_archived'] / counts['fr_total']:.6f}" if counts["fr_total"] else None
    counts["sources"] = dict(sorted(sources.items()))
    return counts


def coverage_row(base, run, container, rec, index_path, log_path):
    """One archive-coverage.json row; run_proof.py writes it with this function and check.py recomputes it."""
    base = pathlib.Path(base)
    row = coverage(read_text(log_path), read_text(index_path).splitlines())
    row.update(label=run["label"], family=run["family"], container=container, service=CONTAINER_SERVICE[container],
               cache=(rec.get("build_args") or {}).get("JVM_CACHE", "none"),
               feature=(rec.get("runtime") or {}).get("feature", 25),
               log=pathlib.Path(log_path).relative_to(base).as_posix(), log_sha256=sha256_path(log_path),
               index=pathlib.Path(index_path).relative_to(base).as_posix(),
               index_sha256=(rec.get("app_class_index") or {}).get("sha256"))
    return row


# --- per container --------------------------------------------------------------------------------------------

def check_process(cmdline, pid, problems, where):
    argv = [a for a in cmdline.split(b"\0") if a]
    argv = [a.decode(errors="replace") for a in argv]
    problems.need(argv and (argv[0] == "java" or argv[0].endswith("/java")), f"{where}: the process is not java")
    problems.need(any(argv[i] == "-jar" and argv[i + 1] == "/app/app.jar" for i in range(len(argv) - 1)),
                  f"{where}: the process does not run -jar /app/app.jar")
    problems.need(str(pid).strip().isdigit() and str(pid).strip() != "1", f"{where}: pid {pid!r} (1 is docker-init)")


def check_epoll(maps, listing, log_text, problems, where):
    mapped = [l for l in maps.splitlines() if EPOLL in l and " r-xp " in l]
    problems.need(mapped, f"{where}: no r-xp mapping of the epoll library")
    problems.need(re.search(rf"\b{EPOLL}_[a-z0-9_]+\.so\b", listing), f"{where}: no epoll library in /app/native")
    problems.need(re.search(rf"shared library load of \S*{EPOLL}\S* was successful", log_text),
                  f"{where}: no JVM os line loading the epoll library")


def check_archive_use(kind, maps, row, problems, where):
    if kind == "none":
        problems.need(row["app_archived"] == 0, f"{where}: {row['app_archived']} application classes from an "
                                                f"archive in an image without one")
        problems.need(not re.search(r"/app/cache/app\.(jsa|aot)", maps), f"{where}: an archive is mapped")
        return
    problems.need(f"/app/cache/{CACHE_FILE[kind]}" in maps, f"{where}: the archive is not mapped")
    problems.need(row["fr_archived"] >= 1, f"{where}: no dev.fleetrelay class from the archive")
    problems.need(row["app_archived"] >= 1, f"{where}: no application class from the archive")


NATIVE_PROPERTY = re.compile(r"\] archived module property jdk\.module\.enable\.native\.access: (\S+)\s*$", re.M)
NATIVE_MISMATCH = "Mismatched values for property jdk.module.enable.native.access"
JDK_ARCHIVE = "Opened shared archive file /opt/java/openjdk/lib/server/classes.jsa."


def check_native_access(kind, log_text, problems, where):
    """The archive that holds the module graph and its jdk.module.enable.native.access value, from the cds/aot log.

    The services run with --enable-native-access=ALL-UNNAMED. An AOT cache is a full static archive trained with the
    service's own options: it must record ALL-UNNAMED, the JVM must report no mismatch and keep optimized module
    handling. A CDS variant's app.jsa is a dynamic archive on top of the JDK's default classes.jsa, which holds the
    module graph and was dumped without the option: a mismatch there belongs to the JDK archive (the plain image
    shows the same line) and is reported, never attributed to the application archive. Returns a summary."""
    values = NATIVE_PROPERTY.findall(log_text)
    mismatches = log_text.count(NATIVE_MISMATCH)
    summary = {"property": values[-1] if values else None, "mismatch_lines": mismatches,
               "optimized_module_handling": "optimized module handling: enabled" in log_text}
    if kind == "aot":
        problems.need("Opened AOT cache /app/cache/app.aot." in log_text, f"{where}: the AOT cache was not opened")
        problems.need(values and set(values) == {"ALL-UNNAMED"},
                      f"{where}: the AOT cache records native access {values}, expected ALL-UNNAMED")
        problems.need(mismatches == 0, f"{where}: native-access mismatch with the application's AOT cache")
        problems.need(summary["optimized_module_handling"], f"{where}: optimized module handling is not enabled")
    elif mismatches:
        problems.need(JDK_ARCHIVE in log_text and values and set(values) == {"(null)"},
                      f"{where}: a native-access mismatch not explained by the JDK's default archive ({values})")
    return summary


def check_train_flags(train_text, run_text, problems, where):
    train = parse_flags_final(train_text)
    run = parse_flags_final(run_text)
    for name in TRAIN_FLAGS:
        problems.need(train.get(name) == run.get(name),
                      f"{where}: {name} is {train.get(name)!r} in training and {run.get(name)!r} in the run")


# --- tags (5.0, AM3) ------------------------------------------------------------------------------------------

def tag_allowed(tag, fingerprint, base_sha):
    fp12, base12 = str(fingerprint)[:12], str(base_sha)[:12]
    found = re.fullmatch(r"fleetrelay-perf-([a-z-]+):(.+)", str(tag))
    if not found or found.group(1) not in SERVICES:
        return False
    rest = found.group(2)
    if rest in (f"go-{fp12}", f"java-{fp12}", f"java-p52base-{base12}"):
        return len(fp12) == 12 and len(base12) == 12
    named = re.fullmatch(r"java-([a-z0-9]+(?:-[a-z0-9]+)*)-([0-9a-f]{12})", rest)
    return bool(named and named.group(2) == fp12 and not named.group(1).startswith("p52base")
                and "candidate" not in named.group(1))


def check_tags(entries, current, records, problems):
    """entries: tags.json; current: the current attempt (n, fingerprint, base_sha); records: its image records."""
    for e in entries:
        problems.need(tag_allowed(e.get("tag"), e.get("fingerprint"), e.get("base_sha")),
                      f"tags.json: {e.get('tag')} does not match attempt {e.get('attempt')}'s own fingerprint and "
                      "base SHA")
    mine = [e for e in entries if e.get("attempt") == current["n"]]
    for e in mine:
        problems.need(e.get("fingerprint") == current["fingerprint"] and e.get("base_sha") == current["base_sha"],
                      f"tags.json: attempt {current['n']} entry {e.get('tag')} disagrees with proof.json")
    last = {}
    for e in mine:
        last[e.get("tag")] = e
    for rec in records:
        e = last.get(rec.get("tag"))
        if problems.need(e is not None, f"tags.json: {rec.get('tag')} is missing for the current attempt"):
            problems.need(e.get("id_after") == rec.get("image_id"), f"tags.json: {rec.get('tag')} id differs")


# --- lab-run (5.5) --------------------------------------------------------------------------------------------

def check_lab(run, family, problems):
    where = f"lab {family}"
    problems.need(run.get("verdict") == "passed" and run.get("exit_code") == 0, f"{where}: not passed")
    names = [s.get("name") for s in run.get("scenarios") or []]
    problems.need(sorted(names) == sorted(LAB_SCENARIOS), f"{where}: scenarios {names}")
    problems.need(all(s.get("status") == "passed" for s in run.get("scenarios") or []) and names,
                  f"{where}: a scenario did not pass")
    selection = run.get("services") or {}
    if isinstance(selection, list):
        selection = dict(item.split("=", 1) for item in selection)
    for service in LAB_SERVICES:
        want = "java" if service in ("gateway-a", "gateway-b") else "go"
        problems.need(selection.get(service) == want, f"{where}: {service} is {selection.get(service)!r}, "
                                                      f"expected {want}")
    variant = [b for b in run.get("image_builds") or [] if b.get("build_args")]
    if problems.need(len(variant) == 1, f"{where}: {len(variant)} variant builds, expected one"):
        build = variant[0]
        problems.need(build.get("image") == LAB_VARIANT_IMAGE, f"{where}: variant build of {build.get('image')}")
        problems.need(build.get("build_args") == LAB_ARGS[family], f"{where}: build args {build.get('build_args')}")
        others = [b for b in run.get("image_builds") or [] if not b.get("build_args")
                  and str(b.get("image", "")).startswith("fleetrelay-java-")]
        problems.need(not others, f"{where}: another Java image was built")
        images = run.get("images") or {}
        for gw in ("gateway-a", "gateway-b"):
            problems.need((images.get(gw) or {}).get("id") == build.get("id") and build.get("id"),
                          f"{where}: {gw} does not run the variant build")
        problems.need(any(r.get("image") == LAB_VARIANT_IMAGE and r.get("id") for r in run.get("default_rebuilds")
                          or []), f"{where}: the default stream-gateway image was not rebuilt")


# --- startup, mismatch ----------------------------------------------------------------------------------------

def java_ready_reps(node):
    found = []
    if isinstance(node, dict):
        if node.get("mode") == "service" and node.get("side") == "java" and \
                isinstance(node.get("started_at_to_ready_ms"), (int, float)):
            found.append(node)
        for value in node.values():
            found += java_ready_reps(value)
    elif isinstance(node, list):
        for value in node:
            found += java_ready_reps(value)
    return found


def check_startup(run, image_id, problems, where):
    reps = java_ready_reps(run)
    problems.need(reps, f"{where}: no Java repetition became ready")
    problems.need(any(r.get("image_id") == image_id for r in reps), f"{where}: the ready repetition ran another image")


def check_mismatch(rows, problems):
    seen = {(r.get("kind"), r.get("mode")): r for r in rows}
    for kind in ("cds", "aot"):
        auto, on = seen.get((kind, "auto")), seen.get((kind, "on"))
        problems.need(auto is not None and auto.get("exit_code") == 0, f"mismatch {kind}: auto did not exit 0")
        problems.need(on is not None and on.get("exit_code") not in (0, None), f"mismatch {kind}: on exited 0")


def check_run_plan(runs, problems):
    """The runs are exactly one of each planned perf family, startup pair and lab family."""
    perf = [run.get("family") for run in runs if run.get("kind") == "perf"]
    problems.need(sorted(perf) == sorted(PERF_FAMILIES),
                  f"perf families {perf} are not {list(PERF_FAMILIES)} once each")
    startup = [(run.get("family"), run.get("container")) for run in runs if run.get("kind") == "startup"]
    planned = [(family, container) for family, containers in STARTUP_SERVICES.items() for container in containers]
    problems.need(sorted(startup) == sorted(planned),
                  f"startup pairs {startup} are not the planned pairs once each")
    lab = [run.get("family") for run in runs if run.get("kind") == "lab"]
    problems.need(sorted(lab) == sorted(LAB_FAMILIES),
                  f"lab families {lab} are not {list(LAB_FAMILIES)} once each")
    unknown = [run.get("kind") for run in runs if run.get("kind") not in ("perf", "startup", "lab")]
    problems.need(not unknown, f"unknown run kind: {unknown}")


def check_variant_perf(sets, seen, problems):
    """A built variant image whose service a perf container runs was seen in a perf run of its family.

    `seen` holds (family, service, image id or tag) read from each perf container's image.txt.
    """
    services = set(CONTAINER_SERVICE.values())
    for name, recs in sets.items():
        for rec in recs:
            if rec.get("from_base") or "variant" not in rec:
                continue
            service = rec.get("service")
            if service not in services:
                continue
            family = rec.get("variant")
            tokens = (rec.get("image_id"), rec.get("tag"))
            problems.need(any((family, service, token) in seen for token in tokens if token),
                          f"{name} {service}: variant {family} was not checked in a perf run of that family")


# --- the published proof --------------------------------------------------------------------------------------

def load_json(path):
    return json.loads(pathlib.Path(path).read_text())


def read_text(path):
    data = pathlib.Path(path).read_bytes()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode(errors="replace")


def check_attempt(base, current, entries, problems, report):
    """Full checks over the current attempt's files at `base`."""
    sets = {}
    records = []
    for name, rel in sorted(current.get("sets", {}).items()):
        sets[name] = load_json(base / rel)
        records += [r for r in sets[name] if not r.get("from_base")]
    pair = base / "default" / "base" / "images.json"
    if pair.is_file():
        records += load_json(pair)
    check_tags(entries, current, records, problems)
    variant_records = {}
    for name, recs in sets.items():
        directory = (base / current["sets"][name]).parent
        for rec in recs:
            if rec.get("from_base") or "variant" not in rec:
                continue
            where = f"{name} {rec['service']}"
            variant_records[rec["tag"]] = (rec, directory)
            kind = rec.get("build_args", {}).get("JVM_CACHE", "none")
            claimed = int(rec.get("build_args", {}).get("RUNTIME_JAVA_VERSION", "25"))
            problems.need(rec.get("runtime", {}).get("feature") == claimed, f"{where}: runtime is not Java {claimed}")
            check_cache_listing(kind, rec.get("cache_listing") or {}, problems, where)
            problems.need((rec.get("archive") is None) == (kind == "none"), f"{where}: archive record mismatch")
            inspect = directory / f"inspect-{rec['service']}.json"
            head_inspect = base / "default" / "head" / rec["service"] / "inspect.json"
            if problems.need(inspect.is_file() and head_inspect.is_file(), f"{where}: inspect files missing"):
                jto = env_value(load_json(inspect), "JAVA_TOOL_OPTIONS")
                default = env_value(load_json(head_inspect), "JAVA_TOOL_OPTIONS")
                problems.need(jto is not None and default is not None and jto.startswith(default)
                              and (jto == default or jto[len(default)] == " "),
                              f"{where}: JAVA_TOOL_OPTIONS is not the default value with options appended")
    j21 = [r for r, _ in variant_records.values() if r.get("variant") == "java21"]
    j25 = [r for r, _ in variant_records.values() if r.get("variant") == "java25"]
    if problems.need(len(j21) == 1 and len(j25) == 1, "java21/java25: expected one gateway record each"):
        problems.need(j21[0]["app_sha256"] == j25[0]["app_sha256"]
                      and j21[0]["app_jar_sha256"] == j25[0]["app_jar_sha256"],
                      "java21/java25: the application files differ")
        classver = load_json(base / "classver-java21.json")
        problems.need(classver.get("max_major") == 65 and classver.get("violations") == [],
                      f"java21: class files above Java 21: {classver.get('violations')}")
    coverage_rows = {(r["label"], r["container"]): r for r in load_json(base / "archive-coverage.json")["rows"]}
    seen_rows = set()
    seen_perf = set()
    check_run_plan(current.get("runs") or [], problems)
    for run in current.get("runs", []):
        run_dir = base / run["dir"]
        record = load_json(run_dir / "run.json")
        if run["kind"] == "lab":
            check_lab(record, run["family"], problems)
            continue
        images = {r["tag"]: r for r in load_json(base / run["images"])}
        if run["kind"] == "startup":
            rec = next((r for r in images.values() if r["service"] == run["service"] and r["side"] == "java"), None)
            where = f"startup {run['family']} {run['container']}"
            problems.need(record.get("verdict") == "passed", f"{where}: verdict {record.get('verdict')}")
            results = run_dir / str(record.get("startup") or "startup.json")
            if problems.need(rec is not None, f"{where}: no Java {run['service']} record") and \
                    problems.need(results.is_file(), f"{where}: {results.name} missing"):
                check_startup(load_json(results), rec["image_id"], problems, where)
            continue
        problems.need(record.get("verdict") == "passed", f"perf {run['family']}: verdict {record.get('verdict')}")
        flags = {}
        for path in sorted(run_dir.rglob("flags-*.txt")):
            text = path.read_text()
            try:
                w, e = flags_lines(text)
                report.append(f"{run['family']} {path.name}: {w} warning and {e} error lines")
            except ValueError as exc:
                problems.append(f"{run['family']} {path.name}: {exc}")
            flags[path.name] = text
        for container in run["containers"]:
            where = f"perf {run['family']} {container}"
            cdir = run_dir / "p52" / container
            service = CONTAINER_SERVICE[container]
            image = (cdir / "image.txt").read_text().strip()
            seen_perf.add((run["family"], service, image))
            rec = next((r for r in images.values() if r["image_id"] == image and r["service"] == service), None)
            if not problems.need(rec is not None, f"{where}: runs an image not in its images.json"):
                continue
            kind = (rec.get("build_args") or {}).get("JVM_CACHE", "none")
            maps = (cdir / "maps.txt").read_text()
            log_name = cdir / "jvm.log.gz"
            log_text = read_text(log_name)
            check_process((cdir / "cmdline.txt").read_bytes(), (cdir / "pid.txt").read_text(), problems, where)
            check_epoll(maps, (cdir / "ls.txt").read_text(), log_text, problems, where)
            native = check_native_access(kind, log_text, problems, where)
            report.append(f"{run['family']} {container}: module graph native access {native['property']}, "
                          f"{native['mismatch_lines']} mismatch lines, optimized module handling "
                          f"{'enabled' if native['optimized_module_handling'] else 'disabled'}")
            index_info = rec.get("app_class_index") or {}
            index_path = (base / run["images"]).parent / str(index_info.get("path"))
            if not problems.need(index_path.is_file() and sha256_path(index_path) == index_info.get("sha256"),
                                 f"{where}: class index missing or changed"):
                continue
            try:
                row = coverage_row(base, run, container, rec, index_path, log_name)
            except ValueError as exc:
                problems.append(f"{where}: {exc}")
                continue
            stored = coverage_rows.get((run["label"], container))
            problems.need(stored == row, f"{where}: archive-coverage.json row differs from the recomputed one")
            seen_rows.add((run["label"], container))
            check_archive_use(kind, maps, row, problems, where)
            report.append(f"{run['family']} {container}: {row['app_archived']}/{row['app_total']} application "
                          f"classes from the archive ({row['ratio']})")
            name = f"flags-generated-{container}.txt"
            alt = f"flags-generated-{service}.txt"
            run_flags = flags.get(name) or flags.get(alt) or flags.get("flags-generated.txt")
            if kind != "none":
                problems.need(rec.get("archive", {}).get("sha256") ==
                              (cdir / "cache-sha256.txt").read_text().split()[0],
                              f"{where}: archive digest differs from images.json")
                train = cdir / "train-flags.txt"
                if problems.need(train.is_file() and sha256_path(train) == rec["training"]["train_flags_sha256"],
                                 f"{where}: train-flags.txt missing or not the image's") and run_flags:
                    check_train_flags(train.read_text(), run_flags, problems, where)
                problems.need(run_flags and parse_flags_final(run_flags).get(CACHE_FLAG[kind]) ==
                              f"/app/cache/{CACHE_FILE[kind]}", f"{where}: the archive option is not in the flags")
            if rec.get("variant") == "opts" and run_flags:
                problems.need(parse_flags_final(run_flags).get("ThreadStackSize") == "384",
                              f"{where}: ThreadStackSize is not 384")
            if rec.get("variant") in ("java21", "java25") and run_flags:
                has = "AOTCache" in parse_flags_final(run_flags)
                problems.need(has == (rec["variant"] == "java25"), f"{where}: AOTCache flag presence")
    problems.need(seen_rows == set(coverage_rows), "archive-coverage.json rows and proof runs differ")
    check_variant_perf(sets, seen_perf, problems)
    mismatch = base / "mismatch" / "mismatch.json"
    if problems.need(mismatch.is_file(), "mismatch/mismatch.json missing"):
        check_mismatch(load_json(mismatch), problems)


def env_value(inspect, name):
    if isinstance(inspect, list):
        inspect = inspect[0] if inspect else {}
    for item in (inspect.get("Config") or {}).get("Env") or []:
        key, _, value = item.partition("=")
        if key == name:
            return value
    return None


def check(root=HERE):
    root = pathlib.Path(root)
    problems = Problems()
    report = []
    file_rules(root, problems)
    index_rule(root, problems)
    proof = load_json(root / "proof.json")
    entries = load_json(root / "tags.json")
    attempts = proof.get("attempts") or []
    if problems.need(attempts, "proof.json lists no attempt"):
        current = attempts[-1]
        problems.need(current.get("dir") == "." and current.get("outcome") == "passed",
                      "the last attempt is not the published, passed one")
        for earlier in attempts[:-1]:
            problems.need(earlier.get("dir") == f"superseded/attempt-{earlier.get('n')}"
                          and (root / earlier["dir"]).is_dir(), f"attempt {earlier.get('n')} is not kept")
        check_attempt(root, current, entries, problems, report)
    for line in report:
        print(line)
    for line in problems:
        print("FAIL", line)
    print("check.py:", "OK" if not problems else f"{len(problems)} problems")
    return 0 if not problems else 1


# --- self-test ------------------------------------------------------------------------------------------------

def selftest():
    failures = []

    def expect(name, fn, should_fail):
        problems = Problems()
        try:
            fn(problems)
            failed = bool(problems)
        except ValueError:
            failed = True
        if failed != should_fail:
            failures.append(f"{name}: {'passed' if not failed else 'failed'}, expected "
                            f"{'failure' if should_fail else 'pass'} {list(problems)}")

    index = ["dev.fleetrelay.gateway.GatewayApplication", "dev.fleetrelay.gateway.Wiring", "org.springframework.A",
             "org.springframework.core.$Proxy6"]
    good_log = "\n".join([
        "[0.010s][info][class,load] java.lang.Object source: shared objects file",
        "[0.020s][info][class,load] dev.fleetrelay.gateway.GatewayApplication source: shared objects file (top)",
        "[0.021s][info][class,load] dev.fleetrelay.gateway.Wiring source: file:/app/app.jar",
        "[0.022s][info][class,load] org.springframework.A source: file:/app/lib/spring-core.jar",
        "[0.023s][info][class,load] java.lang.invoke.LambdaForm$MH/0x0000000801001000 source: __JVM_LookupDefineClass__",
        "[0.024s][info][class,load] com.sun.proxy.jdk.proxy1.$Proxy50 source: __dynamic_proxy__",
        "[0.025s][info][class,load] org.springframework.core.$Proxy7 source: __dynamic_proxy__",
        "[0.026s][info][class,load] java.util.HashMap source: jrt:/java.base",
        "[0.030s][info][os] shared library load of /app/native/libnetty_transport_native_epoll_x86_64.so was "
        "successful",
    ]) + "\n"
    plain_log = good_log.replace("source: shared objects file (top)", "source: file:/app/app.jar")
    row = coverage(good_log, index)
    if (row["app_total"], row["app_archived"], row["fr_archived"], row["generated_total"], row["jdk_total"]) != \
            (3, 1, 1, 3, 2) or row["ratio"] != "0.333333":
        failures.append(f"coverage counts wrong: {row}")
    maps_cds = ("7f00-7f10 r-xp 00000000 08:01 1 /app/native/libnetty_transport_native_epoll_x86_64.so\n"
                "8000-9000 r--p 00000000 08:01 2 /app/cache/app.jsa\n")
    maps_plain = maps_cds.replace("/app/cache/app.jsa", "/opt/java/openjdk/lib/server/classes.jsa")
    native = "-rwxr-xr-x 1 root root 1 Jan 1 00:00 libnetty_transport_native_epoll_x86_64.so\n"

    expect("archive used (positive)", lambda p: check_archive_use("cds", maps_cds, coverage(good_log, index), p,
                                                                   "x"), False)
    expect("archive unused", lambda p: check_archive_use("cds", maps_cds, coverage(plain_log, index), p, "x"), True)
    expect("archive not mapped", lambda p: check_archive_use("cds", maps_plain, coverage(good_log, index), p, "x"),
           True)
    expect("plain control non-zero", lambda p: check_archive_use("none", maps_plain, coverage(good_log, index), p,
                                                                  "x"), True)
    expect("plain control zero (positive)", lambda p: check_archive_use("none", maps_plain,
                                                                         coverage(plain_log, index), p, "x"), False)
    expect("epoll present (positive)", lambda p: check_epoll(maps_cds, native, good_log, p, "x"), False)
    expect("epoll missing", lambda p: check_epoll(maps_plain.replace("r-xp", "r--p"), native, good_log, p, "x"), True)
    expect("epoll os line missing", lambda p: check_epoll(maps_cds, native, good_log.replace("successful", "x"), p,
                                                          "x"), True)

    empty = "    ccstr AOTCache                                 =                                           {product} {default}"
    expect("empty ccstr flag line allowed (positive)", lambda p: flags_lines("[Global flags]\n" + empty + "\n"), False)
    if parse_flags_final(empty) != {"AOTCache": ""}:
        failures.append(f"an empty ccstr flag is not parsed: {parse_flags_final(empty)}")
    jdk_mismatch = ("[0.001s][info][cds] " + JDK_ARCHIVE + "\n"
                    "[0.005s][info][cds] archived module property jdk.module.enable.native.access: (null)\n"
                    "[0.005s][error][cds] " + NATIVE_MISMATCH + ": ALL-UNNAMED specified during runtime but not "
                    "during dump time\n")
    aot_ok = ("[0.007s][info][aot] Opened AOT cache /app/cache/app.aot.\n"
              "[0.038s][info][aot] archived module property jdk.module.enable.native.access: ALL-UNNAMED\n"
              "[0.038s][info][aot] optimized module handling: enabled\n")
    expect("native access aot (positive)", lambda p: check_native_access("aot", aot_ok, p, "x"), False)
    expect("native access cds, JDK archive mismatch (positive)",
           lambda p: check_native_access("cds", jdk_mismatch, p, "x"), False)
    expect("native access aot mismatch", lambda p: check_native_access("aot", aot_ok + jdk_mismatch, p, "x"), True)
    expect("native access aot property missing",
           lambda p: check_native_access("aot", aot_ok.replace("ALL-UNNAMED", "(null)"), p, "x"), True)
    expect("native access mismatch from an application archive",
           lambda p: check_native_access("cds", jdk_mismatch.replace("(null)", "ALL-UNNAMED"), p, "x"), True)

    def changed_row(p):
        rows = [dict(coverage(good_log, index))]
        rows[0]["app_archived"] += 1
        p.need(rows[0] == coverage(good_log, index), "row differs")
    expect("coverage row changed", changed_row, True)
    expect("unparseable class,load line",
           lambda p: coverage(good_log + "[0.1s][info][class,load] broken line\n", index), True)
    expect("app class missing from the index",
           lambda p: coverage(good_log + "[0.1s][info][class,load] dev.fleetrelay.X source: file:/app/app.jar\n",
                              index), True)
    dyn = coverage(good_log, index)
    if dyn["sources"].get("__dynamic_proxy__") != 2 or dyn["jdk_total"] != 2:
        failures.append("dynamic proxy line classified as jdk")
    expect("dynamic proxy classified as jdk",
           lambda p: p.need(classify("org.springframework.core.$Proxy7", "__dynamic_proxy__", set()) == "jdk",
                            "generated"), True)

    def rec_pair(p, same=True, feature=21):
        a = {"app_sha256": "a" * 64, "app_jar_sha256": "b" * 64}
        b = dict(a) if same else dict(a, app_jar_sha256="c" * 64)
        p.need(a == b, "app digests differ")
        p.need(feature == 21, "runtime is not Java 21")
    expect("different app digests", lambda p: rec_pair(p, same=False), True)
    expect("wrong runtime", lambda p: rec_pair(p, feature=25), True)

    lab = {"verdict": "passed", "exit_code": 0, "scenarios": [{"name": n, "status": "passed"} for n in LAB_SCENARIOS],
           "services": {"control-api": "go", "gateway-a": "java", "gateway-b": "java", "dispatcher": "go",
                        "device-sim": "go"},
           "image_builds": [{"image": "fleetrelay-lab-control-api:candidate", "id": "sha256:1"},
                            {"image": LAB_VARIANT_IMAGE, "id": "sha256:9", "build_args": {"JVM_CACHE": "cds"}}],
           "images": {"gateway-a": {"id": "sha256:9"}, "gateway-b": {"id": "sha256:9"}},
           "default_rebuilds": [{"image": LAB_VARIANT_IMAGE, "id": "sha256:10"}]}

    def lab_case(mutate):
        def run(p):
            data = json.loads(json.dumps(lab))
            mutate(data)
            check_lab(data, "cds", p)
        return run
    expect("lab passes (positive)", lab_case(lambda d: None), False)
    expect("lab scenario failed", lab_case(lambda d: d["scenarios"][3].update(status="failed")), True)
    expect("lab build args mismatch", lab_case(lambda d: d["image_builds"][1].update(build_args={"JVM_CACHE": "aot"})),
           True)
    expect("lab one gateway on java", lab_case(lambda d: d["services"].update({"gateway-b": "go"})), True)
    expect("lab variant build of a non-gateway image",
           lab_case(lambda d: d["image_builds"].append({"image": "fleetrelay-java-control-api:candidate", "id": "x",
                                                        "build_args": {"JVM_CACHE": "cds"}})), True)
    expect("lab gateway not on the variant id", lab_case(lambda d: d["images"]["gateway-b"].update(id="sha256:1")),
           True)

    names = ["app.jsa", "train-flags.txt", "train-jvm-7.log", "train.txt"]
    files = [f"444 0:0 regular file /app/cache/{n}" for n in names]
    reads = [f"read ok /app/cache/{n}" for n in names]
    expect("cache listing (positive)", lambda p: check_cache_listing(
        "cds", {"uid": "100", "lines": ["755 0:0 directory /app/cache"] + files + reads}, p, "x"), False)
    expect("cache listing 444 directory", lambda p: check_cache_listing(
        "cds", {"uid": "100", "lines": ["444 0:0 directory /app/cache"] + files + reads}, p, "x"), True)
    expect("cache listing non-root owner", lambda p: check_cache_listing(
        "cds", {"uid": "100", "lines": ["755 0:0 directory /app/cache",
                                        "444 100:101 regular file /app/cache/app.jsa"] + files[1:] + reads}, p, "x"),
        True)

    jcmd = b"java\0--enable-native-access=ALL-UNNAMED\0-Djava.library.path=/app/native\0-jar\0/app/app.jar\0"
    expect("process (positive)", lambda p: check_process(jcmd, "7", p, "x"), False)
    expect("cmdline not java", lambda p: check_process(b"/sbin/docker-init\0--\0java\0", "7", p, "x"), True)
    expect("pid 1", lambda p: check_process(jcmd, "1", p, "x"), True)

    flags_ok = "[Global flags]\n     bool UseSerialGC                              = true                   {product} {ergonomic}\n"
    measured = [
        "[0.030s][warning][cds] app classpath has fewer elements than expected",
        "[0.031s][warning][cds,dynamic] Unable to use shared archive. The top archive failed to load.",
        "[0.018s][error  ][cds] An error has occurred while processing the shared archive file.",
        "[0.019s][error  ][cds] shared class paths mismatch (hint: enable -Xlog:class+path=info to diagnose the "
        "failure)",
    ]
    measured_aot = [
        "[0.030s][warning][aot] app classpath has fewer elements than expected",
        "[0.018s][error  ][aot] An error has occurred while processing the AOT cache. Run with -Xlog:aot for details.",
        "[0.019s][error  ][aot] shared class paths mismatch",
        "[0.020s][error  ][aot] Unable to map shared spaces",
    ]
    if flags_lines("\n".join(measured) + "\n" + flags_ok) != (2, 2):
        failures.append("the cds sample is not 2 warnings and 2 errors")
    if flags_lines("\n".join(measured_aot) + "\n" + flags_ok) != (1, 3):
        failures.append("the aot sample is not 1 warning and 3 errors")
    for name, line in (("stray non-warning line", "Picked up JAVA_TOOL_OPTIONS: -Xss512k"),
                       ("non-cds/aot warning line", "[0.1s][warning][gc] something"),
                       ("[info ] cds line", "[0.1s][info ][cds] Mapped dynamic region"),
                       ("[error  ][gc] line", "[0.1s][error  ][gc] something")):
        expect(name, lambda p, line=line: flags_lines(flags_ok + line + "\n"), True)

    fp, base = "f" * 64, "b" * 40
    entry = {"attempt": 2, "fingerprint": fp, "base_sha": base, "tag": f"fleetrelay-perf-dispatcher:java-cds-{fp[:12]}",
             "existed_before": False, "id_before": None, "id_after": "sha256:1"}
    older = dict(entry, attempt=1, fingerprint="e" * 64, tag="fleetrelay-perf-dispatcher:java-cds-" + "e" * 12,
                 id_after="sha256:0")
    current = {"n": 2, "fingerprint": fp, "base_sha": base}
    recs = [{"tag": entry["tag"], "image_id": "sha256:1"}]
    expect("two attempts with different fingerprints (positive)",
           lambda p: check_tags([older, entry], current, recs, p), False)
    expect("entry tag not matching its own fingerprint",
           lambda p: check_tags([dict(older, tag=entry["tag"]), entry], current, recs, p), True)
    expect("tags.json java-<commit12>",
           lambda p: check_tags([entry, dict(entry, tag="fleetrelay-perf-dispatcher:java-" + base[:12])], current,
                                recs, p), True)
    expect("base pair tag (positive)", lambda p: check_tags(
        [entry, dict(entry, tag=f"fleetrelay-perf-dispatcher:java-p52base-{base[:12]}")], current, recs, p), False)
    expect("record missing from tags.json", lambda p: check_tags([entry], current,
                                                                 recs + [{"tag": "x", "image_id": "y"}], p), True)

    expect("mismatch (positive)", lambda p: check_mismatch(
        [{"kind": k, "mode": m, "exit_code": 0 if m == "auto" else 1} for k in ("cds", "aot") for m in ("auto", "on")],
        p), False)
    expect("mismatch on exits 0", lambda p: check_mismatch(
        [{"kind": k, "mode": m, "exit_code": 0} for k in ("cds", "aot") for m in ("auto", "on")], p), True)

    def complete_runs():
        runs = [{"kind": "perf", "family": family} for family in PERF_FAMILIES]
        for family, containers in STARTUP_SERVICES.items():
            for container in containers:
                runs.append({"kind": "startup", "family": family, "container": container})
        runs += [{"kind": "lab", "family": family} for family in LAB_FAMILIES]
        return runs

    def without(kind, family):
        return [run for run in complete_runs() if not (run["kind"] == kind and run["family"] == family)]

    expect("run plan complete (positive)", lambda p: check_run_plan(complete_runs(), p), False)
    expect("run plan missing a lab family", lambda p: check_run_plan(without("lab", "aot"), p), True)
    expect("run plan missing a perf family", lambda p: check_run_plan(without("perf", "opts"), p), True)
    expect("run plan duplicated startup pair",
           lambda p: check_run_plan(complete_runs() + [{"kind": "startup", "family": "java21",
                                                       "container": "gateway-a"}], p), True)
    expect("run plan unknown kind", lambda p: check_run_plan(complete_runs() + [{"kind": "other"}], p), True)
    variant_sets = {"cds": [
        {"service": "stream-gateway", "variant": "cds", "image_id": "sha256:abc", "tag": "t"},
        {"service": "control-api", "from_base": "images/base/images.json", "variant": "cds", "image_id": "sha256:no"},
        {"service": "not-a-service", "variant": "cds", "image_id": "sha256:zz"},
    ]}
    expect("variant image checked in its perf run (positive)",
           lambda p: check_variant_perf(variant_sets, {("cds", "stream-gateway", "sha256:abc")}, p), False)
    expect("variant tag checked in its perf run (positive)",
           lambda p: check_variant_perf(variant_sets, {("cds", "stream-gateway", "t")}, p), False)
    expect("variant image missing from its perf run", lambda p: check_variant_perf(variant_sets, set(), p), True)
    expect("variant image seen only in another family",
           lambda p: check_variant_perf(variant_sets, {("aot", "stream-gateway", "sha256:abc")}, p), True)
    expect("startup not ready", lambda p: check_startup({"results": [{"mode": "service", "side": "go",
                                                                      "started_at_to_ready_ms": 9}]}, "i", p, "x"),
           True)
    expect("startup ready (positive)", lambda p: check_startup(
        {"results": [{"mode": "service", "side": "java", "started_at_to_ready_ms": 9, "image_id": "i"}]}, "i", p, "x"),
        False)
    expect("train flags differ", lambda p: check_train_flags(flags_ok, flags_ok.replace("true ", "false"), p, "x"),
           True)

    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        (root / "a.txt").write_text("a\n")
        (root / "b.txt.gz").write_bytes(gzip.compress(b"b\n", mtime=0))
        (root / "index.json").write_text(json.dumps(build_index(root)))
        expect("file rules (positive)", lambda p: (file_rules(root, p), index_rule(root, p)), False)
        (root / "twice.gz").write_bytes(gzip.compress(gzip.compress(b"x", mtime=0), mtime=0))
        expect("gzip twice", lambda p: file_rules(root, p), True)
        (root / "twice.gz").unlink()
        (root / "c.txt").write_text("c\n")
        expect("file not in index", lambda p: index_rule(root, p), True)
        (root / "c.txt").unlink()
        (root / "x.zip").write_bytes(ZIP + b"\0" * 30)
        expect("zip refused", lambda p: file_rules(root, p), True)
        (root / "x.zip").unlink()
        (root / "link").symlink_to("a.txt")
        expect("symlink refused", lambda p: file_rules(root, p), True)

    for line in failures:
        print("SELFTEST FAIL", line)
    print("check.py --selftest:", "OK" if not failures else f"{len(failures)} failures")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(selftest() if sys.argv[1:] == ["--selftest"] else check())
