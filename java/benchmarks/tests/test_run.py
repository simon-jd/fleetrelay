"""Unit tests of java/benchmarks/run: parameters, order, commands, result checks, jar identity, label rules.

Run from the repository root: python3 -m unittest discover -s java/benchmarks/tests -t java/benchmarks/tests
Nothing here starts a JVM, builds, takes the lab lock or writes outside a temporary directory.
"""
import argparse
import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import pathlib
import subprocess
import tempfile
import unittest
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
RUN = HERE.parent / "run"


def load_run():
    loader = importlib.machinery.SourceFileLoader("benchmarks_run", str(RUN))
    spec = importlib.util.spec_from_loader("benchmarks_run", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


run = load_run()

PARAMS = {
    "include": [r"^dev\.fleetrelay\."],
    "forks": 2,
    "warmup_iterations": 3,
    "warmup_time": "500ms",
    "iterations": 3,
    "time": "1s",
    "jvm_options": ["-Xms256m", "-Xmx256m", "-XX:+UseG1GC"],
    "cpuset": "efficiency",
    "timeout_s": 3600,
    "pairs": 2,
    "first": "A",
    "fold_factor": 2,
    "expect_folded": ["Controls.unconsumed"],
}


def params(**changes):
    p = copy.deepcopy(PARAMS)
    for key, value in changes.items():
        if value is KeyError:
            p.pop(key)
        else:
            p[key] = value
    return p


def row(benchmark, score, unit="ns/op", mode="avgt", params=None, secondary=None):
    return {"benchmark": benchmark, "mode": mode, "threads": 1, "forks": 1, "params": params or {},
            "score": score, "error": 0.0, "unit": unit, "secondary": secondary or {}}


BASE = "dev.fleetrelay.benchmarks.Controls.baseline"
UNCONSUMED = "dev.fleetrelay.benchmarks.Controls.unconsumed"
CONSUMED = "dev.fleetrelay.benchmarks.Controls.consumed"
STRUCT = "dev.fleetrelay.gateway.delivery.StructBench.jsonToStruct"


class ParamsTest(unittest.TestCase):

    def test_valid_params_pass(self):
        self.assertEqual(run.validate_params(params()), params())

    def test_optional_jmh_params_pass(self):
        run.validate_params(params(jmh_params={"shape": ["small", "64k"]}))

    def test_missing_unknown_and_mistyped_keys_are_refused(self):
        for bad in (params(forks=KeyError), dict(params(), extra=1), params(forks="2"), params(forks=True),
                    params(include="x"), params(fold_factor="2")):
            with self.assertRaises(run.SetupError):
                run.validate_params(bad)

    def test_value_rules(self):
        for bad in (params(include=[]), params(include=["("]), params(forks=0), params(iterations=0),
                    params(warmup_iterations=-1), params(time="1"), params(warmup_time="0s"),
                    params(jvm_options=["-Xmx256m -Xms256m"]), params(jvm_options=["Xmx256m"]),
                    params(cpuset="lab"), params(timeout_s=0), params(pairs=0), params(first="C"),
                    params(fold_factor=1), params(expect_folded=[""]),
                    params(jmh_params={"shape": []}), params(jmh_params={"shape": ["a,b"]}),
                    params(jmh_params={"bad name": ["a"]})):
            with self.assertRaises(run.SetupError, msg=str(bad)):
                run.validate_params(bad)

    def test_load_params_refuses_unreadable_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "p.json"
            path.write_text("{")
            with self.assertRaises(run.SetupError):
                run.load_params(path)
            path.write_text(json.dumps(PARAMS))
            self.assertEqual(run.load_params(path)["forks"], 2)


class CpusetTest(unittest.TestCase):

    def test_named_sets_fit_the_largest_group_and_avoid_the_runner(self):
        runner_cpus = set(run.perfkit.RUNNER_CPUS)
        for name in run.CPUSETS:
            cpus = run.cpuset_cpus(name)
            self.assertGreaterEqual(len(cpus), run.MAX_BENCHMARK_THREADS, name)
            self.assertFalse(cpus & runner_cpus, name)

    def test_sets_are_the_plan_sets(self):
        lab = run.perfkit.PLANS["lab"]
        performance = set().union(*(run.perfkit.cpu_set(lab[s]) for s in
                                    ("control-api", "dispatcher", "gateway-a", "gateway-b", "postgres", "redis")))
        self.assertEqual(run.cpuset_cpus("performance"), performance | {14, 15})
        devices = set().union(*(run.perfkit.cpu_set(lab[f"device-{i}"]) for i in range(1, 5)))
        self.assertEqual(run.cpuset_cpus("efficiency"), devices | set(range(20, 28)))

    def test_a_small_set_is_refused(self):
        saved = dict(run.CPUSETS)
        try:
            run.CPUSETS["tiny"] = "4-5"
            with self.assertRaises(run.SetupError):
                run.cpuset_cpus("tiny")
            run.CPUSETS["overlap"] = "20-31"
            with self.assertRaises(run.SetupError):
                run.cpuset_cpus("overlap")
        finally:
            run.CPUSETS.clear()
            run.CPUSETS.update(saved)

    def test_affinity_is_read_from_the_child(self):
        def capture(command):
            self.assertEqual(command[:3], ["taskset", "-c", "16,17"])
            return 0, "Name:\tcat\nCpus_allowed_list:\t16-17\n", ""
        self.assertEqual(run.affinity_of("16,17", capture), {16, 17})
        with self.assertRaises(run.SetupError):
            run.affinity_of("16", lambda command: (1, "", "invalid"))


class OrderTest(unittest.TestCase):

    def test_pairs_alternate(self):
        self.assertEqual([v for _, _, v in run.run_order(3, "A")], ["A", "B", "B", "A", "A", "B"])
        self.assertEqual([v for _, _, v in run.run_order(2, "B")], ["B", "A", "A", "B"])
        self.assertEqual(run.run_order(1, "A"), [(0, 0, "A"), (0, 1, "B")])


class CommandTest(unittest.TestCase):

    def test_jmh_command(self):
        p = params(jmh_params={"shape": ["small", "64k"], "regime": ["full"]})
        command = run.jmh_command("/jdk/bin/java", "/w/benchmarks.jar", p, "/o/jmh.json", "/o/jmh.log", "16,17")
        self.assertEqual(command[:6], ["taskset", "-c", "16,17", "/jdk/bin/java", "-jar", "/w/benchmarks.jar"])
        self.assertIn(r"^dev\.fleetrelay\.", command)
        self.assertIn(run.BASELINE_PATTERN, command)

        def value(flag):
            return command[command.index(flag) + 1]
        self.assertEqual((value("-f"), value("-wi"), value("-w"), value("-i"), value("-r")),
                         ("2", "3", "500ms", "3", "1s"))
        self.assertEqual(value("-jvm"), "/jdk/bin/java")
        self.assertEqual(value("-jvmArgs"), "-Xms256m -Xmx256m -XX:+UseG1GC")
        self.assertEqual((value("-rf"), value("-rff"), value("-o"), value("-foe")),
                         ("json", "/o/jmh.json", "/o/jmh.log", "true"))
        ps = [command[i + 1] for i, part in enumerate(command) if part == "-p"]
        self.assertEqual(ps, ["regime=full", "shape=small,64k"])

    def test_no_jvm_args_flag_without_options(self):
        command = run.jmh_command("java", "j.jar", params(jvm_options=[]), "r", "l", "16")
        self.assertNotIn("-jvmArgs", command)

    def test_baseline_pattern_matches_only_the_baseline(self):
        import re
        self.assertTrue(re.search(run.BASELINE_PATTERN, BASE))
        self.assertFalse(re.search(run.BASELINE_PATTERN, BASE + "2"))

    def test_flags_command_uses_the_same_options_and_cpus(self):
        command = run.flags_command("/jdk/bin/java", params(), "16,17")
        self.assertEqual(command, ["taskset", "-c", "16,17", "/jdk/bin/java", "-Xms256m", "-Xmx256m",
                                   "-XX:+UseG1GC", "-XX:+PrintFlagsFinal", "-version"])


class ResultsTest(unittest.TestCase):

    def test_parse_results_flattens_jmh_json(self):
        data = [{
            "benchmark": "dev.fleetrelay.benchmarks.OutboundBench.reliable_p2", "mode": "avgt", "threads": 3,
            "forks": 1, "params": {"regime": "full", "work": "200"},
            "primaryMetric": {"score": 81.5, "scoreError": 2.0, "scoreUnit": "ns/op"},
            "secondaryMetrics": {"dropped": {"score": 1200.0, "scoreUnit": "#"},
                                 "pushed": {"score": 9000.0, "scoreUnit": "#"}},
        }]
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "jmh.json"
            path.write_text(json.dumps(data))
            rows = run.parse_results(path)
            self.assertEqual(rows[0]["score"], 81.5)
            self.assertEqual(rows[0]["secondary"], {"dropped": 1200.0, "pushed": 9000.0})
            self.assertEqual(rows[0]["params"]["regime"], "full")
            path.write_text("{}")
            with self.assertRaises(run.CheckFailed):
                run.parse_results(path)

    def test_negative_control_folded_and_real_benchmarks_not(self):
        rows = [row(BASE, 0.30), row(UNCONSUMED, 0.32), row(CONSUMED, 6.5), row(STRUCT, 1.2, unit="us/op"),
                row(STRUCT, 800.0, unit="ops/ms", mode="thrpt")]
        folded, problems = run.fold_check(rows, 2, ["Controls.unconsumed"])
        self.assertEqual(folded, [UNCONSUMED])
        self.assertEqual(problems, [])

    def test_a_folded_real_benchmark_is_a_problem(self):
        rows = [row(BASE, 0.30), row(UNCONSUMED, 0.31), row(STRUCT, 0.0004, unit="us/op")]
        folded, problems = run.fold_check(rows, 2, ["Controls.unconsumed"])
        self.assertIn(STRUCT, folded)
        self.assertEqual(len(problems), 1)
        self.assertIn("StructBench.jsonToStruct", problems[0])

    def test_an_unfolded_negative_control_is_a_problem(self):
        rows = [row(BASE, 0.30), row(UNCONSUMED, 5.0)]
        _, problems = run.fold_check(rows, 2, ["Controls.unconsumed"])
        self.assertEqual(problems, ["negative control Controls.unconsumed was not reported folded"])

    def test_missing_baseline_or_unknown_unit_is_a_problem(self):
        _, problems = run.fold_check([row(UNCONSUMED, 0.3)], 2, [])
        self.assertTrue(problems)
        _, problems = run.fold_check([row(BASE, 0.3), row(STRUCT, 3.0, unit="#")], 2, [])
        self.assertTrue(problems)

    def test_regimes(self):
        rel = "dev.fleetrelay.benchmarks.OutboundBench.reliable_p4"
        tel = "dev.fleetrelay.benchmarks.OutboundBench.telemetry_p4"
        good = [
            # some overflows are tolerated near empty (the parked consumer wakes late), 10 % is the limit
            row(rel, 90, params={"regime": "empty"}, secondary={"pushed": 9e5, "dropped": 1e5}),
            row(rel, 90, params={"regime": "empty"}, secondary={"pushed": 5e5, "dropped": 0}),
            row(rel, 90, params={"regime": "full"}, secondary={"pushed": 5e5, "dropped": 5e5}),
            row(tel, 50, params={"regime": "empty"}, secondary={"puts": 1.5e5, "drains": 1e5, "emptyDrains": 4e6}),
            # many empty drains in full are retries and do not matter; puts per drain decide
            row(tel, 50, params={"regime": "full"}, secondary={"puts": 4e6, "drains": 1e6, "emptyDrains": 9e6}),
            row(STRUCT, 1.0),
        ]
        self.assertEqual(run.regime_check(good), [])
        bad = [
            row(rel, 90, params={"regime": "empty"}, secondary={"pushed": 89e4, "dropped": 11e4}),
            row(rel, 90, params={"regime": "full"}, secondary={"pushed": 5e5, "dropped": 4e5}),
            row(tel, 50, params={"regime": "empty"}, secondary={"puts": 1e5, "drains": 1e5, "emptyDrains": 0}),
            row(tel, 50, params={"regime": "empty"}, secondary={"puts": 2e5, "drains": 1e5, "emptyDrains": 4e6}),
            row(tel, 50, params={"regime": "full"}, secondary={"puts": 3e5, "drains": 1e5, "emptyDrains": 1}),
            row(rel, 90, params={"regime": "full"}, secondary={}),
            row(tel, 50, params={"regime": "full"}, secondary={"puts": 3e5, "drains": 0, "emptyDrains": 1}),
        ]
        self.assertEqual(len(run.regime_check(bad)), 7)

    def test_regimes_on_typical_counts(self):
        """Counts of the size a work-2000 run produces, with a small near-empty overflow share (under the 10 %
        limit): every regime holds."""
        rel = "dev.fleetrelay.benchmarks.OutboundBench.reliable_p8"
        tel = "dev.fleetrelay.benchmarks.OutboundBench.telemetry_p1"
        rows = [
            row(rel, 31865, params={"regime": "empty"}, secondary={"pushed": 1.5e6, "dropped": 0}),
            row(rel, 2175, params={"regime": "full"}, secondary={"pushed": 2.9e5, "dropped": 3.5e7}),
            row(rel.replace("p8", "p1"), 5401, params={"regime": "empty"}, secondary={"pushed": 9.62e5, "dropped": 3.8e4}),
            row(tel, 2661, params={"regime": "empty"}, secondary={"puts": 1.1e6, "drains": 1.1e6, "emptyDrains": 9e7}),
            row(tel, 2243, params={"regime": "full"}, secondary={"puts": 1.3e7, "drains": 1.5e5, "emptyDrains": 7e4}),
        ]
        self.assertEqual(run.regime_check(rows), [])


def make_jar(path, entries):
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)


