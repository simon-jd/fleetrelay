"""P4-16: prereg cells, single-pair repeats, the control-api memory override, verified_stack and startup prereg.

Each test names the rule whose removal makes it fail. No Docker: compose, inspect and cgroup reads are fakes.
"""
import copy
import hashlib
import json
import pathlib
import shutil
import tempfile
import unittest

import scriptload
import test_measure as tm
import test_startup as ts

perfkit = scriptload.perfkit
startup = ts.startup
MIB = 1024 * 1024


def _lab_limits():
    rows = json.loads(tm._config_text())["services"]
    return {name: {"cpuset": perfkit.PLANS["lab"][name], "nano_cpus": 1_000_000_000,
                   "memory": rows[name]["mem_limit"], "pids_limit": 128}
            for name in perfkit.STACK_SERVICES}


def _cells_prereg(fingerprint="f" * 64, image_ids=None):
    limits = _lab_limits()
    raised = copy.deepcopy(limits)
    raised["control-api"]["memory"] = 384 * MIB
    for gateway in ("gateway-a", "gateway-b"):
        raised[gateway]["memory"] = 512 * MIB
    return {
        "kind": "go-vs-java",
        "fingerprint": fingerprint,
        "image_ids": image_ids if image_ids is not None else {"control-api": "sha256:1"},
        "cpusets": {name: perfkit.PLANS["lab"][name] for name in perfkit.STACK_SERVICES},
        "cells": {
            "open-100": {
                "parameters": {"mode": "open", "sessions": 100, "pairs": 2, "first": "A"},
                "overrides": {},
                "limits": limits,
            },
            "open-1000": {
                "parameters": {"mode": "open", "sessions": 1000, "pairs": 3, "first": "B"},
                "overrides": {"gateway_mem_limit_mib": 512, "control_api_mem_limit_mib": 384},
                "limits": raised,
            },
        },
    }


def _run_view(prereg, cell):
    entry = prereg["cells"][cell]
    return {
        "fingerprint": prereg["fingerprint"],
        "image_ids": dict(prereg["image_ids"]),
        "cpusets": dict(prereg["cpusets"]),
        "limits": copy.deepcopy(entry["limits"]),
        "overrides": dict(entry["overrides"]),
        "parameters": dict(entry["parameters"]),
        "prereg_cell": cell,
    }


class CellsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / "prereg.json"
        self.body = _cells_prereg()
        self.path.write_text(json.dumps(self.body))

    def test_a_run_is_compared_with_the_cell_it_names(self):
        # Fails when _check_prereg_values stops taking parameters, overrides and limits from the named cell.
        perfkit.check_prereg(self.path, _run_view(self.body, "open-100"))
        perfkit.check_prereg(self.path, _run_view(self.body, "open-1000"))
        crossed = _run_view(self.body, "open-100")
        crossed["prereg_cell"] = "open-1000"
        with self.assertRaisesRegex(perfkit.CheckFailed, "limits differs"):
            perfkit.check_prereg(self.path, crossed)
        for field, value in (("parameters", {"mode": "open", "sessions": 101, "pairs": 2, "first": "A"}),
                             ("overrides", {"control_api_mem_limit_mib": 320}),
                             ("fingerprint", "e" * 64),
                             ("image_ids", {"control-api": "sha256:2"})):
            run = _run_view(self.body, "open-1000")
            if field == "overrides":
                run["overrides"] = dict(run["overrides"], **value)
            else:
                run[field] = value
            with self.assertRaisesRegex(perfkit.CheckFailed, f"{field} differs"):
                perfkit.check_prereg(self.path, run)

    def test_unknown_or_missing_cell_is_refused(self):
        # Fails when a run without a cell, or naming a cell that is not in prereg.json, is accepted.
        run = _run_view(self.body, "open-100")
        run["prereg_cell"] = "idle-0"
        with self.assertRaisesRegex(perfkit.CheckFailed, "prereg_cell differs.*no cell idle-0"):
            perfkit.check_prereg(self.path, run)
        del run["prereg_cell"]
        with self.assertRaisesRegex(perfkit.CheckFailed, "prereg_cell differs.*names none"):
            perfkit.check_prereg(self.path, run)
        flat = {k: v for k, v in self.body.items() if k != "cells"}
        flat.update(parameters={}, overrides={}, limits={})
        self.path.write_text(json.dumps(flat))
        named = {"fingerprint": flat["fingerprint"], "image_ids": flat["image_ids"], "cpusets": flat["cpusets"],
                 "limits": {}, "overrides": {}, "parameters": {}, "prereg_cell": "open-100"}
        with self.assertRaisesRegex(perfkit.CheckFailed, "prereg_cell differs.*no cells"):
            perfkit.check_prereg(self.path, named)
        del named["prereg_cell"]
        perfkit.check_prereg(self.path, named)

    def test_fingerprint_and_image_ids_stay_top_level_and_cpusets_follow_the_cell_when_named(self):
        # Fails when a cell may replace the fingerprint or image ids, or when a cell's cpusets are ignored.
        body = copy.deepcopy(self.body)
        body["cells"]["open-100"]["fingerprint"] = "e" * 64
        body["cells"]["open-100"]["image_ids"] = {"control-api": "sha256:9"}
        body["cells"]["open-100"]["cpusets"] = dict(body["cpusets"], **{"control-api": "0-1,14-15"})
        self.path.write_text(json.dumps(body))
        run = _run_view(body, "open-100")
        with self.assertRaisesRegex(perfkit.CheckFailed, "cpusets differs"):
            perfkit.check_prereg(self.path, run)
        run["cpusets"] = dict(body["cells"]["open-100"]["cpusets"])
        perfkit.check_prereg(self.path, run)
        self.assertEqual(perfkit.cell_view(body, "open-100")["fingerprint"], "f" * 64)
        self.assertEqual(perfkit.cell_view(body, "open-100")["image_ids"], {"control-api": "sha256:1"})


class PairsCellAndRepeatTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.path = base / "prereg.json"
        self.images = tm._lab_images()
        self.images_path = base / "images.json"
        self.images_path.write_text(json.dumps(self.images))
        ids = {rec["tag"]: rec["image_id"] for rec in self.images}
        self.body = _cells_prereg(image_ids=ids)
        self.path.write_text(json.dumps(self.body))
        self.calls = []

    def runner(self, label, **kwargs):
        self.calls.append((label, kwargs))
        return 0

    def variants(self):
        return {"A": {"image_set": "go", "images": str(self.images_path)},
                "B": {"image_set": "java", "images": str(self.images_path)}}

    def test_pairs_and_first_come_from_the_cell_and_every_call_names_it(self):
        # Fails when run_pairs reads pairs/first from the top level, or drops prereg_cell from a runner call.
        perfkit.run_pairs(self.path, self.variants(), 3, "B", label_prefix="lab-", run_measurement=self.runner,
                          cell="open-1000")
        self.assertEqual([label for label, _ in self.calls],
                         ["lab-p0-b", "lab-p0-a", "lab-p1-a", "lab-p1-b", "lab-p2-b", "lab-p2-a"])
        for _label, kwargs in self.calls:
            self.assertEqual(kwargs["prereg_cell"], "open-1000")
            self.assertEqual(kwargs["parameters"], self.body["cells"]["open-1000"]["parameters"])
            self.assertEqual(kwargs["override_kwargs"], {"gateway_mem_limit_mib": 512,
                                                         "control_api_mem_limit_mib": 384})
            self.assertEqual(kwargs["n"], 3)
        self.calls.clear()
        with self.assertRaisesRegex(perfkit.CheckFailed, "pairs differs"):
            perfkit.run_pairs(self.path, self.variants(), 2, "A", label_prefix="lab-",
                              run_measurement=self.runner, cell="open-1000")
        with self.assertRaisesRegex(perfkit.CheckFailed, "prereg_cell differs"):
            perfkit.run_pairs(self.path, self.variants(), 2, "A", label_prefix="lab-",
                              run_measurement=self.runner)
        with self.assertRaisesRegex(perfkit.CheckFailed, "prereg_cell differs"):
            perfkit.run_pairs(self.path, self.variants(), 2, "A", label_prefix="lab-",
                              run_measurement=self.runner, cell="idle-0")
        self.assertEqual(self.calls, [])

    def test_single_pair_repeat_runs_pair_k_in_its_order_and_records_k(self):
        # Fails when only_pairs is ignored, starts at pair 0's order, or records another index or count.
        perfkit.run_pairs(self.path, self.variants(), 2, "A", label_prefix="lab-t2-",
                          run_measurement=self.runner, cell="open-100", only_pairs=[1])
        self.assertEqual([(label, kw["side"], kw["pair"], kw["n"], kw["first"]) for label, kw in self.calls], [
            ("lab-t2-p1-b", "java", 1, 2, "A"),
            ("lab-t2-p1-a", "go", 1, 2, "A"),
        ])
        self.calls.clear()
        perfkit.run_pairs(self.path, self.variants(), 2, "A", label_prefix="lab-t3-",
                          run_measurement=self.runner, cell="open-100", only_pairs=[0])
        self.assertEqual([label for label, _ in self.calls], ["lab-t3-p0-a", "lab-t3-p0-b"])

    def test_bad_only_pairs_start_nothing(self):
        # Fails when an index outside the preregistered pairs, a repeated index or an empty list is accepted.
        for bad in ([2], [-1], [0, 0], [], ["1"], [True]):
            with self.assertRaises(perfkit.SetupError, msg=repr(bad)):
                perfkit.run_pairs(self.path, self.variants(), 2, "A", label_prefix="lab-",
                                  run_measurement=self.runner, cell="open-100", only_pairs=bad)
        self.assertEqual(self.calls, [])

    def test_a_frozen_call_carries_no_new_key(self):
        # Fails when run_pairs without cell or only_pairs changes the runner call (P4-1, P4-15 unaffected).
        flat = {"kind": "go-vs-java", "fingerprint": "f" * 64,
                "image_ids": {rec["tag"]: rec["image_id"] for rec in self.images},
                "cpusets": {"control-api": "0-1"}, "limits": {"control-api": {"memory": 1}},
                "overrides": {}, "parameters": {"pairs": 1, "first": "A"}}
        self.path.write_text(json.dumps(flat))
        perfkit.run_pairs(self.path, self.variants(), 1, "A", label_prefix="lab-", run_measurement=self.runner)
        self.assertEqual(len(self.calls), 2)
        for _label, kwargs in self.calls:
            self.assertEqual(set(kwargs), {
                "side", "kind", "device_side", "override_kwargs", "prereg_path", "planned_digest", "pair", "n",
                "first", "parameters", "variant", "images_id", "root", "env", "manifest",
                "experiment_parameters", "measure"})

    def test_default_runner_forwards_the_cell(self):
        # Fails when _run_pair_measurement drops prereg_cell on its way to run_measurement.
        seen = []
        swap = tm._Swap()
        swap.set(perfkit, "run_measurement", lambda label, **kw: seen.append((label, kw.get("prereg_cell"))) or 0)
        try:
            perfkit.run_pairs(self.path, self.variants(), 2, "A", label_prefix="lab-", cell="open-100",
                              only_pairs=[0])
            perfkit._run_pair_measurement("lab-x", side="go", kind="go-vs-java", n=1, first="A", pair=0,
                                          planned_digest="d")
        finally:
            swap.restore()
        self.assertEqual(seen, [("lab-p0-a", "open-100"), ("lab-p0-b", "open-100"), ("lab-x", None)])


