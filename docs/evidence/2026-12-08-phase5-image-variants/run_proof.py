#!/usr/bin/env python3
"""Self-test of the image variants: builds, the default-image pair, the proof runs, and publication here.

    python3 -B run_proof.py --base-checkout <clean checkout of the base commit>
    python3 -B run_proof.py --cleanup        remove the images-tool tags this self-test created
                                             (once the package is merged)
    python3 -B run_proof.py --rewrite-published
                                             apply the path rule below to the attempts already published

Paths: the files this driver writes itself (images.json copies, whose default-mode records keep the images tool's
absolute build command, build logs, history, flags) get labkit.publish's rule when an attempt ends: the repository
root becomes <repo> and other home directories ~ (runs/ is published by labkit.publish itself).

Run from the package's worktree, outside any exclusive measurement window. Each tool takes the host lab lock
itself. Labels are p5-2-st-a<n>-... (no manifest). One run is one attempt n of the self-test; it is published at the
top of this directory, and the previous top-level attempt moves to superseded/attempt-<k>/ first. Every attempt
stays, failed ones included.

Steps of an attempt:
  0. refuse a clean worktree (every tag would carry a commit id: a measurement package's name); the base checkout
     must be clean and its HEAD (base_sha) an ancestor of HEAD
  1. eclipse-temurin:25-jre id; the base pair (`images --base-pair --root <base checkout> --side java`) with the base
     tree's identity before and after; the base set (`images --side both`) with the worktree's identity before and
     after; the runtime base id again
  2. the default pair under default/: identity.json, images.json, per service inspect.json, flags.txt (first line
     "# image <id>", then perfkit's PrintFlagsFinal under the lab limits of the service's expected_stack row with the
     image's own JAVA_TOOL_OPTIONS), for the base side also flags-repeat.txt (a second run of the same image, AM5),
     and history.txt; the head side's build logs; images/plain/images.json: the base set with the probe's
     application digests and class index added to each Java record (no build), for the plain control
  3. variants (each with --base of the base set): cds and aot for the four services, java21 and java25 (release-21
     gateway), opts (gateway, -Xss384k); inspect-<service>.json per variant image; classver-java21.json
  4. mismatch runs (5.4) on the cds and aot gateway images
  5. perf runs (Java-only, one per family: plain, cds, aot, java21, java25, opts) with the class+load/cds/aot/os log
     appended to every Java container's options, and a measure callback that records, per Java container, the JVM's
     pid (jvmrec.java_pid_script, exactly one), cmdline, maps, log, /app/native and /app/cache listings, the archive
     digest, train-flags.txt and the training logs, the image id and docker logs
  6. startup once per HTTP variant service; lab-run once per family (cds, aot, java21) with both gateways Java
  7. archive-coverage.json (check.coverage_row), proof.json, index.json

Before every images-tool call the planned tags (from --dry-run) must match the allowed patterns of check.tag_allowed
for this attempt's fingerprint and base SHA; tags.json records, per tag, whether it existed before and its ids before
and after (AM3: with the attempt, fingerprint and base SHA).
"""
import argparse
import datetime as dt
import gzip
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path[:0] = [str(ROOT / "java" / "scripts"), str(ROOT / "java" / "perf"), str(HERE)]
sys.dont_write_bytecode = True
import labkit  # noqa: E402
import perfkit  # noqa: E402
import jvmrec  # noqa: E402
import check  # noqa: E402

TOOL = ROOT / "java" / "perf" / "images"
STARTUP = ROOT / "java" / "perf" / "startup"
LAB_RUN = ROOT / "java" / "scripts" / "lab-run"
DOCKERFILE = "deploy/docker/java-service.Dockerfile"
WORK = ROOT / "build" / "p52-proof"
JRE = "eclipse-temurin:25-jre"
KEEP = set(check.SCRIPTS) | {"proof.json", "tags.json", "index.json", "superseded"}
VARIANTS = check.VARIANTS
DEVICE_SIDE = {"plain": "java", "cds": "java", "aot": "java", "java21": "go", "java25": "go", "opts": "go"}
STARTUP_SERVICES = check.STARTUP_SERVICES
LAB_FAMILIES = check.LAB_FAMILIES
JVM_LOG = "/tmp/p52-jvm.log"


