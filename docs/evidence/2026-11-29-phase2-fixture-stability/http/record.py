"""Measure an owned loopback listener in a separate network namespace; keep the host count separate."""
from contextlib import ExitStack
import argparse
import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess as sp
import time
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
from binding import endpoint, listener
from short_case import POSITIVE, SCENARIOS
from ownership import Lap, docker
from receipts import ThreadPoolExecutor, ROLES, cycle, record_table
JDK = Path("/usr/lib/jvm/java-25-openjdk-amd64")
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("workspace", type=Path, help="private prepared fixture trees and build tools")
parser.add_argument("variant", choices=("original","candidate"))
parser.add_argument("label", help="new output directory in the workspace")
parser.add_argument("--scenario", choices=SCENARIOS, default=POSITIVE.name)
parser.add_argument("--maven", type=Path, required=True, help="unpacked Maven 3.9.16 distribution")
args = parser.parse_args()
P = args.workspace.resolve()
MAVEN = args.maven.resolve()
mode, label = args.variant, args.label
scenario = SCENARIOS[args.scenario]
if not label.isalnum():
    parser.error("label must contain only letters and digits")
out = P / label
out.mkdir()
(out/"scenario.json").write_text(json.dumps(vars(scenario), indent=2)+"\n")
tree = P / ("source" if mode=="candidate" else "original")
xml = Path("java/control-api/target/failsafe-reports/TEST-dev.fleetrelay.controlapi.ControlApiProcessIT.xml")
suite = ET.parse(P/"host-launcher.xml").getroot()
cp = next(p.attrib["value"] for p in suite.findall("properties/property") if p.get("name")=="java.class.path")


