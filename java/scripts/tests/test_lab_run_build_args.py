"""lab-run --build-arg: the allow-list, the variant build command, and the rebuild of the default images on every
exit path (P5-1 Scope 7). No Docker: builds, the lab and cleanup are replaced."""
import contextlib
import io
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import scriptload

lab_run = scriptload.script("lab-run")
ROOT = pathlib.Path(scriptload.REPO).resolve()


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class AllowListTest(TempCase):
    def test_allow_list_without_a_declaration_is_maven_args(self):
        # Fails when an argument other than MAVEN_ARGS is allowed while java/perf/images is absent or lists none.
        # A temporary tree, not this one: the image-variant package adds LAB_BUILD_ARGS to this tree's tool.
        self.assertEqual(lab_run.allowed_build_args(self.tmp), ["MAVEN_ARGS"])
        tool = self.tmp / "java" / "perf" / "images"
        tool.parent.mkdir(parents=True)
        tool.write_text('SERVICES = ("control-api",)\n')
        self.assertEqual(lab_run.allowed_build_args(self.tmp), ["MAVEN_ARGS"])
        found = lab_run.allowed_build_args(ROOT)
        self.assertIn("MAVEN_ARGS", found)
        self.assertNotIn("SERVICE", found)

    def test_images_tool_extends_the_list_without_being_run(self):
        # Fails when the names java/perf/images declares are not read, when the file is executed, or when SERVICE
        # (the lab's own argument) or a malformed declaration gets through.
        tool = self.tmp / "java" / "perf" / "images"
        tool.parent.mkdir(parents=True)
        tool.write_text('raise SystemExit("must not run")\nLAB_BUILD_ARGS = ("JVM_EXTRA_OPTS", "SERVICE")\n')
        self.assertEqual(lab_run.allowed_build_args(self.tmp), ["JVM_EXTRA_OPTS", "MAVEN_ARGS"])
        tool.write_text('LAB_BUILD_ARGS: tuple = ("RUNTIME_JAVA_VERSION",)\n')
        self.assertEqual(lab_run.allowed_build_args(self.tmp), ["MAVEN_ARGS", "RUNTIME_JAVA_VERSION"])
        for bad in ('LAB_BUILD_ARGS = ["jvm_opts"]\n', "LAB_BUILD_ARGS = names()\n", 'LAB_BUILD_ARGS = "MAVEN_ARGS"\n'):
            tool.write_text(bad)
            with self.assertRaises(SystemExit):
                lab_run.allowed_build_args(self.tmp)
        tool.unlink()
        self.assertEqual(lab_run.allowed_build_args(self.tmp), ["MAVEN_ARGS"])

    def test_parse_refuses_outside_repeated_and_multiline(self):
        # Fails when a key outside the list, a repeated key, a missing '=' or a line break is accepted.
        allowed = ["MAVEN_ARGS"]
        self.assertEqual(lab_run.parse_build_args(["MAVEN_ARGS=-Dfrj.unused=1"], allowed),
                         {"MAVEN_ARGS": "-Dfrj.unused=1"})
        self.assertEqual(lab_run.parse_build_args(["MAVEN_ARGS="], allowed), {"MAVEN_ARGS": ""})
        for items in (["JAVA_VERSION=21"], ["SERVICE=dispatcher"], ["MAVEN_ARGS"], ["MAVEN_ARGS=a", "MAVEN_ARGS=b"],
                      ["MAVEN_ARGS=a\nb"], ["maven_args=x"]):
            with self.assertRaises(ValueError, msg=items):
                lab_run.parse_build_args(items, allowed)

    def test_refused_argument_starts_no_attempt(self):
        # Fails when a refused --build-arg reaches the ledger, the lock or Docker instead of exiting 2 at once.
        cases = [["--build", "--build-arg", "JAVA_VERSION=21"],
                 ["--build-arg", "MAVEN_ARGS=-Dx=1"],
                 ["--build", "--build-arg", "MAVEN_ARGS=-Dx=1", "--image-set", "go"]]
        for extra in cases:
            argv = ["--label", "p5-1-st-refused", "--out", str(self.tmp / "o"), "--lock", str(self.tmp / "lock")]
            argv += extra if "--image-set" in extra else extra + ["--image-set", "java"]
            args = lab_run.parser().parse_args(argv)
            err = io.StringIO()
            with patch.object(lab_run.labkit, "resolve_ledger", side_effect=AssertionError("ledger touched")), \
                    contextlib.redirect_stderr(err):
                self.assertEqual(lab_run.run(args, root=self.tmp), 2, extra)
            self.assertIn("lab-run:", err.getvalue())
            self.assertFalse((self.tmp / "o").exists())
            self.assertFalse((self.tmp / "lock").exists())


class FakeBuilder:
    def build_command(self, service, variant, image_set, root, baseline, out):
        image = f"fleetrelay-java-{service}:{variant}"
        return (["docker", "build", "--progress=plain", "-f", str(root / "deploy/docker/java-service.Dockerfile"),
                 "--build-arg", "SERVICE=" + service, "-t", image, str(root)], image, out / f"build-{service}.log")


