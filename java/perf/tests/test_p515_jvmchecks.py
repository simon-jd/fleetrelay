"""P5-15 item 1a: the container's cgroup namespace and path as the JVM reads them, and the JVM's live threads per
preregistered name prefix, recorded after the stack is ready and before the measure step; an expectation that is not
met voids the attempt (invariant I4a). The /proc tree is a fake directory tree, docker is a fake: nothing runs."""
import json
import os
import pathlib
import shutil
import tempfile
import unittest

import scriptload

perfkit = scriptload.perfkit
startup = scriptload.load("perf_startup_p515_jvmchecks", os.path.join(scriptload.PERF, "startup"))
samplers = scriptload.load("perf_samplers_p515_jvmchecks", os.path.join(scriptload.PERF, "samplers.py"))
variants = scriptload.load("perf_variants_p515_jvmchecks", os.path.join(scriptload.PERF, "variants.py"))

HOST_PATH = "0::/system.slice/docker-0123abcd.scope"
# The Java image's ENTRYPOINT (deploy/docker/java-service.Dockerfile) and docker-init's command line under it.
JVM_CMDLINE = b"java\0--enable-native-access=ALL-UNNAMED\0-Djava.library.path=/app/native\0-jar\0/app/app.jar\0"
INIT_CMDLINE = b"/sbin/docker-init\0--\0" + JVM_CMDLINE


class FakeProc:
    """A /proc tree under a temporary directory: pid 4242 is the JVM (comm java) with named threads."""

    def __init__(self, threads, ns="cgroup:[4026532999]", own="cgroup:[4026531835]", inside="0::/\n",
                 mode="private", exec_code=0, pid=4242, init=False, maps=None, maps_code=0, inner_pid=7):
        self.root = pathlib.Path(tempfile.mkdtemp())
        self.pid, self.ns, self.own, self.inside, self.mode, self.exec_code = pid, ns, own, inside, mode, exec_code
        self.maps, self.maps_code, self.inner_pid = (MAPS_WITHOUT if maps is None else maps), maps_code, inner_pid
        # With init (compose `init: true`), docker's State.Pid is docker-init and the JVM is its child.
        self.top = 4000 if init else pid
        if init:
            (self.root / "proc" / "4000" / "task" / "4000").mkdir(parents=True)
            (self.root / "proc" / "4000" / "comm").write_text("docker-init\n")
            (self.root / "proc" / "4000" / "cmdline").write_bytes(INIT_CMDLINE)
            (self.root / "proc" / "4000" / "task" / "4000" / "children").write_text(f"{pid} \n")
        base = self.root / "proc" / str(pid)
        (base / "task").mkdir(parents=True)
        (base / "comm").write_text("java\n")
        (base / "cmdline").write_bytes(JVM_CMDLINE)
        (base / "cgroup").write_text(HOST_PATH + "\n")
        # The JVM's pid in the container's pid namespace is the last NSpid field (docker-init is 1 there).
        (base / "status").write_text(f"Name:\tjava\nPid:\t{pid}\nNSpid:\t{pid}\t{inner_pid}\n")
        for tid, name in enumerate(threads, start=pid):
            (base / "task" / str(tid)).mkdir()
            (base / "task" / str(tid) / "comm").write_text(name + "\n")
        self.calls = []

    def cleanup(self):
        shutil.rmtree(self.root)

    def readers(self):
        return {"inspect_container": self.inspect, "read_text": self.read_text, "listdir": self.listdir,
                "readlink": self.readlink, "capture": self.capture, "proc_root": self.root}

    def inspect(self, container_id):
        return {"Id": container_id, "State": {"Pid": self.top, "Running": True},
                "HostConfig": {"CgroupnsMode": self.mode}}

    def read_text(self, path):
        return (self.root / path.lstrip("/")).read_text()

    def listdir(self, path):
        return os.listdir(self.root / path.lstrip("/"))

    def readlink(self, path):
        if path == "/proc/self/ns/cgroup":
            return (self.own, None) if self.own else (None, "Permission denied")
        return (self.ns, None) if self.ns else (None, "Permission denied")

    def capture(self, argv):
        self.calls.append(argv)
        if argv[:2] == ["docker", "exec"] and argv[-2:] == ["cat", "/proc/self/cgroup"]:
            return (self.exec_code, self.inside if self.exec_code == 0 else "", "" if self.exec_code == 0 else "no cat")
        if argv[:2] == ["docker", "exec"] and argv[-2:] == ["cat", f"/proc/{self.inner_pid}/maps"]:
            return (self.maps_code, self.maps if self.maps_code == 0 else "",
                    "" if self.maps_code == 0 else "cat: /proc/7/maps: Permission denied")
        raise AssertionError(f"unexpected command {argv}")


