#!/usr/bin/env python3
"""Design and preregistration of the startup measurement (P5-9): plain JVM, CDS archive, AOT cache.

  make-prereg.py design --out E/design.json
  make-prereg.py images-rewrite --evidence E [--root .]
  make-prereg.py cal-prereg --design E/design.json --evidence E [--root .] [--now UTC]
  make-prereg.py prereg --design E/design.json --evidence E [--root .] [--now UTC]

Both preregistrations record the tree they were written on: labkit's fingerprint, `git rev-parse HEAD` (git_sha) and
the lines of `git status --porcelain` outside docs/ (git_status_outside_docs; check.py compares every attempt's
run.json with them).

`images-rewrite` rewrites the four images files in place with the loadgen runner's own rewrite
(java/loadgen/selftest/runner.py publishable_images: the repository root to <repo>, any other home-directory prefix
to ~; labkit.rewrite_text), so the bytes prereg.json freezes are the bytes the runner hashes into each attempt's
images_sha256 (the images tool writes the worktree's absolute path into each build command). Tags, image ids and
fingerprints are unchanged (checked). `cal-prereg` and `prereg` refuse an images file that still holds the
repository's absolute path or a home-directory path.

`design` writes every rule fixed before the first calibration attempt. `prereg` reads the four images files the
window built (E/images/{plain,cds,aot,plainref}.json), checks I4 on them (one application in the three variants, the
archive in cds/aot and none in plain, build arguments differing only in JVM_CACHE), takes each measurement's fixed
repetition count from the design, copies the design's list of what is not measured, and writes prereg.json in the
shape the frozen tools compare: one cell per (comparison,
measurement), variant key image_set, each variant {"images": <repository-relative path>, "image_ids": {tag: id}},
parameters exactly the tool's (startup: mode, service, reps, order and the mode's timeout; failover: mode, side,
gateway, warmup_s, settle_s, pairs, first; memory: mode idle, sessions 0, duration_seconds 1, pre_idle_seconds 60,
pairs, first). Both files also carry the top-level fields the tools' prereg comparison
requires of every cell (perfkit.PREREG_FIELDS): the lab plan's cpusets and limits (no override: the startup timer
takes none, and these cells name none), overrides {}, parameters {} (each cell has its own) and image_ids null (an
image_set cell takes each variant's ids from its own entry).

`lab_plan(root, images)` reads the lab plan as the startup timer's prereg view does: `docker compose config` of the
base file with the images' environment (perfkit.merged_config, no stack file), then perfkit.expected_stack with the
lab cpuset plan. It runs no container.

Nothing here builds, starts a container or takes a lock.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

PACKAGE = "P5-9"
PREFIX = "p5-9-"
TOPIC = "phase5-startup"
SERVICES = ("control-api", "dispatcher", "gateway-a")          # the startup timer's service names
IMAGE_SERVICE = {"control-api": "control-api", "dispatcher": "dispatcher", "gateway-a": "stream-gateway"}
VARIANTS = ("plain", "cds", "aot")
COMPARISONS = {"plain-vs-cds": ("plain", "cds"), "plain-vs-aot": ("plain", "aot"), "aa": ("plain", "plain")}
REPS = 4        # repetitions per side and attempt (startup timer --reps = AB/BA pairs inside one attempt); even, so an
                # attempt holds as many AB as BA pairs

CLASSLOAD_IMAGES = {"plain": "plainref", "cds": "cds", "aot": "aot"}   # the images file each classload run uses

DESIGN = {
    "package": PACKAGE,
    "topic": TOPIC,
    "amendments": ("P5-9 AM1 (AM1.1-AM1.13), AM2, AM3, AM4 (the reduced window); the classload JVM record of P5-15 "
                   "AM5.1; P5-2 AM4 (app_jar_sha256)"),
    "question": ("should the CDS archive or the AOT cache become the default image, and how much start time does it "
                 "save"),
    "reductions": {
        "why": ("P5-9 AM4: the full design needed about 15 h of exclusive host time in three segments. The window was "
                "cut to one segment of about 4 h. Every cut was made before any calibration or counted attempt."),
        "not_measured": {
            "failover": ("Gateway failover recovery. The failover timer kills gateway-a and does not restart it. "
                         "Recovery then runs on gateway-b, which is already up. An archive acts only when a JVM "
                         "starts, so this timer cannot show what an archive saves. The time a restarted gateway needs "
                         "is bounded by the start-to-/readyz and first-command rows."),
            "sigterm": ("SIGTERM to exit. An archive is read when the JVM starts and loads classes; the stop path does "
                        "not depend on it. The earlier figure for the plain image stays a carry-over."),
            "silent-pg": ("Start against a paused PostgreSQL. This part was descriptive and had no decision rule. The "
                          "instruments self-test (P5-1) already recorded it for the plain images of two services: "
                          "control-api exits after about 12 s and gateway-a is still up after 300 s. The dispatcher "
                          "and the two archive variants are not measured."),
        },
        "repetition_calibration": (f"Not run. Each startup attempt runs {REPS} repetitions per side, fixed here, "
                                   "instead of a count calibrated from 10 upward. Five attempts give 20 starts per "
                                   "side and cell, twice the 10 per service and side of P4-5. The A/A cell runs with "
                                   "the same count, so its noise range is the one of this design. Fewer repetitions "
                                   "make that range wider: a small difference is more likely to be reported as "
                                   "within the noise."),
        "kept": ("the three services, both comparisons, the A/A cell, five attempts per cell, the alternating order, "
                 "the two plain-against-variant pairs before the preregistration, the class-load runs, the memory "
                 "cell and the image sizes"),
    },
    "label_prefix": PREFIX,
    "services": list(SERVICES),
    "image_service": IMAGE_SERVICE,
    "images": {
        "plain": "java/perf/images --side both --out E/images/plain.json",
        "cds": ("java/perf/images --variant cds --build-arg JVM_CACHE=cds --service control-api --service dispatcher "
                "--service stream-gateway --base E/images/plain.json --out E/images/cds.json"),
        "aot": ("java/perf/images --variant aot --build-arg JVM_CACHE=aot --service control-api --service dispatcher "
                "--service stream-gateway --base E/images/plain.json --out E/images/aot.json"),
        "plainref": ("java/perf/images --variant plainref --build-arg JVM_CACHE=none --service device-sim "
                     "--base E/images/plain.json --out E/images/plainref.json"),
        "why_plainref": ("the plain set's records carry no app_sha256; building one unmeasured service with --base "
                         "makes the images tool copy and probe the plain records of the three measured services, "
                         "which records their app_sha256, app_jar_sha256 (P5-2 AM4) and app_class_index under the "
                         "same tags and image ids; the device-simulator image built for it is never measured "
                         "(P5-9 AM1.5)"),
    },
    "variant_key": "image_set",
    "comparisons": {k: {"A": a, "B": b, "kind": "java-aa" if k == "aa" else "java-only"}
                    for k, (a, b) in COMPARISONS.items()},
    "measurements": {
        "readyz": {"tool": "startup service", "per_service": True, "compared": True, "pairs": 5,
                   "reps": REPS, "statistics": ["started_at_to_ready_ms", "first_log_line_ms"]},
        "first-command": {"tool": "startup first-command", "per_service": False, "compared": True, "pairs": 5,
                          "reps": REPS, "statistics": ["submit_to_succeeded_ms", "all_ready_to_succeeded_ms"]},
        "memory": {"tool": "java/loadgen/selftest/run pairs", "per_service": False, "compared": True, "pairs": 5,
                   "mode": "idle", "sessions": 0, "duration_seconds": 1, "pre_idle_seconds": 60,
                   "services": ["control-api", "dispatcher", "gateway-a", "gateway-b"],
                   "reading": ("P5-9 AM1.6: one loadgen-runner pairs cell per comparison; both variants are the Java "
                               "image set (--images-a/--images-b and --image-set-a/--image-set-b java). Mode idle with "
                               "sessions 0 is a hold with no load generator and no commands. The runner requires "
                               "duration_seconds > 0 for that hold, so the cell names duration_seconds 1; the hold is "
                               "not the measured window. The statistic is, per run and application service, the mean "
                               "memory.current (MiB, bytes/1048576) of the cgroup samples whose mono_ns lies inside "
                               "the run's pre_idle window (from_ns and until_ns, inclusive, the 60 s recorded before "
                               "the hold); per side the median of the five pairs; the A/A noise rule of AM1.8."),
                   "statistics": ["memory_current_mib"]},
    },
    "window_order": ["readyz", "first-command", "memory"],
    "pair_order": ("every startup attempt runs --order AB with an even --reps R: inside it perfkit.pairs alternates "
                   "AB and BA, so each attempt is balanced and the cell's parameters (which include the order) are "
                   "the same for its five attempts; the attempts of the three comparisons are interleaved, and their "
                   "order is reversed on every second attempt; the memory cell's loadgen pairs run the cell's 5 "
                   "pairs in AB/BA order"),
    "calibration": {
        "r17": {"label": "p5-9-cal-2-r17-<cds|aot>-t<n>", "tool": "startup service --service control-api --reps 1",
                "comparisons": ["plain-vs-cds", "plain-vs-aot"],
                "attempt_holds": ("the attempt passes, no repetition is void, and every repetition records its "
                                  "variant and the images file and image ids of that variant in the calibration "
                                  "cell r17-<cds|aot>"),
                "held": ("the step of a comparison holds when two consecutive attempts hold (Scope 1, P4-5 AM6); "
                         "a failed attempt breaks the run; every attempt is kept"),
                "fails": ("three failed attempts of a comparison: a tooling fix package; preregistration waits for "
                          "it (Scope 1)"),
                "void": ("P5-9 AM3.1: an attempt with a quiet-window hit (its subprocess's wall times) is void and "
                         "repeated, whatever it recorded; a void attempt is kept, neither holds, breaks the run nor "
                         "counts as failed (the attempt after it takes its place); a fourth void attempt of a "
                         "comparison escalates (the host is not quiet)")},
        "reps": {"ladder": [], "measurements": [], "fixed": REPS,
                 "rule": "not run (reductions.repetition_calibration): the count is fixed at `fixed`"},
        "classload": {
            "rule": ("P5-9 AM1.4: before the preregistration, one descriptive single run per variant through the "
                     "loadgen runner with the classload JVM record (P5-15 AM5.1) on the three Java services; counted "
                     "runs carry no class-load logging (it changes the start-up they time)"),
            "label": "p5-9-cal-2-classload-<plain|cds|aot>-t<n>",
            "tool": ("java/loadgen/selftest/run open --label <label> --side java --images E/images/<file>.json "
                     "--sessions 20 --rate 10 --warmup 5 --steady 10 --jvm-record control-api=classload "
                     "--jvm-record dispatcher=classload --jvm-record gateway-a=classload (one attempt; the tag set "
                     "follows the images' Java features)"),
            "load": {"sessions": 20, "rate": 10, "warmup_s": 5, "steady_s": 10,
                     "why": ("the shortest open-load run the class-load record has run on the real stack (the "
                             "phase-5 instruments self-test); the share it reports covers start-up and a light "
                             "command load, close to P5-2's proof runs, which load no commands")},
            "images": dict(CLASSLOAD_IMAGES),
            "services": ["control-api", "dispatcher", "gateway-a"],
            "fields": ("run.json jvm_records.<service>.classload: file, sha256, files, tags, index {path, sha256}, "
                       "summary {classes, sources {archive, jrt, app_jar, other}, archives [{path, tag, layer, "
                       "jdk_default, mapped, regions, unusable}], app_archive_mapped, aot_linked_classes, "
                       "app {index_classes, total, archived, ratio, fr_total, fr_archived, fr_ratio, generated_total, "
                       "jdk_total}, errors}"),
            "used": ("an archive variant is used at run time for a service when its record shows "
                     "app_archive_mapped true and app.archived >= 1; the plain variant must show "
                     "app_archive_mapped false and app.archived 0"),
            "escalate": "an archive variant with no application class loaded from the archive for any service",
            "repeat": "a failed or void run is repeated (try t+1), at most three repeats, then escalate",
            "compare": ("the coverage table reports the window's ratio next to P5-2's archive-coverage.json for the "
                        "same service and cache, and whether the application is the same (the images' app_sha256 "
                        "against P5-2's images records, the class index SHA-256 against P5-2's index_sha256)"),
        },
    },
    "statistic": {
        "attempt_side": "median and p90 over the attempt's repetitions of one side",
        "cell": "median over the cell's used attempts of each side's attempt median; difference = B - A",
        "p90": ("per used attempt and side the nearest-rank p90 of its repetitions; per cell and side the median of "
                "those p90s; reported beside the medians (contract Scope 2), never judged (the decision rule, "
                "P5-9 AM1.8, uses the medians)"),
        "noise": "largest |B - A| of the same statistic over the aa cell's used attempts (P4-4)",
    },
    "decision": "a difference counts only when strictly greater than the aa noise range of the same statistic",
    "choice": ("which image the measurement recommends (check.py recommendation()). An archive variant qualifies when its "
               "start to /readyz is shorter than plain's beyond the A/A noise for at least two of the three services, "
               "and no start-to-/readyz or first-command row is longer beyond the noise. No variant qualifies: plain. "
               "One qualifies: that one. Both qualify: the one with the larger saving, the sum over the three services "
               "of plain minus variant in the start-to-/readyz medians; when the two sums differ by no more than the "
               "sum of the three noise ranges, the one whose three images are smaller. Memory and image size are the "
               "reported cost and do not enter the rule otherwise."),
    "repeat": ("a failed or void attempt (a void repetition stops the attempt, exit 1) or one with a quiet-window "
               "hit is kept and repeated as try t+1, at most three repeats, then escalate (as P5-6 item 3)"),
    "group": ("a startup attempt (one pair of the cell: R AB/BA repetitions inside); in the memory cell one "
              "AB/BA pair (the P5-9 contract's quiet-window group, \"an AB/BA pair\"): the first try runs the cell's "
              "five pairs under the prefix of try 1, one --only-pair K call per pair (the pair's own index and "
              "order), and a pair without a valid try is repeated alone under the prefix of its next try, so each "
              "pair has its own tries"),
    "i4": ["app_sha256 and app_jar_sha256 of a service equal in plain (plainref's copied record), cds and aot "
           "(P5-9 AM1.5)", "plainref's copied records: the plain set's tags and image ids",
           "archive: none in plain; kind cds / aot with a SHA-256 in the variant's record",
           "build arguments: cds and aot differ from {} only in JVM_CACHE", "runtime java_version equal",
           "the Go device-simulator record identical in every file"],
    "escalate": ["an archive is not used at run time", "a variant fails readiness"],
}


def canonical(doc):
    return json.dumps(doc, indent=2, sort_keys=True) + "\n"


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def load_images(path):
    return json.loads(pathlib.Path(path).read_text())


def record(images, service, side="java"):
    found = [r for r in images if r.get("service") == service and r.get("side") == side]
    if len(found) != 1:
        raise SystemExit(f"expected one {service}/{side} record, found {len(found)}")
    return found[0]


IMAGES_VARIANTS = ("plain", "cds", "aot", "plainref")
IMAGE_KEYS = ("service", "side", "tag", "image_id", "fingerprint")
HOME_PREFIX = "/" + "home" + "/"  # joined at run time: the committed copy holds no home path


def _runner(root):
    """The loadgen runner of the tree at root (its publishable_images is the rewrite the runner records)."""
    path = pathlib.Path(root) / "java" / "loadgen" / "selftest" / "runner.py"
    spec = importlib.util.spec_from_file_location("p59_selftest_runner", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _absolute_tokens(root):
    root = pathlib.Path(root)
    return sorted({str(root), str(root.resolve())}, key=len, reverse=True) + [HOME_PREFIX]


def images_path_problems(evidence, root):
    """An images file that still names the repository's absolute path (or any home-directory path): the runner would hash
    other bytes than prereg.json freezes, and the file is not publishable."""
    out = []
    for v in IMAGES_VARIANTS:
        raw = (pathlib.Path(evidence) / "images" / f"{v}.json").read_bytes()
        found = [t for t in _absolute_tokens(root) if t.encode() in raw]
        if found:
            out.append(f"images/{v}.json holds an absolute path ({found[0]}): run make-prereg.py images-rewrite first")
    return out


def rewrite_images(evidence, root):
    """Rewrite the four images files in place with the runner's publishable_images; {variant: changed}. A rewrite
    that changes a record's service, side, tag, image id or fingerprint is refused (nothing is written)."""
    runner = _runner(root)
    out, staged = {}, {}
    for v in IMAGES_VARIANTS:
        path = pathlib.Path(evidence) / "images" / f"{v}.json"
        raw = path.read_bytes()
        new = runner.publishable_images(raw, root)
        before, after = json.loads(raw), json.loads(new)
        keys = [[{k: r.get(k) for k in IMAGE_KEYS} for r in doc] for doc in (before, after)]
        if keys[0] != keys[1]:
            raise SystemExit(f"images/{v}.json: the rewrite would change a tag, image id or fingerprint")
        staged[path] = new
        out[v] = new != raw
    for path, new in staged.items():
        if path.read_bytes() != new:
            path.write_bytes(new)
    return out


