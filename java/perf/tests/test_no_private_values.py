"""Fail when a value from the private configuration appears in the scanned trees."""
import fnmatch
import gzip
import json
import os
import pathlib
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


def scan_roots():
    roots = [PERF]
    phase4 = REPO / "docs" / "java-port" / "phase4"
    if phase4.is_dir():
        roots.append(phase4)
    evidence = REPO / "docs" / "evidence"
    if evidence.is_dir():
        for child in sorted(evidence.iterdir()):
            if child.is_dir() and fnmatch.fnmatch(child.name, "*-phase4-*"):
                roots.append(child)
    return roots


def file_text(path):
    data = path.read_bytes()
    if data.startswith(b"\x1f\x8b"):
        data = gzip.decompress(data)
    return data.decode("utf-8", "surrogateescape").casefold()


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

    def test_no_private_values(self):
        # Fails when FRJ_PERF_PRIVATE is set and the file is missing, or when one of its string
        # values, the last two components of a path value, or a private_words entry occurs
        # case-insensitively under java/perf/, docs/java-port/phase4/, or docs/evidence/*-phase4-*/.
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