def export_log(image, digest):
    return (f"#9 naming to docker.io/library/{image} done\n"
            f"#9 writing image {digest} done\n")


class Attempt:
    def __init__(self, out):
        self.record = {}
        self.out = out
        self.variant_jobs = []

    @contextlib.contextmanager
    def stage(self, name, output=None):
        yield

    def relative_output(self, path):
        return pathlib.Path(path).name

    def save(self):
        pass


class VariantBuildTest(TempCase):
    def test_variant_command_is_the_lab_build_plus_the_arguments(self):
        # Fails when the variant command differs from the lab's own build in anything but the added --build-arg
        # options, or tags anything other than the lab's candidate image.
        builder = lab_run.lab_builder(ROOT)
        base, image, _ = builder.build_command("dispatcher", "candidate", "java", ROOT, None, self.tmp)
        command, variant_image, log = lab_run.variant_build_command(
            builder, ROOT, "dispatcher", {"MAVEN_ARGS": "-Dfrj.unused=1", "B": "2"}, self.tmp)
        self.assertEqual(variant_image, image)
        self.assertEqual(image, "fleetrelay-java-dispatcher:candidate")
        at = base.index("SERVICE=dispatcher") + 1
        self.assertEqual(command, base[:at] + ["--build-arg", "B=2", "--build-arg", "MAVEN_ARGS=-Dfrj.unused=1"]
                         + base[at:])
        self.assertEqual(log.parent, self.tmp)

    def test_build_variants_records_and_verifies(self):
        # Fails when a variant build is not recorded with its arguments and id, a Go job is built as a variant, a
        # failed build or an id mismatch passes, or a started job is not remembered for the rebuild.
        attempt = Attempt(self.tmp)

        def run(command, log, cwd, timeout=None, attempt=None):
            image = command[command.index("-t") + 1]
            log.write_text(export_log(image, "sha256:" + "a" * 64))
            return 0

        jobs = [("control-api", "go"), ("dispatcher", "java"), ("stream-gateway", "java")]
        lab_run.build_variants(attempt, ROOT, jobs, {"MAVEN_ARGS": "-Dx=1"}, self.tmp, builder=FakeBuilder(),
                               run=run, inspect=lambda image, log: "sha256:" + "a" * 64)
        builds = attempt.record["image_builds"]
        self.assertEqual([b["image"] for b in builds], ["fleetrelay-java-dispatcher:candidate",
                                                        "fleetrelay-java-stream-gateway:candidate"])
        self.assertTrue(all(b["build_args"] == {"MAVEN_ARGS": "-Dx=1"} and b["id"] for b in builds))
        self.assertIn("MAVEN_ARGS=-Dx=1", builds[0]["command"])
        self.assertEqual(attempt.variant_jobs, [("dispatcher", "java"), ("stream-gateway", "java")])
        attempt = Attempt(self.tmp)
        with self.assertRaisesRegex(lab_run.labkit.SetupError, "resolves to"):
            lab_run.build_variants(attempt, ROOT, jobs, {"MAVEN_ARGS": "-Dx=1"}, self.tmp, builder=FakeBuilder(),
                                   run=run, inspect=lambda image, log: "sha256:" + "b" * 64)
        attempt = Attempt(self.tmp)
        with self.assertRaisesRegex(lab_run.labkit.SetupError, "exited 1"):
            lab_run.build_variants(attempt, ROOT, jobs, {"MAVEN_ARGS": "-Dx=1"}, self.tmp, builder=FakeBuilder(),
                                   run=lambda *a, **k: 1, inspect=lambda image, log: None)
        self.assertEqual(attempt.variant_jobs, [("dispatcher", "java")])

    def test_restore_defaults(self):
        # Fails when the default images are not rebuilt for every variant job, or a failed or unverified rebuild
        # is not reported as a problem.
        calls = []

        def build(attempt, root, jobs, out, key="image_builds", subdir="image-build"):
            calls.append((jobs, key, subdir))
            attempt.record.setdefault(key, []).extend(
                {"image": lab_run.image_name(s, i), "id": "sha256:" + "c" * 64} for i, s in jobs)

        attempt = Attempt(self.tmp)
        self.assertEqual(lab_run.restore_defaults(attempt, ROOT, self.tmp, build=build), [])
        self.assertEqual(calls, [])
        attempt.variant_jobs = [("stream-gateway", "java"), ("dispatcher", "java"), ("dispatcher", "java")]
        self.assertEqual(lab_run.restore_defaults(attempt, ROOT, self.tmp, build=build), [])
        self.assertEqual(calls[-1], ([("dispatcher", "java"), ("stream-gateway", "java")], "default_rebuilds",
                                     "default-rebuild"))

        def failing(attempt, root, jobs, out, key="image_builds", subdir="image-build"):
            raise lab_run.labkit.SetupError("build exited 1")

        self.assertIn("not restored", lab_run.restore_defaults(attempt, ROOT, self.tmp, build=failing)[0])
        attempt = Attempt(self.tmp)
        attempt.variant_jobs = [("dispatcher", "java")]
        self.assertIn("not restored", lab_run.restore_defaults(attempt, ROOT, self.tmp,
                                                               build=lambda *a, **k: None)[0])