def i4_problems(files):
    """Problems of I4 over {variant: images list} with plain, cds, aot and plainref."""
    out = []
    plain, ref = files["plain"], files["plainref"]
    go = {k: [r for r in v if r.get("side") == "go" and r.get("service") == "device-sim"] for k, v in files.items()}
    ident = lambda r: {k: r.get(k) for k in ("service", "side", "tag", "image_id", "git_sha", "fingerprint")}
    if any(len(v) != 1 for v in go.values()) or len({json.dumps(ident(v[0]), sort_keys=True) for v in go.values()}) != 1:
        out.append("the Go device-simulator record differs between the images files")
    for svc in sorted(set(IMAGE_SERVICE.values())):
        p = record(plain, svc)
        r = record(ref, svc)
        if (r.get("tag"), r.get("image_id")) != (p.get("tag"), p.get("image_id")) or not r.get("from_base"):
            out.append(f"{svc}: plainref does not carry the plain record (tag, image id, from_base)")
        apps = {"plain": r.get("app_sha256")}
        jars = {"plain": r.get("app_jar_sha256")}
        for v in ("cds", "aot"):
            rec = record(files[v], svc)
            apps[v] = rec.get("app_sha256")
            jars[v] = rec.get("app_jar_sha256")
            archive = rec.get("archive") or {}
            if archive.get("kind") != v or len(str(archive.get("sha256") or "")) != 64:
                out.append(f"{svc}: the {v} image records no {v} archive")
            if rec.get("build_args") != {"JVM_CACHE": v}:
                out.append(f"{svc}: {v} build arguments {rec.get('build_args')} are not JVM_CACHE={v} alone")
            if rec.get("variant") != v or rec.get("from_base"):
                out.append(f"{svc}: the {v} record is not a {v} build")
            if (rec.get("runtime") or {}).get("java_version") != (record(files["cds"], svc).get("runtime") or {}).get("java_version"):
                out.append(f"{svc}: {v} runtime differs")
        if p.get("archive") or r.get("archive"):
            out.append(f"{svc}: the plain image records an archive")
        if None in apps.values() or len(set(apps.values())) != 1:
            out.append(f"{svc}: app_sha256 differs between the variants {apps}")
        if None in jars.values() or len(set(jars.values())) != 1:
            out.append(f"{svc}: app_jar_sha256 differs between the variants {jars}")
    return out


