"""The measurement entry point has to accept measure. A missing module fails this test."""

import inspect
import sys
import unittest
from pathlib import Path

SELFTEST = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SELFTEST))

import runner  # noqa: E402


class PerfkitSignatureTest(unittest.TestCase):
    def test_run_measurement_accepts_measure(self):
        kit = runner.load_perfkit()
        if kit is None:
            self.fail("perfkit.py is not available")
        signature = inspect.signature(kit.run_measurement)
        parameter = signature.parameters.get("measure")
        self.assertIsNotNone(parameter)
        self.assertEqual(parameter.kind, inspect.Parameter.KEYWORD_ONLY)


if __name__ == "__main__":
    unittest.main()
