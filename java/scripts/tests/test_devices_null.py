"""devices: null is an empty list in lab-failover online() and in the console-e2e device loop.

No Docker and no network. console-e2e's loop sits inside run(); the test patches the steps around it and drives run().
"""
import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import scriptload

failover = scriptload.script("lab-failover")
console = scriptload.script("console-e2e")


class DevicesNullTest(unittest.TestCase):
    def test_lab_failover_online_treats_null_and_missing_as_not_online(self):
        online_ids = [{"device_id": device, "state": "ONLINE"} for device in failover.DEVICE_IDS]

        def check(payload, expected):
            def http(base, path, body=None, timeout=5):
                self.assertEqual(path, "/v1/devices")
                self.assertEqual(base, "http://lab")
                return 200, payload

            with patch.object(failover, "http", http):
                self.assertIs(failover.online("http://lab"), expected)

        check({"devices": None}, False)
        check({}, False)
        check({"devices": online_ids}, True)

    def test_console_e2e_device_loop_treats_null_and_missing_as_not_online(self):
        online_ids = [{"device_id": device, "state": "ONLINE"} for device in console.FLOOR_DEVICES]
        self.assertEqual(self._devices({"devices": None}), {"status": 200, "online": []})
        self.assertEqual(self._devices({}), {"status": 200, "online": []})
        self.assertEqual(self._devices({"devices": online_ids}),
                         {"status": 200, "online": sorted(console.FLOOR_DEVICES)})

    def _devices(self, payload):
        """Drive console-e2e run() until the device loop records its last poll. Returns that poll."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        out = root / "out"
        clock = {"now": 0.0, "jump": False}

        def monotonic():
            if clock["jump"]:
                clock["now"] += 1000.0
            return clock["now"]

        def fetch(url, token=None, timeout=5):
            if url.endswith("/api/v1/devices"):
                clock["jump"] = True
                return 200, json.dumps(payload).encode()
            if url.endswith("/healthz"):
                return 200, b"ok"
            return 200, b"<html></html>"

        def capture(command, cwd=None, timeout=120, env=None, attempt=None):
            if "config" in command and "--format" in command:
                return 0, '{"services": {}}', ""
            if "cat" in command:
                return 0, "<html></html>", ""
            return 0, "ws_terminal_status=SUCCEEDED\n", ""

        args = console.parser().parse_args([
            "--label", "fx19-ce-null",
            "--image-set", "go",
            "--out", str(out),
            "--ledger", str(root / "ledger.jsonl"),
            "--lock", str(root / "lab.lock"),
            "--lock-timeout", "5",
        ])
        with patch.object(console, "fetch", fetch), \
                patch.object(console.time, "monotonic", monotonic), \
                patch.object(console.time, "sleep", lambda *a, **k: None), \
                patch.object(console.labkit, "capture", capture), \
                patch.object(console.labkit, "run_logged", lambda *a, **k: 0), \
                patch.object(console.labkit, "refuse_existing_project", lambda project: None), \
                patch.object(console.labkit, "save_host_state", lambda *a, **k: 0), \
                patch.object(console.labkit, "tool_versions", lambda: {"docker": "29", "compose": "2"}), \
                patch.object(console.labkit, "sha256_file", lambda path: "0" * 64), \
                patch.object(console.labkit, "fingerprint", lambda root: "f" * 64), \
                patch.object(console.labkit, "git_head", lambda root: "0" * 40), \
                patch.object(console.labkit, "git_status", lambda root: ""), \
                patch.object(console.lab_run, "resolve_ids", lambda attempt, names: {name: "sha256:fake" for name in names}), \
                patch.object(console.lab_run, "observe_provenance", lambda *a, **k: []), \
                patch.object(console.lab_run, "make_cleanup", lambda *a, **k: (lambda attempt: [])):
            console.run(args)
        checks = out / "checks.json"
        detail = "no run.json"
        run_file = out / "run.json"
        if run_file.is_file():
            failure = (json.loads(run_file.read_text()).get("failure") or {}).get("error")
            detail = f"failure: {failure}"
        self.assertTrue(checks.is_file(), detail)
        recorded = json.loads(checks.read_text())["devices"]
        return {"status": recorded["status"], "online": recorded["online"]}


if __name__ == "__main__":
    unittest.main()
