package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RawWs;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;
import tools.jackson.databind.JsonNode;

/**
 * W4. Many watchers plus lease and command pushes on one session: every send and close runs on the writer thread,
 * never overlapping and never interrupted, and the client receives exactly the expected complete messages.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = WsConcurrencyIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
class WsConcurrencyIT {

    public static class Init extends GatewayLab {
        public Init() {
            super("WsConcurrencyIT");
        }
    }

    @BeforeEach
    void ready() {
        GatewayLab.awaitReady();
        RecordingSink.install();
    }

    @Test
    void oneWriterManyProducers() throws Exception {
        WsLab.Console console = WsLab.install();
        // Command i: PENDING_TRANSPORT for (i mod 5) GETs, then DISPATCHED once, then SUCCEEDED.
        console.defaultStatus = n -> "PENDING_TRANSPORT";
        for (int i = 1; i <= 50; i++) {
            int k = i % 5;
            console.statuses.put("cmd-" + i, n -> n <= k ? "PENDING_TRANSPORT" : n == k + 1 ? "DISPATCHED" : "SUCCEEDED");
        }
        // 32 KiB command frames and a 16 KiB client receive buffer: the transport pushes back, so sends are still in
        // flight while watchers and the read loop keep producing.
        // Every watcher that stops because its push failed (W4 must have none).
        List<ConsoleSession.WatchDrop> watcherDrops = Collections.synchronizedList(new ArrayList<>());
        ConsoleHooks.onWatcherDrop = watcherDrops::add;
        try {
            console.payloadPad = "p".repeat(32 * 1024);
            ConsoleSession session;
            try (RawWs ws = RawWs.open(WsLab.port(), 16 * 1024)) {
                ws.sendText(WsLab.auth("dev-operator-token"));
                WsLab.next(ws, 5000);
                session = WsLab.onlySession();
                Thread sender = Thread.ofVirtual().start(() -> {
                    try {
                        for (int i = 0; i < 200; i++) {
                            // Pace the requests so producers never overflow the 64-slot queue (W4 fails on overflow).
                            while (session.outbound().reliableSize() > 8) {
                                Thread.sleep(1);
                            }
                            ws.sendText(i % 4 == 0 ? WsLab.command("vac-1") : WsLab.lease("vac-1"));
                        }
                    } catch (Exception failure) {
                        throw new IllegalStateException(failure);
                    }
                });
                Map<String, Integer> byType = new HashMap<>();
                int received = 0;
                long deadline = System.nanoTime() + Duration.ofSeconds(60).toNanos();
                while (received < 300 && System.nanoTime() < deadline) {
                    RawWs.Message m = ws.message(10_000);
                    assertEquals(1, m.opcode(), "data message expected, got " + m.end()
                            + (m.isClose() ? " close " + m.closeCode() : ""));
                    assertEquals(0, m.rsv());
                    JsonNode node = GoJson.mapper().readTree(m.text());
                    String type = node.get("type").asString();
                    String key = type.equals("command.status") ? type + ":" + node.get("payload").get("status").asString() : type;
                    byType.merge(key, 1, Integer::sum);
                    received++;
                }
                sender.join();
                assertEquals(List.of(), WsLab.drain(ws, Duration.ofSeconds(1)), "nothing after the expected 300");
                assertEquals(300, received);
                assertEquals(Map.of("lease.changed", 150, "command.status:PENDING_TRANSPORT", 50,
                        "command.status:DISPATCHED", 50, "command.status:SUCCEEDED", 50), byType);
                // No overflow: no strict push failed (that closes with 1013), no quiet or watcher push was lost (the
                // exact accounting above), and no watcher stopped on a failed push.
                assertTrue(session.open(), "no close");
                assertEquals(List.of(), List.copyOf(watcherDrops), "no overflow: no watcher push was dropped");
                assertEquals(List.of(), RecordingSink.allViolations());
                assertEquals(0, session.writer().interruptsCleared());
                RecordingSink sink = (RecordingSink) session.sink();
                assertTrue(sink.pendingOnReturn.get() > 0,
                        "precondition: some send was still in flight when sendAsync returned");
                ws.sendClose(1000, "");
                assertEquals(1000, ws.message(5000).closeCode());
            }
            WsLab.awaitNoSessions(Duration.ofSeconds(5));
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)), "session threads ended");
            assertEquals(List.of(), List.copyOf(watcherDrops), "no overflow: no watcher push was dropped");
            assertEquals(List.of(), RecordingSink.allViolations());
        } finally {
            ConsoleHooks.onWatcherDrop = null;
        }
    }
}
