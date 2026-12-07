"""Unit tests for java/ci/run-job. No Docker, network, Maven, Go or Node."""

import hashlib
import importlib.machinery
import importlib.util
import io
import os
import pathlib
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import textwrap
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout

sys.dont_write_bytecode = True

REPO = pathlib.Path(__file__).resolve().parents[3]
DEFAULT_RUN_JOB = REPO / "java" / "ci" / "run-job"


def load_run_job():
    raw = os.environ.get("RUN_JOB", "")
    path = pathlib.Path(raw).resolve() if raw else DEFAULT_RUN_JOB
    if not path.is_file():
        raise SystemExit(f"run-job not found: {path}")
    name = "run_job_under_test"
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    # Drop a module left by an earlier import in this process.
    sys.modules.pop(name, None)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


run_job = load_run_job()


def write_exe(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def link_tools(directory, *names):
    """A bin directory holding links to the named host tools only."""
    directory = pathlib.Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        found = shutil.which(name)
        if found is None:
            raise unittest.SkipTest(f"{name} is not on PATH")
        (directory / name).symlink_to(found)
    return directory


def file_sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_node_tree(root):
    """Node distribution tree shaped like the official linux-x64 archive.

    bin/npm, bin/npx and bin/corepack are relative symlinks into
    lib/node_modules, which is where those names point in the pinned tarball.
    """
    write_exe(root / "bin" / "node", "#!/bin/sh\necho v22.23.5\n")
    write_exe(
        root / "lib" / "node_modules" / "npm" / "bin" / "npm-cli.js",
        "#!/bin/sh\necho npm-ok\n",
    )
    write_exe(
        root / "lib" / "node_modules" / "npm" / "bin" / "npx-cli.js",
        "#!/bin/sh\necho npx-ok\n",
    )
    write_exe(
        root / "lib" / "node_modules" / "corepack" / "dist" / "corepack.js",
        "#!/bin/sh\necho corepack-ok\n",
    )
    (root / "bin" / "npm").symlink_to("../lib/node_modules/npm/bin/npm-cli.js")
    (root / "bin" / "npx").symlink_to("../lib/node_modules/npm/bin/npx-cli.js")
    (root / "bin" / "corepack").symlink_to("../lib/node_modules/corepack/dist/corepack.js")


def pack_node_tree(root, archive, arcname, link=None):
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(root, arcname=arcname)
        if link is not None:
            info = tarfile.TarInfo(name=link["name"])
            info.type = tarfile.LNKTYPE if link.get("hard") else tarfile.SYMTYPE
            info.linkname = link["target"]
            tar.addfile(info)


@contextmanager
def patched(**attrs):
    previous = {name: getattr(run_job, name) for name in attrs}
    try:
        for name, value in attrs.items():
            setattr(run_job, name, value)
        yield
    finally:
        for name, value in previous.items():
            setattr(run_job, name, value)


@contextmanager
def environ(**updates):
    previous = dict(os.environ)
    try:
        for key, value in updates.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


@contextmanager
def chdir(path):
    previous = os.getcwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class RunJobTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="run-job-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        safe = self.id().split(".")[-1]
        self.work = REPO / "build" / "ci" / "test-run-job" / safe
        if self.work.exists():
            shutil.rmtree(self.work)
        self.work.mkdir(parents=True)
        self.addCleanup(self.remove_work)
        self.out = self.tmp / "out"

    def remove_work(self):
        shutil.rmtree(self.work, True)
        try:
            self.work.parent.rmdir()
        except OSError:
            pass

    def write_workflow(self, text, name="workflow.yml"):
        path = self.work / name
        path.write_text(textwrap.dedent(text).lstrip("\n"), encoding="utf-8")
        return path

    def invoke(self, workflow, job="job", matrix=None, run_id="run-1", out=None, env=None, **attrs):
        out = self.out if out is None else out
        argv = [str(workflow), job]
        for item in matrix or []:
            argv.extend(["--matrix", item])
        argv.extend(["--run-id", run_id, "--out", str(out)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with patched(**attrs), environ(**(env or {})), redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_job.main(argv)
        log_path = pathlib.Path(out) / f"{job}.log"
        log = log_path.read_text(encoding="utf-8") if log_path.is_file() else None
        return code, log, stdout.getvalue(), stderr.getvalue()

    def test_env_merge_order_workflow_job_step(self):
        output = self.tmp / "env.txt"
        workflow = self.write_workflow(
            f"""
            name: env
            env:
              FOO: workflow
              ONLY_W: w
              WF_JOB: from-workflow
              FLEETRELAY_OK: from-workflow
            jobs:
              job:
                runs-on: ubuntu-latest
                env:
                  FOO: job
                  ONLY_J: j
                  WF_JOB: from-job
                  JOB_STEP: from-job
                steps:
                  - shell: bash
                    env:
                      FOO: step
                      ONLY_S: s
                      JOB_STEP: from-step
                    run: |
                      printf 'FOO=%s\\nONLY_W=%s\\nONLY_J=%s\\nONLY_S=%s\\nOK=%s\\nLEAK=%s\\nFRJ=%s\\nJH=%s\\nKEEP=%s\\nWF_JOB=%s\\nJOB_STEP=%s\\nGOROOT=%s\\nGOPATH=%s\\n' \\
                        "$FOO" "$ONLY_W" "$ONLY_J" "$ONLY_S" "$FLEETRELAY_OK" \\
                        "${{FLEETRELAY_LEAK-unset}}" "${{FRJ_LEAK-unset}}" "${{JAVA_HOME-unset}}" "$KEEP_P8" \\
                        "$WF_JOB" "$JOB_STEP" "${{GOROOT-unset}}" "${{GOPATH-unset}}" \\
                        > {output}
                  - shell: bash
                    run: |
                      printf 'S2=%s\\n' "${{ONLY_S-unset}}" >> {output}
            """
        )
        # The braces above are doubled so the workflow file contains ${VAR-default}.
        code, _log, _out, err = self.invoke(
            workflow,
            env={
                "FLEETRELAY_LEAK": "leak",
                "FRJ_LEAK": "leak",
                "JAVA_HOME": "/not/a/jdk",
                "GOROOT": "/tmp/not-goroot",
                "GOPATH": "/tmp/not-gopath",
                "KEEP_P8": "from-base",
            },
        )
        self.assertEqual(code, 0, err)
        text = output.read_text(encoding="utf-8")
        self.assertEqual(
            text,
            "FOO=step\nONLY_W=w\nONLY_J=j\nONLY_S=s\nOK=from-workflow\n"
            "LEAK=unset\nFRJ=unset\nJH=unset\nKEEP=from-base\n"
            "WF_JOB=from-job\nJOB_STEP=from-step\nGOROOT=unset\nGOPATH=unset\n"
            "S2=unset\n",
        )

    def test_matrix_substitution_and_validation(self):
        output = self.tmp / "matrix.txt"
        workflow = self.write_workflow(
            f"""
            name: matrix
            env:
              FROM_WORKFLOW: ${{{{ matrix.service }}}}
            jobs:
              job:
                runs-on: ubuntu-latest
                strategy:
                  fail-fast: false
                  matrix:
                    service: [control-api, dispatcher]
                    mode: [quick, full]
                steps:
                  - shell: bash
                    run: |
                      printf '%s %s %s\\n' "${{{{ matrix.service }}}}" "${{{{matrix.mode}}}}" "$FROM_WORKFLOW" > {output}
            """
        )
        code, log, _out, err = self.invoke(
            workflow,
            matrix=["mode=quick", "service=dispatcher"],
            run_id="m-1",
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(output.read_text(encoding="utf-8"), "dispatcher quick dispatcher\n")
        self.assertIn("matrix: mode=quick,service=dispatcher\n", log)
        self.assertTrue(log.endswith("JOB job mode=quick,service=dispatcher exit 0\n"))

        def rejected(matrix, text=None):
            target = self.write_workflow(text, name="bad.yml") if text else workflow
            code, log, _out, err = self.invoke(target, matrix=matrix, out=self.tmp / "bad-out")
            self.assertIsNone(log, err)
            self.assertEqual(code, 2, err)
            self.assertTrue(err.startswith("run-job:"), err)

        rejected(["service=dispatcher"])
        rejected(["service=nope", "mode=quick"])
        rejected(["service=control-api", "mode=quick", "extra=1"])
        rejected(["service=control-api", "service=dispatcher", "mode=quick"])
        bare = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: "true"
            """,
            name="bare.yml",
        )
        code, log, _out, err = self.invoke(bare, matrix=["service=control-api"], out=self.tmp / "bare-out")
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        code, log, _out, err = self.invoke(workflow, matrix=None, out=self.tmp / "missing-out")
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        included = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                strategy:
                  matrix:
                    service: [control-api]
                    include:
                      - service: extra
                steps:
                  - shell: bash
                    run: "true"
            """,
            name="include.yml",
        )
        code, log, _out, err = self.invoke(
            included, matrix=["service=control-api"], out=self.tmp / "include-out"
        )
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertIn("include", err)

    def test_run_id_and_run_attempt_substitution(self):
        output = self.tmp / "ids.txt"
        workflow = self.write_workflow(
            f"""
            name: ids
            env:
              RID: ${{{{ github.run_id }}}}
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: |
                      printf '%s %s %s\\n' "$RID" "${{{{github.run_id}}}}" "${{{{ github.run_attempt }}}}" > {output}
            """
        )
        code, log, _out, err = self.invoke(workflow, run_id="abc-12")
        self.assertEqual(code, 0, err)
        self.assertEqual(output.read_text(encoding="utf-8"), "abc-12 abc-12 1\n")
        self.assertIn("run-id: abc-12\n", log)
        self.assertIn("run-attempt: 1\n", log)

    def test_run_id_format_rejected(self):
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: |
                      echo RAN > {marker}
            """
        )
        for run_id in ["ABC", "has_underscore", "abc.def", "1234567890123", "", "a b", "Mixed-1"]:
            with self.subTest(run_id=run_id):
                code, log, _out, err = self.invoke(workflow, run_id=run_id, out=self.tmp / "id-out")
                self.assertEqual(code, 2, err)
                self.assertIsNone(log)
                self.assertFalse(marker.exists(), run_id)
                self.assertIn("run-id", err)
        code, log, _out, err = self.invoke(workflow, run_id="123456789012", out=self.tmp / "id-ok")
        self.assertEqual(code, 0, err)
        self.assertTrue(marker.exists())
        self.assertIn("run-id: 123456789012\n", log)
        code, _log, _out, err = self.invoke(workflow, run_id="a", out=self.tmp / "id-one")
        self.assertEqual(code, 0, err)

    def test_unknown_expression_rejected(self):
        marker = self.tmp / "ran"
        cases = {
            "ref": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - shell: bash
                        run: |
                          echo RAN > MARKER
                          echo ${{ github.ref }}
            """,
            "env-expr": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - shell: bash
                        run: |
                          echo RAN > MARKER
                          echo ${{ env.PATH }}
            """,
            "matrix-missing": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    strategy:
                      matrix:
                        service: [a]
                    steps:
                      - shell: bash
                        run: |
                          echo RAN > MARKER
                          echo ${{ matrix.nope }}
            """,
            "workflow-env": """
                env:
                  BAD: ${{ github.sha }}
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - shell: bash
                        run: echo RAN > MARKER
            """,
            "unclosed": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - shell: bash
                        run: |
                          echo RAN > MARKER
                          echo ${{ github.run_id
            """,
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                body = textwrap.dedent(text).lstrip("\n").replace("MARKER", str(marker))
                workflow = self.write_workflow(body, name=f"{name}.yml")
                code, log, _out, err = self.invoke(
                    workflow,
                    matrix=["service=a"] if name == "matrix-missing" else None,
                    out=self.tmp / name,
                )
                self.assertEqual(code, 2, err)
                self.assertIsNone(log)
                self.assertFalse(marker.exists(), name)
                self.assertIn("expression", err)

    def test_unknown_action_rejected(self):
        marker = self.tmp / "ran"
        actions = [
            "actions/setup-python@v5",
            "actions/checkout@main",
            "actions/checkout@v4.1",
            "docker/setup-buildx-action@v3",
            "actions/checkout",
        ]
        for uses in actions:
            with self.subTest(uses=uses):
                workflow = self.write_workflow(
                    f"""
                    jobs:
                      job:
                        runs-on: ubuntu-latest
                        steps:
                          - uses: {uses}
                          - shell: bash
                            run: echo RAN > {marker}
                    """
                )
                code, log, _out, err = self.invoke(workflow, out=self.tmp / "act")
                self.assertEqual(code, 2, err)
                self.assertIsNone(log)
                self.assertFalse(marker.exists(), uses)

    def test_if_success_failure_always(self):
        failed = self.tmp / "failed"
        always = self.tmp / "always"
        later = self.tmp / "later"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: "true"
                  - if: failure()
                    shell: bash
                    run: echo NO > {failed}
                  - if: ${{{{ always() }}}}
                    shell: bash
                    run: echo YES > {always}
                  - if: ${{{{  success()  }}}}
                    shell: bash
                    run: echo YES > {later}
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 0, err)
        self.assertFalse(failed.exists())
        self.assertTrue(always.exists())
        self.assertTrue(later.exists())
        self.assertIn("skipped (failure())", log)

        failed2 = self.tmp / "failed2"
        always2 = self.tmp / "always2"
        skipped = self.tmp / "skipped-success"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: "false"
                  - shell: bash
                    run: echo NO > {skipped}
                  - if: failure()
                    shell: bash
                    run: echo YES > {failed2}
                  - if: always()
                    shell: bash
                    run: echo YES > {always2}
            """,
            name="after.yml",
        )
        code, log, _out, err = self.invoke(workflow, out=self.tmp / "after")
        self.assertEqual(code, 1, err)
        self.assertFalse(skipped.exists())
        self.assertTrue(failed2.exists())
        self.assertTrue(always2.exists())
        self.assertIn("skipped (success())", log)
        self.assertTrue(log.endswith("JOB job - exit 1\n"))

    def test_stop_on_failure(self):
        marker = self.tmp / "later"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: "false"
                  - name: later
                    shell: bash
                    run: echo RAN > {marker}
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 1, err)
        self.assertFalse(marker.exists())
        self.assertIn("skipped (success())", log)

    def test_log_header_and_final_job_line(self):
        workflow = self.write_workflow(
            """
            name: header
            jobs:
              job:
                runs-on: ubuntu-latest
                timeout-minutes: 15
                permissions:
                  contents: read
                steps:
                  - uses: actions/checkout@v4
                  - name: hello
                    shell: bash
                    run: "true"
            """
        )
        with chdir(self.tmp):
            code, log, _out, err = self.invoke(workflow, run_id="hdr-1")
        self.assertEqual(code, 0, err)
        lines = log.splitlines()
        self.assertGreaterEqual(len(lines), 9)
        keys = [line.split(": ", 1)[0] for line in lines[:8]]
        self.assertEqual(
            keys,
            ["workflow", "job", "matrix", "run-id", "run-attempt", "tree", "uncommitted", "fingerprint"],
        )
        values = dict(line.split(": ", 1) for line in lines[:8])
        relative = workflow.resolve().relative_to(REPO.resolve()).as_posix()
        self.assertEqual(values["workflow"], relative)
        self.assertEqual(values["job"], "job")
        self.assertEqual(values["matrix"], "-")
        self.assertEqual(values["run-id"], "hdr-1")
        self.assertEqual(values["run-attempt"], "1")
        tree = subprocess.run(
            ["git", "-C", str(REPO), "rev-parse", "HEAD"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        status = subprocess.run(
            ["git", "-C", str(REPO), "status", "--porcelain"],
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertEqual(values["tree"], tree)
        self.assertEqual(values["uncommitted"], "yes" if status.strip() else "no")
        self.assertEqual(values["fingerprint"], run_job.load_labkit(REPO).fingerprint(REPO))
        self.assertEqual(lines[-1], "JOB job - exit 0")
        self.assertTrue(log.endswith("JOB job - exit 0\n"))
        self.assertNotIn("\n\n", log.split("fingerprint: " + values["fingerprint"] + "\n", 1)[0])

    def test_run_step_without_shell_bash_rejected(self):
        shells = {
            "missing": None,
            "sh": "sh",
            "bash -e": '"bash -e"',
            "pwsh": "pwsh",
        }
        for label, shell in shells.items():
            with self.subTest(shell=label):
                slug = label.replace(" ", "-")
                marker = self.tmp / f"ran-{slug}"
                shell_line = "" if shell is None else f"\n                            shell: {shell}"
                workflow = self.write_workflow(
                    f"""
                    jobs:
                      job:
                        runs-on: ubuntu-latest
                        steps:
                          - run: echo RAN > {marker}{shell_line}
                    """,
                    name=f"shell-{slug}.yml",
                )
                code, log, _out, err = self.invoke(workflow, out=self.tmp / f"shell-out-{slug}")
                self.assertEqual(code, 2, err)
                self.assertIsNone(log)
                self.assertFalse(marker.exists(), shell)
                self.assertIn("shell: bash", err)

    def test_pipefail_fails_job_and_always_runs(self):
        ran = self.tmp / "ran"
        always = self.tmp / "always"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - name: pipe
                    shell: bash
                    run: |
                      false | cat
                      echo RAN > {ran}
                  - if: always()
                    name: after
                    shell: bash
                    run: echo YES > {always}
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 1, err)
        self.assertFalse(ran.exists())
        self.assertTrue(always.exists())
        self.assertIn("$ bash --noprofile --norc -eo pipefail ", log)
        self.assertTrue(log.endswith("JOB job - exit 1\n"))
        self.assertIn("exit 0", log)

    def test_setup_java_refuses_other_major(self):
        jdk21 = self.tmp / "jdk21"
        (jdk21 / "bin").mkdir(parents=True)
        (jdk21 / "release").write_text('JAVA_VERSION="21.0.2"\n', encoding="utf-8")
        write_exe(
            jdk21 / "bin" / "java",
            "#!/bin/sh\necho 'java.specification.version = 21'\necho 'java.home = %s'\n" % jdk21,
        )
        write_exe(
            self.tmp / "bin" / "java",
            "#!/bin/sh\necho 'java.home = %s'\necho 'java.specification.version = 21'\n" % jdk21,
        )
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/setup-java@v4
                    with:
                      distribution: temurin
                      java-version: "25"
                  - shell: bash
                    run: echo RAN > {marker}
            """
        )
        code, log, _out, err = self.invoke(
            workflow,
            env={"JAVA_HOME": str(jdk21), "PATH": str(self.tmp / "bin")},
            JVM_LIB_DIRS=[str(self.tmp / "jvms")],
        )
        (self.tmp / "jvms").mkdir()
        # JVM_LIB_DIRS was read during the call above; recreate the refusal with the directory in place.
        jvm_root = self.tmp / "only21"
        link = jvm_root / "jdk-21"
        link.mkdir(parents=True)
        (link / "release").write_text('JAVA_VERSION="21.0.1"\n', encoding="utf-8")
        write_exe(link / "bin" / "java", "#!/bin/sh\nexit 0\n")
        code, log, _out, err = self.invoke(
            workflow,
            env={"JAVA_HOME": str(jdk21), "PATH": str(self.tmp / "bin")},
            JVM_LIB_DIRS=[str(jvm_root)],
        )
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn("JDK", err)

    def test_setup_java_prepends_matching_jdk(self):
        jdk = self.tmp / "jdk25"
        (jdk / "bin").mkdir(parents=True)
        (jdk / "release").write_text('JAVA_VERSION="25.0.1"\n', encoding="utf-8")
        write_exe(jdk / "bin" / "java", "#!/bin/sh\necho FAKE25\n")
        workflow = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/setup-java@v4
                    with:
                      distribution: temurin
                      java-version: 25
                      cache: maven
                  - shell: bash
                    run: |
                      java
                      printf '%s' "${{JAVA_HOME-unset}}" > {java_home_out}
            """.format(java_home_out=self.tmp / "java-home.txt")
        )
        code, log, _out, err = self.invoke(workflow, env={"JAVA_HOME": str(jdk)})
        self.assertEqual(code, 0, err)
        self.assertIn("FAKE25", log)
        self.assertIn("25.0.1", log)
        self.assertIn("setup-java: added JDK", log)
        # setup-java sets JAVA_HOME to the JDK it added (the base JAVA_HOME is unset first).
        self.assertEqual(
            (self.tmp / "java-home.txt").read_text(encoding="utf-8"), str(jdk.resolve())
        )

    def test_setup_java_without_base_java_home_sets_it(self):
        jvm_root = self.tmp / "jvm"
        jdk = jvm_root / "jdk-25"
        (jdk / "bin").mkdir(parents=True)
        (jdk / "release").write_text('JAVA_VERSION="25.0.2"\n', encoding="utf-8")
        write_exe(jdk / "bin" / "java", "#!/bin/sh\necho FAKE25\n")
        output = self.tmp / "java-home.txt"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/setup-java@v4
                    with:
                      distribution: temurin
                      java-version: 25
                  - shell: bash
                    run: printf '%s' "${{JAVA_HOME-unset}}" > {output}
            """
        )
        code, log, _out, err = self.invoke(
            workflow,
            env={"JAVA_HOME": None, "PATH": str(link_tools(self.tmp / "host-bin", "bash", "git"))},
            JVM_LIB_DIRS=[str(jvm_root)],
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(output.read_text(encoding="utf-8"), str(jdk.resolve()))
        self.assertIn("setup-java: added JDK 25.0.2 <jvm>/jdk-25/bin\n", log)

    def test_display_path_never_shows_a_local_absolute_path(self):
        repo = REPO.resolve()
        home = pathlib.Path.home().resolve()
        jvm_root = self.tmp / "jvm"
        (jvm_root / "jdk-25" / "bin").mkdir(parents=True)
        with patched(JVM_LIB_DIRS=[str(jvm_root)]):
            self.assertEqual(
                run_job.display_path(repo / "build" / "ci" / "tools", repo), "build/ci/tools"
            )
            if repo != home and home not in repo.parents:
                self.assertEqual(run_job.display_path(home / "x" / "bin", repo), "~/x/bin")
            if home not in jvm_root.parents and repo not in jvm_root.parents:
                self.assertEqual(
                    run_job.display_path(jvm_root / "jdk-25" / "bin", repo), "<jvm>/jdk-25/bin"
                )
            outside = pathlib.Path("/opt/vendor/go/bin")
            self.assertEqual(run_job.display_path(outside, repo), "<system>/go/bin")
            self.assertEqual(run_job.display_path(pathlib.Path("/"), repo), "<system>")

    def test_setup_go_refuses_go_of_another_version(self):
        required = run_job.go_mod_version(REPO)
        # Only bash and git from the host: the host's own go must not satisfy setup-go.
        fakebin = link_tools(self.tmp / "gobin", "bash", "git")
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/setup-go@v5
                    with:
                      go-version-file: go.mod
                  - shell: bash
                    run: go version > {marker}
            """
        )
        write_exe(fakebin / "go", "#!/bin/sh\necho 'go version go1.20.1 linux/amd64'\n")
        code, log, _out, err = self.invoke(workflow, env={"PATH": str(fakebin)})
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn(f"no go {required}", err)

        write_exe(fakebin / "go", f"#!/bin/sh\necho 'go version go{required} linux/amd64'\n")
        code, log, _out, err = self.invoke(
            workflow, env={"PATH": str(fakebin)}, out=self.tmp / "out-match"
        )
        self.assertEqual(code, 0, err)
        self.assertEqual(marker.read_text(encoding="utf-8"), f"go version go{required} linux/amd64\n")
        self.assertIn(f"setup-go: added go{required} ", log)

    def test_setup_node_refuses_other_major_when_download_disabled(self):
        write_exe(self.tmp / "bin" / "node", "#!/bin/sh\necho v20.1.0\n")
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/setup-node@v4
                    with:
                      node-version: 22
                  - shell: bash
                    run: echo RAN > {marker}
            """
        )
        code, log, _out, err = self.invoke(
            workflow,
            env={"PATH": str(self.tmp / "bin")},
            ALLOW_DOWNLOAD=False,
            TOOLS_DIR=str(self.tmp / "tools"),
        )
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn("download is disabled", err)

    def test_setup_node_sha256_mismatch_rejected(self):
        dist = run_job.NODE_DIST
        root = self.tmp / "tree" / dist
        write_node_tree(root)
        archive = self.tmp / "node.tar.gz"
        pack_node_tree(root, archive, dist)
        tools = self.tmp / "tools"
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/setup-node@v4
                    with:
                      node-version: "22"
                  - shell: bash
                    run: echo RAN > {marker}
            """
        )
        code, log, _out, err = self.invoke(
            workflow,
            env={"PATH": "/usr/bin:/bin"},
            ALLOW_DOWNLOAD=True,
            NODE_URL=archive.as_uri(),
            TOOLS_DIR=str(tools),
        )
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn("SHA-256", err)
        self.assertFalse((tools / run_job.NODE_DIST / "bin" / "node").exists())
        self.assertEqual(list(tools.glob("*.partial")), [])
        self.assertTrue(archive.is_file())

    def invoke_setup_node(self, archive, tools, script):
        body = textwrap.indent(textwrap.dedent(script).strip("\n"), "          ")
        path = self.work / "workflow.yml"
        path.write_text(
            "jobs:\n"
            "  job:\n"
            "    runs-on: ubuntu-latest\n"
            "    steps:\n"
            "      - uses: actions/setup-node@v4\n"
            "        with:\n"
            "          node-version: \"22\"\n"
            "      - shell: bash\n"
            "        run: |\n"
            f"{body}\n",
            encoding="utf-8",
        )
        return self.invoke(
            path,
            env={"PATH": "/usr/bin:/bin"},
            ALLOW_DOWNLOAD=True,
            NODE_URL=archive.as_uri(),
            NODE_SHA256=file_sha256(archive),
            TOOLS_DIR=str(tools),
        )

    def pack_fixture(self, link=None):
        dist = run_job.NODE_DIST
        root = self.tmp / "tree" / dist
        write_node_tree(root)
        archive = self.tmp / "node.tar.gz"
        pack_node_tree(root, archive, dist, link=link)
        return archive

    def assert_under_cache(self, cache, text):
        path = pathlib.Path(text)
        self.assertTrue(path.is_file(), text)
        self.assertTrue(cache == path or cache in path.parents, text)

    def test_setup_node_archive_symlinks_resolve_inside_cache(self):
        archive = self.pack_fixture()
        dist = run_job.NODE_DIST
        with tarfile.open(archive, "r:*") as tar:
            links = {member.name: member.linkname for member in tar.getmembers() if member.issym()}
        self.assertEqual(
            links,
            {
                f"{dist}/bin/npm": "../lib/node_modules/npm/bin/npm-cli.js",
                f"{dist}/bin/npx": "../lib/node_modules/npm/bin/npx-cli.js",
                f"{dist}/bin/corepack": "../lib/node_modules/corepack/dist/corepack.js",
            },
        )
        tools = self.tmp / "tools"
        report = self.tmp / "which.txt"
        code, log, _out, err = self.invoke_setup_node(
            archive,
            tools,
            f"""
            npm_path=$(command -v npm)
            npx_path=$(command -v npx)
            npm_real=$(readlink -f "$npm_path")
            npx_real=$(readlink -f "$npx_path")
            printf '%s\\n%s\\n%s\\n%s\\n' "$npm_path" "$npx_path" "$npm_real" "$npx_real" > {report}
            """,
        )
        self.assertEqual(code, 0, err if not log else log)
        self.assertIn("setup-node: added node", log)
        cache = tools.resolve()
        npm_which, npx_which, npm_real, npx_real = report.read_text(encoding="utf-8").splitlines()
        self.assertTrue(npm_which.endswith("/bin/npm"), npm_which)
        self.assertTrue(npx_which.endswith("/bin/npx"), npx_which)
        for found in (npm_which, npx_which):
            self.assertTrue(cache in pathlib.Path(found).parents, found)
        self.assert_under_cache(cache, npm_real)
        self.assert_under_cache(cache, npx_real)
        self.assertTrue(npm_real.endswith("/lib/node_modules/npm/bin/npm-cli.js"), npm_real)
        self.assertTrue(npx_real.endswith("/lib/node_modules/npm/bin/npx-cli.js"), npx_real)
        corepack = tools / dist / "bin" / "corepack"
        self.assertTrue(corepack.is_symlink())
        self.assertEqual(os.readlink(corepack), "../lib/node_modules/corepack/dist/corepack.js")
        self.assert_under_cache(cache, os.path.realpath(corepack))

    def assert_unsafe_link_rejected(self, link):
        archive = self.pack_fixture(link=link)
        tools = self.tmp / "tools"
        marker = self.tmp / "ran"
        outside = self.tmp / "outside"
        before = set(self.tmp.rglob("*"))
        code, log, _out, err = self.invoke_setup_node(
            archive,
            tools,
            f"echo RAN > {marker}",
        )
        member = link["name"]
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn(f"node archive link is not safe: {member}", err)
        self.assertFalse(outside.exists())
        self.assertFalse(os.path.lexists(tools / member))
        cache = tools.resolve()
        leaked = []
        for path in set(self.tmp.rglob("*")) - before:
            try:
                path.resolve().relative_to(cache)
            except ValueError:
                leaked.append(path)
        self.assertEqual(leaked, [])

    def test_setup_node_rejects_symlink_climbing_out_of_cache(self):
        # bin/evil -> ../../../outside leaves the cache from the dist's bin directory.
        dist = run_job.NODE_DIST
        self.assert_unsafe_link_rejected(
            {
                "name": f"{dist}/bin/evil",
                "target": "../../../outside",
                "hard": False,
            }
        )

    def test_setup_node_rejects_absolute_symlink(self):
        dist = run_job.NODE_DIST
        self.assert_unsafe_link_rejected(
            {
                "name": f"{dist}/bin/evil",
                "target": "/bin/sh",
                "hard": False,
            }
        )

    def test_setup_node_rejects_hard_link_outside_cache(self):
        # A hard-link target is relative to the archive root, so ../outside is outside the cache.
        dist = run_job.NODE_DIST
        self.assert_unsafe_link_rejected(
            {
                "name": f"{dist}/bin/evil",
                "target": "../outside",
                "hard": True,
            }
        )

    def test_missing_setup_tool_is_not_on_path(self):
        tools = ("java", "javac", "jar", "jshell", "go", "gofmt", "node", "npm", "npx")
        self.assertEqual(set(tools), set(run_job.STRIPPED_TOOLS))
        for tool in tools:
            with self.subTest(tool=tool):
                marker = self.tmp / f"ran-{tool}"
                write_exe(self.tmp / "fakebin" / tool, f"#!/bin/sh\necho RAN > {marker}\n")
                workflow = self.write_workflow(
                    f"""
                    jobs:
                      job:
                        runs-on: ubuntu-latest
                        steps:
                          - shell: bash
                            run: {tool}
                    """,
                    name=f"{tool}.yml",
                )
                code, log, _out, err = self.invoke(
                    workflow,
                    env={"PATH": str(self.tmp / "fakebin") + os.pathsep + os.environ["PATH"]},
                    out=self.tmp / f"out-{tool}",
                )
                self.assertEqual(code, 1, err)
                self.assertFalse(marker.exists(), tool)
                self.assertIsNotNone(log)
                self.assertTrue(log.endswith("JOB job - exit 1\n"))

    def test_cached_node_rechecks_archive_sha256(self):
        tools = self.tmp / "tools"
        node = tools / run_job.NODE_DIST / "bin" / "node"
        write_exe(node, "#!/bin/sh\necho v22.0.0\n")
        archive = tools / (run_job.NODE_DIST + ".tar.gz")
        archive.write_bytes(b"archive bytes")
        digest = file_sha256(archive)
        marker = tools / (run_job.NODE_DIST + ".verified")
        marker.write_text(digest + "\n", encoding="utf-8")
        with patched(NODE_SHA256=digest):
            self.assertEqual(run_job.cached_node(tools), node)
            # The marker still says verified, but the archive on disk changed.
            archive.write_bytes(b"tampered archive bytes")
            self.assertIsNone(run_job.cached_node(tools))

    def test_reserved_env_keys_rejected(self):
        cases = [
            ("workflow", "PATH", "/nope"),
            ("job", "CI", '"false"'),
            ("step", "JAVA_HOME", "/opt/jdk"),
            ("job", "GOROOT", "/opt/go"),
            ("step", "GOPATH", "/opt/gopath"),
            ("workflow", "GITHUB_RUN_ID", '"999"'),
            ("step", "RUNNER_TEMP", "/tmp/x"),
        ]
        for level, key, value in cases:
            with self.subTest(level=level, key=key):
                marker = self.tmp / f"ran-{key}"
                workflow_env = f"env:\n  {key}: {value}\n" if level == "workflow" else ""
                job_env = f"    env:\n      {key}: {value}\n" if level == "job" else ""
                step_env = f"        env:\n          {key}: {value}\n" if level == "step" else ""
                text = (
                    workflow_env
                    + "jobs:\n  job:\n    runs-on: ubuntu-latest\n"
                    + job_env
                    + "    steps:\n      - shell: bash\n"
                    + step_env
                    + f"        run: touch {marker}\n"
                )
                workflow = self.work / f"reserved-{key}.yml"
                workflow.write_text(text, encoding="utf-8")
                code, log, _out, err = self.invoke(workflow, out=self.tmp / f"out-{key}")
                self.assertEqual(code, 2, err)
                self.assertIsNone(log)
                self.assertFalse(marker.exists())
                self.assertIn(f"unmodelled env key {key}", err)

    def test_with_values_substitute_matrix_expressions(self):
        payload = self.work / "payload"
        payload.mkdir(parents=True)
        (payload / "a.txt").write_text("A", encoding="utf-8")
        relative = payload.relative_to(REPO).as_posix()
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                strategy:
                  matrix:
                    service: [control-api, dispatcher]
                steps:
                  - uses: actions/upload-artifact@v4
                    with:
                      name: reports-${{{{ matrix.service }}}}-${{{{ github.run_id }}}}
                      path: {relative}/a.txt
                      if-no-files-found: error
            """
        )
        code, log, _out, err = self.invoke(workflow, matrix=["service=dispatcher"], run_id="r-7")
        self.assertEqual(code, 0, err)
        copied = self.out / "artifacts" / "reports-dispatcher-r-7" / relative / "a.txt"
        self.assertEqual(copied.read_text(encoding="utf-8"), "A")
        self.assertEqual(
            sorted(child.name for child in (self.out / "artifacts").iterdir()),
            ["reports-dispatcher-r-7"],
        )

    def test_unmodelled_with_key_rejected(self):
        workflow = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v4
                    with:
                      fetch-depth: 1
                  - shell: bash
                    run: "true"
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertIn("fetch-depth", err)

    def test_unmodelled_with_value_rejected(self):
        cases = {
            "distribution": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/setup-java@v4
                        with:
                          distribution: zulu
                          java-version: "25"
            """,
            "java-cache": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/setup-java@v4
                        with:
                          distribution: temurin
                          java-version: "25"
                          cache: gradle
            """,
            "node-cache": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/setup-node@v4
                        with:
                          node-version: "22"
                          cache: npm
            """,
            "go-cache": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/setup-go@v5
                        with:
                          go-version-file: go.mod
                          cache: sometimes
            """,
            "retention": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/upload-artifact@v4
                        with:
                          name: reports
                          path: README.md
                          retention-days: true
            """,
            "missing-policy": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/upload-artifact@v4
                        with:
                          name: reports
                          path: README.md
                          if-no-files-found: abort
            """,
            "java-version": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/setup-java@v4
                        with:
                          distribution: temurin
                          java-version: '21'
            """,
            "node-version": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/setup-node@v4
                        with:
                          node-version: 20
            """,
            "go-version-file": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/setup-go@v5
                        with:
                          go-version-file: other.mod
            """,
            "artifact-name-slash": """
                jobs:
                  job:
                    runs-on: ubuntu-latest
                    steps:
                      - uses: actions/upload-artifact@v4
                        with:
                          name: reports/part
                          path: README.md
            """,
        }
        for name, text in cases.items():
            with self.subTest(name=name):
                workflow = self.write_workflow(text, name=f"{name}.yml")
                code, log, _out, err = self.invoke(workflow, out=self.tmp / name)
                self.assertEqual(code, 2, err)
                self.assertIsNone(log)
                self.assertIn("unmodelled with:", err)

    def test_unmodelled_job_key_rejected(self):
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                services:
                  redis:
                    image: redis
                steps:
                  - shell: bash
                    run: echo RAN > {marker}
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn("services", err)

    def test_unmodelled_step_key_rejected(self):
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    continue-on-error: true
                    run: echo RAN > {marker}
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn("continue-on-error", err)

    def test_unmodelled_if_rejected(self):
        marker = self.tmp / "ran"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - if: github.event_name == 'pull_request'
                    shell: bash
                    run: echo RAN > {marker}
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn("unmodelled if:", err)

    def test_workflow_defaults_rejected(self):
        workflow = self.write_workflow(
            """
            defaults:
              run:
                shell: bash
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - run: "true"
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertIn("defaults", err)

    def test_shell_on_uses_step_rejected(self):
        workflow = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/checkout@v4
                    shell: bash
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertIn("shell", err)

    def test_list_jcstress_excludes_selftest(self):
        source = self.tmp / "src"
        write_java = (
            (
                source / "dev/fleetrelay/jcstress/selftest/HiddenStress.java",
                "package dev.fleetrelay.jcstress.selftest;\n"
                "@JCStressTest\npublic class HiddenStress {}\n",
            ),
            (
                source / "dev/fleetrelay/jcstress/relay/ShownStress.java",
                "package dev.fleetrelay.jcstress.relay;\n"
                "@JCStressTest\npublic class ShownStress {}\n",
            ),
            (
                source / "dev/fleetrelay/jcstress/relay/Plain.java",
                "package dev.fleetrelay.jcstress.relay;\n"
                "public class Plain {}\n",
            ),
        )
        for path, text in write_java:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        workflow = self.write_workflow(
            r"""
            name: jcstress
            jobs:
              jcstress-quick:
                runs-on: ubuntu-latest
                steps:
                  - name: tests
                    shell: bash
                    run: |
                      java/scripts/jcstress-check '^dev\.fleetrelay\.jcstress\.(?!selftest\.)' --mode quick
            """
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        with patched(JCSTRESS_SRC=str(source)), redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_job.main(["--list-jcstress", str(workflow)])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(
            stdout.getvalue(),
            "dev.fleetrelay.jcstress.relay.ShownStress\n",
        )
        self.assertNotIn("selftest", stdout.getvalue())
        self.assertNotIn("Plain", stdout.getvalue())

    def test_list_jcstress_refuses_divergent_regex(self):
        workflow = self.write_workflow(
            r"""
            jobs:
              jcstress-quick:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: |
                      java/scripts/jcstress-check '\Z' --mode quick
            """
        )
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = run_job.main(["--list-jcstress", str(workflow)])
        self.assertEqual(code, 2, stderr.getvalue())
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn(r"\z/\Z", stderr.getvalue())

    def test_log_sanitizes_repo_home_host_user(self):
        repo = str(REPO.resolve())
        home = str(pathlib.Path.home().resolve())
        host = socket.gethostname()
        user = pwd.getpwuid(os.getuid()).pw_name
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: |
                      printf '%s\\n' '{repo}' '{home}' '{host}' '{user}'
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 0, err)
        self.assertNotIn(repo, log)
        self.assertNotIn(home, log)
        self.assertNotIn(host.lower(), log.lower())
        self.assertNotIn(user.lower(), log.lower())
        self.assertIn("<repo>", log)
        self.assertIn("~", log)
        self.assertIn("<host>", log)
        self.assertIn("<user>", log)

    def test_names_are_not_expression_checked(self):
        workflow = self.write_workflow(
            """
            name: ${{ github.repository }}
            concurrency:
              group: ${{ github.ref }}
              cancel-in-progress: true
            jobs:
              job:
                name: ${{ matrix.service }}
                runs-on: ubuntu-latest
                steps:
                  - name: ${{ github.token }}
                    shell: bash
                    run: "true"
            """
        )
        code, _log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 0, err)

    def test_existing_log_refused(self):
        workflow = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: "true"
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 0, err)
        first = log
        code, again, _out, err = self.invoke(workflow)
        self.assertEqual(code, 2, err)
        self.assertIn("already exists", err)
        self.assertEqual((self.out / "job.log").read_text(encoding="utf-8"), first)
        self.assertEqual(again, first)

    def test_workflow_outside_repo_rejected(self):
        outside = self.tmp / "outside.yml"
        outside.write_text("jobs: {}\n", encoding="utf-8")
        code, log, _out, err = self.invoke(outside)
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertIn("outside", err)

    def test_upload_artifact_copies_and_missing_files(self):
        payload = self.work / "payload"
        (payload / "nested").mkdir(parents=True)
        (payload / "a.txt").write_text("A", encoding="utf-8")
        (payload / "nested" / "b.txt").write_text("B", encoding="utf-8")
        relative = payload.relative_to(REPO).as_posix()
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/upload-artifact@v4
                    with:
                      name: reports
                      path: |
                        {relative}/**
                      retention-days: 7
                      if-no-files-found: error
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 0, err)
        copied = self.out / "artifacts" / "reports" / relative
        self.assertEqual((copied / "a.txt").read_text(encoding="utf-8"), "A")
        self.assertEqual((copied / "nested" / "b.txt").read_text(encoding="utf-8"), "B")
        self.assertIn("copied 2 file", log)

        missing = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/upload-artifact@v4
                    with:
                      name: empty
                      path: build/ci/test-run-job/does-not-exist/**
                      if-no-files-found: error
                  - if: always()
                    shell: bash
                    run: "true"
            """,
            name="missing.yml",
        )
        code, log, _out, err = self.invoke(missing, out=self.tmp / "missing")
        self.assertEqual(code, 1, err)
        self.assertIn("error: no files found", log)

        warned = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/upload-artifact@v4
                    with:
                      name: empty
                      path: build/ci/test-run-job/does-not-exist/**
                      if-no-files-found: warn
            """,
            name="warn.yml",
        )
        code, log, _out, err = self.invoke(warned, out=self.tmp / "warn")
        self.assertEqual(code, 0, err)
        self.assertIn("warning: no files found", log)

    def test_upload_artifact_omits_tool_cache(self):
        # TOOLS_DIR is a symlink to the cache directory. The upload walks the
        # real directory and does not follow that symlink, so the matched
        # paths do not contain the symlink's name. Only a comparison of
        # resolved paths treats those files as inside the tool cache.
        payload = self.work / "payload"
        cache = payload / "tools"
        (cache / "partial").mkdir(parents=True)
        (cache / "unpacked" / "bin").mkdir(parents=True)
        (cache / "node.tar.gz").write_text("archive", encoding="utf-8")
        (cache / "partial" / "node.tar.gz.partial").write_text("partial", encoding="utf-8")
        (cache / "unpacked" / "bin" / "node").write_text("node", encoding="utf-8")
        link = payload / "tools-link"
        link.symlink_to(cache, target_is_directory=True)
        (payload / "kept.txt").write_text("kept", encoding="utf-8")
        relative = payload.relative_to(REPO).as_posix()
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/upload-artifact@v4
                    with:
                      name: lab-out
                      path: {relative}
            """
        )
        code, log, _out, err = self.invoke(workflow, TOOLS_DIR=str(link))
        self.assertEqual(code, 0, err if not log else log)
        artifact = self.out / "artifacts" / "lab-out"
        files = sorted(
            path.relative_to(artifact).as_posix()
            for path in artifact.rglob("*")
            if path.is_file()
        )
        self.assertEqual(files, [f"{relative}/kept.txt"])
        self.assertEqual(
            (artifact / relative / "kept.txt").read_text(encoding="utf-8"),
            "kept",
        )
        shown = link.resolve().relative_to(REPO.resolve()).as_posix()
        self.assertIn(
            f"upload-artifact: left out 3 file(s) under {shown} (run-job tool cache)",
            log,
        )
        self.assertIn("upload-artifact: copied 1 file(s) to artifacts/lab-out", log)
        self.assertNotIn(str(REPO.resolve()), log)
        self.assertNotIn(str(pathlib.Path.home().resolve()), log)
        self.assertNotIn(str(link), log)
        self.assertNotIn(str(cache.resolve()), log)
        for entry in log.splitlines():
            if "left out" not in entry:
                continue
            self.assertNotIn("<repo>", entry)
            self.assertNotIn("~", entry)
            under = entry.split(" under ", 1)[1]
            self.assertFalse(under.startswith("/"), entry)

    def test_upload_artifact_only_tool_cache_is_missing(self):
        cache = self.work / "only" / "tools"
        (cache / "nested").mkdir(parents=True)
        (cache / "a.txt").write_text("A", encoding="utf-8")
        (cache / "nested" / "b.txt").write_text("B", encoding="utf-8")
        relative = cache.relative_to(REPO).as_posix()
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - uses: actions/upload-artifact@v4
                    with:
                      name: cache-only
                      path: {relative}
                      if-no-files-found: error
            """
        )
        code, log, _out, err = self.invoke(workflow, TOOLS_DIR=str(cache))
        self.assertEqual(code, 1, err if not log else log)
        self.assertIn("error: no files found for artifact cache-only", log)
        self.assertNotIn("copied ", log)
        self.assertFalse((self.out / "artifacts" / "cache-only").exists())
        shown = cache.resolve().relative_to(REPO.resolve()).as_posix()
        self.assertIn(
            f"upload-artifact: left out 2 file(s) under {shown} (run-job tool cache)",
            log,
        )

    def test_step_timeout_kills_group(self):
        marker = self.tmp / "done"
        pidfile = self.tmp / "grandchild.pid"

        def cleanup_grandchild():
            if not pidfile.is_file():
                return
            text = pidfile.read_text(encoding="utf-8").strip()
            if not text.isdigit():
                return
            try:
                os.kill(int(text), signal.SIGKILL)
            except OSError:
                pass

        self.addCleanup(cleanup_grandchild)
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    timeout-minutes: 0.02
                    run: |
                      echo "child starting"
                      sleep 30 &
                      echo $! > {pidfile}
                      wait
                  - if: always()
                    shell: bash
                    run: echo DONE > {marker}
            """
        )
        started = time.monotonic()
        code, log, _out, err = self.invoke(workflow)
        elapsed = time.monotonic() - started
        self.assertEqual(code, 1, err)
        self.assertLess(elapsed, 4, log)
        self.assertTrue(marker.exists())
        self.assertIn("timed out", log)
        self.assertEqual(log.splitlines().count("child starting"), 1)
        self.assertTrue(log.endswith("JOB job - exit 1\n"))
        self.assertTrue(pidfile.is_file(), log)
        pid = int(pidfile.read_text(encoding="utf-8").strip())
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            if not pathlib.Path(f"/proc/{pid}").exists():
                break
            time.sleep(0.02)
        self.assertFalse(pathlib.Path(f"/proc/{pid}").exists(), f"grandchild {pid} still alive")

    def test_job_timeout_cancels_and_always_runs(self):
        failed_marker = self.tmp / "failed"
        always_marker = self.tmp / "always"
        workflow = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                timeout-minutes: 0.02
                steps:
                  - shell: bash
                    run: sleep 30
                  - if: failure()
                    shell: bash
                    run: echo FAIL > {failed_marker}
                  - if: always()
                    shell: bash
                    run: |
                      sleep 0.5
                      echo ALWAYS > {always_marker}
            """
        )
        code, log, _out, err = self.invoke(workflow)
        self.assertEqual(code, 1, err)
        self.assertFalse(failed_marker.exists(), log)
        self.assertTrue(always_marker.is_file(), log)
        self.assertEqual(always_marker.read_text(encoding="utf-8"), "ALWAYS\n")
        self.assertIn("run-job: job timed out after 0.02 minutes (cancelled)\n", log)
        self.assertIn("skipped (cancelled)\n", log)
        self.assertTrue(log.endswith("JOB job - exit 1\n"))

    def test_upload_artifact_exclude_rejected(self):
        marker = self.tmp / "ran-multi"
        multiline = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: echo RAN > {marker}
                  - uses: actions/upload-artifact@v4
                    with:
                      name: reports
                      path: |
                        README.md
                        !README.md
            """,
            name="exclude-multi.yml",
        )
        code, log, _out, err = self.invoke(multiline, out=self.tmp / "exclude-multi")
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(marker.exists())
        self.assertIn("path exclusion", err)

        single_marker = self.tmp / "ran-single"
        single = self.write_workflow(
            f"""
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: echo RAN > {single_marker}
                  - uses: actions/upload-artifact@v4
                    with:
                      name: reports
                      path: '!secret'
            """,
            name="exclude-single.yml",
        )
        code, log, _out, err = self.invoke(single, out=self.tmp / "exclude-single")
        self.assertEqual(code, 2, err)
        self.assertIsNone(log)
        self.assertFalse(single_marker.exists())
        self.assertIn("path exclusion", err)

    def test_relative_out_path_and_runner_temp_are_absolute(self):
        # --out is relative to the invoking cwd. A child that leaves that
        # directory must still resolve PATH and RUNNER_TEMP.
        rel_out = self.work.relative_to(REPO) / "rel-out"
        workflow = self.write_workflow(
            """
            jobs:
              job:
                runs-on: ubuntu-latest
                steps:
                  - shell: bash
                    run: |
                      cd / && test "$(command -v ls)" != "" && case ":$PATH:" in *:[!/]*) echo "relative PATH entry"; exit 1;; esac && case "$RUNNER_TEMP" in /*) ;; *) exit 1;; esac
            """
        )
        repo = str(REPO.resolve())
        home = str(pathlib.Path.home().resolve())
        host = socket.gethostname()
        user = pwd.getpwuid(os.getuid()).pw_name
        with chdir(REPO):
            code, log, _out, err = self.invoke(workflow, out=rel_out)
        self.assertEqual(code, 0, err if not log else log)
        out_dir = (REPO / rel_out).resolve()
        private = out_dir / "path"
        self.assertTrue(private.is_dir())
        self.assertEqual(private.parent, out_dir)
        self.assertNotIn(repo, log)
        self.assertNotIn(home, log)
        self.assertNotIn(host.lower(), log.lower())
        self.assertNotIn(user.lower(), log.lower())
        bash_lines = [line for line in log.splitlines() if line.startswith("$ bash ")]
        self.assertTrue(bash_lines, log)
        for line in bash_lines:
            self.assertIn("<repo>/", line)
            self.assertIn("/steps/1.sh", line)
            self.assertNotIn(repo, line)


if __name__ == "__main__":
    unittest.main()
