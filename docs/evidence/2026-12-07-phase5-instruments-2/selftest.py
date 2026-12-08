#!/usr/bin/env python3
"""P5-15 self-test driver (Scope 6): one short cell per new instrument feature, the negative controls and the
recording-overhead cell of the native-memory events, each run through the committed tools exactly as a measuring
package would run them.

Usage:
  python3 -B selftest.py run --prefix PREFIX --images IMAGES --out DIR [--only STEP ...]
  python3 -B selftest.py prereg --images IMAGES --out DIR
  python3 -B selftest.py publish --prefix PREFIX --out DIR
  python3 -B selftest.py list
  python3 -B selftest.py probe --mode host|private --image IMAGE --name NAME --out FILE

PREFIX is the label prefix of every attempt (for example p5-15-st-); a self-test label carries the -st- infix, so it
runs without a quiet window's manifest (labkit.manifest_required). IMAGES is the Java image set built from this tree.
The prereg step writes DIR/prereg.json (the cells the pair, startup and negative steps use) and
DIR/images/images-wrong.json (IMAGES with the Java gateway's image id replaced, the void control's variant B). DIR
receives commands.jsonl (one line per step: step, argv, expected and actual exit code, UTC start and end) and
logs/<step>.log. Attempt directories stay where the tools write them (build/perf/<label>); publish copies them.

Steps run in the order listed by `list`. Each step is a separate process. Options that only govern how the host
schedules the run (a lock file each step is wrapped in, a file whose presence stops the run before the next step)
are given with --step-lock and --pause-file and are not recorded.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import pathlib
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve()
while not (ROOT / "java" / "perf" / "perfkit.py").is_file():
    if ROOT.parent == ROOT:
        raise SystemExit("selftest.py must live inside the repository")
    ROOT = ROOT.parent
sys.path.insert(0, str(ROOT / "java" / "perf"))
sys.path.insert(0, str(ROOT / "java" / "scripts"))

PY = ["python3", "-B"]
RUNNER = PY + ["java/loadgen/selftest/run"]
STARTUP = PY + ["java/perf/startup"]
FAILOVER_RUN = PY + ["java/perf/failover.py", "run"]
HEADER_RUN = PY + ["java/perf/headerload.py", "perf"]
PINCONTROL = PY + ["java/perf/pincontrol"]
DOCKER = ["docker"]
LAB_RUN = PY + ["java/scripts/lab-run"]
OPEN_RUN = {"mode": "open", "sessions": 100, "rate": 50, "warmup_seconds": 10, "steady_seconds": 30}
SHORT_RUN = {"mode": "open", "sessions": 20, "rate": 10, "warmup_seconds": 5, "steady_seconds": 10}
OPEN = ["--side", "java", "--sessions", "100", "--rate", "50", "--warmup", "10", "--steady", "30"]
SHORT = ["--side", "java", "--sessions", "20", "--rate", "10", "--warmup", "5", "--steady", "10"]
PIDS = 1200
GROUP = "java_opts_append[gateway-a,gateway-b]"
SERIAL, G1 = "-XX:+UseSerialGC", "-XX:+UseG1GC"
# control-api is not in the group: both halves carry this one option on it, so its final flags are recorded on both
# sides and shown equal.
UNNAMED = "-Dfrj.selftest.unnamed=true"
GROUP_OVERRIDES = {"java_opts_append": {"gateway-a": SERIAL, "gateway-b": SERIAL, "control-api": UNNAMED}}
STOP_GRACE_S, EXIT_TIMEOUT_S = 10, 60
FAILOVER = ["--warmup", "20", "--settle", "30"]
HEADER = ["--service", "gateway-a", "--connections", "10", "--head-bytes", "8192", "--hold", "20"]
WRONG_ID = "sha256:" + "0" * 64
# Item 2a: a mapping value against the string value on both named services.
MAP_A = {"gateway-a": "-Dfrj.st.a=1", "gateway-b": "-Dfrj.st.b=1"}
MAP_B = "-Dfrj.st=0"
# Item 5a/5: the committed native-memory settings file, passed through --jvm-settings for the jfr record.
NATIVE_JFC = "java/perf/jvmrec-native.jfc"
NATIVE = ["--jvm-record", "gateway-a=nmt,jfr", "--jvm-settings", f"gateway-a={NATIVE_JFC}",
          "--jvm-record", "control-api=nmt,jfr", "--jvm-settings", f"control-api={NATIVE_JFC}"]
# Item 5: whether jdk.DirectBufferStatistics and NMT see Netty's direct memory when Netty may use sun.misc.Unsafe.
UNSAFE = ["--java-opts", "gateway-a=--sun-misc-unsafe-memory-access=allow"]
# Item 1a: a prefix every HotSpot JVM starts exactly once (the finalizer thread), and the gateway's platform-thread
# pool prefix (recorded only: the default image runs the virtual-thread mode).
ONE_THREAD, POOL = "Finalizer", "grpc-pt-"
CHECKS = ["--thread-prefix", ONE_THREAD, "--thread-prefix", POOL]
# Item 5c: the current Java 25 runtime (the gateway image of the image set) and a public Java 21 JRE.
JAVA21 = "eclipse-temurin:21-jre"
PIN_DEFAULT, PIN_OFF = "java/perf/jvmrec-default.jfc", "java/perf/pincontrol-off.jfc"
# AM2.3: one option group over all three Java services, one value on both sides, with the gateways at two CPUs.
GROUP3 = "java_opts_append[control-api,gateway-a,gateway-b]"
GROUP3_VALUE = "-Dfrj.st.g3=1"
GATEWAY_2CPU = {"gateway_cpus": 2, "cpuset_plan": "gateways-2cpu"}
# AM4.2: a two-level sweep of a preregistered option-group cell, variant B, with pids_limit and item 1a expectations.
# Without P5-3 in the tree the variant is a property the image ignores and the pool prefix is expected 0 on both
# variants; with P5-3 the variant is its platform mode and the expectation is C from P5-3's formula at PIDS (given
# with prereg --pool-threads; the prereg step refuses to guess it).
SWEEP_LEVELS, SWEEP_THRESHOLD_US = "100,200", 1_000_000
SWEEP_RUN = {"mode": "open", "rate": 50, "warmup_seconds": 10, "steady_seconds": 20,
             "sweep_schedule": [100, 200], "sweep_threshold_us": SWEEP_THRESHOLD_US, "sweep_metric": "receipt"}
SWEEP_ARGS = ["--side", "java", "--schedule", SWEEP_LEVELS, "--threshold-us", str(SWEEP_THRESHOLD_US), "--rate", "50",
              "--warmup", "10", "--steady", "20"]
P53_MARKER = "fleetrelay.threads"


def p53_merged():
    """Whether P5-3's thread-mode property is in this tree's gateway source."""
    source = ROOT / "java" / "stream-gateway" / "src" / "main"
    return source.is_dir() and any(P53_MARKER in path.read_text(errors="replace")
                                   for path in source.rglob("*.java"))


def sweep_variants():
    if p53_merged():
        return "-Dfleetrelay.threads=virtual", "-Dfleetrelay.threads=platform"
    return "-Dfrj.st.sweep=A", "-Dfrj.st.sweep=B"


# Steps that start no container and no build (the prereg file and the refusals that stop before an attempt): they do
# not take the step lock.
LIGHT_STEPS = ("prereg", "neg-pids-low", "neg-pids-high", "neg-grp-unknown", "neg-grp-repeat", "neg-native",
               "neg-map-outside", "neg-set-ignored", "neg-set-outside")


def steps(prefix, images, out):
    """[(step, argv, expected exit code or 'nonzero')]. Paths are repository-relative where they can be."""
    p, img = prefix, images
    listed = ROOT / img
    gateway25 = next((row["tag"] for row in (json.loads(listed.read_text()) if listed.is_file() else [])
                      if (row["service"], row["side"]) == ("stream-gateway", "java")), "<gateway image of IMAGES>")
    prereg = f"{out}/prereg.json"
    wrong = f"{out}/images/images-wrong.json"
    me = PY + [rel(pathlib.Path(__file__).resolve())]
    rows = [
        ("pids", RUNNER + ["open", "--label", f"{p}pids", *SHORT, "--images", img, "--pids-limit", str(PIDS)], 0),
        # AM4.2: with P5-3 in the tree the prereg step needs C (P515_POOL_THREADS, the same value sweep_argv reads).
        ("prereg", me + ["prereg", "--images", img, "--out", out]
         + (["--pool-threads", os.environ["P515_POOL_THREADS"]] if os.environ.get("P515_POOL_THREADS") else []), 0),
    ]
    for cell in ("grp-aa", "grp", "grp-map"):
        rows.append((cell, RUNNER + ["pairs", "--prereg", prereg, "--cell", cell, "--label-prefix", f"{p}{cell}-",
                                     "--images-a", img, "--images-b", img, "--image-set-a", "java",
                                     "--image-set-b", "java"], 0))
    rows += [
        ("su-aa", STARTUP + ["service", "--service", "gateway-a", "--reps", "1", "--order", "AB", "--label",
                             f"{p}su-aa", "--prereg", prereg, "--cell", "su-aa", "--images-a", img, "--images-b", img],
         0),
        ("su-sigterm", STARTUP + ["sigterm", "--service", "gateway-a", "--reps", "1", "--order", "AB", "--label",
                                  f"{p}su-sigterm", "--prereg", prereg, "--cell", "su-sigterm", "--images-a", img,
                                  "--images-b", img, "--stop-grace", str(STOP_GRACE_S),
                                  "--expect", "cgroup_root.gateway-a=0::/"], 0),
        ("su-silent", STARTUP + ["silent-pg", "--service", "gateway-a", "--reps", "1", "--order", "AB", "--label",
                                 f"{p}su-silent", "--prereg", prereg, "--cell", "su-silent", "--images-a", img,
                                 "--images-b", img, "--exit-timeout", str(EXIT_TIMEOUT_S)], 0),
        # AM7.1: the first-command mode of the variant mode (the whole stack; the restart check covers every
        # application service once the command succeeded).
        ("su-first", STARTUP + ["first-command", "--reps", "1", "--order", "AB", "--label", f"{p}su-first",
                                "--prereg", prereg, "--cell", "su-first", "--images-a", img, "--images-b", img], 0),
        ("failover", FAILOVER_RUN + ["--label", f"{p}fo", "--side", "java", "--images", img, *FAILOVER], 0),
        ("headerload", HEADER_RUN + ["--label", f"{p}hl", "--side", "java", "--images", img, *HEADER], 0),
        # Items 5, 5a, 5b: native memory, heap and metaspace after GC under load, the settings file through
        # --jvm-settings, next to the exit summary of the same run.
        ("native", RUNNER + ["open", "--label", f"{p}native", *OPEN, "--images", img, *NATIVE], 0),
        # Item 5: the same cell with Netty allowed to use sun.misc.Unsafe (diagnostic, where direct memory appears).
        ("native-unsafe", RUNNER + ["open", "--label", f"{p}native-unsafe", *OPEN, "--images", img, *NATIVE,
                                    *UNSAFE], 0),
        # Recording overhead of the native-memory events: the same cell with the exit summary only.
        ("oh-nmt", RUNNER + ["open", "--label", f"{p}oh-nmt", *OPEN, "--images", img,
                             "--jvm-record", "gateway-a=nmt", "--jvm-record", "control-api=nmt"], 0),
        # Item 1a: expectations that hold (cgroup root 0::/, one finalizer thread) and one that cannot (void).
        ("checks", RUNNER + ["open", "--label", f"{p}checks", *SHORT, "--images", img, *CHECKS,
                             "--expect", "cgroup_root.gateway-a=0::/", "--expect", "cgroup_root.control-api=0::/",
                             "--expect", f"threads.gateway-a.{ONE_THREAD}=1"], 0),
        ("checks-void", RUNNER + ["open", "--label", f"{p}checks-void", *SHORT, "--images", img, *CHECKS,
                                  "--expect", "cgroup_root.gateway-a=0::/elsewhere"], 1),
        # AM1.1: the item 1a reading on one container of the Java runtime image with a shared and with a private
        # cgroup namespace (no compose change; the container is removed on every exit path).
        ("cgns-host", me + ["probe", "--mode", "host", "--image", gateway25, "--name", f"frj-{p}cgns-host",
                            "--out", f"{out}/probes/cgns-host.json"], 0),
        ("cgns-private", me + ["probe", "--mode", "private", "--image", gateway25, "--name", f"frj-{p}cgns-private",
                               "--out", f"{out}/probes/cgns-private.json"], 0),
        # AM2.3: a three-service option-group A/A pair with the gateways at two CPUs.
        ("grp3-2cpu", RUNNER + ["pairs", "--prereg", prereg, "--cell", "grp3-2cpu", "--label-prefix",
                                f"{p}grp3-2cpu-", "--images-a", img, "--images-b", img, "--image-set-a", "java",
                                "--image-set-b", "java"], 0),
        # AM3.2: an image_set Java-only A/A pair (the same Java images file on both sides).
        ("img-aa", RUNNER + ["pairs", "--prereg", prereg, "--cell", "img-aa", "--label-prefix", f"{p}img-aa-",
                             "--images-a", img, "--images-b", img, "--image-set-a", "java", "--image-set-b", "java"],
         0),
        # AM4.2: a two-level sweep of a preregistered cell, variant B; the command line repeats the cell's overrides.
        ("sweep-b", RUNNER + ["sweep", "--label-prefix", f"{p}sw-", *SWEEP_ARGS, "--images", img,
                              "--prereg", prereg, "--cell", "sweep", "--variant", "B", *sweep_argv(),
                              "--out", f"{out}/sweep-b.json"], 0),
        # AM5.1: one short run with the class-load record on the current image set (no application archive: the
        # JDK's default archive mapped, the application's classes from its jars).
        ("classload", RUNNER + ["open", "--label", f"{p}classload", *SHORT, "--images", img,
                                "--jvm-record", "gateway-a=classload", "--jvm-record", "control-api=classload"], 0),
        # Item 5c: the pinning positive control on Java 25 and Java 21, default .jfc at 20 ms and at 1 ms.
        ("pull-java21", DOCKER + ["pull", "--quiet", JAVA21], 0),
        ("pin-25-20ms", PINCONTROL + ["--image", gateway25, "--settings", PIN_DEFAULT, "--threshold", "20ms",
                                      "--label", f"{p}pin-25-20ms"], 0),
        ("pin-25-1ms", PINCONTROL + ["--image", gateway25, "--settings", PIN_DEFAULT, "--threshold", "1ms",
                                     "--label", f"{p}pin-25-1ms"], 0),
        ("pin-21-20ms", PINCONTROL + ["--image", JAVA21, "--settings", PIN_DEFAULT, "--threshold", "20ms",
                                      "--label", f"{p}pin-21-20ms"], 0),
        ("pin-21-1ms", PINCONTROL + ["--image", JAVA21, "--settings", PIN_DEFAULT, "--threshold", "1ms",
                                     "--label", f"{p}pin-21-1ms"], 0),
        # Negative controls.
        ("neg-pids-low", RUNNER + ["open", "--label", f"{p}neg-pids-low", *SHORT, "--images", img,
                                   "--pids-limit", "100"], 2),
        ("neg-pids-high", HEADER_RUN + ["--label", f"{p}neg-pids-high", "--side", "java", "--images", img,
                                        *HEADER, "--pids-limit", "70000"], 2),
        ("neg-grp-mixed", RUNNER + ["open", "--label", f"{p}neg-grp-mixed", *SHORT, "--images", img,
                                    "--prereg", prereg, "--cell", "grp-single", "--variant", "B",
                                    "--java-opts", f"gateway-a={G1}", "--java-opts", f"gateway-b={SERIAL}",
                                    "--java-opts", f"control-api={UNNAMED}"], 1),
        ("neg-grp-unknown", RUNNER + ["pairs", "--prereg", prereg, "--cell", "grp-unknown", "--label-prefix",
                                      f"{p}neg-grp-unknown-", "--images-a", img, "--images-b", img,
                                      "--image-set-a", "java", "--image-set-b", "java"], 2),
        ("neg-grp-repeat", RUNNER + ["pairs", "--prereg", prereg, "--cell", "grp-repeat", "--label-prefix",
                                     f"{p}neg-grp-repeat-", "--images-a", img, "--images-b", img,
                                     "--image-set-a", "java", "--image-set-b", "java"], 2),
        ("su-void", STARTUP + ["service", "--service", "gateway-a", "--reps", "1", "--order", "AB", "--label",
                               f"{p}su-void", "--prereg", prereg, "--cell", "su-void", "--images-a", img,
                               "--images-b", wrong], 1),
        ("neg-native", RUNNER + ["open", "--label", f"{p}neg-native", *SHORT, "--images", img,
                                 "--jvm-record", "gateway-a=native"], 2),
        ("neg-map-outside", RUNNER + ["pairs", "--prereg", prereg, "--cell", "grp-map-outside", "--label-prefix",
                                      f"{p}neg-map-outside-", "--images-a", img, "--images-b", img,
                                      "--image-set-a", "java", "--image-set-b", "java"], 2),
        # Item 5a: a settings file whose SHA-256 differs from prereg.json's, one ignored by git, one outside.
        ("neg-set-sha", RUNNER + ["open", "--label", f"{p}neg-set-sha", *SHORT, "--images", img,
                                  "--prereg", prereg, "--cell", "set-sha", *NATIVE[:4]], 1),
        ("neg-set-ignored", RUNNER + ["open", "--label", f"{p}neg-set-ignored", *SHORT, "--images", img,
                                      "--jvm-record", "gateway-a=jfr", "--jvm-settings",
                                      "gateway-a=build/p515-selftest/ignored.jfc"], 2),
        ("neg-set-outside", RUNNER + ["open", "--label", f"{p}neg-set-outside", *SHORT, "--images", img,
                                      "--jvm-record", "gateway-a=jfr", "--jvm-settings",
                                      "gateway-a=../outside.jfc"], 2),
        # AM4.2: the same sweep without --pids-limit: under --prereg an override the cell preregisters is required,
        # so the first level fails at the prereg comparison (limits differs: pids_limit 128 against 1,200; exit 1)
        # before compose up; the sweep stops there and exits 0 (a level that fails is a level that does not hold); check.py reads the
        # level's run.json and neg-sweep-bare.json.
        ("neg-sweep-bare", RUNNER + ["sweep", "--label-prefix", f"{p}neg-sw-", *SWEEP_ARGS, "--images", img,
                                     "--prereg", prereg, "--cell", "sweep", "--variant", "B",
                                     *sweep_argv(pids=False), "--out", f"{out}/neg-sweep-bare.json"], 0),
        # Item 5c: the pinned event disabled in the settings file is reported as not enabled, never as no pinning.
        ("neg-pin-off", PINCONTROL + ["--image", JAVA21, "--settings", PIN_OFF, "--threshold", "20ms",
                                      "--label", f"{p}neg-pin-off"], 0),
        ("neg-pin-off-25", PINCONTROL + ["--image", gateway25, "--settings", PIN_OFF, "--threshold", "20ms",
                                         "--label", f"{p}neg-pin-off-25"], 0),
    ]
    return rows


def sweep_overrides(pool_threads=0):
    """The sweep cell's overrides as variant A carries them (prereg) and its item 1a expectations."""
    a, _b = sweep_variants()
    expect = {"cgroup_root.gateway-a": "0::/", "cgroup_root.gateway-b": "0::/",
              f"threads.gateway-a.{ONE_THREAD}": 1, f"threads.gateway-b.{ONE_THREAD}": 1,
              f"threads.gateway-a.{POOL}": {"A": 0, "B": pool_threads},
              f"threads.gateway-b.{POOL}": {"A": 0, "B": pool_threads}}
    return {"java_opts_append": {"gateway-a": a, "gateway-b": a}, "pids_limit": PIDS,
            "thread_prefixes": [ONE_THREAD, POOL], "expect": expect}


