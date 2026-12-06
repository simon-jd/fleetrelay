#!/usr/bin/env python3
"""P4-17 throughput-instrument self-test: checks every published p4-17- attempt against the two preregistrations.

Run from anywhere: python3 -B docs/evidence/<date>-phase4-throughput-instrument/check.py [--render]
Exit 0 when every check passes. --render also writes README.md (the table below the checks).

What is checked (P4-17 Scope 6):
- images/: two variant images.json files from two clean commits that differ only in the control-api Java record
  (images/provenance.json names the commits), and no local path in them;
- prereg.json (kind java-only, variant_key image_set, per-variant repository-relative images and their image ids,
  cells c1 = lab and c2 = control_api_cpus 2 on plan control-api-2cpu) and aa-prereg.json (kind aa on images-c0.json);
- every run: its preregistration's SHA-256 and cell, the kind perfkit derived, its own variant's images path
  (repository-relative, the preregistered string) and image ids, the attempt's images.json and images_sha256, the
  control-api image the stack ran (verified_stack), the cell's CPU limit and cpuset as docker inspect and the cgroup
  showed them, --rest-read, REST figures recomputed from rest.hlog by the copied checker.py, error kinds well formed
  (failed reads are read_http_<status>, read_http_io, read_bad_body), and the load generator jar of this tree;
- one A and one B run per cell; the java-only halves ran different control-api images, the A/A halves the same one.
"""
import argparse
import hashlib
import importlib.util
import json
import re
import sys
from pathlib import Path

EV = Path(__file__).resolve().parent
ROOT = EV.parents[2]
CELLS = {"c1": ("prereg.json", "java-only"), "c2": ("prereg.json", "java-only"), "aa": ("aa-prereg.json", "aa")}
CELL_CPU = {"c1": ("0-1", 1_000_000_000), "c2": ("0-1,14-15", 2_000_000_000), "aa": ("0-1", 1_000_000_000)}
ERROR_KIND = re.compile(r"^(http_(io|bad_body|[0-9]{3})|read_(http_(io|[0-9]{3})|bad_body)|above_histogram_max"
                        r"|grpc_[A-Z_]+|status_[A-Z_]+)$")
CA = ("control-api", "java")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def read_json(path, problems):
    try:
        return json.loads(Path(path).read_bytes())
    except (OSError, ValueError) as exc:
        problems.append(f"{Path(path).relative_to(EV) if EV in Path(path).parents else path}: {exc}")
        return None


def load_checker(problems):
    copy = EV / "checker.py"
    repo = ROOT / "java" / "loadgen" / "check" / "checker.py"
    if not copy.is_file():
        problems.append("checker.py: missing")
        return None
    if repo.is_file() and repo.read_bytes() != copy.read_bytes():
        problems.append("checker.py differs from java/loadgen/check/checker.py")
    spec = importlib.util.spec_from_file_location("p417_checker", copy)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def ids_of(rows):
    return {rec["tag"]: rec["image_id"] for rec in rows}


def ca_record(rows):
    found = [rec for rec in rows if (rec.get("service"), rec.get("side")) == CA]
    return found[0] if len(found) == 1 else {}


def check_images(problems):
    prov = read_json(EV / "images" / "provenance.json", problems) or {}
    rows = {}
    for name in ("c0", "c1"):
        path = EV / "images" / f"images-{name}.json"
        rows[name] = read_json(path, problems)
        if path.is_file() and (b"/home/" in path.read_bytes() or b'"/' in path.read_bytes()):
            problems.append(f"images/images-{name}.json: an absolute or local path")
    if not all(isinstance(r, list) for r in rows.values()):
        problems.append("images/: images-c0.json or images-c1.json is not a list")
        return rows, prov
    c0, c1 = prov.get("c0_commit"), prov.get("c1_commit")
    if not (isinstance(c0, str) and isinstance(c1, str) and len(c0) == 40 and len(c1) == 40 and c0 != c1):
        problems.append("images/provenance.json: c0_commit and c1_commit are not two commits")
    if len(rows["c0"]) != 8:
        problems.append("images-c0.json: not the 8 records of a --side both build")
    for rec in rows["c0"]:
        built = rec.get("built_from") or {}
        if rec.get("git_sha") != c0 or built.get("kind") != "commit" or built.get("value") != c0:
            problems.append(f"images-c0.json: {rec.get('service')} {rec.get('side')} is not built from c0 (clean)")
    expected = [ca_record(rows["c1"]) if (r.get("service"), r.get("side")) == CA else r for r in rows["c0"]]
    if rows["c1"] != expected or len(rows["c1"]) != len(rows["c0"]):
        problems.append("images-c1.json is not images-c0.json with only the control-api Java record replaced")
    one = ca_record(rows["c1"])
    if one.get("git_sha") != c1 or (one.get("built_from") or {}).get("kind") != "commit":
        problems.append("images-c1.json: control-api is not built from c1 (clean)")
    for name, commit in (("c0", c0), ("c1", c1)):
        rec = ca_record(rows[name])
        if rec.get("tag") != f"fleetrelay-perf-control-api:java-{str(commit)[:12]}":
            problems.append(f"images-{name}.json: control-api tag is not java-<{name} commit>")
        if (prov.get("control_api_ids") or {}).get(name) != rec.get("image_id"):
            problems.append(f"images/provenance.json: control_api_ids.{name} differs from images-{name}.json")
    if ca_record(rows["c0"]).get("image_id") == ca_record(rows["c1"]).get("image_id"):
        problems.append("the two control-api images have the same id")
    return rows, prov


