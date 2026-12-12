"""Image variants: the build-argument interface with lab-run, validation, tags and commands, the base pair, records
and probes, and the Dockerfile text. No Docker: builds and probes are replaced."""
import ast
import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import pathlib
import re
import shutil
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch

import scriptload

images = scriptload.images
REPO = pathlib.Path(scriptload.REPO)
DOCKERFILE = REPO / "deploy" / "docker" / "java-service.Dockerfile"
ID12 = "abcdef123456"
IDENTITY = {"kind": "fingerprint", "value": "f" * 64, "id12": "f" * 12, "git_sha": "c" * 40, "fingerprint": "f" * 64}
RELEASE = "MAVEN_ARGS=-Dmaven.compiler.release=21 -Djava.version=21"
# The default image's JAVA_TOOL_OPTIONS: the caps of ADR-022 and the switches that P6-9 turns on.
TODAY_JTO = ('ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k '
             '-XX:MaxDirectMemorySize=32m -XX:ReservedCodeCacheSize=48m -XX:MaxMetaspaceSize=128m '
             '-XX:+ExitOnOutOfMemoryError -XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp -Xmx80m '
             '-Dfleetrelay.store.notify-on-create=true -Dfleetrelay.dispatcher.listen-notify=true '
             '-Dfleetrelay.control-api.terminal-cache=true"')
JAVA25 = ['openjdk version "25.0.1" 2025-10-21 LTS', 'OpenJDK Runtime Environment Temurin-25.0.1+8 (build 25.0.1+8-LTS)',
          'OpenJDK 64-Bit Server VM Temurin-25.0.1+8 (build 25.0.1+8-LTS, mixed mode, sharing)']
JAVA21 = ['openjdk version "21.0.9" 2025-10-21 LTS', 'OpenJDK Runtime Environment Temurin-21.0.9+10 (build 21.0.9+10-LTS)',
          'OpenJDK 64-Bit Server VM Temurin-21.0.9+10 (build 21.0.9+10-LTS, mixed mode, sharing)']