def variant_value(evidence_rel, name, images):
    return {"images": f"{evidence_rel}/images/{name}.json",
            "image_ids": {r["tag"]: r["image_id"] for r in images}}


def cells(design, evidence_rel, files, held):
    out = {}
    for comp, spec in design["comparisons"].items():
        variants = {"A": variant_value(evidence_rel, spec["A"], files[spec["A"]]),
                    "B": variant_value(evidence_rel, spec["B"], files[spec["B"]])}
        for name, m in design["measurements"].items():
            services = design["services"] if m["per_service"] else [None]
            for svc in services:
                cell = f"{comp}.{name}" + (f".{svc}" if svc else "")
                if name == "failover":
                    params = {"mode": "failover", "side": "java", "gateway": m["gateway"], "warmup_s": m["warmup_s"],
                              "settle_s": m["settle_s"], "pairs": m["pairs"], "first": "A"}
                elif name == "memory":
                    params = {"mode": "idle", "sessions": 0, "duration_seconds": m["duration_seconds"],
                              "pre_idle_seconds": m["pre_idle_seconds"], "pairs": m["pairs"], "first": "A"}
                else:
                    reps = m.get("reps") or held[name if not m["per_service"] else f"{name}.{svc}"]
                    params = {"mode": m["tool"].split()[1], "service": svc, "reps": reps, "order": "AB"}
                    if name == "sigterm":
                        params["stop_grace_s"] = m["stop_grace_s"]
                    if name == "silent-pg":
                        params["exit_timeout_s"] = m["exit_timeout_s"]
                out[cell] = {"kind": spec["kind"], "variant_key": design["variant_key"], "variants": variants,
                             "parameters": params, "attempts": m["pairs"], "compared": m["compared"]}
    return out