def utc():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_images_tool():
    loader = importlib.machinery.SourceFileLoader("perf_images", str(TOOL))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


images_tool = load_images_tool()


def run(argv, timeout=3 * 3600):
    proc = subprocess.run([str(a) for a in argv], capture_output=True, timeout=timeout)
    return proc.returncode, proc.stdout, proc.stderr.decode(errors="replace")


def tree_identity(tree):
    tree = pathlib.Path(tree)
    return {"head": labkit.git_head(tree), "clean": labkit.git_status(tree).strip() == "",
            "fingerprint": labkit.fingerprint(tree), "dockerfile_sha256": labkit.sha256_file(tree / DOCKERFILE)}


def env_value(inspect, name):
    return check.env_value(inspect, name)


def inspect_json(tag):
    code, out, err = run(["docker", "image", "inspect", tag], timeout=120)
    if code != 0:
        raise labkit.SetupError(f"docker image inspect {tag}: {err.strip()}")
    return json.loads(out)


# --- tag ledger (5.0, AM3) -------------------------------------------------------------------------------------

class Ledger:
    def __init__(self, path, attempt, fingerprint, base_sha):
        self.path, self.attempt, self.fingerprint, self.base_sha = path, attempt, fingerprint, base_sha

    def entries(self):
        return json.loads(self.path.read_text()) if self.path.is_file() else []

    def call(self, argv, what):
        """Plan the tags of one images-tool call, check them, record before/after ids, run the call."""
        code, out, err = run([sys.executable, "-B", TOOL, *argv, "--dry-run"], timeout=600)
        if code != 0:
            raise labkit.SetupError(f"images --dry-run for {what} exited {code}: {err.strip()}")
        tags = []
        for line in out.decode().splitlines():
            parts = line.split()
            if "-t" in parts:
                tags.append(parts[parts.index("-t") + 1])
        if not tags:
            raise labkit.SetupError(f"images --dry-run for {what} planned no tag")
        for tag in tags:
            if not check.tag_allowed(tag, self.fingerprint, self.base_sha):
                raise labkit.SetupError(f"{what}: planned tag {tag} is outside this self-test's names")
        before = {tag: labkit.image_id(tag) for tag in tags}
        code, out, err = run([sys.executable, "-B", TOOL, *argv])
        after = {tag: labkit.image_id(tag) for tag in tags}
        entries = self.entries()
        for tag in tags:
            entries.append({"attempt": self.attempt, "fingerprint": self.fingerprint, "base_sha": self.base_sha,
                            "call": what, "tag": tag, "existed_before": before[tag] is not None,
                            "id_before": before[tag], "id_after": after[tag], "exit_code": code})
        labkit.write_json(self.path, entries)
        if code != 0:
            raise labkit.SetupError(f"images for {what} exited {code}: {err.strip()[-2000:]}")


# --- per run measure callback ----------------------------------------------------------------------------------

def compose_containers(project):
    code, out, err = run(["docker", "ps", "--filter", f"label=com.docker.compose.project={project}", "--format",
                          '{{.Names}}\t{{.Label "com.docker.compose.service"}}'], timeout=60)
    if code != 0:
        raise labkit.SetupError(f"docker ps: {err.strip()}")
    found = {}
    for line in out.decode().splitlines():
        name, _, service = line.partition("\t")
        if service in check.CONTAINER_SERVICE:
            found[service] = name
    return found


