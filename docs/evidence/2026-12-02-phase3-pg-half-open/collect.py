#!/usr/bin/env python3
"""Collect P3-3 test evidence into this directory. Run from the repository root with python3 -B.

  collect.py detection START END COMMAND
      copies java/*/target/it-evidence/P3-3-*.tsv and the JUnit reports of the classes named in CLASSES below into
      detection-times/. TSV rows measured outside START..END are dropped: StoreHalfOpenIT and HungStoreReplyIT append
      to a file that already exists, so a copy would otherwise keep earlier runs. Writes detection-times/run.txt: the
      command, the UTC window, HEAD, the number of `git status --porcelain` lines, each copied file's modification
      time (UTC) and the SHA-256 of sources.sha256 (also written: one line per file under the three modules' src/
      trees). Image rows come from each module's target/it-evidence/container-images.tsv (written by
      ContainerImageLog while FLEETRELAY_P3_3_IMAGE_LOG=1), kept when their utc falls inside START..END.
  collect.py negative NAME EXIT START END COMMAND MODULE:CLASS...
      copies the named classes' JUnit reports into negative-controls/NAME/ and writes run.txt there, including the
      image rows of those modules from the same window.

Reports are rewritten without <properties>, <system-out> and <system-err> (they hold local paths and account
details). Text is rewritten so that no absolute path, account or host name is kept: the repository root becomes
$TREE and the home directory ~.
"""
import datetime as dt
import getpass
import hashlib
import os
import pathlib
import socket
import subprocess
import sys
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True
HERE = pathlib.Path(__file__).resolve().parent
ROOT = pathlib.Path.cwd().resolve()
MODULES = ["java/fleetrelay-store", "java/dispatcher", "java/control-api"]
CLASSES = {
    "fleetrelay-store": ["StoreHalfOpenIT", "StoreLoginBoundTest", "StoreLoginOptionsTest", "StoreShutdownTest",
                         "OpenCancelIT"],
    "control-api": ["HungStoreReplyIT"],
    "dispatcher": ["LeadershipHalfOpenIT", "DispatcherPostgresHalfOpenIT", "DispatcherLoginTimeoutIT",
                   "DispatcherStartupSignalIT"],
}


def scrub(text):
    home = str(pathlib.Path.home())
    for old, new in ((str(ROOT), "$TREE"), (home, "~"), (getpass.getuser(), "<user>"),
                     (socket.gethostname(), "<host>")):
        if old:
            text = text.replace(old, new)
    return text


def utc(ts):
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def report(module, cls):
    found = []
    for kind in ("surefire-reports", "failsafe-reports"):
        found.extend((ROOT / "java" / module / "target" / kind).glob(f"TEST-*.{cls}.xml"))
    if not found:
        return None
    # A class can leave an older report in the other plugin's directory. Keep the one this run wrote.
    return max(found, key=lambda p: p.stat().st_mtime)


def clean_report(src, dst):
    root = ET.parse(src).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    for suite in suites:
        for child in list(suite):
            if child.tag in ("properties", "system-out", "system-err"):
                suite.remove(child)
        for case in suite.findall("testcase"):
            for child in list(case):
                if child.tag in ("system-out", "system-err"):
                    case.remove(child)
                else:
                    if child.text:
                        child.text = scrub(child.text)
                    for k, v in list(child.attrib.items()):
                        child.attrib[k] = scrub(v)
    dst.write_text(scrub(ET.tostring(root, encoding="unicode")) + "\n")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def sources_sha():
    lines = []
    for module in MODULES:
        for p in sorted((ROOT / module / "src").rglob("*")):
            if p.is_file():
                lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(ROOT)}")
    return "\n".join(lines) + "\n"