def cal_cells(design, evidence_rel, files):
    """Cells of calibration/cal-prereg.json: the two R1-7 pairs and every (measurement key, ladder step) of a
    repetition calibration on the A/A variants (none when the design fixes the count). The startup timer's variant mode needs a prereg cell even before the
    preregistration (P4-7's calibration/aa-prereg.json is the precedent)."""
    plain = variant_value(evidence_rel, "plain", files["plain"])
    out = {}
    for v in ("cds", "aot"):
        out[f"r17-{v}"] = {"kind": "java-only", "variant_key": design["variant_key"],
                           "variants": {"A": plain, "B": variant_value(evidence_rel, v, files[v])},
                           "parameters": {"mode": "service", "service": "control-api", "reps": 1, "order": "AB"}}
    for name in design["calibration"]["reps"]["measurements"]:
        m = design["measurements"][name]
        for svc in (design["services"] if m["per_service"] else [None]):
            for reps in design["calibration"]["reps"]["ladder"]:
                params = {"mode": m["tool"].split()[1], "service": svc, "reps": reps, "order": "AB"}
                if name == "sigterm":
                    params["stop_grace_s"] = m["stop_grace_s"]
                key = name + (f".{svc}" if svc else "")
                out[f"reps.{key}.r{reps}"] = {"kind": "java-aa", "variant_key": design["variant_key"],
                                              "variants": {"A": plain, "B": plain}, "parameters": params}
    return out


