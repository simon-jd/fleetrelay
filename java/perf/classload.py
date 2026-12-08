#!/usr/bin/env python3
"""The class-load JVM record (P5-15 AM5.1): options, read-out helpers and the parser of a JVM's class-load log.

Options. `options(feature)` returns the token a service's JAVA_TOOL_OPTIONS gets appended (through
java_opts_append, like every JVM record):
    -Xlog:class+load=info,cds=info[,aot=info]:file=/tmp/frj-classload.log:uptime,level,tags:filecount=1,filesize=8m
The `aot` tag exists from Java feature 24 (AOT_TAG_FEATURE); a Java 21 JVM asked for it refuses to start, so the tag
set is chosen from the Java features of every Java image of the run (`tag_set_for`): with `aot` only when every one
is 24 or later. The tag set used is recorded with the record (`tags`). The log goes to the container's /tmp (the
lab's only writable path, a tmpfs charged to the container's memory); it rotates once at 8 MiB, so /tmp holds at most
16 MiB of it (`bound_bytes`). A JVM loads its first class (java.lang.Object) before anything else, so a log without
that line lost its start to rotation (`has_start`), and the read fails like a GC log that rotated its start away.

Read-out helpers. `files_script(log)` lists the log and its rotated file in the container, `order_files` puts the
rotated file first; the collector (java/perf/jvmrec.py) reads them with `docker exec` before teardown, as it reads
the GC log.

Parser. `summarize(text, index=None)` counts the class,load lines per source kind:
    archive   source "shared objects file" (any archive: the JDK's default CDS archive, an application CDS archive
              or an AOT cache; "(top)" is a dynamic archive's top layer)
    jrt       source jrt:/...
    app_jar   source file:/app/... or jar:file:/app/... (the image's application jar and its libraries)
    other     anything else (generated classes: __dynamic_proxy__, __JVM_LookupDefineClass__, a hidden class's
              host class, a jar outside /app)
and records which archives the JVM opened and mapped (`archives`: path, the tag that named it, layer static or
dynamic, mapped and the number of regions; the cds and aot lines), with `app_archive_mapped` true when an archive
other than the JDK's own default CDS archive (lib/server/classes*.jsa) was mapped, and `aot_linked_classes` from the
JVM's "Using AOT-linked classes" line (Java 24 and later; null when the log has none). With the
image's application class index (the images tool's `app_class_index`: one class name per line, gzip allowed), it
classifies every class as P5-2's coverage check does (in the index: application; a generated name or source:
generated; else JDK) and counts the application classes loaded and those loaded from an archive (`app`: total,
archived, ratio, and the same for dev.fleetrelay classes). Breaks are reported in `errors` (line number, reason, the
line cut to 200 characters), never dropped: a class,load line that is not "<name> source: <source>", an application
class neither from an archive nor from /app, a class from /app that is not in the index, no application class at all
when an index is given, and a log without its first class.

Command line:
  java/perf/classload.py summary FILE [--index INDEX]   the summary as JSON; exit 1 when it holds errors
  java/perf/classload.py options FEATURE[,FEATURE...]   the option token for the run's Java features
Exit 0, 1 (errors in the summary), or 2 on unreadable input. Gzip input (by magic bytes) is decompressed.
"""
import argparse
import gzip
import json
import pathlib
import re
import sys

LOG = "/tmp/frj-classload.log"
DECORATORS = "uptime,level,tags"
FILECOUNT = 1
FILESIZE_MIB = 8
AOT_TAG_FEATURE = 24
BASE_TAGS = "class+load=info,cds=info"
AOT_TAGS = BASE_TAGS + ",aot=info"
MIN_FEATURE = 17

# P5-2's coverage rules (docs/evidence/*-phase5-image-variants/check.py: classify, coverage).
GENERATED_SOURCES = ("__dynamic_proxy__", "__JVM_LookupDefineClass__", "__JVM_DefineClass__")
CLASS_LOAD_TAG = re.compile(r"\[class,load\s*\]")
CLASS_LOAD = re.compile(r"\[class,load\s*\] (?P<name>\S+) source: (?P<source>.+)$")
SOURCE_KINDS = ("archive", "jrt", "app_jar", "other")
FIRST_CLASS = "java.lang.Object"
JDK_DEFAULT_ARCHIVE = re.compile(r"/lib/server/classes(_nocoops)?(_coh)?\.jsa$")
# The cds/aot lines (Java 21: "Opened archive X.", Java 25: "Opened shared archive file X." and "Opened AOT cache X.").
# The JVM opens the static archive (the JDK's default CDS archive, or the AOT cache that replaces it) and then a
# dynamic archive (-XX:SharedArchiveFile naming one written with -XX:ArchiveClassesAtExit), and only then maps their
# regions: "Mapped static region" lines belong to the first archive opened, "Mapped dynamic region" lines to the second.
TAGGED = re.compile(r"^(?:\[[^\]]*\])*?\[(?P<level>trace|debug|info|warning|error)\s*\]\[(?P<tags>[a-z,]+)\s*\] "
                    r"(?P<message>.*)$")
