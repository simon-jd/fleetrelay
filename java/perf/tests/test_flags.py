"""Final-flag cap check on recorded PrintFlagsFinal output. No container is started."""
import hashlib
import pathlib
import tempfile
import unittest

import scriptload

perfkit = scriptload.perfkit
DATA = pathlib.Path(scriptload.TESTS) / "data"
JDK25 = DATA / "jdk25"
IMAGE_JTO = (
    "-XX:MaxRAMPercentage=50 -XX:InitialRAMPercentage=25 -Xss512k "
    "-XX:MaxDirectMemorySize=32m -XX:ReservedCodeCacheSize=48m -XX:MaxMetaspaceSize=128m "
    "-XX:+ExitOnOutOfMemoryError -XX:ErrorFile=/tmp/hs_err_pid%p.log -Djava.io.tmpdir=/tmp"
)
EMPTY_LIMITS = {"cpuset": "", "nano_cpus": 0, "memory": 0}
CONTROL_LIMITS = {"cpuset": "0-1", "nano_cpus": 1_000_000_000, "memory": 268435456}


def read(name):
    return (JDK25 / name).read_text()


class ParseFlagsTest(unittest.TestCase):
    def test_origin_is_the_last_group(self):
        # Fails when the origin is taken from the type group instead of the last {...} group.
        text = (
            "     size_t MaxHeapSize                              = 134217728"
            "                                 {product} {command line}\n"
            "bool ExitOnOutOfMemoryError = true {product} {command line}\n"
        )
        parsed = perfkit.parse_flags_final(text)
        self.assertEqual(parsed["MaxHeapSize"], (134217728, "command line"))
        self.assertEqual(parsed["ExitOnOutOfMemoryError"], (True, "command line"))

    def test_recorded_image_flags(self):
        # The image-only recording is OpenJDK 25 with the image JAVA_TOOL_OPTIONS.
        # JAVA_TOOL_OPTIONS is origin environment; -Xss and the code cache are command line.
        parsed = perfkit.parse_flags_final(read("image.txt"))
        self.assertEqual(parsed["MaxRAMPercentage"], (50.0, "environment"))
        self.assertEqual(parsed["InitialRAMPercentage"], (25.0, "environment"))
        self.assertEqual(parsed["ThreadStackSize"], (512, "command line"))
        self.assertEqual(parsed["MaxDirectMemorySize"], (33554432, "environment"))
        self.assertEqual(parsed["ReservedCodeCacheSize"], (50331648, "command line"))
        self.assertEqual(parsed["MaxMetaspaceSize"], (134217728, "environment"))
        self.assertEqual(parsed["ExitOnOutOfMemoryError"], (True, "environment"))
        self.assertEqual(parsed["ErrorFile"], ("/tmp/hs_err_pid%p.log", "environment"))
        self.assertEqual(parsed["MaxHeapSize"], (66169339904, "ergonomic"))
        self.assertEqual(parsed["InitialHeapSize"], (33084669952, "ergonomic"))
        self.assertEqual(parsed["MinHeapSize"], (33554432, "ergonomic"))
        self.assertEqual(parsed["MaxRAM"], (132310061056, "ergonomic"))

    def test_environment_and_command_line_origins_are_caps(self):
        # Fails when a flag given by JAVA_TOOL_OPTIONS (origin environment) is left out of the caps.
        parsed = perfkit.parse_flags_final(read("image.txt"))
        names = perfkit.cap_names(parsed)
        for name in (
            "ExitOnOutOfMemoryError", "MaxDirectMemorySize", "MaxMetaspaceSize",
            "MaxRAMPercentage", "InitialRAMPercentage", "ThreadStackSize",
            "ReservedCodeCacheSize",
        ):
            self.assertIn(name, names)
        for name in perfkit.ALWAYS_CAPS:
            self.assertIn(name, names)


