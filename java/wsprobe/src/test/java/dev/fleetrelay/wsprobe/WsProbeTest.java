package dev.fleetrelay.wsprobe;

import static org.assertj.core.api.Assertions.assertThat;

import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.net.ConnectException;
import java.net.URI;
import java.net.http.WebSocket;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.TimeoutException;
import org.junit.jupiter.api.Test;

/** Envelope bytes from a Go {@code encoding/json} probe, and the expectation branches in {@code main.go}. */
class WsProbeTest {

    private static final String AUTH =
            "{\"device_id\":\"\",\"payload\":{\"operator_id\":\"dev-operator\",\"role\":\"operator\"},\"schema_version\":1,\"type\":\"authenticated\"}";
    private static final String SNAPSHOT =
            "{\"device_id\":\"\",\"payload\":{\"devices\":[]},\"schema_version\":1,\"type\":\"snapshot\"}";
    private static final String LEASE =
            "{\"device_id\":\"vacuum-floor-3\",\"payload\":{\"lease\":{\"lease_id\":\"lease-e2e-1\",\"device_id\":\"vacuum-floor-3\",\"operator_id\":\"dev-operator\",\"lease_epoch\":1,\"expires_at\":\"2026-11-26T00:01:00Z\",\"status\":\"ACTIVE\"}},\"schema_version\":1,\"type\":\"lease.changed\"}";
    private static final String ACCEPTED =
            "{\"device_id\":\"vacuum-floor-3\",\"payload\":{\"command_id\":\"cmd-e2e-1\",\"status\":\"ACCEPTED\"},\"schema_version\":1,\"type\":\"command.status\"}";
    private static final String SKIP =
            "{\"device_id\":\"vacuum-floor-3\",\"payload\":{\"note\":\"skip\"},\"schema_version\":1,\"type\":\"device.event\"}";
    private static final String SUCCEEDED =
            "{\"device_id\":\"vacuum-floor-3\",\"payload\":{\"command_id\":\"cmd-e2e-1\",\"status\":\"SUCCEEDED\"},\"schema_version\":1,\"type\":\"command.status\"}";

    @Test
    void defaultsMatchTheGoProbe() {
        assertThat(WsProbe.DEFAULT_URL).isEqualTo("ws://127.0.0.1:13000/ws");
        assertThat(WsProbe.ORIGIN).isEqualTo("http://localhost:3000");
        assertThat(WsProbe.TIMEOUT).isEqualTo(Duration.ofSeconds(30));
        assertThat(WsProbe.READ_LIMIT).isEqualTo(32768);
        assertThat(WsProbe.resolveUrl(null)).isEqualTo(WsProbe.DEFAULT_URL);
        assertThat(WsProbe.resolveUrl("")).isEqualTo(WsProbe.DEFAULT_URL);
        assertThat(WsProbe.resolveUrl("ws://127.0.0.1:9/ws")).isEqualTo("ws://127.0.0.1:9/ws");
    }

    @Test
    void envelopesMatchGoJson() {
        assertThat(Messages.authenticate()).isEqualTo(
                "{\"schema_version\":1,\"message_id\":\"e2e-1\",\"type\":\"authenticate\",\"payload\":{\"token\":\"dev-operator-token\"}}");
        assertThat(Messages.subscribe()).isEqualTo(
                "{\"schema_version\":1,\"message_id\":\"e2e-2\",\"type\":\"subscribe\",\"payload\":{\"topics\":[\"fleet\",\"commands\",\"leases\"]}}");
        assertThat(Messages.leaseAcquire()).isEqualTo(
                "{\"schema_version\":1,\"message_id\":\"e2e-3\",\"type\":\"lease.acquire\",\"device_id\":\"vacuum-floor-3\",\"payload\":{\"ttl_seconds\":30}}");
        assertThat(Messages.commandRequest("lease-e2e-1", "ws-e2e-1", "2026-11-26T00:01:00Z")).isEqualTo(
                "{\"schema_version\":1,\"message_id\":\"e2e-4\",\"type\":\"command.request\",\"device_id\":\"vacuum-floor-3\",\"payload\":{\"command_type\":\"PAUSE_TASK\",\"delivery_policy\":\"REQUIRE_ONLINE\",\"expires_at\":\"2026-11-26T00:01:00Z\",\"idempotency_key\":\"ws-e2e-1\",\"lease_id\":\"lease-e2e-1\",\"payload\":{\"source\":\"ws-e2e\"}}}");
    }

