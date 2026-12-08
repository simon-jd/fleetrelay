"""P5-15 AM5.1 in the loadgen runner: --jvm-record SERVICE=classload takes its tag set from the Java features of the
run's images (AttemptSpec.classload_features, set from --images); without them the attempt is refused before it
starts. No Docker: the measurement is a fake."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import runner  # noqa: E402
from test_p51_runner import _Calls, _open_spec  # noqa: E402

JVMREC = runner.load_jvmrec()


class ClassloadRecordTest(_Calls):
    def test_options_follow_the_features(self):
        # Fails when the runner does not hand the features to jvmrec (the aot tag would be wrong for Java 21).
        for features in ([25], [21], [21, 25]):
            spec = _open_spec("p5-15-st-cl", jvm_records={"gateway-a": ["classload"]}, classload_features=features)
            self.assertEqual(spec.java_opts_append()["gateway-a"],
                             JVMREC.options_text(["classload"], classload_features=features))
        code, calls = self.run_spec(_open_spec("p5-15-st-cl", jvm_records={"gateway-a": ["gc", "classload"]},
                                               classload_features=[25]))
        self.assertEqual(code, 0, self.stderr)
        appended = calls[0][1]["override_kwargs"]["java_opts_append"]["gateway-a"]
        self.assertEqual(JVMREC.requested(appended), ["gc", "classload"])

    def test_refused_without_features(self):
        code, calls = self.run_spec(_open_spec("p5-15-st-cl", jvm_records={"gateway-a": ["classload"]}))
        self.assertEqual((code, calls), (2, []))
        self.assertIn("classload", self.stderr)


if __name__ == "__main__":
    unittest.main()
