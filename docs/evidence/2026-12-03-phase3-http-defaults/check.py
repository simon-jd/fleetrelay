#!/usr/bin/env python3
"""Recompute the P3-10 measurement from the raw replies and check the final Java replies.

    python3 -B docs/evidence/2026-12-03-phase3-http-defaults/check.py

Run from the repository root. A matched item must equal the Go reply. A kept item (head-65537, head-1048576,
chunk-ext-4094, chunk-ext-4096 and keepalive-readyz-503 on both services) must show the recorded difference, and its
final Java reply, with the Date line removed, must equal byte for byte the base64 pin in the differential test. The
phase-2 reply must differ from Go on the PHASE2_MUST names and equal it on chunk-ext-4094 (Tomcat's default chunk
extension limit accepts the line Go accepts, so the kept difference comes from control-api's limit).
"""
import base64
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
HEADERS = (
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "content-type",
    "allow",
    "location",
    "x-content-type-options",
)
# Kept items: name -> the pin constant in the test source.
KEPT_ITEMS = {
    "head-65537": "PIN_HEAD_65537",
    "head-1048576": "PIN_HEAD_1048576",
    "chunk-ext-4094": "PIN_CHUNK_EXT_4094",
    "chunk-ext-4096": "PIN_CHUNK_EXT_4096",
    "keepalive-readyz-503": "PIN_READYZ_503",
}
KEPT = {"dispatcher": KEPT_ITEMS, "gateway": KEPT_ITEMS}
IDLE = ("idle-fresh-62s", "idle-keepalive-62s", "stall-62s")
FRAMEWORK = (
    "springframework",
    "catalina",
    "tomcat",
    "hikari",
    "lettuce",
    "protocolhandler",
    "fleetrelay-pg",
)
# The names the negative control must see differ on the phase-2 switch.
PHASE2_MUST = {
    "dispatcher": (
        "head-404",
        "head-healthz",
        "head-8193",
        "headers-101",
        "keepalive-101",
        "keepalive-1",
        "keepalive-readyz",
        "keepalive-metrics",
        "expect-404",
        "unread-404-large",
        "target-path-lt",
        "head-65537",
        "head-1048576",
        "chunk-ext-4096",
        "close-readyz-503",
        *IDLE,
        "stdout",
    ),
    "gateway": (
        "head-404",
        "head-healthz",
        "head-8193",
        "headers-101",
        "keepalive-101",
        "expect-404",
        "unread-404-large",
        "target-path-lt",
        "head-65537",
        "chunk-ext-4096",
        *IDLE,
        "stdout",
    ),
}
# The names the phase-2 reply must equal Go on.
PHASE2_SAME = ("chunk-ext-4094",)
PINS = {
    "dispatcher": ROOT / "java/dispatcher/src/test/java/dev/fleetrelay/dispatcher/DispatcherHttpDefaultsDiffIT.java",
    "gateway": ROOT / "java/stream-gateway/src/test/java/dev/fleetrelay/gateway/GatewayHttpDefaultsDiffIT.java",
}


def fail(message):
    print(message, file=sys.stderr)
    raise SystemExit(1)


def parse_meta(path):
    meta = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, value = line.split("=", 1)
        meta[key] = value
    return meta


def decode_chunks(blob):
    body = bytearray()
    i = 0
    while True:
        end = blob.find(b"\r\n", i)
        if end < 0:
            end = blob.find(b"\n", i)
            if end < 0:
                fail("chunk size line missing")
            sep = 1
        else:
            sep = 2
        line = blob[i:end].decode("iso-8859-1")
        semi = line.find(";")
        size = int((line if semi < 0 else line[:semi]).strip(), 16)
        i = end + sep
        if size == 0:
            return bytes(body)
        body += blob[i:i + size]
        i += size
        if blob[i:i + 2] == b"\r\n":
            i += 2
        elif blob[i:i + 1] == b"\n":
            i += 1
        else:
            fail("chunk trailer")


