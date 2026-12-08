"""P5-15 AM5.1: the class-load JVM record (java/perf/classload.py). The option token and its tag set by Java feature,
the token parser and /tmp bound, the read-out helpers, and the parser on fixture logs that
java/perf/tests/data/classload/generate.py recorded in containers of eclipse-temurin:25-jre and :21-jre (plain, a
CDS dynamic archive, an AOT cache; Java 21 without the aot tag; a malformed line and an application class from an
unexpected source derived from the CDS log)."""
import contextlib
import gzip
import hashlib
import io
import json
import os
import pathlib
import tempfile
import unittest

import scriptload

classload = scriptload.load("classload", os.path.join(scriptload.PERF, "classload.py"))
DATA = pathlib.Path(scriptload.TESTS) / "data" / "classload"
INDEX = [line for line in (DATA / "app-classes.txt").read_text().splitlines() if line]
APP_CLASSES = 4


def log(name):
    return gzip.decompress((DATA / f"{name}.log.gz").read_bytes()).decode()


def summary(name, index=INDEX):
    return classload.summarize(log(name), index)


class FixtureFilesTest(unittest.TestCase):
    def test_digests_match_fixture_json(self):
        manifest = json.loads((DATA / "fixture.json").read_text())
        for name, digest in manifest["files"].items():
            self.assertEqual(hashlib.sha256((DATA / name).read_bytes()).hexdigest(), digest, name)
        for name, digest in manifest["sources"].items():
            self.assertEqual(hashlib.sha256((DATA / name).read_bytes()).hexdigest(), digest, name)
        self.assertEqual(set(manifest["files"]) | {"fixture.json", "generate.py"} | {"src"},
                         {p.name for p in DATA.iterdir() if p.name != "__pycache__"})

    def test_fixture_runs_used_the_module_options(self):
        manifest = json.loads((DATA / "fixture.json").read_text())
        for name, row in manifest["scenarios"].items():
            feature = 25 if row["image_key"] == "25" else 21
            if name == "j21-aot-tag":
                self.assertNotEqual(row["exit_code"], 0)
                self.assertEqual(row["tags"], classload.AOT_TAGS)
                continue
            self.assertEqual(row["exit_code"], 0, name)
            self.assertEqual(row["tags"], classload.tag_set(feature), name)
            self.assertIn(classload.options(feature, log="/out/classload.log")[0], row["argv"], name)
        self.assertTrue(manifest["images"]["25"]["java_version"].startswith('openjdk version "25'))
        self.assertTrue(manifest["images"]["21"]["java_version"].startswith('openjdk version "21'))

    def test_java_21_refuses_the_aot_tag(self):
        text = (DATA / "j21-aot-tag.txt").read_text()
        self.assertIn("Invalid tag 'aot' in log selection", text)
        self.assertIn("Could not create the Java Virtual Machine", text)


class OptionsTest(unittest.TestCase):
    def test_tag_set_by_feature(self):
        self.assertEqual(classload.tag_set(21), "class+load=info,cds=info")
        self.assertEqual(classload.tag_set(23), "class+load=info,cds=info")
        self.assertEqual(classload.tag_set(24), "class+load=info,cds=info,aot=info")
        self.assertEqual(classload.tag_set(25), "class+load=info,cds=info,aot=info")

    def test_tag_set_for_a_run_needs_every_image_at_24(self):
        self.assertEqual(classload.tag_set_for([25, 25, 25]), classload.AOT_TAGS)
        self.assertEqual(classload.tag_set_for([25, 21, 25]), classload.BASE_TAGS)
        self.assertEqual(classload.tag_set_for({24}), classload.AOT_TAGS)
        with self.assertRaisesRegex(ValueError, "no Java feature"):
            classload.tag_set_for([])

    def test_bad_features_refused(self):
        for bad in (None, "25", 25.0, True, 16, 0):
            with self.assertRaises(ValueError, msg=repr(bad)):
                classload.tag_set(bad)

    def test_option_token(self):
        self.assertEqual(classload.options(25), [
            "-Xlog:class+load=info,cds=info,aot=info:file=/tmp/frj-classload.log:uptime,level,tags"
            ":filecount=1,filesize=8m"])
        self.assertEqual(classload.options([21, 25]), [
            "-Xlog:class+load=info,cds=info:file=/tmp/frj-classload.log:uptime,level,tags:filecount=1,filesize=8m"])
        self.assertTrue(classload.options(21, filecount=2, filesize_mib=4)[0].endswith(":filecount=2,filesize=4m"))
        for bad in ({"filecount": 0}, {"filesize_mib": 65}, {"filecount": True}, {"filesize_mib": "8"}):
            with self.assertRaises(ValueError, msg=repr(bad)):
                classload.options(25, **bad)

    def test_parse_token_round_trip(self):
        for feature in (21, 25):
            token = classload.options(feature, filecount=3, filesize_mib=2)[0]
            self.assertEqual(classload.parse_token(token), {"tags": classload.tag_set(feature), "filecount": 3,
                                                            "filesize_mib": 2})
        self.assertIsNone(classload.parse_token("-Xlog:gc*=info:file=/tmp/frj-gc.log:utctime:filecount=2,filesize=4m"))
        self.assertIsNone(classload.parse_token(classload.options(25)[0].replace("/tmp/frj-classload.log", "/tmp/x")))
        self.assertIsNone(classload.parse_token(classload.options(25)[0].replace("cds=info", "cds=debug")))

    def test_bound(self):
        self.assertEqual(classload.bound_bytes(), 16 * 1024 * 1024)
        self.assertEqual(classload.bound_bytes(2, 4), 12 * 1024 * 1024)

    def test_feature_from_version(self):
        self.assertEqual(classload.feature_from_version("jdk-25.0.5.1+2"), 25)
        self.assertEqual(classload.feature_from_version("jdk-21.0.9+10"), 21)
        self.assertEqual(classload.feature_from_version('openjdk version "21.0.13.1" 2026-11-17 LTS'), 21)
        self.assertEqual(classload.feature_from_version("25"), 25)
        with self.assertRaises(ValueError):
            classload.feature_from_version("temurin")


