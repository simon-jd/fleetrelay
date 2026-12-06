#!/usr/bin/env python3
"""P4-17 negative controls: each mutation removes one new rule; the named tests must fail. Runs in scratch copies.

Usage: mutate.py <worktree> <out.json> [python|java|all]
Python mutations copy java/perf, java/scripts, java/loadgen/{selftest,check} and tests/docker; Java mutations copy
java/ (without target directories) and run the named loadgen test class with java/scripts/mvn (offline).
"""
import json, os, shutil, subprocess, sys, tempfile
from pathlib import Path

WT = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2]).resolve()
WHICH = sys.argv[3] if len(sys.argv) > 3 else "all"
ONLY = set(sys.argv[4].split(",")) if len(sys.argv) > 4 else None
RN = "java/loadgen/selftest/runner.py"
LG = "java/loadgen/src/main/java/dev/fleetrelay/loadgen/Loadgen.java"
CC = "java/loadgen/src/main/java/dev/fleetrelay/loadgen/ControlClient.java"
T = "test_p417"
PY = [
    ("S1-no-p4-7-prefix", RN, 'LABEL_PREFIXES = ("p4-3-", "p4-5-", "p4-16-", "p4-7-", "p4-17-")',
     'LABEL_PREFIXES = ("p4-3-", "p4-5-", "p4-16-", "p4-17-")', f"{T}.LabelTest.test_p4_7_and_p4_17_prefixes"),
    ("S1-no-p4-17-prefix", RN, 'LABEL_PREFIXES = ("p4-3-", "p4-5-", "p4-16-", "p4-7-", "p4-17-")',
     'LABEL_PREFIXES = ("p4-3-", "p4-5-", "p4-16-", "p4-7-")', f"{T}.LabelTest.test_p4_7_and_p4_17_prefixes"),
    ("S1-any-p4-prefix", RN, '    if not label.startswith(LABEL_PREFIXES):', '    if not label.startswith("p4-"):',
     f"{T}.LabelTest.test_p4_7_and_p4_17_prefixes"),
    ("S1-p4-7-without-prereg", RN,
     'PREREG_RULES = ((PREREG_REQUIRED_PREFIX, PREREG_EXEMPT_PREFIX), ("p4-7-", "p4-7-cal-"))',
     'PREREG_RULES = ((PREREG_REQUIRED_PREFIX, PREREG_EXEMPT_PREFIX),)',
     f"{T}.LabelTest.test_counted_p4_7_label_needs_prereg_and_calibration_does_not"),
    ("S1-calibration-needs-prereg", RN,
     'PREREG_RULES = ((PREREG_REQUIRED_PREFIX, PREREG_EXEMPT_PREFIX), ("p4-7-", "p4-7-cal-"))',
     'PREREG_RULES = ((PREREG_REQUIRED_PREFIX, PREREG_EXEMPT_PREFIX), ("p4-7-", "p4-7-nocal-"))',
     f"{T}.LabelTest.test_p4_7_and_p4_17_prefixes"),
    ("S2-b-gets-a-file", RN, '"B": (images if images_b is None else images_b, image_set_b)}',
     '"B": (images if images_a is None else images_a, image_set_b)}',
     f"{T}.VariantPairsTest.test_java_only_halves_run_on_and_record_their_own_images"),
    ("S2-b-gets-a-set", RN, '"B": (images if images_b is None else images_b, image_set_b)}',
     '"B": (images if images_b is None else images_b, image_set_a)}',
     f"{T}.VariantPairsTest.test_each_variant_is_handed_with_its_own_set_and_file_and_checked_against_its_set"),
    ("S2-measure-one-file", RN, "        return run_measure(spec, attempt, records, root, Path(variant_images(attempt)))",
     '        return run_measure(spec, attempt, records, root, Path(own_images["A"]))',
     f"{T}.VariantPairsTest.test_each_half_measures_with_its_variants_file"),
    ("S2-variant-ignored", RN, "        if letter in own_images:\n            return own_images[letter]",
     "        if False:\n            return own_images[letter]",
     f"{T}.VariantPairsTest.test_each_half_measures_with_its_variants_file"),
    ("S2-both-sets-checked", RN, "        rejected = reject_images(path, image_set)\n",
     '        rejected = reject_images(path, "go") or reject_images(path, "java")\n',
     f"{T}.VariantPairsTest.test_each_file_is_checked_against_its_own_image_set"),
    ("S2-own-set-unchecked", RN, "        rejected = reject_images(path, image_set)\n",
     '        rejected = reject_images(path, "java")\n',
     f"{T}.VariantPairsTest.test_each_variant_is_handed_with_its_own_set_and_file_and_checked_against_its_set"),
    ("S2-cli-b-from-a", RN, "images_a=args.images_a, images_b=args.images_b,",
     "images_a=args.images_a, images_b=args.images_a,", f"{T}.VariantPairsTest.test_cli_options"),
    ("S2-cli-default-set", RN, 'pairs_p.add_argument("--image-set-a", default="go"',
     'pairs_p.add_argument("--image-set-a", default="java"', f"{T}.VariantPairsTest.test_cli_options"),
    ("S3-absolute-path", RN, "    return relative.as_posix(), None\n", "    return absolute, None\n",
     f"{T}.RelativeImagesTest.test_perfkit_images_rule {T}.VariantPairsTest.test_java_only_halves_run_on_and_record_their_own_images"),
    ("S3-outside-accepted", RN, "        if prereg_required(label):\n            return None, (",
     "        if False:\n            return None, (",
     f"{T}.RelativeImagesTest.test_counted_label_with_an_outside_path_starts_nothing {T}.VariantPairsTest.test_outside_path_for_a_counted_prefix_starts_nothing"),
    ("S3-frozen-prefix-converted", RN, 'ABSOLUTE_IMAGES_PREFIXES = ("p4-3-", "p4-16-")',
     'ABSOLUTE_IMAGES_PREFIXES = ("p4-3-",)',
     f"{T}.RelativeImagesTest.test_perfkit_images_rule {T}.VariantPairsTest.test_defaults_are_the_frozen_go_against_java_variants"),
    ("S3-not-from-root", RN, "    os.chdir(Path(root))\n", "    pass\n",
     f"{T}.RelativeImagesTest.test_single_attempt_hands_the_relative_path_from_the_root"),
    ("S3-cwd-not-restored", RN, "    finally:\n        os.chdir(before)\n", "    finally:\n        pass\n",
     f"{T}.RelativeImagesTest.test_single_attempt_hands_the_relative_path_from_the_root"),
    ("S3-single-attempt-absolute", RN, "            images=handed,\n", "            images=images_path,\n",
     f"{T}.RelativeImagesTest.test_single_attempt_hands_the_relative_path_from_the_root"),
]
J = "RestReadErrorTest"
JAVA = [
    ("S4-read-result-ignored", LG, "            if (!back.ok()) {", "            if (false) {",
     f"{J}#readAnswered500IsCountedNotASuccess+readWithDroppedConnectionIsAnIoError+readWithoutAStatusIsABadBody"),
    ("S4-read-not-sent", LG, "        if (read) {\n            ControlClient.Read back",
     "        if (false) {\n            ControlClient.Read back", f"{J}#readAnswered500IsCountedNotASuccess"),
    ("S4-read-without-option", LG, "        if (read) {\n            ControlClient.Read back",
     "        if (true) {\n            ControlClient.Read back", f"{J}#withoutRestReadNothingIsReadAndTheSubmitCounts"),
    ("S4-read-kind-as-submit", LG, "restErrorKind(true, back.status())", "restErrorKind(false, back.status())",
     f"{J}#readAnswered500IsCountedNotASuccess"),
    ("S4-read-kind-names", LG, '        String prefix = read ? "read_" : "";', '        String prefix = "";',
     f"{J}#errorKindNames"),
    ("S4-missing-status-accepted", CC,
     "        if (value == null) {\n            return new Read(false, result.status(), null);\n        }\n        return new Read(true",
     "        if (false) {\n            return new Read(false, result.status(), null);\n        }\n        return new Read(true",
     f"{J}#readWithoutAStatusIsABadBody"),
    ("S4-http-status-ignored", CC,
     '        HttpResult result = get("/v1/commands/" + commandId);\n        if (!result.ok()) {\n            return new Read(false',
     '        HttpResult result = get("/v1/commands/" + commandId);\n        if (false) {\n            return new Read(false',
     f"{J}#errorStatusWithAStatusInTheBodyIsStillAFailedRead+readCommandReportsTheHttpStatus"),
    ("S4-bad-json-throws", CC,
     "        } catch (RuntimeException e) {\n            value = null;\n        }",
     "        } catch (IllegalStateException e) {\n            value = null;\n        }",
     f"{J}#readWithoutAStatusIsABadBody"),
]


