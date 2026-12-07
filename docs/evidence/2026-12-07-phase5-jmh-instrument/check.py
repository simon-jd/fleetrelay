#!/usr/bin/env python3
"""P5-4 JMH instrument self-test: checks the published p5-4-st- attempts against their preregistrations.

Run from anywhere: python3 -B docs/evidence/<date>-phase5-jmh-instrument/check.py [--render]
Exit 0 when every check passes. --render first writes README.md (the tables are rendered from the raw files; the
check then requires README.md to equal the rendering).

Layout: prereg.json (the A/A self-test's parameters), neg-prereg.json (the negative control's), attempts/<label>/
(the counted attempts, published with java/scripts/lab-run publish), superseded/<label>/ (earlier attempts, listed
in README.md with their git HEAD, code fingerprint and exit code, not checked here; java/scripts/evidence-complete
checks that every attempt is published).

What is checked (P5-4 Scope 5):
- exactly one A/A attempt (p5-4-st-aa-<n>) and one negative-control attempt (p5-4-st-neg-fold-<n>) in attempts/;
- each attempt's run.json: runner perf, kind jmh, its preregistration's path, SHA-256 and parameters, both variants
  the working tree (--worktree, so separate_builds false: one jar), the preregistration bound with --prereg (prereg,
  prereg_sha256 equal to the file's), A and B the same benchmark jar with the same application classes (GoPayloadStruct,
  GoStructText, CommandDigest and their nested classes), the code fingerprint after the copy equal to the one at
  the start, the same fingerprint in both attempts, the runs in the preregistered AB/BA order, each with its raw
  files and exit code 0;
- every run's jmh.json parsed again here: the result count and benchmark names, and the fold check and the Outbound
  regime check recomputed with this file's thresholds (equal to java/benchmarks/run's) and compared with
  summary.json;
- A/A: 17 benchmarks and 67 results per run, only Controls.unconsumed folded, no regime problem, exit code 0;
- the per-side times of every Outbound group rendered in README.md, each secondary metric present in ns/op;
- negative control (expect_folded empty): Controls.unconsumed reported folded and the attempt failed (exit code 1)
  for that reason only;
- README.md equals the rendering (A/A spread per result, per benchmark and overall).
"""
import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import re
import statistics
import sys
from pathlib import Path

EV = Path(__file__).resolve().parent
ROOT = EV.parents[2]
RUN = ROOT / "java" / "benchmarks" / "run"
KINDS = {
    "aa": (re.compile(r"^p5-4-st-aa-[0-9]+$"), "prereg.json"),
    "neg": (re.compile(r"^p5-4-st-neg-fold-[0-9]+$"), "neg-prereg.json"),
}
EXPECTED_EXIT = {"aa": 0, "neg": 1}
PKG = "dev.fleetrelay."
BASELINE = "dev.fleetrelay.benchmarks.Controls.baseline"
UNCONSUMED = "dev.fleetrelay.benchmarks.Controls.unconsumed"
OUTBOUND = "dev.fleetrelay.benchmarks.OutboundBench."
BENCHMARKS = sorted(
    ["gateway.delivery.StructBench." + m for m in ("jsonToStruct", "structToText", "structToJsonReference")]
    + ["devicesim.DigestBench.fingerprint"]
    + [f"benchmarks.OutboundBench.{lane}_p{n}" for lane in ("reliable", "telemetry") for n in (1, 2, 4, 8)]
    + ["benchmarks.GoMuxFilterBench.filter", "benchmarks.GoMuxFilterBench.filterShared4"]
    + ["benchmarks.Controls." + m for m in ("baseline", "unconsumed", "consumed")])
AA_RESULTS = 67
NEG_BENCHMARKS = ["benchmarks.Controls.baseline", "benchmarks.Controls.consumed", "benchmarks.Controls.unconsumed"]
APP_BASES = ("dev/fleetrelay/gateway/delivery/GoPayloadStruct", "dev/fleetrelay/gateway/connect/GoStructText",
             "dev/fleetrelay/devicesim/CommandDigest")