class IdentityTest(unittest.TestCase):

    GATEWAY = {
        "BOOT-INF/classes/dev/fleetrelay/gateway/delivery/GoPayloadStruct.class": b"gps",
        "BOOT-INF/classes/dev/fleetrelay/gateway/delivery/GoPayloadStruct$Frame.class": b"frame",
        "BOOT-INF/classes/dev/fleetrelay/gateway/connect/GoStructText.class": b"text",
        "BOOT-INF/classes/dev/fleetrelay/gateway/delivery/DeliveryLoop.class": b"other",
    }
    DEVICE = {"BOOT-INF/classes/dev/fleetrelay/devicesim/CommandDigest.class": b"digest"}

    def bench(self, **overrides):
        entries = {
            "dev/fleetrelay/gateway/delivery/GoPayloadStruct.class": b"gps",
            "dev/fleetrelay/gateway/delivery/GoPayloadStruct$Frame.class": b"frame",
            "dev/fleetrelay/gateway/connect/GoStructText.class": b"text",
            "dev/fleetrelay/devicesim/CommandDigest.class": b"digest",
            "dev/fleetrelay/gateway/delivery/StructBench.class": b"bench",
        }
        for name, data in overrides.items():
            if data is None:
                entries.pop(name)
            else:
                entries[name] = data
        return entries

    def check(self, bench_entries):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            make_jar(tmp / "benchmarks.jar", bench_entries)
            make_jar(tmp / "stream-gateway.jar", self.GATEWAY)
            make_jar(tmp / "device-sim.jar", self.DEVICE)
            return run.identity_check(tmp / "benchmarks.jar",
                                      {"stream-gateway": tmp / "stream-gateway.jar",
                                       "device-sim": tmp / "device-sim.jar"})

    def test_identical_classes_pass_and_are_recorded(self):
        record, problems = self.check(self.bench())
        self.assertEqual(problems, [])
        self.assertEqual(sorted(record), ["dev/fleetrelay/devicesim/CommandDigest.class",
                                          "dev/fleetrelay/gateway/connect/GoStructText.class",
                                          "dev/fleetrelay/gateway/delivery/GoPayloadStruct$Frame.class",
                                          "dev/fleetrelay/gateway/delivery/GoPayloadStruct.class"])

    def test_a_changed_class_is_refused(self):
        _, problems = self.check(self.bench(**{"dev/fleetrelay/devicesim/CommandDigest.class": b"copy"}))
        self.assertEqual(problems, ["dev/fleetrelay/devicesim/CommandDigest.class differs from the application jar"])

    def test_a_missing_nested_class_is_refused(self):
        _, problems = self.check(self.bench(**{"dev/fleetrelay/gateway/delivery/GoPayloadStruct$Frame.class": None}))
        self.assertEqual(len(problems), 1)
        self.assertIn("missing from the benchmark jar", problems[0])

    def test_an_extra_class_is_refused(self):
        _, problems = self.check(self.bench(**{"dev/fleetrelay/gateway/delivery/GoPayloadStruct$Copy.class": b"x"}))
        self.assertEqual(len(problems), 1)
        self.assertIn("not in the application jar", problems[0])