class ReadOutTest(unittest.TestCase):
    def test_files_script_lists_the_log_and_rotations(self):
        script = classload.files_script()
        self.assertIn("/tmp/frj-classload.log /tmp/frj-classload.log.*", script)
        self.assertTrue(script.endswith("true"))

    def test_rotated_files_first(self):
        files = [("/tmp/frj-classload.log", "c"), ("/tmp/frj-classload.log.0", "b"), ("/tmp/frj-classload.log.1", "a")]
        self.assertEqual([t for _p, t in classload.order_files(files)], ["a", "b", "c"])

    def test_start_present_or_lost(self):
        self.assertTrue(classload.has_start(log("j25-plain")))
        text = "".join(line + "\n" for line in log("j25-plain").splitlines() if " java.lang.Object source" not in line)
        self.assertFalse(classload.has_start(text))
        self.assertIn("lost its start", classload.summarize(text, INDEX)["errors"][-1]["reason"])


class ParserTest(unittest.TestCase):
    def test_plain_java_25(self):
        s = summary("j25-plain")
        self.assertEqual(s["errors"], [])
        self.assertFalse(s["app_archive_mapped"])
        self.assertIs(s["aot_linked_classes"], False)
        self.assertEqual([(a["path"], a["layer"], a["mapped"], a["jdk_default"]) for a in s["archives"]],
                         [("/opt/java/openjdk/lib/server/classes.jsa", "static", True, True)])
        self.assertEqual((s["app"]["total"], s["app"]["archived"], s["app"]["ratio"]), (APP_CLASSES, 0, "0.000000"))
        self.assertEqual(s["sources"]["app_jar"], APP_CLASSES)
        self.assertEqual(sum(s["sources"].values()), s["classes"])
        self.assertGreater(s["sources"]["archive"], 500)   # the JDK's own classes from its default archive

    def test_cds_java_25(self):
        s = summary("j25-cds")
        self.assertEqual(s["errors"], [])
        self.assertTrue(s["app_archive_mapped"])
        self.assertEqual([(a["path"], a["layer"], a["mapped"], a["jdk_default"]) for a in s["archives"]],
                         [("/opt/java/openjdk/lib/server/classes.jsa", "static", True, True),
                          ("/app/cache/app.jsa", "dynamic", True, False)])
        self.assertEqual((s["app"]["total"], s["app"]["archived"], s["app"]["ratio"]), (APP_CLASSES, APP_CLASSES,
                                                                                        "1.000000"))
        self.assertEqual((s["app"]["fr_total"], s["app"]["fr_archived"], s["app"]["fr_ratio"]), (3, 3, "1.000000"))
        self.assertEqual(s["sources"]["app_jar"], 0)

    def test_aot_java_25(self):
        s = summary("j25-aot")
        self.assertEqual(s["errors"], [])
        self.assertTrue(s["app_archive_mapped"])
        self.assertIs(s["aot_linked_classes"], True)
        self.assertEqual([(a["path"], a["tag"], a["layer"], a["mapped"]) for a in s["archives"]],
                         [("/app/cache/app.aot", "aot", "static", True)])
        self.assertEqual((s["app"]["total"], s["app"]["archived"]), (APP_CLASSES, APP_CLASSES))

    def test_java_21_without_the_aot_tag(self):
        plain, cds = summary("j21-plain"), summary("j21-cds")
        self.assertEqual(plain["errors"] + cds["errors"], [])
        self.assertIsNone(plain["aot_linked_classes"])
        self.assertFalse(plain["app_archive_mapped"])
        self.assertTrue(cds["app_archive_mapped"])
        self.assertEqual([a["path"] for a in cds["archives"] if a["mapped"]],
                         ["/opt/java/openjdk/lib/server/classes.jsa", "/app/cache/app.jsa"])
        self.assertEqual((plain["app"]["archived"], cds["app"]["archived"]), (0, APP_CLASSES))
        self.assertFalse(any("[aot" in line for line in log("j21-cds").splitlines()))

    def test_without_an_index(self):
        s = summary("j25-cds", index=None)
        self.assertIsNone(s["app"])
        self.assertEqual(s["errors"], [])
        self.assertTrue(s["app_archive_mapped"])

    def test_generated_and_jdk_classes(self):
        s = summary("j25-plain")
        self.assertGreater(s["app"]["generated_total"], 0)    # lambdas, the dynamic proxy, LambdaForms
        self.assertEqual(s["app"]["total"] + s["app"]["generated_total"] + s["app"]["jdk_total"], s["classes"])
        self.assertEqual(classload.classify("jdk.proxy1.$Proxy0", "__dynamic_proxy__", set()), "generated")
        self.assertEqual(classload.classify("a.B$$Lambda/0x01", "a.B", set()), "generated")
        self.assertEqual(classload.classify("java.util.HashMap", "jrt:/java.base", set()), "jdk")
        self.assertEqual(classload.classify("a.B", "file:/app/app.jar", {"a.B"}), "app")

    def test_malformed_line_reported_not_dropped(self):
        s = summary("malformed")
        self.assertEqual(len(s["errors"]), 1)
        self.assertEqual(s["errors"][0]["reason"], "class,load line not understood")
        self.assertIn("dev.fleetrelay.fixture.Helper", s["errors"][0]["text"])
        self.assertGreater(s["errors"][0]["line"], 0)
        self.assertEqual(s["app"]["total"], APP_CLASSES - 1)

    def test_application_class_from_an_unexpected_source(self):
        s = summary("unexpected-source")
        self.assertEqual([e["reason"] for e in s["errors"]],
                         ["application class org.example.fixturelib.FixtureLib from file:/opt/other/fixture-lib.jar"])
        self.assertEqual((s["app"]["total"], s["app"]["archived"]), (APP_CLASSES, APP_CLASSES - 1))

    def test_class_from_app_not_in_the_index(self):
        s = summary("j25-plain", index=[n for n in INDEX if n != "dev.fleetrelay.fixture.Helper"])
        self.assertEqual([e["reason"] for e in s["errors"]],
                         ["dev.fleetrelay.fixture.Helper loaded from file:/app/app.jar is not in the class index"])

    def test_no_application_class(self):
        s = summary("j25-plain", index=["not.Loaded"])
        reasons = [e["reason"] for e in s["errors"]]
        self.assertIn("no application class loaded", reasons)
        self.assertIsNone(s["app"]["ratio"])

    def test_error_count_bounded(self):
        text = log("j25-plain") + "[1.0s][info][class,load] broken\n" * 80
        self.assertEqual(len(classload.summarize(text, INDEX)["errors"]), classload.MAX_ERRORS)

    def test_archive_opened_but_not_mapped(self):
        text = "\n".join(line for line in log("j25-cds").splitlines() if "Mapped dynamic region" not in line)
        text += "\n[0.003s][info][cds] Unable to use shared archive: the dynamic archive's base differs\n"
        s = classload.summarize(text, INDEX)
        dynamic = [a for a in s["archives"] if a["layer"] == "dynamic"][0]
        self.assertFalse(dynamic["mapped"])
        self.assertFalse(s["app_archive_mapped"])
        self.assertEqual(len(dynamic["unusable"]), 1)

    def test_index_file_gzip_or_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain = pathlib.Path(tmp) / "index.txt"
            plain.write_text("".join(n + "\n" for n in INDEX))
            packed = pathlib.Path(tmp) / "index.txt.gz"
            packed.write_bytes(gzip.compress(plain.read_bytes(), mtime=0))
            self.assertEqual(classload.read_index(plain), INDEX)
            self.assertEqual(classload.read_index(packed), INDEX)


class CommandLineTest(unittest.TestCase):
    def run_main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = classload.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_summary_exit_codes(self):
        code, out, _ = self.run_main(["summary", str(DATA / "j25-aot.log.gz"), "--index",
                                      str(DATA / "app-classes.txt")])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["app"]["archived"], APP_CLASSES)
        code, out, _ = self.run_main(["summary", str(DATA / "malformed.log.gz"), "--index",
                                      str(DATA / "app-classes.txt")])
        self.assertEqual(code, 1)
        code, _out, err = self.run_main(["summary", str(DATA / "missing.log.gz")])
        self.assertEqual(code, 2)
        self.assertIn("classload:", err)

    def test_options_command(self):
        code, out, _ = self.run_main(["options", "25,21"])
        self.assertEqual((code, out.strip()), (0, classload.options(21)[0]))
        code, _out, _err = self.run_main(["options", "16"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
