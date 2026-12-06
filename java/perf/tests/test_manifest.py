"""Manifest path, the appended line, and /proc starttime."""
import json
import os
import shutil
from unittest.mock import patch
import pathlib
import tempfile
import unittest

import scriptload

perfkit = scriptload.perfkit
# comm contains a space and a parenthesis. starttime is the 20th field after the last ")".
STAT = "4242 (worker (a b)) S 11 22 33 44 55 66 1 2 3 4 5 6 7 8 9 10 11 12 345678 99 100\n"


class ManifestTest(unittest.TestCase):
    def test_counted_prefix_without_the_variable_is_refused(self):
        # Fails when a p4-4-, p4-5- or p4-7- attempt starts with FRJ_PERF_MANIFEST unset.
        # An explicit path does not bypass that refusal. It does override the variable once set.
        for label in ("p4-4-a", "p4-5-a", "p4-7-a"):
            with self.assertRaises(perfkit.SetupError) as raised:
                perfkit.resolve_manifest(label, "/x/manifest", {})
            self.assertIn("FRJ_PERF_MANIFEST", str(raised.exception))
            self.assertNotIn("/x/manifest", str(raised.exception))
        self.assertEqual(
            perfkit.resolve_manifest("p4-4-a", "/x/other", {"FRJ_PERF_MANIFEST": "/x/manifest"}),
            "/x/other")
        self.assertEqual(
            perfkit.resolve_manifest("p4-1-a", "/x/manifest", {}),
            "/x/manifest")
        self.assertIsNone(perfkit.resolve_manifest("p4-1-a", None, {}))

    def test_each_runner_registers_before_ledger_start(self):
        from test_measure import _git_root
        from test_quiet import quiet
        from test_startup import startup

        root = _git_root()
        self.addCleanup(lambda: shutil.rmtree(root))
        for name in ("measurement", "startup"):
            label = "sample-" + name
            manifest = root / (label + ".manifest")
            ledger = root / (label + ".ledger")
            env = {"FRJ_PERF_MANIFEST": str(manifest), "FRJ_LAB_LEDGER": str(ledger)}
            observed = []

            def sample():
                rows = [json.loads(line) for line in manifest.read_text().splitlines()] if manifest.exists() else []
                lines = perfkit.labkit.read_ledger(ledger)
                hits = quiet.classify({"ledger_lines": lines + [{"label": label + "-foreign"}]}, rows, "sample-", {})
                observed.append(([r["event"] for r in lines], hits["detail"]["foreign_ledger_lines"], rows))

            original_start = perfkit.labkit.ledger_start
            def record_start(path, rec):
                original_start(path, rec)
                sample()

            def run_repetition(service, side, project, *args, **kwargs):
                rows = [json.loads(line) for line in manifest.read_text().splitlines()]
                self.assertIn(project, quiet.manifest_views(rows)[1])
                return {}, []

            hooks = dict(env=env, root=root, lock=root / "lock", set_affinity=lambda *_: None,
                         get_affinity=lambda _: set(perfkit.RUNNER_CPUS), save_host_state=lambda *_: 0)
            with patch.object(perfkit.labkit, "ledger_start", side_effect=record_start), \
                    patch.object(perfkit, "down", return_value=[]):
                if name == "startup":
                    with patch.object(startup, "run_service_repetition", side_effect=run_repetition):
                        code = startup.execute("service", "control-api", label, 1, "AB", images=[], **hooks)
                else:
                    code = perfkit.run_measurement(label, side="go", body=lambda _: 0, **hooks)
            self.assertEqual(code, 0)
            sample()
            self.assertEqual([events for events, _, _ in observed], [["start"], ["start", "end"]])
            for _, hits, rows in observed:
                self.assertEqual(hits, [{"label": label + "-foreign"}])
                self.assertIn((os.getpid(), perfkit.read_proc_starttime(os.getpid())), quiet.manifest_views(rows)[2])

    def test_starttime_uses_the_last_parenthesis(self):
        # Fails when the comm field's inner parenthesis ends the parse, so starttime is not 345678.
        self.assertEqual(perfkit.proc_starttime(STAT), "345678")

    def test_appended_line_names_utc_label_project_pid_and_starttime(self):
        # Fails when the manifest line drops starttime or reads it from the wrong stat field.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "manifest.jsonl"

        def read_text(stat_path):
            self.assertEqual(stat_path, "/proc/4242/stat")
            return STAT

        record = perfkit.manifest_append(
            path, "p4-1-a", "frj-p4-1-a", 4242, utc="2026-01-01T00:00:00Z", read_text=read_text)
        self.assertEqual(record["starttime"], "345678")
        line = path.read_text().splitlines()
        self.assertEqual(len(line), 1)
        body = json.loads(line[0])
        self.assertEqual(list(body), ["utc", "label", "project", "pid", "starttime"])
        self.assertEqual(body, {
            "utc": "2026-01-01T00:00:00Z",
            "label": "p4-1-a",
            "project": "frj-p4-1-a",
            "pid": 4242,
            "starttime": "345678",
        })


if __name__ == "__main__":
    unittest.main()
