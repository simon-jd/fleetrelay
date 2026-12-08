"""P5-15 items 5a and 5b: any committed JFR settings file per service (path and SHA-256 rules, the recording made from
it, the events the host-side print reads and counts) and heap and metaspace after GC (jdk.GCHeapSummary "After GC",
jdk.MetaspaceSummary) on fixtures that java/perf/tests/data/jvmrec/generate_heap.py produced with JDK 25 for Serial,
G1 and generational ZGC. Invariant I1: a run without a settings file and parse_jfr without enabled events behave as
P5-1's."""
import gzip
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

import scriptload

jvmrec = scriptload.load("jvmrec", os.path.join(scriptload.PERF, "jvmrec.py"))
perfkit = scriptload.perfkit
DATA = pathlib.Path(scriptload.TESTS) / "data" / "jvmrec"
PINNED = "java/perf/tests/data/jvmrec/pinned.jfc"
JFC = """<?xml version="1.0" encoding="UTF-8"?>
<configuration version="2.0">
  <event name="jdk.ObjectAllocationSample"><setting name="enabled">true</setting></event>
</configuration>
"""


def document(name):
    return json.loads(gzip.decompress((DATA / name).read_bytes()))


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class SettingsFileTest(unittest.TestCase):
    def setUp(self):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        _git(self.root, "init", "-q")
        (self.root / "conf").mkdir()
        (self.root / "conf" / "tracked.jfc").write_text(JFC)
        (self.root / "conf" / "new.jfc").write_text(JFC)
        (self.root / "conf" / "ignored.jfc").write_text(JFC)
        (self.root / "conf" / "control.jfc").write_text(JFC.replace('<setting name="enabled">',
                                                                    '<setting name="enabled" control="x">'))
        (self.root / ".gitignore").write_text("conf/ignored.jfc\n")
        _git(self.root, "add", "conf/tracked.jfc", ".gitignore")
        os.symlink(self.root / "conf" / "tracked.jfc", self.root / "conf" / "link.jfc")
        self.outside = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.outside)
        (self.outside / "x.jfc").write_text(JFC)

    def test_tracked_and_new_files_accepted(self):
        digest = hashlib.sha256(JFC.encode()).hexdigest()
        self.assertEqual(jvmrec.check_settings_file("conf/tracked.jfc", root=self.root),
                         {"path": "conf/tracked.jfc", "sha256": digest})
        # A package's own file before its commit (untracked, not ignored) is a file of the repository too.
        self.assertEqual(jvmrec.check_settings_file("conf/new.jfc", root=self.root)["sha256"], digest)

    def test_refused_paths(self):
        # Negative controls of item 5a: outside the repository, ignored by git, and the other path rules.
        cases = {"conf/ignored.jfc": "not a file of the repository",
                 str(self.outside / "x.jfc"): "not repository-relative",
                 "../" + self.outside.name + "/x.jfc": "leaves the repository",
                 "conf/link.jfc": "symbolic link",
                 "conf/missing.jfc": "does not exist",
                 "conf": "not a regular file",
                 "conf/a,b.jfc": "a comma",
                 "conf/a b.jfc": "white space",
                 "": "empty",
                 "~/x.jfc": "not repository-relative"}
        for path, reason in cases.items():
            with self.assertRaises(ValueError, msg=path) as raised:
                jvmrec.check_settings_file(path, root=self.root)
            self.assertIn(reason, str(raised.exception), path)
        with self.assertRaises(ValueError) as raised:
            jvmrec.check_settings_file("conf/control.jfc", root=self.root)
        self.assertIn("uses a control", str(raised.exception))

    def test_repository_file(self):
        found = jvmrec.check_settings_file(PINNED)
        self.assertEqual(found["sha256"], hashlib.sha256((jvmrec.REPO_ROOT / PINNED).read_bytes()).hexdigest())


