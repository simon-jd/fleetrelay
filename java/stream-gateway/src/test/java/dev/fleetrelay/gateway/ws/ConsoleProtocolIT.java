package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RawWs;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * Console read loop against a scripted control-api (main.go:369-458): auth, subscribe, resume, lease, command plus
 * watch, F28, empty messages (A3), the read limit, control-api bodies decoded like Go's json.Decoder, and the
 * handshake gates H0-H4 (the RSV1 row of A2 is in WsOriginTest).
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = ConsoleProtocolIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(120)
class ConsoleProtocolIT {

    public static class Init extends GatewayLab {
        public Init() {
            super("ConsoleProtocolIT");
        }
    }

    WsLab.Console console;

    @org.springframework.beans.factory.annotation.Autowired
    ConsoleSocket consoleSocket;

    @BeforeEach
    void ready() {
        GatewayLab.awaitReady();
        console = WsLab.install();
        ConsoleHooks.reset();
    }

    @Test
    void authenticateSubscribeResume() throws Exception {
        console.devicesBody = "{\"devices\":[{\"device_id\":\"vac-1\",\"display_name\":\"V\",\"adapter_type\":\"sim\","
                + "\"capabilities\":[\"a\"],\"last_seen_at\":\"2030-01-01T00:00:00.5+02:00\",\"state\":\"ONLINE\"}]}";
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText("{\"schema_version\":1,\"type\":\"resume\"}");
            assertEquals("{\"device_id\":\"\",\"payload\":{\"message\":\"subscribe first\"},\"schema_version\":1,\"type\":\"error\"}",
                    WsLab.next(ws, 5000));
            ws.sendText("{\"schema_version\":1,\"type\":\"subscribe\"}");
            assertEquals("{\"device_id\":\"\",\"payload\":{\"message\":\"authenticate first\"},\"schema_version\":1,\"type\":\"error\"}",
                    WsLab.next(ws, 5000));
            ws.sendText(WsLab.auth("nope"));
            assertEquals("{\"device_id\":\"\",\"payload\":{\"message\":\"invalid development token\"},\"schema_version\":1,\"type\":\"error\"}",
                    WsLab.next(ws, 5000));
            ws.sendText(WsLab.auth("dev-operator-token"));
            assertEquals("{\"device_id\":\"\",\"payload\":{\"operator_id\":\"dev-operator\",\"role\":\"operator\"},\"schema_version\":1,\"type\":\"authenticated\"}",
                    WsLab.next(ws, 5000));
            ws.sendText("{\"schema_version\":1,\"type\":\"subscribe\"}");
            assertEquals("{\"device_id\":\"\",\"payload\":{\"devices\":[{\"device_id\":\"vac-1\",\"display_name\":\"V\","
                    + "\"adapter_type\":\"sim\",\"capabilities\":[\"a\"],\"last_seen_at\":\"2030-01-01T00:00:00.5+02:00\","
                    + "\"state\":\"ONLINE\"}]},\"schema_version\":1,\"type\":\"snapshot\"}", WsLab.next(ws, 5000));
            ws.sendText("{\"schema_version\":1,\"type\":\"resume\",\"payload\":{\"x\":1}}");
            assertEquals("{\"device_id\":\"\",\"payload\":{\"durable_replay\":false,\"replayed\":0},\"schema_version\":1,\"type\":\"resume.complete\"}",
                    WsLab.next(ws, 5000));
            ws.sendText(WsLab.auth("bad"));
            WsLab.next(ws, 5000);
            ws.sendText(WsLab.auth("dev-viewer-token"));
            assertEquals("{\"device_id\":\"\",\"payload\":{\"operator_id\":\"dev-viewer\",\"role\":\"viewer\"},\"schema_version\":1,\"type\":\"authenticated\"}",
                    WsLab.next(ws, 5000));
            ws.sendClose(1000, "");
            RawWs.Message echo = ws.message(5000);
            assertTrue(echo.isClose());
            assertEquals(1000, echo.closeCode());
        }
        // The bearer of the snapshot GET is the session token.
        assertTrue(WsLab.stub().consoleHits().stream().anyMatch(h -> h.request().path().equals("/v1/devices")
                && "Bearer dev-operator-token".equals(h.request().headers().get("authorization"))));
    }

    @Test
    void leaseAndCommandWithWatchToTerminal() throws Exception {
        console.statuses.put("cmd-1", n -> n < 2 ? "PENDING_TRANSPORT" : n < 4 ? "DISPATCHED" : "SUCCEEDED");
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ws.sendText("{\"schema_version\":1,\"type\":\"lease.acquire\",\"device_id\":\"vac-1\",\"payload\":{\"ttl_seconds\":30.0}}");
            assertEquals("{\"device_id\":\"vac-1\",\"payload\":{\"lease\":{\"lease_id\":\"lease-1\",\"device_id\":\"vac-1\","
                    + "\"operator_id\":\"dev-operator\",\"lease_epoch\":1,\"expires_at\":\"2031-01-01T00:00:00Z\","
                    + "\"status\":\"ACTIVE\"}},\"schema_version\":1,\"type\":\"lease.changed\"}", WsLab.next(ws, 5000));
            ws.sendText(WsLab.command("vac-1"));
            String created = WsLab.next(ws, 5000);
            assertTrue(created.contains("\"status\":\"PENDING_TRANSPORT\""), created);
            String dispatched = WsLab.next(ws, 5000);
            assertTrue(dispatched.contains("\"status\":\"DISPATCHED\""), dispatched);
            String done = WsLab.next(ws, 5000);
            assertTrue(done.contains("\"status\":\"SUCCEEDED\""), done);
            assertEquals(List.of(), WsLab.drain(ws, Duration.ofSeconds(1)));
            ws.sendClose(1000, "");
        }
        HttpStubAsserts.leaseBody(WsLab.stub(), "{\"device_id\":\"vac-1\",\"ttl_seconds\":30}");
    }

    @Test
    void f28NullPayloadKeepsTheSessionOpen() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ws.sendText("{\"schema_version\":1,\"type\":\"lease.acquire\",\"device_id\":\"vac-1\",\"payload\":null}");
            assertEquals("{\"device_id\":\"vac-1\",\"payload\":{\"message\":\"device_id is required\"},\"schema_version\":1,\"type\":\"error\"}",
                    WsLab.next(ws, 5000));
            ws.sendText("{\"schema_version\":1,\"type\":\"nope\",\"device_id\":\"d\"}");
            assertEquals("{\"device_id\":\"d\",\"payload\":{\"message\":\"unsupported message type\"},\"schema_version\":1,\"type\":\"error\"}",
                    WsLab.next(ws, 5000));
            ws.sendClose(1000, "");
        }
    }

    @Test
    void emptyMessagesAreInvalidEnvelopes() throws Exception {
        String invalid = "{\"device_id\":\"\",\"payload\":{\"message\":\"invalid envelope\"},\"schema_version\":1,\"type\":\"error\"}";
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(new byte[0]);
            assertEquals(invalid, WsLab.next(ws, 5000));
            ws.sendBinary(new byte[0]);
            assertEquals(invalid, WsLab.next(ws, 5000));
            assertEquals(List.of(), WsLab.drain(ws, Duration.ofMillis(500)));
            ws.sendClose(1000, "");
            assertEquals(1000, ws.message(5000).closeCode());
        }
    }

    @Test
    void readLimitIsUtf8BytesOnTextAndBinary() throws Exception {
        String invalid = "{\"device_id\":\"\",\"payload\":{\"message\":\"invalid envelope\"},\"schema_version\":1,\"type\":\"error\"}";
        // 524288 x U+00E9 is exactly 1<<20 bytes: accepted (and an invalid envelope).
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText("é".repeat(524288));
            assertEquals(invalid, WsLab.next(ws, 10000));
            ws.sendBinary(new byte[1 << 20]);
            assertEquals(invalid, WsLab.next(ws, 10000));
            // Three fragments whose edges split a UTF-8 sequence are reassembled.
            byte[] text = "{\"schema_version\":1,\"type\":\"é\"}".getBytes(StandardCharsets.UTF_8);
            int split = new String(text, StandardCharsets.UTF_8).indexOf('é') + 1;
            ws.sendFrame(1, java.util.Arrays.copyOfRange(text, 0, split), false, 0);
            ws.sendFrame(0, java.util.Arrays.copyOfRange(text, split, split + 1), false, 0);
            ws.sendFrame(0, java.util.Arrays.copyOfRange(text, split + 1, text.length), true, 0);
            assertEquals("{\"device_id\":\"\",\"payload\":{\"message\":\"unsupported message type\"},\"schema_version\":1,\"type\":\"error\"}",
                    WsLab.next(ws, 5000));
            ws.sendClose(1000, "");
        }
        for (byte[] over : List.of("é".repeat(524288).concat("a").getBytes(StandardCharsets.UTF_8),
                ("😀".repeat(262143) + "€ab").getBytes(StandardCharsets.UTF_8))) {
            assertEquals((1 << 20) + 1, over.length);
            try (RawWs ws = RawWs.open(WsLab.port())) {
                ws.sendText(over);
                RawWs.Message close = ws.message(10000);
                assertTrue(close.isClose(), "expected close, got " + close.opcode() + " " + close.end());
                assertEquals(1009, close.closeCode());
                assertEquals("read limited at 1048577 bytes", close.closeReason());
            }
        }
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendBinary(new byte[(1 << 20) + 1]);
            RawWs.Message close = ws.message(10000);
            assertEquals(1009, close.closeCode());
            assertEquals("read limited at 1048577 bytes", close.closeReason());
        }
        try (RawWs ws = RawWs.open(WsLab.port())) {
            // Write from another thread so the 1009 is always read and asserted, whatever happens to the write.
            Thread writer = Thread.ofVirtual().start(() -> {
                try {
                    ws.sendBinary(new byte[4 << 20]);
                } catch (java.io.IOException resetWhileSending) {
                    // the server may close before the whole message is written (Go: EOF or RST)
                }
            });
            RawWs.Message close = ws.message(10000);
            assertTrue(close.isClose(), "close frame expected: " + close.end());
            assertEquals(1009, close.closeCode());
            assertEquals("read limited at 1048577 bytes", close.closeReason());
            writer.join(Duration.ofSeconds(10));
        }
    }

    /**
     * Pinned residual: Tomcat validates UTF-8 in text frames and closes with 1007 before the handler runs; Go's
     * reader does not validate, so Go answers such a frame (as an envelope with U+FFFD). Binary frames reach the
     * handler and are sanitized the Go way.
     */
    @Test
    void invalidUtf8TextIsClosed1007ByTomcat() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ConsoleSession session = WsLab.onlySession();
            ws.sendText(new byte[] {'{', '"', (byte) 0xFF, '"', ':', '1', '}'});
            RawWs.Message close = ws.message(5000);
            assertTrue(close.isClose(), "close frame expected: " + close.end());
            assertEquals(1007, close.closeCode());
            WsLab.awaitNoSessions(Duration.ofSeconds(2));
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)));
        }
    }

    /** R0-CTL-1: bodies over 1 MiB and trailing data are decoded like Go's json.Decoder (first value, no cap). */
    @Test
    void controlApiBodiesAreDecodedLikeGosDecoder() throws Exception {
        StringBuilder devices = new StringBuilder("{\"devices\":[");
        for (int i = 0; i < 5000; i++) {
            if (i > 0) {
                devices.append(',');
            }
            devices.append("{\"device_id\":\"vac-").append(i).append("\",\"display_name\":\"Vacuum ").append(i)
                    .append(" ").append("x".repeat(200)).append("\",\"adapter_type\":\"sim\",\"capabilities\":[\"a\"],")
                    .append("\"last_seen_at\":\"2030-01-01T00:00:00Z\",\"state\":\"ONLINE\"}");
        }
        devices.append("]}");
        assertTrue(devices.length() > (1 << 20));
        console.devicesBody = devices.toString();
        console.trailing = " {\"ignored\":true} garbage";
        console.payloadPad = "q".repeat((1 << 20) + 10);
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ws.sendText("{\"schema_version\":1,\"type\":\"subscribe\"}");
            String snapshot = WsLab.next(ws, 10000);
            assertTrue(snapshot.endsWith("]},\"schema_version\":1,\"type\":\"snapshot\"}"), snapshot.substring(0, Math.min(600, snapshot.length())));
            assertTrue(snapshot.contains("\"device_id\":\"vac-4999\""));
            ws.sendText(WsLab.lease("vac-1"));
            assertTrue(WsLab.next(ws, 5000).contains("\"type\":\"lease.changed\""));
            ws.sendText(WsLab.command("vac-1"));
            String created = WsLab.next(ws, 10000);
            assertTrue(created.contains("\"type\":\"command.status\"") && created.length() > (1 << 20));
            ws.sendClose(1000, "");
        }
    }

    /**
     * R1-CTL-1/2: the decoder returns as soon as the first value is complete (Content-Length over-declared, the
     * connection held open), turns invalid UTF-8 inside strings into U+FFFD, and rejects a leading BOM, as Go does.
     */
    @Test
    void controlApiBodiesFollowGosDecoderOnBytes() throws Exception {
        console.commandHoldAfterMs = 3000;
        console.devicesLatin1 = true;
        console.devicesBody = "{\"devices\":[{\"device_id\":\"vac-1\",\"display_name\":\"bad \u00ff byte\","
                + "\"adapter_type\":\"sim\",\"capabilities\":[\"a\"],\"last_seen_at\":\"2030-01-01T00:00:00Z\","
                + "\"state\":\"ONLINE\"}]}";
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ws.sendText("{\"schema_version\":1,\"type\":\"subscribe\"}");
            String snapshot = WsLab.next(ws, 5000);
            assertTrue(snapshot.contains("\"display_name\":\"bad \uFFFD byte\""), snapshot);
            long t0 = System.nanoTime();
            ws.sendText(WsLab.command("vac-1"));
            String created = WsLab.next(ws, 5000);
            assertTrue(created.contains("\"type\":\"command.status\""), created);
            assertTrue(System.nanoTime() - t0 < Duration.ofMillis(1500).toNanos(),
                    "the frame did not wait for the held connection");
            console.devicesBody = "\u00ef\u00bb\u00bf{\"devices\":[]}";
            ws.sendText("{\"schema_version\":1,\"type\":\"subscribe\"}");
            String bom = WsLab.next(ws, 5000);
            assertTrue(bom.contains("invalid character '\u00ef' looking for beginning of value"), bom);
            // encoding/json quoteChar: a backspace byte is spelled \b.
            console.devicesBody = "\b{\"devices\":[]}";
            ws.sendText("{\"schema_version\":1,\"type\":\"subscribe\"}");
            String bs = WsLab.next(ws, 5000);
            assertTrue(bs.contains("invalid character '\\\\b' looking for beginning of value"), bs);
            // A top-level literal ends only at the next byte or EOF: a body cut short after null is unexpected EOF.
            console.nullBodiesTruncated = true;
            ws.sendText(WsLab.lease("vac-1"));
            String cut = WsLab.next(ws, 5000);
            assertTrue(cut.contains("unexpected EOF") && cut.contains("\"type\":\"error\""), cut);
            ws.sendClose(1000, "");
        }
    }

    /** R0-ENC-1: a 2xx JSON null decodes to Go's zero value; the session stays open. */
    @Test
    void nullBodiesBecomeZeroValues() throws Exception {
        console.nullBodies = true;
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ws.sendText(WsLab.lease("vac-1"));
            assertEquals("{\"device_id\":\"vac-1\",\"payload\":{\"lease\":{\"lease_id\":\"\",\"device_id\":\"\","
                    + "\"operator_id\":\"\",\"lease_epoch\":0,\"expires_at\":\"0001-01-01T00:00:00Z\",\"status\":\"\"}},"
                    + "\"schema_version\":1,\"type\":\"lease.changed\"}", WsLab.next(ws, 5000));
            ws.sendText(WsLab.command("vac-1"));
            assertEquals("{\"device_id\":\"vac-1\",\"payload\":{\"command_id\":\"\",\"idempotency_key\":\"\","
                    + "\"operator_id\":\"\",\"device_id\":\"\",\"device_sequence\":0,\"lease_id\":\"\",\"lease_epoch\":0,"
                    + "\"command_type\":\"\",\"payload\":null,\"delivery_policy\":\"\",\"expires_at\":\"0001-01-01T00:00:00Z\","
                    + "\"status\":\"\",\"created_at\":\"0001-01-01T00:00:00Z\",\"updated_at\":\"0001-01-01T00:00:00Z\"},"
                    + "\"schema_version\":1,\"type\":\"command.status\"}", WsLab.next(ws, 5000));
            ws.sendText("{\"schema_version\":1,\"type\":\"resume\"}");
            assertTrue(WsLab.next(ws, 5000).contains("subscribe first"), "the session is still open");
            ws.sendClose(1000, "");
            assertEquals(1000, ws.message(5000).closeCode());
        }
    }

    /** H0: the gateway upgrades with Spring's StandardWebSocketUpgradeStrategy (the class Spring selects on Tomcat). */
    @Test
    void h0GatewayUsesTheStandardStrategy() {
        assertEquals(org.springframework.web.socket.server.standard.StandardWebSocketUpgradeStrategy.class,
                consoleSocket.strategy().getClass());
        assertEquals(consoleSocket.strategy().getClass(),
                new org.springframework.web.socket.server.support.DefaultHandshakeHandler().getRequestUpgradeStrategy()
                        .getClass());
    }

    /** H1 negative control: without OfferHidingRequest, Tomcat negotiates permessage-deflate (the hazard). */
    @Test
    void h1WithoutTheWrapperTomcatNegotiatesDeflate() throws Exception {
        ConsoleHooks.unwrappedUpgrade = true;
        try (RawWs ws = RawWs.connect(WsLab.port(), 0)) {
            RawWs.Handshake hs = ws.handshake(RawWs.standardRequest("gw.test", null, List.of(
                    "Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits")));
            assertEquals(101, hs.status());
            assertTrue(String.valueOf(hs.header("Sec-WebSocket-Extensions")).startsWith("permessage-deflate"),
                    "deflate negotiated without the wrapper: " + hs.header("Sec-WebSocket-Extensions"));
            ws.sendText(WsLab.auth("dev-operator-token"));
            RawWs.Message m = ws.message(5000);
            assertEquals(4, m.rsv() & 4, "server data frames are compressed (RSV1)");
            ws.sendClose(1000, "");
        } finally {
            ConsoleHooks.unwrappedUpgrade = false;
        }
    }

    @Test
    void handshakeNegotiatesNothingAndMatchesGoHeaders() throws Exception {
        try (RawWs ws = RawWs.connect(WsLab.port(), 0)) {
            RawWs.Handshake hs = ws.handshake(RawWs.standardRequest("gw.test", null, List.of(
                    "Sec-WebSocket-Extensions: permessage-deflate; client_max_window_bits",
                    "Sec-WebSocket-Protocol: chat, superchat")));
            assertEquals(101, hs.status());
            assertNull(hs.header("Sec-WebSocket-Extensions"));
            assertNull(hs.header("Sec-WebSocket-Protocol"));
            assertNull(hs.header("Keep-Alive"));
            assertEquals("Upgrade", hs.header("Connection"));
            assertEquals("websocket", hs.header("Upgrade"));
            assertEquals("s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", hs.header("Sec-WebSocket-Accept"));
            ws.sendText(WsLab.auth("dev-operator-token"));
            RawWs.Message m = ws.message(5000);
            assertEquals(0, m.rsv());
            // A message longer than 8192 bytes: every frame has RSV1-3 clear.
            ws.sendText("{\"schema_version\":1,\"type\":\"x\",\"device_id\":\"" + "d".repeat(20000) + "\"}");
            RawWs.Message big = ws.message(5000);
            assertEquals(0, big.rsv());
            assertTrue(big.text().length() > 20000);
            ws.sendClose(1000, "");
        }
        try (RawWs ws = RawWs.connect(WsLab.port(), 0)) {
            RawWs.Handshake hs = ws.handshake("GET /ws HTTP/1.1\r\nHost: gw.test\r\nConnection: keep-alive, UPGRADE\r\n"
                    + "Upgrade: h2c, websocket\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: " + RawWs.KEY + "\r\n\r\n");
            assertEquals(101, hs.status());
            assertEquals("Upgrade", hs.header("Connection"));
            assertNull(hs.header("Keep-Alive"));
        }
        try (RawWs ws = RawWs.connect(WsLab.port(), 0)) {
            RawWs.Handshake hs = ws.handshake("GET /healthz HTTP/1.1\r\nHost: gw.test\r\nConnection: keep-alive\r\n\r\n");
            assertEquals(200, hs.status());
            assertNull(hs.header("Keep-Alive"));
            assertFalse(String.valueOf(hs.header("Connection")).contains("keep-alive"));
        }
    }
}