def header(out, start, end, command):
    lines = [f"command\t{scrub(command)}", f"start\t{start}", f"end\t{end}"]
    mutation = os.environ.get("P33_MUTATION")
    if mutation:
        # A scratch copy of the tree (no git) with the named patch applied.
        return lines + [f"mutation\t{mutation}"]
    porcelain = git("status", "--porcelain")
    return lines + [f"head\t{git('rev-parse', 'HEAD').strip()}", f"porcelain_lines\t{len(porcelain.splitlines())}"]


def windowed_tsv(text, start, end):
    """Keep the header and the rows whose utc falls inside the detection window (second resolution)."""
    lines = [line for line in text.splitlines() if line]
    if not lines:
        return ""
    head = lines[0].split("\t")
    if "utc" not in head:
        return "\n".join(lines) + "\n"
    index = head.index("utc")
    lo, hi = start[:19], end[:19]
    kept = [lines[0]]
    for line in lines[1:]:
        cols = line.split("\t")
        stamp = cols[index][:19] if index < len(cols) else ""
        if lo <= stamp <= hi:
            kept.append(line)
    return "\n".join(kept) + "\n"


def image_rows(modules, start, end):
    """container-images.tsv rows of these modules whose utc is inside the run (second resolution)."""
    rows = []
    for module in modules:
        path = ROOT / "java" / module / "target" / "it-evidence" / "container-images.tsv"
        if not path.is_file():
            sys.exit(f"collect: no container image log for {module}")
        kept = windowed_tsv(path.read_text(), start, end).splitlines()
        rows.extend("image\t" + line for line in kept[1:] if line)
    if not rows:
        sys.exit("collect: no container image rows inside the run window")
    return rows


def detection(start, end, command):
    out = HERE / "detection-times"
    out.mkdir(exist_ok=True)
    lines = header(out, start, end, command)
    lines.extend(image_rows(["fleetrelay-store", "dispatcher", "control-api"], start, end))
    for module, classes in CLASSES.items():
        for cls in classes:
            src = report(module, cls)
            if src is None:
                sys.exit(f"collect: no report for {module} {cls}")
            dst = out / f"{module}.{cls}.xml"
            clean_report(src, dst)
            lines.append(f"report\t{dst.name}\t{utc(src.stat().st_mtime)}")
    for tsv in sorted(ROOT.glob("java/*/target/it-evidence/P3-3-*.tsv")):
        module = tsv.relative_to(ROOT).parts[1]
        dst = out / f"{module}.{tsv.name}"
        dst.write_text(windowed_tsv(scrub(tsv.read_text()), start, end))
        lines.append(f"tsv\t{dst.name}\t{utc(tsv.stat().st_mtime)}")
    sha = sources_sha()
    (out / "sources.sha256").write_text(sha)
    lines.append(f"sources_sha256\t{hashlib.sha256(sha.encode()).hexdigest()}")
    (out / "run.txt").write_text("\n".join(lines) + "\n")


def negative(name, exit_code, start, end, command, targets):
    out = HERE / "negative-controls" / name
    out.mkdir(parents=True, exist_ok=True)
    lines = header(out, start, end, command)
    lines.append(f"exit\t{exit_code}")
    modules = []
    for target in targets:
        module = target.split(":")[0]
        if module not in modules:
            modules.append(module)
    lines.extend(image_rows(modules, start, end))
    for target in targets:
        module, cls = target.split(":")
        src = report(module, cls)
        if src is None:
            sys.exit(f"collect: no report for {module} {cls}")
        dst = out / f"{module}.{cls}.xml"
        clean_report(src, dst)
        lines.append(f"report\t{dst.name}\t{utc(src.stat().st_mtime)}")
    sha = sources_sha()
    lines.append(f"sources_sha256\t{hashlib.sha256(sha.encode()).hexdigest()}")
    (out / "run.txt").write_text("\n".join(lines) + "\n")


def main():
    if sys.argv[1] == "detection":
        detection(sys.argv[2], sys.argv[3], sys.argv[4])
    elif sys.argv[1] == "negative":
        negative(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6], sys.argv[7:])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
