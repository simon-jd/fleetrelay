"""P5-15 scope 5: native memory under load (jvmrec record "native": jdk.NativeMemoryUsage, jdk.NativeMemoryUsageTotal,
jdk.DirectBufferStatistics from the committed java/perf/jvmrec-native.jfc with a preregistered period). The options,
the refusal without native memory tracking, the collector reading the shared recording, and the parser on fixtures
that java/perf/tests/data/jvmrec/generate_native.py produced with JDK 25."""
import gzip
import json
import os
import pathlib
import shutil
import tempfile
import unittest

import scriptload
import test_jvmrec_collect as collect_fakes

jvmrec = scriptload.load("jvmrec", os.path.join(scriptload.PERF, "jvmrec.py"))
perfkit = scriptload.perfkit
DATA = pathlib.Path(scriptload.TESTS) / "data" / "jvmrec"
MIB = 1024 * 1024


def native_document():
    return json.loads(gzip.decompress((DATA / "native.print.json.gz").read_bytes()))


def native_chunk():
    return gzip.decompress((DATA / "native-chunk.jfr.gz").read_bytes())


def recording_token(tokens):
    return next(t for t in tokens if t.startswith("-XX:StartFlightRecording:"))


class OptionsTest(unittest.TestCase):
    def test_native_with_nmt(self):
        tokens = jvmrec.options_for(["nmt", "native"])
        token = recording_token(tokens)
        self.assertTrue(token.startswith("-XX:StartFlightRecording:name=frj,settings=none,maxsize=16m,"))
        for event in jvmrec.NATIVE_EVENTS:
            self.assertIn(f"+{event}#enabled=true", token)
            self.assertIn(f"+{event}#period=1s", token)
        self.assertNotIn("jdk.GCPhasePause", token)
        for option in jvmrec.NMT_OPTIONS:
            self.assertIn(option, tokens)
        self.assertEqual(jvmrec.bounds(["nmt", "native"]), {"jfr": 16 * MIB})

    def test_native_and_jfr_share_one_recording(self):
        tokens = jvmrec.options_for(["gc", "jfr", "nmt", "native"], native_period_s=5)
        recordings = [t for t in tokens if t.startswith("-XX:StartFlightRecording:")]
        self.assertEqual(len(recordings), 1)
        self.assertEqual(sum(t.startswith("-XX:FlightRecorderOptions:") for t in tokens), 1)
        self.assertIn("+jdk.GCPhasePause#enabled=true", recordings[0])
        self.assertIn("+jdk.NativeMemoryUsage#period=5s", recordings[0])
        self.assertIn("+jdk.JavaThreadStatistics#period=1s", recordings[0])

    def test_jfr_nmt_options_are_unchanged(self):
        # I1: the P5-1 record options keep their exact tokens.
        self.assertEqual(jvmrec.options_for(["gc", "jfr", "nmt"]),
                         jvmrec.options_for(["nmt", "jfr", "gc"]))
        token = recording_token(jvmrec.options_for(["jfr"]))
        self.assertTrue(token.endswith(",+jdk.JavaThreadStatistics#enabled=true,+jdk.JavaThreadStatistics#period=1s"))

    def test_native_without_nmt_refused(self):
        # Negative control of the self-test: the NMT events requested without NMT are refused.
        for kinds in (["native"], ["jfr", "native"], ["gc", "native"]):
            with self.assertRaises(ValueError) as raised:
                jvmrec.options_for(kinds)
            self.assertIn("needs record nmt", str(raised.exception))

    def test_settings_asking_for_nmt_events_without_nmt_refused(self):
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        settings = tmp / "mine.jfc"
        settings.write_text('<configuration><event name="jdk.NativeMemoryUsageTotal">'
                            '<setting name="enabled">true</setting><setting name="period">1s</setting>'
                            '</event></configuration>')
        with self.assertRaises(ValueError):
            jvmrec.options_for(["jfr"], settings=settings)
        self.assertTrue(jvmrec.options_for(["jfr", "nmt"], settings=settings))
        with self.assertRaises(ValueError) as raised:
            jvmrec.options_for(["jfr", "nmt", "native"], settings=settings)
        self.assertIn("twice", str(raised.exception))

    def test_period_range(self):
        for period in (1, 60):
            self.assertIn(f"#period={period}s", recording_token(jvmrec.options_for(["nmt", "native"],
                                                                                   native_period_s=period)))
        for period in (0, 61, True, 1.5, "1"):
            with self.assertRaises(ValueError):
                jvmrec.options_for(["nmt", "native"], native_period_s=period)

    def test_committed_settings_file(self):
        found = jvmrec.native_settings()
        # Item 5b: the native-memory cell's settings file enables the heap events too.
        self.assertEqual({event for event, _key, _value in found}, set(jvmrec.NATIVE_EVENTS + jvmrec.HEAP_EVENTS))
        self.assertTrue(all(value == "1s" for _event, key, value in found if key == "period"))