THREADS = ["java", "main", "grpc-pt-0", "grpc-pt-1", "grpc-pt-2", "Reference Handl", "grpc-default-ex"]

# /proc/<pid>/maps fixtures (AM6.1): the shape of the Java image's JVM, with and without Netty's epoll library. The
# library is mapped once per segment (four lines, one path) from /app/native; a copy Netty extracted to /tmp and
# removed keeps the kernel's " (deleted)" mark.
MAPS_WITHOUT = """\
55d0c0a00000-55d0c0a01000 r--p 00000000 00:2f 1311 /opt/java/openjdk/bin/java
7f3c10000000-7f3c10021000 rw-p 00000000 00:00 0
7f3c2a400000-7f3c2b5d7000 r-xp 00000000 00:2f 2201 /opt/java/openjdk/lib/server/libjvm.so
7f3c2c000000-7f3c2d000000 r--s 00000000 00:2f 2210 /opt/java/openjdk/lib/server/classes.jsa
7ffd5e9a1000-7ffd5e9c2000 rw-p 00000000 00:00 0                          [stack]
"""
EPOLL = "/app/native/libnetty_transport_native_epoll_x86_64.so"
MAPS_WITH = MAPS_WITHOUT + f"""\
7f3c0e600000-7f3c0e602000 r--p 00000000 00:2f 4101 {EPOLL}
7f3c0e602000-7f3c0e60b000 r-xp 00002000 00:2f 4101 {EPOLL}
7f3c0e60b000-7f3c0e60d000 r--p 0000b000 00:2f 4101 {EPOLL}
7f3c0e60d000-7f3c0e60e000 rw-p 0000d000 00:2f 4101 {EPOLL}
7f3c0e400000-7f3c0e409000 r-xp 00000000 00:30 77 /tmp/libnetty_transport_native_epoll_x86_644417.so (deleted)
7f3c0e300000-7f3c0e301000 r-xp 00000000 00:2f 4102 /app/native/libnetty_tcnative_x86_64.so
7f3c0e200000-7f3c0e201000 r-xp 00000000 00:2f 4103 /app/netty_transport_native_epoll/libother.so
"""


class ExpectationRulesTest(unittest.TestCase):
    def test_valid(self):
        perfkit.check_jvm_expectations(["grpc-pt-"], {"cgroup_root.gateway-a": "0::/",
                                                      "threads.gateway-a.grpc-pt-": 3,
                                                      "threads.gateway-b.grpc-pt-": {"A": 0, "B": 3}})
        perfkit.check_jvm_expectations(["grpc-pt-"], None)
        perfkit.check_jvm_expectations(None, {"cgroup_root.control-api": "0::/"})

    def test_refused(self):
        cases = [(["a" * 16], None), (["a b"], None), (["x", "x"], None), ([], None), ("grpc-pt-", None),
                 (["grpc-pt-"], {"threads.gateway-a.other-": 1}), (["grpc-pt-"], {"threads.device-1.grpc-pt-": 1}),
                 (["grpc-pt-"], {"threads.gateway-a.grpc-pt-": -1}),
                 (["grpc-pt-"], {"threads.gateway-a.grpc-pt-": True}),
                 (["grpc-pt-"], {"threads.gateway-a.grpc-pt-": {"A": 1}}), (None, {"cgroup_root.postgres": "0::/"}),
                 (None, {"cgroup_root.gateway-a": ""}), (None, {"heap.gateway-a": 1}), (None, {})]
        for prefixes, expect in cases:
            with self.assertRaises(perfkit.SetupError, msg=(prefixes, expect)):
                perfkit.check_jvm_expectations(prefixes, expect)

    def test_never_a_variant_key_and_made_into_overrides(self):
        for key in ("thread_prefixes", "expect"):
            with self.assertRaises(perfkit.SetupError):
                perfkit.check_variant_key(key)
        made = perfkit.make_override(thread_prefixes=["grpc-pt-"], expect={"cgroup_root.gateway-a": "0::/"})
        self.assertEqual(made["parameters"], {"thread_prefixes": ["grpc-pt-"],
                                              "expect": {"cgroup_root.gateway-a": "0::/"}})
        self.assertEqual(made["document"], {"services": {}})


