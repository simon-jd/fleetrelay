"""Verify the phase-2 fixture measurements and consecutive builds offline."""
from collections import Counter
import gzip
import hashlib
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
RUNS = HERE/"runs"
sys.path.insert(0, str(HERE/"http"))
from outcomes import load_results
from short_case import require

BASE = "23b157b4b4832a8b024847a05cfc0b4a76bf477b"
COUNTERS = ("tests", "failures", "errors", "skipped")
CONTROL = "dev.fleetrelay.controlapi.ControlApiProcessIT"
REDIS = "dev.fleetrelay.dispatcher.RedisReconnectIT"
F07 = "autoReconnectWithoutClosingTheOldConnectionExceedsOne"
REDIS_CASES = {F07, "restartsKeepASingleConnection", "frozenCommandsDeferInsideTheTimeoutAndPublishAfterThaw"}
LOG_SUITE = re.compile(r'Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+),.* -- in (\S+)')

def read_json(path):
    return json.loads(path.read_text())

def gzip_text(path):
    with gzip.open(path, "rt") as stream:
        return stream.read()

def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def junit(folder, exit_code):
    suites = ET.parse(folder/"junit.xml").findall("testsuite")
    require(suites, f"{folder.name}: no JUnit reports")
    total = Counter(dict.fromkeys(COUNTERS,0))
    junit_rows = Counter()
    cases = {}
    for suite in suites:
        suite_name = suite.attrib["name"]
        kids = suite.findall("testcase")
        counts = (len(kids), *(sum(case.find(tag) is not None for case in kids)
                               for tag in ("failure","error","skipped")))
        require(counts == tuple(int(suite.attrib[k]) for k in COUNTERS),
                f"{folder.name}: {suite_name} XML counters differ from test cases")
        require(all(suite.find(".//"+tag) is None for tag in ("flakyFailure","rerunFailure","flakyError","rerunError"))
                and int(suite.get("flakes",0)) == 0, "test retry in evidence")
        total.update(dict(zip(COUNTERS, counts)))
        junit_rows[suite_name, counts] += 1
        cases.setdefault(suite_name, []).extend(kids)
    log = gzip_text(folder/"maven.log.gz")
    for account in re.findall(r'\(started by ([^\r\n]+?) in ', log):
        require(account == "$USER", f"{folder.name}: unredacted startup account in Maven log")
    results = re.findall(r'^\[INFO\] BUILD (SUCCESS|FAILURE)\s*$', log, re.M)
    require(results == ["SUCCESS" if exit_code == 0 else "FAILURE"], f"{folder.name}: wrong Maven result")
    if REDIS in cases:
        require(re.search(r"Container testcontainers/ryuk:[^ ]+ started in", log) is not None,
                f"{folder.name}: no active Testcontainers reaper in Maven log")
    logged = Counter((name, tuple(map(int, values))) for *values, name in LOG_SUITE.findall(log))
    require(junit_rows == logged, f"{folder.name}: XML differs from Maven suite counts")
    return dict(total), cases

def failed_test(cases, suite, method, assertion):
    require(set(cases) == {suite} and [c.get("name") for c in cases[suite]] == [method],
            f"wrong negative-control method for {suite}")
    fail, = cases[suite][0].findall("failure")
    require(fail.get("type") == "java.lang.AssertionError" and assertion in fail.attrib["message"],
            f"{method}: failed for a different reason")

def client_ids(reply):
    clients = [dict(field.split("=",1) for field in line.split()) for line in reply.splitlines()]
    require(sum(c["name"] == "p24-probe" for c in clients) == 1, "missing named Redis observer")
    return {int(c["id"]) for c in clients if c["name"] != "p24-probe"}

def restarts(folder, name, expected_laps, duplicate):
    rows = json.loads(gzip_text(folder/(name + ".json.gz")))
    def events(kind):
        return [r for r in rows if r["event"] == kind]
    keys = ("stopped","due","start-invoked","ready","release","published","observation-window","observed")
    groups = [events(k) for k in keys]
    require(all(len(g) == expected_laps for g in groups), f"{name}: missing restart")
    peaks = []
    for lap, (stop,due,start,ready,release,pub,window,obs) in enumerate(zip(*groups),1):
        row = due["data"][1]
        require(start["data"] == stop["data"] and stop["data"][0] == lap and
                start["ns"]-stop["ns"] >= 2_000_000_000, "wrong outage or Redis instance")
        require(any(r["data"][0] == row and due["ns"] <= r["ns"] < start["ns"] for r in events("xadd-error")),
                "no failed XADD for the due row while Redis was stopped")
        require(release["data"][:2] == pub["data"] == [lap,row] and
                any(r["data"][2]["event_id"] == row for r in events("stream-confirm")), "missing publication")
        cutoff = window["data"][-2]
        samples = [client_ids(r["data"][1]) for r in events("list")
                   if ready["data"][2] <= r["data"][0] <= r["ns"] <= cutoff]
        require(samples, "no successful CLIENT LIST after readiness")
        peak = max(map(len,samples))
        require(obs["data"] == [lap,len(samples),peak], "CLIENT LIST count differs from reported maximum")
        if duplicate:
            handles, = events("handle-ids")
            ids = set(handles["data"][1])
            require(len(ids) == 2 and any(ids <= s for s in samples), "historical client lost the two handles")
        else:
            require(peak == 1 and len(samples[-1]) == 1, "fixed client did not settle at one connection")
        peaks.append(peak)
    return peaks

