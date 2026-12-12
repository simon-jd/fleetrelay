"""P6-1: the runner passes per_command_records on, records both cell parameters and refuses them elsewhere."""
import json
import unittest
from pathlib import Path

import test_runner

runner = test_runner.runner


class CommandReadoutParameters(unittest.TestCase):
    def spec(self, **changes):
        values = dict(label="p6-1-st-x", side="java", mode="open", sessions=4, rate=4, warmup_seconds=1,
                      steady_seconds=2)
        return runner.AttemptSpec(**dict(values, **changes))

    def argv(self, spec):
        addresses = {"gateways": "10.0.0.1:9090", "control_api": "http://10.0.0.3:8080", "operator_token": "x",
                     "database_url": "jdbc:postgresql://10.0.0.4:5432/fleetrelay", "grpc_port": "9090"}
        return runner.build_argv(spec, Path("/repo/out"), Path("/repo"), {"jar": "target/loadgen.jar"}, addresses)

    def test_the_load_generator_gets_the_option_only_with_records_on(self):
        self.assertNotIn("--per-command-out", self.argv(self.spec()))
        self.assertNotIn("--per-command-out", self.argv(self.spec(hop_readout=True)))
        argv = self.argv(self.spec(per_command_records=True))
        self.assertEqual(argv[argv.index("--per-command-out") + 1], "out/per-command.csv.gz")

    def test_parameters_appear_only_when_set(self):
        plain = self.spec().parameters()
        self.assertFalse({"per_command_records", "hop_readout"} & plain.keys())
        both = self.spec(per_command_records=True, hop_readout=True).parameters()
        self.assertEqual(json.loads(json.dumps(both)), dict(plain, per_command_records=True, hop_readout=True))

    def test_only_an_open_loop_command_cell_may_set_them(self):
        for key in ("per_command_records", "hop_readout"):
            self.assertIsNone(self.spec(**{key: True}).problem())
            self.assertIn(key, self.spec(**{key: "yes"}).problem())
            self.assertIn(key, self.spec(**{key: True}, mode="idle").problem())


if __name__ == "__main__":
    unittest.main()
