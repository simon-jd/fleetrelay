"""java/perf/pincontrol: arguments, the settings-file rule, the "not enabled" decision, the recording parser, the
fixture's digests and one attempt with a fake Docker (P5-15 item 5c)."""
import contextlib
import gzip
import io
import json
import os
import pathlib
import pwd
import shutil
import socket
import subprocess
import tempfile
import unittest
import zipfile

import scriptload

PERF = pathlib.Path(scriptload.PERF)
REPO = pathlib.Path(scriptload.REPO)
pincontrol = scriptload.load("pincontrol", str(PERF / "pincontrol"))
DATA = PERF / "tests" / "data" / "pincontrol"
FIXTURE = PERF / "pincontrol-fixture"
OFF = "java/perf/pincontrol-off.jfc"

ENABLED_JFC = """<?xml version="1.0"?><configuration version="2.0">
  <event name="jdk.GarbageCollection"><setting name="enabled">true</setting></event>
  <event name="jdk.VirtualThreadPinned"><setting name="enabled">true</setting>
    <setting name="stackTrace">true</setting><setting name="threshold">20ms</setting></event>
</configuration>"""
DISABLED_JFC = ENABLED_JFC.replace("<setting name=\"enabled\">true</setting>\n", "<setting name=\"enabled\">false"
                                   "</setting>\n")
ABSENT_JFC = """<?xml version="1.0"?><configuration version="2.0">
  <event name="jdk.GarbageCollection"><setting name="enabled">true</setting></event>
</configuration>"""


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


def jfc_entries(text):
    tmp = pathlib.Path(tempfile.mkdtemp())
    try:
        path = tmp / "s.jfc"
        path.write_text(text)
        return pincontrol.jfc_settings(path)
    finally:
        shutil.rmtree(tmp)


def event(thread, start, duration="PT0.05S", reason=None, frames=()):
    values = {"startTime": start, "duration": duration, "eventThread": {"javaName": thread, "virtual": True},
              "stackTrace": {"truncated": False, "frames": [
                  {"method": {"type": {"name": owner}, "name": name}, "lineNumber": line}
                  for owner, name, line in frames]}}
    if reason:
        values["pinnedReason"] = reason
        values["blockingOperation"] = "LockSupport.park"
    return {"type": "jdk.VirtualThreadPinned", "values": values}


FIXTURE_LINES = "\n".join([
    "Picked up JAVA_TOOL_OPTIONS: -Xss512k",
    'frj-pincontrol {"fixture":"pincontrol","java_runtime_version":"21.0.9+10-LTS","available_processors":1,'
    '"parallelism_property":null,"park_ms":50}',
    'frj-pincontrol {"case":"monitor-park","start_epoch_ns":1000000000000000000,"end_epoch_ns":1000000000200000000,'
    '"threads":3,"observed_carriers":["ForkJoinPool-1-worker-1"]}',
    'frj-pincontrol {"case":"class-init","start_epoch_ns":1000000000400000000,"end_epoch_ns":1000000000600000000,'
    '"threads":3,"observed_carriers":["ForkJoinPool-1-worker-1"]}',
    'frj-pincontrol {"case":"monitor-entry","start_epoch_ns":1000000000800000000,"end_epoch_ns":1000000001000000000,'
    '"threads":4,"contenders":3,"hold_ms":200,"parallelism":1,"carriers_before":1,"carriers_peak":1,'
    '"carriers_after":1,"probe_delay_ms":180.5,"observed_carriers":["ForkJoinPool-1-worker-1"]}',
    'frj-pincontrol {"done":true}',
])
# The same fixture under -Djdk.virtualThreadScheduler.parallelism=2 (and maxPoolSize=2): four contenders.
FIXTURE_LINES_P2 = (FIXTURE_LINES.replace('"parallelism_property":null', '"parallelism_property":"2"')
                    .replace('"threads":4,"contenders":3', '"threads":5,"contenders":4')
                    .replace('"parallelism":1,"carriers_before":1,"carriers_peak":1,"carriers_after":1',
                             '"parallelism":2,"carriers_before":2,"carriers_peak":2,"carriers_after":2')
                    .replace('"probe_delay_ms":180.5', '"probe_delay_ms":179.5'))
# 1000000000.0 s after the epoch is 2001-09-09T01:46:40Z.
T0 = "2001-09-09T01:46:40"


def document(*events):
    return {"recording": {"events": list(events)}}