    @Test
    void rfc3339NanoAndUnixNanoMatchGo() {
        assertThat(Messages.rfc3339NanoUtc(Instant.parse("2026-11-26T01:02:03.123456789Z")))
                .isEqualTo("2026-11-26T01:02:03.123456789Z");
        assertThat(Messages.rfc3339NanoUtc(Instant.parse("2026-11-26T01:02:03.100000000Z")))
                .isEqualTo("2026-11-26T01:02:03.1Z");
        assertThat(Messages.rfc3339NanoUtc(Instant.parse("2026-11-26T01:02:03Z")))
                .isEqualTo("2026-11-26T01:02:03Z");
        assertThat(Messages.rfc3339NanoUtc(Instant.parse("2026-11-26T01:02:03.000000001Z")))
                .isEqualTo("2026-11-26T01:02:03.000000001Z");
        assertThat(Messages.rfc3339NanoUtc(Instant.parse("2026-11-26T01:02:03.120000000Z")))
                .isEqualTo("2026-11-26T01:02:03.12Z");
        assertThat(Messages.unixNano(Instant.parse("2026-11-26T01:02:03.123456789Z")))
                .isEqualTo(1_795_654_923_123_456_789L);
        assertThat(Messages.unixNano(Instant.parse("2026-11-26T01:02:03Z")))
                .isEqualTo(1_795_654_923_000_000_000L);
    }

    @Test
    void jsonStringsMatchGoHtmlEscaping() {
        assertThat(Messages.quote("a<b & c>")).isEqualTo("\"a\\u003cb \\u0026 c\\u003e\"");
        assertThat(Messages.quote("\b\f\n\r\t\"\\/\u0001\u2028\u2029"))
                .isEqualTo("\"\\b\\f\\n\\r\\t\\\"\\\\/\\u0001\\u2028\\u2029\"");
    }

    @Test
    void commandRequestUsesTheTwoClocksGoUses() {
        Instant keyAt = Instant.parse("2026-11-26T01:02:03Z");
        Instant expiresAt = Instant.parse("2026-11-26T01:02:03.123456789Z");
        FakeIo io = successIo();
        io.inbound.clear();
        io.inbound.add(AUTH);
        io.inbound.add(SNAPSHOT);
        io.inbound.add(LEASE);
        io.inbound.add(ACCEPTED);
        io.inbound.add(SKIP);
        io.inbound.add(SUCCEEDED);
        WsProbe.NanoClock clock = new WsProbe.NanoClock() {
            private int n;

            @Override
            public Instant instant() {
                return n++ == 0 ? keyAt : expiresAt;
            }
        };
        Result result = run(clock, io);
        assertThat(result.code).isZero();
        assertThat(io.sent).hasSize(4);
        assertThat(io.sent.get(3)).isEqualTo(Messages.commandRequest(
                "lease-e2e-1",
                "ws-e2e-" + Messages.unixNano(keyAt),
                Messages.rfc3339NanoUtc(expiresAt.plus(Duration.ofMinutes(1)))));
        assertThat(io.sent.get(3)).contains("\"idempotency_key\":\"ws-e2e-1795654923000000000\"");
        assertThat(io.sent.get(3)).contains("\"expires_at\":\"2026-11-26T01:03:03.123456789Z\"");
    }

    @Test
    void successPrintsEveryFrameAndTheTerminalStatus() {
        FakeIo io = successIo();
        Result result = run(Instant::now, io);
        assertThat(result.code).isZero();
        assertThat(result.err).isEmpty();
        assertThat(io.sent).containsExactly(
                Messages.authenticate(), Messages.subscribe(), Messages.leaseAcquire(), io.sent.get(3));
        assertThat(result.out).isEqualTo(
                "ws type=authenticated device= payload={\"operator_id\":\"dev-operator\",\"role\":\"operator\"}\n"
                        + "ws type=snapshot device= payload={\"devices\":[]}\n"
                        + "ws type=lease.changed device=vacuum-floor-3 payload={\"lease\":{\"lease_id\":\"lease-e2e-1\",\"device_id\":\"vacuum-floor-3\",\"operator_id\":\"dev-operator\",\"lease_epoch\":1,\"expires_at\":\"2026-11-26T00:01:00Z\",\"status\":\"ACTIVE\"}}\n"
                        + "ws type=command.status device=vacuum-floor-3 payload={\"command_id\":\"cmd-e2e-1\",\"status\":\"ACCEPTED\"}\n"
                        + "command_id=cmd-e2e-1 initial_status=ACCEPTED\n"
                        + "ws type=device.event device=vacuum-floor-3 payload={\"note\":\"skip\"}\n"
                        + "ws type=command.status device=vacuum-floor-3 payload={\"command_id\":\"cmd-e2e-1\",\"status\":\"SUCCEEDED\"}\n"
                        + "ws_terminal_status=SUCCEEDED\n");
    }