def exec_bytes(container, script):
    code, out, err = run(["docker", "exec", container, "sh", "-c", script], timeout=120)
    if code != 0:
        raise labkit.SetupError(f"docker exec {container}: exit {code}: {err.strip()}")
    return out


def make_measure(java_containers, out_dir_of):
    def measure(attempt, _records):
        project = labkit.project_name(attempt.label)
        names = compose_containers(project)
        for container in java_containers:
            name = names.get(container)
            if name is None:
                raise labkit.SetupError(f"no container for {container}")
            target = out_dir_of(attempt) / "p52" / container
            target.mkdir(parents=True, exist_ok=True)
            deadline = time.monotonic() + 120
            while b"class,load" not in exec_bytes(name, f"head -c 65536 {JVM_LOG} 2>/dev/null || true"):
                if time.monotonic() > deadline:
                    raise labkit.SetupError(f"{container}: no class+load log")
                time.sleep(1)
            pids = exec_bytes(name, jvmrec.java_pid_script()).decode().split()
            if len(pids) != 1:
                raise labkit.SetupError(f"{container}: expected one java process, found {pids}")
            pid = pids[0]
            (target / "pid.txt").write_text(pid + "\n")
            (target / "cmdline.txt").write_bytes(exec_bytes(name, f"cat /proc/{pid}/cmdline"))
            (target / "maps.txt").write_bytes(exec_bytes(name, f"cat /proc/{pid}/maps"))
            (target / "jvm.log.gz").write_bytes(gzip.compress(exec_bytes(name, f"cat {JVM_LOG}"), mtime=0))
            (target / "ls.txt").write_bytes(exec_bytes(name, "ls -l /app/native /app/cache 2>&1; true"))
            digest = exec_bytes(name, "sha256sum /app/cache/app.* 2>/dev/null; true")
            if digest.strip():
                (target / "cache-sha256.txt").write_bytes(digest)
                (target / "train-flags.txt").write_bytes(exec_bytes(name, "cat /app/cache/train-flags.txt"))
                # The training JVMs' unified-logging output (cds, aot), for the native-access check of P5-2.md.
                for log in exec_bytes(name, "ls /app/cache").decode().split():
                    if log.startswith("train-jvm-") and log.endswith(".log"):
                        (target / f"{log}.gz").write_bytes(
                            gzip.compress(exec_bytes(name, f"cat /app/cache/{log}"), mtime=0))
            code, out, _ = run(["docker", "inspect", "--format", "{{.Image}}", name], timeout=60)
            (target / "image.txt").write_text(out.decode().strip() + "\n")
            code, out, err = run(["docker", "logs", name], timeout=120)
            (target / "docker-logs.txt.gz").write_bytes(gzip.compress(out + err.encode(), mtime=0))
        return None
    return measure


# --- the attempt -------------------------------------------------------------------------------------------------

def proof_record(evidence):
    path = evidence / "proof.json"
    return json.loads(path.read_text()) if path.is_file() else {"attempts": []}


def supersede_top(evidence, proof):
    """Move the current top-level attempt to superseded/attempt-<k>/."""
    current = [a for a in proof["attempts"] if a.get("dir") == "."]
    if not current:
        return
    k = current[0]["n"]
    target = evidence / "superseded" / f"attempt-{k}"
    target.mkdir(parents=True, exist_ok=False)
    for entry in sorted(evidence.iterdir()):
        if entry.name not in KEEP:
            shutil.move(str(entry), str(target / entry.name))
    current[0]["dir"] = f"superseded/attempt-{k}"


def publish_run(runner, label, work):
    source = labkit.default_out(ROOT, runner, label)
    if not source.is_dir():
        return None
    code, report = labkit.publish(source, work / "runs" / label, ROOT, ledger_path=labkit.resolve_ledger(label))
    if code != 0:
        raise labkit.SetupError(f"publish {label}: {report}")
    return f"runs/{label}"


