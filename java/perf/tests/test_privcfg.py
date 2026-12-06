"""load_private refuses a missing variable, file or key and never reports a value."""
import json
import os
import pathlib
import tempfile
import unittest

import scriptload

privcfg = scriptload.load("perf_privcfg", os.path.join(scriptload.PERF, "privcfg.py"))
SENTINEL = "synthetic-secret-value"


def complete():
    return {
        "host_marker": "/x/marker",
        "other_build_lock": "/x/other/lock",
        "gpu_lock": "/x/gpu.lock",
        "other_worker_dir": "/x/other/running",
        "other_container_prefix": "otherdev-",
        "accept_lock": "/x/accept.lock",
        "checkouts": ["/x/checkout"],
        "log_dir": "/x/logs",
        "private_words": ["word-alpha"],
    }


class PrivateConfigTest(unittest.TestCase):
    def test_missing_variable_file_and_key_name_the_key_only(self):
        # Fails when a missing variable, file or key is accepted, or when the message contains a value.
        with self.assertRaises(privcfg.SetupError) as raised:
            privcfg.load_private(None, {})
        self.assertIn("FRJ_PERF_PRIVATE", str(raised.exception))
        self.assertNotIn(SENTINEL, str(raised.exception))

        missing = "/x/does-not-exist/private.json"
        with self.assertRaises(privcfg.SetupError) as raised:
            privcfg.load_private(missing, {})
        self.assertIn("FRJ_PERF_PRIVATE", str(raised.exception))
        self.assertNotIn(missing, str(raised.exception))

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "private.json"
        body = complete()
        del body["gpu_lock"]
        body["host_marker"] = SENTINEL
        path.write_text(json.dumps(body))
        with self.assertRaises(privcfg.SetupError) as raised:
            privcfg.load_private(str(path), {})
        message = str(raised.exception)
        self.assertIn("gpu_lock", message)
        self.assertNotIn(SENTINEL, message)
        self.assertNotIn(tmp.name, message)

        path.write_text("{not-json " + SENTINEL)
        with self.assertRaises(privcfg.SetupError) as raised:
            privcfg.load_private(str(path), {})
        self.assertIn("FRJ_PERF_PRIVATE", str(raised.exception))
        self.assertNotIn(SENTINEL, str(raised.exception))

        body = complete()
        del body["private_words"]
        path.write_text(json.dumps(body))
        with self.assertRaises(privcfg.SetupError) as raised:
            privcfg.load_private(str(path), {})
        self.assertIn("private_words", str(raised.exception))
        self.assertNotIn(SENTINEL, str(raised.exception))

    def test_argument_or_variable_loads_every_required_key(self):
        # Fails when a required key is defaulted or dropped.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "private.json"
        body = complete()
        path.write_text(json.dumps(body))
        loaded = privcfg.load_private(str(path), {})
        for key in privcfg.PRIVATE_KEYS:
            self.assertEqual(loaded[key], body[key])
        from_env = privcfg.load_private(None, {"FRJ_PERF_PRIVATE": str(path)})
        self.assertEqual(from_env["log_dir"], "/x/logs")
        self.assertEqual(from_env["private_words"], ["word-alpha"])


if __name__ == "__main__":
    unittest.main()