class ReadTest(unittest.TestCase):
    def test_record_prefers_the_exec_reading(self):
        # AM1.1: docker exec cat /proc/self/cgroup with CgroupnsMode decides, even where the link is readable.
        proc = FakeProc(THREADS)
        self.addCleanup(proc.cleanup)
        row = perfkit.read_jvm_check("gateway-a", "cid", ["grpc-pt-", "grpc-default"], **proc.readers())
        self.assertEqual(row["comm"], "java")
        self.assertEqual(row["cgroup_inside"], "0::/")
        self.assertEqual(row["cgroup_host"], HOST_PATH)
        self.assertEqual(row["cgroupns_mode"], "private")
        self.assertTrue(row["private_cgroup_namespace"])
        self.assertEqual(row["private_by"], "docker exec cat /proc/self/cgroup and CgroupnsMode")
        self.assertEqual(row["threads"], {"grpc-pt-": 3, "grpc-default": 1})
        self.assertEqual(row["threads_total"], len(THREADS))
        # Nothing runs in the JVM: the only command is docker exec cat, a separate process.
        self.assertEqual(proc.calls, [["docker", "exec", "cid", "cat", "/proc/self/cgroup"]])

    def test_jvm_under_an_init_process(self):
        # The lab's compose file runs every service under docker-init: the record is the JVM's, not init's.
        proc = FakeProc(THREADS, init=True)
        self.addCleanup(proc.cleanup)
        row = perfkit.read_jvm_check("gateway-a", "cid", ["grpc-pt-", "Finalizer"], **proc.readers())
        self.assertEqual((row["container_pid"], row["pid"], row["comm"]), (4000, 4242, "java"))
        self.assertEqual(row["threads"], {"grpc-pt-": 3, "Finalizer": 0})
        self.assertNotIn("error", row)

    def test_no_service_process(self):
        # docker-init's only child is not the service's command line: no pid, an error, nothing guessed.
        proc = FakeProc(THREADS, init=True)
        self.addCleanup(proc.cleanup)
        (proc.root / "proc" / "4242" / "cmdline").write_bytes(b"sh\0-c\0sleep 1\0")
        row = perfkit.read_jvm_check("gateway-a", "cid", ["Finalizer"], **proc.readers())
        self.assertIsNone(row["pid"])
        self.assertIn("no service process", row["error"])
        self.assertEqual((row["threads"], row["threads_total"]), ({"Finalizer": None}, None))
        self.assertEqual(row["cgroup_inside"], "0::/")  # the exec reading does not depend on the pid

    def test_service_process_that_is_not_java(self):
        proc = FakeProc(THREADS, init=True)
        self.addCleanup(proc.cleanup)
        (proc.root / "proc" / "4242" / "comm").write_text("sh\n")
        row = perfkit.read_jvm_check("gateway-a", "cid", ["Finalizer"], **proc.readers())
        self.assertEqual((row["pid"], row["comm"]), (4242, "sh"))
        self.assertIn("not a java process", row["error"])
        self.assertEqual(row["threads"], {"Finalizer": None})
        unmet = perfkit.unmet_expectations({"gateway-a": row}, {"threads.gateway-a.Finalizer": 1}, None)
        self.assertEqual(unmet, [("threads.gateway-a.Finalizer", 1, None)])

    def test_unreadable_link_as_on_the_lab_host(self):
        # The lab host refuses another uid's namespace link (EACCES): the exec reading and CgroupnsMode decide.
        proc = FakeProc(THREADS, ns=None)
        self.addCleanup(proc.cleanup)
        row = perfkit.read_jvm_check("gateway-a", "cid", [], **proc.readers())
        self.assertIsNone(row["cgroup_ns"])
        self.assertEqual(row["cgroup_ns_error"], "Permission denied")
        self.assertTrue(row["private_cgroup_namespace"])
        self.assertIn("CgroupnsMode", row["private_by"])
        host = FakeProc(THREADS, ns=None, mode="host", inside=HOST_PATH + "\n")
        self.addCleanup(host.cleanup)
        row = perfkit.read_jvm_check("gateway-a", "cid", [], **host.readers())
        self.assertFalse(row["private_cgroup_namespace"])
        self.assertEqual(row["cgroup_inside"], HOST_PATH)

    def test_namespace_link_only_as_a_fallback(self):
        # Without the exec reading (no cat in the image), a readable link pair decides.
        for ns, private in (("cgroup:[4026532999]", True), ("cgroup:[4026531835]", False)):
            proc = FakeProc(THREADS, ns=ns, exec_code=126)
            self.addCleanup(proc.cleanup)
            row = perfkit.read_jvm_check("gateway-a", "cid", [], **proc.readers())
            self.assertEqual((row["private_cgroup_namespace"], row["private_by"]), (private, "namespace link"))

    def test_image_without_cat(self):
        proc = FakeProc(THREADS, ns=None, exec_code=126)
        self.addCleanup(proc.cleanup)
        row = perfkit.read_jvm_check("gateway-a", "cid", ["grpc-pt-"], **proc.readers())
        self.assertIsNone(row["cgroup_inside"])
        self.assertIn("exited 126", row["cgroup_inside_error"])
        self.assertIsNone(row["private_cgroup_namespace"])