    @Test
    void followupsIgnoreOtherCommandsAndNonTerminalStatuses() {
        assertThat(WsProbe.terminal("SUCCEEDED")).isTrue();
        assertThat(WsProbe.terminal("FAILED")).isTrue();
        assertThat(WsProbe.terminal("ACK_TIMEOUT")).isTrue();
        assertThat(WsProbe.terminal("EXPIRED")).isTrue();
        assertThat(WsProbe.terminal("CANCELLED")).isFalse();
        assertThat(WsProbe.terminal("REJECTED")).isFalse();
        assertThat(WsProbe.terminal("ACCEPTED")).isFalse();

        FakeIo io = script(AUTH, SNAPSHOT, LEASE, ACCEPTED,
                status("cmd-other", "SUCCEEDED"),
                status("cmd-e2e-1", "CANCELLED"),
                status("cmd-e2e-1", "REJECTED"),
                status("cmd-e2e-1", "EXPIRED"));
        Result result = run(Instant::now, io);
        assertThat(result.code).isZero();
        assertThat(result.out).contains("ws_terminal_status=EXPIRED\n");
        assertThat(result.out).contains("\"command_id\":\"cmd-other\"");
        assertThat(result.out).doesNotContain("ws_terminal_status=SUCCEEDED");
        assertThat(result.out).doesNotContain("ws_terminal_status=CANCELLED");
    }

    @Test
    void unexpectedTypeAndErrorFrameExit2AfterPrintingTheFrame() {
        Result unexpected = run(Instant::now, script(
                "{\"device_id\":\"\",\"payload\":{\"devices\":[]},\"schema_version\":1,\"type\":\"whoops\"}"));
        assertThat(unexpected.code).isEqualTo(2);
        assertThat(unexpected.err).isEqualTo("missing authenticated response\n");
        assertThat(unexpected.out).isEqualTo("ws type=whoops device= payload={\"devices\":[]}\n");

        Result error = run(Instant::now, script(AUTH,
                "{\"device_id\":\"\",\"payload\":{\"message\":\"invalid development token\"},\"schema_version\":1,\"type\":\"error\"}"));
        assertThat(error.code).isEqualTo(2);
        assertThat(error.err).isEqualTo("missing snapshot response\n");
        assertThat(error.out).startsWith("ws type=authenticated device= ");
        assertThat(error.out).contains("ws type=error device= payload={\"message\":\"invalid development token\"}\n");
    }

    @Test
    void emptyLeaseIdAndEmptyCommandIdExit2() {
        String emptyLease = "{\"device_id\":\"vacuum-floor-3\",\"payload\":{\"lease\":{}},\"schema_version\":1,\"type\":\"lease.changed\"}";
        Result lease = run(Instant::now, script(AUTH, SNAPSHOT, emptyLease));
        assertThat(lease.code).isEqualTo(2);
        assertThat(lease.err).isEqualTo("empty lease id\n");
        assertThat(lease.out).contains("ws type=lease.changed device=vacuum-floor-3 payload={\"lease\":{}}\n");
        assertThat(lease.out).doesNotContain("command_id=");

        Result command = run(Instant::now, script(AUTH, SNAPSHOT, LEASE, status("", "ACCEPTED")));
        assertThat(command.code).isEqualTo(2);
        assertThat(command.err).isEqualTo("empty command id\n");
        assertThat(command.out).contains("ws type=command.status ");
        assertThat(command.out).doesNotContain("command_id=");
    }

    @Test
    void serverCloseAndDeadlineExit2WithNoStdout() {
        FakeIo closed = new FakeIo();
        closed.inbound.add(new PeerClose(JdkProbeIo.closeLine(1001, "server close")));
        Result close = run(Instant::now, closed);
        assertThat(close.code).isEqualTo(2);
        assertThat(close.out).isEmpty();
        assertThat(close.err).isEqualTo("received close frame: status = StatusGoingAway and reason = \"server close\"\n");
        assertThat(closed.sent).containsExactly(Messages.authenticate());

        FakeIo timed = new FakeIo();
        timed.inbound.add(new TimeoutException("unread"));
        Result timeout = run(Instant::now, timed);
        assertThat(timeout.code).isEqualTo(2);
        assertThat(timeout.out).isEmpty();
        assertThat(timeout.err).isEqualTo("context deadline exceeded\n");
    }