def lab_limits(images_path):
    env = perfkit.stack_environment(os.environ, "java", "java", images_path)
    rows = perfkit.expected_stack(perfkit.merged_config(ROOT, None, env=env, include_stack=False), cpuset_plan="lab")
    return rows


def default_pair(work, label, base_pair_json, base_set_json, ident_base, ident_head, jre):
    d = work / "default"
    (d / "base").mkdir(parents=True, exist_ok=True)
    (d / "head").mkdir(parents=True, exist_ok=True)
    labkit.write_json(d / "jre.json", {"image": JRE, **jre})
    labkit.write_json(d / "base" / "identity.json", {"base_sha": ident_base["before"]["head"], **ident_base})
    labkit.write_json(d / "head" / "identity.json", {"base_sha": ident_base["before"]["head"], **ident_head})
    base_recs = json.loads(base_pair_json.read_text())
    head_recs = [r for r in json.loads(base_set_json.read_text()) if r["side"] == "java"]
    if base_pair_json.parent != d / "base":
        shutil.copy(base_pair_json, d / "base" / "images.json")
    labkit.write_json(d / "head" / "images.json", head_recs)
    rows = lab_limits(base_set_json)
    row_of = {"control-api": "control-api", "stream-gateway": "gateway-a", "dispatcher": "dispatcher",
              "device-sim": "device-1"}
    n = 0
    for side, recs in (("base", base_recs), ("head", head_recs)):
        for rec in recs:
            target = d / side / rec["service"]
            target.mkdir(parents=True, exist_ok=True)
            inspect = inspect_json(rec["tag"])
            (target / "inspect.json").write_text(json.dumps(inspect, indent=1) + "\n")
            n += 1
            flags = perfkit.print_flags_final(rec["tag"], env_value(inspect, "JAVA_TOOL_OPTIONS"), label, n,
                                              limits=rows[row_of[rec["service"]]])
            (target / "flags.txt").write_text(f"# image {rec['image_id']}\n{flags}")
            if side == "base":
                # AM5: a second run of the same image shows which PrintFlagsFinal line changes per run.
                n += 1
                again = perfkit.print_flags_final(rec["tag"], env_value(inspect, "JAVA_TOOL_OPTIONS"), label, n,
                                                  limits=rows[row_of[rec["service"]]])
                (target / "flags-repeat.txt").write_text(f"# image {rec['image_id']}\n{again}")
            code, out, _ = run(["docker", "history", "--no-trunc", "--format", "{{.CreatedBy}}", rec["tag"]], 120)
            (target / "history.txt").write_bytes(out)
            if side == "head":
                shutil.copy(base_set_json.parent / rec["log"], d / "head" / rec["log"])


def plain_set(work, label, base_set):
    """images/plain/images.json: the base set's records, each Java one with the probe's app_sha256, app_jar_sha256
    and class index added (as the images tool adds them to records copied with --base), for the plain control's
    coverage row (5.3a). Same images, same tags: no build."""
    out = work / "images" / "plain"
    out.mkdir(parents=True, exist_ok=True)
    counter = [0]
    result = []
    for rec in json.loads(base_set.read_text()):
        rec = dict(rec, from_base="images/base/images.json")
        if rec["side"] == "java":
            fields = images_tool.probe_image(images_tool.Docker(), rec["tag"], label, counter, "none", out)
            rec.update(app_sha256=fields["app_sha256"], app_jar_sha256=fields["app_jar_sha256"],
                       app_class_index=fields["app_class_index"])
        result.append(rec)
    labkit.write_json(out / "images.json", result)
    return out / "images.json"