def mutate(root, path, old, new):
    target = root / path
    text = target.read_text(encoding="utf-8")
    if text.count(old) != 1:
        raise SystemExit(f"{path}: anchor found {text.count(old)} times: {old!r}")
    target.write_text(text.replace(old, new), encoding="utf-8")


def run_python(results):
    tmpdir = Path("/tmp/frj-p417-tmp"); tmpdir.mkdir(exist_ok=True)
    env = dict(os.environ, TMPDIR=str(tmpdir), PYTHONDONTWRITEBYTECODE="1")
    for name, path, old, new, tests in [(None, RN, "", "", f"{T}")] + PY:
        with tempfile.TemporaryDirectory(prefix="frj-p417-mut-", dir=tmpdir) as tmp:
            root = Path(tmp)
            for rel in ("java/perf", "java/scripts", "java/loadgen/selftest", "java/loadgen/check", "tests/docker"):
                shutil.copytree(WT / rel, root / rel, ignore=shutil.ignore_patterns("__pycache__", "target"))
            if name:
                mutate(root, path, old, new)
            proc = subprocess.run([sys.executable, "-m", "unittest", *tests.split()], cwd=root / "java/loadgen/selftest/tests",
                                  env=env, capture_output=True, text=True, timeout=600)
            tail = [l for l in proc.stderr.splitlines() if l.startswith(("Ran ", "OK", "FAILED"))]
            row = {"mutation": name or "baseline", "file": path, "tests": tests, "exit": proc.returncode,
                   "caught": (proc.returncode != 0) if name else None, "summary": tail}
            results.append(row)
            print(json.dumps(row), flush=True)