def sweep_argv(pids=True, pool_threads=None):
    """The command line of the sweep's variant-B levels: the cell's overrides with variant B's value."""
    if pool_threads is None:
        pool_threads = int(os.environ.get("P515_POOL_THREADS", "0"))
    _a, b = sweep_variants()
    overrides = sweep_overrides(pool_threads)
    argv = ["--java-opts", f"gateway-a={b}", "--java-opts", f"gateway-b={b}"]
    if pids:
        argv += ["--pids-limit", str(PIDS)]
    for prefix in overrides["thread_prefixes"]:
        argv += ["--thread-prefix", prefix]
    for key, value in sorted(overrides["expect"].items()):
        argv += ["--expect", f"{key}={json.dumps(value) if isinstance(value, dict) else value}"]
    return argv


def probe_main(argv):
    """AM1.1: start one container of IMAGE with --cgroupns=MODE (no network, the lab's CPU, memory and pids limits,
    a sleeping process in place of the service) and read it with item 1a's method: docker exec cat
    /proc/self/cgroup and HostConfig.CgroupnsMode. Writes FILE; removes the container on every exit path. Exit 0
    when both readings were taken (FILE's holds says whether the root is as expected), 1 otherwise."""
    parser = argparse.ArgumentParser(prog="selftest.py probe")
    parser.add_argument("--mode", required=True, choices=("host", "private"))
    parser.add_argument("--image", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if not args.name.startswith("frj-") or "/" in args.name:
        print("a probe container's name starts with frj-", file=sys.stderr)
        return 2

    def docker(*command):
        proc = subprocess.run(["docker", *command], capture_output=True, text=True, timeout=120)
        return proc.returncode, proc.stdout, proc.stderr

    row = {"mode": args.mode, "image": args.image, "name": args.name, "method": "docker exec <container> cat "
           "/proc/self/cgroup and docker inspect -f '{{.HostConfig.CgroupnsMode}}' <container> (item 1a)"}
    code = 1
    try:
        image_code, image_id, _ = docker("image", "inspect", "-f", "{{.Id}}", args.image)
        row["image_id"] = image_id.strip() if image_code == 0 else None
        started, out, err = docker("run", "-d", "--name", args.name, f"--cgroupns={args.mode}", "--network", "none",
                                   "--cpus", "1", "--memory", "256m", "--pids-limit", "128",
                                   "--label", "frj.selftest=p5-15", "--entrypoint", "sleep", args.image, "120")
        if started != 0:
            row["error"] = f"docker run exited {started}: {err.strip()[:300]}"
            return 1
        inspected, mode, err = docker("inspect", "-f", "{{.HostConfig.CgroupnsMode}}", args.name)
        row["cgroupns_mode"] = mode.strip() if inspected == 0 else None
        read, inside, err = docker("exec", args.name, "cat", "/proc/self/cgroup")
        row["cgroup_inside"] = inside.strip() if read == 0 else None
        if read != 0:
            row["error"] = f"docker exec cat exited {read}: {err.strip()[:300]}"
        if row["cgroupns_mode"] is not None and row["cgroup_inside"] is not None:
            root = row["cgroup_inside"] == "0::/"
            row["holds"] = root if args.mode == "private" else not root
            code = 0
        return code
    finally:
        removed, _, err = docker("rm", "-f", args.name)
        row["removed"] = removed == 0
        gone, listed, _ = docker("ps", "-aq", "--filter", f"name=^{args.name}$")
        row["residual"] = bool(listed.strip()) if gone == 0 else None
        target = pathlib.Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(row, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def rel(path):
    path = pathlib.Path(path).resolve()
    try:
        return path.relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return str(path)


def utc():
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def run_steps(args):
    out = pathlib.Path(args.out)
    (out / "logs").mkdir(parents=True, exist_ok=True)
    rows = steps(args.prefix, rel(args.images), rel(out))
    known = [name for name, _argv, _expected in rows]
    unknown = sorted(set(args.only or ()) - set(known))
    if unknown:
        print(f"unknown step {unknown[0]}", file=sys.stderr)
        return 2
    env = dict(os.environ)
    env.pop("FRJ_PERF_MANIFEST", None)
    failed = 0
    for name, argv, expected in rows:
        if args.only and name not in args.only:
            continue
        if args.pause_file and pathlib.Path(args.pause_file).exists():
            print(f"pause file present before {name}; stopping", file=sys.stderr)
            return 3
        light = name in LIGHT_STEPS
        command = (["flock", args.step_lock] if args.step_lock and not light else []) + argv
        needs = [argv[i + 1] for i, value in enumerate(argv[:-1]) if value == "--prereg"]
        missing = [path for path in needs if not (ROOT / path).is_file()]
        start = utc()
        if missing:
            (out / "logs" / f"{name}.log").write_text(f"not run: {missing[0]} is missing (run the prereg step first)\n")
            code = None
        else:
            with open(out / "logs" / f"{name}.log", "wb") as log:
                code = subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
        end = utc()
        ok = code is not None and (code != 0 if expected == "nonzero" else code == expected)
        row = {"step": name, "argv": argv, "expected": expected, "exit_code": code, "start": start, "end": end,
               "as_expected": ok}
        if args.pause_file and pathlib.Path(args.pause_file).exists():
            row["host_marker_appeared"] = True
            ok = False
        with open(out / "commands.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, sort_keys=True) + "\n")
        print(f"{name:<18} exit {code!s:>4} expected {expected!s:>7} {'ok' if ok else 'UNEXPECTED'}", flush=True)
        failed += 0 if ok else 1
    return 1 if failed else 0


# --- prereg.json ------------------------------------------------------------------------------------------------

def prereg_main(argv):
    parser = argparse.ArgumentParser(prog="selftest.py prereg")
    parser.add_argument("--images", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--pool-threads", type=int, default=None,
                        help="AM4.2 with P5-3 in the tree: the grpc-pt- count C expected in variant B")
    args = parser.parse_args(argv)
    import labkit
    import perfkit
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("selftest_startup", str(ROOT / "java" / "perf" / "startup"))
    spec = importlib.util.spec_from_loader("selftest_startup", loader)
    startup = importlib.util.module_from_spec(spec)
    loader.exec_module(startup)

    out = pathlib.Path(args.out)
    (out / "images").mkdir(parents=True, exist_ok=True)
    import jvmrec
    native_options = jvmrec.options_text(["nmt", "jfr"], settings=str(ROOT / NATIVE_JFC))
    # Item 5a: a valid .jfc at a path git ignores (build/), for the ignored-file control.
    scratch = ROOT / "build" / "p515-selftest"
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "ignored.jfc").write_text((ROOT / NATIVE_JFC).read_text(encoding="utf-8"), encoding="utf-8")
    rows = json.loads(pathlib.Path(args.images).read_text())
    wrong_rows = [dict(row, image_id=WRONG_ID) if (row["service"], row["side"]) == ("stream-gateway", "java")
                  else row for row in rows]
    wrong = out / "images" / "images-wrong.json"
    wrong.write_text(json.dumps(wrong_rows, indent=2) + "\n", encoding="utf-8")
    img, bad = rel(args.images), rel(wrong)
    ids = {row["tag"]: row["image_id"] for row in rows}
    wrong_ids = {row["tag"]: row["image_id"] for row in wrong_rows}
    env = perfkit.stack_environment(dict(os.environ), "java", "go", img)
    config = perfkit.merged_config(ROOT, None, env=env, include_stack=False)
    stack = perfkit.expected_stack(config, cpuset_plan="lab")

    def limits_for(**override_kwargs):
        """(cpusets, limits) of the stack with these overrides, read from the merged compose config. The JVM
        options and item 1a's keys change no limit and are left out (they need the images' environment)."""
        override_kwargs = {key: value for key, value in override_kwargs.items()
                           if key not in ("java_opts_append", "thread_prefixes", "expect", "jvm_settings")}
        made = perfkit.make_override(**override_kwargs)
        path, _sha = perfkit.write_override(tempfile.mkdtemp(prefix="p515-prereg-"), made["document"])
        merged = perfkit.merged_config(ROOT, path, env=env, include_stack=False)
        plan = override_kwargs.get("cpuset_plan") or "lab"
        rows = perfkit.expected_stack(merged, cpuset_plan=plan)
        return ({name: rows[name]["cpuset"] for name in perfkit.STACK_SERVICES},
                {name: {key: rows[name][key] for key in ("cpuset", "nano_cpus", "memory", "pids_limit")}
                 for name in perfkit.STACK_SERVICES})

    pool_threads = args.pool_threads
    if p53_merged() and pool_threads is None:
        print("P5-3 is in this tree: give --pool-threads (C from P5-3's formula at pids_limit "
              f"{PIDS})", file=sys.stderr)
        return 2
    if not p53_merged() and pool_threads not in (None, 0):
        print("without P5-3 the pool prefix is expected 0 on both variants", file=sys.stderr)
        return 2
    pool_threads = pool_threads or 0
    grp3_overrides = dict(GATEWAY_2CPU, java_opts_append={name: GROUP3_VALUE
                                                          for name in ("control-api", "gateway-a", "gateway-b")})
    grp3_cpusets, grp3_limits = limits_for(**grp3_overrides)
    sweep_cell_overrides = sweep_overrides(pool_threads)
    _sweep_cpusets, sweep_limits = limits_for(**sweep_cell_overrides)
    sweep_a, sweep_b = sweep_variants()

    def group_cell(kind, b, key=GROUP, parameters=None):
        return {"kind": kind, "variant_key": key, "variants": {"A": SERIAL, "B": b},
                "overrides": json.loads(json.dumps(GROUP_OVERRIDES)),
                "parameters": parameters or dict(OPEN_RUN, pairs=1, first="A")}

    def map_cell(a):
        return {"kind": "java-only", "variant_key": GROUP, "variants": {"A": a, "B": MAP_B},
                "overrides": {"java_opts_append": {"gateway-a": MAP_B, "gateway-b": MAP_B, "control-api": UNNAMED}},
                "parameters": dict(SHORT_RUN, pairs=1, first="A")}

    def startup_cell(kind, mode, b_images, b_ids, service="gateway-a", overrides=None, **timeouts):
        cell = {"kind": kind, "variant_key": "image_set",
                "variants": {"A": {"images": img, "image_ids": ids}, "B": {"images": b_images, "image_ids": b_ids}},
                "parameters": startup.prereg_parameters(mode, service, 1, "AB", **timeouts)}
        if overrides is not None:
            cell["overrides"] = overrides
        return cell

    body = {
        "fingerprint": labkit.fingerprint(ROOT),
        "image_ids": ids,
        "cpusets": {name: stack[name]["cpuset"] for name in perfkit.STACK_SERVICES},
        "limits": {name: {key: stack[name][key] for key in ("cpuset", "nano_cpus", "memory", "pids_limit")}
                   for name in perfkit.STACK_SERVICES},
        "overrides": {},
        "parameters": {},
        "experiment_parameters": [],
        "cells": {
            "grp-aa": group_cell("java-aa", SERIAL),
            "grp": group_cell("java-only", G1),
            "grp-single": group_cell("java-only", G1, parameters=dict(SHORT_RUN)),
            "grp-unknown": group_cell("java-only", G1, key="java_opts_append[gateway-a,gateway-x]"),
            "grp-repeat": group_cell("java-only", G1, key="java_opts_append[gateway-a,gateway-a]"),
            "grp-map": map_cell(MAP_A),
            "grp-map-outside": map_cell(dict(MAP_A, **{"control-api": "-Dfrj.st.c=1"})),
            "set-sha": {"overrides": {"java_opts_append": {"gateway-a": native_options},
                                      "jvm_settings": {"gateway-a": {"path": NATIVE_JFC, "sha256": "0" * 64}}},
                        "parameters": dict(SHORT_RUN)},
            "su-aa": startup_cell("java-aa", "service", img, ids),
            "su-sigterm": startup_cell("java-aa", "sigterm", img, ids, stop_grace_s=STOP_GRACE_S,
                                       overrides={"expect": {"cgroup_root.gateway-a": "0::/"}}),
            "su-silent": startup_cell("java-aa", "silent-pg", img, ids, exit_timeout_s=EXIT_TIMEOUT_S),
            "su-first": startup_cell("java-aa", "first-command", img, ids, service=None),
            "su-void": startup_cell("java-only", "service", bad, wrong_ids),
            # AM2.3
            "grp3-2cpu": {"kind": "java-aa", "variant_key": GROUP3,
                          "variants": {"A": GROUP3_VALUE, "B": GROUP3_VALUE}, "overrides": grp3_overrides,
                          "cpusets": grp3_cpusets, "limits": grp3_limits,
                          "parameters": dict(SHORT_RUN, pairs=1, first="A")},
            # AM3.2 (P5-2's java21-against-java25 gateway pair is added when P5-2 is in this tree)
            "img-aa": {"kind": "java-aa", "variant_key": "image_set",
                       "variants": {"A": {"images": img, "image_ids": ids}, "B": {"images": img, "image_ids": ids}},
                       "overrides": {}, "parameters": dict(SHORT_RUN, pairs=1, first="A")},
            # AM4.2
            "sweep": {"kind": "java-only", "variant_key": GROUP, "variants": {"A": sweep_a, "B": sweep_b},
                      "overrides": sweep_cell_overrides, "limits": sweep_limits, "parameters": dict(SWEEP_RUN)},
        },
    }
    (out / "prereg.json").write_text(json.dumps(body, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


# --- publishing -------------------------------------------------------------------------------------------------

def publish_main(argv):
    """Publish every attempt whose label starts with PREFIX (build/perf/<label>) with `lab-run publish`: to
    runs/<label> when it records the worktree's current code fingerprint, else to superseded/<label>. Then write
    derived/<label>/<service>.jfr.json.gz for each counted JFR recording: `jfr print --json` of the build JDK for the
    events the run's recording turns on (jvmrec.print_events of the service's appended options in run.json, Scope 5a),
    the event list and the tool's version, which check.py parses without a JDK."""
    parser = argparse.ArgumentParser(prog="selftest.py publish")
    parser.add_argument("--prefix", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    import jvmrec
    import labkit
    out = pathlib.Path(args.out)
    current = labkit.fingerprint(ROOT)
    failed = 0
    for source in sorted((ROOT / "build" / "perf").glob(args.prefix + "*")):
        if not (source / "run.json").is_file():
            continue
        record = json.loads((source / "run.json").read_text())
        counted = record.get("fingerprint") == current
        target = out / ("runs" if counted else "superseded") / source.name
        code = subprocess.run(LAB_RUN + ["publish", "--from", str(source), "--to", str(target)], cwd=ROOT).returncode
        if code != 0:
            failed += 1
            continue
        if not counted:
            continue
        for service, entry in sorted((record.get("jvm_records") or {}).items()):
            jfr = entry.get("jfr") if isinstance(entry, dict) else None
            if not jfr:
                continue
            stored = target / (record.get("jvm_records_dir") or "jvm") / jfr["file"]
            appended = ((record.get("overrides") or {}).get("java_opts_append") or {}).get(service)
            events = jvmrec.print_events(appended)
            with tempfile.TemporaryDirectory() as tmp:
                plain = pathlib.Path(tmp) / "recording.jfr"
                plain.write_bytes(gzip.decompress(stored.read_bytes()))
                document, version = jvmrec.jfr_print(plain, events=events)
            body = json.dumps({"print": document, "events": list(events), "jfr_tool_version": version},
                              sort_keys=True).encode()
            derived = out / "derived" / source.name
            derived.mkdir(parents=True, exist_ok=True)
            (derived / f"{service}.jfr.json.gz").write_bytes(gzip.compress(body, compresslevel=9, mtime=0))
    return 1 if failed else 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "publish":
        return publish_main(argv[1:])
    if argv and argv[0] == "prereg":
        return prereg_main(argv[1:])
    if argv and argv[0] == "probe":
        return probe_main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run")
    run_p.add_argument("--prefix", required=True)
    run_p.add_argument("--images", required=True)
    run_p.add_argument("--out", required=True)
    run_p.add_argument("--only", action="append", default=None)
    run_p.add_argument("--step-lock", default=None, help=argparse.SUPPRESS)
    run_p.add_argument("--pause-file", default=None, help=argparse.SUPPRESS)
    sub.add_parser("list")
    args = parser.parse_args(argv)
    if args.cmd == "list":
        for name, argv_, expected in steps("<prefix>", "<images>", "<out>"):
            print(f"{name:<18} expect {expected}  {' '.join(argv_[1:])}")
        return 0
    if "-st-" not in args.prefix:
        print("the prefix must carry the -st- infix (a self-test label)", file=sys.stderr)
        return 2
    return run_steps(args)


if __name__ == "__main__":
    sys.exit(main())
