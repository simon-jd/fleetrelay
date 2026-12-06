"""evidence-complete treats an unpublished perfkit attempt under build/perf/ as a problem."""
import json
import pathlib
import tempfile
import unittest

import scriptload

labkit = scriptload.load("labkit_evidence_perf", __import__("os").path.join(scriptload.SCRIPTS, "labkit.py"))
complete = scriptload.script("evidence-complete")


class EvidencePerfTest(unittest.TestCase):
    FP = "f" * 64

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = pathlib.Path(self._tmp.name)
        self.root = self.tmp / "wt"
        self.evidence = self.root / "docs" / "evidence" / "2099-01-01-phase4-instruments"
        self.evidence.mkdir(parents=True)
        self.ledger = []

    def tearDown(self):
        self._tmp.cleanup()

    def build_attempt(self):
        record = {"runner": "perf", "label": "p4-1-a", "start": "t1", "fingerprint": self.FP, "verdict": "passed"}
        directory = self.root / "build" / "perf" / "p4-1-a"
        directory.mkdir(parents=True)
        (directory / "run.json").write_text(json.dumps(record))
        return record

    def publish(self, record):
        start = {"event": "start", "runner": "perf", "label": record["label"], "start": record["start"],
                 "fingerprint": self.FP, "worktree": str(self.root), "out": str(self.root / "build" / "perf" / "p4-1-a")}
        end = dict(start, event="end", end="t2", exit_code=0, verdict="passed", signal=None)
        self.ledger.extend((start, end))
        directory = self.evidence / "perf" / record["label"]
        directory.mkdir(parents=True)
        (directory / "run.json").write_text(json.dumps(record))
        (directory / "ledger.jsonl").write_text("".join(json.dumps(line) + "\n" for line in (start, end)))

    def check(self):
        return complete.check("p4-1-", self.evidence, self.root, self.ledger, self.FP, str(self.root))

    def test_unpublished_perf_attempt_fails_until_it_is_published(self):
        # Fails when evidence-complete no longer scans build/perf/: the build directory alone must be a problem,
        # and the same attempt passes once it is published with its ledger lines.
        record = self.build_attempt()
        problems, _matched = self.check()
        self.assertTrue(any("no published copy" in problem and "p4-1-a" in problem for problem in problems), problems)
        self.publish(record)
        problems, matched = self.check()
        self.assertEqual(problems, [])
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["runner"], "perf")
        self.assertEqual(labkit.RESULT_FILE["perf"], "run.json")


if __name__ == "__main__":
    unittest.main()