class EventsTest(unittest.TestCase):
    def test_print_events_follow_the_recording(self):
        appended = jvmrec.options_text(["jfr"], settings=str(jvmrec.REPO_ROOT / PINNED))
        self.assertEqual(set(jvmrec.print_events(appended)), set(jvmrec.enabled_events(jvmrec.REPO_ROOT / PINNED)))
        native = jvmrec.options_text(["jfr", "nmt", "native"])
        self.assertEqual(set(jvmrec.print_events(native)),
                         set(jvmrec.DEFAULT_PRINT_EVENTS + jvmrec.NATIVE_EVENTS + jvmrec.HEAP_EVENTS))
        self.assertEqual(jvmrec.print_events(None), jvmrec.DEFAULT_PRINT_EVENTS)
        self.assertEqual(jvmrec.print_events("-Xss512k", settings=jvmrec.NATIVE_SETTINGS)[:3], jvmrec.NATIVE_EVENTS)

    def test_parse_jfr_without_enabled_is_p51s(self):
        # I1: P5-1's summary keys, nothing added.
        parsed = jvmrec.parse_jfr(document("live-chunk.print.json.gz"))
        self.assertEqual(sorted(parsed), ["garbage_collections", "gc_phase_pause_ms", "threads",
                                          "virtual_thread_pinned"])

    def test_enabled_events_are_counted(self):
        doc = document("live-chunk.print.json.gz")
        doc["recording"]["events"].append({"type": "jdk.ObjectAllocationSample", "values": {}})
        enabled = list(jvmrec.DEFAULT_PRINT_EVENTS) + ["jdk.ObjectAllocationSample", "jdk.SocketRead"]
        parsed = jvmrec.parse_jfr(doc, enabled=enabled)
        self.assertEqual(parsed["event_counts"], {"jdk.ObjectAllocationSample": 1, "jdk.SocketRead": 0})
        self.assertEqual(parsed["threads"], jvmrec.parse_jfr(document("live-chunk.print.json.gz"))["threads"])