class CapCheckTest(unittest.TestCase):
    def setUp(self):
        self.image = read("image.txt")

    def refuses(self, generated, appended):
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.compare_final_flags(
                self.image, generated, image_jto=IMAGE_JTO, appended=appended)
        return str(raised.exception)

    def accepts(self, generated, appended, names):
        report = perfkit.compare_final_flags(
            self.image, generated, image_jto=IMAGE_JTO, appended=appended,
            experiment_parameters=names)
        self.assertEqual(report["image_sha256"], hashlib.sha256(self.image.encode()).hexdigest())
        self.assertEqual(report["generated_sha256"], hashlib.sha256(generated.encode()).hexdigest())
        self.assertTrue(report["caps"])
        return {row["name"]: row for row in report["caps"]}

    def test_xmx_xss_and_exit_on_oom_are_refused_unless_named(self):
        # Fails when a changed final cap is accepted without experiment_parameters naming the flag.
        cases = (
            ("gen-xmx1g.txt", "-Xmx1g", "MaxHeapSize", 66169339904, 1073741824,
             ["MaxHeapSize", "InitialHeapSize", "MinHeapSize"]),
            ("gen-xss1m.txt", "-Xss1m", "ThreadStackSize", 512, 1024, ["ThreadStackSize"]),
            ("gen-no-exit-on-oom.txt", "-XX:-ExitOnOutOfMemoryError",
             "ExitOnOutOfMemoryError", True, False, ["ExitOnOutOfMemoryError"]),
        )
        for filename, appended, flag, left, right, names in cases:
            generated = read(filename)
            self.assertIn(flag, self.refuses(generated, appended))
            caps = self.accepts(generated, appended, names)
            self.assertEqual(caps[flag]["image"], left)
            self.assertEqual(caps[flag]["generated"], right)
            self.assertNotIn("UseSerialGC", caps)
            spelled = f"-XX:{flag}" if flag != "ExitOnOutOfMemoryError" else "-XX:-ExitOnOutOfMemoryError"
            spelled_names = [spelled if name == flag else name for name in names]
            self.accepts(generated, appended, spelled_names)

    def test_direct_and_metaspace_appends_are_refused_unless_named(self):
        # Fails when an appended MaxDirectMemorySize or MaxMetaspaceSize is accepted unnamed.
        cases = (
            ("gen-max-direct-1g.txt", "-XX:MaxDirectMemorySize=1g", "MaxDirectMemorySize",
             33554432, 1073741824),
            ("gen-max-metaspace-1g.txt", "-XX:MaxMetaspaceSize=1g", "MaxMetaspaceSize",
             134217728, 1073741824),
        )
        for filename, appended, flag, left, right in cases:
            generated = read(filename)
            self.assertIn(flag, self.refuses(generated, appended))
            caps = self.accepts(generated, appended, [flag])
            self.assertEqual(caps[flag]["image"], left)
            self.assertEqual(caps[flag]["generated"], right)

    def test_harmless_system_property_is_accepted_and_image_property_is_refused(self):
        # Fails when -Dfrj.x=1 is refused, or when -Djava.io.tmpdir may be set again unnamed.
        self.accepts(self.image, "-Dfrj.x=1", None)
        message = self.refuses(self.image, "-Djava.io.tmpdir=/x")
        self.assertIn("-Djava.io.tmpdir", message)
        self.accepts(self.image, "-Djava.io.tmpdir=/x", ["java.io.tmpdir"])


