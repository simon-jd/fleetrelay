"""Fail when a value from the private configuration appears in the scanned trees (java/perf/ and the docs and
evidence of phases 4 to 7)."""
import fnmatch
import gzip
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import unittest

import scriptload

REPO = pathlib.Path(scriptload.REPO)
PERF = pathlib.Path(scriptload.PERF)


def string_values(node, key, found):
    if isinstance(node, str):
        found.append((key, node))
    elif isinstance(node, list):
        for item in node:
            string_values(item, key, found)
    elif isinstance(node, dict):
        for child, item in node.items():
            string_values(item, str(child), found)


def needles_for(key, value):
    found = []
    if value != "":
        found.append(value)
    parts = pathlib.PurePath(value).parts
    if len(parts) >= 2 and ("/" in value or "\\" in value):
        joined = os.path.join(*parts[-2:])
        if joined and joined not in found:
            found.append(joined)
    return found


# Phases whose package docs (docs/java-port/phase<n>/) and evidence (docs/evidence/*-phase<n>-*/) are scanned.
# Phases 5 to 7 were added once by P5-1 so that the later tooling packages need not edit this file.
SCANNED_PHASES = ("4", "5", "6", "7")


def scan_roots(repo=None):
    repo = REPO if repo is None else pathlib.Path(repo)
    roots = [repo / "java" / "perf"] if repo != REPO else [PERF]
    for phase in SCANNED_PHASES:
        docs = repo / "docs" / "java-port" / f"phase{phase}"
        if docs.is_dir():
            roots.append(docs)
    evidence = repo / "docs" / "evidence"
    if evidence.is_dir():
        for child in sorted(evidence.iterdir()):
            if child.is_dir() and any(fnmatch.fnmatch(child.name, f"*-phase{phase}-*") for phase in SCANNED_PHASES):
                roots.append(child)
    return roots


HISTOGRAM_FIELD = re.compile(r",HISTF[A-Za-z0-9+/]+=*$", re.M)


def file_text(path):
    data = path.read_bytes()
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    text = data.decode("utf-8", "surrogateescape")
    if path.name.endswith((".hlog", ".hlog.gz")):
        # The last field of an interval line is a base64 histogram (compressed counts, no text): a short value can
        # match it by chance. Every other field and line is still searched.
        text = HISTOGRAM_FIELD.sub(",", text)
    return text.casefold()


class PrivateValuesTest(unittest.TestCase):
    def test_needles_include_path_tails_and_gzip_magic_is_decompressed(self):
        # Fails when a path needle drops its last two components, or when a gzip payload is searched compressed.
        self.assertEqual(needles_for("host_marker", "/x/other/lock"), ["/x/other/lock", "other/lock"])
        self.assertEqual(needles_for("private_words", "zz-needle-tail"), ["zz-needle-tail"])
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp))
        plain = tmp / "plain.txt"
        plain.write_text("zz-needle-tail")
        self.assertIn("zz-needle-tail", file_text(plain))
        packed = tmp / "packed.bin"
        packed.write_bytes(gzip.compress(b"zz-needle-tail"))
        self.assertTrue(packed.read_bytes().startswith(b"\x1f\x8b"))
        self.assertIn("zz-needle-tail", file_text(packed))

    def test_histogram_field_of_hlog_is_not_searched(self):
        # Fails when a chance match inside the base64 histogram of a .hlog interval line is reported, or when the value
        # is missed in a comment, a Tag, a number field, a malformed histogram field or any file that is not a .hlog.
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp))
        head = "#[Histogram log format version 1.3]\n"
        chance = "Tag=steady,2.000,1.000,0.000,HISTFAAAAGB42i2ZzNdLqA3c/+9==\n"
        cases = {
            "chance.hlog": (head + chance, False),
            "chance-gz.hlog.gz": (head + chance, False),
            "comment.hlog": ("#zzndl\n" + chance, True),
            "tag.hlog": (head + "Tag=zzndl,2.000,1.000,0.000,HISTFAAAAGB42i2A\n", True),
            "field.hlog": (head + "2.000,zzndl,0.000,HISTFAAAAGB42i2A\n", True),
            "not-base64.hlog": (head + "2.000,1.000,0.000,HISTFAAAA/tmp/zzndl.txt\n", True),
            "chance.txt": (head + chance, True),
            "chance.csv.gz": (head + chance, True),
        }
        for name, (text, found) in cases.items():
            data = text.encode()
            (tmp / name).write_bytes(gzip.compress(data) if name.endswith(".gz") else data)
            with self.subTest(name=name):
                self.assertEqual("zzndl" in file_text(tmp / name), found)

    def test_scan_roots_cover_phases_4_to_7(self):
        # Fails when the package docs or the evidence directories of phase 4, 5, 6 or 7 drop out of the scan,
        # or when another phase's evidence is scanned.
        tmp = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(tmp))
        names = ["2026-12-05-phase4-closed-loop", "2026-12-07-phase5-instruments", "2026-12-08-phase6-cache",
                 "2026-12-09-phase7-pool", "2026-11-28-phase2-verify", "2026-12-01-phase3-lab"]
        for name in names:
            (tmp / "docs" / "evidence" / name).mkdir(parents=True)
        for phase in ("phase3", "phase4", "phase5", "phase6", "phase7"):
            (tmp / "docs" / "java-port" / phase).mkdir(parents=True)
        roots = [r.relative_to(tmp).as_posix() for r in scan_roots(tmp)]
        self.assertEqual(roots, ["java/perf", "docs/java-port/phase4", "docs/java-port/phase5",
                                 "docs/java-port/phase6", "docs/java-port/phase7",
                                 "docs/evidence/2026-12-05-phase4-closed-loop",
                                 "docs/evidence/2026-12-07-phase5-instruments",
                                 "docs/evidence/2026-12-08-phase6-cache", "docs/evidence/2026-12-09-phase7-pool"])
        self.assertEqual(scan_roots()[0], PERF)

    def test_no_private_values(self):
        # Fails when FRJ_PERF_PRIVATE is set and the file is missing, or when one of its string
        # values, the last two components of a path value, or a private_words entry occurs
        # case-insensitively under java/perf/, docs/java-port/phase4/ to phase7/, or
        # docs/evidence/*-phase4-*/ to *-phase7-*/.
        # Skips when the variable is unset. The failure names the key and the file, never the value.
        path = os.environ.get("FRJ_PERF_PRIVATE")
        if path is None:
            self.skipTest("FRJ_PERF_PRIVATE is unset")
        config = pathlib.Path(path)
        if not config.is_file():
            self.fail("FRJ_PERF_PRIVATE is set but the file is missing")
        raw = json.loads(config.read_text())
        collected = []
        string_values(raw, "", collected)
        words = raw.get("private_words")
        if isinstance(words, list):
            for word in words:
                if isinstance(word, str):
                    collected.append(("private_words", word))
        texts = []
        for root in scan_roots():
            for item in root.rglob("*"):
                if not item.is_file() or "__pycache__" in item.parts:
                    continue
                texts.append((item, file_text(item)))
        for key, value in collected:
            if not isinstance(value, str) or value == "":
                continue
            for needle in needles_for(key, value):
                folded = needle.casefold()
                if folded == "":
                    continue
                for item, text in texts:
                    if folded in text:
                        relative = item.relative_to(REPO).as_posix()
                        message = f"private key {key} occurs in {relative}"
                        sys.stderr.write(message + "\n")
                        self.fail(message)


if __name__ == "__main__":
    unittest.main()