def mismatch_runs(work, label, records):
    d = work / "mismatch"
    d.mkdir(parents=True, exist_ok=True)
    rows = []
    n = 0
    for kind, flag in (("cds", "-Xshare:on"), ("aot", "-XX:AOTMode=on")):
        rec = next(r for r in records[kind] if r["service"] == "stream-gateway" and r.get("variant") == kind)
        jto = env_value(inspect_json(rec["tag"]), "JAVA_TOOL_OPTIONS")
        for mode, options in (("auto", jto), ("on", f"{jto} {flag}")):
            n += 1
            name = f"frj-{label}-mm-{n}"
            argv = ["docker", "run", "--rm", "--name", name, "--pull", "never", "--network", "none",
                    "-e", f"JAVA_TOOL_OPTIONS={options}", "--entrypoint", "java", rec["tag"], "-version"]
            code, out, err = run(argv, timeout=300)
            run(["docker", "rm", "-f", name], timeout=60)
            output = f"{kind}-{mode}.txt"
            (d / output).write_bytes(out + err.encode())
            rows.append({"kind": kind, "mode": mode, "exit_code": code, "output": output, "argv": argv})
    labkit.write_json(d / "mismatch.json", rows)


def rewrite_paths(directory, skip=("runs",)):
    """labkit.publish's path rule for the files this driver writes itself (images.json copies, build logs, history,
    flags): the repository root becomes <repo> and any other home-directory prefix ~. A gzip file is rewritten inside
    and compressed once again. runs/ holds labkit.publish's own copies and is skipped. Returns {path: rewrites}."""
    directory = pathlib.Path(directory)
    changed = {}
    for path in sorted(directory.rglob("*")):
        rel = path.relative_to(directory)
        if not path.is_file() or path.is_symlink() or (rel.parts and rel.parts[0] in skip):
            continue
        if path.name in check.SCRIPTS or path.name == "index.json":
            continue
        data = path.read_bytes()
        packed = data[:2] == b"\x1f\x8b"
        inner = gzip.decompress(data) if packed else data
        shown, count = labkit.rewrite_text(inner, ROOT)
        if count:
            path.write_bytes(gzip.compress(shown, mtime=0) if packed else shown)
            changed[rel.as_posix()] = count
    return changed


def rewrite_published(evidence):
    """Apply rewrite_paths to every published attempt (top level and superseded/attempt-<n>), record the files and
    counts in proof.json under paths_rewritten, and rebuild index.json."""
    proof = proof_record(evidence)
    for entry in proof["attempts"]:
        base = evidence if entry["dir"] == "." else evidence / entry["dir"]
        skip = ("runs", "superseded") if entry["dir"] == "." else ("runs",)
        changed = rewrite_paths(base, skip=skip)
        if changed:
            entry.setdefault("paths_rewritten", []).append({"utc": utc(), "files": changed})
        print(json.dumps({"attempt": entry["n"], "files": len(changed), "rewrites": sum(changed.values())}))
    labkit.write_json(evidence / "proof.json", proof)
    labkit.write_json(evidence / "index.json", check.build_index(evidence))
    return 0


