#!/usr/bin/env python3
"""The default Java image is unchanged by the image-variant build arguments (acceptance 3).

    python3 -B default_unchanged.py                        compare the pair, head bound to the working tree
    python3 -B default_unchanged.py --head-commit <sha>    head bound to that commit's Dockerfile instead
    python3 -B default_unchanged.py --selftest             negative controls on synthetic trees

Reads default/ in this directory: per side (base, head) identity.json and images.json, per service inspect.json
(docker image inspect) and flags.txt (PrintFlagsFinal under the lab limits, first line "# image <id>"), jre.json (the
eclipse-temurin:25-jre id before the first and after the last build), the head side's build logs, and tags.json and
images/base/images.json of this directory.

Provenance first, recomputed from git and the tree: the base side was built from a clean checkout of base_sha (an
ancestor of HEAD) with the Dockerfile of that commit, under the reserved java-p52base-<base_sha 12> tags, and its
stored commands show the checkout only as <base>; the head side is the base set's Java records unchanged, built from
the Dockerfile now in the working tree; the two Dockerfiles differ and so do the image ids; every tag is in tags.json
with the recorded id; each inspect.json and flags.txt belongs to its record's image. Then: Config by JSON equality
(every key), PrintFlagsFinal byte equality except the value of SharedBaseAddress (AM5: the JVM picks it per run; the
line must be there once with its default origin, and flags-repeat.txt, a second run of each base image, shows that
nothing else changes between runs), Os, Architecture and the RootFS layer count equal, the same runtime base
image before and after, and no training step in the head build logs. The History difference is printed as
information when history files are present.

Validity over time: without options the head side is bound to the working tree's Dockerfile, so the script holds on
the image-variant package's own tree up to its merge. A later change to the Dockerfile (for example new default
values) makes it fail. To re-check later, pass --head-commit <the commit that added this directory>: the head side is
then bound to that commit's Dockerfile; the commit must contain this directory and have base_sha as an ancestor.
"""
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import tempfile

HERE = pathlib.Path(__file__).resolve().parent
DOCKERFILE = "deploy/docker/java-service.Dockerfile"
SERVICES = ("control-api", "stream-gateway", "dispatcher", "device-sim")
IDENTITY_KEYS = ("head", "clean", "fingerprint", "dockerfile_sha256")
# AM5: the one PrintFlagsFinal line that changes between two runs of the same image (the JVM picks the CDS mapping
# address per run). It is compared as present once with its default origin, never by value.
VOLATILE_LINE = re.compile(r"^\s*size_t\s+SharedBaseAddress\s+= \d+\s+\{product\} \{default\}\s*$")


def stable_flags(text, label, problems):
    """PrintFlagsFinal text with the SharedBaseAddress value masked; exactly one such line with default origin."""
    out, seen = [], 0
    for line in text.splitlines():
        if VOLATILE_LINE.match(line):
            seen += 1
            line = "SharedBaseAddress <per run> {product} {default}"
        out.append(line)
    if seen != 1:
        problems.append(f"{label}: {seen} SharedBaseAddress lines with default origin, expected 1")
    return "\n".join(out)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def git(repo, *args):
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    return proc.returncode, proc.stdout


def load(path):
    return json.loads(pathlib.Path(path).read_text())


def inspect_obj(path):
    data = load(path)
    return data[0] if isinstance(data, list) else data


def check_identity(side, identity, problems):
    before, after = identity.get("before") or {}, identity.get("after") or {}
    if any(k not in before for k in IDENTITY_KEYS) or before != after:
        problems.append(f"{side}: identity before and after the build differ or are incomplete")
    return before