    @Test
    void inboundKeepsRawPayloadAndGoFieldRules() {
        Inbound spaced = Inbound.parse("{\"Type\":\"authenticated\",\"Device_ID\":\"d\",\"payload\": {\"a\":1} }");
        assertThat(spaced.type).isEqualTo("authenticated");
        assertThat(spaced.deviceId).isEqualTo("d");
        assertThat(spaced.payloadRaw).isEqualTo("{\"a\":1}");
        assertThat(spaced.stdoutLine()).isEqualTo("ws type=authenticated device=d payload={\"a\":1}\n");

        Inbound last = Inbound.parse("{\"type\":\"nope\",\"type\":\"authenticated\",\"payload\":{\"a\":1},\"payload\":{\"b\":2}}");
        assertThat(last.type).isEqualTo("authenticated");
        assertThat(last.payloadRaw).isEqualTo("{\"b\":2}");

        String braceJson = "{\"type\":\"t\",\"payload\":{\"a\":\"" + "}" + "\"}}";
        Inbound brace = Inbound.parse(braceJson);
        assertThat(brace.payloadRaw).isEqualTo("{\"a\":\"" + "}" + "\"}");

        assertThat(Inbound.parse("{\"type\":null,\"device_id\":null}").type).isEmpty();
        assertThat(Inbound.parse("{\"type\":null,\"device_id\":null}").deviceId).isEmpty();
        assertThat(Inbound.leaseId("null")).isEmpty();
        assertThat(Inbound.leaseId("{\"lease\":null}")).isEmpty();
        assertThat(Inbound.leaseId("{\"Lease\":{\"Lease_ID\":\"abc\"}}")).isEqualTo("abc");
        assertThat(Inbound.commandId("{\"command_id\":null,\"status\":\"ACCEPTED\"}")).isEmpty();
        assertThat(Inbound.commandStatus("{\"command_id\":\"c\",\"status\":\"FAILED\"}")).isEqualTo("FAILED");
    }

    @Test
    void wrongJsonTypesFailBeforeAStdoutLine() {
        Result number = run(Instant::now, script("{\"type\":1,\"payload\":{}}"));
        assertThat(number.code).isEqualTo(2);
        assertThat(number.out).isEmpty();
        assertThat(number.err).isEqualTo("invalid envelope\n");

        Result missingPayload = run(Instant::now, script(AUTH, SNAPSHOT,
                "{\"device_id\":\"vacuum-floor-3\",\"schema_version\":1,\"type\":\"lease.changed\"}"));
        assertThat(missingPayload.code).isEqualTo(2);
        assertThat(missingPayload.err).isEqualTo("unexpected end of JSON input\n");
        assertThat(missingPayload.out).contains("ws type=lease.changed device=vacuum-floor-3 payload=\n");
    }

    @Test
    void trailingNonWhitespaceIsRejectedBeforeStdout() {
        Inbound spaced = Inbound.parse("{\"type\":\"authenticated\",\"payload\":{}} \n\t");
        assertThat(spaced.type).isEqualTo("authenticated");

        FakeIo io = new FakeIo();
        io.inbound.add("{\"type\":\"authenticated\",\"payload\":{}}junk");
        Result junk = run(Instant::now, io);
        assertThat(junk.code).isEqualTo(2);
        assertThat(junk.out).isEmpty();
        assertThat(junk.err).isEqualTo("invalid character 'j' after top-level value\n");
        assertThat(io.sent).containsExactly(Messages.authenticate());
    }

    @Test
    void deadlineIsMonotonicNanos() {
        long budget = 30_000_000_000L;
        assertThat(WsProbe.remaining(0, budget, 0)).isEqualTo(Duration.ofSeconds(30));
        assertThat(WsProbe.remaining(0, budget, 1_000_000_000L)).isEqualTo(Duration.ofSeconds(29));
        assertThatThrownBy(() -> WsProbe.remaining(0, budget, budget))
                .isInstanceOf(ProbeFailure.class)
                .hasMessage("context deadline exceeded");
        long start = Long.MAX_VALUE - 1_000_000_000L;
        long now = start + 2_000_000_000L;
        assertThat(WsProbe.remaining(start, budget, now)).isEqualTo(Duration.ofSeconds(28));
    }