class HeapTest(unittest.TestCase):
    def test_every_collector_emits_both(self):
        for name in ("serial", "g1", "zgc"):
            events = document(f"heap-{name}.print.json.gz")["recording"]["events"]
            after = [e for e in events if e["type"] == "jdk.GCHeapSummary" and e["values"]["when"] == "After GC"]
            found = jvmrec.heap_summary(events)
            for key in ("heap_after_gc", "metaspace"):
                self.assertIsInstance(found[key], dict, (name, key))
                figures = found[key]["recording"]["figures"]
                self.assertEqual(figures["count"], len(after), (name, key))
                self.assertLessEqual(figures["min"], figures["median"])
                self.assertLessEqual(figures["median"], figures["max"])
            series = found["heap_after_gc"]["recording"]["series"]
            self.assertEqual([p["used"] for p in series], [e["values"]["heapUsed"] for e in after])
            self.assertTrue(all(p["committed"] >= p["used"] for p in series))
            # The fixture retains about 2 MiB more after each System.gc(): the last heap after GC is the largest.
            self.assertGreater(series[-1]["used"], series[0]["used"])

    def test_before_gc_events_are_not_counted(self):
        events = document("heap-g1.print.json.gz")["recording"]["events"]
        before_only = [e for e in events if e["values"].get("when") == "Before GC"]
        found = jvmrec.heap_summary(before_only)
        self.assertEqual(found["heap_after_gc"]["recording"]["figures"]["count"], 0)
        self.assertIsNone(found["heap_after_gc"]["recording"]["figures"]["median"])

    def test_windows(self):
        events = document("heap-serial.print.json.gz")["recording"]["events"]
        series = jvmrec.heap_summary(events)["heap_after_gc"]["recording"]["series"]
        middle = series[len(series) // 2]["time"]
        found = jvmrec.heap_summary(events, windows={"early": (None, middle), "late": (middle, None)})
        early, late = (found["heap_after_gc"][w]["figures"]["count"] for w in ("early", "late"))
        self.assertEqual(early + late, len(series))
        self.assertEqual(late, len(series) - len(series) // 2)

    def test_not_emitted_is_never_zero(self):
        # A recording that enables the heap events but holds none reports "not emitted".
        parsed = jvmrec.parse_jfr(document("native.print.json.gz"), enabled=list(jvmrec.HEAP_EVENTS))
        self.assertEqual(parsed["heap_after_gc"], jvmrec.NOT_EMITTED)
        self.assertEqual(parsed["metaspace"], jvmrec.NOT_EMITTED)
        self.assertEqual(parsed["event_counts"], {})
        parsed = jvmrec.parse_jfr(document("heap-zgc.print.json.gz"), enabled=list(jvmrec.HEAP_EVENTS))
        self.assertGreater(parsed["heap_after_gc"]["recording"]["figures"]["count"], 0)


class PerfkitSettingsTest(unittest.TestCase):
    def _appended(self, path=PINNED):
        return {"gateway-a": jvmrec.options_text(["jfr"], settings=str(jvmrec.REPO_ROOT / path))}

    def test_override_records_path_and_digest(self):
        entry = jvmrec.check_settings_file(PINNED)
        made = perfkit.make_override(java_opts_append=self._appended(), image_set="java", kind="java-only",
                                     jvm_settings={"gateway-a": entry},
                                     image_envs={"gateway-a": ["JAVA_TOOL_OPTIONS=-Xss512k"]})
        self.assertEqual(made["parameters"]["jvm_settings"], {"gateway-a": entry})
        # Without the option nothing is recorded (I1).
        made = perfkit.make_override(java_opts_append=self._appended(), image_set="java", kind="java-only",
                                     image_envs={"gateway-a": ["JAVA_TOOL_OPTIONS=-Xss512k"]})
        self.assertNotIn("jvm_settings", made["parameters"])

    def test_refusals(self):
        entry = jvmrec.check_settings_file(PINNED)
        wrong = dict(entry, sha256="0" * 64)
        with self.assertRaises(perfkit.SetupError) as raised:
            perfkit.check_jvm_settings({"gateway-a": wrong}, self._appended())
        self.assertIn("SHA-256", str(raised.exception))
        # The recording was made from P5-1's default file, not the file named.
        default = {"gateway-a": jvmrec.options_text(["jfr"])}
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_jvm_settings({"gateway-a": entry}, default)
        # No jfr record on that service.
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_jvm_settings({"gateway-a": entry}, {"gateway-a": "-Xss512k"})
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_jvm_settings({"gateway-a": {"path": PINNED}}, self._appended())
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_jvm_settings({"gateway-a": dict(entry, path="build/x.jfc")}, self._appended())

    def test_pair_differing_in_settings_is_refused(self):
        # I2: jvm_settings is an override both halves carry equal; it is never a variant key.
        prereg = {"kind": "java-only", "variant_key": "java_opts_append.gateway-b",
                  "variants": {"A": "-Da=1", "B": "-Da=2"}}

        def run(letter, digest):
            return {"kind": "java-only", "variant": letter, "image_set": "java", "images": "i.json",
                    "device_side": "go", "parameters": {},
                    "overrides": {"java_opts_append": {"gateway-b": prereg["variants"][letter]},
                                  "jvm_settings": {"gateway-a": {"path": PINNED, "sha256": digest}}}}
        perfkit.check_pair(run("A", "1" * 64), run("B", "1" * 64), prereg)
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.check_pair(run("A", "1" * 64), run("B", "2" * 64), prereg)
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_variant_key("jvm_settings")

    def test_prereg_compares_the_digest(self):
        entry = jvmrec.check_settings_file(PINNED)
        prereg = {"fingerprint": "f", "image_ids": {}, "cpusets": {}, "limits": {}, "parameters": {},
                  "overrides": {"java_opts_append": self._appended(), "jvm_settings": {"gateway-a": entry}}}
        run = json.loads(json.dumps(prereg))
        perfkit._check_prereg_values(prereg, run)
        run["overrides"]["jvm_settings"]["gateway-a"]["sha256"] = "1" * 64
        with self.assertRaises(perfkit.CheckFailed):
            perfkit._check_prereg_values(prereg, run)


if __name__ == "__main__":
    unittest.main()