OPENED = re.compile(r"^Opened (?:shared archive file|archive|AOT cache) (?P<path>/\S+?)\.?$")
MAPPED = re.compile(r"^Mapped (?P<which>static|dynamic) +region #\d+ at base ")
AOT_LINKED = re.compile(r"^Using AOT-linked classes: (?P<value>true|false)\b")
UNUSABLE = re.compile(r"(?i)unable to (?:use|map)|mismatch|validation failed")
MAX_ERRORS = 50


def tag_set(feature):
    """The tag set for one Java feature: with aot from AOT_TAG_FEATURE on."""
    if not isinstance(feature, int) or isinstance(feature, bool) or feature < MIN_FEATURE:
        raise ValueError(f"a Java feature from {MIN_FEATURE} up is needed, got {feature!r}")
    return AOT_TAGS if feature >= AOT_TAG_FEATURE else BASE_TAGS


def tag_set_for(features):
    """The tag set for a run: with aot only when every Java image's feature is AOT_TAG_FEATURE or later."""
    features = list(features)
    if not features:
        raise ValueError("no Java feature given: the class-load tag set depends on every Java image's feature")
    sets = {tag_set(f) for f in features}
    return AOT_TAGS if sets == {AOT_TAGS} else BASE_TAGS


def options(feature, log=LOG, filecount=FILECOUNT, filesize_mib=FILESIZE_MIB):
    """The JVM option tokens of the record for a Java feature (an int) or a list of features (tag_set_for)."""
    tags = tag_set_for(feature) if isinstance(feature, (list, tuple, set)) else tag_set(feature)
    for name, value in (("filecount", filecount), ("filesize_mib", filesize_mib)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 1 or value > 64:
            raise ValueError(f"{name} must be an integer from 1 to 64, got {value!r}")
    return [f"-Xlog:{tags}:file={log}:{DECORATORS}:filecount={filecount},filesize={filesize_mib}m"]


TOKEN = re.compile(r"^-Xlog:(?P<tags>[a-z+=,]+):file=(?P<file>[^:]+):(?P<decorators>[a-z,]+)"
                   r":filecount=(?P<count>\d+),filesize=(?P<size>\d+)m$")


def parse_token(token, log=LOG):
    """{tags, filecount, filesize_mib} of a token options() wrote for log, or None for any other token."""
    found = TOKEN.match(str(token))
    if not found or found.group("file") != log or found.group("tags") not in (BASE_TAGS, AOT_TAGS):
        return None
    return {"tags": found.group("tags"), "filecount": int(found.group("count")),
            "filesize_mib": int(found.group("size"))}


def bound_bytes(filecount=FILECOUNT, filesize_mib=FILESIZE_MIB):
    """What the log can hold in /tmp: the current file plus its rotated files."""
    return (filecount + 1) * filesize_mib * 1024 * 1024


def feature_from_version(text):
    """The Java feature of a version string: JAVA_VERSION (jdk-25.0.5.1+2, jdk-21.0.9+10), a `java -version` line
    (openjdk version "25.0.1" ...) or a bare feature ("25"). ValueError when there is none."""
    text = str(text or "").strip()
    match = re.search(r"jdk-(\d+)", text) or re.search(r"version \"(\d+)", text) or re.fullmatch(r"(\d+)(?:\..*)?",
                                                                                                  text)
    if not match:
        raise ValueError(f"no Java feature in {text[:80]!r}")
    return int(match.group(1))


def files_script(log=LOG):
    return f'for f in {log} {log}.*; do [ -f "$f" ] && printf "%s %s\\n" "$(stat -c %s "$f")" "$f"; done; true'


def order_files(files):
    """[(path, text)] oldest first: rotated files (.N, the highest N oldest) before the current file."""
    current = [f for f in files if not re.search(r"\.\d+$", f[0])]
    rotated = sorted((f for f in files if re.search(r"\.\d+$", f[0])), key=lambda f: -int(f[0].rsplit(".", 1)[1]))
    return rotated + current


def has_start(text):
    return any(_first_class(line) for line in text.splitlines()[:200])


def _first_class(line):
    found = CLASS_LOAD.search(line)
    return bool(found and found.group("name") == FIRST_CLASS)


def source_kind(source):
    if source.startswith("shared objects file"):
        return "archive"
    if source.startswith("jrt:/"):
        return "jrt"
    if _under_app(source):
        return "app_jar"
    return "other"


def classify(name, source, index):
    """P5-2's rule: in the index is application; a generated source or name is generated; else JDK."""
    if name in index:
        return "app"
    if source in GENERATED_SOURCES or "/0x" in name:
        return "generated"
    if "$$" in name or name.startswith("jdk.proxy") or ".$Proxy" in name:
        return "generated"
    return "jdk"


def _under_app(source):
    return source.startswith("file:/app/") or source.startswith("jar:file:/app/")


def read_index(path):
    data = pathlib.Path(path).read_bytes()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return [line.strip() for line in data.decode().splitlines() if line.strip()]


def _archives(lines):
    """([{path, tag, layer, jdk_default, mapped, regions, unusable}] in the order opened, aot_linked_classes)."""
    archives, regions, aot_linked = [], {"static": 0, "dynamic": 0}, None
    for line in lines:
        found = TAGGED.match(line)
        if not found or found.group("tags").split(",")[0] not in ("cds", "aot"):
            continue
        message = found.group("message").strip()
        opened = OPENED.match(message)
        if opened:
            path = opened.group("path")
            if not any(a["path"] == path for a in archives):
                archives.append({"path": path, "tag": found.group("tags").split(",")[0],
                                 "layer": "static" if not archives else "dynamic",
                                 "jdk_default": bool(JDK_DEFAULT_ARCHIVE.search(path)), "unusable": []})
            continue
        mapped = MAPPED.match(message)
        if mapped:
            regions[mapped.group("which")] += 1
            continue
        linked = AOT_LINKED.match(message)
        if linked:
            aot_linked = linked.group("value") == "true"
            continue
        if archives and (found.group("level") in ("warning", "error") or UNUSABLE.search(message)):
            if len(archives[-1]["unusable"]) < 5:
                archives[-1]["unusable"].append(message[:200])
    for archive in archives:
        archive["regions"] = regions[archive["layer"]]
        archive["mapped"] = archive["regions"] > 0
    return archives, aot_linked


def summarize(text, index=None):
    """The summary of one JVM's class-load log (see the module text). index: the application class names, or None."""
    lines = text.splitlines()
    errors = []

    def error(number, reason, line):
        if len(errors) < MAX_ERRORS:
            errors.append({"line": number, "reason": reason, "text": line[:200]})

    sources = dict.fromkeys(SOURCE_KINDS, 0)
    index_set = set(index) if index is not None else None
    app = None
    if index_set is not None:
        app = {"index_classes": len(index_set), "total": 0, "archived": 0, "fr_total": 0, "fr_archived": 0,
               "generated_total": 0, "jdk_total": 0}
    classes = 0
    start = False
    for number, line in enumerate(lines, 1):
        if not CLASS_LOAD_TAG.search(line):
            continue
        found = CLASS_LOAD.search(line)
        if not found:
            error(number, "class,load line not understood", line)
            continue
        name, source = found.group("name"), found.group("source").strip()
        classes += 1
        start = start or (classes <= 200 and name == FIRST_CLASS)
        archived = source.startswith("shared objects file")
        sources[source_kind(source)] += 1
        if index_set is None:
            continue
        kind = classify(name, source, index_set)
        if kind == "app" and not archived and not _under_app(source):
            error(number, f"application class {name} from {source}", line)
        if kind != "app" and _under_app(source):
            error(number, f"{name} loaded from {source} is not in the class index", line)
        if kind == "app":
            app["total"] += 1
            app["archived"] += int(archived)
            if name.startswith("dev.fleetrelay."):
                app["fr_total"] += 1
                app["fr_archived"] += int(archived)
        else:
            app[f"{kind}_total"] += 1
    if not start:
        error(0, f"no {FIRST_CLASS} class,load line near the start: the log lost its start or is not a class-load "
                 "log", "")
    if app is not None:
        if app["total"] == 0:
            error(0, "no application class loaded", "")
        app["ratio"] = f"{app['archived'] / app['total']:.6f}" if app["total"] else None
        app["fr_ratio"] = f"{app['fr_archived'] / app['fr_total']:.6f}" if app["fr_total"] else None
    archives, aot_linked = _archives(lines)
    return {
        "classes": classes,
        "sources": sources,
        "archives": archives,
        "app_archive_mapped": any(a["mapped"] and not a["jdk_default"] for a in archives),
        "aot_linked_classes": aot_linked,
        "app": app,
        "errors": errors,
    }


def _read_text(path):
    data = pathlib.Path(path).read_bytes()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8", "replace")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    s = sub.add_parser("summary")
    s.add_argument("file")
    s.add_argument("--index")
    o = sub.add_parser("options")
    o.add_argument("features")
    args = parser.parse_args(argv)
    try:
        if args.command == "options":
            features = [int(f) for f in args.features.split(",")]
            print(" ".join(options(features)))
            return 0
        index = read_index(args.index) if args.index else None
        result = summarize(_read_text(args.file), index)
    except (OSError, ValueError, UnicodeDecodeError, EOFError, gzip.BadGzipFile) as exc:
        print(f"classload: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