class ArgumentTest(unittest.TestCase):
    def parse(self, *extra):
        base = ["--image", "img", "--settings", OFF, "--threshold", "20ms", "--label", "pctest-x"]
        return pincontrol.parser().parse_args(base + list(extra))

    def test_threshold_forms(self):
        # Fails when a threshold with white space, without a unit, negative or with an unknown unit is accepted,
        # or when the accepted forms convert to the wrong number of milliseconds.
        for good, ms in (("0ms", 0.0), ("1ms", 1.0), ("20ms", 20.0), ("500us", 0.5), ("1s", 1000.0)):
            self.assertEqual(pincontrol.threshold_ms(good), ms)
        for bad in ("20 ms", " 20ms", "20ms ", "20", "-1ms", "1.5ms", "20min", "020ms", "", "20ms,"):
            with self.assertRaises(ValueError, msg=bad):
                pincontrol.threshold_ms(bad)
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                pincontrol.parser().parse_args(["--image", "i", "--settings", OFF, "--threshold", bad,
                                                "--label", "pctest-x"])
            self.assertEqual(raised.exception.code, 2)

    def test_label_and_required_options(self):
        # Fails when an upper-case or over-long label, or a missing required option, is accepted.
        self.assertEqual(self.parse().label, "pctest-x")
        for bad in ("PCtest", "-x", "a" * 64, "a_b"):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                pincontrol.parser().parse_args(["--image", "i", "--settings", OFF, "--threshold", "1ms",
                                                "--label", bad])
        for drop in ("--image", "--settings", "--threshold", "--label"):
            argv = ["--image", "i", "--settings", OFF, "--threshold", "1ms", "--label", "pctest-x"]
            index = argv.index(drop)
            del argv[index:index + 2]
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                pincontrol.parser().parse_args(argv)


class SettingsPathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp))
        self.root = self.tmp / "repo"
        self.root.mkdir()
        git(self.root, "init", "-q")
        (self.root / ".gitignore").write_text("ignored/\n")
        (self.root / "tracked.jfc").write_text(ENABLED_JFC)
        (self.root / "untracked.jfc").write_text(ENABLED_JFC)
        (self.root / "ignored").mkdir()
        (self.root / "ignored" / "untracked.jfc").write_text(ENABLED_JFC)
        (self.root / "ignored" / "forced.jfc").write_text(ENABLED_JFC)
        git(self.root, "add", ".gitignore", "tracked.jfc")
        git(self.root, "add", "-f", "ignored/forced.jfc")
        (self.tmp / "outside.jfc").write_text(ENABLED_JFC)
        os.symlink(self.tmp / "outside.jfc", self.root / "link.jfc")
        git(self.root, "add", "link.jfc")

    def test_tracked_file_inside_the_repository_is_accepted(self):
        # Fails when a tracked, not ignored file is refused or its relative path is not returned.
        path, rel = pincontrol.check_settings_path(self.root, "tracked.jfc")
        self.assertEqual(rel, "tracked.jfc")
        self.assertEqual(path, (self.root / "tracked.jfc").resolve())

    def test_untracked_file_not_ignored_is_accepted(self):
        # Fails when a package's own settings file before its commit (untracked, no ignore rule) is refused: a
        # measuring package keeps its .jfc in its uncommitted evidence directory (the item 5a rule).
        _, rel = pincontrol.check_settings_path(self.root, "untracked.jfc")
        self.assertEqual(rel, "untracked.jfc")

    def test_refusals(self):
        # Fails when an absolute path, a path that leaves the repository (directly or through a link), a missing
        # file, an untracked file under an ignore rule, or a tracked file under an ignore rule is accepted.
        cases = {
            # Item 5a's rule and messages (jvmrec.check_settings_file, P5-15 AM3.1).
            str(self.root / "tracked.jfc"): "is not repository-relative",
            "../outside.jfc": "leaves the repository",
            "link.jfc": "leaves the repository",
            "missing.jfc": "does not exist",
            "ignored/untracked.jfc": "not a file of the repository",
            "ignored/forced.jfc": "ignored by git",
            "": "empty",
        }
        for value, message in cases.items():
            with self.assertRaises(pincontrol.SetupError, msg=value) as raised:
                pincontrol.check_settings_path(self.root, value)
            self.assertIn(message, str(raised.exception))

    def test_command_refuses_before_anything_starts(self):
        # Fails when main() starts an attempt (calls docker or writes an attempt directory) for a settings file
        # outside the repository or ignored by git: it must exit 2 first.
        calls = []
        out = self.tmp / "out"
        for value in (str(self.tmp / "outside.jfc"), "build/x.jfc", "java/perf/no-such.jfc"):
            with contextlib.redirect_stderr(io.StringIO()):
                code = pincontrol.main(["--image", "i", "--settings", value, "--threshold", "1ms", "--label",
                                        "pctest-refused", "--out", str(out), "--ledger", str(self.tmp / "l.jsonl")],
                                       capture=lambda c, t: calls.append(c))
            self.assertEqual(code, 2, value)
        self.assertEqual(calls, [])
        self.assertFalse(out.exists())
        self.assertFalse((self.tmp / "l.jsonl").exists())

    def test_committed_negative_control_file_is_accepted(self):
        # Fails when the committed negative-control file is not tracked or is ignored in this repository.
        _, rel = pincontrol.check_settings_path(REPO, OFF)
        self.assertEqual(rel, OFF)


