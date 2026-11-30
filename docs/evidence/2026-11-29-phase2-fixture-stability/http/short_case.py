"""Acceptance criteria shared by collection and replay of halfOpenPostgresRecovers."""
from dataclasses import dataclass
from hashlib import sha256


MS = 1_000_000
# The Java sleep helper takes whole milliseconds. A late wake-up of more than
# half the fault probe's 200 ms margin makes the timing evidence inconclusive.
CLOCK_TICK = MS
SCHEDULING_SLACK = 100 * MS
POLL_SLEEP = 500 * MS
CASES = ("go-16-8000", "java-16-8000")
DEVICES = "/v1/devices"
READY = "/readyz"
# Count the complete HTTP/1.1 request, including its terminating empty line.
REQUEST_BYTES = {
    DEVICES: len(b"GET /v1/devices HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer dev-viewer-token\r\n\r\n"),
    READY: len(b"GET /readyz HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"),
}
# Both services use a new schema with no device rows. Hash the complete HTTP entities, including the newline.
REPLY_BODIES = {
    (DEVICES, 200): b'{"devices":null}\n',
    (DEVICES, 500): b'{"error":"internal error"}\n',
    (READY, 200): b'{"status":"ok"}\n',
    (READY, 503): b'{"status":"unavailable"}\n',
}
REPLY_DIGESTS = {key: sha256(body).hexdigest() for key, body in REPLY_BODIES.items()}


def require(condition, message):
    if not condition:
        raise ValueError(message)


@dataclass(frozen=True)
class Probe:
    role: str
    uri: str
    begin: int
    start: int
    sent: int
    status: int
    returned: int

    @classmethod
    def from_transport(cls, line, case, ep, previous, teardown):
        (role, uri, begin, returned, result, alive_before, alive_after, dial, connected, peer, write, written,
         request, timeout, read, read_end, outcome, body, sent_bytes, phase, final_status) = line.split("\t")
        begin, dial, connected, write, written, read, read_end, returned = map(
            int, (begin, dial, connected, write, written, read, read_end, returned))
        status = int(result)
        label = f"{case}: {role} {uri}"
        require(previous <= begin <= dial <= connected <= write <= written <= read < read_end <= returned <= teardown
                and alive_before == alive_after == "true" and int(peer) == int(ep["port"]),
                f"{label}: invalid transport clock, peer or process lifetime")
        require(written - begin <= SCHEDULING_SLACK and read - written <= SCHEDULING_SLACK and
                returned - read_end <= SCHEDULING_SLACK, f"{label}: transport dispatch or return gap")
        require((uri, request) in ((DEVICES, "viewer-devices"), (READY, "readyz")),
                f"{label}: unexpected request bytes ({request}, status {status})")
        require(int(sent_bytes) == REQUEST_BYTES[uri], f"{label}: incomplete request length {sent_bytes}")
        expected = 10_000
        if role == "before-heal":
            expected = 3000
        elif role.startswith("recovery-") and uri == DEVICES:
            expected = 40_000
        require(int(timeout) == expected, f"{label}: effective read timeout {timeout} ms, expected {expected}")
        elapsed = read_end - read
        # A socket timeout is per read. These small, local probe replies must also form one bounded observation.
        require(elapsed <= expected * MS + SCHEDULING_SLACK, f"{label}: response observation exceeds probe budget")
        if outcome == "read-timeout":
            require(phase == "waiting" and int(final_status) == status == -1 and body == "-" and elapsed >= expected * MS - CLOCK_TICK,
                    f"{label}: read timeout contradicts result or duration")
        else:
            require(outcome == "response" and phase == "complete" and int(final_status) == status
                    and body == REPLY_DIGESTS.get((uri, status)),
                    f"{label}: unexpected transport outcome or HTTP reply ({outcome}, {phase}, observed {final_status}, complete {status})")
        # Transport read completion is used above for the socket budget. The
        # caller can start its next operation only once the GET has returned.
        return cls(role, uri, begin, dial, written, status, returned)