class ControlApiMemoryTest(unittest.TestCase):
    def test_override_document_and_both_control_api_keys(self):
        # Fails when control_api_mem_limit_mib does not reach services.control-api.mem_limit, or when the
        # control_api_cpus branch assigns the whole control-api entry and drops the memory key.
        made = perfkit.make_override(control_api_mem_limit_mib=384)
        self.assertEqual(made["document"], {"services": {"control-api": {"mem_limit": "384m"}}})
        self.assertEqual(made["parameters"], {"control_api_mem_limit_mib": 384})
        both = perfkit.make_override(control_api_mem_limit_mib=384, control_api_cpus=2,
                                     cpuset_plan="control-api-2cpu", gateway_mem_limit_mib=512)
        self.assertEqual(both["document"]["services"]["control-api"],
                         {"mem_limit": "384m", "cpus": 2, "cpuset": "0-1,14-15"})
        self.assertEqual(both["document"]["services"]["gateway-a"], {"mem_limit": "512m"})
        self.assertIn("control_api_mem_limit_mib", perfkit.OVERRIDE_KEYS)
        self.assertIn("control_api_mem_limit_mib", perfkit.VARIANT_KEYS)
        for bad in (0, -1, "384", 384.0, True):
            with self.assertRaisesRegex(perfkit.SetupError, "control_api_mem_limit_mib"):
                perfkit.make_override(control_api_mem_limit_mib=bad)

    def test_go_against_java_pair_differing_in_it_is_refused(self):
        # Fails when a pair whose halves differ in the control-api memory override passes check_pair.
        base = {"fingerprint": "f", "parameters": {"mode": "open"}, "device_side": "go"}
        go = dict(base, image_set="go", overrides={"control_api_mem_limit_mib": 384})
        java = dict(base, image_set="java", overrides={"control_api_mem_limit_mib": 384})
        perfkit.check_pair(go, java, {"kind": "go-vs-java"})
        java["overrides"] = {"control_api_mem_limit_mib": 448}
        with self.assertRaisesRegex(perfkit.CheckFailed, "overrides differ"):
            perfkit.check_pair(go, java, {"kind": "go-vs-java"})

    def test_java_only_variant_steps_the_control_api_limit(self):
        # Fails when a java-only prereg with variant_key control_api_mem_limit_mib does not move the expected
        # control-api memory, or when the flat-key helpers do not know the key.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "prereg.json"
        limits = _lab_limits()
        body = {"kind": "java-only", "variant_key": "control_api_mem_limit_mib", "variants": {"A": 256, "B": 384},
                "fingerprint": "f", "image_ids": {}, "cpusets": {}, "limits": limits,
                "overrides": {"control_api_mem_limit_mib": 256}, "parameters": {"pairs": 1, "first": "A"}}
        path.write_text(json.dumps(body))
        run = {"variant": "B", "fingerprint": "f", "image_ids": {}, "cpusets": {}, "limits": copy.deepcopy(limits),
               "overrides": {"control_api_mem_limit_mib": 384}, "parameters": {"pairs": 1, "first": "A"}}
        run["limits"]["control-api"]["memory"] = 384 * MIB
        perfkit.check_prereg(path, run)
        run["limits"]["control-api"]["memory"] = 256 * MIB
        with self.assertRaisesRegex(perfkit.CheckFailed, "limits differs"):
            perfkit.check_prereg(path, run)
        flat = perfkit._flat({"image_set": "java", "overrides": {"control_api_mem_limit_mib": 384}})
        self.assertEqual(flat["control_api_mem_limit_mib"], 384)
        self.assertEqual(perfkit._parameter_value({"overrides": {"control_api_mem_limit_mib": 384}},
                                                  "control_api_mem_limit_mib"), 384)

    def test_hand_written_override_may_set_the_control_api_memory(self):
        # Fails when check_override_file still refuses the now preregistered control-api mem_limit, or starts
        # accepting another control-api key.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        good = pathlib.Path(tmp.name) / "good.yml"
        good.write_text("services:\n  control-api:\n    mem_limit: \"384m\"\n")
        perfkit.check_override_file(good)
        bad = pathlib.Path(tmp.name) / "bad.yml"
        bad.write_text("services:\n  control-api:\n    pids_limit: 64\n")
        with self.assertRaises(perfkit.SetupError):
            perfkit.check_override_file(bad)