class PrintFlagsCommandTest(unittest.TestCase):
    def test_monitor_recognizes_only_the_registered_flags_project(self):
        from test_quiet import quiet

        label = "sample-cap"
        manifest = [{"project": "frj-" + label, "label": label}]
        def sample(argv):
            labels = [argv[i + 1] for i, token in enumerate(argv) if token == "--label"]
            own = {"Names": argv[argv.index("--name") + 1], "Labels": ",".join(labels), "Status": "Up 1 second"}
            foreign = dict(own, Names=own["Names"] + "-other", Labels="com.docker.compose.project=frj-sample-other")
            result = quiet.classify({"docker_ps": [own, foreign]}, manifest, "sample-", {})
            self.assertEqual([row["name"] for row in result["detail"]["foreign_frj"]], [foreign["Names"]])
            return 0, "flags", ""
        perfkit.print_flags_final("img:java", "-Dfrj.x=1", label, 0, limits=CONTROL_LIMITS,
                                  run=sample, remove=lambda _: None)

    def test_command_registers_the_exact_name_and_removes_it_on_every_exit(self):
        removed = []
        attempt = Attempt()
        cid = "a" * 64

        def remove(argv):
            removed.append(argv)
            return 0, "", ""

        def run(argv):
            cidfile = pathlib.Path(argv[argv.index("--cidfile") + 1])
            self.assertFalse(cidfile.exists())
            self.assertEqual(argv, [
                "docker", "run", "--rm", "--cidfile", str(cidfile), "--name", "frj-p4-1-cap-flags-0",
                "--pull", "never", "--label", "com.docker.compose.project=frj-p4-1-cap",
                "--network", "none", "-e", "JAVA_TOOL_OPTIONS=-Dfrj.x=1", "--entrypoint", "java",
                "img:java", "-XX:+PrintFlagsFinal", "-version",
            ])
            cidfile.write_text(cid)
            return 0, "flags\n", ""

        out = perfkit.print_flags_final(
            "img:java", "-Dfrj.x=1", "p4-1-cap", 0, limits=EMPTY_LIMITS,
            attempt=attempt, run=run, remove=remove)
        self.assertEqual(out, "flags\n")
        self.assertEqual(removed, [["docker", "rm", "-f", cid]])
        self.assertEqual(attempt.flag_containers, [])

        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.print_flags_final(
                "img:java", "-Dfrj.x=1", "p4-1-cap", 1, limits=EMPTY_LIMITS,
                attempt=attempt, run=lambda _: (125, "", "name in use"), remove=remove)
        self.assertNotIn("-Dfrj.x=1", str(raised.exception))
        self.assertEqual(perfkit.remove_flag_containers(attempt, remove), [])
        self.assertEqual(len(removed), 1)

        def boom(argv):
            pathlib.Path(argv[argv.index("--cidfile") + 1]).write_text("b" * 64)
            raise StopWork()

        with self.assertRaises(StopWork):
            perfkit.print_flags_final(
                "img:java", "-Dfrj.x=1", "p4-1-cap", 2, limits=EMPTY_LIMITS,
                attempt=attempt, run=boom, remove=remove)
        self.assertEqual(removed[-1], ["docker", "rm", "-f", "b" * 64])
        self.assertEqual(attempt.flag_containers, [])

    def test_outputs_and_cap_values_are_recorded(self):
        # Fails when the two outputs are not saved, or when run.json's flag record omits the hashes or caps.
        image = read("image.txt")
        directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(directory))
        made = {"java_tool_options": {
            "control-api": {
                "image": IMAGE_JTO,
                "appended": "-Dfrj.x=1",
                "generated": IMAGE_JTO + " -Dfrj.x=1",
            },
        }}

        def printer(image_ref, jto, label, n, limits):
            self.assertEqual(image_ref, "img:java")
            self.assertEqual(label, "p4-1-cap")
            self.assertEqual(limits["cpuset"], "0-1")
            return image

        report = perfkit.collect_final_flags(
            made, "p4-1-cap", directory, side="java", device_side="go", images=None,
            image_tags={"control-api": "img:java"}, experiment_parameters=None,
            print_flags=printer, attempt=None, limits={"control-api": CONTROL_LIMITS})
        self.assertEqual((directory / "flags-image.txt").read_text(), image)
        self.assertEqual((directory / "flags-generated.txt").read_text(), image)
        self.assertEqual(report["image_sha256"], hashlib.sha256(image.encode()).hexdigest())
        self.assertEqual(report["generated_sha256"], report["image_sha256"])
        names = [row["name"] for row in report["caps"]]
        self.assertIn("MaxHeapSize", names)
        self.assertIn("ThreadStackSize", names)
        self.assertNotIn("UseSerialGC", names)