class EnabledDecisionTest(unittest.TestCase):
    def test_enabled_comes_from_the_file(self):
        # Fails when the event counts as enabled without an explicit enabled=true, or the committed negative
        # control enables it.
        self.assertTrue(pincontrol.pinned_enabled(jfc_entries(ENABLED_JFC)))
        self.assertFalse(pincontrol.pinned_enabled(jfc_entries(DISABLED_JFC)))
        self.assertFalse(pincontrol.pinned_enabled(jfc_entries(ABSENT_JFC)))
        self.assertFalse(pincontrol.pinned_enabled(pincontrol.jfc_settings(REPO / OFF)))

    def test_recording_option_replaces_the_threshold_only_when_enabled(self):
        # Fails when the file's own pinned threshold survives next to the run's, when a threshold is added for a
        # disabled event (which could enable it), or when the option is not one token with settings=none.
        option, applied = pincontrol.recording_option(jfc_entries(ENABLED_JFC), "1ms")
        self.assertTrue(applied)
        self.assertIn("settings=none", option)
        self.assertIn("+jdk.VirtualThreadPinned#threshold=1ms", option)
        self.assertNotIn("threshold=20ms", option)
        self.assertEqual(option.count("jdk.VirtualThreadPinned#threshold"), 1)
        self.assertTrue(option.startswith("-XX:StartFlightRecording:name=frj,settings=none,dumponexit=true,"
                                          "filename=/tmp/frj-pincontrol.jfr,"))
        option, applied = pincontrol.recording_option(jfc_entries(DISABLED_JFC), "1ms")
        self.assertFalse(applied)
        self.assertNotIn("VirtualThreadPinned#threshold=1ms", option)
        self.assertIn("+jdk.VirtualThreadPinned#enabled=false", option)
        self.assertNotIn(" ", option)

    def test_values_with_white_space_or_commas_are_refused(self):
        # Fails when a settings value that would split the option is accepted.
        for bad in ("2 0ms", "20ms,x"):
            with self.assertRaises(ValueError):
                jfc_entries(ENABLED_JFC.replace(">20ms<", f">{bad}<"))

    def test_not_enabled_never_reads_zero_as_no_pinning(self):
        # Fails when a disabled event yields a finding other than "not enabled", or when events recorded with a
        # file that disables the event are passed as expected.
        fixture = pincontrol.parse_fixture_output(FIXTURE_LINES)
        cases, outside = pincontrol.report_cases(document(), fixture, 21, False, "20ms")
        self.assertEqual(outside, 0)
        for case in pincontrol.CASES:
            self.assertEqual(cases[case]["finding"], "not enabled")
            self.assertTrue(cases[case]["expected"].startswith("not enabled"), case)
            self.assertEqual(cases[case]["events"], 0)
            self.assertTrue(cases[case]["holds"])
        self.assertIn("probe delayed", cases["monitor-entry"]["expected"])
        stray = document(event("monitor-park-0", T0 + ".1Z"))
        cases, _ = pincontrol.report_cases(stray, fixture, 21, False, "20ms")
        self.assertEqual(cases["monitor-park"]["finding"], "not enabled")
        self.assertFalse(cases["monitor-park"]["holds"])
        cases, _ = pincontrol.report_cases(document(), fixture, 21, True, "20ms")
        self.assertEqual(cases["monitor-park"]["finding"], "no pinned event at this threshold")
        self.assertFalse(cases["monitor-park"]["holds"])