def _merging_compose(events):
    """compose config with the run's override applied to mem_limit, cpus and cpuset; up and down recorded."""
    def run(argv, _env):
        if "config" in argv:
            config = json.loads(tm._config_text())
            files = [argv[i + 1] for i, item in enumerate(argv) if item == "-f"]
            for name in files:
                if pathlib.Path(name).name == "override.yml":
                    document = json.loads(pathlib.Path(name).read_text())
                    for service, body in document["services"].items():
                        if "mem_limit" in body:
                            config["services"][service]["mem_limit"] = int(body["mem_limit"][:-1]) * MIB
            return 0, json.dumps(config), ""
        if "down" in argv:
            events.append("down")
            return 0, "", ""
        if "up" in argv:
            events.append("up")
            return 0, "", ""
        raise AssertionError(list(argv))
    return run


class RunMeasurementTest(unittest.TestCase):
    """run_measurement with every Docker call faked (test_measure's fakes)."""

    def setUp(self):
        self.root = tm._git_root()
        self.addCleanup(lambda: shutil.rmtree(self.root))
        # Nothing the attempts write may change the fingerprint the prereg names.
        (self.root / ".gitignore").write_text("*\n")
        self.ledger = self.root / "ledger.jsonl"
        self.lock = self.root / "lab.lock"
        self.rows = tm._lab_images()

    def _run(self, label, *, override_kwargs=None, memory=None, memory_max=None, **extra):
        events = []
        project = perfkit.labkit.project_name(label)
        infos = tm._infos(project, tm._image_ids_for(self.rows, "go", "go"))
        for service, value in (memory or {}).items():
            infos[service]["HostConfig"]["Memory"] = value
        files = tm._cgroup_files(infos)
        for service, value in {**(memory or {}), **(memory_max or {})}.items():
            pid = infos[service]["_pid"]
            files[f"/sys/fs/cgroup/measured/{pid}/memory.max"] = f"{value}\n"
        by_id = {info["Id"]: info for info in infos.values()}
        by_tag = {rec["tag"]: rec["image_id"] for rec in self.rows}
        swap = tm._Swap()
        swap.set(perfkit.labkit, "refuse_existing_project", lambda _project: None)
        swap.set(perfkit.labkit, "residual_problems", lambda _project: [])
        swap.set(perfkit, "inspect_project_containers", lambda _project, capture=None: infos)
        swap.set(perfkit, "docker_inspect_container", lambda container_id, capture=None: by_id[container_id])
        swap.set(perfkit, "read_host_text", lambda path: files[path])
        swap.set(perfkit, "http_status", lambda url, timeout=2: 200)
        swap.set(perfkit, "start_samplers", lambda attempt, containers, out_dir, **kw: events.append("samplers"))
        swap.set(perfkit, "stop_samplers", lambda attempt, timeout=10: None)
        try:
            code = perfkit.run_measurement(
                label, side="go", root=self.root, ledger=self.ledger, lock=self.lock, env={},
                images=self.rows, inspect_image=lambda tag: by_tag[tag], run_compose=_merging_compose(events),
                measure=lambda current, records: events.append("measure"),
                set_affinity=lambda _pid, cpus: None, get_affinity=lambda _pid: set(perfkit.RUNNER_CPUS),
                save_host_state=tm._save_host_state([]), override_kwargs=override_kwargs, **extra,
            )
        finally:
            swap.restore()
        path = self.root / "build" / "perf" / label / "run.json"
        record = json.loads(path.read_text()) if path.is_file() else None
        return code, events, record

    def test_control_api_override_reaches_the_stack_check_and_verified_stack_records_what_was_read(self):
        # Fails when the expected limits ignore control_api_mem_limit_mib (the stack check would refuse a
        # 384 MiB container), or when run.json lacks verified_stack or records expected values instead of read ones.
        code, events, record = self._run("lab-cam", override_kwargs={"control_api_mem_limit_mib": 384},
                                         memory={"control-api": 384 * MIB})
        self.assertEqual(code, 0, record and record.get("failure"))
        self.assertEqual(events, ["up", "samplers", "measure", "down"])
        seen = record["verified_stack"]
        self.assertEqual(seen["control-api"]["HostConfig"]["Memory"], 402653184)
        self.assertEqual(seen["control-api"]["cgroup"]["memory.max"], "402653184")
        self.assertEqual(seen["gateway-a"]["cgroup"]["memory.max"], "268435456")
        self.assertEqual(seen["control-api"]["cgroup"]["cpu.max"], "100000 100000")
        self.assertIsNone(seen["migrate"]["cgroup"])
        self.assertEqual(seen["migrate"]["exit_code"], 0)
        self.assertEqual(sorted(seen), sorted(perfkit.STACK_SERVICES))
        self.assertEqual(record["overrides"], {"control_api_mem_limit_mib": 384})
        # Without the override the same 384 MiB container is refused: the check really compares.
        code, events, record = self._run("lab-cam-off", memory={"control-api": 384 * MIB})
        self.assertNotEqual(code, 0)
        self.assertIn("control-api memory differs", record["failure"]["error"])
        self.assertEqual(record["verified_stack"]["control-api"]["HostConfig"]["Memory"], 402653184)

    def test_a_refused_memory_max_is_what_the_record_shows(self):
        # Fails when verified_stack is written only after a successful check (a refusal would leave no reading).
        code, _events, record = self._run("lab-cam-cg", override_kwargs={"control_api_mem_limit_mib": 384},
                                          memory={"control-api": 384 * MIB}, memory_max={"control-api": 268435456})
        self.assertNotEqual(code, 0)
        self.assertIn("control-api memory.max differs", record["failure"]["error"])
        self.assertEqual(record["verified_stack"]["control-api"]["cgroup"]["memory.max"], "268435456")
        self.assertEqual(record["verified_stack"]["control-api"]["HostConfig"]["Memory"], 402653184)

    def _prereg(self, cell_overrides, cell_memory=None):
        limits = _lab_limits()
        for service, value in (cell_memory or {}).items():
            limits[service]["memory"] = value
        body = {
            "kind": "go-vs-java",
            "fingerprint": perfkit.labkit.fingerprint(self.root),
            "image_ids": {rec["tag"]: rec["image_id"] for rec in self.rows},
            "cpusets": {name: perfkit.PLANS["lab"][name] for name in perfkit.STACK_SERVICES},
            "cells": {"c384": {"parameters": {"mode": "open"}, "overrides": cell_overrides, "limits": limits}},
        }
        path = self.root / "prereg.json"
        raw = json.dumps(body).encode()
        path.write_bytes(raw)
        return path, hashlib.sha256(raw).hexdigest()

    def test_prereg_cell_is_checked_before_up_and_recorded(self):
        # Fails when run_measurement ignores prereg_cell (the cell's limits would not be compared), does not record
        # it, or starts compose for a run that differs from its cell.
        path, digest = self._prereg({"control_api_mem_limit_mib": 384}, {"control-api": 384 * MIB})
        code, events, record = self._run(
            "lab-cell", override_kwargs={"control_api_mem_limit_mib": 384}, memory={"control-api": 384 * MIB},
            prereg_path=path, prereg_cell="c384", planned_digest=digest, parameters={"mode": "open"})
        self.assertEqual(code, 0, record.get("failure"))
        self.assertEqual(record["prereg_cell"], "c384")
        self.assertEqual(record["prereg_sha256"], digest)
        self.assertEqual(record["limits"]["control-api"]["memory"], 384 * MIB)
        code, events, record = self._run(
            "lab-cell-drift", override_kwargs={"control_api_mem_limit_mib": 320},
            prereg_path=path, prereg_cell="c384", planned_digest=digest, parameters={"mode": "open"})
        self.assertNotEqual(code, 0)
        self.assertIn("limits differs", record["failure"]["error"])
        self.assertNotIn("up", events)

    def test_cells_without_a_cell_and_a_changed_prereg_start_nothing(self):
        # Fails when a prereg with cells accepts a run naming none, or when a prereg.json changed after scheduling
        # reaches compose.
        path, digest = self._prereg({})
        code, events, record = self._run("lab-nocell", prereg_path=path, planned_digest=digest,
                                         parameters={"mode": "open"})
        self.assertEqual(code, 2)
        self.assertEqual(events, [])
        self.assertIsNone(record)
        path.write_text(path.read_text() + " ")
        code, events, record = self._run("lab-changed", prereg_path=path, prereg_cell="c384",
                                         planned_digest=digest, parameters={"mode": "open"})
        self.assertNotEqual(code, 0)
        self.assertIn("prereg changed after scheduling", record["failure"]["error"])
        self.assertEqual(events, [])
        with self.assertRaisesRegex(perfkit.SetupError, "prereg_cell needs prereg_path"):
            self._run("lab-cell-only", prereg_cell="c384")


