"""Quiet-window classification and voided groups."""
import json
import os
from datetime import datetime, timedelta, timezone
import unittest

import scriptload

quiet = scriptload.load("perf_quiet", os.path.join(scriptload.PERF, "quiet.py"))

PREFIX = "p4-4-"
UID = 1000
MANIFEST = [
    {"label": "p4-4-a", "project": "frj-p4-4-a", "pid": 5, "starttime": "50"},
    {"label": "p4-4-b", "project": "frj-p4-4-b", "pid": 6, "starttime": "60"},
]
CFG = {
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


def container(name, project, labels=""):
    text = f"com.docker.compose.project={project}"
    if labels:
        text = text + "," + labels
    return {"Names": name, "Labels": text, "Status": "Up 1 second"}


def proc(pid, ppid, starttime, cmdline, cwd="/x/checkout", uid=UID):
    return {"pid": pid, "ppid": ppid, "uid": uid, "cwd": cwd, "cmdline": cmdline, "starttime": starttime}


def base(**updates):
    sample = {
        "uid": UID,
        "lock_held": False,
        "docker_ps": [
            container("frj-p4-4-a-control-api-1", "frj-p4-4-a"),
            container("frj-p4-4-b-control-api-1", "frj-p4-4-b"),
        ],
        "processes": [
            proc(5, 1, "50", ["python3", "runner"]),
            proc(6, 1, "60", ["python3", "runner"]),
        ],
        "ledger_lines": [{"label": "p4-4-a"}, {"label": "p4-4-b"}],
    }
    sample.update(updates)
    return sample


def hits(sample, cfg=None, manifest=None, prefix=PREFIX):
    return quiet.classify(sample, MANIFEST if manifest is None else manifest, prefix, CFG if cfg is None else cfg)


class ClassifyTest(unittest.TestCase):
    def test_manifest_attempts_and_projects_are_not_hits(self):
        # Fails when a manifest project or label is counted.
        found = hits(base())
        self.assertEqual(found["hits"], 0)
        self.assertEqual(found["foreign_frj_containers"], 0)
        self.assertEqual(found["foreign_ledger_lines"], 0)

    def test_other_package_project_is_a_hit(self):
        # Fails when an frj- project outside the manifest is ignored. The measured prefix here is p4-4-.
        sample = base()
        sample["docker_ps"] = list(sample["docker_ps"]) + [container("frj-p4-1-lab-1", "frj-p4-1-lab")]
        found = hits(sample)
        self.assertEqual(found["foreign_frj_containers"], 1)
        self.assertEqual(found["hits"], 1)
        text = json.dumps(quiet.public_row("2026-01-01T00:00:00.000000Z", found))
        self.assertNotIn("frj-p4-1-lab-1", text)
        self.assertNotIn("/x/checkout", text)

    def test_measured_prefix_missing_from_the_manifest_is_a_hit(self):
        # Fails when a project or label with the measured prefix is accepted without a manifest line.
        project = base()
        project["docker_ps"] = list(project["docker_ps"]) + [container("frj-p4-4-extra-1", "frj-p4-4-extra")]
        self.assertEqual(hits(project)["hits"], 1)
        label = base()
        label["ledger_lines"] = list(label["ledger_lines"]) + [{"label": "p4-4-extra"}]
        found = hits(label)
        self.assertEqual(found["foreign_ledger_lines"], 1)
        self.assertEqual(found["hits"], 1)

    def test_build_descending_from_a_manifest_runner_is_not_a_hit(self):
        # Fails when a build is a hit even though its ppid chain reaches a manifest runner.
        sample = base()
        sample["processes"] = list(sample["processes"]) + [
            proc(7, 5, "70", ["sh"]),
            proc(8, 7, "80", ["mvn", "test"], cwd="/x/checkout/java"),
        ]
        self.assertEqual(hits(sample)["foreign_builds"], 0)
        self.assertEqual(hits(sample)["hits"], 0)

    def test_build_in_a_checkout_not_descending_is_a_hit(self):
        # Fails when a build in a checkout is ignored.
        sample = base()
        sample["processes"] = list(sample["processes"]) + [
            proc(9, 1, "90", ["mvn", "-q"], cwd="/x/checkout/java"),
        ]
        found = hits(sample)
        self.assertEqual(found["foreign_builds"], 1)
        self.assertEqual(found["hits"], 1)

    def test_build_outside_checkouts_is_not_a_hit(self):
        # Fails when a build whose cwd is outside every checkout is counted.
        sample = base()
        sample["processes"] = list(sample["processes"]) + [
            proc(9, 1, "90", ["mvn", "test"], cwd="/y/other"),
            proc(10, 1, "91", ["java", "-jar", "/app/app.jar"], cwd="/x/checkout"),
        ]
        self.assertEqual(hits(sample)["hits"], 0)

    def test_partial_checkout_prefix_is_a_hit(self):
        # Fails when a checkout entry is matched on a path boundary instead of as a string prefix.
        cfg = dict(CFG)
        cfg["checkouts"] = ["/x/tmp/clone-"]
        sample = base()
        sample["processes"] = list(sample["processes"]) + [
            proc(9, 1, "90", ["mvn", "test"], cwd="/x/tmp/clone-abc/java"),
        ]
        self.assertEqual(hits(sample, cfg=cfg)["foreign_builds"], 1)

    def test_reused_pid_with_a_different_starttime_is_a_hit(self):
        # Fails when an ancestor matches on pid alone.
        sample = base()
        sample["processes"] = [
            proc(5, 1, "999", ["python3", "runner"]),
            proc(6, 1, "60", ["python3", "runner"]),
            proc(8, 5, "80", ["mvn", "test"], cwd="/x/checkout/java"),
        ]
        self.assertEqual(hits(sample)["foreign_builds"], 1)

    def test_testcontainers_label_is_a_hit(self):
        # Fails when only the value true is treated as a Testcontainers container.
        sample = base()
        sample["docker_ps"] = list(sample["docker_ps"]) + [{
            "Names": "tc-one", "Labels": "org.testcontainers=yes", "Status": "Up 2 seconds",
        }]
        found = hits(sample)
        self.assertEqual(found["testcontainers"], 1)
        self.assertEqual(found["foreign_frj_containers"], 0)
        self.assertEqual(found["hits"], 1)

    def test_lock_held_is_a_hit(self):
        # Fails when a held acceptance lock does not add a hit.
        sample = base(lock_held=True)
        found = hits(sample)
        self.assertTrue(found["lock_held"])
        self.assertEqual(found["hits"], 1)

    def test_foreign_ledger_label_is_a_hit(self):
        # Fails when a new ledger line whose label is not in the manifest is ignored.
        sample = base()
        sample["ledger_lines"] = list(sample["ledger_lines"]) + [{"label": "p3-other"}]
        found = hits(sample)
        self.assertEqual(found["foreign_ledger_lines"], 1)
        self.assertEqual(found["hits"], 1)


def at(second):
    return (datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=second)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def row(second, hit):
    return {
        "utc": at(second), "hits": hit, "lock_held": False,
        "foreign_frj_containers": 0, "testcontainers": 0, "foreign_builds": 0, "foreign_ledger_lines": 0,
    }


class VoidedGroupsTest(unittest.TestCase):
    def test_voids_the_hit_the_gap_and_the_empty_span(self):
        # Fails when a quiet group is voided, or when a hit, a gap over 3 intervals or an empty span is kept.
        rows = [row(second, 0) for second in (0, 5, 10, 15, 20)]
        rows.extend([row(100, 0), row(105, 2), row(200, 0), row(205, 0), row(230, 0), row(400, 0), row(415, 0)])
        groups = [
            {"name": "clean", "start": at(0), "end": at(20)},
            {"name": "hit", "start": at(100), "end": at(110)},
            {"name": "gap", "start": at(200), "end": at(240)},
            {"name": "empty", "start": at(300), "end": at(320)},
            {"name": "edge", "start": at(400), "end": at(420)},
        ]
        self.assertEqual(quiet.voided_groups(rows, groups), ["hit", "gap", "empty"])


if __name__ == "__main__":
    unittest.main()