class SamePidAsTheSamplersTest(unittest.TestCase):
    """Item 1a finds the JVM with the phase-4 samplers' rule (samplers.find_service_pid, reused): on one fake /proc
    both give the same pid with and without docker-init, and the samplers' own choice is unchanged."""

    def _both(self, proc):
        return (perfkit.find_jvm_pid(proc.top, proc.root), samplers.find_service_pid(proc.root, proc.top)[0])

    def test_init_and_no_init_layouts(self):
        for init, expected in ((True, 4242), (False, 4242)):
            proc = FakeProc(THREADS, init=init)
            self.addCleanup(proc.cleanup)
            self.assertEqual(self._both(proc), (expected, expected), init)
            row = perfkit.read_jvm_check("gateway-a", "cid", [], **proc.readers())
            self.assertEqual((row["container_pid"], row["pid"]), (4000 if init else 4242, expected))

    def test_two_children_lowest_service_child_and_ppid_fallback(self):
        proc = FakeProc(THREADS, init=True)
        self.addCleanup(proc.cleanup)
        # A second service-looking child with a higher pid, and a helper child: the lowest service child wins.
        for pid, cmdline in ((4100, b"sh\0-c\0true\0"), (4300, JVM_CMDLINE)):
            (proc.root / "proc" / str(pid)).mkdir(parents=True)
            (proc.root / "proc" / str(pid) / "cmdline").write_bytes(cmdline)
            (proc.root / "proc" / str(pid) / "comm").write_text("java\n")
        (proc.root / "proc" / "4000" / "task" / "4000" / "children").write_text("4100 4300 4242 \n")
        self.assertEqual(self._both(proc), (4242, 4242))
        # Without a children file the samplers fall back to /proc/*/stat ppid; item 1a follows the same rule.
        (proc.root / "proc" / "4000" / "task" / "4000" / "children").write_text("")
        for pid in (4100, 4242, 4300):
            (proc.root / "proc" / str(pid) / "stat").write_text(f"{pid} (x) S 4000 {pid} {pid} 0 -1 0\n")
        self.assertEqual(self._both(proc), (4242, 4242))

    def test_unreadable_proc(self):
        proc = FakeProc(THREADS, init=True)
        self.addCleanup(proc.cleanup)
        (proc.root / "proc" / "4000" / "cmdline").unlink()
        self.assertIsNone(perfkit.find_jvm_pid(proc.top, proc.root))
        with self.assertRaises(OSError):
            samplers.find_service_pid(proc.root, proc.top)


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.proc = FakeProc(THREADS)
        self.addCleanup(self.proc.cleanup)

    def _record(self, parameters, variant=None):
        record = {}
        return record, perfkit.record_jvm_checks(record, {"gateway-a": {"container_id": "cid"}}, ("gateway-a",),
                                                 parameters, variant=variant, **self.proc.readers())

    def test_met_expectations(self):
        record, checks = self._record({"thread_prefixes": ["grpc-pt-"],
                                       "expect": {"cgroup_root.gateway-a": "0::/", "threads.gateway-a.grpc-pt-": 3}})
        self.assertEqual(checks["unmet"], [])
        self.assertNotIn("void", record)
        self.assertEqual(record["jvm_checks"]["services"]["gateway-a"]["threads"], {"grpc-pt-": 3})
        self.assertIn("docker exec", record["jvm_checks"]["method"])

    def test_without_expectations_only_records(self):
        record, checks = self._record({})
        self.assertNotIn("expect", checks)
        self.assertEqual(record["jvm_checks"]["services"]["gateway-a"]["threads"], {})

    def test_unmet_expectation_voids_the_attempt(self):
        # Negative control (I4a): a cgroup root that cannot hold and a thread count that is wrong.
        record = {}
        with self.assertRaises(perfkit.CheckFailed) as raised:
            perfkit.record_jvm_checks(record, {"gateway-a": "cid"}, ("gateway-a",),
                                      {"thread_prefixes": ["grpc-pt-"],
                                       "expect": {"cgroup_root.gateway-a": "0::/elsewhere",
                                                  "threads.gateway-a.grpc-pt-": 5}}, **self.proc.readers())
        self.assertTrue(str(raised.exception).startswith("void: "))
        self.assertTrue(record["void"])
        self.assertIn("cgroup_root.gateway-a", record["void_reason"])
        self.assertEqual(record["jvm_checks"]["unmet"],
                         [{"key": "cgroup_root.gateway-a", "expected": "0::/elsewhere", "observed": "0::/"},
                          {"key": "threads.gateway-a.grpc-pt-", "expected": 5, "observed": 3}])

    def test_per_variant_count(self):
        expect = {"threads.gateway-a.grpc-pt-": {"A": 3, "B": 0}}
        self._record({"thread_prefixes": ["grpc-pt-"], "expect": expect}, variant="A")
        with self.assertRaises(perfkit.CheckFailed):
            self._record({"thread_prefixes": ["grpc-pt-"], "expect": expect}, variant="B")
        with self.assertRaises(perfkit.CheckFailed):
            self._record({"thread_prefixes": ["grpc-pt-"], "expect": expect}, variant=None)

    def test_missing_service_does_not_meet(self):
        record = {}
        with self.assertRaises(perfkit.CheckFailed):
            perfkit.record_jvm_checks(record, {}, ("gateway-b",), {"expect": {"cgroup_root.gateway-b": "0::/"}},
                                      **self.proc.readers())
        self.assertEqual(record["jvm_checks"]["services"]["gateway-b"], {"error": "no container"})

    def test_java_services(self):
        self.assertEqual(perfkit.jvm_check_services("java"), perfkit.APP_SERVICES)
        self.assertEqual(perfkit.jvm_check_services("go"), ())