def load_lab_run():
    path = REPO / "java" / "scripts" / "lab-run"
    loader = importlib.machinery.SourceFileLoader("lab_run_for_images", str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def class_bytes(major):
    return b"\xca\xfe\xba\xbe" + (0).to_bytes(2, "big") + major.to_bytes(2, "big") + b"\x00" * 8


def jar(entries):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as handle:
        for name, data in entries.items():
            handle.writestr(name, data)
    return buffer.getvalue()


def tar_of(files):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as handle:
        for name, data in files.items():
            info = tarfile.TarInfo("./" + name)
            info.size = len(data)
            handle.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def app_tar(major=69):
    app = jar({
        "META-INF/MANIFEST.MF": b"Manifest-Version: 1.0\n",
        "dev/fleetrelay/gateway/GatewayApplication.class": class_bytes(major),
        "dev/fleetrelay/gateway/GatewayApplication$Inner.class": class_bytes(major),
        "module-info.class": class_bytes(major),
        "dev/fleetrelay/gateway/package-info.class": class_bytes(major),
    })
    lib = jar({
        "org/example/Lib.class": class_bytes(61),
        "META-INF/versions/22/org/example/Multi.class": class_bytes(66),
        "META-INF/versions/11/org/example/Multi.class": class_bytes(55),
    })
    return tar_of({"app.jar": app, "lib/example-1.0.jar": lib, "BOOT-INF/ignored.txt": b"x"})


EXPECTED_INDEX = ["dev.fleetrelay.gateway.GatewayApplication", "dev.fleetrelay.gateway.GatewayApplication$Inner",
                  "org.example.Lib", "org.example.Multi"]


def probe_text(kind="none", java=JAVA25, uid="100", cache_lines=None, archive_lines=None, train=None):
    lines = ["=== uid", uid, "=== java-version", *java, "=== app-files",
             "1" * 64 + "  ./app.jar", "2" * 64 + "  ./lib/example-1.0.jar", "3" * 64 + "  ./native/libx.so",
             "=== cache"]
    if kind == "none":
        lines.append("no /app/cache")
    else:
        archive = images.CACHE_FILE[kind]
        names = sorted([archive, "train.txt", "train-flags.txt", "train-jvm-7.log"])
        if cache_lines is None:
            cache_lines = ["755 0:0 directory /app/cache"] + [f"444 0:0 regular file /app/cache/{n}" for n in names]
            cache_lines += [f"read ok /app/cache/{n}" for n in names]
        lines += cache_lines
        lines += ["=== archive"] + (archive_lines if archive_lines is not None
                                    else [f"4096 /app/cache/{archive} " + "a" * 64])
        lines += ["=== train-flags", "b" * 64, "=== train"]
        lines += (train if train is not None else
                  ["service=stream-gateway", f"cache={kind}", "exit=0", "expected=0", "argv=java -jar /app/app.jar"])
    lines.append("=== end")
    return "\n".join(lines) + "\n"


class FakeDocker:
    """Records every docker call; builds succeed; probes answer from fixtures."""

    def __init__(self, kind="none", java=JAVA25, probe=None, ids=None, build_code=0, second_ids=None):
        self.calls = []
        self.kind = kind
        self.java = java
        self.probe = probe
        self.ids = ids or {}
        self.build_code = build_code
        self.second_ids = second_ids or {}
        self._id_calls = {}

    def build(self, command):
        self.calls.append(("build", list(command)))
        return self.build_code, "#9 [build 6/7] RUN --mount=type=cache,id=x java/mvnw -f java/pom.xml\n#9 DONE\n", ""

    def image_id(self, tag):
        self.calls.append(("inspect", tag))
        n = self._id_calls.get(tag, 0)
        self._id_calls[tag] = n + 1
        if n >= 1 and tag in self.second_ids:
            return self.second_ids[tag]
        return self.ids.get(tag, "sha256:" + hashlib.sha256(tag.encode()).hexdigest())

    def image_size(self, tag):
        self.calls.append(("size", tag))
        return 123456

    def run_probe(self, argv):
        self.calls.append(("run", list(argv)))
        script = argv[-1]
        if script == images.TAR_SCRIPT:
            return 0, app_tar(), ""
        tag = argv[argv.index("/bin/sh") + 1]
        named = re.search(r":java-(cds|aot|v1|plain)-", tag)
        kind = self.kind if named or ":java-" not in tag else images.default_cache(REPO)
        text = self.probe if self.probe is not None else probe_text(kind if kind else "none", self.java)
        return 0, text.encode(), ""

    def remove(self, cid):
        self.calls.append(("rm", cid))
        return 0, "", ""


def run_main(argv):
    err = io.StringIO()
    with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
        try:
            code = images.main(argv)
        except SystemExit as exc:  # argparse refuses a malformed command line with exit 2
            code = exc.code
    return code, err.getvalue()


class TempCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class InterfaceTest(unittest.TestCase):
    def test_lab_build_args_is_a_literal_of_the_three_names(self):
        # Fails when LAB_BUILD_ARGS is computed, not module-level, lists another name, or lists SERVICE or MAVEN_ARGS.
        tree = ast.parse((REPO / "java" / "perf" / "images").read_text())
        found = []
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "LAB_BUILD_ARGS"
                                                    for t in node.targets):
                found.append(ast.literal_eval(node.value))
        self.assertEqual(len(found), 1)
        value = found[0]
        self.assertIsInstance(value, tuple)
        self.assertEqual(sorted(value), ["JVM_CACHE", "JVM_EXTRA_OPTS", "RUNTIME_JAVA_VERSION"])
        self.assertTrue(all(re.fullmatch(r"[A-Z][A-Z0-9_]*", v) for v in value))
        self.assertNotIn("SERVICE", value)
        self.assertNotIn("MAVEN_ARGS", value)
        self.assertEqual(images.LAB_BUILD_ARGS, value)

    def test_lab_run_reads_the_same_allow_list(self):
        # Fails when lab-run's reading of this tree's images tool gives anything but the three names and MAVEN_ARGS.
        lab_run = load_lab_run()
        self.assertEqual(lab_run.allowed_build_args(REPO),
                         ["JVM_CACHE", "JVM_EXTRA_OPTS", "MAVEN_ARGS", "RUNTIME_JAVA_VERSION"])