class LabelTest(unittest.TestCase):

    def test_counted_labels_need_the_manifest(self):
        saved = run.perfkit.COUNTED_LABEL_PREFIXES
        try:
            run.perfkit.COUNTED_LABEL_PREFIXES = ("p4-4-", "p4-5-", "p4-7-", "p5-10-")
            with self.assertRaises(run.SetupError):
                run.manifest_path("p5-10-jmh-a", {})
            self.assertEqual(run.manifest_path("p5-10-jmh-a", {"FRJ_PERF_MANIFEST": "/m.jsonl"}), "/m.jsonl")
            self.assertIsNone(run.manifest_path("p5-4-st-aa", {}))
        finally:
            run.perfkit.COUNTED_LABEL_PREFIXES = saved

    def test_labkit_manifest_rule_is_honoured_when_present(self):
        had = hasattr(run.labkit, "manifest_required")
        saved = getattr(run.labkit, "manifest_required", None)
        try:
            run.labkit.manifest_required = lambda label: label.startswith("p6-")
            with self.assertRaises(run.SetupError):
                run.manifest_path("p6-1-x", {})
            self.assertIsNone(run.manifest_path("p5-4-st-x", {}))
        finally:
            if had:
                run.labkit.manifest_required = saved
            else:
                del run.labkit.manifest_required