def check_pair(evidence, repo, head_commit=None):
    evidence, repo = pathlib.Path(evidence), pathlib.Path(repo)
    problems = []
    info = []
    d = evidence / "default"
    base_id = load(d / "base" / "identity.json")
    head_id = load(d / "head" / "identity.json")
    base_sha = base_id.get("base_sha", "")
    b = check_identity("base", base_id, problems)
    h = check_identity("head", head_id, problems)
    if not b.get("clean"):
        problems.append("base: the base checkout was not clean")
    if b.get("head") != base_sha or not re.fullmatch(r"[0-9a-f]{40}", str(base_sha)):
        problems.append("base: identity head is not base_sha")
    code, _ = git(repo, "merge-base", "--is-ancestor", base_sha, "HEAD")
    if code != 0:
        problems.append(f"base: {base_sha[:12]} is not an ancestor of HEAD")
    code, data = git(repo, "show", f"{base_sha}:{DOCKERFILE}")
    if code != 0 or sha256(data) != b.get("dockerfile_sha256"):
        problems.append("base: the Dockerfile hash is not that of base_sha's Dockerfile")
    if head_commit is None:
        current = repo / DOCKERFILE
        head_docker = sha256(current.read_bytes()) if current.is_file() else None
        info.append("head bound to the working tree's Dockerfile")
    else:
        code, data = git(repo, "show", f"{head_commit}:{DOCKERFILE}")
        head_docker = sha256(data) if code == 0 else None
        rel = evidence.resolve().relative_to(repo.resolve()).as_posix()
        if git(repo, "cat-file", "-e", f"{head_commit}:{rel}/default_unchanged.py")[0] != 0:
            problems.append(f"head: {head_commit[:12]} does not contain this evidence directory")
        if git(repo, "merge-base", "--is-ancestor", base_sha, head_commit)[0] != 0:
            problems.append(f"head: {base_sha[:12]} is not an ancestor of {head_commit[:12]}")
        info.append(f"head bound to the Dockerfile of {head_commit[:12]}")
    if head_docker != h.get("dockerfile_sha256"):
        problems.append("head: the Dockerfile hash differs from the Dockerfile the head images were built from "
                        "(rebuild the default pair)")
    if b.get("dockerfile_sha256") == h.get("dockerfile_sha256"):
        problems.append("base and head were built from the same Dockerfile")
    base_recs = {r.get("service"): r for r in load(d / "base" / "images.json")}
    head_recs = {r.get("service"): r for r in load(d / "head" / "images.json")}
    base_set = {r.get("service"): r for r in load(evidence / "images" / "base" / "images.json")
                if r.get("side") == "java"}
    ledger = {}
    for entry in load(evidence / "tags.json"):
        ledger[entry.get("tag")] = entry
    if sorted(base_recs) != sorted(SERVICES) or sorted(head_recs) != sorted(SERVICES):
        problems.append("the pair does not cover the four services")
    jre = load(d / "jre.json")
    if not jre.get("before") or jre.get("before") != jre.get("after"):
        problems.append("the runtime base image changed between the builds")
    for service in SERVICES:
        br, hr = base_recs.get(service), head_recs.get(service)
        if br is None or hr is None:
            continue
        where = service
        if br.get("built_from") != {"kind": "commit", "value": base_sha} or br.get("git_sha") != base_sha \
                or br.get("pair") != "p52base" or br.get("tag") != f"fleetrelay-perf-{service}:java-p52base-{base_sha[:12]}":
            problems.append(f"{where}: the base record is not the base pair's build of base_sha")
        command = br.get("command") or []
        if "-f" not in command or command[command.index("-f") + 1] != f"<base>/{DOCKERFILE}" \
                or not command or command[-1] != "<base>" \
                or any(str(part).startswith("/") or str(part).startswith("~") for part in command):
            problems.append(f"{where}: the base record's command shows a path other than <base>")
        if hr.get("fingerprint") != h.get("fingerprint"):
            problems.append(f"{where}: the head record's fingerprint is not the head identity's")
        if hr != base_set.get(service):
            problems.append(f"{where}: the head record differs from the base set's Java record")
        for rec in (br, hr):
            entry = ledger.get(rec.get("tag"))
            if entry is None or entry.get("id_after") != rec.get("image_id"):
                problems.append(f"{where}: {rec.get('tag')} is not in tags.json with id {rec.get('image_id')}")
        if br.get("image_id") == hr.get("image_id"):
            problems.append(f"{where}: base and head are the same image")
        sides = {}
        for side, rec in (("base", br), ("head", hr)):
            directory = d / side / service
            inspect = inspect_obj(directory / "inspect.json")
            flags = (directory / "flags.txt").read_text()
            first, _, rest = flags.partition("\n")
            if inspect.get("Id") != rec.get("image_id"):
                problems.append(f"{where}: {side} inspect.json is of another image")
            if first != f"# image {rec.get('image_id')}":
                problems.append(f"{where}: {side} flags.txt is of another image")
            sides[side] = (inspect, stable_flags(rest, f"{where}: {side} flags.txt", problems))
            if side == "base":
                # Evidence for AM5: a second PrintFlagsFinal of the same base image differs at most in that line.
                repeat = directory / "flags-repeat.txt"
                if not repeat.is_file():
                    problems.append(f"{where}: base flags-repeat.txt missing")
                else:
                    rfirst, _, rrest = repeat.read_text().partition("\n")
                    if rfirst != first:
                        problems.append(f"{where}: base flags-repeat.txt is of another image")
                    if stable_flags(rrest, f"{where}: base flags-repeat.txt", problems) != sides[side][1]:
                        problems.append(f"{where}: two PrintFlagsFinal runs of the base image differ outside "
                                        f"SharedBaseAddress")
                    info.append(f"{service}: base PrintFlagsFinal repeated, SharedBaseAddress "
                                f"{'changed' if rrest != rest else 'unchanged'} between the two runs")
        (bi, bf), (hi, hf) = sides["base"], sides["head"]
        if bi.get("Config") != hi.get("Config"):
            keys = sorted(k for k in set(bi.get("Config") or {}) | set(hi.get("Config") or {})
                          if (bi.get("Config") or {}).get(k) != (hi.get("Config") or {}).get(k))
            problems.append(f"{where}: Config differs in {keys}")
        if bf != hf:
            problems.append(f"{where}: PrintFlagsFinal differs")
        for key in ("Os", "Architecture"):
            if bi.get(key) != hi.get(key):
                problems.append(f"{where}: {key} differs")
        if len((bi.get("RootFS") or {}).get("Layers") or []) != len((hi.get("RootFS") or {}).get("Layers") or []):
            problems.append(f"{where}: the layer count differs")
        log = d / "head" / str(hr.get("log"))
        if not log.is_file():
            problems.append(f"{where}: head build log {hr.get('log')} missing")
        elif re.search(r"\[train[ \]]", log.read_text(errors="replace")):
            problems.append(f"{where}: the default build ran a training step")
        bh, hh = d / "base" / service / "history.txt", d / "head" / service / "history.txt"
        if bh.is_file() and hh.is_file():
            extra = [l for l in hh.read_text().splitlines() if l not in bh.read_text().splitlines()]
            info.append(f"{service}: History entries only in head: {extra}")
    info.append(f"base_sha {base_sha}; Dockerfile base {b.get('dockerfile_sha256')}, head "
                f"{h.get('dockerfile_sha256')}; head fingerprint {h.get('fingerprint')}")
    return problems, info