    @Test
    void refusedDialNamesTheAddress() {
        FakeIo io = new FakeIo();
        io.connectFailure = new ConnectException();
        Result dial = run(Instant::now, io);
        assertThat(dial.code).isEqualTo(2);
        assertThat(dial.out).isEmpty();
        assertThat(dial.err).contains("127.0.0.1:13000");
        assertThat(dial.err).contains("connection refused");
        assertThat(io.sent).isEmpty();
    }

    @Test
    void readLimitAndFullQueueFailWithoutAnotherFrame() throws Exception {
        assertThat(JdkProbeIo.utf8Length("a")).isEqualTo(1);
        assertThat(JdkProbeIo.utf8Length("é€\uD83D\uDE00")).isEqualTo("é€\uD83D\uDE00".getBytes(StandardCharsets.UTF_8).length);
        assertThat(JdkProbeIo.utf8Length("x".repeat(WsProbe.READ_LIMIT))).isEqualTo(WsProbe.READ_LIMIT);

        StubSocket socket = new StubSocket();
        JdkProbeIo exact = new JdkProbeIo(2);
        exact.onText(socket, "x".repeat(WsProbe.READ_LIMIT), true);
        assertThat(exact.receiveText(Duration.ofSeconds(1))).hasSize(WsProbe.READ_LIMIT);

        StubSocket over = new StubSocket();
        JdkProbeIo tooBig = new JdkProbeIo(2);
        tooBig.onText(over, "x".repeat(WsProbe.READ_LIMIT), false);
        assertThat(over.requests).isEqualTo(1);
        tooBig.onText(over, "y", true);
        assertThat(over.requests).isEqualTo(1);
        assertThat(over.aborted).isTrue();
        assertThatThrownBy(() -> tooBig.receiveText(Duration.ofMillis(200)))
                .isInstanceOf(ProbeFailure.class)
                .hasMessage("websocket: message too big");

        StubSocket binary = new StubSocket();
        JdkProbeIo binaryIo = new JdkProbeIo(2);
        ByteBuffer payload = ByteBuffer.allocate(WsProbe.READ_LIMIT + 1);
        binaryIo.onBinary(binary, payload, true);
        assertThat(payload.remaining()).isZero();
        assertThat(binary.requests).isZero();
        assertThat(binary.aborted).isTrue();
        assertThatThrownBy(() -> binaryIo.receiveText(Duration.ofMillis(200)))
                .isInstanceOf(ProbeFailure.class)
                .hasMessage("websocket: message too big");

        StubSocket full = new StubSocket();
        JdkProbeIo queue = new JdkProbeIo(1);
        queue.onText(full, "one", true);
        int requested = full.requests;
        queue.onText(full, "two", true);
        assertThat(full.requests).isEqualTo(requested);
        assertThat(full.aborted).isTrue();
        assertThat(queue.receiveText(Duration.ofSeconds(1))).isEqualTo("one");
        queue.onClose(full, 1001, "server close");
        assertThat(full.closes).isEmpty();
        assertThatThrownBy(() -> queue.receiveText(Duration.ofMillis(200)))
                .isInstanceOf(ProbeFailure.class)
                .hasMessage("websocket: inbound queue full");
    }

    @Test
    void serverCloseIsEchoedBeforeTheProbeObservesIt() {
        StubSocket socket = new StubSocket();
        socket.heldClose = new CompletableFuture<>();
        JdkProbeIo io = new JdkProbeIo();
        CompletionStage<?> gate = io.onClose(socket, 1001, "server close");
        assertThat(gate).isNotNull();
        assertThat(gate.toCompletableFuture().isDone()).isFalse();
        assertThat(socket.closes).containsExactly("1001 server close");
        assertThat(socket.aborted).isFalse();
        assertThatThrownBy(() -> io.receiveText(Duration.ofMillis(40)))
                .isInstanceOf(TimeoutException.class);
        socket.heldClose.complete(socket);
        assertThat(gate.toCompletableFuture().isDone()).isTrue();
        assertThat(socket.aborted).isTrue();
        assertThatThrownBy(() -> io.receiveText(Duration.ofSeconds(1)))
                .isInstanceOf(PeerClose.class)
                .hasMessage("received close frame: status = StatusGoingAway and reason = \"server close\"");
    }