def run_java(results):
    tmpdir = Path("/tmp/frj-p417-tmp"); tmpdir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="frj-p417-jmut-", dir=tmpdir) as tmp:
        root = Path(tmp)
        for rel in ("java", "api", "migrations"):
            shutil.copytree(WT / rel, root / rel, ignore=shutil.ignore_patterns("target", "__pycache__", "node_modules"))
        originals = {p: (root / p).read_text(encoding="utf-8") for p in (LG, CC)}
        for name, path, old, new, tests in [(None, LG, "", "", J)] + [m for m in JAVA if ONLY is None or m[0] in ONLY]:
            for p, text in originals.items():
                (root / p).write_text(text, encoding="utf-8")
            if name:
                mutate(root, path, old, new)
            proc = subprocess.run(["java/scripts/mvn", "-B", "-q", "-pl", "loadgen", "-am", "test", f"-Dtest={tests}",
                                   "-Dsurefire.failIfNoSpecifiedTests=false"], cwd=root, capture_output=True, text=True,
                                  timeout=1800)
            tail = [l.strip() for l in proc.stdout.splitlines() if "Tests run:" in l or "FAIL" in l][-4:]
            row = {"mutation": name or "baseline", "file": path, "tests": tests, "exit": proc.returncode,
                   "caught": (proc.returncode != 0) if name else None, "summary": tail}
            results.append(row)
            print(json.dumps(row), flush=True)


results = []
if WHICH in ("python", "all"):
    run_python(results)
if WHICH in ("java", "all"):
    run_java(results)
OUT.write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
base_ok = all(r["exit"] == 0 for r in results if r["mutation"] == "baseline")
caught = [r for r in results if r["mutation"] != "baseline"]
print(f"baseline {'pass' if base_ok else 'FAIL'}; caught {sum(1 for r in caught if r['caught'])}/{len(caught)}")
sys.exit(0 if base_ok and all(r["caught"] for r in caught) else 1)