class ValidationTest(TempCase):
    BASE = ["--variant", "v1", "--service", "stream-gateway", "--label", "p5-2-st-unit"]

    def refused(self, argv):
        fake = FakeDocker()
        with patch.object(images, "Docker", lambda: fake), \
                patch.object(images.labkit, "capture", side_effect=AssertionError("no command may run")), \
                patch.object(images, "source_id", side_effect=AssertionError("no git call before validation")):
            code, err = run_main(argv + ["--lock", str(self.tmp / "lab.lock"), "--out", str(self.tmp / "o.json")])
        self.assertEqual(code, 2, argv)
        self.assertEqual(fake.calls, [], argv)
        self.assertFalse((self.tmp / "o.json").exists())
        self.assertFalse((self.tmp / "lab.lock").exists(), "the lock was taken before validation")
        return err

    def test_each_refused_case_exits_2_with_no_command(self):
        # Fails when a refused argument, name or service gets as far as a docker command, git or the lock.
        gw = ["--service", "stream-gateway", "--label", "p5-2-st-unit"]
        cases = [
            self.BASE + ["--build-arg", "UNKNOWN=1"],
            self.BASE + ["--build-arg", "SERVICE=control-api"],
            self.BASE + ["--build-arg", "MAVEN_CACHE_ID=x"],
            self.BASE + ["--build-arg", "JAVA_VERSION=21"],
            self.BASE + ["--build-arg", "JVM_CACHE=cds", "--build-arg", "JVM_CACHE=aot"],
            self.BASE + ["--build-arg", "MAVEN_ARGS=-Pspike"],
            self.BASE + ["--build-arg", "RUNTIME_JAVA_VERSION=21"],
            self.BASE + ["--build-arg", "RUNTIME_JAVA_VERSION=17", "--build-arg", RELEASE],
            ["--variant", "v1", "--service", "control-api", "--label", "p5-2-st-unit",
             "--build-arg", "RUNTIME_JAVA_VERSION=21", "--build-arg", RELEASE],
            ["--variant", "v1", "--service", "control-api", "--label", "p5-2-st-unit", "--build-arg", RELEASE],
            self.BASE + ["--build-arg", "RUNTIME_JAVA_VERSION=21", "--build-arg", RELEASE,
                         "--build-arg", "JVM_CACHE=aot"],
            self.BASE + ["--build-arg", "RUNTIME_JAVA_VERSION=21", "--build-arg", RELEASE,
                         "--build-arg", "JVM_CACHE=cds"],
            self.BASE + ["--build-arg", "JVM_CACHE=jit"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-XX:SharedArchiveFile=/x.jsa"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-Xshare:off"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-XX:AOTCache=/x.aot"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-XX:+AOTClassLinking"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-XX:ArchiveClassesAtExit=/x"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-Xlog:gc*:file=/tmp/gc.log"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-XX:StartFlightRecording=filename=/tmp/x.jfr"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-XX:NativeMemoryTracking=summary"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-Djava.io.tmpdir=/var/tmp"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=--add-opens=java.base/java.lang=ALL-UNNAMED"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS="],
            self.BASE + ["--build-arg", 'JVM_EXTRA_OPTS=-Dx="1"'],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-Dx='1'"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-Dx=$HOME"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-Dx=a\\b"],
            self.BASE + ["--build-arg", "JVM_EXTRA_OPTS=-Dx=1\n-Dy=2"],
            self.BASE + ["--build-arg", "JVM_CACHE"],
            self.BASE,
            ["--variant", "Bad_Name", *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "-x", *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "a" * 25, *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "my-candidate", *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "p52base", *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "p52base-x", *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "v1", "--service", "stream-gateway", "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "v1", "--service", "stream-gateway", "--label", "Bad Label", "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "v1", "--service", "gateway-a", "--label", "p5-2-st-unit", "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "v1", "--label", "p5-2-st-unit", "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "v1", "--side", "go", *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--variant", "v1", "--side", "both", *gw, "--build-arg", "JVM_CACHE=cds"],
            ["--build-arg", "JVM_CACHE=cds", "--service", "stream-gateway"],
            ["--label", "p5-2-st-unit"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                self.refused(argv)

    def test_accepted_values_are_normalised(self):
        # Fails when a valid set is refused, or JVM_EXTRA_OPTS keeps its original spacing.
        args = images.check_build_args(["JVM_EXTRA_OPTS=  -Xss384k   -Dfrj.unit=1 "], ["stream-gateway"], REPO)
        self.assertEqual(args, {"JVM_EXTRA_OPTS": "-Xss384k -Dfrj.unit=1"})
        args = images.check_build_args(["RUNTIME_JAVA_VERSION=21", RELEASE], ["stream-gateway"], REPO)
        self.assertEqual(args["RUNTIME_JAVA_VERSION"], "21")
        args = images.check_build_args(["RUNTIME_JAVA_VERSION=25", RELEASE, "JVM_CACHE=none"], ["stream-gateway"],
                                       REPO)
        self.assertEqual(args["JVM_CACHE"], "none")
        for cache in ("cds", "aot"):
            self.assertEqual(images.check_build_args([f"JVM_CACHE={cache}"], list(images.SERVICES), REPO),
                             {"JVM_CACHE": cache})

    def test_default_tool_options_come_from_the_dockerfile(self):
        # Fails when the -D check reads anything but the default image's JAVA_TOOL_OPTIONS.
        self.assertEqual("ENV JAVA_TOOL_OPTIONS=\"" + images.default_tool_options(REPO) + "\"", TODAY_JTO)


class TagCommandTest(TempCase):
    def test_variant_tags_and_commands(self):
        # Fails when a variant tag has another form, the command gains a second -t or a retag, or the build
        # arguments are not right after SERVICE=<service> in key order.
        builder = images.load_builder(REPO)
        args = {"JVM_EXTRA_OPTS": "-Xss384k", "JVM_CACHE": "cds"}
        for service in images.SERVICES:
            command, tag = images.build_argv(service, "java", REPO, ID12, builder, variant="cds", build_args=args)
            plain, _ = images.build_argv(service, "java", REPO, ID12, builder)
            self.assertEqual(tag, f"fleetrelay-perf-{service}:java-cds-{ID12}")
            self.assertEqual(command.count("-t"), 1)
            self.assertEqual(command[command.index("-t") + 1], tag)
            self.assertEqual(command[:2], ["docker", "build"])
            self.assertNotIn(":candidate", " ".join(command))
            at = command.index(f"SERVICE={service}")
            self.assertEqual(command[at + 1:at + 5],
                             ["--build-arg", "JVM_CACHE=cds", "--build-arg", "JVM_EXTRA_OPTS=-Xss384k"])
            without = command[:at + 1] + command[at + 5:]
            self.assertEqual([p for p in without if p != tag], [p for p in plain if not p.startswith("fleetrelay")])
        with self.assertRaises(images.labkit.SetupError):
            images.perf_tag("stream-gateway", "go", ID12, variant="cds")
        with self.assertRaises(images.labkit.SetupError):
            images.perf_tag("stream-gateway", "java", ID12, variant="candidate")

    def test_full_variant_run_never_retags(self):
        # Fails when a variant run issues anything but docker build, inspect and the two probe runs, or tags
        # :candidate.
        fake = FakeDocker(kind="cds")
        out = self.tmp / "v" / "images.json"
        records = images.build_variant(REPO, name="cds", services=["stream-gateway", "dispatcher"],
                                       build_args=["JVM_CACHE=cds"], label="p5-2-st-unit", out=out,
                                       lock=self.tmp / "lab.lock", docker=fake, identity=IDENTITY)
        self.assertEqual([r["tag"] for r in records],
                         ["fleetrelay-perf-stream-gateway:java-cds-ffffffffffff",
                          "fleetrelay-perf-dispatcher:java-cds-ffffffffffff"])
        for kind, value in fake.calls:
            if kind in ("build", "run"):
                self.assertEqual(value[:2], ["docker", "build"] if kind == "build" else ["docker", "run"])
                self.assertNotIn("tag", value[1:2])
                self.assertNotIn(":candidate", " ".join(value))
        runs = [v for k, v in fake.calls if k == "run"]
        self.assertEqual(len(runs), 4)
        for n, argv in enumerate(runs, 1):
            self.assertEqual(argv[argv.index("--name") + 1], f"frj-p5-2-st-unit-imgmeta-{n}")
            self.assertIn("--network", argv)
            self.assertEqual(argv[argv.index("--network") + 1], "none")
            self.assertIn("JAVA_TOOL_OPTIONS=", argv)
            self.assertNotIn("--user", argv)
        saved = json.loads(out.read_text())
        self.assertEqual(saved, records)
        rec = records[0]
        self.assertEqual(rec["variant"], "cds")
        self.assertEqual(rec["build_args"], {"JVM_CACHE": "cds"})
        self.assertEqual(rec["runtime"]["feature"], 25)
        self.assertEqual(rec["runtime"]["base_image"], "eclipse-temurin:25-jre")
        self.assertEqual(rec["archive"], {"kind": "cds", "path": "/app/cache/app.jsa", "sha256": "a" * 64,
                                          "bytes": 4096})
        self.assertEqual(rec["cache_listing"]["uid"], "100")
        self.assertEqual(rec["training"]["train_flags_sha256"], "b" * 64)
        self.assertEqual(rec["size_bytes"], 123456)
        self.assertFalse(rec["build_stage_cached"])
        self.assertEqual(rec["log"], "build-stream-gateway-java-cds.log")
        self.assertEqual(rec["command"][rec["command"].index("-f") + 1], "deploy/docker/java-service.Dockerfile")
        self.assertEqual(rec["command"][-1], ".")
        self.assertTrue((out.parent / rec["log"]).is_file())


class BasePairTest(TempCase):
    def clean_tree(self):
        root = self.tmp / "base"
        (root / "scripts").mkdir(parents=True)
        shutil.copy(REPO / "scripts" / "build-docker-lab.py", root / "scripts" / "build-docker-lab.py")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(["git", "-C", str(root), "-c", "user.name=unit", "-c", "user.email=unit@example.invalid",
                        "commit", "-q", "-m", "base"], check=True)
        return root.resolve()

    def test_base_pair_tags_commands_and_records(self):
        # Fails when the base pair's tag is not java-p52base-<commit12>, its command differs from the tree's default
        # build_argv in anything but the tag and the <base> placeholder, or a record lacks "pair".
        root = self.clean_tree()
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
        fake = FakeDocker()
        out = self.tmp / "pair" / "base.json"
        records = images.build_base_pair(root, out=out, lock=self.tmp / "lab.lock", docker=fake)
        builder = images.load_builder(root)
        self.assertEqual([r["service"] for r in records], list(images.SERVICES))
        for rec in records:
            self.assertEqual(rec["tag"], f"fleetrelay-perf-{rec['service']}:java-p52base-{head[:12]}")
            default, _ = images.build_argv(rec["service"], "java", root, head[:12], builder)
            expected = images.placeholder_command(
                [rec["tag"] if part == default[default.index("-t") + 1] else part for part in default], root)
            self.assertEqual(rec["command"], expected)
            self.assertEqual(rec["command"][rec["command"].index("-f") + 1],
                             "<base>/deploy/docker/java-service.Dockerfile")
            self.assertEqual(rec["command"][-1], "<base>")
            self.assertFalse(any(p.startswith("/") or p.startswith("~") for p in rec["command"]))
            self.assertEqual(rec["pair"], "p52base")
            self.assertEqual(rec["built_from"], {"kind": "commit", "value": head})
            self.assertEqual(rec["git_sha"], head)
        built = [v for k, v in fake.calls if k == "build"]
        self.assertEqual(len(built), 4)
        self.assertTrue(all(str(root) in " ".join(cmd) for cmd in built), "the real command uses the tree's path")
        self.assertFalse(any(k == "run" for k, _ in fake.calls))

    def test_base_pair_refusals(self):
        # Fails when a dirty tree or a variant-only argument reaches a build, or a variant takes the reserved name.
        root = self.clean_tree()
        (root / "scripts" / "extra.txt").write_text("dirty\n")
        fake = FakeDocker()
        with patch.object(images, "Docker", lambda: fake):
            code, err = run_main(["--base-pair", "--root", str(root), "--side", "java", "--out",
                                  str(self.tmp / "b.json"), "--lock", str(self.tmp / "lab.lock")])
        self.assertEqual(code, 2)
        self.assertIn("clean", err)
        self.assertEqual(fake.calls, [])
        (root / "scripts" / "extra.txt").unlink()
        common = ["--base-pair", "--root", str(root), "--out", str(self.tmp / "b.json"),
                  "--lock", str(self.tmp / "lab.lock")]
        for extra in (["--side", "java", "--variant", "x"], ["--side", "java", "--build-arg", "JVM_CACHE=cds"],
                      ["--side", "java", "--base", str(self.tmp / "x.json")], ["--side", "both"], []):
            with self.subTest(extra=extra), patch.object(images, "Docker", lambda: fake), \
                    patch.object(images.labkit, "capture", side_effect=AssertionError("no command may run")):
                code, _ = run_main(common + extra)
                self.assertEqual(code, 2)
                self.assertEqual(fake.calls, [])
        self.assertFalse((self.tmp / "b.json").exists())


class RecordTest(TempCase):
    def base_set(self):
        records = []
        for service in images.SERVICES:
            for side in ("go", "java"):
                tag = f"fleetrelay-perf-{service}:{side}-ffffffffffff"
                records.append({"service": service, "side": side, "tag": tag,
                                "image_id": "sha256:" + hashlib.sha256(tag.encode()).hexdigest(),
                                "built_from": {"kind": "fingerprint", "value": "f" * 64}, "git_sha": "c" * 40,
                                "fingerprint": "f" * 64, "command": ["docker", "build", "-t", tag], "log": "x.log"})
        path = self.tmp / "base" / "images.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(records))
        return path, records

    def test_base_records_copied_unchanged(self):
        # Fails when a copied base record changes a field, loses one, or a (service, side) appears twice, or when a
        # copied Java record lacks the probe's app_sha256, app_jar_sha256 or class index (AM4).
        path, base = self.base_set()
        fake = FakeDocker(kind="aot")
        out = self.tmp / "aot" / "images.json"
        result = images.build_variant(REPO, name="aot", services=["stream-gateway"], build_args=["JVM_CACHE=aot"],
                                      label="p5-2-st-unit", base=path, out=out, lock=self.tmp / "lab.lock",
                                      docker=fake, identity=IDENTITY)
        keys = [(r["service"], r["side"]) for r in result]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(sorted(keys), sorted((r["service"], r["side"]) for r in base))
        by_key = {(r["service"], r["side"]): r for r in result}
        for rec in base:
            key = (rec["service"], rec["side"])
            if key == ("stream-gateway", "java"):
                self.assertEqual(by_key[key]["variant"], "aot")
                continue
            got = dict(by_key[key])
            added = {"from_base"} | ({"app_sha256", "app_jar_sha256", "app_class_index"}
                                     if rec["side"] == "java" else set())
            self.assertEqual(set(got) - set(rec), added)
            for field in added:
                got.pop(field)
            self.assertEqual(got, rec)
        java = by_key[("control-api", "java")]
        self.assertEqual(java["app_jar_sha256"], "1" * 64)
        self.assertEqual(java["app_sha256"], by_key[("stream-gateway", "java")]["app_sha256"])
        self.assertEqual(java["app_class_index"]["count"], len(EXPECTED_INDEX))
        index = out.parent / java["app_class_index"]["path"]
        import gzip
        self.assertEqual(gzip.decompress(index.read_bytes()).decode().splitlines(), EXPECTED_INDEX)
        self.assertEqual(java["app_class_index"]["sha256"], hashlib.sha256(index.read_bytes()).hexdigest())

    def test_identity_and_id_mismatch_are_refused(self):
        # Fails when a base file from another tree state, or one whose image id changed, is accepted.
        path, base = self.base_set()
        other = dict(IDENTITY, fingerprint="e" * 64)
        for identity, ids in ((other, {}), (IDENTITY, {base[0]["tag"]: "sha256:changed"})):
            fake = FakeDocker(kind="cds", ids=ids)
            out = self.tmp / "m" / "images.json"
            with self.subTest(identity=identity["fingerprint"][:4]):
                with self.assertRaises(images.labkit.SetupError):
                    images.build_variant(REPO, name="cds", services=["stream-gateway"],
                                         build_args=["JVM_CACHE=cds"], label="p5-2-st-unit", base=path, out=out,
                                         lock=self.tmp / "lab.lock", docker=fake, identity=identity)
                self.assertFalse(out.exists())
                self.assertFalse(any(k == "build" for k, _ in fake.calls))

    def test_image_id_changing_during_the_probe_is_refused(self):
        # Fails when the variant tag's id on the second inspect differs from the first and the run is still accepted.
        tag = "fleetrelay-perf-stream-gateway:java-cds-ffffffffffff"
        fake = FakeDocker(kind="cds", second_ids={tag: "sha256:" + "d" * 64})
        out = self.tmp / "flip" / "images.json"
        with self.assertRaises(images.labkit.SetupError) as caught:
            images.build_variant(REPO, name="cds", services=["stream-gateway"], build_args=["JVM_CACHE=cds"],
                                 label="p5-2-st-unit", out=out, lock=self.tmp / "lab.lock", docker=fake,
                                 identity=IDENTITY)
        self.assertIn("changed", str(caught.exception))
        self.assertFalse(out.exists())
        self.assertEqual(fake._id_calls[tag], 2)

    def test_probe_parsing(self):
        # Fails when the runtime feature, digests, archive or training record are misread.
        for java, feature in ((JAVA25, 25), (JAVA21, 21)):
            fields = images.parse_probe(probe_text("none", java), "none")
            self.assertEqual(fields["runtime"]["feature"], feature)
            self.assertIsNone(fields["archive"])
        fields = images.parse_probe(probe_text("aot"), "aot")
        self.assertEqual(fields["archive"]["path"], "/app/cache/app.aot")
        self.assertEqual(fields["app_jar_sha256"], "1" * 64)
        lines = "".join(sorted(["1" * 64 + "  /app/app.jar\n", "2" * 64 + "  /app/lib/example-1.0.jar\n",
                                "3" * 64 + "  /app/native/libx.so\n"], key=lambda l: l.split("  ")[1]))
        self.assertEqual(fields["app_sha256"], hashlib.sha256(lines.encode()).hexdigest())
        self.assertIn("cache=aot", fields["training"]["train_txt"])
        with self.assertRaises(images.labkit.SetupError):
            images.parse_probe(probe_text("cds", train=["cache=cds", "exit=1", "expected=0"]), "cds")
        with self.assertRaises(images.labkit.SetupError):
            images.parse_probe(probe_text("cds", archive_lines=["4096 /app/cache/app.aot " + "a" * 64]), "cds")
        with self.assertRaises(images.labkit.SetupError):
            images.parse_probe(probe_text("cds"), "none")
        with self.assertRaises(images.labkit.SetupError):
            images.parse_probe(probe_text("none"), "cds")

    def test_cache_listing_refusals_write_no_record(self):
        # Fails when a cache layout other than a root-owned 0755 directory of root-owned readable 0444 files, or a
        # uid other than 100, is accepted, or a record is written for it.
        names = ["app.jsa", "train-flags.txt", "train-jvm-7.log", "train.txt"]
        good_files = [f"444 0:0 regular file /app/cache/{n}" for n in names]
        reads = [f"read ok /app/cache/{n}" for n in names]
        cases = {
            "directory 444": ["444 0:0 directory /app/cache"] + good_files + reads,
            "owner 100:101": ["755 0:0 directory /app/cache", "444 100:101 regular file /app/cache/app.jsa"]
                             + good_files[1:] + reads,
            "read fails": ["755 0:0 directory /app/cache"] + good_files + reads[:-1]
                          + ["read fail /app/cache/train.txt"],
            "extra file": ["755 0:0 directory /app/cache"] + good_files
                          + ["444 0:0 regular file /app/cache/app.aot.config"] + reads
                          + ["read ok /app/cache/app.aot.config"],
            "no log": ["755 0:0 directory /app/cache"] + [g for g in good_files if "jvm" not in g]
                      + [r for r in reads if "jvm" not in r],
        }
        for name, lines in cases.items():
            with self.subTest(case=name):
                fake = FakeDocker(kind="cds", probe=probe_text("cds", cache_lines=lines))
                out = self.tmp / name.replace(" ", "-") / "images.json"
                with self.assertRaises(images.labkit.SetupError):
                    images.build_variant(REPO, name="cds", services=["stream-gateway"], build_args=["JVM_CACHE=cds"],
                                         label="p5-2-st-unit", out=out, lock=self.tmp / "lab.lock", docker=fake,
                                         identity=IDENTITY)
                self.assertFalse(out.exists())
        fake = FakeDocker(kind="cds", probe=probe_text("cds", uid="0"))
        out = self.tmp / "uid0" / "images.json"
        with self.assertRaises(images.labkit.SetupError):
            images.build_variant(REPO, name="cds", services=["stream-gateway"], build_args=["JVM_CACHE=cds"],
                                 label="p5-2-st-unit", out=out, lock=self.tmp / "lab.lock", docker=fake,
                                 identity=IDENTITY)
        self.assertFalse(out.exists())

    def test_wrong_runtime_is_refused(self):
        # Fails when an image whose java -version disagrees with RUNTIME_JAVA_VERSION gets a record.
        fake = FakeDocker(kind="none", java=JAVA25)
        out = self.tmp / "j21" / "images.json"
        with self.assertRaises(images.labkit.SetupError):
            images.build_variant(REPO, name="java21", services=["stream-gateway"],
                                 build_args=["RUNTIME_JAVA_VERSION=21", RELEASE], label="p5-2-st-unit", out=out,
                                 lock=self.tmp / "lab.lock", docker=fake, identity=IDENTITY)
        self.assertFalse(out.exists())

    def test_class_index_and_versions(self):
        # Fails when the index keeps module-info/package-info, keeps a versioned prefix, or misses a jar; or when the
        # version scan misses a class above the runtime or flags a versioned entry for a later release.
        self.assertEqual(images.class_index(app_tar()), EXPECTED_INDEX)
        found = images.class_versions(app_tar(major=65), 65)
        self.assertEqual(found, [])
        found = images.class_versions(app_tar(major=69), 65)
        self.assertEqual(sorted(f["entry"] for f in found),
                         ["dev/fleetrelay/gateway/GatewayApplication$Inner.class",
                          "dev/fleetrelay/gateway/GatewayApplication.class", "dev/fleetrelay/gateway/package-info.class",
                          "module-info.class"])

    def test_build_stage_cached(self):
        # Fails when a cached Maven step is not recognised, or an executed one is.
        log = "#12 [build 6/7] RUN --mount=type=cache,id=x,target=/root/.m2 test -n x && java/mvnw -f java/pom.xml\n"
        self.assertTrue(images.build_stage_cached(log + "#12 CACHED\n"))
        self.assertFalse(images.build_stage_cached(log + "#12 DONE 80.1s\n"))
        self.assertFalse(images.build_stage_cached(""))


class DockerfileTextTest(unittest.TestCase):
    def setUp(self):
        self.text = DOCKERFILE.read_text()
        self.lines = self.text.splitlines()

    def test_default_lines(self):
        # Fails when the runtime ENV line, the runtime base or the final target changes from the design.
        self.assertEqual([l for l in self.lines if l.startswith("ENV JAVA_TOOL_OPTIONS=\"-XX:MaxRAM")], [TODAY_JTO])
        self.assertIn("FROM eclipse-temurin:${JAVA_VERSION}-jdk AS build", self.lines)
        self.assertIn("FROM eclipse-temurin:${RUNTIME_JAVA_VERSION}-jre AS runtime", self.lines)
        self.assertIn("ARG RUNTIME_JAVA_VERSION=${JAVA_VERSION}", self.lines)
        self.assertIn("ARG JVM_CACHE=cds", self.lines)
        tuned = self.lines.index("FROM final-${SERVICE} AS tuned")
        self.assertEqual(self.lines[tuned + 1], 'ARG JVM_EXTRA_OPTS=""')
        self.assertEqual(self.lines[tuned + 2],
                         'ENV JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS}${JVM_EXTRA_OPTS:+ }${JVM_EXTRA_OPTS}"')
        self.assertEqual([l for l in self.lines if l.strip()][-1], "FROM cache-${JVM_CACHE}")
        self.assertEqual(self.lines.count("FROM final-${SERVICE}"), 0)

    def test_cache_stages(self):
        # Fails when a cache stage copies with --chmod, keeps the training user as owner, or bakes another option.
        tuned = self.lines.index("FROM final-${SERVICE} AS tuned")
        self.assertFalse(any("--chmod" in l for l in self.lines[tuned:]))
        copy = "COPY --from=train --chown=0:0 /tmp/train/out/ /app/cache/"
        cds = self.lines.index("FROM tuned AS cache-cds")
        aot = self.lines.index("FROM tuned AS cache-aot")
        self.assertEqual(self.lines[cds + 1:cds + 3],
                         [copy, 'ENV JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS} -XX:SharedArchiveFile=/app/cache/app.jsa"'])
        self.assertEqual(self.lines[aot + 1:aot + 3],
                         [copy, 'ENV JAVA_TOOL_OPTIONS="${JAVA_TOOL_OPTIONS} -XX:AOTCache=/app/cache/app.aot"'])
        self.assertIn("FROM tuned AS cache-none", self.lines)
        self.assertEqual(self.text.count(copy), 2)

    def training(self):
        start = self.lines.index("RUN --network=none <<'TRAIN'")
        end = self.lines.index("TRAIN", start + 1)
        self.assertEqual(self.lines[start - 3:start], ["FROM tuned AS train", "ARG SERVICE", "ARG JVM_CACHE"])
        return self.lines[start + 1:end]

    def entrypoints(self):
        found = {}
        current = None
        for line in self.lines:
            stage = re.match(r"FROM \S+ AS (\S+)", line)
            if stage:
                current = stage.group(1)
            if line.startswith("ENTRYPOINT "):
                found[current] = json.loads(line[len("ENTRYPOINT "):])
        return found

    def test_training_argv_matches_each_entrypoint(self):
        # Fails when the training JVM runs with options other than the service's own ENTRYPOINT options, or the
        # argv loses the lab ergonomics, the stop point or the jar.
        script = self.training()
        base = None
        opts = {}
        service = None
        for line in script:
            found = re.fullmatch(r'base="([^"]*)"', line)
            if found:
                base = found.group(1)
            case = re.fullmatch(r"\s+([a-z-]+)\)", line)
            if case:
                service = case.group(1)
            found = re.fullmatch(r'\s+opts="([^"]*)"( ;;)?', line)
            if found and service:
                opts[service] = found.group(1).replace("$base", base).split()
        entry = self.entrypoints()
        runtime_entry = entry["runtime"]
        expected = {"control-api": runtime_entry, "stream-gateway": runtime_entry, "dispatcher": runtime_entry,
                    "device-sim": entry["final-device-sim"]}
        self.assertEqual(sorted(opts), sorted(expected))
        for name, argv in expected.items():
            self.assertEqual(argv[0], "java")
            self.assertEqual(argv[-2:], ["-jar", "/app/app.jar"])
            self.assertEqual(opts[name], argv[1:-2], name)
        argv_line = [l for l in script if l.startswith('argv="java $opts ')]
        self.assertEqual(len(argv_line), 1)
        self.assertEqual(argv_line[0],
                         'argv="java $opts -XX:ActiveProcessorCount=1 -XX:MaxRAM=256m $cache '
                         '-Xlog:$tags=info:file=/tmp/train/train-jvm-%p.log -Dspring.context.exit=onRefresh '
                         '-jar /app/app.jar"')
        self.assertIn("java -XX:ActiveProcessorCount=1 -XX:MaxRAM=256m -XX:+PrintFlagsFinal -version > "
                      "/tmp/train/train-flags.txt", script)
        self.assertIn("timeout 600 $argv > /tmp/train/train.out 2>&1", script)
        self.assertIn("  dispatcher)", script)
        self.assertIn("    expect=1 ;;", script)

    def test_training_ends_with_the_out_step(self):
        # Fails when the training leaves the files outside out/, or out/ and its files get other modes.
        script = [l for l in self.training() if l.strip()]
        self.assertEqual(script[0], "set -eu")
        out = script.index("mkdir /tmp/train/out")
        tail = script[out:]
        self.assertIn('mv "/tmp/train/$archive" /tmp/train/train.txt /tmp/train/train-flags.txt /tmp/train/out/', tail)
        self.assertIn("mv /tmp/train/train-jvm-*.log /tmp/train/out/", tail)
        self.assertIn("chmod 0755 /tmp/train/out", tail)
        self.assertIn("chmod 0444 /tmp/train/out/*", tail)
        self.assertEqual(tail[-1], "ls -l /tmp/train/out")
        self.assertFalse(any(l.startswith("mv ") or l.startswith("chmod ") for l in script[:out]))


if __name__ == "__main__":
    unittest.main()