def attempt_run(base_checkout, evidence, note=None):
    if labkit.git_status(ROOT).strip() == "":
        raise SystemExit("run_proof: the worktree is clean; every tag would carry a commit id (refused)")
    base_checkout = pathlib.Path(base_checkout).resolve()
    proof = proof_record(evidence)
    n = max([a["n"] for a in proof["attempts"]] + [0]) + 1
    base_sha = labkit.git_head(base_checkout)
    if labkit.git_status(base_checkout).strip():
        raise SystemExit("run_proof: the base checkout is not clean")
    if subprocess.run(["git", "-C", str(ROOT), "merge-base", "--is-ancestor", base_sha, "HEAD"]).returncode != 0:
        raise SystemExit("run_proof: the base checkout's HEAD is not an ancestor of HEAD")
    fingerprint = labkit.fingerprint(ROOT)
    work = WORK / f"attempt-{n}"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    ledger = Ledger(evidence / "tags.json", n, fingerprint, base_sha)
    prefix = f"p5-2-st-a{n}"
    rec = {"n": n, "dir": ".", "start": utc(), "end": None, "fingerprint": fingerprint,
           "git_sha": labkit.git_head(ROOT), "base_sha": base_sha, "dirty": True, "outcome": "failed", "error": None,
           "note": note, "sets": {}, "runs": []}
    try:
        jre = {"before": labkit.image_id(JRE)}
        base_json = work / "default" / "base" / "images.json"
        ident_base = {"before": tree_identity(base_checkout)}
        ledger.call(["--base-pair", "--root", base_checkout, "--side", "java", "--out", base_json], "base-pair")
        ident_base["after"] = tree_identity(base_checkout)
        base_set = work / "images" / "base" / "images.json"
        ident_head = {"before": tree_identity(ROOT)}
        ledger.call(["--side", "both", "--out", base_set], "base-set")
        ident_head["after"] = tree_identity(ROOT)
        jre["after"] = labkit.image_id(JRE)
        rec["sets"]["base"] = "images/base/images.json"
        default_pair(work, f"{prefix}-flags", base_json, base_set, ident_base, ident_head, jre)
        records = {"base": json.loads(base_set.read_text())}
        plain_set(work, f"{prefix}-plainidx", base_set)
        rec["sets"]["plain"] = "images/plain/images.json"
        for name, services, args in VARIANTS:
            out = work / "images" / name / "images.json"
            argv = ["--variant", name, "--label", f"{prefix}-img-{name}", "--base", base_set, "--out", out]
            for service in services:
                argv += ["--service", service]
            for arg in args:
                argv += ["--build-arg", arg]
            ledger.call(argv, f"variant-{name}")
            rec["sets"][name] = f"images/{name}/images.json"
            records[name] = json.loads(out.read_text())
            for r in records[name]:
                if r.get("variant") == name:
                    (out.parent / f"inspect-{r['service']}.json").write_text(
                        json.dumps(inspect_json(r["tag"]), indent=1) + "\n")
        j21 = next(r for r in records["java21"] if r.get("variant") == "java21")
        tar = images_tool.probe(images_tool.Docker(), j21["tag"], f"{prefix}-classver", 1, images_tool.TAR_SCRIPT)
        labkit.write_json(work / "classver-java21.json", {"image": j21["tag"], "image_id": j21["image_id"],
                                                          "max_major": 65,
                                                          "violations": images_tool.class_versions(tar, 65)})
        mismatch_runs(work, f"{prefix}-mm", records)
        for family in check.PERF_FAMILIES:
            set_name = family
            images_path = work / "images" / set_name / "images.json"
            device_side = DEVICE_SIDE[family]
            java = [c for c, s in check.CONTAINER_SERVICE.items() if not c.startswith("device-") or device_side == "java"]
            tags = "class+load=info,cds=info" + (",aot=info" if family != "java21" else "") + ",os=info"
            append = {c: f"-Xlog:{tags}:file={JVM_LOG}" for c in java}
            label = f"{prefix}-proof-{family}"
            entry = {"kind": "perf", "family": family, "label": label, "images": f"images/{set_name}/images.json",
                     "containers": java}
            rec["runs"].append(entry)
            try:
                code = perfkit.run_measurement(label, side="java", root=ROOT, kind="java-only",
                                               device_side=device_side, images=images_path,
                                               override_kwargs={"java_opts_append": append},
                                               measure=make_measure(java, lambda attempt: attempt.out))
            finally:
                entry["dir"] = publish_run("perf", label, work)
            if code not in (0, None):
                raise labkit.SetupError(f"perf {label} exited {code}")
        for family, services in STARTUP_SERVICES.items():
            for container in services:
                label = f"{prefix}-start-{family}-{container}"
                entry = {"kind": "startup", "family": family, "label": label, "container": container,
                         "service": check.CONTAINER_SERVICE[container], "images": f"images/{family}/images.json"}
                rec["runs"].append(entry)
                code, out, err = run([sys.executable, "-B", STARTUP, "service", "--service", container, "--label",
                                      label, "--images", work / "images" / family / "images.json", "--reps", "1",
                                      "--order", "BA"])
                entry["dir"] = publish_run("startup", label, work)
                if code != 0:
                    raise labkit.SetupError(f"startup {label} exited {code}: {err.strip()[-1000:]}")
        for family, args in LAB_FAMILIES.items():
            label = f"{prefix}-lab-{family}"
            entry = {"kind": "lab", "family": family, "label": label}
            rec["runs"].append(entry)
            argv = [sys.executable, "-B", LAB_RUN, "--label", label, "--image-set", "go", "--service",
                    "gateway-a=java", "--service", "gateway-b=java", "--build"]
            for arg in args:
                argv += ["--build-arg", arg]
            code, out, err = run(argv, timeout=4 * 3600)
            entry["dir"] = publish_run("lab-run", label, work)
            if code != 0:
                raise labkit.SetupError(f"lab-run {label} exited {code} (a variant failing the lab escalates)")
        rows = []
        for entry in rec["runs"]:
            if entry["kind"] != "perf":
                continue
            recs = json.loads((work / entry["images"]).read_text())
            for container in entry["containers"]:
                cdir = work / entry["dir"] / "p52" / container
                image = (cdir / "image.txt").read_text().strip()
                r = next(x for x in recs if x["image_id"] == image
                         and x["service"] == check.CONTAINER_SERVICE[container])
                index = (work / entry["images"]).parent / r["app_class_index"]["path"]
                rows.append(check.coverage_row(work, entry, container, r, index, cdir / "jvm.log.gz"))
        labkit.write_json(work / "archive-coverage.json", {"rows": rows})
        rec["outcome"] = "passed"
    except (labkit.SetupError, labkit.CheckFailed, subprocess.TimeoutExpired, KeyError, StopIteration, OSError) as exc:
        rec["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        rec["end"] = utc()
        rec["paths_rewritten"] = [{"utc": rec["end"], "files": rewrite_paths(work)}]
        supersede_top(evidence, proof)
        for entry in sorted(work.iterdir()):
            shutil.move(str(entry), str(evidence / entry.name))
        proof["attempts"].append(rec)
        labkit.write_json(evidence / "proof.json", proof)
        labkit.write_json(evidence / "index.json", check.build_index(evidence))
    print(json.dumps({"attempt": n, "outcome": rec["outcome"], "error": rec["error"]}))
    return 0 if rec["outcome"] == "passed" else 1


def cleanup(evidence):
    """Remove each tag this self-test created whose id is unchanged, by name (AM3, 5.6). Others are listed."""
    entries = json.loads((evidence / "tags.json").read_text())
    by_tag = {}
    for e in entries:
        by_tag.setdefault(e["tag"], []).append(e)
    kept = []
    for tag, items in sorted(by_tag.items()):
        first, last = items[0], items[-1]
        current = labkit.image_id(tag)
        if current is None:
            continue
        if first["existed_before"] or current != last["id_after"] or \
                not all(check.tag_allowed(tag, e["fingerprint"], e["base_sha"]) for e in items):
            kept.append(tag)
            continue
        code, _, err = run(["docker", "image", "rm", tag], timeout=120)
        if code != 0:
            kept.append(f"{tag} ({err.strip()})")
    for tag in kept:
        print("kept", tag)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-checkout", default=None)
    parser.add_argument("--cleanup", action="store_true")
    parser.add_argument("--note", default=None)
    parser.add_argument("--rewrite-published", action="store_true")
    args = parser.parse_args(argv)
    if args.cleanup:
        return cleanup(HERE)
    if args.rewrite_published:
        return rewrite_published(HERE)
    if not args.base_checkout:
        parser.error("--base-checkout is required")
    return attempt_run(args.base_checkout, HERE, args.note)


if __name__ == "__main__":
    sys.exit(main())