RUN_FILES = ("host-state-before.txt", "flags.txt", "jmh.json", "jmh.log", "host-state-after.txt")
# The runner's regime thresholds (java/benchmarks/run); compared with the runner's constants below.
THRESHOLDS = {
    "RELIABLE_EMPTY_MAX_DROP": 0.10,
    "RELIABLE_FULL_MIN_DROP": 0.5,
    "TELEMETRY_EMPTY_MAX_PUTS_PER_DRAIN": 1.5,
    "TELEMETRY_FULL_MIN_PUTS_PER_DRAIN": 4.0,
}
UNIT_NS = {"ns/op": 1.0, "us/op": 1e3, "ms/op": 1e6, "s/op": 1e9}
README_BEGIN = "<!-- rendered by check.py --render: do not edit below -->"


def sha256_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path, problems):
    try:
        return json.loads(Path(path).read_bytes())
    except (OSError, ValueError) as exc:
        problems.append(f"{rel(path)}: {exc}")
        return None


def rel(path):
    path = Path(path)
    try:
        return path.relative_to(EV).as_posix()
    except ValueError:
        return str(path)


def short(name):
    return name[len(PKG):] if name.startswith(PKG) else name


# --- recomputation from jmh.json --------------------------------------------------------------------------------

def parse(path):
    rows = []
    for item in json.loads(Path(path).read_bytes()):
        primary = item.get("primaryMetric") or {}
        secondary = item.get("secondaryMetrics") or {}
        rows.append({
            "benchmark": item.get("benchmark"),
            "mode": item.get("mode"),
            "params": item.get("params") or {},
            "score": primary.get("score"),
            "unit": primary.get("scoreUnit"),
            # Scores stay name -> number (the regime check). Units are kept beside them.
            "secondary": {k: (v or {}).get("score") for k, v in sorted(secondary.items())},
            "secondary_unit": {k: (v or {}).get("scoreUnit") for k, v in sorted(secondary.items())},
        })
    return rows


def ns(row):
    factor = UNIT_NS.get(row["unit"])
    return None if factor is None or row["score"] is None else float(row["score"]) * factor


def matches(name, entries):
    return any(name == e or name.endswith("." + e) for e in entries)


def fold(rows, factor, expect):
    """(folded names, number of problems): average times below factor x the baseline's average time."""
    base = [r for r in rows if r["benchmark"] == BASELINE and r["mode"] == "avgt"]
    if len(base) != 1 or ns(base[0]) is None:
        return [], 1
    floor = ns(base[0]) * factor
    folded, bad = set(), 0
    for r in rows:
        if r["mode"] != "avgt" or r["benchmark"] == BASELINE:
            continue
        value = ns(r)
        if value is None:
            bad += 1
        elif value < floor:
            folded.add(r["benchmark"])
            bad += 0 if matches(r["benchmark"], expect) else 1
    bad += sum(1 for e in expect if not any(matches(n, [e]) for n in folded))
    return sorted(folded), bad


def regime(rows):
    """Number of Outbound groups whose regime did not hold."""
    bad = 0
    for r in rows:
        name = r["benchmark"] or ""
        if not name.startswith(OUTBOUND):
            continue
        s, mode = r["secondary"], r["params"].get("regime")
        group = name[len(OUTBOUND):]
        if group.startswith("reliable_"):
            d, p = s.get("dropped"), s.get("pushed")
            if d is None or p is None or not d + p > 0:
                bad += 1
                continue
            share = d / (d + p)
            bad += (mode == "empty" and share > THRESHOLDS["RELIABLE_EMPTY_MAX_DROP"]) or \
                   (mode == "full" and share < THRESHOLDS["RELIABLE_FULL_MIN_DROP"])
        elif group.startswith("telemetry_"):
            e, d, p = s.get("emptyDrains"), s.get("drains"), s.get("puts")
            if e is None or d is None or p is None or not d > 0:
                bad += 1
                continue
            per = p / d
            bad += (mode == "empty" and (per > THRESHOLDS["TELEMETRY_EMPTY_MAX_PUTS_PER_DRAIN"] or not e > 0)) or \
                   (mode == "full" and per < THRESHOLDS["TELEMETRY_FULL_MIN_PUTS_PER_DRAIN"])
    return bad