class BoundsTest(unittest.TestCase):
    def test_native_only_recording_has_its_size_bound(self):
        # P5-1's bounds_for reads the recording's maxsize: a recording of the native record alone has one too.
        self.assertEqual(jvmrec.bounds_for(jvmrec.options_text(["nmt", "native"], jfr_maxsize_mib=8)),
                         {"jfr": 8 * MIB})
        self.assertEqual(jvmrec.bounds_for(jvmrec.options_text(["nmt", "native"])), {"jfr": 16 * MIB})
        self.assertEqual(jvmrec.bounds_for(jvmrec.options_text(["gc", "jfr"])),
                         jvmrec.bounds(["gc", "jfr"]))


class RequestedTest(unittest.TestCase):
    def test_round_trip(self):
        for kinds in (["nmt", "native"], ["jfr", "nmt", "native"], ["gc", "jfr", "nmt", "native"],
                      ["gc", "nmt", "native"]):
            text = jvmrec.options_text(kinds)
            self.assertEqual(jvmrec.requested("-Dfrj.x=1 " + text), kinds)
            self.assertEqual(jvmrec.plan_for({"gateway-a": text}), {"gateway-a": kinds})

    def test_hand_written_native_events_without_tracking_refused(self):
        token = recording_token(jvmrec.options_for(["nmt", "native"]))
        with self.assertRaises(ValueError):
            jvmrec.requested(token)
        with self.assertRaises(ValueError):
            jvmrec.requested(token + " -XX:NativeMemoryTracking=off")
        self.assertEqual(jvmrec.requested(token + " -XX:NativeMemoryTracking=summary"), ["native"])
        direct_only = "-XX:StartFlightRecording:name=frj,settings=none,+jdk.DirectBufferStatistics#enabled=true"
        self.assertEqual(jvmrec.requested(direct_only), ["native"])
        with self.assertRaises(ValueError):
            jvmrec.plan_for({"control-api": token})

    def test_perfkit_refuses_before_the_attempt(self):
        token = recording_token(jvmrec.options_for(["nmt", "native"]))
        with self.assertRaises(perfkit.SetupError):
            perfkit.jvm_record_plan({"java_opts_append": {"gateway-a": token}})
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root)
        saved = perfkit.labkit.Attempt
        perfkit.labkit.Attempt = lambda *a, **k: (_ for _ in ()).throw(AssertionError("attempt started"))
        try:
            with self.assertRaises(perfkit.SetupError):
                perfkit.run_measurement("lab-p515-native", side="java", kind="java-only", root=root,
                                        images=str(root / "images.json"),
                                        override_kwargs={"java_opts_append": {"gateway-a": token}},
                                        env={"FRJ_LAB_LEDGER": str(root / "ledger.jsonl")})
        finally:
            perfkit.labkit.Attempt = saved


