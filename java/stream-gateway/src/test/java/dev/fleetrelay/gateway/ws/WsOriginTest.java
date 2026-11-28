package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.GatewayEnvironment;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RawWs;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;
import tools.jackson.databind.JsonNode;

/**
 * W5: every {@code origingen} row (Go's {@code websocket.Accept} with {@code OriginPatterns} from WS_ORIGINS, run
 * through the mux exactly as main.go) replayed byte for byte against the gateway. Exact: the decision, the status
 * code and the body. Headers (Date excluded) compare by case-insensitive name and exact value against a closed
 * allowlist: Tomcat adds exactly {@code Connection: close} on 400 responses and on the HTTP/1.0 row, writes
 * {@code HTTP/1.1} on that row, and never writes a reason phrase. Also the RSV1 row (A2) and the read-limit rows.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = WsOriginTest.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
class WsOriginTest {

    public static class Init extends GatewayLab {
        public Init() {
            super("WsOriginTest");
        }
    }

    /** Rows Tomcat answers itself (P2-7.md residual): request-line host inconsistent with the Host header. */
    static final java.util.Set<String> TOMCAT_INCONSISTENT_HOST = java.util.Set.of("X12", "X13");

    static final String GO_RSV1 = "received header with unexpected rsv bits set: true:false:false";
    static final String TOMCAT_RSV1 =
            "The client frame set the reserved bits to [4] for a message with opCode [1] which was not supported by this endpoint";

    @BeforeEach
    void ready() {
        GatewayLab.awaitReady();
        WsLab.install();
    }

    @Test
    void httpRowsMatchGo() throws Exception {
        GoConfig lab = GatewayEnvironment.config();
        int rows = 0;
        try {
            for (JsonNode row : GoFixtures.rows("origin.jsonl")) {
                if (!GoFixtures.str(row, "kind").equals("http")) {
                    continue;
                }
                rows++;
                String id = GoFixtures.str(row, "id");
                GatewayEnvironment.use(GoConfig.of(Map.of("WS_ORIGINS", GoFixtures.str(row, "origins"))));
                RawWs.Handshake java;
                try (RawWs ws = RawWs.connect(WsLab.port(), 0)) {
                    java = ws.handshake(GoFixtures.hex(row, "request_hex"));
                }
                int status = row.get("status").asInt();
                String goLine = GoFixtures.str(row, "status_line");
                if (TOMCAT_INCONSISTENT_HOST.contains(id)) {
                    // W5 residual: Tomcat 11 rejects an absolute-form target whose host differs from the Host header
                    // in the HTTP processor, before any servlet (Go serves it with r.Host = the target's host).
                    assertEquals(400, java.status(), id + " Tomcat's inconsistent-host 400 (Go: " + goLine + ")");
                    continue;
                }
                assertEquals(status, java.status(), id + " status: " + goLine);
                assertTrue(java.statusLine().equals("HTTP/1.1 " + status + " ")
                        || java.statusLine().equals("HTTP/1.1 " + status), id + " allowance (c): " + java.statusLine());
                assertEquals(GoFixtures.str(row, "body_hex"), HexFormat.of().formatHex(java.body()), id + " body");
                List<String> goHeaders = new ArrayList<>();
                for (JsonNode h : row.get("headers")) {
                    String name = h.get(0).asString().toLowerCase(Locale.ROOT);
                    if (!name.equals("date")) {
                        goHeaders.add(name + ": " + h.get(1).asString());
                    }
                }
                List<String> javaHeaders = new ArrayList<>();
                for (String[] h : java.headers()) {
                    String name = h[0].toLowerCase(Locale.ROOT);
                    if (!name.equals("date")) {
                        javaHeaders.add(name + ": " + h[1]);
                    }
                }
                boolean allowClose = status == 400 || goLine.startsWith("HTTP/1.0");
                if (allowClose) {
                    assertTrue(javaHeaders.remove("connection: close"),
                            id + " allowance (a)/(b): Tomcat adds exactly Connection: close: " + javaHeaders);
                }
                goHeaders.sort(null);
                javaHeaders.sort(null);
                assertEquals(goHeaders, javaHeaders, id + " headers");
            }
        } finally {
            GatewayEnvironment.use(lab);
        }
        assertEquals(100, rows, "every http row of origin.jsonl is replayed");
    }

    @Test
    void rsv1FrameClosesWithGosCode() throws Exception {
        JsonNode row = GoFixtures.rows("origin.jsonl").stream()
                .filter(r -> GoFixtures.str(r, "kind").equals("rsv1")).findFirst().orElseThrow();
        assertEquals(1002, row.get("close_code").asInt());
        assertEquals(GO_RSV1, GoFixtures.text(row, "close_reason_hex"));
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ConsoleSession session = WsLab.onlySession();
            ws.sendFrame(1, "hello".getBytes(StandardCharsets.UTF_8), true, 4);
            RawWs.Message close = ws.message(5000);
            assertTrue(close.isClose(), "close frame expected: " + close.end());
            assertEquals(row.get("close_code").asInt(), close.closeCode());
            assertEquals(TOMCAT_RSV1, close.closeReason());
            WsLab.awaitNoSessions(Duration.ofSeconds(1));
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)));
        }
    }

    @Test
    void readLimitRowsMatchGo() throws Exception {
        for (JsonNode row : GoFixtures.rows("origin.jsonl")) {
            if (!GoFixtures.str(row, "kind").equals("limit")) {
                continue;
            }
            String id = GoFixtures.str(row, "id");
            String[] detail = GoFixtures.str(row, "detail").split(" ");
            int length = Integer.parseInt(detail[1]);
            byte[] unit = HexFormat.of().parseHex(detail[2]);
            byte[] message = new byte[length];
            for (int i = 0; i < length; i++) {
                message[i] = unit[i % unit.length];
            }
            int goCode = row.get("close_code").asInt();
            try (RawWs ws = RawWs.open(WsLab.port())) {
                ws.sendFrame(detail[0].equals("text") ? 1 : 2, message, true, 0);
                RawWs.Message m = ws.message(10_000);
                if (goCode == 0) {
                    assertEquals(1, m.opcode(), id + " accepted: Java answers the message");
                } else {
                    assertTrue(m.isClose(), id);
                    assertEquals(goCode, m.closeCode(), id);
                    assertEquals(GoFixtures.text(row, "close_reason_hex"), m.closeReason(), id);
                }
            }
        }
    }
}