def rel_images(name):
    return (EV / "images" / f"images-{name}.json").relative_to(ROOT).as_posix()


def check_preregs(rows, problems):
    preregs, digests = {}, {}
    for file in ("prereg.json", "aa-prereg.json"):
        path = EV / file
        if not path.is_file():
            problems.append(f"{file}: missing")
            continue
        raw = path.read_bytes()
        preregs[file], digests[file] = json.loads(raw), sha256(raw)
    counted, aa = preregs.get("prereg.json") or {}, preregs.get("aa-prereg.json") or {}
    if counted.get("kind") != "java-only" or counted.get("variant_key") != "image_set":
        problems.append("prereg.json: not kind java-only with variant_key image_set")
    if counted.get("image_ids") is not None:
        problems.append("prereg.json: top-level image_ids is not null (each variant names its own)")
    for letter, name in (("A", "c0"), ("B", "c1")):
        variant = (counted.get("variants") or {}).get(letter) or {}
        path = variant.get("images")
        if path != rel_images(name):
            problems.append(f"prereg.json: variant {letter} images is not the repository-relative {rel_images(name)}")
        elif not (ROOT / path).is_file():
            problems.append(f"prereg.json: variant {letter} images {path} does not exist under the repository root")
        if isinstance(rows.get(name), list) and variant.get("image_ids") != ids_of(rows[name]):
            problems.append(f"prereg.json: variant {letter} image_ids differ from images-{name}.json")
    if aa.get("kind") != "aa" or (isinstance(rows.get("c0"), list) and aa.get("image_ids") != ids_of(rows["c0"])):
        problems.append("aa-prereg.json: not kind aa on images-c0.json's image ids")
    for cell, (file, _kind) in CELLS.items():
        entry = ((preregs.get(file) or {}).get("cells") or {}).get(cell)
        if not isinstance(entry, dict):
            problems.append(f"{file}: cell {cell} is missing")
            continue
        params = entry.get("parameters") or {}
        if params.get("mode") != "rest" or params.get("rest_read") is not True:
            problems.append(f"{file}: cell {cell} is not the REST mode with rest_read")
        overrides = entry.get("overrides") or {}
        two = cell == "c2"
        if two != (overrides.get("control_api_cpus") == 2 and overrides.get("cpuset_plan") == "control-api-2cpu"):
            problems.append(f"{file}: cell {cell} overrides {overrides} do not match its CPU setting")
        cpuset, nano = CELL_CPU[cell]
        limit = (entry.get("limits") or {}).get("control-api") or {}
        if limit.get("cpuset") != cpuset or limit.get("nano_cpus") != nano:
            problems.append(f"{file}: cell {cell} control-api limit is not cpuset {cpuset}, {nano} nano CPUs")
    return preregs, digests


