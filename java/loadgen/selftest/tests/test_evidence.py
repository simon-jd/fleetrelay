"""A synthetic published directory passes check.py. Each negative control is one change."""

import gzip
import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

SELFTEST = Path(__file__).resolve().parents[1]
LOADGEN = SELFTEST.parent
sys.path.insert(0, str(SELFTEST))

import evidence_check  # noqa: E402

WIDE = LOADGEN / "check" / "testdata" / "wide"
SYNTHETIC = LOADGEN / "check" / "testdata" / "synthetic"
PLAN = SELFTEST / "plan.json"
CHECKER = LOADGEN / "check" / "checker.py"


def _load_checker():
    spec = importlib.util.spec_from_file_location("frj_fixture_checker", CHECKER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_tree_files(src: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    for path in src.iterdir():
        if path.is_file():
            shutil.copy(path, dest / path.name)


def _write_conn(path: Path, rows) -> None:
    lines = ["t_ns,gateway,count,end_ns"]
    for t_ns, gateway, count in rows:
        lines.append(f"{t_ns},{gateway},{count},{t_ns + 1_000_000}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _rest_summary(summary: dict, rest_log: Path, checker) -> None:
    intervals = checker.read_hlog(rest_log)
    merged = None
    elapsed = 0.0
    for interval in intervals:
        merged = interval.histogram if merged is None else merged.add(interval.histogram)
        elapsed = max(elapsed, interval.start_sec + interval.length_sec)
    figures = checker.figures(merged)
    count = int(figures["count"] or 0)
    summary["mode"] = "rest-throughput"
    summary["rest"] = {
        "successes": count,
        "elapsed_seconds": elapsed,
        "requests_per_second": (count / elapsed) if elapsed else 0.0,
        "latency": {
            "count": figures["count"],
            "unit": "us",
            "p50": figures["p50"],
            "p90": figures["p90"],
            "p99": figures["p99"],
            "p99.9": figures["p99.9"],
            "max": figures["max"],
        },
        "log": "rest.hlog",
    }


class EvidenceTest(unittest.TestCase):
    def test_published_directory_passes_and_each_control_fails(self):
        checker = _load_checker()
        base = Path(SELFTEST).parents[2] / "build" / "loadgen-selftest-unit" / "evidence"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        good = base / "good"
        problems = _build(good, checker)
        self.assertEqual(problems, [], problems)
        proc = subprocess.run(
            [sys.executable, "-B", str(good / "check.py")],
            cwd="/tmp",
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        controls = [
            ("missing latest cell", _drop_java_rest, "missing latest attempt for java-rest"),
            ("stale latest failed", _stale_failed, "README says within"),
            ("jar sha differs", _jar_sha, "jar sha256"),
            ("image id differs", _image_id, "image id differs"),
            ("fingerprint differs", _fingerprint, "fingerprint differs"),
            ("checker sha differs", _checker_sha, "checker_sha256"),
            ("conn sum short", _conn_short, "sum"),
            ("readme number edited", _readme_number, "does not match tables.render"),
            ("symlink", _symlink, "symlink:"),
            ("xz file", _xz, "compressed or archive"),
            ("gzip of gzip", _gzip_gzip, "gzip of compressed content"),
            ("failed without cause", _no_cause, "no cause"),
            ("rest figure edited", _rest_figure, "requests_per_second"),
            ("plan.json edited", _plan_edited, "plan_sha256"),
            ("label prefix", _label_prefix, "does not start with p4-3-"),
            ("images sha", _wrong_images_sha, "p4-3-a-go-open-100: images_sha256 does not match images.json"),
            ("dispatcher image", _dispatcher_id, "p4-3-a-go-open-100: dispatcher image_id does not match images.json"),
            ("java device sim", _device_java_sim, "p4-3-a-go-open-100: device-1 image_id does not match images.json"),
            ("images missing", _images_missing, "images.json: missing"),
            ("absolute path", _absolute_path, "images.json: absolute path"),
            ("memory override on a cell without one", _memory_override_changed,
             "p4-3-a-go-open-100: gateway_mem_limit_mib 4096 is not the plan's None"),
            ("memory override missing", _memory_override_dropped,
             "p4-3-a-java-open-5000: gateway_mem_limit_mib None is not the plan's"),
            ("service files missing", _service_files_missing,
             "p4-3-a-java-open-5000: services/events.jsonl or services/state.json is missing"),
            ("service restart not in run.json", _service_restart_unrecorded,
             "p4-3-a-java-open-1000: services_observed does not match services/"),
            ("failed before the window marked beyond", _not_reached_marked_beyond,
             "p4-3-a-go-open-100-void: the run ended before its measured window but instrument_verdict is beyond"),
            ("reached window marked not_reached", _reached_marked_not_reached,
             "p4-3-a-go-open-100: instrument_verdict is not_reached but the run reached its measured window"),
            ("unknown instrument verdict", _unknown_instrument,
             "p4-3-a-go-open-100-earlier: instrument_verdict maybe is not within, beyond, not_reached or unknown"),
            ("no summary marked not_reached", _summary_gone,
             "p4-3-a-go-open-100-void: summary.json is missing, so whether the run reached its measured window is "
             "unknown but instrument_verdict is not_reached"),
            ("killed inside the window marked not_reached", _killed_in_window,
             "p4-3-a-go-open-100-void: instrument_verdict is not_reached but the run reached its measured window"),
            ("killed inside the window marked within", _killed_in_window_within,
             "p4-3-a-go-open-100-void: summary.json is missing although lag.obs.hlog shows the run reached t0 but "
             "instrument_verdict is within, not beyond"),
        ]
        self.assertGreaterEqual(len(controls), 15)
        for name, mutate, needle in controls:
            dest = base / name.replace(" ", "-")
            shutil.copytree(good, dest)
            mutate(dest)
            found = evidence_check.check(dest)
            self.assertTrue(found, name)
            self.assertTrue(any(needle in problem for problem in found), f"{name}: {found}")

    def test_a_failed_latest_attempt_with_instrument_within_is_not_a_readme_claim(self):
        """The attempt row of a failed attempt shows its instrument verdict; only the level line is a claim."""
        checker = _load_checker()
        base = Path(SELFTEST).parents[2] / "build" / "loadgen-selftest-unit" / "evidence-failed-latest"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        good = base / "good"
        self.assertEqual(_build(good, checker), [])
        _stale_failed(good)
        problems, model = evidence_check.inspect(good)
        self.assertTrue(any("README says within" in p for p in problems), problems)
        (good / "README.md").write_bytes(evidence_check.tables.render(model).encode("utf-8"))
        readme = (good / "README.md").read_text(encoding="utf-8")
        self.assertIn("| p4-3-a-go-open-100-earlier | go | go | go-open-100 |", readme)
        self.assertIn("| failed | loadgen exit 1 | within | none |", readme)
        self.assertIn("go-open-100: failed: loadgen exit 1", readme)
        self.assertEqual(evidence_check.check(good), [])

    def test_superseded_attempts_are_listed_and_not_counted(self):
        checker = _load_checker()
        base = Path(SELFTEST).parents[2] / "build" / "loadgen-selftest-unit" / "evidence-superseded"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        good = base / "good"
        self.assertEqual(_build(good, checker), [])
        old = good / "superseded" / "p4-3-d-go-open-100"
        shutil.copytree(good / "runs" / "p4-3-a-go-open-100", old)
        path, record = _superseded_run(good, "p4-3-d-go-open-100")
        record.update(label="p4-3-d-go-open-100", fingerprint="d" * 64, jar={"jar_sha256": "0" * 64},
                      images_sha256="0" * 64, verdict="failed", cause="earlier code")
        _save(path, record)
        problems, model = evidence_check.inspect(good)
        self.assertEqual([p for p in problems if "README" not in p], [])
        (good / "README.md").write_bytes(evidence_check.tables.render(model).encode("utf-8"))
        self.assertEqual(evidence_check.check(good), [])
        readme = (good / "README.md").read_text(encoding="utf-8")
        self.assertIn("| p4-3-d-go-open-100 | go | go-open-100 |", readme)
        self.assertIn("| failed | earlier code | dddddddddddd |", readme)

        controls = [
            ("counted fingerprint", {"fingerprint": "a" * 64}, "belongs under runs/"),
            ("no cause", {"cause": ""}, "superseded p4-3-d-go-open-100: failed attempt has no cause"),
            ("label prefix", {"label": "p4-4-d-go-open-100"}, "label does not start with p4-3-"),
            ("verdict", {"verdict": "incomplete"}, "is not passed or failed"),
        ]
        for name, change, needle in controls:
            dest = base / name.replace(" ", "-")
            shutil.copytree(good, dest)
            path, record = _superseded_run(dest, "p4-3-d-go-open-100")
            record.update(change)
            _save(path, record)
            found = evidence_check.check(dest)
            self.assertTrue(any(needle in problem for problem in found), f"{name}: {found}")
        dest = base / "readme-row-dropped"
        shutil.copytree(good, dest)
        text = (dest / "README.md").read_text(encoding="utf-8")
        (dest / "README.md").write_text(
            "".join(line for line in text.splitlines(True) if "p4-3-d-go-open-100" not in line), encoding="utf-8"
        )
        self.assertIn("README.md does not match tables.render", evidence_check.check(dest))

    def test_recorded_jar_sha_must_match_jar_json(self):
        checker = _load_checker()
        base = Path(SELFTEST).parents[2] / "build" / "loadgen-selftest-unit" / "evidence-jar-sha"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        dest = base / "good"
        problems = _build(dest, checker)
        self.assertEqual(problems, [], problems)
        label = "p4-3-a-go-open-100"
        # Both rules read jar.jar_sha256. One different digest would also report
        # "jar sha256 differs across attempts", so every attempt keeps one value.
        _set_every_jar_sha(dest, "c" * 64)
        found = evidence_check.check(dest)
        names = [
            json.loads(path.read_text(encoding="utf-8"))["label"]
            for path in sorted((dest / "runs").glob("*/run.json"))
        ]
        expected = [f"{name}: jar sha256 does not match jar.json" for name in names]
        self.assertEqual(sorted(found), sorted(expected))
        self.assertEqual(
            [problem for problem in found if problem.startswith(f"{label}:")],
            [f"{label}: jar sha256 does not match jar.json"],
        )

    def test_images_controls_report_the_expected_problem(self):
        checker = _load_checker()
        base = Path(SELFTEST).parents[2] / "build" / "loadgen-selftest-unit" / "evidence-images"
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        good = base / "good"
        problems = _build(good, checker)
        self.assertEqual(problems, [], problems)
        cases = [
            (
                "sha",
                _wrong_images_sha,
                [
                    "p4-3-a-go-open-100: images_sha256 does not match images.json",
                    "p4-3-a-go-open-100: the attempt's images.json does not match its images_sha256",
                ],
            ),
            (
                "dispatcher",
                _dispatcher_id,
                [
                    "image id differs within side go",
                    "p4-3-a-go-open-100: dispatcher image_id does not match images.json",
                ],
            ),
            (
                "device",
                _device_java_sim,
                [
                    "image id differs within side go",
                    "p4-3-a-go-open-100: device-1 image_id does not match images.json",
                ],
            ),
            ("missing", _images_missing, ["images.json: missing"]),
            ("absolute", _absolute_path, ["images.json: absolute path"]),
            (
                "attempt copy edited",
                _attempt_images_edited,
                ["p4-3-a-go-open-100: the attempt's images.json does not match its images_sha256"],
            ),
            ("attempt copy missing", _attempt_images_missing, ["p4-3-a-go-open-100: images.json is missing from the attempt"]),
            ("diagnostic with its own images", _diagnostic_with_own_images, []),
            (
                "diagnostic id differs from its own images",
                _diagnostic_with_wrong_id,
                ["p4-3-a-diag-go-open-5000: dispatcher image_id does not match the attempt's images.json"],
            ),
        ]
        for name, mutate, expected in cases:
            dest = base / name
            shutil.copytree(good, dest)
            mutate(dest)
            found = evidence_check.check(dest)
            self.assertEqual(sorted(found), sorted(expected), f"{name}: {found}")


def _images_document() -> list:
    rows = []
    for side in ("go", "java"):
        for service in ("control-api", "stream-gateway", "dispatcher", "device-sim"):
            rows.append(
                {
                    "service": service,
                    "side": side,
                    "tag": f"fleetrelay-{service}-{side}",
                    "image_id": f"sha256:{service}-{side}",
                }
            )
    return rows


def _attempt_image_ids(side: str) -> dict:
    sim = "sha256:device-sim-go"
    return {
        "control-api": f"sha256:control-api-{side}",
        "gateway-a": f"sha256:stream-gateway-{side}",
        "gateway-b": f"sha256:stream-gateway-{side}",
        "dispatcher": f"sha256:dispatcher-{side}",
        "device-1": sim,
        "device-2": sim,
        "device-3": sim,
        "device-4": sim,
    }


def _build(dest: Path, checker) -> list[str]:
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    plan_sha = _sha(PLAN)
    checker_sha = _sha(CHECKER)
    fingerprint = "a" * 64
    jar_sha = "b" * 64
    images_raw = json.dumps(_images_document()).encode("utf-8")
    images_sha = hashlib.sha256(images_raw).hexdigest()
    image_ids = {"go": _attempt_image_ids("go"), "java": _attempt_image_ids("java")}
    jar = {
        "jar": "java/loadgen/target/loadgen.jar",
        "jar_sha256": jar_sha,
        "dependencies": [],
        "jdk": "openjdk",
        "fingerprint": fingerprint,
    }
    dest.mkdir(parents=True)
    shutil.copyfile(CHECKER, dest / "checker.py")
    shutil.copyfile(PLAN, dest / "plan.json")
    shutil.copyfile(SELFTEST / "evidence_check.py", dest / "check.py")
    (dest / "images.json").write_bytes(images_raw)
    (dest / "jar.json").write_text(json.dumps(jar, indent=2) + "\n", encoding="utf-8")
    (dest / "notes.txt.gz").write_bytes(gzip.compress(b"instrument self-test\n"))
    index = 0
    for side in plan["sides"]:
        for cell in plan["cells"]:
            index += 1
            name = cell["name"].replace("{side}", side)
            label = f"p4-3-a-{name}"
            _write_attempt(
                dest / "runs" / label,
                checker,
                label=label,
                side=side,
                cell=name,
                mode=cell["mode"],
                start=f"2026-06-01T00:00:{index:02d}Z",
                verdict="passed",
                cause="",
                void=False,
                fingerprint=fingerprint,
                checker_sha=checker_sha,
                plan_sha=plan_sha,
                jar=jar,
                image_ids=image_ids[side],
                images_sha=images_sha,
                instrument="within",
            )
    _write_attempt(
        dest / "runs" / "p4-3-a-go-open-100-earlier",
        checker,
        label="p4-3-a-go-open-100-earlier",
        side="go",
        cell="go-open-100",
        mode="open",
        start="2026-06-01T00:00:00Z",
        verdict="failed",
        cause="loadgen exit 1",
        void=False,
        fingerprint=fingerprint,
        checker_sha=checker_sha,
        plan_sha=plan_sha,
        jar=jar,
        image_ids=image_ids["go"],
        images_sha=images_sha,
        instrument="within",
    )
    _write_attempt(
        dest / "runs" / "p4-3-a-go-open-100-void",
        checker,
        label="p4-3-a-go-open-100-void",
        side="go",
        cell="go-open-100",
        mode="open",
        start="2026-05-01T00:00:00Z",
        verdict="failed",
        cause="clock check void",
        void=True,
        fingerprint=fingerprint,
        checker_sha=checker_sha,
        plan_sha=plan_sha,
        jar=jar,
        image_ids=image_ids["go"],
        images_sha=images_sha,
        instrument="not_reached",
        skip_loadgen=True,
        bare_summary={"mode": "open-loop", "measured_window": False, "void": True, "void_reason": "clock check void"},
    )
    for attempt in sorted((dest / "runs").iterdir()):
        (attempt / "images.json").write_bytes(images_raw)
    (dest / "README.md").write_text("placeholder\n", encoding="utf-8")
    problems, model = evidence_check.inspect(dest)
    kept = [problem for problem in problems if "README" not in problem]
    (dest / "README.md").write_bytes(evidence_check.tables.render(model).encode("utf-8"))
    return kept


def _write_attempt(
    attempt: Path,
    checker,
    *,
    label,
    side,
    cell,
    mode,
    start,
    verdict,
    cause,
    void,
    fingerprint,
    checker_sha,
    plan_sha,
    jar,
    image_ids,
    images_sha,
    instrument,
    skip_loadgen=False,
    bare_summary=None,
):
    loadgen = attempt / "loadgen"
    if bare_summary is not None:
        loadgen.mkdir(parents=True, exist_ok=True)
        (loadgen / "summary.json").write_text(json.dumps(bare_summary), encoding="utf-8")
    if not skip_loadgen:
        if mode == "rest":
            _copy_tree_files(SYNTHETIC, loadgen)
            shutil.copy(loadgen / "receipt.hlog", loadgen / "rest.hlog")
            summary = json.loads((loadgen / "summary.json").read_text(encoding="utf-8"))
            _rest_summary(summary, loadgen / "rest.hlog", checker)
        else:
            _copy_tree_files(WIDE, loadgen)
            summary = json.loads((loadgen / "summary.json").read_text(encoding="utf-8"))
            summary["parameters"]["conn_csv_required"] = True
            summary["sessions_closing_ns"] = 6_000_000_000
            if mode == "idle":
                summary["mode"] = "idle"
                summary["sessions_connected_ns"] = 4_500_000_000
                _write_conn(
                    loadgen / "conn.csv",
                    [
                        (4_500_000_000, "10.0.0.1", 0),
                        (4_500_000_000, "10.0.0.2", 0),
                        (5_000_000_000, "10.0.0.1", 1),
                        (5_000_000_000, "10.0.0.2", 1),
                    ],
                )
            else:
                _write_conn(
                    loadgen / "conn.csv",
                    [
                        (1_000_000_000, "10.0.0.1", 0),
                        (1_000_000_000, "10.0.0.2", 0),
                        (4_000_000_000, "10.0.0.1", 1),
                        (4_000_000_000, "10.0.0.2", 1),
                        (5_000_000_000, "10.0.0.1", 1),
                        (5_000_000_000, "10.0.0.2", 1),
                    ],
                )
        (loadgen / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    services = attempt / "services"
    services.mkdir(parents=True, exist_ok=True)
    (services / "events.jsonl").write_text("", encoding="utf-8")
    state = {name: {"restart_count": 0, "oom_killed": False, "status": "running", "exit_code": 0}
             for name in ("control-api", "gateway-a", "gateway-b")}
    (services / "state.json").write_text(json.dumps(state), encoding="utf-8")
    record = {
        "runner": "perf",
        "label": label,
        "start": start,
        "verdict": verdict,
        "exit_code": 0 if verdict == "passed" else 1,
        "cause": cause,
        "void": void,
        "failure": None if not cause else {"step": "loadgen", "error": cause},
        "fingerprint": fingerprint,
        "checker_sha256": checker_sha,
        "plan_sha256": plan_sha,
        "instrument_verdict": instrument,
        "services_observed": checker.service_summary([], state),
        "image_ids": image_ids,
        "images_sha256": images_sha,
        "device_side": "go",
        "jar": jar,
        "parameters": {"cell": cell, "side": side, "mode": mode},
        "overrides": _plan_overrides(cell, side),
    }
    attempt.mkdir(parents=True, exist_ok=True)
    (attempt / "run.json").write_text(json.dumps(record), encoding="utf-8")


def _plan_overrides(cell: str, side: str) -> dict:
    """What perfkit records as ``overrides`` for an attempt of this plan cell."""
    plan = json.loads(PLAN.read_text(encoding="utf-8"))
    for item in plan["cells"]:
        if item["name"].replace("{side}", side) == cell and item.get("gateway_mem_limit_mib") is not None:
            return {"gateway_mem_limit_mib": item["gateway_mem_limit_mib"]}
    return {}


def _memory_override_changed(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100")
    record["overrides"] = {"gateway_mem_limit_mib": 4096}
    _save(path, record)


def _memory_override_dropped(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-java-open-5000")
    record["overrides"] = {}
    _save(path, record)


def _run(dest: Path, label: str) -> tuple[Path, dict]:
    path = dest / "runs" / label / "run.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def _superseded_run(dest: Path, label: str) -> tuple[Path, dict]:
    path = dest / "superseded" / label / "run.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def _save(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record), encoding="utf-8")


def _drop_java_rest(dest: Path) -> None:
    shutil.rmtree(dest / "runs" / "p4-3-a-java-rest")


def _service_files_missing(dest: Path) -> None:
    (dest / "runs" / "p4-3-a-java-open-5000" / "services" / "events.jsonl").unlink()


def _service_restart_unrecorded(dest: Path) -> None:
    services = dest / "runs" / "p4-3-a-java-open-1000" / "services"
    (services / "events.jsonl").write_text(
        json.dumps({"time_ns": 5, "service": "control-api", "action": "oom"}) + "\n", encoding="utf-8")


def _not_reached_marked_beyond(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100-void")
    record["instrument_verdict"] = "beyond"
    _save(path, record)


def _reached_marked_not_reached(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100")
    record["instrument_verdict"] = "not_reached"
    _save(path, record)


def _unknown_instrument(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100-earlier")
    record["instrument_verdict"] = "maybe"
    _save(path, record)


def _summary_gone(dest: Path) -> None:
    (dest / "runs" / "p4-3-a-go-open-100-void" / "loadgen" / "summary.json").unlink()


def _killed_in_window(dest: Path) -> None:
    loadgen = dest / "runs" / "p4-3-a-go-open-100-void" / "loadgen"
    (loadgen / "summary.json").unlink()
    shutil.copy(WIDE / "lag.hlog", loadgen / "lag.obs.hlog")


def _killed_in_window_within(dest: Path) -> None:
    _killed_in_window(dest)
    path, record = _run(dest, "p4-3-a-go-open-100-void")
    record["instrument_verdict"] = "within"
    _save(path, record)


def _stale_failed(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100-earlier")
    record["start"] = "2026-07-01T00:00:00Z"
    _save(path, record)


def _jar_sha(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100")
    record["jar"]["jar_sha256"] = "c" * 64
    _save(path, record)


def _set_every_jar_sha(dest: Path, digest: str) -> None:
    for path in sorted((dest / "runs").glob("*/run.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        record["jar"]["jar_sha256"] = digest
        _save(path, record)


def _image_id(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100")
    record["image_ids"]["gateway-a"] = "sha256:other"
    _save(path, record)


def _fingerprint(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-java-idle-100")
    record["fingerprint"] = "d" * 64
    _save(path, record)


def _checker_sha(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-idle-100")
    record["checker_sha256"] = "e" * 64
    _save(path, record)


def _conn_short(dest: Path) -> None:
    path = dest / "runs" / "p4-3-a-go-open-100" / "loadgen" / "conn.csv"
    text = path.read_text(encoding="utf-8").replace("5000000000,10.0.0.2,1", "5000000000,10.0.0.2,0")
    path.write_text(text, encoding="utf-8")


def _readme_number(dest: Path) -> None:
    path = dest / "README.md"
    text = path.read_text(encoding="utf-8")
    text = text.replace("steady_receipt_count=", "steady_receipt_count=1", 1)
    path.write_text(text, encoding="utf-8")


def _symlink(dest: Path) -> None:
    (dest / "linked-plan.json").symlink_to(dest / "plan.json")


def _xz(dest: Path) -> None:
    (dest / "payload.xz").write_bytes(b"\xfd7zXZ\x00" + b"\x00\x00")


def _gzip_gzip(dest: Path) -> None:
    inner = gzip.compress(b"already compressed\n")
    (dest / "nested.txt.gz").write_bytes(gzip.compress(inner))


def _no_cause(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100-earlier")
    record["cause"] = ""
    record["failure"] = None
    _save(path, record)


def _rest_figure(dest: Path) -> None:
    summary_path = dest / "runs" / "p4-3-a-go-rest" / "loadgen" / "summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    summary["rest"]["requests_per_second"] = float(summary["rest"]["requests_per_second"]) + 1
    summary_path.write_text(json.dumps(summary), encoding="utf-8")


def _plan_edited(dest: Path) -> None:
    plan = json.loads((dest / "plan.json").read_text(encoding="utf-8"))
    plan["cells"][0]["sessions"] = 101
    (dest / "plan.json").write_text(json.dumps(plan), encoding="utf-8")


def _label_prefix(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-java-open-100")
    record["label"] = "other-java-open-100"
    _save(path, record)


def _wrong_images_sha(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100")
    record["images_sha256"] = "f" * 64
    _save(path, record)


def _dispatcher_id(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100")
    record["image_ids"]["dispatcher"] = "sha256:dispatcher-other"
    _save(path, record)


def _device_java_sim(dest: Path) -> None:
    path, record = _run(dest, "p4-3-a-go-open-100")
    record["image_ids"]["device-1"] = "sha256:device-sim-java"
    _save(path, record)


def _images_missing(dest: Path) -> None:
    (dest / "images.json").unlink()


def _absolute_path(dest: Path) -> None:
    path = dest / "images.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data[0]["source"] = "/opt/fleetrelay/control-api"
    raw = json.dumps(data).encode("utf-8")
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    for run_path in sorted((dest / "runs").glob("*/run.json")):
        record = json.loads(run_path.read_text(encoding="utf-8"))
        record["images_sha256"] = digest
        _save(run_path, record)
        (run_path.parent / "images.json").write_bytes(raw)


def _attempt_images_edited(dest: Path) -> None:
    path = dest / "runs" / "p4-3-a-go-open-100" / "images.json"
    path.write_bytes(path.read_bytes() + b"\n")


def _attempt_images_missing(dest: Path) -> None:
    (dest / "runs" / "p4-3-a-go-open-100" / "images.json").unlink()


def _diagnostic(dest: Path, dispatcher_id: str) -> None:
    """An attempt outside the plan (no cell) made with another images.json, consistent with its own copy."""
    source = dest / "runs" / "p4-3-a-go-open-5000"
    target = dest / "runs" / "p4-3-a-diag-go-open-5000"
    shutil.copytree(source, target)
    rows = _images_document()
    for row in rows:
        row["image_id"] = row["image_id"] + "-older"
    raw = json.dumps(rows).encode("utf-8")
    (target / "images.json").write_bytes(raw)
    path, record = _run(dest, "p4-3-a-diag-go-open-5000")
    ids = {key: value + "-older" for key, value in record["image_ids"].items()}
    ids["dispatcher"] = dispatcher_id
    record.update(label="p4-3-a-diag-go-open-5000", start="2026-06-01T00:01:00Z",
                  images_sha256=hashlib.sha256(raw).hexdigest(), image_ids=ids, overrides={})
    record["parameters"] = dict(record["parameters"], cell="")
    _save(path, record)
    problems, model = evidence_check.inspect(dest)
    (dest / "README.md").write_bytes(evidence_check.tables.render(model).encode("utf-8"))


def _diagnostic_with_own_images(dest: Path) -> None:
    _diagnostic(dest, "sha256:dispatcher-go-older")


def _diagnostic_with_wrong_id(dest: Path) -> None:
    _diagnostic(dest, "sha256:dispatcher-go")


if __name__ == "__main__":
    unittest.main()