def parse_http(data):
    text = data.decode("iso-8859-1")
    offset = 0
    saw100 = False
    status = -1
    headers = {}
    while True:
        window = text[offset:]
        crlf = window.find("\r\n\r\n")
        lf = window.find("\n\n")
        if crlf >= 0 and (lf < 0 or crlf <= lf):
            split, sep = crlf, 4
        elif lf >= 0:
            split, sep = lf, 2
        else:
            return status, saw100, headers, b""
        lines = window[:split].replace("\r\n", "\n").split("\n")
        parts = lines[0].split(" ")
        try:
            status = int(parts[1])
        except (IndexError, ValueError):
            status = -1
        headers = {}
        for line in lines[1:]:
            if not line or line.lower().startswith("date:"):
                continue
            colon = line.find(":")
            if colon < 0:
                continue
            name = line[:colon].strip().lower()
            value = line[colon + 1 :].strip()
            headers[name] = headers[name] + ", " + value if name in headers else value
        offset += split + sep
        if status != 100:
            rest = text[offset:].encode("iso-8859-1")
            encoding = headers.get("transfer-encoding", "")
            if "chunked" in encoding.lower():
                body = decode_chunks(rest)
            elif "content-length" in headers:
                length = int(headers["content-length"].strip())
                body = b"" if len(rest) < length else rest[:length]
            else:
                body = rest
            return status, saw100, headers, body
        saw100 = True


def load(service, side, name):
    base = HERE / service / side / name
    meta = parse_meta(base.with_suffix(".meta"))
    data = base.with_suffix(".http").read_bytes()
    status, saw100, headers, body = parse_http(data)
    return {
        "status": meta["status"],
        "saw100": meta["saw100"],
        "closed": meta["closed"],
        "follow": meta["follow"],
        "parsed_status": str(status),
        "parsed_saw100": "true" if saw100 else "false",
        "headers": headers,
        "body": body,
        "raw": data,
    }


def same(left, right):
    if (left["status"], left["saw100"], left["closed"], left["follow"]) != (
        right["status"],
        right["saw100"],
        right["closed"],
        right["follow"],
    ):
        return False
    for name in HEADERS:
        if left["headers"].get(name) != right["headers"].get(name):
            return False
    return left["body"] == right["body"]


def signature(item):
    headers = item["headers"]

    def field(name):
        return headers.get(name, "-")

    return (
        f"status={item['status']} saw100={item['saw100']} closed={item['closed']} follow={item['follow']} "
        f"cl={field('content-length')} te={field('transfer-encoding')} conn={field('connection')} "
        f"ka={field('keep-alive')} ct={field('content-type')} allow={field('allow')} loc={field('location')} "
        f"nosniff={field('x-content-type-options')} body={len(item['body'])}"
    )


def normalize(raw):
    """The reply bytes with the Date header line (and its line end) removed; the body is not touched."""
    out = bytearray()
    i = 0
    in_head = True
    while i < len(raw):
        if not in_head:
            out += raw[i:]
            break
        end = raw.find(b"\n", i)
        nxt = len(raw) if end < 0 else end + 1
        line = raw[i:nxt].rstrip(b"\n").rstrip(b"\r")
        if not line:
            in_head = False
        if not line[:5].lower() == b"date:":
            out += raw[i:nxt]
        i = nxt
    return bytes(out)


def pin_bytes(service, constant):
    source = PINS[service].read_text(encoding="utf-8")
    marker = f'static final String {constant} = "'
    start = source.index(marker) + len(marker)
    end = source.index('"', start)
    return base64.b64decode(source[start:end], validate=True)


def framework(data):
    text = data.decode("utf-8", "replace").lower()
    return any(token in text for token in FRAMEWORK)


def stdout_signature(data):
    return f"framework={'true' if framework(data) else 'false'} bytes={len(data)}"