def check_run(run_dir, checker, rows, preregs, digests, jar, problems):
    label = run_dir.name
    run = read_json(run_dir / "run.json", problems)
    if not isinstance(run, dict):
        return None
    where = f"runs/{label}"
    cell = run.get("prereg_cell")
    if cell not in CELLS:
        problems.append(f"{where}: prereg_cell {cell!r} is not c1, c2 or aa")
        return None
    file, kind = CELLS[cell]
    prereg = preregs.get(file) or {}
    entry = (prereg.get("cells") or {}).get(cell) or {}
    if run.get("prereg_sha256") != digests.get(file):
        problems.append(f"{where}: prereg_sha256 is not {file}'s SHA-256")
    if run.get("kind") != kind or prereg.get("kind") != kind:
        problems.append(f"{where}: kind {run.get('kind')!r} is not the derived {kind}")
    if (run.get("exit_code"), run.get("verdict"), run.get("instrument_verdict")) != (0, "passed", "within"):
        problems.append(f"{where}: exit {run.get('exit_code')}, verdict {run.get('verdict')}, "
                        f"instrument {run.get('instrument_verdict')}")
    if (run.get("side"), run.get("device_side")) != ("java", "go"):
        problems.append(f"{where}: side {run.get('side')} with devices {run.get('device_side')} is not java/go")
    variant = run.get("variant")
    if variant not in ("A", "B"):
        problems.append(f"{where}: variant {variant!r}")
        return None
    name = "c1" if (kind == "java-only" and variant == "B") else "c0"
    want_images = rel_images(name)
    if kind == "java-only":
        want_ids = ((prereg.get("variants") or {}).get(variant) or {}).get("image_ids")
        if ((prereg.get("variants") or {}).get(variant) or {}).get("images") != want_images:
            problems.append(f"{where}: prereg variant {variant} does not name {want_images}")
    else:
        want_ids = prereg.get("image_ids")
    images = run.get("images")
    if images != want_images or not isinstance(images, str) or images.startswith(("/", "~", "<repo>")):
        problems.append(f"{where}: images {images!r} is not the repository-relative {want_images}")
    if run.get("image_ids") != want_ids or want_ids != ids_of(rows.get(name) or []):
        problems.append(f"{where}: image_ids are not variant {variant}'s (images-{name}.json)")
    own = run_dir / "images.json"
    evidence_file = EV / "images" / f"images-{name}.json"
    if not own.is_file() or sha256(own.read_bytes()) != run.get("images_sha256") \
            or run.get("images_sha256") != sha256(evidence_file.read_bytes()):
        problems.append(f"{where}: the attempt's images.json / images_sha256 is not images-{name}.json")
    ca_id = ca_record(rows.get(name) or []).get("image_id")
    runner_ids = run.get("images_ids") or {}
    if not set(runner_ids.items()) <= set((want_ids or {}).items()) or ca_id not in runner_ids.values():
        problems.append(f"{where}: images_ids are not a subset of variant {variant}'s ids with its control-api")
    stack = (run.get("verified_stack") or {}).get("control-api") or {}
    if stack.get("image_id") != ca_id:
        problems.append(f"{where}: verified_stack control-api image {stack.get('image_id')} is not images-{name}.json's")
    cpuset, nano = CELL_CPU[cell]
    host = stack.get("HostConfig") or {}
    cgroup = stack.get("cgroup") or {}
    quota = f"{nano // 10_000} 100000"
    if (host.get("CpusetCpus"), host.get("NanoCpus"), cgroup.get("cpuset.cpus.effective"), cgroup.get("cpu.max")) \
            != (cpuset, nano, cpuset, quota):
        problems.append(f"{where}: verified_stack control-api {host.get('CpusetCpus')}/{host.get('NanoCpus')}/"
                        f"{cgroup.get('cpuset.cpus.effective')}/{cgroup.get('cpu.max')} is not cell {cell}'s "
                        f"{cpuset}/{nano}/{cpuset}/{quota}")
    if run.get("limits") != entry.get("limits"):
        problems.append(f"{where}: limits differ from the cell's")
    if run.get("parameters") != entry.get("parameters"):
        problems.append(f"{where}: parameters differ from the cell's")
    if "--rest-read" not in (run.get("loadgen_argv") or []):
        problems.append(f"{where}: the load generator ran without --rest-read")
    if run.get("fingerprint") != prereg.get("fingerprint") or (jar or {}).get("fingerprint") != prereg.get("fingerprint"):
        problems.append(f"{where}: fingerprint differs from the preregistration or jar.json")
    if ((run.get("jar") or {}).get("jar_sha256")) != (jar or {}).get("jar_sha256"):
        problems.append(f"{where}: the load generator jar is not jar.json's")
    summary = read_json(run_dir / "loadgen" / "summary.json", problems) or {}
    if summary.get("mode") != "rest-throughput":
        problems.append(f"{where}: summary.json mode is not rest-throughput")
    errors = (summary.get("counts") or {}).get("errors")
    if not isinstance(errors, dict):
        problems.append(f"{where}: summary.json counts.errors is missing")
        errors = {}
    for kind_name, value in errors.items():
        if not ERROR_KIND.match(str(kind_name)) or isinstance(value, bool) or not isinstance(value, int) or value < 0:
            problems.append(f"{where}: error kind {kind_name}={value!r} is not a well-formed count")
    windows = summary.get("windows") or {}
    for kind_name in errors:
        parts = [(((windows.get(w) or {}).get("counts") or {}).get("errors") or {}).get(kind_name, 0)
                 for w in ("warmup", "steady")]
        if sum(parts) != errors[kind_name]:
            problems.append(f"{where}: errors.{kind_name} is not the sum of its windows")
    if checker is not None:
        for problem in checker.check_rest(run_dir / "loadgen", summary):
            problems.append(f"{where}: {problem}")
    rest = summary.get("rest") or {}
    reads = sum(v for k, v in errors.items() if str(k).startswith("read_"))
    return {"label": label, "cell": cell, "kind": run.get("kind"), "variant": variant, "pair": run.get("pair"),
            "images": images, "control_api": ca_id, "cpuset": host.get("CpusetCpus"), "cpu_max": cgroup.get("cpu.max"),
            "rps": rest.get("requests_per_second"), "successes": rest.get("successes"),
            "read_errors": reads, "errors": dict(sorted(errors.items()))}