def main(argv):
    head_commit = None
    if argv[:1] == ["--head-commit"] and len(argv) == 2:
        head_commit = argv[1]
    elif argv:
        print("usage: default_unchanged.py [--head-commit <sha>] | --selftest", file=sys.stderr)
        return 2
    code, top = git(HERE, "rev-parse", "--show-toplevel")
    if code != 0:
        print("default_unchanged.py: not inside a git tree", file=sys.stderr)
        return 2
    problems, info = check_pair(HERE, top.decode().strip(), head_commit)
    for line in info:
        print(line)
    for line in problems:
        print("FAIL", line)
    print("default_unchanged.py:", "OK" if not problems else f"{len(problems)} problems")
    return 0 if not problems else 1


# --- self-test ------------------------------------------------------------------------------------------------

def _commit(repo, message):
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=unit", "-c", "user.email=unit@example.invalid", "commit",
                    "-q", "-m", message], check=True)
    return git(repo, "rev-parse", "HEAD")[1].decode().strip()


def _write(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload if isinstance(payload, str) else json.dumps(payload, indent=1))


def _shared(n, side):
    value = {"base": 1073741824, "head": 2650800128, "repeat": 553648128}[side] + n * 4096
    return f"   size_t SharedBaseAddress                        = {value:<41} {{product}} {{default}}\n"