class RecordingParserTest(unittest.TestCase):
    def test_times_and_durations(self):
        # Fails when a JFR start time in another zone or with nanoseconds converts to the wrong epoch time.
        self.assertEqual(pincontrol.epoch_ns(T0 + "Z"), 1_000_000_000 * 1_000_000_000)
        self.assertEqual(pincontrol.epoch_ns("2001-09-08T18:46:40.000000001-07:00"), 10 ** 18 + 1)
        self.assertAlmostEqual(pincontrol.duration_ms("PT0.05017887S"), 50.17887)
        with self.assertRaises(ValueError):
            pincontrol.epoch_ns("04:00:35.473")

    def test_attribution_by_thread_name_then_window(self):
        # Fails when an event is not attributed by its virtual thread's name, when an event of an unnamed thread
        # inside a window is not attributed to that window's case, or when one outside every window is.
        fixture = pincontrol.parse_fixture_output(FIXTURE_LINES)
        doc = document(
            event("monitor-park-0", T0 + ".9Z", frames=[("java/lang/VirtualThread", "parkOnCarrierThread", 689),
                                                        ("java/lang/Thread", "sleep", 507),
                                                        ("PinControl", "parkHoldingMonitor", 113)]),
            event("other", T0 + ".45Z", reason="VM call to PinControl$Init1.<clinit> on stack",
                  frames=[("java/lang/VirtualThread", "parkOnCarrierThread", 1)]),
            event("other", T0 + ".7Z"),
            {"type": "jdk.GarbageCollection", "values": {}},
        )
        cases, outside = pincontrol.report_cases(doc, fixture, 25, True, "1ms")
        self.assertEqual(outside, 1)
        park = cases["monitor-park"]
        self.assertEqual(park["events"], 1)
        self.assertEqual(park["top_frames"], {"PinControl.parkHoldingMonitor:113": 1})
        self.assertEqual(park["reasons"], {"(not recorded)": 1})
        self.assertEqual(cases["class-init"]["events"], 1)
        self.assertEqual(cases["class-init"]["top_frames"], {"java.lang.VirtualThread.parkOnCarrierThread:1": 1})
        self.assertEqual(cases["monitor-entry"]["carriers"]["probe_delay_ms"], 180.5)
        self.assertEqual(cases["monitor-entry"]["carriers"]["parallelism"], 1)

    def test_expectations(self):
        # Fails when the Java 21 and Java 25 expectations of each case are mixed up, or when a threshold at or
        # above the fixture's park still expects events.
        fixture = pincontrol.parse_fixture_output(FIXTURE_LINES)
        park = event("monitor-park-0", T0 + ".1Z")
        init = event("class-init-0", T0 + ".5Z", reason="VM call to PinControl$Init1.<clinit> on stack")
        cases, _ = pincontrol.report_cases(document(park, init), fixture, 21, True, "20ms")
        self.assertTrue(cases["monitor-park"]["holds"])
        self.assertTrue(cases["class-init"]["holds"])
        self.assertTrue(cases["monitor-entry"]["holds"], "Java 21: no event and the probe delayed 180.5 ms")
        cases, _ = pincontrol.report_cases(document(park, init), fixture, 25, True, "20ms")
        self.assertTrue(cases["monitor-park"]["holds"], "a park event without a monitor reason is allowed on 25")
        monitor = event("monitor-park-1", T0 + ".1Z", reason="Monitor held")
        cases, _ = pincontrol.report_cases(document(monitor, init), fixture, 25, True, "20ms")
        self.assertFalse(cases["monitor-park"]["holds"])
        cases, _ = pincontrol.report_cases(document(init), fixture, 25, True, "20ms")
        self.assertTrue(cases["monitor-park"]["holds"])
        cases, _ = pincontrol.report_cases(document(), fixture, 25, True, "20ms")
        self.assertFalse(cases["class-init"]["holds"])
        cases, _ = pincontrol.report_cases(document(), fixture, 21, True, "50ms")
        self.assertIsNone(cases["monitor-park"]["holds"])
        self.assertIsNone(cases["class-init"]["holds"])

    def test_monitor_entry_expectations(self):
        # Fails when the Java 21 expectation of the monitor-entry case (no pinned event and the probe delayed by at
        # least half of the hold left when it starts) or the Java 25 one (the probe not delayed that long) is not
        # applied, when a pinned event in the case passes on Java 21, or when the probe part is dropped for a
        # disabled event.
        def entry(delay, major, enabled=True, *events, lines=FIXTURE_LINES):
            text = lines.replace('"probe_delay_ms":180.5', f'"probe_delay_ms":{delay}')
            text = text.replace('"probe_delay_ms":179.5', f'"probe_delay_ms":{delay}')
            cases, _ = pincontrol.report_cases(document(*events), pincontrol.parse_fixture_output(text), major,
                                               enabled, "20ms")
            return cases["monitor-entry"]
        self.assertEqual(pincontrol.probe_delay_cut_ms({"hold_ms": 200}), 90.0)
        self.assertTrue(entry(180.5, 21)["holds"])
        self.assertTrue(entry(90, 21)["holds"])
        self.assertFalse(entry(89.9, 21)["holds"])
        self.assertFalse(entry(180.5, 21, True, event("monitor-entry-0", T0 + ".9Z"))["holds"])
        self.assertFalse(entry(1.2, 21, False)["holds"], "the probe part applies with the event disabled")
        self.assertTrue(entry(1.2, 25)["holds"])
        self.assertFalse(entry(90, 25)["holds"])
        self.assertFalse(entry(180.5, 25, False)["holds"])
        self.assertIsNone(entry(1.2, None)["holds"])
        case = entry(180.5, 21)
        self.assertEqual(case["setting"], "lab-default")
        self.assertEqual(case["jvm_options"], [])
        self.assertEqual(case["holder"], "platform-sleep")
        self.assertEqual((case["hold_ms"], case["probe_offset_ms"], case["probe_delay_ms"]), (200, 20, 180.5))
        self.assertTrue(case["probe_delayed"])
        p2, others, outside = pincontrol.report_p2(document(event("monitor-park-0", T0 + ".1Z")),
                                                   pincontrol.parse_fixture_output(FIXTURE_LINES_P2), 21, True, "1ms")
        self.assertEqual(p2["setting"], "parallelism-2")
        self.assertEqual(p2["jvm_options"], list(pincontrol.P2_JVM_OPTIONS))
        self.assertEqual(p2["carriers"]["parallelism"], 2)
        self.assertGreater(p2["carriers"]["contenders"], p2["carriers"]["parallelism"])
        self.assertTrue(p2["holds"])
        self.assertEqual(others, {"monitor-park": 1, "class-init": 0})
        self.assertEqual(outside, 0)

    def test_fixture_output_and_java_major(self):
        # Fails when the fixture's lines are not found among other output, or a version string gives the wrong
        # feature release.
        parsed = pincontrol.parse_fixture_output(FIXTURE_LINES)
        self.assertTrue(parsed["done"])
        self.assertEqual(sorted(parsed["cases"]), sorted(pincontrol.CASES))
        self.assertEqual(parsed["header"]["park_ms"], 50)
        self.assertEqual(pincontrol.java_major('openjdk version "21.0.9" 2025-10-21 LTS'), 21)
        self.assertEqual(pincontrol.java_major('openjdk version "25" 2025-09-16'), 25)
        self.assertEqual(pincontrol.java_major("25.0.5.1+2"), 25)
        self.assertIsNone(pincontrol.java_major("no version"))


