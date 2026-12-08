"""P5-15 AM5.1: the classload record inside the JVM-record collector (java/perf/jvmrec.py) and its callers: the record
kind and its options with the Java features of the run's images, requested/plan_for/bounds_for on the appended token,
the features read from images files (runtime.feature, else the image's JAVA_VERSION), the application class index
read next to the images file, and collect() reading the log out of a fake container into run.json's entry."""
import gzip
import hashlib
import json
import os
import pathlib
import tempfile
import unittest

import scriptload

jvmrec = scriptload.load("jvmrec", os.path.join(scriptload.PERF, "jvmrec.py"))
DATA = pathlib.Path(scriptload.TESTS) / "data" / "classload"
LOG = gzip.decompress((DATA / "j25-cds.log.gz").read_bytes())
INDEX_TEXT = (DATA / "app-classes.txt").read_bytes()
CL_LOG = "/tmp/frj-classload.log"


class Docker:
    """Fake docker for collect() with the classload record: df, the classload listing and cat."""

    def __init__(self, files=None, container="cid-gw", env=None):
        self.files = {CL_LOG: LOG} if files is None else files
        self.container = container
        self.env = env or {}
        self.calls = []

    def __call__(self, command, timeout=120):
        self.calls.append(command)
        if command[:3] == ["docker", "image", "inspect"]:
            env = self.env.get(command[-1])
            if env is None:
                return 1, b"", "no such image"
            return 0, json.dumps(env).encode(), ""
        assert command[:3] == ["docker", "exec", self.container], command
        rest = command[3:]
        if rest[:2] == ["sh", "-c"]:
            if rest[2].startswith("df "):
                return 0, b"Filesystem 1-blocks Used Available Capacity Mounted\ntmpfs 67108864 4096 0 1% /tmp\n", ""
            assert rest[2] == jvmrec._classload().files_script(), rest[2]
            return 0, "".join(f"{len(d)} {p}\n" for p, d in self.files.items()).encode(), ""
        if rest[0] == "cat":
            return 0, self.files[rest[1]], ""
        raise AssertionError(command)


def images_file(directory, feature=25, index=True, bad_sha=False):
    directory = pathlib.Path(directory)
    packed = gzip.compress(INDEX_TEXT, mtime=0)
    (directory / "app-classes-abc.txt.gz").write_bytes(packed)
    rec = {"service": "stream-gateway", "side": "java", "tag": "fleetrelay-perf-stream-gateway:java-cds-x",
           "image_id": "sha256:" + "1" * 64}
    if feature is not None:
        rec["runtime"] = {"feature": feature, "java_version": f"{feature}.0.5"}
    if index:
        rec["app_class_index"] = {"path": "app-classes-abc.txt.gz", "count": 4,
                                  "sha256": "0" * 64 if bad_sha else hashlib.sha256(packed).hexdigest()}
    go = {"service": "device-sim", "side": "go", "tag": "fleetrelay-perf-device-sim:go-x", "image_id": "sha256:2"}
    path = directory / "images.json"
    path.write_text(json.dumps([go, rec]))
    return path


class OptionsTest(unittest.TestCase):
    def test_kind_registered(self):
        self.assertIn("classload", jvmrec.RECORD_KINDS)

    def test_options_need_features(self):
        with self.assertRaisesRegex(ValueError, "classload_features"):
            jvmrec.options_for(["classload"])
        self.assertEqual(jvmrec.options_for(["classload"], classload_features=[25]),
                         jvmrec._classload().options(25))
        self.assertEqual(jvmrec.options_for(["classload"], classload_features=[25, 21]),
                         jvmrec._classload().options(21))

    def test_round_trip_through_requested_and_plan(self):
        for kinds in (["classload"], ["gc", "classload"], ["gc", "jfr", "nmt", "classload"]):
            text = jvmrec.options_text(kinds, classload_features=[25])
            self.assertEqual(jvmrec.requested("-Dx=1 " + text), kinds)
        plan = jvmrec.plan_for({"gateway-a": jvmrec.options_text(["classload"], classload_features=[21]),
                                "control-api": "-Dfrj.x=1"})
        self.assertEqual(plan, {"gateway-a": ["classload"]})

    def test_other_xlog_requests_nothing(self):
        self.assertEqual(jvmrec.requested("-Xlog:class+load=info:file=/tmp/other.log"), [])
        self.assertEqual(jvmrec.requested("-Xlog:class+load=info"), [])

    def test_bounds(self):
        self.assertEqual(jvmrec.bounds(["classload"]), {"classload": 16 * 1024 * 1024})
        token = jvmrec._classload().options(25, filecount=2, filesize_mib=4)[0]
        self.assertEqual(jvmrec.bounds_for(token), {"classload": 12 * 1024 * 1024})

    def test_cli_options(self):
        import contextlib
        import io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(jvmrec.main(["options", "classload", "--java-feature", "25"]), 0)
        self.assertEqual(json.loads(out.getvalue())["options"], jvmrec._classload().options(25))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(jvmrec.main(["options", "classload"]), 2)


