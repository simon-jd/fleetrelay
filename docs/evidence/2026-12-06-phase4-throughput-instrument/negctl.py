#!/usr/bin/env python3
"""Negative controls for check.py: each control changes one raw value in a scratch copy of this evidence directory
and check.py must fail; the unchanged copy must pass, and so must two copies with a well-formed failed read counted in
its window (check.py re-renders README.md for them). Writes negctl.json next to this file.

usage: python3 -B docs/evidence/<date>-phase4-throughput-instrument/negctl.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

EV = Path(__file__).resolve().parent
ROOT = EV.parents[2]


def runs(ev, suffix):
    found = sorted(p for p in (ev / "runs").iterdir() if p.name.endswith(suffix))
    if len(found) != 1:
        raise SystemExit(f"no single run ending in {suffix}")
    return found[0]


def edit_json(path, change):
    data = json.loads(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def run_json(suffix, change):
    return lambda ev: edit_json(runs(ev, suffix) / "run.json", change)


def summary_json(suffix, change):
    return lambda ev: edit_json(runs(ev, suffix) / "loadgen" / "summary.json", change)


def file_json(name, change):
    return lambda ev: edit_json(ev / name, change)


def c0_ca(ev):
    rows = json.loads((ev / "images" / "images-c0.json").read_text())
    return [r for r in rows if (r["service"], r["side"]) == ("control-api", "java")][0]


def set_ca(field, value):
    def change(rows):
        for r in rows:
            if (r["service"], r["side"]) == ("control-api", "java"):
                r[field] = value
    return change


def add_error(kind, windows):
    def change(s):
        s["counts"]["errors"][kind] = 3
        if windows:
            s["windows"]["steady"]["counts"]["errors"][kind] = 3
    return change


def drop_run(suffix):
    return lambda ev: shutil.rmtree(runs(ev, suffix))


def append(path_name, text):
    return lambda ev: (ev / path_name).write_text((ev / path_name).read_text() + text)


CONTROLS = [
    ("images-c1-control-api-not-from-a-commit", file_json("images/images-c1.json", set_ca("built_from", {"kind": "fingerprint", "value": "x"}))),
    ("images-c1-differs-elsewhere", file_json("images/images-c1.json", lambda rows: rows[-1].update(image_id="sha256:other"))),
    ("images-local-path", file_json("images/images-c0.json", lambda rows: rows[0].update(log="/var/tmp/x.log"))),
    ("provenance-c1-commit", file_json("images/provenance.json", lambda p: p.update(c1_commit="0" * 40))),
    ("same-control-api-ids", lambda ev: edit_json(ev / "images/images-c1.json", set_ca("image_id", c0_ca(ev)["image_id"]))),
    ("prereg-absolute-variant-images", file_json("prereg.json", lambda p: p["variants"]["A"].update(images="/abs/images-c0.json"))),
    ("prereg-kind-aa", file_json("prereg.json", lambda p: p.update(kind="aa"))),
    ("prereg-variant-ids", file_json("prereg.json", lambda p: p["variants"]["B"].update(image_ids=p["variants"]["A"]["image_ids"]))),
    ("prereg-c2-one-cpu", file_json("prereg.json", lambda p: p["cells"]["c2"]["overrides"].update(control_api_cpus=1))),
    ("aa-prereg-kind", file_json("aa-prereg.json", lambda p: p.update(kind="java-only"))),
    ("run-absolute-images", run_json("c1-p0-b", lambda r: r.update(images="<repo>/" + r["images"]))),
    ("run-other-variant-images", run_json("c1-p0-b", lambda r: r.update(images=r["images"].replace("images-c1", "images-c0")))),
    ("run-image-ids", run_json("c1-p0-b", lambda r: r.update(image_ids={}))),
    ("run-images-sha256", run_json("c1-p0-b", lambda r: r.update(images_sha256="0" * 64))),
    ("run-stack-control-api", lambda ev: edit_json(runs(ev, "c1-p0-b") / "run.json",
                                                    lambda r: r["verified_stack"]["control-api"].update(image_id=c0_ca(ev)["image_id"]))),
    ("run-c2-cpu-max", run_json("c2-p0-a", lambda r: r["verified_stack"]["control-api"]["cgroup"].update({"cpu.max": "100000 100000"}))),
    ("run-c2-cpuset", run_json("c2-p0-a", lambda r: r["verified_stack"]["control-api"]["HostConfig"].update(CpusetCpus="0-1"))),
    ("run-limits", run_json("c2-p0-b", lambda r: r["limits"]["control-api"].update(nano_cpus=1_000_000_000))),
    ("run-without-rest-read", run_json("c1-p0-a", lambda r: r.update(loadgen_argv=[a for a in r["loadgen_argv"] if a != "--rest-read"]))),
    ("run-kind", run_json("c1-p0-a", lambda r: r.update(kind="go-vs-java"))),
    ("run-prereg-sha256", run_json("aa-p0-a", lambda r: r.update(prereg_sha256="0" * 64))),
    ("run-failed", run_json("aa-p0-b", lambda r: r.update(exit_code=1))),
    ("run-fingerprint", run_json("c2-p0-b", lambda r: r.update(fingerprint="0" * 64))),
    ("run-jar", run_json("c1-p0-a", lambda r: r["jar"].update(jar_sha256="0" * 64))),
    ("summary-bad-error-kind", summary_json("c1-p0-b", add_error("read_failed", True))),
    ("summary-read-error-outside-windows", summary_json("c1-p0-b", add_error("read_http_500", False))),
    ("summary-successes", summary_json("c2-p0-a", lambda s: s["rest"].update(successes=s["rest"]["successes"] + 1))),
    ("aa-halves-differ", lambda ev: edit_json(runs(ev, "aa-p0-b") / "run.json",
                                               lambda r: r["verified_stack"]["control-api"].update(image_id="sha256:x"))),
    ("missing-half", drop_run("c2-p0-b")),
    ("jar-json", file_json("jar.json", lambda j: j.update(jar_sha256="0" * 64))),
    ("checker-copy", append("checker.py", "\n# changed\n")),
    ("readme", append("README.md", "\nchanged\n")),
]


# Controls that must still pass: a well-formed failed read, counted in the totals and in its window, is a counted
# error and not a check failure (check.py re-renders README.md first, since the table shows read errors).
PASS_CONTROLS = [
    ("read-error-in-window-is-counted", summary_json("c1-p0-b", add_error("read_http_500", True))),
    ("read-io-error-in-window-is-counted", summary_json("c2-p0-a", add_error("read_http_io", True))),
]


def scratch(tmp):
    ev = tmp / EV.relative_to(ROOT)
    shutil.copytree(EV, ev)
    checker = tmp / "java" / "loadgen" / "check"
    checker.mkdir(parents=True)
    shutil.copyfile(ROOT / "java" / "loadgen" / "check" / "checker.py", checker / "checker.py")
    return ev


def check(ev):
    proc = subprocess.run([sys.executable, "-B", str(ev / "check.py")], capture_output=True, text=True)
    fails = [line for line in proc.stdout.splitlines() if line.startswith("FAIL")]
    return proc.returncode, fails


def main():
    results = []
    with tempfile.TemporaryDirectory(prefix="frj-p417-negctl-") as tmp:
        code, fails = check(scratch(Path(tmp) / "baseline"))
        results.append({"control": "baseline", "exit": code, "detected": None, "first_failure": fails[:1]})
        for name, change in CONTROLS:
            ev = scratch(Path(tmp) / name)
            change(ev)
            code, fails = check(ev)
            results.append({"control": name, "exit": code, "detected": code != 0, "first_failure": fails[:1]})
        for name, change in PASS_CONTROLS:
            ev = scratch(Path(tmp) / name)
            change(ev)
            subprocess.run([sys.executable, "-B", str(ev / "check.py"), "--render"], capture_output=True, text=True)
            code, fails = check(ev)
            counted = "| 3 |" in (ev / "README.md").read_text(encoding="utf-8")
            results.append({"control": name, "exit": code, "expect": "pass", "detected": None,
                            "passed": code == 0 and counted, "first_failure": fails[:1]})
    (EV / "negctl.json").write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
    detected = sum(1 for r in results[1:] if r["detected"])
    passed = sum(1 for r in results if r.get("passed"))
    print(f"{len(CONTROLS)} controls, baseline {'pass' if results[0]['exit'] == 0 else 'FAIL'}, "
          f"detected {detected}/{len(CONTROLS)}; must-pass {passed}/{len(PASS_CONTROLS)}")
    return 0 if results[0]["exit"] == 0 and detected == len(CONTROLS) and passed == len(PASS_CONTROLS) else 1


if __name__ == "__main__":
    sys.exit(main())