    @Test
    void oversizedMessageAttemptsClose1009AndStillFailsWhenSendCloseRejectsIt() {
        StubSocket socket = new StubSocket();
        socket.refuseStatus = 1009;
        JdkProbeIo io = new JdkProbeIo();
        io.onText(socket, "x".repeat(WsProbe.READ_LIMIT + 1), true);
        assertThat(socket.closes).containsExactly("1009 " + JdkProbeIo.TOO_BIG_REASON);
        assertThat(socket.aborted).isTrue();
        assertThat(socket.requests).isZero();
        assertThatThrownBy(() -> io.receiveText(Duration.ofMillis(200)))
                .isInstanceOf(ProbeFailure.class)
                .hasMessage("websocket: message too big");
    }

    private static String status(String id, String status) {
        return "{\"type\":\"command.status\",\"device_id\":\"vacuum-floor-3\",\"payload\":{\"command_id\":\""
                + id + "\",\"status\":\"" + status + "\"}}";
    }

    private static FakeIo successIo() {
        return script(AUTH, SNAPSHOT, LEASE, ACCEPTED, SKIP, SUCCEEDED);
    }

    private static FakeIo script(String... frames) {
        FakeIo io = new FakeIo();
        for (String frame : frames) {
            io.inbound.add(frame);
        }
        return io;
    }

    private static Result run(WsProbe.NanoClock clock, FakeIo io) {
        ByteArrayOutputStream outBytes = new ByteArrayOutputStream();
        ByteArrayOutputStream errBytes = new ByteArrayOutputStream();
        PrintStream out = new PrintStream(outBytes, true, StandardCharsets.UTF_8);
        PrintStream err = new PrintStream(errBytes, true, StandardCharsets.UTF_8);
        int code = WsProbe.run("ws://127.0.0.1:13000/ws", clock, io, out, err);
        return new Result(code, outBytes.toString(StandardCharsets.UTF_8), errBytes.toString(StandardCharsets.UTF_8));
    }

    private record Result(int code, String out, String err) {}

    private static final class FakeIo implements ProbeIo {
        final List<String> sent = new ArrayList<>();
        final ArrayDeque<Object> inbound = new ArrayDeque<>();
        IOException connectFailure;

        @Override
        public void connect(URI uri, String origin, Duration remaining) throws IOException {
            assertThat(uri.toString()).isEqualTo("ws://127.0.0.1:13000/ws");
            assertThat(origin).isEqualTo("http://localhost:3000");
            if (connectFailure != null) {
                throw connectFailure;
            }
        }

        @Override
        public void sendText(String text, Duration remaining) {
            sent.add(text);
        }

        @Override
        public String receiveText(Duration remaining) throws IOException, TimeoutException {
            if (inbound.isEmpty()) {
                throw new TimeoutException("empty");
            }
            Object item = inbound.removeFirst();
            if (item instanceof TimeoutException timeout) {
                throw timeout;
            }
            if (item instanceof IOException io) {
                throw io;
            }
            return (String) item;
        }

        @Override
        public void close() {}
    }

    private static final class StubSocket implements WebSocket {
        int requests;
        boolean aborted;
        int refuseStatus;
        CompletableFuture<WebSocket> heldClose;
        final List<String> closes = new ArrayList<>();

        @Override
        public CompletableFuture<WebSocket> sendText(CharSequence data, boolean last) {
            return CompletableFuture.completedFuture(this);
        }

        @Override
        public CompletableFuture<WebSocket> sendBinary(ByteBuffer data, boolean last) {
            return CompletableFuture.completedFuture(this);
        }

        @Override
        public CompletableFuture<WebSocket> sendPing(ByteBuffer message) {
            return CompletableFuture.completedFuture(this);
        }

        @Override
        public CompletableFuture<WebSocket> sendPong(ByteBuffer message) {
            return CompletableFuture.completedFuture(this);
        }

        @Override
        public CompletableFuture<WebSocket> sendClose(int statusCode, String reason) {
            closes.add(statusCode + " " + reason);
            if (statusCode == refuseStatus && refuseStatus != 0) {
                return CompletableFuture.failedFuture(new IllegalArgumentException("statusCode"));
            }
            if (heldClose != null) {
                return heldClose;
            }
            return CompletableFuture.completedFuture(this);
        }

        @Override
        public void request(long n) {
            requests += (int) n;
        }

        @Override
        public String getSubprotocol() {
            return "";
        }

        @Override
        public boolean isOutputClosed() {
            return false;
        }

        @Override
        public boolean isInputClosed() {
            return aborted;
        }

        @Override
        public void abort() {
            aborted = true;
        }
    }
}
