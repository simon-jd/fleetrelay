"""Numbers with a source, for the phase-5 documents.

A figure in a document is followed by an HTML comment that names the package and the key it comes from:

    43.70<!--f p5-7 results/fit/A/slope/median kib_b--> KiB
    <!--t p5-7 results/conclusion-->keep virtual threads<!--/t-->

check_text() reads the key again and compares it with the printed text, rounded to the printed decimals. A number with
a decimal point and no marker is a problem. Whole numbers may stand without a marker: settings, counts and limits.

Keys start with results, prereg, attempts or window. Steps are separated by "/"; key[k=v,...] selects the one item
whose fields have these values, key[n] the n-th item, [n] the n-th item of a list in a list, key{k=v,...} every
matching item, #len the length. Selector
values are percent-encoded.

results is the package's results.json. P5-9 and P5-10 store none: their own check.py computes it here from their raw
files. P5-12's results are its defaults.json. attempts and window have one shape for every package.
"""
import datetime
import importlib.util
import json
import pathlib
import re
import sys
from urllib.parse import unquote

sys.dont_write_bytecode = True
SOURCES = {"p5-6": "*-phase5-gc", "p5-7": "*-phase5-threads", "p5-8": "*-phase5-pinning",
           "p5-9": "*-phase5-startup", "p5-10": "*-phase5-jmh", "p5-11": "*-phase5-memory",
           "p5-12": "*-phase5-defaults"}
ROOTS = ("results", "prereg", "attempts", "window")
UNITS = {"raw": 1.0, "neg": -1.0, "pct": 100.0, "s_ms": 0.001, "mib_b": 1 / 1048576, "kib_b": 1 / 1024}
OPEN = r"__[^_\n]+__"
F_MARK = re.compile(r"(?P<num>[−+-]?\d[\d,]*(?:\.\d+)?|" + OPEN + r")"
                    r"<!--f (?P<src>\S+) (?P<path>\S+) (?P<unit>\S+?)-->")
T_MARK = re.compile(r"<!--t (?P<src>\S+) (?P<path>\S+?)(?: (?P<fmt>min|short))?-->(?P<text>.*?)<!--/t-->")
ANY_MARK = re.compile(r"<!--[ft] ")
IF_BLOCK = re.compile(r"<!--if (?P<src>\S+) (?P<path>(?:[^\s=\[]|\[[^\]]*\])+)=(?P<want>[^>]*?)-->\n?"
                      r"(?P<body>.*?)<!--endif-->\n?", re.S)
DIRECTORY = re.compile(r"\{\{dir (?P<src>p5-\d+)\}\}")
DECIMAL = re.compile(r"(?<![\w./-])[−+-]?\d[\d,]*\.\d+(?![\w.]*\w)")