def lab_plan(root, images):
    """{"cpusets": {service: cpuset}, "limits": {service: {cpuset, nano_cpus, memory, pids_limit}}} of the lab plan,
    read as the startup timer's prereg view reads it (no override, the images file's environment)."""
    root = pathlib.Path(root)
    for sub in ("java/scripts", "java/perf"):
        if str(root / sub) not in sys.path:
            sys.path.insert(0, str(root / sub))
    import perfkit  # noqa: E402
    env = perfkit.stack_environment(dict(os.environ), "java", "go", str(pathlib.Path(images).resolve()))
    stack = perfkit.expected_stack(perfkit.merged_config(root, None, env=env, include_stack=False), cpuset_plan="lab")
    return {"cpusets": {name: stack[name]["cpuset"] for name in perfkit.STACK_SERVICES},
            "limits": {name: {key: stack[name][key] for key in ("cpuset", "nano_cpus", "memory", "pids_limit")}
                       for name in perfkit.STACK_SERVICES}}


def comparison_fields(plan):
    """The top-level fields every cell inherits in the tools' prereg comparison (perfkit.PREREG_FIELDS besides the
    fingerprint): image_ids null (image_set cells carry each variant's ids), the lab plan's cpusets and limits,
    no override, and empty parameters (each cell names its own)."""
    if not isinstance(plan, dict) or not plan.get("cpusets") or not plan.get("limits"):
        raise SystemExit("the lab plan (cpusets and limits) is needed for the prereg comparison")
    return {"image_ids": None, "cpusets": plan["cpusets"], "limits": plan["limits"], "overrides": {},
            "parameters": {}}