@dataclass(frozen=True)
class ShortCase:
    name: str
    bound_ms: int
    window_ms: int = 55_000
    recovery_ms: int = 25_000

    def endpoints(self, directory):
        paths = sorted(directory.glob("*/endpoint.tsv"))
        require({p.parent.name for p in paths} == set(CASES),
                f"{directory.name}: missing or unexpected service for short case")
        return paths

    def check_parameters(self, ep):
        actual = tuple(int(ep[key]) for key in ("workers", "holeMs", "boundMs", "windowMs"))
        expected = (16, 8000, self.bound_ms, self.window_ms)
        require(actual == expected, f"{ep['side']}: {self.name} endpoint parameters {actual}, expected {expected}")

    def check_jvm(self, argv):
        key = "-Dfleetrelay.control-api.store-bound-ms"
        settings = [a for a in argv if a.partition("=")[0] == key]
        require(settings == [f"{key}={self.bound_ms}"], f"java: {self.name} JVM store bound {settings}")

    def check_fault_clock(self, case, ep, phase, fault_probe):
        duration = int(ep["holeMs"]) * MS
        entered, healed = phase["hole"], phase["healed"]
        # The proxy switches state within each call. Bound every possible
        # switch-to-switch duration using both invocation and return times.
        heal_call = phase.get("heal-call")
        require(heal_call is not None and entered <= heal_call <= healed, f"{case}: missing or unordered heal call")
        shortest = heal_call - entered
        longest = healed - phase["blackhole"]
        require(duration - CLOCK_TICK <= shortest <= longest <= duration + SCHEDULING_SLACK,
                f"{case}: measured fault duration [{shortest}, {longest}] ns for {ep['holeMs']} ms hole")
        target = duration - 3200 * MS
        offset = fault_probe.start - entered
        require(target - CLOCK_TICK <= offset and fault_probe.sent - entered <= target + SCHEDULING_SLACK,
                f"{case}: fault probe started {offset} ns after hole entry")
        require(fault_probe.returned <= heal_call, f"{case}: fault probe crossed heal invocation")

    def recovery(self, path, ep, phase):
        """Replay direct probes in recorded call order on the two original listener processes."""
        self.check_parameters(ep)
        case = path.name
        calls = []
        previous = int(ep["opened"])
        for line in (path / "probes.tsv").read_text().splitlines():
            call = Probe.from_transport(line, case, ep, previous, phase["teardown-alive"])
            calls.append(call)
            previous = call.returned
        require(len(calls) >= 4 and len(calls) % 2 == 0, f"{case}: incomplete recovery probe pair")
        baseline, before, *polls = calls
        require(baseline.role == "baseline" and baseline.uri == DEVICES and baseline.status == 200,
                f"{case}: invalid baseline probe")
        require(baseline.returned < phase["launch-0"], f"{case}: baseline overlapped worker launch")
        require(before.role == "before-heal" and before.uri == DEVICES and before.status in (-1, 500) and
                phase["hole"] <= before.begin < before.returned <= phase["healed"], f"{case}: invalid pre-heal fault probe")
        self.check_fault_clock(case, ep, phase, before)

        healed, joined = phase["healed"], phase["joined"]
        require(healed <= joined <= healed + 5000 * MS + SCHEDULING_SLACK, f"{case}: late loader join")
        limit = healed + self.window_ms * MS
        negative = self == ZERO_BOUND and ep["side"] == "java"
        count = len(polls) // 2
        entries = {key for key in phase if key.startswith("recovery-")}
        require(entries == {f"recovery-{i}" for i in range(1, count + 1)} and
                [key for key in phase if key.startswith("polls-end-")] == [f"polls-end-{count}"],
                f"{case}: recovery loop entries or terminal count disagree with {count} recorded pairs")
        ended = phase[f"polls-end-{count}"]
        due = joined
        first_dual = None
        for i, (devices, ready) in enumerate(zip(polls[::2], polls[1::2], strict=True), start=1):
            label = f"recovery-{i}"
            require(devices.role == ready.role == label and devices.uri == DEVICES and ready.uri == READY
                    and first_dual is None, f"{case}: invalid recovery pair {i}")
            require(due <= phase[label] <= devices.begin <= devices.start <= devices.sent <= due + SCHEDULING_SLACK and devices.sent < limit,
                    f"{case}: poll {i} at {devices.start - due} ns from due time, outside polling cadence or window")
            require(ready.sent - devices.returned <= SCHEDULING_SLACK, f"{case}: idle gap inside recovery pair {i}")
            statuses = devices.status, ready.status
            if negative:
                require(statuses == (500, 503), f"{case}: zero-bound Java live responses {statuses}")
            if statuses == (200, 200):
                first_dual = ready.returned - healed
            due = ready.returned + (0 if first_dual is not None else POLL_SLEEP)
        require(due <= ended <= due + SCHEDULING_SLACK and ended <= phase["teardown-alive"],
                f"{case}: invalid final recovery loop exit")
        if negative:
            require(ended >= limit, f"{case}: truncated zero-bound Java observation")
        else:
            require(first_dual is not None and first_dual <= self.recovery_ms * MS,
                    f"{case}: first dual 200 at {first_dual} ns exceeds {self.recovery_ms} ms recovery deadline")
        return first_dual


POSITIVE = ShortCase("positive", 10_000)
ZERO_BOUND = ShortCase("zero-bound", 0)
SCENARIOS = {s.name: s for s in (POSITIVE, ZERO_BOUND)}