def regime_figures(rows):
    """{(group, regime): figure}: reliable overflow share, telemetry puts per drain."""
    out = {}
    for r in rows:
        name = r["benchmark"] or ""
        if not name.startswith(OUTBOUND):
            continue
        s, group = r["secondary"], name[len(OUTBOUND):]
        if group.startswith("reliable_") and s.get("dropped") is not None and (s["dropped"] + s["pushed"]) > 0:
            out[(group, r["params"].get("regime"))] = ("overflow share", s["dropped"] / (s["dropped"] + s["pushed"]))
        elif group.startswith("telemetry_") and s.get("drains"):
            out[(group, r["params"].get("regime"))] = ("puts per drain", s["puts"] / s["drains"])
    return out


def side_names(group):
    """(producer, consumer) secondary-metric names for an Outbound group, else None."""
    if group.startswith("reliable_"):
        return f"{group}_push", f"{group}_poll"
    if group.startswith("telemetry_"):
        return f"{group}_put", f"{group}_drain"
    return None


def per_side(rows):
    """{(group, regime): (score, producer, consumer)} from one run's rows."""
    out = {}
    for r in rows:
        name = r["benchmark"] or ""
        if not name.startswith(OUTBOUND):
            continue
        group = name[len(OUTBOUND):]
        names = side_names(group)
        if names is None:
            continue
        producer, consumer = names
        out[(group, r["params"].get("regime"))] = (
            r["score"], r["secondary"].get(producer), r["secondary"].get(consumer))
    return out


def check_per_side(rows, run_dir, problems):
    """An A/A Outbound row must carry its producer and consumer secondary times in ns/op."""
    for r in rows:
        name = r["benchmark"] or ""
        if not name.startswith(OUTBOUND):
            continue
        group = name[len(OUTBOUND):]
        names = side_names(group)
        if names is None:
            continue
        units = r.get("secondary_unit") or {}
        for metric in names:
            if r["secondary"].get(metric) is None or units.get(metric) != "ns/op":
                problems.append(f"{rel(run_dir)}: {group} secondary metric missing or not ns/op")
                break


def key(r):
    return (short(r["benchmark"]), r["mode"], tuple(sorted(r["params"].items())))


# --- attempt checks -----------------------------------------------------------------------------------------------

