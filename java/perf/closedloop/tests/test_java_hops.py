import copy
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import support
closedloop = support.load_closedloop()
import perfstack


class JavaPair(unittest.TestCase):
    def drive(self, root, *, partial=False, aa=False):
        kit = perfstack.load_perfkit(support.repo_root())
        key = "java_opts_append[control-api,dispatcher]"
        values = {"A": "-Dproperty=one", "B": "-Dproperty=one" if aa else "-Dproperty=two"}
        kind = "java-aa" if aa else "java-only"
        cell = {"kind": kind, "variant_key": key, "variants": values, "overrides": {}}
        prereg = root / "prereg.json"
        prereg.write_text(json.dumps({"cells": {"candidate": cell}}))
        seen = []

        def measurement(label, **kwargs):
            letter = kwargs["variant"]
            seen.append((letter, kwargs["kind"], kwargs["side"], kwargs["device_side"]))
            overrides = copy.deepcopy(kwargs["override_kwargs"])
            if partial and letter == "B":
                overrides["java_opts_append"]["dispatcher"] = values["A"]
            record = {"side": "java", "variant": letter, "kind": kind, "images": "images.json",
                      "device_side": "go", "overrides": overrides, "parameters": {}}
            return kwargs["measure"](SimpleNamespace(out=root, record=record), {})

        side = perfstack.make_run_side(kit, root=root, images="images.json", aa=False, java_kind=kind,
                cell="candidate", pair_count=1, first="A", prereg=prereg, parameters={}, pin=lambda: [],
                sleep=lambda _: None, getaffinity=lambda _: [], setaffinity=lambda *args: None)
        with patch.object(kit, "run_measurement", measurement), patch.object(perfstack, "build_stack",
                return_value=SimpleNamespace()), patch.object(perfstack, "read_run_config", return_value={}):
            for letter in ("A", "B"):
                side(letter, "p6-1-st-pair-" + letter.lower(), lambda stack: closedloop.WorkloadResult([]),
                     pair=0, planned_digest=closedloop.prereg_digest(prereg))
        return seen

    def test_java_only_and_aa_use_java_services_and_go_devices(self):
        with tempfile.TemporaryDirectory() as tmp:
            for aa, kind in ((False, "java-only"), (True, "java-aa")):
                self.assertEqual(self.drive(Path(tmp), aa=aa), [(v, kind, "java", "go") for v in ("A", "B")])

    def test_half_switched_pair_fails_on_observed_values(self):
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(Exception, "differs"):
            self.drive(Path(tmp), partial=True)

    def side(self, kit, root, cell, hop_readout=False):
        prereg = root / "prereg.json"
        prereg.write_text(json.dumps({"cells": {"c": cell}}))
        side = perfstack.make_run_side(kit, root=root, images="images.json", aa=False, java_kind=cell["kind"],
                cell="c", pair_count=1, first="A", prereg=prereg, parameters={}, pin=lambda: [],
                sleep=lambda _: None, getaffinity=lambda _: [], setaffinity=lambda *args: None,
                hop_readout=hop_readout)
        return side, closedloop.prereg_digest(prereg)

    def test_confirming_comparison_runs_each_commits_images_and_refuses_a_mixed_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for letter in "ab":
                (root / f"{letter}.json").write_text(json.dumps([
                    {"service": s, "side": "java", "git_sha": letter * 40, "fingerprint": letter * 64}
                    for s in ("control-api", "dispatcher")]))
            kit = perfstack.load_perfkit(support.repo_root())
            cell = {"kind": "java-only", "variant_key": "image_set", "two_commits": True, "overrides": {},
                    "variants": {v: {"images": f"{v.lower()}.json", "image_ids": {}} for v in ("A", "B")}}
            seen = []

            def measurement(label, **kwargs):
                record = {"side": "java", "variant": kwargs["variant"], "kind": "java-only", "device_side": "go",
                          "images": kwargs["images"], "image_ids": {}, "overrides": {}, "parameters": {}}
                kwargs["measure"](SimpleNamespace(out=root, record=record), {})
                seen.append((record["images"], record["comparison_images"]))

            with patch.object(kit, "run_measurement", measurement), patch.object(perfstack, "build_stack",
                    return_value=SimpleNamespace()), patch.object(perfstack, "read_run_config", return_value={}):
                side, digest = self.side(kit, root, cell)
                for letter in ("A", "B"):
                    side(letter, "p6-1-st-x-" + letter.lower(), lambda _: closedloop.WorkloadResult([]), pair=0,
                         planned_digest=digest)
                both = {v: {"git_sha": v.lower() * 40, "fingerprint": v.lower() * 64} for v in ("A", "B")}
                self.assertEqual(seen, [("a.json", both), ("b.json", both)])
                mixed = json.loads((root / "b.json").read_text())
                mixed[0]["git_sha"] = "a" * 40
                (root / "b.json").write_text(json.dumps(mixed))
                with self.assertRaisesRegex(Exception, "one commit"):
                    side("A", "p6-1-st-x-a", lambda _: closedloop.WorkloadResult([]), pair=0, planned_digest=digest)

    def test_hop_readout_joins_the_workloads_own_commands_before_teardown(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            kit = perfstack.load_perfkit(support.repo_root())
            cell = {"kind": "java-only", "variant_key": "java_opts_append.dispatcher", "overrides": {},
                    "variants": {"A": "-Dp=1", "B": "-Dp=2"}}
            row = SimpleNamespace(command_id="x", failure_kind=None, final_status="PENDING_TRANSPORT",
                                  wall_submit_start_ns=1_000_000, wall_submit_response_ns=3_000_999)
            stored = [("commands", dict(status="PENDING_TRANSPORT", device_id="d", created_us=2000, updated_us=2000)),
                      ("outbox", dict(kind="command.created", business_key="command:x:created", created_us=2000,
                                      published_us=None, status="PENDING_TRANSPORT"))]
            text = "\n".join(json.dumps({"table": t, "row": dict(r, id="x")}) for t, r in stored)
            stack = SimpleNamespace(sql=lambda query: text if "command_attempts" in query else None)

            def measurement(label, **kwargs):
                record = {"side": "java", "variant": "A", "kind": "java-only", "overrides": {}, "parameters": {}}
                kwargs["measure"](SimpleNamespace(out=root, record=record), {})

            with patch.object(kit, "run_measurement", measurement), patch.object(perfstack, "build_stack",
                    return_value=stack), patch.object(perfstack, "read_run_config", return_value={}):
                side, digest = self.side(kit, root, cell, hop_readout=True)
                side("A", "p6-1-st-x-a", lambda _: closedloop.WorkloadResult([row]), pair=0, planned_digest=digest)
            segments = json.loads((root / "hop-segments.json").read_text())["steady"]["segments_us"]
            self.assertEqual(segments["sent_us_to_answered_us"]["p50"], 2000)
            self.assertEqual(segments["sent_us_to_created_us"]["p50"], 1000)