def inspect():
    problems = []
    checker = load_checker(problems)
    rows, prov = check_images(problems)
    preregs, digests = check_preregs(rows, problems)
    jar = read_json(EV / "jar.json", problems)
    runs_dir = EV / "runs"
    rows_out = []
    for run_dir in sorted(runs_dir.iterdir()) if runs_dir.is_dir() else []:
        if not run_dir.name.startswith("p4-17-"):
            problems.append(f"runs/{run_dir.name}: not a p4-17- attempt")
            continue
        row = check_run(run_dir, checker, rows, preregs, digests, jar, problems)
        if row:
            rows_out.append(row)
    for cell in CELLS:
        mine = [r for r in rows_out if r["cell"] == cell]
        if sorted(r["variant"] for r in mine) != ["A", "B"] or {r["pair"] for r in mine} != {0}:
            problems.append(f"cell {cell}: not one A and one B run of pair 0")
            continue
        same = mine[0]["control_api"] == mine[1]["control_api"]
        if same != (cell == "aa"):
            problems.append(f"cell {cell}: the two halves ran {'the same' if same else 'different'} control-api images")
    return problems, rows_out, prov, digests


def render(rows, prov, digests):
    lines = ["# P4-17 throughput-instrument self-test", "",
             "Not a result: two short REST runs per cell show that the runner's Java-against-Java and A/A pairs run "
             "each half on its own variant's images.json, record its repository-relative path, and that the load "
             "generator counts failed reads. `check.py` recomputes everything below from the raw files.", "",
             f"- control-api images: c0 `{str(prov.get('c0_commit'))[:12]}`, c1 `{str(prov.get('c1_commit'))[:12]}` "
             "(images/provenance.json)",
             f"- prereg.json SHA-256 `{digests.get('prereg.json')}`; aa-prereg.json SHA-256 "
             f"`{digests.get('aa-prereg.json')}`", "",
             "| run | cell | kind | variant | images | control-api image | cpuset | cpu.max | requests/s | read errors | errors |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        rps = f"{r['rps']:.1f}" if isinstance(r["rps"], (int, float)) else "-"
        errors = ", ".join(f"{k} {v}" for k, v in r["errors"].items()) or "none"
        lines.append(f"| {r['label']} | {r['cell']} | {r['kind']} | {r['variant']} | `{r['images']}` | "
                     f"`{str(r['control_api'])[:19]}` | {r['cpuset']} | {r['cpu_max']} | {rps} | {r['read_errors']} | "
                     f"{errors} |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--render", action="store_true", help="write README.md")
    args = parser.parse_args()
    problems, rows, prov, digests = inspect()
    text = render(rows, prov, digests)
    if args.render:
        (EV / "README.md").write_text(text, encoding="utf-8")
    elif (EV / "README.md").is_file() and (EV / "README.md").read_text(encoding="utf-8") != text:
        problems.append("README.md differs from check.py --render")
    for problem in problems:
        print("FAIL", problem)
    print(f"{len(rows)} runs, {len(problems)} problems")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
