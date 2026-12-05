#!/usr/bin/env python3
"""Check that every command of the runbook's Java section was run (or config-checked) with exit 0, as recorded here.

Run from the repository root: python3 -B docs/evidence/<this directory>/check.py [--archive-only]

1. Reads docs/runbook.md between `<!-- java-runbook -->` and `<!-- /java-runbook -->`, takes every fenced `bash`
   block, joins backslash continuations, and keeps every non-empty line that is not a comment: the section's commands.
2. Reads every transcript in commands/. A transcript starts with `# runbook: <command>`, `# mode: run` or
   `# mode: config-check`, `# cwd: <repo>`, `# started: <UTC>`, then `$ <executed command>`, the combined output, and
   ends with `# finished: <UTC>` and `# exit: <code>`.
3. Each section command has exactly one transcript whose `# runbook:` line is that command, and each transcript
   belongs to a section command (a changed or removed command leaves a stale transcript, which fails).
   - mode run: the executed command is the section command itself;
   - mode config-check: allowed only for the compose demo (a `docker compose` command ending in `up --build -d` or
     `down`, which binds or manages fixed host ports); the executed command is the same command with that ending
     replaced by `config -q`.
   Every transcript ends with `# exit: 0`.
4. Lab runner commands (java/scripts/lab-run, lab-failover, console-e2e): the transcript prints
   `<runner>: <label> exit 0 (passed)`, and attempts/<label>.run.txt (the attempt's run.json, local paths rewritten)
   records the same runner and label, verdict passed, exit code 0, the code fingerprint the README states, an output
   directory ending in build/<runner>/<label>, and the image set per service that the command's options select:
   - lab-run: --image-set for every service, then each --service SERVICE=SET;
   - lab-failover: --gateway-a and --gateway-b for the two gateways, --rest for control-api, dispatcher, device-sim;
   - console-e2e: --image-set for every service.
   Each of the five services' image name starts with that set's prefix (go: fleetrelay-lab-, java: fleetrelay-java-),
   and the record's `services` map, when it has one, equals the selection.
   attempts/ledger.txt (the attempt ledger, local paths rewritten) has a start line and an end line for that runner and
   label with the record's start time, and the end line says verdict passed, exit code 0.
5. README.md lists every section command and states the code fingerprint; no file here contains `/home/`.
6. That fingerprint equals labkit.fingerprint() of the working tree: java/scripts/labkit.py's SHA-256 over every
   tracked and untracked non-ignored file except docs/ and README.md, so it holds on any tree whose code outside docs/
   equals the tree the commands ran on. --archive-only skips this item, for reading the archive on a later tree.

Exit 0 when everything holds, 1 otherwise.
"""
import json
import pathlib
import re
import shlex
import sys

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
RUNNERS = ("java/scripts/lab-run", "java/scripts/lab-failover", "java/scripts/console-e2e")
DEMO_END = re.compile(r"\s(up --build -d|down)$")
SERVICES = ("control-api", "gateway-a", "gateway-b", "dispatcher", "device-sim")
PREFIX = {"go": "fleetrelay-lab-", "java": "fleetrelay-java-"}


def option(words, name):
    return words[words.index(name) + 1] if name in words and words.index(name) + 1 < len(words) else None


def selection(runner, words):
    """Image set per service that the runner's options select; None when an option is missing or unknown."""
    if runner in ("lab-run", "console-e2e"):
        base = option(words, "--image-set")
        sel = {s: base for s in SERVICES}
        if runner == "lab-run":
            for i, w in enumerate(words[:-1]):
                if w == "--service":
                    svc, _, val = words[i + 1].partition("=")
                    if svc not in sel:
                        return None
                    sel[svc] = val
    else:
        rest = option(words, "--rest")
        sel = {"control-api": rest, "gateway-a": option(words, "--gateway-a"),
               "gateway-b": option(words, "--gateway-b"), "dispatcher": rest, "device-sim": rest}
    return sel if all(v in PREFIX for v in sel.values()) else None


def ledger_lines():
    path = HERE / "attempts" / "ledger.txt"
    if not path.is_file():
        return []
    out = []
    for line in path.read_text().splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            out.append({})
    return out


def section_commands():
    text = (ROOT / "docs/runbook.md").read_text()
    m = re.search(r"<!-- java-runbook -->(.*)<!-- /java-runbook -->", text, re.S)
    if not m:
        return None
    blocks = re.findall(r"```bash\n(.*?)```", m.group(1), re.S)
    joined = re.sub(r"\\\n", " ", "\n".join(blocks))
    return [ln.strip() for ln in joined.split("\n") if ln.strip() and not ln.strip().startswith("#")]


def parse_transcript(path):
    lines = path.read_text().split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    head = {}
    for key, line in zip(("runbook", "mode", "cwd", "started"), lines[:4]):
        prefix = f"# {key}: "
        if not line.startswith(prefix):
            return None, f"{path.name}: line for {key!r} missing"
        head[key] = line[len(prefix):]
    if len(lines) < 7 or not lines[4].startswith("$ "):
        return None, f"{path.name}: executed command line missing"
    head["executed"] = lines[4][2:]
    if not lines[-2].startswith("# finished: ") or not re.fullmatch(r"# exit: -?\d+", lines[-1]):
        return None, f"{path.name}: footer missing"
    head["exit"] = int(lines[-1].split(": ")[1])
    head["body"] = lines[5:-2]
    return head, None


