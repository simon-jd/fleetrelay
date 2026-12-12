#!/usr/bin/env python3
"""Checks of P6-9 (docs/java-port/phase6/P6-9.md), recomputed from the files of this directory.

1. Each cell of the proof has exactly one counted attempt, and it passed: the Java lab, the matrix cell with the Go
   device simulator, and the two mixed-gateway failovers with the Java control-api and dispatcher.
2. The Java images of the counted lab run carry the switches that P6-2 kept, and not the two it did not keep.
3. Wake on commit pays off at the shipped memory limits too: four open-loop runs at 50 commands per second to 1,000
   sessions in the order on, off, off, on (the two properties appended as -D...=true or =false). In both pairs, created
   to routed and the whole path (due time to stored final status) have a lower p50 with the switch on. The first
   open-loop run (image defaults, nothing appended) ran while the host was busy; it is printed, and no rule uses it.
   Its rerun on a calm host (p6-9-st-lg-default), again with nothing appended, has a created-to-routed p50 below 50 ms
   (P6-2: 117.5 ms without the switch, 6.1 ms with it).
4. The terminal-status cache is live: in the read run, the steady window has no primary-key scan of commands and a hit
   rate of 1.
Exit 1 when a check fails. Prints the figures.
"""
import csv, gzip, json, pathlib, re, sys

E = pathlib.Path(__file__).resolve().parent
PAIRS = (("p6-9-st-lg-ab-on1", "p6-9-st-lg-ab-off1"), ("p6-9-st-lg-ab-on2", "p6-9-st-lg-ab-off2"))
CELLS = ["p6-9-st-lab", "p6-9-st-matrix-java-simg", "p6-9-st-fo-gj-rj", "p6-9-st-fo-jg-rj", "p6-9-st-lg-open",
         "p6-9-st-lg-reads", "p6-9-st-lg-default"] + [stem for pair in PAIRS for stem in pair]
ON = ["-Dfleetrelay.store.notify-on-create=true", "-Dfleetrelay.dispatcher.listen-notify=true",
      "-Dfleetrelay.control-api.terminal-cache=true"]
OFF = ["fleetrelay.gateway.callback-keepalive", "fleetrelay.gateway.reclaim-off-read-path"]


def counted(stem):
    return sorted(p for p in E.glob("**/runs/*") if re.fullmatch(re.escape(stem) + r"-\d+", p.name)
                  and "superseded" not in p.relative_to(E).parts)


def main():
    problems = []
    found = {}
    for stem in CELLS:
        runs = counted(stem)
        if len(runs) != 1:
            problems.append(f"{stem}: {len(runs)} counted attempts, expected 1")
            continue
        run = json.loads((runs[0] / "run.json").read_text())
        found[stem] = runs[0]
        print(f"{runs[0].name}: {run.get('verdict')}")
        if run.get("verdict") != "passed" or run.get("exit_code") != 0:
            problems.append(f"{runs[0].name}: verdict {run.get('verdict')}, exit {run.get('exit_code')}")
    for service in ("control-api", "dispatcher", "stream-gateway", "device-sim"):
        path = E / "images" / f"{service}.inspect.json"
        if not path.exists():
            problems.append(f"missing {path.name}")
            continue
        env = json.loads(path.read_text())[0]["Config"]["Env"]
        jto = next((x[len("JAVA_TOOL_OPTIONS="):] for x in env if x.startswith("JAVA_TOOL_OPTIONS=")), "")
        tokens = jto.split()
        missing = [t for t in ON if t not in tokens]
        extra = [t for t in tokens if any(o in t for o in OFF)]
        print(f"{service}: switches on {len(ON) - len(missing)} of {len(ON)}, others {len(extra)}")
        if missing or extra:
            problems.append(f"{service}: missing {missing}, unexpected {extra}")
    def hops(run):
        seg = json.loads((run / "hop-segments.json").read_text())["steady"]["segments_us"]
        rows = [r for r in csv.DictReader(gzip.open(run / "hops.csv.gz", "rt"))
                if r["window"] == "steady" and r["ack_status_us"] and r["intended_us"]]
        whole = sorted(int(r["ack_status_us"]) - int(r["intended_us"]) for r in rows)
        pick = lambda q: whole[int(q * (len(whole) - 1))] / 1000
        return {"c2r_p50": seg["created_us_to_routed_us"]["p50"] / 1000, "c2r_p99": seg["created_us_to_routed_us"]["p99"] / 1000,
                "whole_p50": pick(0.5), "whole_p99": pick(0.99), "n": len(whole)}
    figures = {stem: hops(found[stem]) for stem in found if stem.startswith(("p6-9-st-lg-open", "p6-9-st-lg-default", "p6-9-st-lg-ab-"))}
    print("| run | commands | created to routed p50 / p99 ms | whole path p50 / p99 ms |")
    for stem, f in figures.items():
        print(f"| {found[stem].name} | {f['n']} | {f['c2r_p50']:.1f} / {f['c2r_p99']:.1f} | {f['whole_p50']:.1f} / {f['whole_p99']:.1f} |")
    if "p6-9-st-lg-default" in figures and not figures["p6-9-st-lg-default"]["c2r_p50"] < 50:
        problems.append(f"p6-9-st-lg-default: created to routed p50 {figures['p6-9-st-lg-default']['c2r_p50']:.1f} ms, "
                        "not below 50 ms")
    for on, off in PAIRS:
        if on in figures and off in figures:
            for key in ("c2r_p50", "whole_p50"):
                if not figures[on][key] < figures[off][key]:
                    problems.append(f"{on} against {off}: {key} {figures[on][key]:.1f} ms is not lower than {figures[off][key]:.1f} ms")
    if "p6-9-st-lg-reads" in found:
        steady = json.loads((found["p6-9-st-lg-reads"] / "loadgen" / "reads.json").read_text())["steady"]
        print(f"reads: steady scans {steady['commands_primary_key_scans']}, hit rate {steady['hit_rate']}, "
              f"p50 {steady['latency_us']['p50'] / 1000:.2f} ms p99 {steady['latency_us']['p99'] / 1000:.2f} ms")
        if steady["commands_primary_key_scans"] != 0 or steady["hit_rate"] != 1.0:
            problems.append("the cache did not serve every steady read")
    for p in problems:
        print("problem:", p)
    print(f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
