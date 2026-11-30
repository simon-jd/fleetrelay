"""Bind one service's trace and its in-namespace listening socket before attribution."""
import csv
import gzip
import hashlib
from pathlib import Path
import re

from pressure import require, check_endpoint
from short_case import POSITIVE

EXECUTABLE = {"go": "/fixture-go/control-api", "java": "/usr/lib/jvm/java-25-openjdk-amd64/bin/java"}
JAR = "/work/java/control-api/target/control-api.jar"


def endpoint(folder, scenario=POSITIVE):
    with (folder/"endpoint.tsv").open() as stream:
        row, = csv.DictReader(stream, delimiter="\t")
    check_endpoint(folder, row)
    scenario.check_parameters(row)
    return row


def listener(ep, net, meta, scenario=POSITIVE):
    side = ep["side"]
    pid, port = int(ep["pid"]), int(ep["port"])
    fields = net["listen"].split()
    require((net["net"], net["container"], net["pid"], net["port"]) ==
            (meta["listener"], meta["load_container"], pid, port) and
            int(ep["opened"]) <= net["begin"] < net["end"] and net["start_tick"] > 0 and
            len(fields) == 6 and fields[0] == "LISTEN" and
            fields[3] in (f"127.0.0.1:{port}", f"[::ffff:127.0.0.1]:{port}", f"[::1]:{port}"),
            f"{side}: wrong listener or PID binding")
    executable = EXECUTABLE[side]
    require(re.fullmatch(r'users:\(\("' + re.escape(Path(executable).name) + r'",pid=' + str(pid) +
                         r',fd=\d+\)\)', fields[5]) is not None, f"{side}: wrong listening process")
    require(net["exe"] == executable and net["argv"] and net["argv"][0] == executable,
            f"{side}: wrong executable")
    if side == "java":
        require(net["argv"].count("-jar") == 1 and net["argv"][-2:] == ["-jar", JAR],
                "java: wrong service JAR")
        scenario.check_jvm(net["argv"][:-2])


def traces(folder):
    expected = ["endpoint.tsv", "markers.tsv", "probes.tsv", "workers.tsv"]
    manifest = folder/"trace.sha256"
    require(manifest.is_file(), f"{folder.name}: missing trace manifest")
    rows = manifest.read_text().splitlines()
    require(len(rows) == len(expected), f"{folder.name}: incomplete trace manifest")
    for name, row in zip(expected, rows, strict=True):
        path = folder/name
        if name == "workers.tsv" and not path.exists():
            stream = gzip.open(path.with_suffix(".tsv.gz"), "rb")
        else:
            stream = path.open("rb")
        with stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        require(row == f"{digest}  {name}", f"{folder.name}: {name} belongs to a different trace")
