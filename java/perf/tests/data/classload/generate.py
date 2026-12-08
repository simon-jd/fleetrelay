#!/usr/bin/env python3
"""Regenerate the class-load fixture logs of java/perf/tests/test_p515_classload.py (not run by the tests).

Usage (from the repository root, Docker available):
  python3 java/perf/tests/data/classload/generate.py --jdk JDK_HOME --work DIR [--label PREFIX]
      [--image25 eclipse-temurin:25-jre] [--image21 eclipse-temurin:21-jre]

JDK_HOME is a JDK 21 or later with bin/javac and bin/jar. The two sources under src/ are compiled with
`javac --release 21` and packed with `jar --date` at a fixed time into DIR/app/app.jar (manifest class path
lib/fixture-lib.jar) and DIR/app/lib/fixture-lib.jar, the layout of the service images (/app/app.jar, /app/lib/).
Each scenario then runs in its own container frj-<PREFIX>-<scenario> (no network, 1 CPU, 256 MiB without swap,
pids 512, every capability dropped, no-new-privileges, read-only root, the caller's uid, /app read-only):

  j25-plain   Java 25, the JDK's default CDS archive only, tags class+load,cds,aot
  j25-cds     Java 25, a dynamic archive trained with -XX:ArchiveClassesAtExit and run with -XX:SharedArchiveFile
  j25-aot     Java 25, an AOT cache trained with -XX:AOTCacheOutput and run with -XX:AOTCache
  j21-plain   Java 21, tags class+load,cds (Java 21 has no aot tag)
  j21-cds     Java 21, a dynamic archive as j25-cds
  j21-aot-tag Java 21 asked for the aot tag: the JVM refuses to start (its output is kept, not a log)

(the same commands as the image build's training stage: -XX:ActiveProcessorCount=1 -XX:MaxRAM=256m in training and
run). Each run's log is written with java/perf/classload.py's options (decorations uptime,level,tags) and stored
gzip-compressed (mtime 0). Two logs are derived from j25-cds: malformed (one class,load line cut short) and
unexpected-source (an application class from a jar outside /app). app-classes.txt is the class index of the two jars
(the images tool's rule). fixture.json records the SHA-256 of every source and output, the images and their ids, each
JVM's version line, each command, exit code and tag set, and the javac version; the tests compare the digests.
Every container is removed on every exit path and the run fails if one is left.
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
PERF = HERE.parents[2]
sys.path.insert(0, str(PERF))
import classload  # noqa: E402

SOURCES = ("src/app/dev/fleetrelay/fixture/ClassLoadFixture.java", "src/app/dev/fleetrelay/fixture/Helper.java",
           "src/lib/org/example/fixturelib/FixtureLib.java")
MAIN_CLASS = "dev.fleetrelay.fixture.ClassLoadFixture"
RELEASE = 21
JAR_DATE = "2026-12-07T00:00:00Z"
JVM = ["-XX:ActiveProcessorCount=1", "-XX:MaxRAM=256m"]
LOG = "/out/classload.log"
SCENARIOS = (
    # name, image key, feature for the tag set, training option, run option
    ("j25-plain", "25", 25, None, None),
    ("j25-cds", "25", 25, "-XX:ArchiveClassesAtExit=/app/cache/app.jsa", "-XX:SharedArchiveFile=/app/cache/app.jsa"),
    ("j25-aot", "25", 25, "-XX:AOTCacheOutput=/app/cache/app.aot", "-XX:AOTCache=/app/cache/app.aot"),
    ("j21-plain", "21", 21, None, None),
    ("j21-cds", "21", 21, "-XX:ArchiveClassesAtExit=/app/cache/app.jsa", "-XX:SharedArchiveFile=/app/cache/app.jsa"),
)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def gz(text):
    buffer = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buffer, mtime=0) as handle:
        handle.write(text.encode())
    return buffer.getvalue()


def run(argv, check=True, **kwargs):
    done = subprocess.run(argv, capture_output=True, text=True, **kwargs)
    if check and done.returncode != 0:
        raise SystemExit(f"{' '.join(argv)} exited {done.returncode}: {done.stderr.strip()[:2000]}")
    return done


def build_jars(jdk, work):
    javac, jar = pathlib.Path(jdk) / "bin" / "javac", pathlib.Path(jdk) / "bin" / "jar"
    app = work / "app"
    shutil.rmtree(work / "classes", ignore_errors=True)
    shutil.rmtree(app, ignore_errors=True)
    (app / "lib").mkdir(parents=True)
    lib_classes, app_classes = work / "classes" / "lib", work / "classes" / "app"
    run([str(javac), "--release", str(RELEASE), "-encoding", "UTF-8", "-d", str(lib_classes),
         str(HERE / SOURCES[2])])
    run([str(jar), "--create", "--file", str(app / "lib" / "fixture-lib.jar"), "--date", JAR_DATE,
         "-C", str(lib_classes), "."])
    run([str(javac), "--release", str(RELEASE), "-encoding", "UTF-8", "-cp", str(lib_classes), "-d", str(app_classes)]
        + [str(HERE / s) for s in SOURCES[:2]])
    manifest = work / "classes" / "MANIFEST.MF"
    manifest.write_text(f"Main-Class: {MAIN_CLASS}\nClass-Path: lib/fixture-lib.jar\n")
    run([str(jar), "--create", "--file", str(app / "app.jar"), "--date", JAR_DATE, "--manifest", str(manifest),
         "-C", str(app_classes), "."])
    version = run([str(javac), "-version"])
    return (version.stdout or version.stderr).strip()


def class_index(app):
    """Sorted class names of app.jar and lib/*.jar (the images tool's class_index rule)."""
    names = set()
    for path in [app / "app.jar"] + sorted((app / "lib").glob("*.jar")):
        with zipfile.ZipFile(path) as jar:
            for entry in jar.namelist():
                base = entry.rsplit("/", 1)[-1]
                if entry.endswith(".class") and base not in ("module-info.class", "package-info.class"):
                    entry = re.sub(r"^META-INF/versions/\d+/", "", entry)
                    names.add(entry[: -len(".class")].replace("/", "."))
    return sorted(names)


class Docker:
    def __init__(self, prefix):
        self.prefix = prefix
        self.made = []

    def run(self, name, image, mounts, argv):
        container = f"frj-{self.prefix}-{name}"
        self.made.append(container)
        cmd = ["docker", "run", "--name", container, "--network", "none", "--cpus", "1", "--memory", "256m",
               "--memory-swap", "256m", "--pids-limit", "512", "--cap-drop", "ALL",
               "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp:rw,noexec,size=64m",
               "--user", f"{os.getuid()}:{os.getgid()}", "-e", "HOME=/tmp"]
        for host, inside, mode in mounts:
            cmd += ["-v", f"{host}:{inside}:{mode}"]
        done = run(cmd + [image] + argv, check=False, timeout=300)
        run(["docker", "rm", "-f", container], check=False)
        return done

    def cleanup(self):
        for container in self.made:
            run(["docker", "rm", "-f", container], check=False)
        left = run(["docker", "ps", "-a", "--filter", f"name=frj-{self.prefix}-", "--format", "{{.Names}}"],
                   check=False).stdout.split()
        return left


def scenario(docker, work, name, image, feature, train, use):
    out = work / "out" / name
    cache = work / "cache" / name
    shutil.rmtree(out, ignore_errors=True)
    shutil.rmtree(cache, ignore_errors=True)
    out.mkdir(parents=True)
    cache.mkdir(parents=True)
    app = work / "app"
    mounts = [(app / "app.jar", "/app/app.jar", "ro"), (app / "lib", "/app/lib", "ro"), (out, "/out", "rw")]
    row = {"image_key": None, "feature": feature}
    if train:
        argv = ["java"] + JVM + [train, "-jar", "/app/app.jar"]
        done = docker.run(f"{name}-train", image, mounts + [(cache, "/app/cache", "rw")], argv)
        row["train"] = {"argv": argv, "exit_code": done.returncode}
        if done.returncode != 0:
            raise SystemExit(f"{name}: training exited {done.returncode}: {done.stderr.strip()[:2000]}")
    options = classload.options(feature, log=LOG)
    argv = ["java"] + JVM + ([use] if use else []) + options + ["-jar", "/app/app.jar"]
    done = docker.run(name, image, mounts + [(cache, "/app/cache", "ro")], argv)
    row.update(argv=argv, exit_code=done.returncode, tags=classload.tag_set(feature), stdout=done.stdout)
    if done.returncode != 0:
        raise SystemExit(f"{name}: exited {done.returncode}: {done.stderr.strip()[:2000]}")
    files = sorted(out.glob("classload.log*"))
    if [f.name for f in files] != ["classload.log"]:
        raise SystemExit(f"{name}: expected one log file, got {[f.name for f in files]}")
    return row, files[0].read_text()


def derive_malformed(text):
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if "[class,load" in line and " source: " in line and "dev.fleetrelay.fixture.Helper" in line:
            lines[i] = line.split(" source: ", 1)[0] + "\n"
            return "".join(lines)
    raise SystemExit("malformed: no Helper class,load line")


def derive_unexpected(text):
    lines = text.splitlines(keepends=True)
    for i, line in enumerate(lines):
        if "[class,load" in line and " org.example.fixturelib.FixtureLib source: " in line:
            lines[i] = line.split(" source: ", 1)[0] + " source: file:/opt/other/fixture-lib.jar\n"
            return "".join(lines)
    raise SystemExit("unexpected-source: no FixtureLib class,load line")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--jdk", required=True)
    parser.add_argument("--work", required=True)
    parser.add_argument("--label", default="pv515cl")
    parser.add_argument("--image25", default="eclipse-temurin:25-jre")
    parser.add_argument("--image21", default="eclipse-temurin:21-jre")
    args = parser.parse_args(argv)
    work = pathlib.Path(args.work).resolve()
    work.mkdir(parents=True, exist_ok=True)
    javac = build_jars(args.jdk, work)
    images = {"25": args.image25, "21": args.image21}
    docker = Docker(args.label)
    manifest = {"sources": {s: sha256((HERE / s).read_bytes()) for s in SOURCES}, "javac": javac,
                "release": RELEASE, "jar_date": JAR_DATE,
                "jars": {p: sha256((work / "app" / p).read_bytes()) for p in ("app.jar", "lib/fixture-lib.jar")},
                "images": {}, "scenarios": {}, "files": {}}
    outputs = {}
    try:
        for key, image in images.items():
            image_id = run(["docker", "image", "inspect", "--format", "{{.Id}}", image]).stdout.strip()
            version = docker.run(f"version{key}", image, [], ["java", "-version"])
            manifest["images"][key] = {"ref": image, "id": image_id,
                                       "java_version": version.stderr.strip().splitlines()[0]}
        for name, key, feature, train, use in SCENARIOS:
            row, text = scenario(docker, work, name, images[key], feature, train, use)
            row["image_key"] = key
            manifest["scenarios"][name] = row
            outputs[f"{name}.log.gz"] = gz(text)
            if name == "j25-cds":
                outputs["malformed.log.gz"] = gz(derive_malformed(text))
                outputs["unexpected-source.log.gz"] = gz(derive_unexpected(text))
        argv = ["java"] + JVM + classload.options(25, log=LOG) + ["-version"]
        done = docker.run("j21-aot-tag", images["21"], [], argv)
        manifest["scenarios"]["j21-aot-tag"] = {"image_key": "21", "argv": argv, "exit_code": done.returncode,
                                                "tags": classload.tag_set(25)}
        if done.returncode == 0:
            raise SystemExit("j21-aot-tag: Java 21 accepted the aot tag")
        outputs["j21-aot-tag.txt"] = (done.stdout + done.stderr).encode()
    finally:
        left = docker.cleanup()
        if left:
            raise SystemExit(f"containers left: {left}")
    outputs["app-classes.txt"] = "".join(n + "\n" for n in class_index(work / "app")).encode()
    for name, data in sorted(outputs.items()):
        (HERE / name).write_bytes(data)
        manifest["files"][name] = sha256(data)
    (HERE / "fixture.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: manifest[k] for k in ("images", "files")}, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