class StartupTest(unittest.TestCase):
    def test_repetition_check_reads_every_application_container(self):
        proc = FakeProc(THREADS)
        self.addCleanup(proc.cleanup)
        found = {"gateway-a": {"Id": "cid-a"}, "postgres": {"Id": "cid-pg"}, "control-api": [{"Id": "cid-c"}]}
        result = {}
        startup.record_repetition_checks(result, "frj-x", {"thread_prefixes": ["grpc-pt-"]}, "A",
                                         inspect_project=lambda project: found, **proc.readers())
        self.assertEqual(sorted(result["jvm_checks"]["services"]), ["control-api", "gateway-a"])
        with self.assertRaises(perfkit.CheckFailed) as raised:
            startup.record_repetition_checks({}, "frj-x", {"expect": {"cgroup_root.gateway-a": "x"}}, "A",
                                             inspect_project=lambda project: found, **proc.readers())
        self.assertTrue(startup.is_void_cause(raised.exception))

    def test_go_java_mode_refuses_the_options(self):
        with self.assertRaises(startup.SetupError):
            startup.execute("service", "gateway-a", "p5-15-st-x", 1, "AB", ".", images="images.json",
                            thread_prefixes=["grpc-pt-"])



class AfterMeasurementTest(unittest.TestCase):
    """AM4.1: item 1a read again after the measurement and before teardown, as a record only."""

    def test_record_with_faked_readers(self):
        proc = FakeProc(THREADS)
        self.addCleanup(proc.cleanup)
        record = {}
        after = perfkit.record_jvm_checks_after(record, {"gateway-a": {"container_id": "cid"}, "gateway-b": {}},
                                                ("gateway-a", "gateway-b"), {"thread_prefixes": ["grpc-pt-"],
                                                "expect": {"threads.gateway-a.grpc-pt-": 9}}, **proc.readers())
        self.assertIs(record["jvm_checks_after"], after)
        self.assertEqual(after["services"]["gateway-a"]["threads"], {"grpc-pt-": 3})
        self.assertEqual(after["services"]["gateway-a"]["cgroup_inside"], "0::/")
        self.assertEqual(after["services"]["gateway-a"]["netty_native"], [])
        self.assertNotIn("netty_native_error", after["services"]["gateway-a"])
        self.assertEqual(after["services"]["gateway-b"], {"error": "no container", "netty_native": None,
                                                          "netty_native_error": "no container"})
        # No expectation is judged on the after reading, even an unmet one.
        self.assertNotIn("void", record)
        self.assertNotIn("unmet", after)
        self.assertIn("record only", after["method"])

    def test_a_failed_reading_is_recorded_not_raised(self):
        def inspect(_container_id):
            raise perfkit.SetupError("docker inspect cid failed: gone")

        record = {}
        after = perfkit.record_jvm_checks_after(record, {"gateway-a": "cid"}, ("gateway-a",), {},
                                                inspect_container=inspect)
        self.assertEqual(after["services"]["gateway-a"], {
            "error": "SetupError: docker inspect cid failed: gone", "netty_native": None,
            "netty_native_error": "no JVM process to read: SetupError: docker inspect cid failed: gone"})
        self.assertNotIn("void", record)

    def _after(self, **fake):
        proc = FakeProc(THREADS, init=True, **fake)
        self.addCleanup(proc.cleanup)
        record = {}
        after = perfkit.record_jvm_checks_after(record, {"gateway-a": "cid"}, ("gateway-a",),
                                                {"thread_prefixes": ["grpc-pt-"]}, **proc.readers())
        self.assertNotIn("void", record)
        self.assertNotIn("error", after)
        return after["services"]["gateway-a"], proc

    def test_netty_native_with_the_library(self):
        # AM6.1: the file names containing netty_transport_native_epoll, distinct and sorted, read inside the
        # container at the JVM's namespace pid (NSpid 7 here, host pid 4242 under docker-init 4000).
        row, proc = self._after(maps=MAPS_WITH)
        self.assertEqual(row["pid"], 4242)
        self.assertEqual(row["netty_native"], [
            EPOLL, "/tmp/libnetty_transport_native_epoll_x86_644417.so (deleted)"])
        self.assertNotIn("netty_native_error", row)
        self.assertIn(["docker", "exec", "cid", "cat", "/proc/7/maps"], proc.calls)
        self.assertEqual(row["threads"], {"grpc-pt-": 3})

    def test_netty_native_without_the_library(self):
        row, _proc = self._after(maps=MAPS_WITHOUT)
        self.assertEqual(row["netty_native"], [])
        self.assertNotIn("netty_native_error", row)

    def test_netty_native_read_error_is_recorded_not_raised(self):
        row, _proc = self._after(maps_code=1)
        self.assertIsNone(row["netty_native"])
        self.assertEqual(row["netty_native_error"],
                         "docker exec cat /proc/7/maps exited 1: cat: /proc/7/maps: Permission denied")
        # The rest of the after reading is unaffected.
        self.assertEqual(row["threads"], {"grpc-pt-": 3})
        self.assertNotIn("error", row)

    def test_netty_native_without_a_namespace_pid(self):
        proc = FakeProc(THREADS)
        self.addCleanup(proc.cleanup)
        (proc.root / "proc" / "4242" / "status").write_text("Name:\tjava\nPid:\t4242\n")
        row = perfkit.record_jvm_checks_after({}, {"gateway-a": "cid"}, ("gateway-a",), {},
                                              **proc.readers())["services"]["gateway-a"]
        self.assertIsNone(row["netty_native"])
        self.assertEqual(row["netty_native_error"], "/proc/4242/status: no NSpid line")
        self.assertFalse(any(call[-1].endswith("/maps") for call in proc.calls))

    def test_netty_native_not_read_from_a_process_that_is_not_the_jvm(self):
        proc = FakeProc(THREADS)
        self.addCleanup(proc.cleanup)
        (proc.root / "proc" / "4242" / "comm").write_text("sh\n")
        row = perfkit.record_jvm_checks_after({}, {"gateway-a": "cid"}, ("gateway-a",), {},
                                              **proc.readers())["services"]["gateway-a"]
        self.assertIsNone(row["netty_native"])
        self.assertTrue(row["netty_native_error"].startswith("no JVM process to read: the service process 4242"))

    def test_netty_native_paths_parser(self):
        self.assertEqual(perfkit.netty_native_paths(""), [])
        self.assertEqual(perfkit.netty_native_paths(MAPS_WITHOUT), [])
        self.assertEqual(perfkit.netty_native_paths(MAPS_WITH + MAPS_WITH), [
            EPOLL, "/tmp/libnetty_transport_native_epoll_x86_644417.so (deleted)"])

    def test_the_first_reading_has_no_netty_native(self):
        # AM6.1 adds the field to the after reading only; the voiding reading before measure is unchanged.
        proc = FakeProc(THREADS, maps=MAPS_WITH)
        self.addCleanup(proc.cleanup)
        record = {}
        perfkit.record_jvm_checks(record, {"gateway-a": "cid"}, ("gateway-a",), {"thread_prefixes": ["grpc-pt-"]},
                                  **proc.readers())
        self.assertNotIn("netty_native", record["jvm_checks"]["services"]["gateway-a"])
        self.assertFalse(any(call[-1].endswith("/maps") for call in proc.calls))

    def test_order_in_the_default_body(self):
        # Fails when the after reading is not between measure and the stack's teardown, or when a phase-4 label
        # gets it. Uses test_measure's faked stack.
        import test_measure

        for label, wanted in (("p5-15-st-after", True), ("m-after", False)):
            case = test_measure.MeasureTest("test_measure_runs_after_samplers_and_before_cleanup")
            case.setUp()
            self.addCleanup(case.doCleanups)
            events = []
            swap = test_measure._Swap()
            # Phase-5 labels take only the default ledger: point it into the test's own directory.
            ledger = case.ledger
            case.ledger = None
            swap.set(perfkit.labkit, "default_ledger", lambda: ledger)
            swap.set(perfkit, "record_jvm_checks",
                     lambda record, *_a, **_k: events.append("jvm-checks") or record.setdefault("jvm_checks", {}))
            swap.set(perfkit, "record_jvm_checks_after",
                     lambda record, *_a, **_k: events.append("jvm-checks-after")
                     or record.setdefault("jvm_checks_after", {"services": {}}))

            def measure(_current, _records):
                events.append("measure")
                return 0

            try:
                code, order, record = case._run(label, measure)
            finally:
                swap.restore()
            self.assertEqual(code, 0, label)
            if wanted:
                self.assertEqual(events, ["jvm-checks", "measure", "jvm-checks-after"])
                self.assertIn("jvm_checks_after", record)
                self.assertLess(order.index("measure"), order.index("down"))
            else:
                self.assertEqual(events, ["measure"])
                self.assertNotIn("jvm_checks_after", record)