def synthetic(repo):
    """A git tree whose base commit and working tree hold two Dockerfiles, and a matching default/ pair."""
    repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _write(repo / DOCKERFILE, "FROM final-${SERVICE}\n")
    base_sha = _commit(repo, "base")
    _write(repo / DOCKERFILE, "FROM final-${SERVICE} AS tuned\nFROM cache-${JVM_CACHE}\n")
    evidence = repo / "docs" / "evidence" / "2026-01-01-phase5-image-variants"
    d = evidence / "default"
    base_docker = sha256(f"FROM final-${{SERVICE}}\n".encode())
    head_docker = sha256((repo / DOCKERFILE).read_bytes())
    fp = "f" * 64
    ident_b = {"head": base_sha, "clean": True, "fingerprint": "e" * 64, "dockerfile_sha256": base_docker}
    ident_h = {"head": base_sha, "clean": False, "fingerprint": fp, "dockerfile_sha256": head_docker}
    _write(d / "base" / "identity.json", {"base_sha": base_sha, "before": ident_b, "after": ident_b})
    _write(d / "head" / "identity.json", {"base_sha": base_sha, "before": ident_h, "after": ident_h})
    _write(d / "jre.json", {"image": "eclipse-temurin:25-jre", "before": "sha256:j", "after": "sha256:j"})
    base, head, tags = [], [], []
    config = {"Env": ["JAVA_TOOL_OPTIONS=-Xss512k"], "User": "fleetrelay", "Entrypoint": ["java", "-jar", "/app/app.jar"]}
    for n, service in enumerate(SERVICES):
        btag = f"fleetrelay-perf-{service}:java-p52base-{base_sha[:12]}"
        htag = f"fleetrelay-perf-{service}:java-{fp[:12]}"
        bid, hid = f"sha256:b{n}", f"sha256:h{n}"
        base.append({"service": service, "side": "java", "tag": btag, "image_id": bid,
                     "built_from": {"kind": "commit", "value": base_sha}, "git_sha": base_sha, "fingerprint": "e" * 64,
                     "command": ["docker", "build", "--progress=plain", "-f", f"<base>/{DOCKERFILE}", "--build-arg",
                                 f"SERVICE={service}", "-t", btag, "<base>"], "log": "b.log", "pair": "p52base"})
        head.append({"service": service, "side": "java", "tag": htag, "image_id": hid,
                     "built_from": {"kind": "fingerprint", "value": fp}, "git_sha": base_sha, "fingerprint": fp,
                     "command": ["docker", "build", "-t", htag], "log": f"build-{service}-java.log"})
        for side, image in (("base", bid), ("head", hid)):
            _write(d / side / service / "inspect.json", [{"Id": image, "Config": config, "Os": "linux",
                                                         "Architecture": "amd64", "RootFS": {"Layers": ["a", "b"]}}])
            _write(d / side / service / "flags.txt", f"# image {image}\n[Global flags]\n{_shared(n, side)}"
                                                      f" bool UseSerialGC = true {{product}} {{ergonomic}}\n")
        _write(d / "base" / service / "flags-repeat.txt", f"# image {bid}\n[Global flags]\n{_shared(n, 'repeat')}"
                                                         f" bool UseSerialGC = true {{product}} {{ergonomic}}\n")
        _write(d / "head" / f"build-{service}-java.log", "#5 [runtime 2/8] RUN apt-get update\n")
        tags += [{"attempt": 1, "fingerprint": fp, "base_sha": base_sha, "tag": btag, "id_after": bid},
                 {"attempt": 1, "fingerprint": fp, "base_sha": base_sha, "tag": htag, "id_after": hid}]
    _write(d / "base" / "images.json", base)
    _write(d / "head" / "images.json", head)
    go = [{"service": s, "side": "go", "tag": f"fleetrelay-perf-{s}:go-{fp[:12]}", "image_id": "sha256:g"}
          for s in SERVICES]
    _write(evidence / "images" / "base" / "images.json", go + head)
    _write(evidence / "tags.json", tags)
    _write(evidence / "default_unchanged.py", "# placeholder\n")
    return evidence, base_sha


