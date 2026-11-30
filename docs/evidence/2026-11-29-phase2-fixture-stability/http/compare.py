"""Check both matched orders against four fixed original measurements."""
import argparse
import json
from pathlib import Path

from pressure import MS, calibrate, local_result, require, summarize
from short_case import POSITIVE


def compare(rows, ref):
    require(len(rows) == 4 and ref["usable"], "unusable calibration or incomplete matched block")
    local = [local_result(ref["reference"], r["local"]) for r in rows]
    summary = dict(local=local, orders=[], rates={}, failures=[], inconclusive=[])
    for i in (0,3):
        if local[i] != "PASS":
            summary["inconclusive"].append(f"original position {i+1} local {local[i]}")
    for metric in ("attempts", "ok"):
        counts = [sum(w[metric] for w in r["workers"]) for r in rows]
        durations = [r["duration"] / 1e9 for r in rows]
        first, last = counts[0]/durations[0], counts[3]/durations[3]
        baseline = (counts[0]+counts[3])/(durations[0]+durations[3])
        candidate = (counts[1]+counts[2])/(durations[1]+durations[2])
        summary["rates"][metric] = dict(original=[first,last], candidate=candidate, ratio=candidate/baseline)
        if max(first,last) > 1.25*min(first,last):
            summary["inconclusive"].append(f"baseline {metric} rate drift")
        if candidate < .8*baseline:
            summary["failures"].append(f"candidate {metric} rate below minimum")
    for b,c in ((0,1),(3,2)):
        old,new = rows[b],rows[c]
        workers = old["workers"]
        limits = dict(median_gap=max(MS,2*max(w["median_gap"] for w in workers)),
                      idle=max(w["idle"] for w in workers)+.05,
                      tail=min(100*MS,20*MS+max(w["tail"] for w in workers)),
                      group_idle=old["group_idle"]+.05, group_gap=min(100*MS,old["group_gap"]+20*MS))
        if max(w["tail"] for w in workers)>100*MS or old["group_gap"]>100*MS:
            summary["inconclusive"].append(f"original position {b+1} gap exceeds ceiling")
        failures = [f"worker {i} {key}" for i,w in enumerate(new["workers"])
                    for key in ("idle","tail","median_gap") if w[key]>limits[key]]
        failures.extend(k for k in ("group_idle","group_gap") if new[k]>limits[k])
        def total(r,k):
            return sum(w[k] for w in r["workers"])
        if not (total(new,"reused_ok")>0 and total(new,"connections")<total(old,"connections")
                and total(new,"dials")/total(new,"ok") < total(old,"dials")/total(old,"ok")):
            failures.append("fresh TCP connections per completed GET")
        if new["warm_endpoint_peak"]-new["pre"][3] >= old["warm_endpoint_peak"]-old["pre"][3]:
            failures.append("endpoint TIME_WAIT increase")
        if local[c] == "FAIL":
            failures.append("local load")
        elif local[c] == "INCONCLUSIVE":
            summary["inconclusive"].append(f"candidate position {c+1} local load")
        summary["orders"].append(dict(baseline=b+1,candidate=c+1,limits=limits,failures=failures))
        summary["failures"].extend(f"position {c+1} {why}" for why in failures)
    # An unqualified original prevents a paired decision, even when a candidate also failed.
    base_bad = any(k.startswith(("original","baseline")) for k in summary["inconclusive"])
    summary["result"] = ("INCONCLUSIVE" if base_bad else "FAIL" if summary["failures"] else
                         "INCONCLUSIVE" if summary["inconclusive"] else "PASS")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", required=True, nargs=4, type=Path)
    parser.add_argument("--pair", required=True, nargs=4, type=Path)
    args = parser.parse_args()
    result = {}
    for side in ("go","java"):
        cases = []
        for folder in [*args.calibration,*args.pair]:
            run = json.loads((folder/"run.json").read_text())
            require(run["exit"] == 0 and run["junit"] == dict(tests=1,errors=0,failures=0,skipped=0)
                    and run["cases"]==["halfOpenPostgresRecovers"], f"incomplete case {folder.name}")
            cases.append(summarize(folder/(side+"-16-8000"), scenario=POSITIVE))
        cal = calibrate([r["local"] for r in cases[:4]])
        result[side] = dict(calibration=cal, decision=compare(cases[4:],cal), laps=cases[4:])
    print(json.dumps(result,indent=2))
    return int(any(r["decision"]["result"]!="PASS" for r in result.values()))


if __name__ == "__main__":
    raise SystemExit(main())