class FeaturesTest(unittest.TestCase):
    def test_from_records(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(jvmrec.java_features([images_file(tmp, feature=21)]), [21])

    def test_from_image_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = images_file(tmp, feature=None)
            docker = Docker(env={"fleetrelay-perf-stream-gateway:java-cds-x": ["JAVA_VERSION=jdk-25.0.5.1+2"]})
            self.assertEqual(jvmrec.java_features([path], run=docker), [25])
            with self.assertRaisesRegex(ValueError, "no runtime.feature"):
                jvmrec.java_features([path], run=Docker(env={"fleetrelay-perf-stream-gateway:java-cds-x": ["A=b"]}))
            with self.assertRaisesRegex(ValueError, "exited 1"):
                jvmrec.java_features([path], run=Docker())

    def test_no_java_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "images.json"
            path.write_text(json.dumps([{"service": "device-sim", "side": "go", "tag": "x", "image_id": "y"}]))
            with self.assertRaisesRegex(ValueError, "no Java image"):
                jvmrec.java_features([path])


class IndexTest(unittest.TestCase):
    SERVICE_IMAGE = {"gateway-a": "stream-gateway", "control-api": "control-api"}

    def test_index_next_to_images_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            found = jvmrec.class_indexes(images_file(tmp), ["gateway-a", "control-api"], self.SERVICE_IMAGE)
        self.assertEqual(list(found), ["gateway-a"])
        self.assertEqual(found["gateway-a"]["path"], "app-classes-abc.txt.gz")
        self.assertEqual(len(found["gateway-a"]["names"]), 4)

    def test_index_absent_or_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(jvmrec.class_indexes(images_file(tmp, index=False), ["gateway-a"], self.SERVICE_IMAGE),
                             {})
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(jvmrec.RecordError, "differs"):
                jvmrec.class_indexes(images_file(tmp, bad_sha=True), ["gateway-a"], self.SERVICE_IMAGE)


class CollectTest(unittest.TestCase):
    def collect(self, docker, index=True):
        with tempfile.TemporaryDirectory() as tmp:
            out = pathlib.Path(tmp) / "jvm"
            appended = {"gateway-a": jvmrec.options_text(["classload"], classload_features=[25])}
            indexes = {}
            if index:
                indexes = jvmrec.class_indexes(images_file(tmp), ["gateway-a"], {"gateway-a": "stream-gateway"})
            entries = jvmrec.collect(out, {"gateway-a": ["classload"]},
                                     {"gateway-a": {"container_id": "cid-gw", "name": "frj-x-gateway-a-1"}},
                                     run=docker, appended=appended, class_indexes=indexes)
            stored = gzip.decompress((out / "gateway-a-classload.log.gz").read_bytes())
        return entries["gateway-a"], stored

    def test_entry_and_summary(self):
        entry, stored = self.collect(Docker())
        self.assertEqual(stored, LOG)
        rec = entry["classload"]
        self.assertEqual(rec["file"], "gateway-a-classload.log.gz")
        self.assertEqual(rec["sha256"], hashlib.sha256(LOG).hexdigest())
        self.assertEqual(rec["tags"], "class+load=info,cds=info,aot=info")
        self.assertEqual(rec["index"]["path"], "app-classes-abc.txt.gz")
        self.assertTrue(rec["summary"]["app_archive_mapped"])
        self.assertEqual((rec["summary"]["app"]["total"], rec["summary"]["app"]["archived"]), (4, 4))
        self.assertEqual(entry["bounds"], {"classload": 16 * 1024 * 1024})
        self.assertEqual(rec["files"], [{"path": CL_LOG, "bytes": len(LOG)}])

    def test_without_an_index(self):
        entry, _stored = self.collect(Docker(), index=False)
        self.assertIsNone(entry["classload"]["index"])
        self.assertIsNone(entry["classload"]["summary"]["app"])

    def test_rotated_file_joined_oldest_first(self):
        lines = LOG.decode().splitlines(keepends=True)
        old, new = "".join(lines[:300]).encode(), "".join(lines[300:]).encode()
        entry, stored = self.collect(Docker(files={CL_LOG: new, CL_LOG + ".0": old}))
        self.assertEqual(stored, LOG)
        self.assertEqual([f["path"] for f in entry["classload"]["files"]], [CL_LOG + ".0", CL_LOG])

    def test_missing_or_rotated_away(self):
        with self.assertRaisesRegex(jvmrec.RecordError, "gateway-a: classload log: no /tmp/frj-classload.log"):
            self.collect(Docker(files={}))
        lines = LOG.decode().splitlines(keepends=True)
        with self.assertRaisesRegex(jvmrec.RecordError, "rotated away"):
            self.collect(Docker(files={CL_LOG: "".join(lines[300:]).encode()}))


class PerfkitTest(unittest.TestCase):
    def test_class_indexes_reach_the_collector(self):
        import shutil
        import test_p51_perfkit as p51
        perfkit = scriptload.perfkit
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(tmp))
        attempt = p51._Attempt(tmp)
        seen = {}

        def collect(out, plan, records, clients=(), appended=None, class_indexes=None):
            seen["class_indexes"] = class_indexes
            return {}
        path = images_file(tmp)
        perfkit.collect_jvm_records(attempt, {"gateway-a": ["classload"]}, {}, 0, collect=collect, images=path)
        self.assertEqual(list(seen["class_indexes"]), ["gateway-a"])
        self.assertEqual(seen["class_indexes"]["gateway-a"]["sha256"],
                         json.loads(path.read_text())[1]["app_class_index"]["sha256"])

    def test_other_records_keep_the_p51_call(self):
        import shutil
        import test_p51_perfkit as p51
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: shutil.rmtree(tmp))

        def collect(out, plan, records, clients=(), appended=None):
            return {}
        scriptload.perfkit.collect_jvm_records(p51._Attempt(tmp), {"gateway-a": ["gc"]}, {}, 0, collect=collect,
                                               images=images_file(tmp))


if __name__ == "__main__":
    unittest.main()