def selftest():
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        repo = pathlib.Path(tmp) / "repo"
        evidence, base_sha = synthetic(repo)
        problems, _ = check_pair(evidence, repo)
        if problems:
            failures.append(f"the synthetic pair should pass: {problems}")
        d = evidence / "default"

        def mutate(name, path, change, head_commit=None):
            original = path.read_text()
            data = json.loads(original) if path.suffix == ".json" else original
            path.write_text(json.dumps(change(data)) if path.suffix == ".json" else change(data))
            try:
                problems, _ = check_pair(evidence, repo, head_commit)
            finally:
                path.write_text(original)
            if not problems:
                failures.append(f"{name}: passed, expected a failure")

        def env_changed(data):
            data[0]["Config"]["Env"] = ["JAVA_TOOL_OPTIONS=-Xss512k -Dx=1"]
            return data
        mutate("changed Env value", d / "head" / "dispatcher" / "inspect.json", env_changed)
        mutate("different flag line", d / "head" / "dispatcher" / "flags.txt", lambda t: t.replace("true", "false"))
        mutate("SharedBaseAddress set on the command line (AM5)", d / "head" / "dispatcher" / "flags.txt",
               lambda t: t.replace("{product} {default}", "{product} {command line}"))
        mutate("SharedBaseAddress line missing (AM5)", d / "head" / "dispatcher" / "flags.txt",
               lambda t: "\n".join(l for l in t.splitlines() if "SharedBaseAddress" not in l) + "\n")
        mutate("base repeat differs in another flag (AM5)", d / "base" / "dispatcher" / "flags-repeat.txt",
               lambda t: t.replace("true", "false"))
        repeat = d / "base" / "dispatcher" / "flags-repeat.txt"
        saved = repeat.read_text()
        repeat.unlink()
        try:
            problems, _ = check_pair(evidence, repo)
            if not problems:
                failures.append("base repeat missing (AM5): passed, expected a failure")
        finally:
            repeat.write_text(saved)
        mutate("train step in the log", d / "head" / "build-dispatcher-java.log",
               lambda t: t + "#9 [train 1/1] RUN --network=none <<'TRAIN'\n")

        def same_source(data):
            data["before"]["dockerfile_sha256"] = data["after"]["dockerfile_sha256"] = \
                load(d / "head" / "identity.json")["before"]["dockerfile_sha256"]
            return data
        mutate("base and head from the same source", d / "base" / "identity.json", same_source)
        mutate("stale head Dockerfile hash", repo / DOCKERFILE, lambda t: t + "# edited later\n")

        def not_ancestor(data):
            data["base_sha"] = "1" * 40
            return data
        mutate("base SHA not an ancestor", d / "base" / "identity.json", not_ancestor)

        def dirty(data):
            data["before"]["clean"] = data["after"]["clean"] = False
            return data
        mutate("base side recorded dirty", d / "base" / "identity.json", dirty)

        def wrong_hash(data):
            data["before"]["dockerfile_sha256"] = data["after"]["dockerfile_sha256"] = "0" * 64
            return data
        mutate("base Dockerfile hash not git show's", d / "base" / "identity.json", wrong_hash)

        def other_id(data):
            data[0]["Id"] = "sha256:other"
            return data
        mutate("inspect Id differs from images.json", d / "base" / "control-api" / "inspect.json", other_id)

        def same_ids(data):
            data[0]["image_id"] = load(d / "head" / "images.json")[0]["image_id"]
            return data
        mutate("equal base and head image ids", d / "base" / "images.json", same_ids)

        def commit_tag(data):
            data[0]["tag"] = f"fleetrelay-perf-control-api:java-{base_sha[:12]}"
            return data
        mutate("base record tag without p52base", d / "base" / "images.json", commit_tag)

        def absolute(data):
            data[0]["command"][-1] = "/srv/checkout"
            return data
        mutate("base record with an absolute path", d / "base" / "images.json", absolute)

        def head_differs(data):
            data[0]["log"] = "other.log"
            return data
        mutate("head records differ from the base set", d / "head" / "images.json", head_differs)
        mutate("tag missing from tags.json", evidence / "tags.json", lambda data: data[1:])

        def changed_before(data):
            data["after"]["fingerprint"] = "0" * 64
            return data
        mutate("identity changed during the build", d / "head" / "identity.json", changed_before)

        # --head-commit: a commit whose Dockerfile differs from the head hash fails; the right commit passes.
        wrong = _commit(repo, "head with evidence")
        (repo / DOCKERFILE).write_text("FROM other\n")
        later = _commit(repo, "a later Dockerfile")
        problems, _ = check_pair(evidence, repo)
        if not problems:
            failures.append("a later Dockerfile in the working tree should fail without --head-commit")
        problems, _ = check_pair(evidence, repo, later)
        if not problems:
            failures.append("--head-commit with a commit whose Dockerfile differs should fail")
        problems, _ = check_pair(evidence, repo, wrong)
        if problems:
            failures.append(f"--head-commit with the right commit should pass: {problems}")
    for line in failures:
        print("SELFTEST FAIL", line)
    print("default_unchanged.py --selftest:", "OK" if not failures else f"{len(failures)} failures")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(selftest() if sys.argv[1:] == ["--selftest"] else main(sys.argv[1:]))