class CollectTest(unittest.TestCase):
    def test_native_only_plan_reads_the_recording_and_the_exit_summary(self):
        out = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, out)
        docker = collect_fakes.Docker(jfr=native_chunk(), gc=b"")
        containers = {"gateway-a": {"container_id": "cid-gw", "name": "frj-x-gateway-a-1"}}
        entries = jvmrec.collect(out, {"gateway-a": ["nmt", "native"]}, containers, run=docker)
        entry = entries["gateway-a"]
        self.assertEqual(entry["records"], ["nmt", "native"])
        self.assertEqual(entry["jfr"]["file"], "gateway-a.jfr.gz")
        self.assertTrue(entry["jfr"]["sealed"])
        self.assertEqual(entry["bounds"], {"jfr": 16 * MIB})
        self.assertIn("nmt", entry)
        self.assertTrue((out / "gateway-a.jfr.gz").exists())
        self.assertFalse(any(c[3:4] == ["cat"] and c[4] == jvmrec.GC_LOG for c in docker.calls))


class ParseTest(unittest.TestCase):
    def test_fixture_series(self):
        # The fixture program holds 16 MiB of ByteBuffer.allocateDirect buffers, then 24 MiB of
        # Unsafe.allocateMemory: both land in NMT's Other category; only the first is in the direct-buffer pool.
        result = jvmrec.parse_native(native_document())
        self.assertEqual(result["samples"]["jdk.NativeMemoryUsageTotal"], 4)
        self.assertEqual(result["samples"]["jdk.DirectBufferStatistics"], 4)
        self.assertEqual(result["samples"]["jdk.NativeMemoryUsage"], 4 * len(result["categories"]))
        for name in ("Java Heap", "Class", "Metaspace", "Thread", "Thread Stack", "Code", "GC", "Other"):
            self.assertIn(name, result["categories"])
        other = result["summary"]["categories"]["Other"]["committed"]
        self.assertGreaterEqual(other["last"] - other["first"], 40 * MIB)
        self.assertLess(other["last"] - other["first"], 41 * MIB)
        direct = result["summary"]["direct_buffers"]
        self.assertEqual(direct["count"]["last"], 4)
        self.assertEqual(direct["memory_used"]["last"], 16 * MIB)
        self.assertEqual(direct["total_capacity"]["last"], 16 * MIB)
        self.assertEqual(result["summary"]["categories"]["Java Heap"]["committed"]["max"], 64 * MIB)
        offsets = [p["offset_s"] for p in result["total"]]
        self.assertEqual(offsets, sorted(offsets))
        self.assertEqual(offsets[0], 0.0)
        self.assertTrue(result["first_time"].endswith("Z"))
        total = result["summary"]["total"]["committed"]
        self.assertGreater(total["last"], total["first"])

    def test_bad_documents(self):
        with self.assertRaises(ValueError):
            jvmrec.parse_native({"events": []})
        bad = {"recording": {"events": [{"type": "jdk.NativeMemoryUsageTotal",
                                         "values": {"startTime": "2026-12-07T10:00:00Z", "reserved": "1"}}]}}
        with self.assertRaises(ValueError):
            jvmrec.parse_native(bad)
        empty = jvmrec.parse_native({"recording": {"events": []}})
        self.assertEqual(empty["total"], [])
        self.assertIsNone(empty["first_time"])
        self.assertIsNone(empty["summary"]["total"]["committed"])

    def test_the_build_jdk_reads_the_native_chunk(self):
        # Fails when the sealed live chunk is not readable by the build JDK's jfr print, or reads differently from
        # the committed output.
        sealed, was_sealed = jvmrec.seal_chunk(native_chunk())
        self.assertTrue(was_sealed)
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        (tmp / "sealed.jfr").write_bytes(sealed)
        document, version = jvmrec.jfr_print(tmp / "sealed.jfr", events=jvmrec.NATIVE_EVENTS)
        self.assertRegex(version, r"^\d+")
        self.assertEqual(jvmrec.parse_native(document), jvmrec.parse_native(native_document()))


if __name__ == "__main__":
    unittest.main()