def load_runner(problems):
    try:
        loader = importlib.machinery.SourceFileLoader("p54_run", str(RUN))
        spec = importlib.util.spec_from_loader("p54_run", loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - any import failure is a check failure
        problems.append(f"java/benchmarks/run does not load: {exc}")
        return None
    for name, value in THRESHOLDS.items():
        if getattr(module, name, None) != value:
            problems.append(f"threshold {name} differs from java/benchmarks/run")
    return module


def expected_order(pairs, first):
    other = "B" if first == "A" else "A"
    order = []
    for k in range(pairs):
        order += [first, other] if k % 2 == 0 else [other, first]
    return order


def find_attempts(problems):
    found = {kind: [] for kind in KINDS}
    base = EV / "attempts"
    for child in sorted(base.iterdir()) if base.is_dir() else []:
        for kind, (pattern, _) in KINDS.items():
            if pattern.match(child.name):
                found[kind].append(child)
                break
        else:
            problems.append(f"attempts/{child.name}: not a p5-4-st-aa-<n> or p5-4-st-neg-fold-<n> attempt")
    for kind, dirs in found.items():
        if len(dirs) != 1:
            problems.append(f"attempts/: {len(dirs)} {kind} attempts, expected 1")
    return {kind: dirs[0] for kind, dirs in found.items() if len(dirs) == 1}


def check_attempt(kind, path, problems):
    """Returns {record, runs: [(variant, rows)]} or None."""
    prereg_name = KINDS[kind][1]
    prereg_path = EV / prereg_name
    if not prereg_path.is_file():
        problems.append(f"{prereg_name}: missing")
        return None
    prereg = read_json(prereg_path, problems)
    record = read_json(path / "run.json", problems)
    summary = read_json(path / "summary.json", problems) if (path / "summary.json").is_file() else None
    if prereg is None or record is None:
        return None
    where = rel(path)
    want = {
        "runner": "perf", "label": path.name, "kind": "jmh",
        "params": (EV / prereg_name).relative_to(ROOT).as_posix(),
        "params_sha256": sha256_file(prereg_path), "parameters": prereg,
        "revs": {"A": "worktree", "B": "worktree"}, "exit_code": EXPECTED_EXIT[kind],
        "separate_builds": False,
        "prereg": (EV / prereg_name).relative_to(ROOT).as_posix(), "prereg_sha256": sha256_file(prereg_path),
    }
    for field, value in want.items():
        if record.get(field) != value:
            problems.append(f"{where}/run.json: {field} is {record.get(field)!r}, expected {value!r}")
    builds = record.get("builds") or {}
    a, b = builds.get("A") or {}, builds.get("B") or {}
    if not a.get("jar_sha256") or a.get("jar_sha256") != b.get("jar_sha256"):
        problems.append(f"{where}: A and B are not the same benchmark jar")
    classes = a.get("application_classes") or {}
    if classes != b.get("application_classes") or not all(base + ".class" in classes for base in APP_BASES):
        problems.append(f"{where}: application classes missing or different between A and B")
    for variant, build in (("A", a), ("B", b)):
        if build.get("rev") != "worktree" or build.get("fingerprint_after_export") != record.get("fingerprint"):
            problems.append(f"{where}: build {variant} is not the working tree at the attempt's fingerprint")
    order = expected_order(prereg["pairs"], prereg["first"])
    entries = record.get("runs") or []
    if [e.get("variant") for e in entries] != order:
        problems.append(f"{where}: runs {[e.get('variant') for e in entries]}, preregistered order {order}")
    runs = []
    for index, entry in enumerate(entries):
        run_dir = path / "runs" / f"{index:02d}-{entry.get('variant')}"
        for name in RUN_FILES:
            if not (run_dir / name).is_file():
                problems.append(f"{rel(run_dir)}/{name}: missing")
        if entry.get("exit_code") != 0:
            problems.append(f"{rel(run_dir)}: JMH exit code {entry.get('exit_code')}")
        if not (run_dir / "jmh.json").is_file():
            continue
        rows = parse(run_dir / "jmh.json")
        folded, fold_bad = fold(rows, prereg["fold_factor"], prereg["expect_folded"])
        regime_bad = regime(rows)
        names = sorted({short(r["benchmark"]) for r in rows})
        published = [s for s in (summary or {}).get("runs", []) if s.get("index") == index]
        if len(published) != 1:
            problems.append(f"{where}/summary.json: no single entry for run {index}")
        else:
            pub = published[0]
            if pub.get("folded") != folded:
                problems.append(f"{rel(run_dir)}: folded {folded}, summary.json says {pub.get('folded')}")
            if len(pub.get("problems") or []) != fold_bad + regime_bad:
                problems.append(f"{rel(run_dir)}: {fold_bad + regime_bad} problems recomputed, summary.json lists "
                                f"{len(pub.get('problems') or [])}")
            if len(pub.get("rows") or []) != len(rows):
                problems.append(f"{rel(run_dir)}: summary.json holds {len(pub.get('rows') or [])} rows, jmh.json "
                                f"{len(rows)}")
        if kind == "aa":
            if names != BENCHMARKS or len(rows) != AA_RESULTS:
                problems.append(f"{rel(run_dir)}: {len(names)} benchmarks / {len(rows)} results, expected "
                                f"{len(BENCHMARKS)} / {AA_RESULTS}")
            if folded != [UNCONSUMED] or fold_bad or regime_bad:
                problems.append(f"{rel(run_dir)}: folded {[short(f) for f in folded]}, {fold_bad} fold and "
                                f"{regime_bad} regime problems; expected only Controls.unconsumed folded")
            check_per_side(rows, run_dir, problems)
        else:
            if names != NEG_BENCHMARKS:
                problems.append(f"{rel(run_dir)}: benchmarks {names}, expected {NEG_BENCHMARKS}")
            if folded != [UNCONSUMED] or fold_bad != 1 or regime_bad:
                problems.append(f"{rel(run_dir)}: the negative control is not the one reported problem "
                                f"(folded {[short(f) for f in folded]}, {fold_bad} fold problems)")
        runs.append((entry.get("variant"), rows))
    if kind == "neg" and "unconsumed" not in str(record.get("failure")):
        problems.append(f"{where}/run.json: failure {record.get('failure')!r} does not name Controls.unconsumed")
    return {"record": record, "runs": runs}


# --- rendering ----------------------------------------------------------------------------------------------------

def spread_rows(aa):
    by = {}
    for variant, rows in aa["runs"]:
        for r in rows:
            by.setdefault(key(r), {})[variant] = r
    out = []
    for k in sorted(by):
        pair = by[k]
        if set(pair) != {"A", "B"}:
            continue
        sa, sb = float(pair["A"]["score"]), float(pair["B"]["score"])
        mean = (sa + sb) / 2
        out.append((k, pair["A"]["unit"], sa, sb, abs(sa - sb) / mean if mean else float("inf")))
    return out


def fmt_params(params):
    return ", ".join(f"{k}={v}" for k, v in params) or "-"


def fmt_g(value):
    return f"{value:.4g}" if type(value) in (int, float) else "-"


def render(attempts):
    aa, neg = attempts["aa"], attempts["neg"]
    rec = aa["record"]
    prereg = rec["parameters"]
    rows = spread_rows(aa)
    measured = [r for r in rows if not r[0][0].endswith("Controls.unconsumed")]
    lines = [
        "# P5-4 JMH instrument self-test",
        "",
        README_BEGIN,
        "",
        f"A/A attempt `{aa['record']['label']}` and negative control `{neg['record']['label']}`, both built from the "
        f"working tree at code fingerprint `{rec.get('fingerprint')}` (git HEAD `{rec.get('git_sha')}`, uncommitted "
        "changes: the package itself). Raw files under `attempts/`; `check.py` recomputes every figure below.",
        "",
        f"Preregistered setting (`prereg.json`): forks {prereg['forks']}, warm-up {prereg['warmup_iterations']} x "
        f"{prereg['warmup_time']}, measurement {prereg['iterations']} x {prereg['time']}, JVM options "
        f"`{' '.join(prereg['jvm_options'])}`, CPU set `{prereg['cpuset']}` "
        f"({','.join(str(c) for c in rec['cpuset']['cpus'])}), pairs {prereg['pairs']} (A first), fold factor "
        f"{prereg['fold_factor']}.",
        "",
        "## Checks",
        "",
        f"- Both runs: {len(BENCHMARKS)} benchmarks, {AA_RESULTS} results; folded: `Controls.unconsumed` only "
        "(the negative control); every Outbound regime held.",
        "- Negative control attempt (`neg-prereg.json`, the three controls, no expected fold): exit code "
        f"{neg['record'].get('exit_code')}, the one reported problem is `Controls.unconsumed` below "
        f"{neg['record']['parameters']['fold_factor']} x the baseline.",
        "",
        "## A/A spread",
        "",
        "Spread = |A - B| / mean(A, B) per result, the same jar run twice. `Controls.unconsumed` is excluded from the "
        "summary (its time is the harness floor).",
        "",
        "| benchmark | results | median spread | max spread |",
        "|---|---:|---:|---:|",
    ]
    groups = {}
    for (name, mode, params), unit, sa, sb, spread in measured:
        groups.setdefault(name, []).append(spread)
    for name in sorted(groups):
        values = groups[name]
        lines.append(f"| `{name}` | {len(values)} | {statistics.median(values):.1%} | {max(values):.1%} |")
    allv = [r[4] for r in measured]
    lines += ["", f"Overall: {len(allv)} results, median spread {statistics.median(allv):.1%}, max "
                  f"{max(allv):.1%}.", "", "## Outbound regimes (A, B)", "",
              "| group | regime | figure | A | B |", "|---|---|---|---:|---:|"]
    figs = {variant: regime_figures(rows_) for variant, rows_ in aa["runs"]}
    for (group, mode) in sorted(figs.get("A", {})):
        label, va = figs["A"][(group, mode)]
        vb = figs.get("B", {}).get((group, mode), (label, float("nan")))[1]
        shown = (lambda v: f"{v:.1%}") if label == "overflow share" else (lambda v: f"{v:.2f}")
        lines.append(f"| `{group}` | {mode} | {label} | {shown(va)} | {shown(vb)} |")
    lines += [
        "", "## Outbound per-side times (A, B)", "",
        "Primary score = JMH's group score (mean over the group's threads); producer = push (reliable) or put "
        "(telemetry), consumer = poll (reliable) or drain (telemetry), all ns/op; |A - B| is the absolute A/A "
        "difference of the primary score. Near empty, every producer spends work x N consumeCPU tokens before "
        "each push, so the primary and producer scores there are mostly that work; near full, the producer "
        "score is the queue operation under contention.",
        "",
        "| group | regime | score A | score B | abs A/A diff | producer A | producer B | consumer A | "
        "consumer B |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    sides = {variant: per_side(rows_) for variant, rows_ in aa["runs"]}
    for group, regime in sorted(sides.get("A", {})):
        score_a, prod_a, cons_a = sides["A"][(group, regime)]
        score_b, prod_b, cons_b = sides.get("B", {}).get((group, regime), (None, None, None))
        diff = abs(score_a - score_b) if type(score_a) in (int, float) and type(score_b) in (int, float) else None
        lines.append(f"| `{group}` | {regime} | {fmt_g(score_a)} | {fmt_g(score_b)} | {fmt_g(diff)} | "
                     f"{fmt_g(prod_a)} | {fmt_g(prod_b)} | {fmt_g(cons_a)} | {fmt_g(cons_b)} |")
    lines += ["", "## Every result", "", "| benchmark | mode | params | unit | A | B | spread |",
              "|---|---|---|---|---:|---:|---:|"]
    for (name, mode, params), unit, sa, sb, spread in rows:
        lines.append(f"| `{name}` | {mode} | {fmt_params(params)} | {unit} | {sa:.4g} | {sb:.4g} | {spread:.1%} |")
    lines += superseded_lines()
    return "\n".join(lines) + "\n"


def superseded_lines():
    """The earlier attempts under superseded/, listed (not checked: evidence-complete checks they are published)."""
    base = EV / "superseded"
    dirs = sorted(base.iterdir()) if base.is_dir() else []
    if not dirs:
        return []
    lines = ["", "## Superseded attempts", "",
             "Earlier self-test rounds, kept in the evidence and listed here; not checked by this file (the package "
             "doc states why each round was superseded).", "",
             "| attempt | git HEAD | code fingerprint | exit code |", "|---|---|---|---:|"]
    for d in dirs:
        try:
            rec = json.loads((d / "run.json").read_text())
        except (OSError, ValueError):
            rec = {}
        lines.append(f"| `{d.name}` | `{rec.get('git_sha')}` | `{rec.get('fingerprint')}` | {rec.get('exit_code')} |")
    return lines


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--render", action="store_true")
    args = parser.parse_args(argv)
    problems = []
    load_runner(problems)
    found = find_attempts(problems)
    attempts = {kind: check_attempt(kind, path, problems) for kind, path in found.items()}
    attempts = {k: v for k, v in attempts.items() if v is not None}
    if set(attempts) == set(KINDS):
        fps = {a["record"].get("fingerprint") for a in attempts.values()}
        if len(fps) != 1:
            problems.append(f"the attempts record different code fingerprints: {sorted(map(str, fps))}")
        text = render(attempts)
        readme = EV / "README.md"
        if args.render:
            readme.write_text(text)
        if not readme.is_file() or readme.read_text() != text:
            problems.append("README.md differs from the rendering (run check.py --render)")
    for p in problems:
        print("FAIL", p)
    print("check.py:", "ok" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