class FixtureTest(unittest.TestCase):
    def test_digests_match_the_manifest(self):
        # Fails when PinControl.java or pincontrol.jar changed without generate.py rewriting fixture.json.
        manifest = json.loads((FIXTURE / "fixture.json").read_text())
        info = pincontrol.fixture_digests()
        self.assertEqual(info["jar_sha256"], manifest["jar"]["sha256"])
        self.assertEqual(info["source_sha256"], manifest["source"]["sha256"])
        self.assertEqual(manifest["release"], 21)

    def test_classes_target_java_21(self):
        # Fails when a class in the jar is not class file version 65 (Java 21) or the manifest names another main.
        with zipfile.ZipFile(FIXTURE / "pincontrol.jar") as jar:
            classes = [n for n in jar.namelist() if n.endswith(".class")]
            self.assertIn("PinControl.class", classes)
            for name in classes:
                head = jar.read(name)[:8]
                self.assertEqual(head[:4], b"\xca\xfe\xba\xbe", name)
                self.assertEqual(int.from_bytes(head[6:8], "big"), 65, name)
            self.assertIn("Main-Class: PinControl", jar.read("META-INF/MANIFEST.MF").decode())

    def test_changed_jar_is_refused(self):
        # Fails when a jar whose digest differs from fixture.json is accepted.
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp))
        jar = tmp / "pincontrol.jar"
        jar.write_bytes((FIXTURE / "pincontrol.jar").read_bytes() + b"x")
        with self.assertRaises(pincontrol.SetupError):
            pincontrol.fixture_digests(jar=jar)

    def test_generator_names_release_21(self):
        # Fails when the generator stops compiling with --release 21 or packing at a fixed date.
        text = (FIXTURE / "generate.py").read_text()
        self.assertIn('"--release", str(RELEASE)', text)
        self.assertIn("RELEASE = 21", text)
        self.assertIn('"--date", JAR_DATE', text)


class CommittedRecordingTest(unittest.TestCase):
    """The recordings in tests/data/pincontrol were made by pincontrol itself (see that directory's README.md)."""

    def load(self, stem):
        meta = json.loads((DATA / f"{stem}.json").read_text())
        doc = json.loads(gzip.decompress((DATA / f"{stem}.print.json.gz").read_bytes()))
        fixture = pincontrol.parse_fixture_output((DATA / f"{stem}.fixture.log").read_text())
        return meta, doc, fixture

    def stems(self):
        return sorted(p.name[:-len(".json")] for p in DATA.glob("*.json") if ".print." not in p.name)

    def test_committed_recordings_parse_to_their_recorded_counts(self):
        # Fails when the parser no longer gives the per-case counts pincontrol recorded for a committed recording,
        # or a committed file differs from the digest recorded with it.
        stems = self.stems()
        self.assertGreaterEqual(len(stems), 2)
        for stem in stems:
            meta, doc, fixture = self.load(stem)
            for name, suffix in (("recording", "jfr.gz"), ("recording_print", "print.json.gz")):
                path = DATA / f"{stem}.{suffix}"
                if name == "recording" and not path.exists():
                    continue  # the raw recording is committed only for the recordings with the event enabled
                data = gzip.decompress(path.read_bytes())
                self.assertEqual(pincontrol.sha256_bytes(data), meta[name]["raw_sha256"], stem)
            if meta["settings"]["pinned_event_enabled"]:
                self.assertTrue((DATA / f"{stem}.jfr.gz").exists(), stem)
            cases, outside = pincontrol.report_cases(doc, fixture, meta["java_major"],
                                                     meta["settings"]["pinned_event_enabled"], meta["threshold"])
            self.assertEqual(outside, meta["events_outside_cases"], stem)
            for case in pincontrol.CASES:
                self.assertEqual(cases[case]["events"], meta["cases"][case]["events"], (stem, case))
                self.assertEqual(cases[case]["holds"], meta["cases"][case]["holds"], (stem, case))
            p2_doc = json.loads(gzip.decompress((DATA / f"{stem}.p2.print.json.gz").read_bytes()))
            p2_fixture = pincontrol.parse_fixture_output((DATA / f"{stem}.p2.fixture.log").read_text())
            self.assertEqual(pincontrol.sha256_bytes(gzip.decompress((DATA / f"{stem}.p2.print.json.gz").read_bytes())),
                             meta["p2_run"]["recording_print"]["raw_sha256"], stem)
            p2, others, p2_outside = pincontrol.report_p2(p2_doc, p2_fixture, meta["java_major"],
                                                          meta["settings"]["pinned_event_enabled"], meta["threshold"])
            recorded = meta["cases"][pincontrol.P2_CASE]
            for key in ("events", "holds", "probe_delay_ms", "jvm_options", "carriers"):
                self.assertEqual(p2[key], recorded[key], (stem, key))
            self.assertEqual(others, meta["p2_run"]["events_in_other_cases"], stem)
            self.assertEqual(p2_outside, meta["p2_run"]["events_outside_cases"], stem)
            self.assertEqual(p2_fixture["header"]["parallelism_property"], "2", stem)

    def test_monitor_entry_in_both_settings(self):
        # Fails when a committed recording lacks either monitor-entry setting, when the parallelism-2 setting did
        # not run with two carriers and more contenders than carriers, or when the recorded Java 21 and Java 25
        # outcomes differ from the expectation (Java 21: no event and the probe delayed; Java 25: not delayed).
        for stem in self.stems():
            meta, _, _ = self.load(stem)
            default, p2 = meta["cases"]["monitor-entry"], meta["cases"][pincontrol.P2_CASE]
            self.assertEqual(default["jvm_options"], [], stem)
            self.assertEqual(p2["jvm_options"], list(pincontrol.P2_JVM_OPTIONS), stem)
            self.assertEqual(p2["carriers"]["parallelism"], 2, stem)
            self.assertGreater(p2["carriers"]["contenders"], 2, stem)
            for case in (default, p2):
                self.assertEqual(case["holder"], "platform-sleep", stem)
                self.assertEqual(case["probe_delayed"], meta["java_major"] < 24, stem)
                self.assertTrue(case["holds"], stem)
                if meta["java_major"] < 24:
                    self.assertEqual(case["events"], 0, stem)

    def test_java_21_monitor_park_is_seen_and_java_25_is_not(self):
        # Fails when the committed Java 21 recording at the lowered threshold shows no monitor-park events, or the
        # Java 25 one shows any, or class-init events are missing on either.
        by_major = {}
        for stem in self.stems():
            meta, _, _ = self.load(stem)
            if meta["settings"]["pinned_event_enabled"]:
                by_major[meta["java_major"]] = meta
        self.assertGreater(by_major[21]["cases"]["monitor-park"]["events"], 0)
        self.assertEqual(by_major[25]["cases"]["monitor-park"]["events"], 0)
        for major in (21, 25):
            self.assertGreater(by_major[major]["cases"]["class-init"]["events"], 0)

    def test_no_host_or_account_name_or_local_path(self):
        # Fails when a committed recording, its print or log holds the host name, the account name or the home
        # directory (decompressed).
        host = socket.gethostname().lower().encode()
        user = pwd.getpwuid(os.getuid()).pw_name.lower().encode()
        home = str(pathlib.Path.home()).lower().encode()
        files = [p for p in DATA.iterdir() if p.is_file()] + [p for p in FIXTURE.iterdir() if p.is_file()]
        self.assertTrue(files)
        for path in files:
            data = path.read_bytes()
            if data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            if path.suffix == ".jar":
                with zipfile.ZipFile(path) as jar:
                    data = b"".join(jar.read(n) for n in jar.namelist())
            lowered = data.lower()
            for needle in (host, user, home):
                self.assertNotIn(needle, lowered, f"{path.name}")