class PrintFlagsLimitsTest(unittest.TestCase):
    def _run(self, limits):
        seen = []

        def run(argv):
            seen.append(list(argv))
            return 0, "flags\n", ""

        perfkit.print_flags_final(
            "img:java", "-Dfrj.x=1", "p4-1-cap", 0, limits=limits,
            run=run, remove=lambda _argv: None)
        return seen[0]

    def test_argv_uses_the_service_cpuset_cpu_and_memory(self):
        # Fails when the flags container omits a positive limit, or adds one that is empty or zero.
        argv = self._run({"cpuset": "0-1", "nano_cpus": 1_000_000_000, "memory": 268435456})
        none = argv.index("none")
        self.assertEqual(argv[none + 1:none + 7], [
            "--cpuset-cpus", "0-1", "--cpus", "1", "--memory", "268435456",
        ])
        half = self._run({"cpuset": "", "nano_cpus": 500_000_000, "memory": 0})
        self.assertEqual(half[half.index("--cpus") + 1], "0.5")
        self.assertNotIn("--cpuset-cpus", half)
        self.assertNotIn("--memory", half)
        two = self._run({"cpuset": "0-1,14-15", "nano_cpus": 2_000_000_000, "memory": 0})
        self.assertEqual(two[two.index("--cpus") + 1], "2")
        self.assertEqual(two[two.index("--cpuset-cpus") + 1], "0-1,14-15")
        self.assertNotIn("--memory", two)
        bare = self._run(EMPTY_LIMITS)
        self.assertNotIn("--cpuset-cpus", bare)
        self.assertNotIn("--cpus", bare)
        self.assertNotIn("--memory", bare)

    def test_missing_limits_row_is_a_setup_error_before_run(self):
        # Fails when limits=None still starts the flags container.
        called = []

        def run(argv):
            called.append(argv)
            return 0, "", ""

        with self.assertRaises(perfkit.SetupError):
            perfkit.print_flags_final(
                "img:java", "-Dfrj.x=1", "p4-1-cap", 0, limits=None,
                run=run, remove=lambda _argv: None)
        self.assertEqual(called, [])

    def _collect(self, appended, directory, limits):
        calls = []

        def run(argv):
            calls.append(list(argv))
            limited = "--memory" in argv and "268435456" in argv
            joined = " ".join(argv)
            if "-XX:-UseContainerSupport" in joined:
                name = "limited-gen-no-container-support.txt" if limited else "gen-no-container-support.txt"
            elif "-Dfrj.selftest=appended" in joined:
                name = "limited-gen-property.txt" if limited else "image.txt"
            else:
                name = "limited-image.txt" if limited else "image.txt"
            return 0, read(name), ""

        def printer(image, jto, label, n, row):
            return perfkit.print_flags_final(
                image, jto, label, n, limits=row, run=run, remove=lambda _argv: None)

        made = {"java_tool_options": {
            "control-api": {
                "image": IMAGE_JTO,
                "appended": appended,
                "generated": IMAGE_JTO + " " + appended,
            },
        }}
        report = perfkit.collect_final_flags(
            made, "p4-1-cap", directory, side="java", device_side="go", images=None,
            image_tags={"control-api": "img:java"}, experiment_parameters=None,
            print_flags=printer, attempt=None, limits={"control-api": limits})
        return report, calls

    def test_limited_output_refuses_container_support_off_and_accepts_a_property(self):
        # Fails when -XX:-UseContainerSupport is accepted under the control-api limits, or when
        # the flags container is not given those limits (the unlimited recording does not refuse it).
        directory = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(directory))
        with self.assertRaises(perfkit.SetupError) as raised:
            self._collect("-XX:-UseContainerSupport", directory, CONTROL_LIMITS)
        self.assertIn("MaxHeapSize", str(raised.exception))
        accepted, calls = self._collect("-Dfrj.selftest=appended", directory / "ok", CONTROL_LIMITS)
        self.assertEqual(accepted["services"]["control-api"]["limits"]["cpuset"], "0-1")
        self.assertEqual(accepted["services"]["control-api"]["limits"]["memory"], 268435456)
        self.assertGreaterEqual(len(calls), 2)
        for argv in calls:
            none = argv.index("none")
            self.assertEqual(argv[none + 1:none + 7], [
                "--cpuset-cpus", "0-1", "--cpus", "1", "--memory", "268435456",
            ])


class Attempt:
    def __init__(self):
        self.flag_containers = []


class StopWork(BaseException):
    pass


if __name__ == "__main__":
    unittest.main()