SCENARIOS = [{"scenario": name, "status": "passed"} for name in lab_run.SCENARIOS]


class Watch:
    def __init__(self, project, ids):
        self.seen_at, self.tags = "t", {}

    def start(self):
        return self

    def stop(self):
        pass


class RunTest(TempCase):
    def run_lab(self, lab_exit, rebuild_ok=True, variant_fails=False):
        out = self.tmp / f"out-{lab_exit}-{rebuild_ok}-{variant_fails}"
        rebuilds = []

        def build_images(attempt, root, jobs, out_dir, key="image_builds", subdir="image-build"):
            rebuilds.append((key, jobs))
            if key == "default_rebuilds" and not rebuild_ok:
                raise lab_run.labkit.SetupError("default build exited 1")
            attempt.record.setdefault(key, []).extend(
                {"image": lab_run.image_name(s, i), "id": "sha256:" + "d" * 64} for i, s in jobs)

        def build_variants(attempt, root, jobs, build_args, out_dir, **kwargs):
            for job in jobs:
                if job[1] == "java":
                    attempt.variant_jobs.append(job)
                    if variant_fails:
                        raise lab_run.labkit.SetupError("variant build exited 1")
                    attempt.record.setdefault("image_builds", []).append(
                        {"image": lab_run.image_name("java", job[0]), "id": "sha256:" + "e" * 64,
                         "build_args": dict(build_args)})

        args = lab_run.parser().parse_args([
            "--label", "unit-p51-variant", "--image-set", "java", "--service", "device-sim=go", "--build",
            "--build-arg", "MAVEN_ARGS=-Dfrj.unused=1", "--out", str(out), "--ledger", str(self.tmp / "l.jsonl"),
            "--lock", str(self.tmp / "lab.lock"), "--lock-timeout", "5"])
        k = lab_run.labkit
        with patch.object(k, "refuse_existing_project", lambda project: None), \
                patch.object(k, "save_host_state", lambda *a, **kw: 0), \
                patch.object(k, "tool_versions", lambda: {}), \
                patch.object(k, "fingerprint", lambda root: "f" * 64), \
                patch.object(k, "git_head", lambda root: "0" * 40), \
                patch.object(k, "git_status", lambda root: ""), \
                patch.object(k, "TopologyWatch", Watch), \
                patch.object(k, "run_logged", lambda *a, **kw: lab_exit), \
                patch.object(lab_run, "build_images", build_images), \
                patch.object(lab_run, "build_variants", build_variants), \
                patch.object(lab_run, "resolve_ids", lambda attempt, names: {n: "sha256:x" for n in names}), \
                patch.object(lab_run, "observe_provenance", lambda *a, **kw: []), \
                patch.object(lab_run, "read_reliability", lambda path: SCENARIOS), \
                patch.object(lab_run, "evaluate", lambda lab_exit, *a: [] if lab_exit == 0 else ["lab failed"]), \
                patch.object(lab_run, "make_cleanup", lambda *a, **kw: (lambda attempt: [])), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = lab_run.run(args, root=self.tmp)
        record = json.loads((out / "run.json").read_text())
        return code, record, rebuilds

    def test_defaults_are_rebuilt_on_pass_fail_and_build_failure(self):
        # Fails when an exit path (lab passed, lab failed, variant build failed) leaves the variant images in place.
        java_jobs = [("control-api", "java"), ("dispatcher", "java"), ("stream-gateway", "java")]
        for lab_exit, variant_fails, expected in ((0, False, 0), (1, False, 1), (0, True, 2)):
            code, record, rebuilds = self.run_lab(lab_exit, variant_fails=variant_fails)
            self.assertEqual(code, expected, record.get("failure"))
            self.assertEqual(record["build_args"], {"MAVEN_ARGS": "-Dfrj.unused=1"})
            restored = [jobs for key, jobs in rebuilds if key == "default_rebuilds"]
            self.assertEqual(len(restored), 1, (lab_exit, variant_fails))
            self.assertEqual(restored[0], java_jobs[:1] if variant_fails else java_jobs)
            self.assertEqual(len(record["default_rebuilds"]), len(restored[0]))
            go_builds = [jobs for key, jobs in rebuilds if key == "image_builds"]
            self.assertEqual(go_builds, [[("device-sim", "go")]])

    def test_a_failed_rebuild_makes_the_attempt_exit_2(self):
        # Fails when an attempt whose default images could not be rebuilt reports a pass.
        code, record, _ = self.run_lab(0, rebuild_ok=False)
        self.assertEqual(code, 2)
        self.assertIn("not restored", " ".join(record.get("residual", [])))


if __name__ == "__main__":
    unittest.main()
