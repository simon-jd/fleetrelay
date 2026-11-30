"""Acquire separate source receipts, then project them onto the two listener ports."""
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
import hashlib
import json
from pathlib import Path
import subprocess as sp
import time

HERE = Path(__file__).resolve().parent
ROLES = ("listener", "host")
FIELDS = ("case","port","sample","start","end","hostStart","hostEnd","namespace","host",
          "endpoint","hostSamePort","endpointReceipt","hostReceipt")


def command(meta, role, seq):
    args = [meta["net"], role, str(seq)]
    if role == "listener":
        return ["docker", "exec", "-e", "LD_LIBRARY_PATH=/ss-lib", meta["load_container"],
                "/bin/bash", "/ss-frame.sh", *args, "/fixture-ss"]
    if role == "host":
        return ["/bin/bash", "ss-frame.sh", *args, "ss"]
    raise ValueError("unknown socket source")


def capture(out, meta, role, seq):
    argv = command(meta, role, seq)
    start = time.monotonic_ns()
    result = sp.run(argv, cwd=HERE, start_new_session=True, capture_output=True, timeout=8)
    end = time.monotonic_ns()
    result.check_returncode()
    header = ["FRAME", meta["net"], role, str(seq), meta[role]]
    if result.stdout.partition(b"\n")[0].decode().split("\t") != header:
        raise ValueError("ss command source identity mismatch")
    # Write the command output and its envelope together before any port is selected.
    with gzip.open(out/role/f"{seq:05}.gz", "wb", compresslevel=1) as stream:
        envelope = dict(role=role, seq=seq, run=meta["net"], ns=meta[role], argv=argv, exit=result.returncode,
                        start=start, end=end, sha256=hashlib.sha256(result.stdout).hexdigest())
        stream.write(json.dumps(envelope).encode()+b"\n")
        stream.write(result.stdout)


def cycle(pool, out, meta, seq):
    futures = [pool.submit(capture, out, meta, role, seq) for role in ROLES]
    for future in futures:
        future.result()


def project(out, meta, role, seq, ports):
    with gzip.open(out/role/f"{seq:05}.gz","rb") as f:
        envelope = json.loads(f.readline())
        data = f.read()
    digest = hashlib.sha256(data).hexdigest()
    if (envelope["sha256"] != digest or envelope["role"] != role or envelope["seq"] != seq
            or envelope["run"] != meta["net"] or envelope["ns"] != meta[role] or envelope["exit"] != 0
            or not 0 < envelope["start"] < envelope["end"] or envelope["argv"] != command(meta,role,seq)):
        raise ValueError(f"{role} receipt {seq}: command envelope")
    header, *body = data.splitlines()
    if header.decode().split("\t") != ["FRAME",meta["net"],role,str(seq),meta[role]]:
        raise ValueError(f"{role} receipt {seq}: command output source")
    stamp = "/".join([meta["net"],role,str(seq),meta[role]]).encode()
    footer = body.pop()
    kind,total,origin = footer.split()
    if kind!=b"TOTAL" or origin!=stamp:
        raise ValueError("unfinished ss output")
    total=int(total)
    counts={}; native={}
    for line in body:
        fields=line.split(b"\t")
        key=int(fields[1])
        limit=int(fields[2]) if fields[0]==b"ZERO" else key
        for port in ports:
            if key<=port<=limit:
                if port in counts or fields[-1]!=stamp:
                    raise ValueError("misbound source port record")
                if fields[0]==b"PORT":
                    local,peer,both=map(int,fields[2:5])
                    if not 0<=both<=min(local,peer) or local+peer-both>total:
                        raise ValueError("invalid loopback counts")
                    counts[port]=local+peer-both
                elif fields[0]==b"ZERO":
                    counts[port]=0
                else:
                    raise ValueError("unknown source record")
                native[port]=line.decode()
    if set(counts)!=set(ports):
        raise ValueError("missing explicit port observation")
    return dict(digest=digest,start=envelope["start"],end=envelope["end"],total=total,counts=counts,
                raw=dict(envelope=envelope,header=header.decode(),footer=footer.decode(),ports=native))


def receipts(out):
    paths = [sorted((out/role).glob("*.gz")) for role in ROLES]
    seqs = [[int(p.stem) for p in role] for role in paths]
    if not seqs[0] or seqs[0] != seqs[1] or seqs[0] != list(range(1,len(seqs[0])+1)):
        raise ValueError("unpaired or missing ss receipt")
    return seqs[0]


def record_table(out, meta, cases, scenario=None):
    from binding import endpoint, listener, traces
    from pressure import read_case
    from short_case import POSITIVE
    scenario = POSITIVE if scenario is None else scenario
    paths = scenario.endpoints(out)
    bound = {}
    for path in paths:
        ep = endpoint(path.parent, scenario)
        listener(ep, json.loads((path.parent/"network.json").read_text()), meta, scenario)
        traces(path.parent)
        _, phase, _ = read_case(path.parent)
        scenario.recovery(path.parent, ep, phase)
        bound[path.parent.name] = int(ep["port"])
    if cases != bound:
        raise ValueError("socket table inputs disagree with bound service ports")

    with (out/"sockets.tsv").open("w") as f, (out/"port-receipts.jsonl").open("w") as raw:
        sink=csv.DictWriter(f,fieldnames=FIELDS,delimiter="\t",lineterminator="\n")
        sink.writeheader()
        for seq in receipts(out):
            ports = list(cases.values())
            guest = project(out,meta,"listener",seq,ports)
            host = project(out,meta,"host",seq,ports)
            for reading in (guest,host):
                raw.write(json.dumps(reading["raw"])+"\n")
            for key,port in cases.items():
                # Both lookups retain the identity of the actual source object.
                sink.writerow(dict(case=key,port=port,sample=seq,start=guest["start"],end=guest["end"],
                         hostStart=host["start"],hostEnd=host["end"],namespace=guest["total"],host=host["total"],
                         endpoint=guest["counts"].get(port,0),hostSamePort=host["counts"].get(port,0),
                         endpointReceipt=guest["digest"],hostReceipt=host["digest"]))