def git_fields(git):
    """{"git_sha", "git_status_outside_docs"} of a preregistration (None values when not given)."""
    git = git or {}
    return {"git_sha": git.get("git_sha"), "git_status_outside_docs": git.get("git_status_outside_docs")}


def git_state(root):
    """The tree's commit and its `git status --porcelain` lines outside docs/ (check.py's git_status_outside_docs)."""
    def out(*args):
        proc = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True)
        if proc.returncode != 0:
            raise SystemExit(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout
    return {"git_sha": out("rev-parse", "HEAD").strip(),
            "git_status_outside_docs": _check_module().git_status_outside_docs(out("status", "--porcelain"))}


def build_cal_prereg(design, design_sha, evidence, evidence_rel, now, fingerprint, plan, git=None):
    files = {v: load_images(evidence / "images" / f"{v}.json") for v in ("plain", "cds", "aot", "plainref")}
    problems = i4_problems(files)
    if problems:
        raise SystemExit("I4: " + "; ".join(problems))
    return {"package": PACKAGE, "purpose": "calibration", "created_utc": now, "design_sha256": design_sha,
            "fingerprint": fingerprint, **git_fields(git), **comparison_fields(plan),
            "images_sha256": {v: sha256_bytes((evidence / "images" / f"{v}.json").read_bytes()) for v in files},
            "cells": cal_cells(design, evidence_rel, files), "experiment_parameters": []}


def _check_module():
    """check.py next to this file (the evidence directory carries both): the R1-7 rule lives there, shared with
    drive.py and the evidence check."""
    path = pathlib.Path(__file__).resolve().parent / "check.py"
    spec = importlib.util.spec_from_file_location("p59_check_prereg", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def held_reps(rows):
    return {r["measurement"]: r["reps"] for r in rows if r.get("kind") == "held"}


def build_prereg(design, design_sha, evidence, evidence_rel, now, fingerprint, plan, git=None, calibration_raw=None):
    files = {v: load_images(evidence / "images" / f"{v}.json") for v in ("plain", "cds", "aot", "plainref")}
    problems = i4_problems(files)
    if problems:
        raise SystemExit("I4: " + "; ".join(problems))
    ledger = evidence / "window" / "cal-steps.jsonl"
    rows = [json.loads(l) for l in ledger.read_text().splitlines() if l.strip()] if ledger.is_file() else []
    check = _check_module()
    r17 = check.r17_held(rows)
    if r17 != {"plain-vs-cds", "plain-vs-aot"}:
        raise SystemExit(f"the R1-7 calibration steps have not both held (two consecutive held attempts each): "
                         f"{sorted(r17)}")
    used = {r["variant"] for r in rows if r.get("kind") == "classload" and r.get("result") == "used"}
    if used != set(CLASSLOAD_IMAGES):
        raise SystemExit(f"the classload runs (P5-9 AM1.4) have not shown every variant as expected: {sorted(used)}")
    held = held_reps(rows)
    need = [m if not design["measurements"][m]["per_service"] else f"{m}.{s}"
            for m in design["calibration"]["reps"]["measurements"]
            for s in (design["services"] if design["measurements"][m]["per_service"] else [None])]
    missing = [n for n in need if n not in held]
    if missing:
        raise SystemExit(f"repetition calibration has not held: {missing}")
    for _, reason in check.calibration_identity_problems(rows):
        raise SystemExit(reason)
    for key in need:
        replay = check.next_reps_action(design, rows, key)
        if replay != {"action": "held", "reps": held[key]}:
            raise SystemExit(f"repetition calibration {key}: {replay} differs from the held count")
    raw_root = evidence / "calibration" if calibration_raw is None else calibration_raw
    cal_path = evidence / "calibration/cal-prereg.json"
    cal, cal_sha = check.read_json(cal_path), check.sha256_file(cal_path)
    for row in rows:
        if row.get("result") in check.CAL_STATUS:
            label = row.get("label", "")
            if not label.startswith("p5-9-cal-2-") or pathlib.Path(label).name != label:
                raise SystemExit(f"invalid calibration label {label!r}")
            reasons = check.successful_calibration_problems(row, raw_root / label, design, cal, cal_sha)
            if reasons:
                raise SystemExit("; ".join(reasons))
        problem = check.calibration_interval_problem(row, now)
        if problem:
            raise SystemExit(problem)
    return {
        "package": PACKAGE, "created_utc": now, "design_sha256": design_sha, "fingerprint": fingerprint,
        **git_fields(git), **comparison_fields(plan),
        "images_sha256": {v: sha256_bytes((evidence / "images" / f"{v}.json").read_bytes()) for v in files},
        "held_reps": held, "cells": cells(design, evidence_rel, files, held),
        "reductions": design["reductions"],
        "statistic": design["statistic"], "decision": design["decision"], "choice": design["choice"],
        "repeat": design["repeat"],
        "experiment_parameters": [],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(prog="make-prereg.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("design")
    d.add_argument("--out", required=True)
    c = sub.add_parser("cal-prereg")
    c.add_argument("--design", required=True)
    c.add_argument("--evidence", required=True)
    c.add_argument("--root", default=".")
    c.add_argument("--now", default=None)
    c.add_argument("--fingerprint", default=None)
    r = sub.add_parser("prereg")
    r.add_argument("--design", required=True)
    r.add_argument("--evidence", required=True)
    r.add_argument("--root", default=".")
    r.add_argument("--now", default=None)
    r.add_argument("--fingerprint", default=None, help="tests only; else labkit.fingerprint of --root")
    for p in (c, r):
        p.add_argument("--git-sha", default=None, help="tests only (git status outside docs/ then []); else git of --root")
    w = sub.add_parser("images-rewrite")
    w.add_argument("--evidence", required=True)
    w.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    if args.cmd == "design":
        pathlib.Path(args.out).write_text(canonical(DESIGN))
        print(sha256_bytes(pathlib.Path(args.out).read_bytes()))
        return 0
    if args.cmd == "images-rewrite":
        evidence, root = pathlib.Path(args.evidence).resolve(), pathlib.Path(args.root).resolve()
        rewrite_images(evidence, root)
        problems = images_path_problems(evidence, root)
        if problems:
            raise SystemExit("; ".join(problems))
        for v in IMAGES_VARIANTS:
            print(f"{v} {sha256_bytes((evidence / 'images' / f'{v}.json').read_bytes())}")
        return 0
    design = json.loads(pathlib.Path(args.design).read_text())
    if design != json.loads(canonical(DESIGN)):
        raise SystemExit("design.json differs from this script's DESIGN")
    root = pathlib.Path(args.root).resolve()
    evidence = pathlib.Path(args.evidence).resolve()
    target = evidence / ("calibration/cal-prereg.json" if args.cmd == "cal-prereg" else "prereg.json")
    if target.exists():
        raise SystemExit(f"{target.name} exists; it is never rewritten")
    problems = images_path_problems(evidence, root)
    if problems:
        raise SystemExit("; ".join(problems))
    fp = args.fingerprint
    if fp is None:
        sys.path.insert(0, str(root / "java" / "scripts"))
        import labkit  # noqa: E402
        fp = labkit.fingerprint(root)
    now = args.now or datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    git = ({"git_sha": args.git_sha, "git_status_outside_docs": []} if args.git_sha is not None
           else git_state(root))
    build = build_cal_prereg if args.cmd == "cal-prereg" else build_prereg
    plan = lab_plan(root, evidence / "images" / "plain.json")
    kwargs = {"calibration_raw": root / "build/perf"} if args.cmd == "prereg" else {}
    doc = build(design, sha256_bytes(pathlib.Path(args.design).read_bytes()), evidence,
                evidence.relative_to(root).as_posix(), now, fp, plan, git=git, **kwargs)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(canonical(doc))
    print(sha256_bytes(target.read_bytes()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