class GitTest(unittest.TestCase):
    """Sources comparison and export on a throwaway repository."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        env_args = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]

        def git(*args):
            subprocess.run(["git", *env_args, "-C", str(self.repo), *args], check=True, capture_output=True)
        self.git = git
        git("init", "-q")
        (self.repo / "java" / "benchmarks").mkdir(parents=True)
        (self.repo / "java" / "relay").mkdir(parents=True)
        (self.repo / "api").mkdir()
        (self.repo / "docs").mkdir()
        (self.repo / "java" / "benchmarks" / "B.java").write_text("bench\n")
        (self.repo / "java" / "relay" / "R.java").write_text("one\n")
        (self.repo / "api" / "relay.proto").write_text("proto\n")
        (self.repo / "docs" / "x.md").write_text("doc\n")
        script = self.repo / "java" / "mvn"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        git("add", "-A")
        git("commit", "-q", "-m", "a")
        self.a = run.resolve_rev(self.repo, "HEAD")
        (self.repo / "java" / "relay" / "R.java").write_text("two\n")
        git("commit", "-q", "-am", "b")
        self.b = run.resolve_rev(self.repo, "HEAD")
        (self.repo / "java" / "benchmarks" / "B.java").write_text("changed\n")
        git("commit", "-q", "-am", "c")
        self.c = run.resolve_rev(self.repo, "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def test_same_benchmark_sources(self):
        self.assertTrue(run.same_benchmark_sources(self.repo, self.a, self.b))
        self.assertFalse(run.same_benchmark_sources(self.repo, self.a, self.c))

    def test_unknown_rev_is_refused(self):
        with self.assertRaises(run.SetupError):
            run.resolve_rev(self.repo, "no-such-branch")

    def test_export_holds_java_and_api_with_modes(self):
        dest = pathlib.Path(self.tmp.name) / "tree"
        run.export_tree(self.repo, self.b, dest)
        self.assertEqual((dest / "java" / "relay" / "R.java").read_text(), "two\n")
        self.assertTrue((dest / "api" / "relay.proto").exists())
        self.assertFalse((dest / "docs").exists())
        self.assertTrue((dest / "java" / "mvn").stat().st_mode & 0o100)


class WorktreeTest(unittest.TestCase):
    """--worktree: the copy of the working tree's java/ and api/ files, and the plan's refusals."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        env_args = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]

        def git(*args):
            subprocess.run(["git", *env_args, "-C", str(self.repo), *args], check=True, capture_output=True)
        git("init", "-q")
        for name, text in (("java/relay/R.java", "one\n"), ("java/relay/Gone.java", "gone\n"),
                           ("api/relay.proto", "proto\n"), ("docs/x.md", "doc\n"), (".gitignore", "target/\n")):
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        script = self.repo / "java" / "mvn"
        script.write_text("#!/bin/sh\n")
        script.chmod(0o755)
        git("add", "-A")
        git("commit", "-q", "-m", "a")
        (self.repo / "java" / "relay" / "R.java").write_text("two\n")
        (self.repo / "java" / "relay" / "Gone.java").unlink()
        (self.repo / "java" / "benchmarks").mkdir()
        (self.repo / "java" / "benchmarks" / "New.java").write_text("new\n")
        (self.repo / "java" / "relay" / "target").mkdir()
        (self.repo / "java" / "relay" / "target" / "R.class").write_text("ignored\n")
        (self.repo / "docs" / "y.md").write_text("untracked doc\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_copy_holds_modified_and_untracked_files_not_ignored_deleted_or_docs(self):
        dest = pathlib.Path(self.tmp.name) / "tree"
        digest = run.export_worktree(self.repo, dest)
        files = sorted(str(p.relative_to(dest)) for p in dest.rglob("*") if p.is_file())
        self.assertEqual(files, ["api/relay.proto", "java/benchmarks/New.java", "java/mvn", "java/relay/R.java"])
        self.assertEqual((dest / "java" / "relay" / "R.java").read_text(), "two\n")
        self.assertTrue((dest / "java" / "mvn").stat().st_mode & 0o100)
        lines = "".join(f"{name} {hashlib.sha256((dest / name).read_bytes()).hexdigest()}\n" for name in files)
        self.assertEqual(digest, hashlib.sha256(lines.encode()).hexdigest())

    def test_copy_changes_with_the_working_tree(self):
        first = run.export_worktree(self.repo, pathlib.Path(self.tmp.name) / "t1")
        (self.repo / "java" / "relay" / "R.java").write_text("three\n")
        second = run.export_worktree(self.repo, pathlib.Path(self.tmp.name) / "t2")
        self.assertNotEqual(first, second)

    def plan(self, label, env=None, **changes):
        path = pathlib.Path(self.tmp.name) / "params.json"
        path.write_text(json.dumps(PARAMS))
        values = {"label": label, "params": str(path), "a": None, "b": None, "worktree": True}
        values.update(changes)
        if env is None:
            env = {}
        return run.Plan(argparse.Namespace(**values), env)

    def test_worktree_plan_runs_one_source_twice(self):
        plan = self.plan("p5-4-st-aa")
        self.assertEqual(plan.revs, {"A": run.WORKTREE, "B": run.WORKTREE})
        self.assertEqual(plan.record()["revs"], {"A": "worktree", "B": "worktree"})

    def test_worktree_with_a_commit_is_refused(self):
        with self.assertRaises(run.SetupError):
            self.plan("p5-4-st-aa", a="HEAD")

    def test_neither_commit_nor_worktree_is_refused(self):
        with self.assertRaises(run.SetupError):
            self.plan("p5-4-st-aa", worktree=False)

    def test_counted_labels_are_refused_with_worktree(self):
        manifest = pathlib.Path(self.tmp.name) / "manifest.jsonl"
        manifest.write_text("")
        env = {"FRJ_PERF_MANIFEST": str(manifest)}
        with self.assertRaisesRegex(run.SetupError, "counted label"):
            self.plan("p4-7-jmh", env=env)
        had = hasattr(run.labkit, "manifest_required")
        saved = getattr(run.labkit, "manifest_required", None)
        try:
            run.labkit.manifest_required = lambda label: label.startswith("p5-") and "-st-" not in label
            with self.assertRaisesRegex(run.SetupError, "counted label"):
                self.plan("p5-10-jmh-aa", env=env)
            self.assertEqual(self.plan("p5-4-st-aa", env=env).revs["A"], run.WORKTREE)
        finally:
            if had:
                run.labkit.manifest_required = saved
            else:
                del run.labkit.manifest_required


class FilesTest(unittest.TestCase):
    """Each committed fixture the benchmarks read exists, and the runner script is executable."""

    def test_fixtures_listed_in_the_readme_exist(self):
        fixtures = HERE.parent / "src" / "main" / "resources" / "fixtures"
        readme = (fixtures / "README.md").read_text()
        names = sorted(p.name for p in fixtures.iterdir() if p.name != "README.md")
        for name in names:
            self.assertIn(f"`{name}`", readme, f"{name} has no provenance line")
        for shape in ("small", "typical", "64k", "nested", "unicode", "numbers"):
            self.assertIn(f"payload-{shape}.json", names)

    def test_shapes_tsv_sizes_match_the_files(self):
        fixtures = HERE.parent / "src" / "main" / "resources" / "fixtures"
        lines = (fixtures / "shapes.tsv").read_text().splitlines()
        self.assertEqual(lines[0], "shape\tbytes\tkeys")
        for line in lines[1:]:
            shape, size, _ = line.split("\t")
            data = (fixtures / f"payload-{shape}.json").read_bytes()
            self.assertEqual(len(data), int(size), shape)
            self.assertFalse(data.endswith(b"\n"), shape)
        self.assertEqual(len((fixtures / "payload-64k.json").read_bytes()), 65536)

    def test_runner_is_executable(self):
        self.assertTrue(RUN.stat().st_mode & 0o100)


if __name__ == "__main__":
    unittest.main()


class SeparateBuildTest(unittest.TestCase):
    """--a X --b X builds two jars; --a X alone runs one jar twice."""

    def test_build_keys(self):
        revs = {"A": "c" * 40, "B": "c" * 40}
        self.assertEqual(run.build_keys(revs, True), {"A": "A-" + "c" * 40, "B": "B-" + "c" * 40})
        self.assertEqual(run.build_keys(revs, False), {"A": "c" * 40, "B": "c" * 40})

    def test_separate_keys_build_twice_and_shared_keys_once(self):
        calls = []
        saved = run.labkit.run_logged

        def fake_build(command, log_path, cwd, timeout=None, attempt=None):
            calls.append(pathlib.Path(cwd).name)
            for rel in ["java/benchmarks/target/benchmarks.jar"] + [f"java/{m}/target/{m}.jar"
                                                                    for m in run.APPLICATION_CLASSES]:
                (pathlib.Path(cwd) / rel).parent.mkdir(parents=True, exist_ok=True)
                (pathlib.Path(cwd) / rel).write_bytes(b"jar")
            return 0
        with tempfile.TemporaryDirectory() as tmp:
            work = pathlib.Path(tmp) / "work"
            saved_export = run.export_tree
            try:
                run.labkit.run_logged = fake_build
                run.export_tree = lambda root, sha, dest: dest.mkdir(parents=True)
                sha = "d" * 40
                for separate in (True, False):
                    calls.clear()
                    keys = run.build_keys({"A": sha, "B": sha}, separate)
                    for variant in ("A", "B"):
                        run.build_jar(pathlib.Path(tmp), sha, work / str(separate), pathlib.Path(tmp) / "log",
                                      key=keys[variant])
                    self.assertEqual(calls, ["A-" + sha, "B-" + sha] if separate else [sha])
            finally:
                run.labkit.run_logged = saved
                run.export_tree = saved_export

    def test_plan_records_separate_builds_only_with_an_explicit_b(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "params.json"
            path.write_text(json.dumps(PARAMS))
            head = run.resolve_rev(run.ROOT, "HEAD")
            for b, separate in ((None, False), ("HEAD", True)):
                plan = run.Plan(argparse.Namespace(label="p5-4-st-sep", params=str(path), a="HEAD", b=b,
                                                   worktree=False), {})
                self.assertEqual(plan.revs, {"A": head, "B": head})
                self.assertEqual(plan.record()["separate_builds"], separate)
                self.assertEqual(len(set(plan.keys.values())), 2 if separate else 1)


class PreregTest(unittest.TestCase):
    """--prereg records the preregistration's SHA-256 in the attempt's record; absent, nothing is recorded."""

    def plan(self, tmp, **extra):
        path = pathlib.Path(tmp) / "params.json"
        path.write_text(json.dumps(PARAMS))
        values = {"label": "p5-4-st-pr", "params": str(path), "a": "HEAD", "b": None, "worktree": False}
        values.update(extra)
        return run.Plan(argparse.Namespace(**values), {})

    def test_prereg_sha_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            prereg = pathlib.Path(tmp) / "prereg.json"
            prereg.write_text('{"x": 1}\n')
            record = self.plan(tmp, prereg=str(prereg)).record()
            self.assertEqual(record["prereg_sha256"], hashlib.sha256(prereg.read_bytes()).hexdigest())
            self.assertNotIn("prereg_sha256", self.plan(tmp).record())

    def test_missing_prereg_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(run.SetupError):
                self.plan(tmp, prereg=str(pathlib.Path(tmp) / "none.json"))