def main(argv):
    problems = []
    commands = section_commands()
    if not commands:
        print("FAIL: no runbook section or no command in it")
        return 1
    transcripts = {}
    for path in sorted((HERE / "commands").glob("*.txt")):
        head, err = parse_transcript(path)
        if err:
            problems.append(err)
            continue
        transcripts.setdefault(head["runbook"], []).append((path.name, head))
    readme_path = HERE / "README.md"
    readme = readme_path.read_text() if readme_path.is_file() else ""
    if not readme:
        problems.append("README.md missing or empty")
    fp = re.search(r"[Cc]ode fingerprint[^`]*`([0-9a-f]{64})`", readme)
    fingerprint = fp.group(1) if fp else None
    if not fingerprint:
        problems.append("README.md: code fingerprint missing")
    ledger = ledger_lines()
    for cmd in commands:
        found = transcripts.pop(cmd, [])
        if len(found) != 1:
            problems.append(f"{len(found)} transcripts for: {cmd}")
            continue
        name, head = found[0]
        if head["mode"] == "run":
            if head["executed"] != cmd:
                problems.append(f"{name}: executed command differs from the section")
        elif head["mode"] == "config-check":
            m = DEMO_END.search(cmd)
            if not (cmd.startswith("docker compose ") and m):
                problems.append(f"{name}: config-check is only for the compose demo's up/down lines")
            elif head["executed"] != cmd[: m.start()] + " config -q":
                problems.append(f"{name}: config check does not use the section command's compose files")
        else:
            problems.append(f"{name}: unknown mode {head['mode']!r}")
        if head["exit"] != 0:
            problems.append(f"{name}: exit {head['exit']}")
        if f"`{cmd}`" not in readme and cmd not in readme:
            problems.append(f"README.md does not list: {cmd}")
        words = shlex.split(cmd)
        if words and words[0] in RUNNERS:
            runner = words[0].rsplit("/", 1)[1]
            label = words[words.index("--label") + 1] if "--label" in words else None
            if f"{runner}: {label} exit 0 (passed)" not in head["body"]:
                problems.append(f"{name}: no '{runner}: {label} exit 0 (passed)' line")
            rec_path = HERE / "attempts" / f"{label}.run.txt"
            if not rec_path.is_file():
                problems.append(f"attempts/{label}.run.txt: missing")
                continue
            try:
                rec = json.loads(rec_path.read_text())
            except ValueError as exc:
                problems.append(f"attempts/{label}.run.txt: not JSON ({exc})")
                continue
            for key, want in (("runner", runner), ("label", label), ("verdict", "passed"), ("exit_code", 0),
                              ("fingerprint", fingerprint)):
                if rec.get(key) != want:
                    problems.append(f"attempts/{label}.run.txt: {key} is {rec.get(key)!r}, expected {want!r}")
            if not str(rec.get("out", "")).endswith(f"build/{runner}/{label}"):
                problems.append(f"attempts/{label}.run.txt: out is {rec.get('out')!r}, expected build/{runner}/{label}")
            sel = selection(runner, words)
            if sel is None:
                problems.append(f"{name}: cannot derive the service selection from the command's options")
            else:
                images = rec.get("images") or {}
                for svc, val in sel.items():
                    image = (images.get(svc) or {}).get("name", "")
                    if not image.startswith(PREFIX[val]):
                        problems.append(f"attempts/{label}.run.txt: {svc} image {image!r} is not the {val} set")
                if "services" in rec and rec["services"] != sel:
                    problems.append(f"attempts/{label}.run.txt: services {rec['services']!r} differ from the command's {sel!r}")
            start = rec.get("start")
            mine = [e for e in ledger if e.get("runner") == runner and e.get("label") == label and e.get("start") == start]
            starts = [e for e in mine if e.get("event") == "start"]
            ends = [e for e in mine if e.get("event") == "end"]
            if len(starts) != 1:
                problems.append(f"attempts/ledger.txt: {len(starts)} start lines for {runner} {label} at {start}")
            if len(ends) != 1:
                problems.append(f"attempts/ledger.txt: {len(ends)} end lines for {runner} {label} at {start}")
            elif ends[0].get("verdict") != "passed" or ends[0].get("exit_code") != 0:
                problems.append(f"attempts/ledger.txt: end line for {label} is {ends[0].get('verdict')!r}, exit {ends[0].get('exit_code')!r}")
    for cmd, found in transcripts.items():
        for name, _ in found:
            problems.append(f"{name}: stale transcript, not a command of the section: {cmd}")
    for path in HERE.rglob("*"):
        if path.is_file() and b"/home/" in path.read_bytes() and path.name != "check.py":
            problems.append(f"{path.relative_to(HERE)}: contains /home/")
    if "--archive-only" not in argv and fingerprint:
        sys.path.insert(0, str(ROOT / "java/scripts"))
        import labkit  # noqa: E402

        current = labkit.fingerprint(ROOT)
        if current != fingerprint:
            problems.append(f"working tree fingerprint {current} differs from the README's (--archive-only skips this)")
    for p in problems:
        print("FAIL:", p)
    if problems:
        return 1
    print(f"ok: {len(commands)} section commands, each with an exit-0 transcript")
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.exit(main(sys.argv[1:]))