class PerRunRecordsTest(unittest.TestCase):
    """The reading after the measurement (AM4.1, AM6.1) and the setup state (AM2.1) are each attempt's own: two halves
    that differ only in them pass variants.check_aa and check_runs (found when the self-test's real pairs were
    checked: their pids, cgroup paths and thread totals always differ)."""

    def _halves(self):
        base = {"kind": "java-aa", "overrides": {"java_opts_append": {"gateway-a": "-Dx=1"}}, "parameters": {"rate": 50}}
        a = dict(base, variant="A", jvm_checks_after={"services": {"gateway-a": {"pid": 101, "threads_total": 60,
                                                                                 "cgroup_host": "0::/a"}}},
                 setup_state={"gateway-a": {"status": "running"}})
        b = dict(base, variant="B", jvm_checks_after={"services": {"gateway-a": {"pid": 202, "threads_total": 61,
                                                                                 "cgroup_host": "0::/b"}}},
                 setup_state={"gateway-a": {"status": "exited"}})
        return a, b

    def test_per_run(self):
        self.assertIn("jvm_checks_after", variants.PER_RUN)
        self.assertIn("setup_state", variants.PER_RUN)
        a, b = self._halves()
        self.assertEqual(variants.check_aa(a, b), [])
        a["parameters"] = {"rate": 51}
        with self.assertRaises(variants.VariantError):
            variants.check_aa(a, b)


if __name__ == "__main__":
    unittest.main()