def rows_for(service):
    go_dir = HERE / service / "go"
    names = sorted(path.stem for path in go_dir.glob("*.http"))
    if not names:
        fail(f"{service} has no captured replies")
    for side in ("go", "java-phase2", "java-final"):
        for suffix in ("*.http", "*.meta"):
            got = sorted(path.stem for path in (HERE / service / side).glob(suffix))
            if got != names:
                fail(f"{service} {side} {suffix} names differ from the Go capture")
    for name in IDLE:
        if name not in names:
            fail(f"{service} has no {name} reply")
    kept_names = KEPT[service]
    rows = []
    differed = []
    for name in names:
        go = load(service, "go", name)
        phase = load(service, "java-phase2", name)
        final = load(service, "java-final", name)
        for side, item in (("go", go), ("java-phase2", phase), ("java-final", final)):
            if item["raw"]:
                if item["parsed_status"] != item["status"] or item["parsed_saw100"] != item["saw100"]:
                    fail(f"{service} {side} {name} meta {item['status']}/{item['saw100']} "
                         f"parsed {item['parsed_status']}/{item['parsed_saw100']}")
            elif item["status"] != "-1" or item["closed"] != "true":
                fail(f"{service} {side} {name} has no reply bytes but meta says status {item['status']}")
        matched = same(go, final)
        if name in kept_names:
            if matched:
                fail(f"{service} {name} matches Go; a kept item must not")
            if name.startswith("head-"):
                if go["status"] != "200" or final["status"] != "400" or final["closed"] != "true":
                    fail(f"{service} {name} go {signature(go)} java {signature(final)}")
            elif name == "chunk-ext-4094":
                if (go["status"], go["closed"], go["follow"]) != ("404", "false", "200") or (
                    final["status"], final["closed"]) != ("400", "true"):
                    fail(f"{service} {name} go {signature(go)} java {signature(final)}")
            elif name.startswith("chunk-ext-"):
                if (go["status"], go["closed"]) != ("404", "true") or (final["status"], final["closed"]) != (
                    "400", "true"):
                    fail(f"{service} {name} go {signature(go)} java {signature(final)}")
            elif (go["status"], go["closed"], go["follow"]) != ("503", "false", "200") or (
                final["status"], final["closed"]) != ("503", "true") or go["body"] != final["body"]:
                fail(f"{service} {name} go {signature(go)} java {signature(final)}")
            pinned = pin_bytes(service, kept_names[name])
            got = normalize(final["raw"])
            if got != pinned:
                fail(f"{service} {name} does not equal {kept_names[name]} in the test source")
            verdict = "kept"
        else:
            if not matched:
                fail(f"{service} {name} final differs from Go\n  go {signature(go)}\n  java {signature(final)}")
            verdict = "matched"
        if not same(go, phase):
            differed.append(name)
        rows.append((service, name, verdict, signature(go), signature(phase), signature(final)))
    go_out = (HERE / service / "go" / "stdout.txt").read_bytes()
    phase_out = (HERE / service / "java-phase2" / "stdout.txt").read_bytes()
    final_out = (HERE / service / "java-final" / "stdout.txt").read_bytes()
    if framework(go_out) or framework(final_out):
        fail(f"{service} stdout still has a framework line")
    if not framework(phase_out):
        fail(f"{service} phase-2 stdout has no framework line")
    differed.append("stdout")
    rows.append((
        service,
        "stdout",
        "log",
        stdout_signature(go_out),
        stdout_signature(phase_out),
        stdout_signature(final_out),
    ))
    missing = [name for name in PHASE2_MUST[service] if name not in differed]
    if missing:
        fail(f"{service} phase-2 did not differ on {missing}")
    unexpected = [name for name in PHASE2_SAME if name not in names or name in differed]
    if unexpected:
        fail(f"{service} phase-2 is not the Go reply on {unexpected}")
    return rows


def render(rows):
    lines = ["service\titem\tverdict\tgo\tjava_phase2\tjava_final"]
    for row in rows:
        lines.append("\t".join(row))
    return "\n".join(lines) + "\n"


def no_local_markers():
    for path in HERE.rglob("*"):
        if path.is_symlink():
            fail(f"symlink {path}")
        if not path.is_file():
            continue
        data = path.read_bytes().lower()
        if b"/home" + b"/" in data:
            fail(f"{path.relative_to(HERE)} contains a home path")


def main():
    no_local_markers()
    rows = []
    for service in ("dispatcher", "gateway"):
        rows.extend(rows_for(service))
    fresh = render(rows)
    stored_path = HERE / "table.tsv"
    if not stored_path.is_file():
        fail("table.tsv is missing")
    stored = stored_path.read_text(encoding="utf-8")
    if stored != fresh:
        fail("table.tsv does not match the raw replies")
    kept = [row for row in rows if row[2] == "kept"]
    matched = [row for row in rows if row[2] == "matched"]
    want_kept = sum(len(names) for names in KEPT.values())
    if len(kept) != want_kept or len(matched) != len(rows) - want_kept - 2:
        fail(f"verdicts kept={len(kept)} matched={len(matched)} rows={len(rows)}")
    print(f"items={len(rows)} matched={len(matched)} kept={len(kept)}")


if __name__ == "__main__":
    main()