def series(group, count, machine, sources, mutant_hash):
    journal = [json.loads(s) for s in (RUNS/(group+"-series.jsonl")).read_text().splitlines()]
    require(len(journal) == count*2, f"{group}: incomplete run series")
    results = []
    previous_end = 0
    run_ids = set()
    for i in range(1,count+1):
        folder = RUNS/f"{group}-{i:02d}"
        run = read_json(folder/"run.json")
        start,end = journal[2*(i-1):2*i]
        require(end == dict(event="end", **run) and start["event"] == "start"
                and all(run[k] == v for k,v in start.items() if k != "event"), "start/end record mismatch")
        require(run["ordinal"] == i and run["group"] == group and run["run_id"] not in run_ids
                and previous_end < run["start_ns"] < run["end_ns"], "wrong run order")
        run_ids.add(run["run_id"])
        previous_end = run["end_ns"]
        expected_sources = sources.copy()
        if group == "mutation":
            path, = [p for p in sources if p.endswith("/RedisReconnectIT.java")]
            expected_sources[path] = mutant_hash
        require(run["base"] == BASE and run["files"] == expected_sources and run["host"] == machine
                and run["strict"] == 1 and run["ryuk"] == "normal" and run["ports"] == "dynamic",
                "different source, host or strict settings")
        selector = "RedisReconnectIT" + ("#"+F07 if group == "mutation" else "")
        args = (["clean","verify"] if group == "full" else
                ["-pl","dispatcher","-am","verify","-Dtest=NoFixtureUnitTests","-Dsurefire.failIfNoSpecifiedTests=false",
                 "-Dit.test="+selector,"-Dfailsafe.failIfNoSpecifiedTests=false"])
        require(run["argv"] == ["java/scripts/mvn","-B",*args], "different Maven invocation")
        negative = group == "mutation"
        require(run["exit"] == int(negative), f"{folder.name}: unexpected exit")
        totals,cases = junit(folder,run["exit"])
        require(totals == run["totals"] and totals["errors"] == totals["skipped"] == 0
                and totals["failures"] == int(negative), "different XML outcome")
        if negative:
            failed_test(cases, REDIS, F07, "historical restart dispatcher connection maximum")
            peaks = restarts(folder,"historical",1,False)
        else:
            require({c.get("name") for c in cases[REDIS]} == REDIS_CASES, "incomplete Redis suite")
            if group == "full":
                require(totals["tests"] >= 945 and {c.get("name") for c in cases[CONTROL]} >= {
                    "halfOpenPostgresRecovers","halfOpenHoleLongerThanTheBound","halfOpenReadyzDuringTheHole"},
                    "missing full reactor or half-open cases")
            else:
                require(totals["tests"] == 3, "wrong Redis test count")
            peaks = restarts(folder,"historical",1,True)
            restarts(folder,"fixed",3,False)
            require(json.loads(gzip_text(folder/"frozen.json.gz")), "missing frozen-outbox observations")
        results.append(dict(**totals, historical_test_peak=peaks[0]))
    return results

def recompute():
    identity = read_json(HERE/"source.json")
    require(identity["base"] == BASE and len(identity["fixtures"]) == 6, "incomplete fixture identity")
    require(identity["machine"] in (HERE/"environment.txt").read_text() and
            identity["original_patch"] == file_hash(HERE/"http/original-instrumentation.patch") and
            identity["mutation_patch"] == file_hash(HERE/"f07-fixed-client.patch"), "different machine or mutation")
    result = {}
    profiles = []
    for mode in ("before","after","zero"):
        folder = RUNS/mode
        rc = int((folder/"exit").read_text())
        require(rc == int(mode == "zero"), "wrong HTTP control exit")
        totals,cases = junit(folder,rc)
        require(totals == dict(tests=1,failures=rc,errors=0,skipped=0) and
                [c.get("name") for c in cases[CONTROL]] == ["halfOpenPostgresRecovers"], "wrong HTTP test")
        if rc:
            failed_test(cases,CONTROL,"halfOpenPostgresRecovers","[java recovered after heal (ms)]")
        measurement = read_json(folder/"identity.json")
        profiles.append([measurement[k] for k in ("host","host_kernel","kernel_settings","image","go_sha256")])
        hashes = measurement["source_sha256"]
        for path, expected in identity["http_before" if mode == "before" else "fixtures"].items():
            if path.startswith("java/control-api/"):
                require(hashes[path] == expected, "wrong measured HTTP fixture")
        result[mode] = load_results(folder,mode)
    require(profiles[0] == profiles[1] == profiles[2], "different HTTP measurement environments")
    for side in ("go","java"):
        before,after = result["before"][side],result["after"][side]
        require(after["connections"] < before["connections"] and after["peak_time_wait"] < before["peak_time_wait"],
                f"{side}: no measured reduction")
    for group,count in (("redis",10),("full",2),("mutation",1)):
        result[group] = series(group,count,identity["machine"],identity["fixtures"],identity["mutant"])
    return result

def main():
    manifest = read_json(HERE/"artifacts.json")
    expected = {p.relative_to(HERE).as_posix() for p in RUNS.rglob("*") if p.is_file()}
    expected.update(("environment.txt","source.json","f07-fixed-client.patch","http/original-instrumentation.patch"))
    require(set(manifest) == expected, "raw archive inventory differs from manifest")
    for file, digest in manifest.items():
        require(file_hash(HERE/file) == digest, f"archive checksum mismatch: {file}")
    require(recompute() == read_json(HERE/"summary.json"), "summary differs from raw evidence")
    print("PASS: HTTP before/after and zero-bound control, ten Redis runs, two full builds and F07 mutation")

if __name__ == "__main__":
    main()