def run(stack, lap):
    name = lap.name
    tag = lap.label + "=" + lap.key
    lap.check()
    net = docker("network", "create", "--label", tag, name)
    lap.remember("network", net)
    lap.check()
    log = stack.enter_context((out/"fixtures.log").open("w"))
    child = sp.Popen([str(JDK/"bin/java"),"--class-path",cp,str(HERE/"Fixtures.java"),name,
                      str(out/"ids"),str(out/"session"),lap.key],
                     stdin=sp.PIPE, start_new_session=True, stdout=log, stderr=sp.STDOUT)
    lap.fixture = child
    deadline = time.monotonic()+60
    while not (out/"ids").exists():
        lap.check()
        if child.poll() is not None or time.monotonic()>deadline:
            raise RuntimeError("fixture startup failed: see fixtures.log")
        time.sleep(.1)
    mounts=[]
    def mount(source,destination,readonly=True):
        mounts.extend(["--mount",f"type=bind,src={source},dst={destination}"+(",readonly" if readonly else "")])
    mount(JDK,JDK)
    mount(MAVEN,"/maven")
    mount(P/"wrapper","/cache/wrapper")
    mount(P/"repo","/cache/repository",False)
    mount(tree,"/work",False)
    mount(P/"original"/"build"/"go-bin","/fixture-go")
    mount(out,"/out",False)
    mount(P/"ss","/fixture-ss")
    mount(HERE/"ss-frame.sh","/ss-frame.sh")
    mount(HERE/"listener.sh","/listener.sh")
    mount(P/"native","/ss-lib")
    mount("/usr/lib/locale","/usr/lib/locale")
    for suffix in ("jvm-amd64.cfg","security/java.security","security/default.policy","security/policy",
                   "net.properties","logging.properties","jaxp.properties"):
        config = Path("/etc/java-25-openjdk")/suffix
        if config.exists():
            mount(config,config)
    env = ["-e","JAVA_HOME="+str(JDK),"-e","MAVEN_USER_HOME=/cache","-e","LC_ALL=en_US.UTF-8",
           "-e","FLEETRELAY_REQUIRE_INTEGRATION=1","-e","FLEETRELAY_LOAD_TRACE=/out",
           "-e","FLEETRELAY_GO_BIN_DIR=/fixture-go",
           "-e",f"FLEETRELAY_P2_3_STORE_BOUND_MS={scenario.bound_ms}",
           "-e",f"FLEETRELAY_TEST_DATABASE_URL=postgres://test:test@{name}-pg:5432/test?sslmode=disable",
           "-e",f"FLEETRELAY_TEST_REDIS_ADDR={name}-redis:6379"]
    lap.check()
    cid=docker("run","--label",tag,"--pull=never","-d","--name",name+"-load","--network",name,"--cap-drop","ALL",
               "--security-opt","no-new-privileges","--user",f"{os.getuid()}:{os.getgid()}","--read-only",
               "--tmpfs","/tmp:exec,mode=1777","-w","/work",*mounts,*env,"ubuntu:26.04","sleep","infinity")
    lap.remember("load",cid)
    lap.check()
    ns=docker("exec",cid,"readlink","/proc/self/ns/net")
    host=os.readlink("/proc/self/ns/net")
    if ns==host:
        raise ValueError("listener shares host namespace")
    identity=dict(host=host,listener=ns,load_container=cid,fixture_ids=(out/"ids").read_text().splitlines(),
                  net=name,case=mode, host_kernel=os.uname().release, load_before=os.getloadavg())
    owners = identity["fixture_ids"]
    session = docker("inspect","--format",'{{index .Config.Labels "org.testcontainers.sessionId"}}',owners[0])
    if not session or session != docker("inspect","--format",'{{index .Config.Labels "org.testcontainers.sessionId"}}',owners[1]):
        raise ValueError("fixtures belong to different Testcontainers sessions")
    identity["ryuk"] = docker("inspect","--format","{{.Id}} {{.State.Running}}","testcontainers-ryuk-"+session)
    for role, ident in zip(("pg","redis","ryuk"), [*owners,identity["ryuk"].split()[0]], strict=True):
        if lap.discover(role) != ident:
            raise ValueError("fixture ownership mismatch")
    if not identity["ryuk"].endswith(" true"):
        raise ValueError("Ryuk absent from fixture session")
    members = docker("network","inspect","--format","{{range $id, $_ := .Containers}}{{$id}} {{end}}",name).split()
    if set(members) != {*owners,cid}:
        raise ValueError("unexpected network member")
    for role, key in zip(owners,["postgres","redis"]):
        identity[key] = json.loads(docker("inspect","--format", "{{json .NetworkSettings.Ports}}",role))
        bindings = [b for values in identity[key].values() for b in (values or [])]
        if len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
            raise ValueError("fixture endpoint has non-private host binding")
    params = ["proc/sys/net/ipv4/ip_local_port_range", "proc/sys/net/ipv4/tcp_tw_reuse",
              "sys/fs/cgroup/cpu.max", "sys/fs/cgroup/cpuset.cpus.effective", "sys/fs/cgroup/memory.max"]
    def host_value(setting):
        root = Path("/sys/fs/cgroup")
        path = Path("/"+setting)
        if not path.is_relative_to(root):
            return path.read_text().strip()
        member = next(line.split("::",1)[1] for line in Path("/proc/self/cgroup").read_text().splitlines() if line.startswith("0::"))
        node = root/member.lstrip("/")
        for directory in (node,*node.parents):
            file = directory/path.name
            if file.is_file():
                return file.read_text().strip()
            if directory == root:
                break
        return "unlimited" if path.name.endswith(".max") else ",".join(map(str,sorted(os.sched_getaffinity(0))))
    identity["kernel_settings"] = {x: {"namespace":docker("exec",cid,"cat","/"+x), "host":host_value(x)} for x in params}
    identity["image"] = docker("inspect","--format","{{.Image}}",cid)
    identity["go_sha256"] = docker("exec",cid,"sha256sum","/fixture-go/control-api").split()[0]
    identity["ryuk_disabled"] = os.environ.get("TESTCONTAINERS_RYUK_DISABLED","")
    (out/"identity.json").write_text(json.dumps(identity,indent=2)+"\n")
    mvn=["java/scripts/mvn","-o","-B","-ntp","-s","/work/cache-settings.xml","-Dmaven.repo.local=/cache/repository",
         "-pl","control-api","-am","verify","-Dtest=NoLoadMeasurementUnitTests","-Dsurefire.failIfNoSpecifiedTests=false",
         "-Dit.test=ControlApiProcessIT#halfOpenPostgresRecovers","-Dfailsafe.failIfNoSpecifiedTests=false"]
    (out/"command.json").write_text(json.dumps(mvn,indent=2)+"\n")
    known = {}
    for role in ROLES:
        (out/role).mkdir()
    (tree/xml).unlink(missing_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool, (out/"maven.log").open("w") as log:
        seq = 1
        cycle(pool,out,identity,seq)
        lap.check()
        build = sp.Popen(["docker","exec",cid,*mvn],stdout=log,start_new_session=True,stderr=sp.STDOUT)
        lap.build = build
        while True:
            lap.check()
            tick = time.monotonic()
            seq += 1
            cycle(pool,out,identity,seq)
            for path in out.glob("*/endpoint.tsv"):
                key = path.parent.name
                ep = endpoint(path.parent, scenario)
                pid, port = int(ep["pid"]), int(ep["port"])
                if key in known:
                    if known[key] != ep:
                        raise ValueError(f"{key}: endpoint changed during sampling")
                    continue
                begin = time.monotonic_ns()
                lines = docker("exec","-e","LD_LIBRARY_PATH=/ss-lib",cid,"/bin/bash","/listener.sh",
                               str(pid),str(port)).splitlines()
                end = time.monotonic_ns()
                if len(lines) < 6 or lines[1] != lines[-1]:
                    raise ValueError(f"{key}: listener changed during discovery")
                net = dict(container=cid, pid=pid, port=port, net=lines[0], start_tick=int(lines[1]),
                           exe=lines[2], argv=lines[3:-2], listen=lines[-2], begin=begin, end=end)
                listener(ep, net, identity, scenario)
                (path.parent/"network.json").write_text(json.dumps(net)+"\n")
                known[key] = ep
            if build.poll() is not None:
                break
            time.sleep(max(0,tick+.25-time.monotonic()))
    lap.check()
    identity["cycles"] = seq
    (out/"exit").write_text(str(build.returncode)+"\n")
    if (tree/xml).is_file():
        shutil.copy(tree/xml,out/"suite.xml")
    identity["source_sha256"] = {str(f.relative_to(tree)):hashlib.sha256(f.read_bytes()).hexdigest()
        for f in (tree/"java/control-api/src/test/java/dev/fleetrelay/controlapi").glob("*.java")}
    identity["load_after"] = os.getloadavg()
    (out/"identity.json").write_text(json.dumps(identity,indent=2)+"\n")
    if set(known) != {p.parent.name for p in scenario.endpoints(out)}:
        raise ValueError("missing bound service")
    return identity,{key:int(ep["port"]) for key,ep in known.items()}

with ExitStack() as stack:
    with Lap(out) as lap:
        identity, cases = run(stack,lap)
# Only materialize the derived table after closing the fixtures and sealing both independent streams.
record_table(out,identity,cases,scenario)
suite_result = ET.parse(out/"suite.xml").getroot()
expected_failure = int(scenario.name == "zero-bound")
if (int((out/"exit").read_text()) != expected_failure
        or [int(suite_result.attrib[k]) for k in ("tests","failures","errors","skipped")] != [1,expected_failure,0,0]):
    raise ValueError("unexpected focused Maven result")
(out/"run.json").write_text(json.dumps({
    "exit": int((out/"exit").read_text()),
    "cases": [case.attrib["name"] for case in suite_result.findall("testcase")],
    "junit": {k: int(suite_result.attrib[k]) for k in ("tests","failures","errors","skipped")},
}, indent=2)+"\n")
print(mode,label,identity["listener"],identity["host"],flush=True)