class StartupPreregTest(unittest.TestCase):
    """startup --prereg through test_startup's fakes (one control-api attempt, reps 1, AB)."""

    def setUp(self):
        self.root = ts._git_root()
        (self.root / ".gitignore").write_text("*\n")
        self.saved_root = ts._git_root
        ts._git_root = lambda: self.root
        self.addCleanup(self._restore)
        self.real_execute = startup.execute
        rows = [{"service": service, "side": side, "tag": f"{service}-{side}", "image_id": f"sha256:{service}-{side}"}
                for service in ("control-api", "dispatcher", "stream-gateway", "device-sim") for side in ("go", "java")]
        limits = {name: {"cpuset": perfkit.PLANS["lab"][name], "nano_cpus": 1_000_000_000, "memory": 268435456,
                         "pids_limit": 128} for name in perfkit.STACK_SERVICES}
        self.body = {
            "kind": "go-vs-java",
            "fingerprint": perfkit.labkit.fingerprint(self.root),
            "image_ids": {rec["tag"]: rec["image_id"] for rec in rows},
            "cpusets": {name: perfkit.PLANS["lab"][name] for name in perfkit.STACK_SERVICES},
            "cells": {"su-control-api": {
                "parameters": {"mode": "service", "service": "control-api", "reps": 1, "order": "AB"},
                "overrides": {}, "limits": limits}},
        }
        self.path = pathlib.Path(tempfile.mkdtemp()) / "prereg.json"
        self.addCleanup(lambda: shutil.rmtree(self.path.parent))

    def _restore(self):
        ts._git_root = self.saved_root
        startup.execute = self.real_execute
        shutil.rmtree(self.root, ignore_errors=True)

    def _execute(self, label, body=None, cell="su-control-api", **kwargs):
        raw = json.dumps(body or self.body).encode()
        self.path.write_bytes(raw)
        real = self.real_execute

        def with_prereg(*args, **kw):
            return real(*args, prereg=str(self.path), cell=cell, **kw)

        startup.execute = with_prereg
        harness = ts.ServiceVerificationTest("test_repetition_records_the_expected_image_and_verified_names")
        code, record, started, rows = harness._execute(label, **kwargs)
        return code, record, started, rows, hashlib.sha256(raw).hexdigest()

    def test_prereg_is_recorded_and_matches(self):
        # Fails when startup does not record prereg_sha256/prereg_cell or the compared fields, or when the
        # per-repetition verified_stack is missing or holds expected values instead of read ones.
        code, record, started, rows, digest = self._execute("lab-su-ok")
        self.assertEqual(code, 0, record.get("failure"))
        self.assertEqual(record["prereg_sha256"], digest)
        self.assertEqual(record["prereg_cell"], "su-control-api")
        self.assertEqual(record["parameters"], {"mode": "service", "service": "control-api", "reps": 1, "order": "AB"})
        self.assertEqual(len(started), 2)
        for row in rows:
            seen = row["verified_stack"]
            self.assertEqual(sorted(seen), ["control-api", "migrate", "postgres", "redis"])
            self.assertEqual(seen["control-api"]["HostConfig"]["Memory"], 268435456)
            self.assertEqual(seen["control-api"]["cgroup"]["memory.max"], "268435456")
            self.assertEqual(seen["control-api"]["image_id"], f"sha256:control-api-{row['side']}")

    def test_each_mismatch_is_refused_before_the_first_start(self):
        # Fails when startup compares a field less: parameters, fingerprint, image ids, cpusets or limits.
        cases = []
        for field in ("parameters", "fingerprint", "image_ids", "cpusets", "limits"):
            body = copy.deepcopy(self.body)
            if field == "parameters":
                body["cells"]["su-control-api"]["parameters"]["reps"] = 5
            elif field == "fingerprint":
                body["fingerprint"] = "0" * 64
            elif field == "image_ids":
                body["image_ids"]["control-api-go"] = "sha256:other"
            elif field == "cpusets":
                body["cpusets"]["control-api"] = "0-1,14-15"
            else:
                body["cells"]["su-control-api"]["limits"]["control-api"]["memory"] = 1
            cases.append((field, body))
        for index, (field, body) in enumerate(cases):
            code, record, started, _rows, _digest = self._execute(f"lab-su-bad{index}", body=body)
            self.assertNotEqual(code, 0, field)
            self.assertIn(f"{field} differs", record["failure"]["error"])
            self.assertEqual(record["failure"]["step"], "prereg-check")
            self.assertEqual(started, [], field)

    def test_changed_prereg_and_unknown_cell_are_refused(self):
        # Fails when a prereg.json rewritten after the planned digest was read is accepted, or a missing cell starts.
        raw = json.dumps(self.body).encode()
        self.path.write_bytes(raw)
        real = self.real_execute
        original = startup.perfkit.read_prereg
        calls = []

        def read(path):
            calls.append(path)
            if len(calls) == 2:  # the read inside the attempt, after the planned one
                pathlib.Path(path).write_text("{}")
            return original(path)

        startup.execute = lambda *args, **kw: real(*args, prereg=str(self.path), cell="su-control-api", **kw)
        startup.perfkit.read_prereg = read
        harness = ts.ServiceVerificationTest("test_repetition_records_the_expected_image_and_verified_names")
        try:
            code, record, started, _rows = harness._execute("lab-su-changed")
        finally:
            startup.perfkit.read_prereg = original
            startup.execute = real
        self.assertEqual(len(calls), 2)
        self.assertNotEqual(code, 0)
        self.assertIn("prereg changed after scheduling", record["failure"]["error"])
        self.assertEqual(started, [])
        self.path.write_bytes(raw)
        with self.assertRaisesRegex(perfkit.SetupError, "no cell su-gateway-a"):
            real("service", "control-api", "lab-su-cell", 1, "AB", self.root, images="x.json",
                 prereg=str(self.path), cell="su-gateway-a")

    def test_counted_p4_5_label_needs_prereg_and_cell_needs_prereg(self):
        # Fails when startup lets a counted p4-5- label run without --prereg, or --cell without --prereg.
        with self.assertRaisesRegex(perfkit.SetupError, "needs --prereg"):
            self.real_execute("service", "control-api", "p4-5-su-x", 1, "AB", self.root, images="x.json")
        with self.assertRaisesRegex(perfkit.SetupError, "--cell needs --prereg"):
            self.real_execute("service", "control-api", "lab-x", 1, "AB", self.root, images="x.json", cell="c")
        self.assertTrue(startup.prereg_required("p4-5-su-x"))
        self.assertFalse(startup.prereg_required("p4-5-cal-x"))
        self.assertFalse(startup.prereg_required("p4-16-su-x"))


if __name__ == "__main__":
    unittest.main()
