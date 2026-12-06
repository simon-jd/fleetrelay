"""Variant image tags, the build command, and images.json id checks."""
import pathlib
import subprocess
import unittest

import scriptload

perfkit = scriptload.perfkit
images = scriptload.images
REPO = pathlib.Path(scriptload.REPO)
ID12 = "abcdef123456"


def drop_tag(command):
    kept = []
    skip = False
    for part in command:
        if skip:
            skip = False
            continue
        if part == "-t":
            skip = True
            continue
        kept.append(part)
    return kept


def git_repo(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "-c", "user.name=unit", "-c", "user.email=unit@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "start"], check=True)
    return path


class ImageBuildTest(unittest.TestCase):
    def test_tag_format_and_command_differ_only_by_the_tag(self):
        # Fails when the -t value is left as build_command's :candidate tag, or any other argument changes.
        builder = images.load_builder(REPO)
        for service in images.SERVICES:
            for side in ("go", "java"):
                command, tag = images.build_argv(service, side, REPO, ID12, builder)
                original, _image, _log = builder.build_command(
                    service, "candidate", side, REPO, None, REPO / "build" / "perf" / "images")
                self.assertEqual(drop_tag(command), drop_tag(original))
                self.assertNotEqual(command[command.index("-t") + 1], original[original.index("-t") + 1])
                self.assertEqual(tag, f"fleetrelay-perf-{service}:{side}-{ID12}")
                self.assertEqual(command[command.index("-t") + 1], tag)
                self.assertNotIn(":candidate", tag)
                self.assertNotIn(":candidate", " ".join(command))
                self.assertEqual(command[:2], ["docker", "build"])
                self.assertNotIn("tag", command)

    def test_source_id_follows_git_status(self):
        # Fails when source_id ignores a dirty worktree and keeps using the commit.
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = git_repo(pathlib.Path(tmp.name) / "repo")
        (root / "a.txt").write_text("a\n")
        subprocess.run(["git", "-C", str(root), "add", "a.txt"], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=unit", "-c", "user.email=unit@example.invalid",
                        "commit", "-q", "-m", "add"], check=True)
        clean = images.source_id(root)
        self.assertEqual(clean["kind"], "commit")
        self.assertEqual(clean["id12"], clean["git_sha"][:12])
        self.assertEqual(clean["value"], clean["git_sha"])
        (root / "a.txt").write_text("b\n")
        dirty = images.source_id(root)
        self.assertEqual(dirty["kind"], "fingerprint")
        self.assertEqual(dirty["id12"], dirty["fingerprint"][:12])
        self.assertEqual(dirty["value"], dirty["fingerprint"])
        self.assertNotEqual(dirty["id12"], dirty["git_sha"][:12])

    def test_changed_image_id_is_refused(self):
        # Fails when verify_images trusts the tag without comparing docker image inspect to images.json.
        tag = f"fleetrelay-perf-control-api:java-{ID12}"
        records = [{
            "service": "control-api",
            "side": "java",
            "tag": tag,
            "image_id": "sha256:aaa",
            "built_from": {"kind": "commit", "value": "a" * 40},
            "git_sha": "a" * 40,
            "fingerprint": "b" * 64,
            "command": ["docker", "build", "-t", tag],
        }]
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.verify_images(records, [tag], inspect_image=lambda _tag: "sha256:bbb")
        self.assertEqual(perfkit.verify_images(records, [tag], inspect_image=lambda _tag: "sha256:aaa"),
                         {tag: "sha256:aaa"})

    def test_dry_run_prints_commands_and_builds_nothing(self):
        # Fails when --dry-run builds or writes images.json.
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = pathlib.Path(tmp.name) / "images.json"
        identity = {"kind": "commit", "value": "c" * 40, "id12": ID12, "git_sha": "c" * 40, "fingerprint": "d" * 64}
        plans = images.build_images(REPO, side="go", services=["dispatcher"], out=out, dry_run=True, identity=identity)
        self.assertFalse(out.exists())
        self.assertEqual(len(plans), 1)
        self.assertIn(f"fleetrelay-perf-dispatcher:go-{ID12}", plans[0]["command"])
        self.assertNotIn(":candidate", " ".join(plans[0]["command"]))

    def test_build_log_is_recorded_and_a_failed_build_keeps_it(self):
        # Fails when a build log is missing, images.json omits its name, or a failed build deletes the log.
        import labkit
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        out = root / "out" / "images.json"
        lock = root / "lab.lock"
        identity = {
            "kind": "commit", "value": "c" * 40, "id12": ID12,
            "git_sha": "c" * 40, "fingerprint": "d" * 64,
        }

        def succeed(_command):
            return (0, "built\n", "warn\n")

        records = images.build_images(
            REPO, side="go", services=["dispatcher"], out=out, dry_run=False,
            lock=lock, identity=identity, run=succeed, inspect_image=lambda _tag: "sha256:abc",
        )
        log = out.parent / "build-dispatcher-go.log"
        self.assertTrue(log.is_file())
        self.assertIn("built", log.read_text())
        self.assertIn("warn", log.read_text())
        self.assertEqual(records[0]["log"], "build-dispatcher-go.log")
        self.assertTrue(out.is_file())

        failed_out = root / "failed" / "images.json"

        def fail(_command):
            return (1, "partial\n", "boom\n")

        with self.assertRaises(labkit.SetupError):
            images.build_images(
                REPO, side="go", services=["dispatcher"], out=failed_out, dry_run=False,
                lock=lock, identity=identity, run=fail, inspect_image=lambda _tag: "sha256:abc",
            )
        failed_log = failed_out.parent / "build-dispatcher-go.log"
        self.assertTrue(failed_log.is_file())
        self.assertIn("partial", failed_log.read_text())
        self.assertIn("boom", failed_log.read_text())
        self.assertFalse(failed_out.exists())

        pair_out = root / "pair" / "images.json"

        def pair(_command):
            return (0, "err-only\n")

        paired = images.build_images(
            REPO, side="go", services=["dispatcher"], out=pair_out, dry_run=False,
            lock=lock, identity=identity, run=pair, inspect_image=lambda _tag: "sha256:abc",
        )
        self.assertEqual(paired[0]["log"], "build-dispatcher-go.log")
        self.assertIn("err-only", (pair_out.parent / "build-dispatcher-go.log").read_text())


if __name__ == "__main__":
    unittest.main()