def read_json(path):
    path = pathlib.Path(path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def read_jsonl(path):
    path = pathlib.Path(path)
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.is_file() else []


def seconds(text):
    return datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()


# --- sources -------------------------------------------------------------------------------------------------------

def package_check(directory, name):
    spec = importlib.util.spec_from_file_location(name, directory / "check.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def results_of(name, directory, root):
    if name == "p5-9":
        problems, results = package_check(directory, "marks_p59").evaluate(directory, root)
    elif name == "p5-10":
        module = package_check(directory, "marks_p510")
        evidence = module.Evidence(directory, root)
        result = evidence.run()
        unstable = result.get("unstable") or {}
        results = {"before_after": module.before_after(result["used"], evidence.design, unstable),
                   "single": module.single(result["used"], evidence.design, unstable), "attempts": result["attempts"]}
        problems, results = evidence.problems, json.loads(json.dumps(results, default=list))
    else:
        return read_json(directory / ("defaults.json" if name == "p5-12" else "results.json")) or {}
    if problems:
        raise ValueError(f"{name}: its own check reports {list(problems)[:3]}")
    return results


def cause_text(value):
    if isinstance(value, dict):
        return ": ".join(str(value[k]) for k in ("cause", "evidence") if value.get(k))
    if isinstance(value, (list, tuple)):
        return "; ".join(cause_text(v) for v in value if v)
    return "" if value is None else str(value)


def attempts_of(name, directory, results):
    """Every attempt of a package as {label, kind, status, cause}."""
    out, calibration = [], read_jsonl(directory / "window" / "cal-steps.jsonl")
    for row in results.get("attempts") or []:
        labels = [row["label"]] if row.get("label") else sorted((row.get("labels") or {}).values())
        cause = cause_text(row.get("causes") or row.get("detail"))
        for label in labels:
            out.append({"label": label, "kind": row.get("kind") or (str(row.get("cell")).split(".")[0]
                        if name == "p5-11" else "counted"),
                        "status": row.get("status") or row.get("result"), "cause": cause})
    for row in calibration if name in ("p5-6", "p5-10") else []:
        if row.get("label"):
            out.append({"label": row["label"], "kind": "calibration",
                        "status": row["kind"] if name == "p5-6" else row.get("result"),
                        "cause": cause_text(row.get("causes") or row.get("cause"))})
    return out


def window_of(name, directory, results):
    """{segment_count, first_start, last_end, quiet_samples, quiet_hits} of a package's measuring window."""
    window = results.get("window") or {}
    if window.get("segments"):
        spans = [(s.get("start_utc") or s.get("start"), s.get("end_utc") or s.get("end")) for s in window["segments"]]
        quiet = window.get("quiet") or {}
        samples = window.get("quiet_samples", sum(q.get("samples") or 0 for q in quiet.values()))
        hits = window.get("quiet_hits", sum(q.get("hits") or 0 for q in quiet.values()))
    else:
        events = read_jsonl(directory / "window" / "events.jsonl")
        spans = list(zip([e["utc"] for e in events if e.get("event") == "segment_start"],
                         [e["utc"] for e in events if e.get("event") == "segment_end"]))
        rows = [r for p in sorted((directory / "window").glob("quiet-*.jsonl")) for r in read_jsonl(p)]
        samples, hits = len(rows), sum(int(r.get("hits") or 0) for r in rows)
    if not spans:
        return {}
    return {"segment_count": len(spans), "first_start": min((s[0] for s in spans), key=seconds),
            "last_end": max((s[1] for s in spans), key=seconds), "quiet_samples": samples, "quiet_hits": hits}


def load(root, names=tuple(SOURCES)):
    """{name: {dir, results, prereg, attempts, window}} of the packages whose evidence directory exists."""
    out = {}
    for name in names:
        found = sorted((pathlib.Path(root) / "docs" / "evidence").glob(SOURCES[name]))
        if found:
            results = results_of(name, found[-1], pathlib.Path(root))
            out[name] = {"dir": found[-1], "results": results, "prereg": read_json(found[-1] / "prereg.json") or {},
                         "attempts": attempts_of(name, found[-1], results),
                         "window": window_of(name, found[-1], results)}
    return out


# --- keys ----------------------------------------------------------------------------------------------------------

def select(node, selector, path):
    if not isinstance(node, list):
        raise KeyError(path)
    if re.fullmatch(r"\d+", selector):
        if int(selector) >= len(node):
            raise KeyError(path)
        return [node[int(selector)]]
    want = {unquote(k): unquote(v) for k, v in (item.split("=", 1) for item in selector.split(","))}
    return [x for x in node if isinstance(x, dict) and all(str(x.get(k)) == v for k, v in want.items())]


def resolve(doc, path):
    node = {name: doc.get(name) for name in ROOTS}
    for part in path.replace("#len", "/#len").replace("//", "/").split("/"):
        if part == "#len":
            node = len(node)
            continue
        step = re.fullmatch(r"(?P<key>[^\[{]*)(?:\[(?P<one>[^\]]*)\]|\{(?P<all>[^}]*)\})?", part)
        if step is None:
            raise KeyError(path)
        if step.group("key"):
            if not isinstance(node, dict) or unquote(step.group("key")) not in node:
                raise KeyError(path)
            node = node[unquote(step.group("key"))]
        if step.group("one") is not None:
            hits = select(node, step.group("one"), path)
            if len(hits) != 1:
                raise KeyError(path)
            node = hits[0]
        elif step.group("all") is not None:
            node = select(node, step.group("all"), path)
    return node


def shown(value, fmt=None):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list):
        return ", ".join(shown(v) for v in value) or "none"
    text = str(value)
    if fmt == "min":
        return text.replace(" ", "T")[:16] + "Z"
    return text[:12] if fmt == "short" else text


def rounded(value, printed):
    digits = len(printed.split(".", 1)[1]) if "." in printed else 0
    text = f"{value:.{digits}f}"
    return text[1:] if re.fullmatch(r"-0(?:\.0+)?", text) else text


def wanted(match, data):
    """The text a marker's figure should have now. KeyError when its source or key is not there."""
    value = resolve(data[match.group("src")], match.group("path"))
    if match.re is T_MARK:
        return shown(value, match.group("fmt"))
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise KeyError(f"{match.group('path')} is not a number: {value!r}")
    value, printed = value * UNITS[match.group("unit")], match.group("num")
    if not printed.startswith("__"):
        return rounded(value, printed.replace("−", "-").replace(",", ""))
    if match.group("unit") in ("raw", "neg"):
        return str(int(value)) if float(value).is_integer() else str(value)
    return f"{value:.1f}"


# --- documents -------------------------------------------------------------------------------------------------------

def check_text(name, text, data):
    """Problems of one document: an open place, a wrong figure, an unknown key, a decimal number without a marker."""
    problems = []
    for number, line in enumerate(text.splitlines(), 1):
        where = f"{name}:{number}"
        marks = list(F_MARK.finditer(line)) + list(T_MARK.finditer(line))
        if len(marks) != len(ANY_MARK.findall(line)):
            problems.append(f"{where}: a malformed marker")
        for match in marks:
            printed = match.group("text") if match.re is T_MARK else match.group("num")
            try:
                want = wanted(match, data)
            except KeyError as exc:
                problems.append(f"{where}: {match.group('src')} has no figure {exc}")
                continue
            if printed.replace("−", "-").replace(",", "").lstrip("+") != want.replace(",", "").lstrip("+"):
                problems.append(f"{where}: '{printed}', but {match.group('src')} {match.group('path')} gives '{want}'")
        rest = T_MARK.sub(" ", F_MARK.sub(" ", line))
        if re.search(OPEN, rest) or "{{" in line or "<!--if " in line or "<!--endif-->" in line:
            problems.append(f"{where}: an open place")
        rest = re.sub(r"`[^`]*`|\]\([^)]*\)|<!--.*?-->|\bp\d+\.\d+\b", " ", rest)
        problems += [f"{where}: {found} has no marker" for found in DECIMAL.findall(rest)]
    return problems


def fill(text, data):
    """The text with every <!--if--> block decided, every figure set to its source's value and every {{dir p5-N}}
    replaced by the name of that package's evidence directory."""
    def decide(match):
        have = shown(resolve(data[match.group("src")], match.group("path")))
        return match.group("body") if have in match.group("want").split("|") else ""

    def set_figure(match):
        want = wanted(match, data)
        if match.re is T_MARK:
            return match.group(0)[:match.start("text") - match.start()] + want + "<!--/t-->"
        keep = match.group("num")
        same = keep.replace("−", "-").replace(",", "").lstrip("+") == want
        return (keep if same else want) + match.group(0)[len(keep):]

    text = IF_BLOCK.sub(lambda m: decide(m) if m.group("src") in data else m.group(0), text)
    for mark in (F_MARK, T_MARK):
        text = mark.sub(lambda m: set_figure(m) if m.group("src") in data else m.group(0), text)
    return DIRECTORY.sub(lambda m: data[m.group("src")]["dir"].name if m.group("src") in data else m.group(0), text)


def file_problems(directory):
    """Symbolic links, executable files and __pycache__ in an evidence directory."""
    out = []
    for path in sorted(pathlib.Path(directory).rglob("*")):
        rel = path.relative_to(directory)
        if path.is_symlink() or "__pycache__" in rel.parts or (path.is_file() and path.stat().st_mode & 0o111):
            out.append(f"{rel}: a link, an executable file or __pycache__")
    return out