class FakeDocker:
    """Answers the docker and jfr commands of one attempt; records every command."""

    def __init__(self, tmp, fixture_text=FIXTURE_LINES, start_code=0, doc=None, recording=True,
                 p2_text=FIXTURE_LINES_P2):
        self.tmp = tmp
        self.fixture_text = fixture_text
        self.p2_text = p2_text
        self.java_args = {}
        self.args_override = None
        self.start_code = start_code
        self.doc = doc if doc is not None else document(event("monitor-park-0", T0 + ".1Z"),
                                                        event("class-init-0", T0 + ".5Z"))
        self.recording = recording
        self.calls = []
        self.present = set()
        self.limits = "1000000000 268435456 268435456 512 none\n"

    def __call__(self, command, timeout):
        self.calls.append(list(command))
        if command[:2] == ["docker", "ps"]:
            return 0, "\n".join(sorted(self.present)) + "\n", ""
        if command[:3] == ["docker", "image", "inspect"]:
            return 0, "sha256:" + "a" * 64 + "\n", ""
        if command[:2] == ["docker", "run"]:
            self.present.add(command[command.index("--name") + 1])
            return 0, "", 'openjdk version "21.0.9" 2025-10-21 LTS\nOpenJDK Runtime Environment\n'
        if command[:2] == ["docker", "create"]:
            name = command[command.index("--name") + 1]
            self.present.add(name)
            self.java_args[name] = command[command.index("img:tag") + 1:]
            return 0, "cid\n", ""
        if command[:2] == ["docker", "start"]:
            text = self.p2_text if command[-1].endswith("-p2") else self.fixture_text
            return self.start_code, text, "Picked up JAVA_TOOL_OPTIONS: -Xss512k\n"
        if command[:2] == ["docker", "inspect"] and "HostConfig" in command[3]:
            return 0, self.limits, ""
        if command[:2] == ["docker", "inspect"] and ".Args" in command[3]:
            if self.args_override is not None:
                return 0, json.dumps(self.args_override(command[-1], self.java_args[command[-1]])), ""
            return 0, json.dumps(self.java_args[command[-1]]), ""
        if command[:2] == ["docker", "inspect"]:
            return 0, f"{self.start_code} false\n", ""
        if command[:2] == ["docker", "cp"]:
            if not self.recording:
                return 1, "", "Error: Could not find the file /tmp/frj-pincontrol.jfr"
            pathlib.Path(command[3]).write_bytes(b"FLR\0fake")
            return 0, "", ""
        if command[:3] == ["docker", "rm", "-f"]:
            self.present.discard(command[3])
            return 0, command[3] + "\n", ""
        if command[-1] == "version":
            return 0, "2.1\n", ""
        if "print" in command:
            return 0, json.dumps(self.doc), ""
        raise AssertionError(f"unexpected command {command}")


class AttemptTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(self.tmp))

    def run_main(self, fake, label="pctest-fake", settings=OFF, threshold="1ms"):
        out = self.tmp / label
        argv = ["--image", "img:tag", "--settings", settings, "--threshold", threshold, "--label", label,
                "--out", str(out), "--ledger", str(self.tmp / "ledger.jsonl"), "--lock", str(self.tmp / "lock")]
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = pincontrol.main(argv, capture=fake, jfr=["jfr"])
        run = json.loads((out / "run.json").read_text()) if (out / "run.json").exists() else None
        return code, run, out

    def test_containers_use_the_lab_limits_and_are_removed(self):
        # Fails when a container misses the CPU, memory, swap, network or capability limits, the frj-<label>-
        # name, the read-only jar mount or the image's own java, or when a container is left after the run.
        fake = FakeDocker(self.tmp)
        code, run, out = self.run_main(fake)
        self.assertEqual(code, 0, run and run.get("failure"))
        created = [c for c in fake.calls if c[:2] in (["docker", "run"], ["docker", "create"])]
        self.assertEqual(len(created), 3)
        for command in created:
            text = " ".join(command)
            for flag in ("--cpus 1", "--memory 256m", "--memory-swap 256m", "--network none", "--cap-drop ALL",
                         "--security-opt no-new-privileges", "--entrypoint java"):
                self.assertIn(flag, text)
            self.assertTrue(command[command.index("--name") + 1].startswith("frj-pctest-fake-"))
            self.assertIn("img:tag", command)
        creates = {c[c.index("--name") + 1]: c for c in created if c[1] == "create"}
        self.assertEqual(sorted(creates), ["frj-pctest-fake-fixture", "frj-pctest-fake-fixture-p2"])
        for command in creates.values():
            self.assertTrue(any(a.endswith(",target=/frj/pincontrol.jar,readonly") for a in command))
        # The JVM options reach java only in the parallelism-2 container, ahead of the recording option and the jar.
        default_args = fake.java_args["frj-pctest-fake-fixture"]
        p2_args = fake.java_args["frj-pctest-fake-fixture-p2"]
        self.assertFalse([a for a in default_args if a.startswith("-Djdk.virtualThreadScheduler")])
        self.assertTrue(default_args[0].startswith("-XX:StartFlightRecording:"))
        self.assertEqual(p2_args[:2], ["-Djdk.virtualThreadScheduler.parallelism=2",
                                       "-Djdk.virtualThreadScheduler.maxPoolSize=2"])
        self.assertEqual(p2_args[2:], default_args)
        self.assertEqual(fake.present, set())
        for stem in ("recording", "recording-p2"):
            self.assertTrue((out / f"{stem}.jfr.gz").exists())
            self.assertFalse((out / f"{stem}.jfr").exists())
            self.assertTrue((out / f"{stem}.print.json.gz").exists())
        self.assertTrue((out / "fixture-p2.log").exists())
        result = run["pincontrol"]
        self.assertEqual(result["p2_run"]["container"], "frj-pctest-fake-fixture-p2")
        self.assertTrue(result["p2_run"]["verified_java_args"])
        self.assertTrue(result["verified_java_args"])
        self.assertEqual(result["p2_run"]["fixture_header"]["parallelism_property"], "2")
        self.assertEqual(result["p2_run"]["events_in_other_cases"], {"monitor-park": 1, "class-init": 1})
        self.assertEqual(result["cases"]["monitor-entry-p2"]["carriers"]["contenders"], 4)
        self.assertNotIn("setting", result)

    def test_run_json_structure_for_a_disabled_event(self):
        # Fails when run.json lacks a reported field, or a run with the negative-control file reports a count
        # instead of "not enabled", or applies the threshold.
        code, run, _ = self.run_main(FakeDocker(self.tmp, doc=document()))
        self.assertEqual(code, 0)
        result = run["pincontrol"]
        self.assertEqual(result["verified_limits"], pincontrol.EXPECTED_LIMITS)
        for key in ("image", "image_id", "java_version", "java_major", "settings", "threshold", "threshold_applied",
                    "recording_option", "park_ms", "fixture", "recording", "recording_print", "jfr_tool_version",
                    "cases", "events_outside_cases", "expectations_hold", "limits", "containers", "p2_run"):
            self.assertIn(key, result)
        self.assertEqual(sorted(result["cases"]), sorted(pincontrol.REPORTED_CASES))
        for case in ("monitor-entry", "monitor-entry-p2"):
            entry = result["cases"][case]
            for key in ("setting", "jvm_options", "holder", "hold_ms", "carriers", "probe_delay_ms", "events",
                        "expected", "holds"):
                self.assertIn(key, entry, (case, key))
        for key in ("container", "jvm_options", "verified_limits", "verified_java_args", "fixture_exit",
                    "fixture_header", "recording", "recording_print", "events_in_other_cases",
                    "events_outside_cases"):
            self.assertIn(key, result["p2_run"])
        self.assertEqual(result["p2_run"]["verified_limits"], pincontrol.EXPECTED_LIMITS)
        self.assertEqual(result["image_id"], "sha256:" + "a" * 64)
        self.assertEqual(result["java_major"], 21)
        self.assertEqual(result["settings"]["path"], OFF)
        self.assertEqual(result["settings"]["sha256"], pincontrol.sha256_bytes((REPO / OFF).read_bytes()))
        self.assertFalse(result["settings"]["pinned_event_enabled"])
        self.assertFalse(result["threshold_applied"])
        for case in pincontrol.REPORTED_CASES:
            self.assertEqual(result["cases"][case]["finding"], "not enabled")
        self.assertTrue(result["expectations_hold"])
        self.assertEqual(run["verdict"], "passed")
        self.assertEqual(run["tool"], "pincontrol")
        ledger = [json.loads(line) for line in (self.tmp / "ledger.jsonl").read_text().splitlines()]
        self.assertEqual([r["event"] for r in ledger], ["start", "end"])
        self.assertNotIn(str(REPO), json.dumps(run["pincontrol"]))

    def test_failed_fixture_exits_1_and_still_cleans_up(self):
        # Fails when a fixture that exits non-zero or never prints a case is not exit 1, or a container is left.
        fake = FakeDocker(self.tmp, start_code=3)
        code, run, _ = self.run_main(fake, label="pctest-fail")
        self.assertEqual(code, 1)
        self.assertEqual(run["failure"]["step"], "fixture")
        self.assertEqual(fake.present, set())
        fake = FakeDocker(self.tmp, fixture_text="\n".join(FIXTURE_LINES.splitlines()[:3]))
        code, run, _ = self.run_main(fake, label="pctest-short")
        self.assertEqual(code, 1)
        self.assertEqual(fake.present, set())

    def test_second_run_without_parallelism_2_exits_1(self):
        # Fails when a parallelism-2 run whose fixture did not see the property (header or case line) passes, or
        # when its container is left.
        for text in (FIXTURE_LINES, FIXTURE_LINES_P2.replace('"parallelism":2,', '"parallelism":1,')):
            fake = FakeDocker(self.tmp, p2_text=text)
            label = f"pctest-p2-{abs(hash(text)) % 1000}"
            code, run, _ = self.run_main(fake, label=label)
            self.assertEqual(code, 1)
            self.assertEqual(run["failure"]["step"], "fixture-p2")
            self.assertEqual(fake.present, set())

    def test_container_whose_java_arguments_differ_is_refused(self):
        # Fails when a fixture container whose inspected java arguments lack the setting's JVM options (or carry
        # options of the other setting) is started.
        drops = (("p2", "fixture-p2", lambda name, a: a[2:] if name.endswith("-p2") else a),
                 ("def", "fixture", lambda name, a: a if name.endswith("-p2") else list(pincontrol.P2_JVM_OPTIONS) + a))
        for tag, step, change in drops:
            fake = FakeDocker(self.tmp)
            fake.args_override = change
            code, run, _ = self.run_main(fake, label=f"pctest-args-{tag}")
            self.assertEqual(code, 2, tag)
            self.assertEqual(run["failure"]["step"], step)
            starts = [c[-1] for c in fake.calls if c[:2] == ["docker", "start"]]
            self.assertNotIn(f"frj-pctest-args-{tag}-{step}", starts)
            self.assertEqual(fake.present, set())

    def test_missing_recording_exits_1(self):
        # Fails when a run without a recording file passes.
        fake = FakeDocker(self.tmp, recording=False)
        code, run, _ = self.run_main(fake, label="pctest-norec")
        self.assertEqual(code, 1)
        self.assertEqual(run["failure"]["step"], "recording")
        self.assertEqual(fake.present, set())

    def test_container_without_the_requested_limits_is_refused(self):
        # Fails when a fixture container whose inspected CPU, memory, swap, pids or network differs from the
        # request is started, or when it is not removed.
        for limits in ("2000000000 268435456 268435456 512 none", "1000000000 268435456 268435456 512 bridge",
                       "1000000000 536870912 268435456 512 none", ""):
            fake = FakeDocker(self.tmp)
            fake.limits = limits
            label = f"pctest-limits-{len(fake.calls)}{abs(hash(limits)) % 1000}"
            code, run, _ = self.run_main(fake, label=label)
            self.assertEqual(code, 2, limits)
            self.assertEqual(run["failure"]["step"], "fixture")
            self.assertFalse([c for c in fake.calls if c[:2] == ["docker", "start"]])
            self.assertEqual(fake.present, set())

    def test_existing_containers_are_refused(self):
        # Fails when a run starts although containers with its name prefix already exist.
        fake = FakeDocker(self.tmp)
        fake.present.add("frj-pctest-busy-fixture")
        code, run, _ = self.run_main(fake, label="pctest-busy")
        self.assertEqual(code, 2)
        self.assertEqual(run["failure"]["step"], "preflight")
        self.assertFalse([c for c in fake.calls if c[:2] == ["docker", "create"]])


if __name__ == "__main__":
    unittest.main()
