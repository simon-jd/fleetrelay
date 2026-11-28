package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RawWs;
import dev.fleetrelay.runtime.Ctx;
import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * Session lifecycle (V2-2) and handler faults (V3-3). Client close, abrupt drop, a failed send and a fault all end
 * the writer and every watcher within 1 s and stop control-api traffic; a fault ends in EOF with no close frame
 * (Go: panic, deferred CloseNow), never Spring's 1011.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = WsLifecycleIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(300)
class WsLifecycleIT {

    public static class Init extends GatewayLab {
        public Init() {
            super("WsLifecycleIT");
        }
    }

    WsLab.Console console;

    @BeforeEach
    void ready() {
        GatewayLab.awaitReady();
        console = WsLab.install();
        RecordingSink.install();
    }

    @AfterEach
    void hooks() {
        ConsoleHooks.reset();
        assertEquals(List.of(), RecordingSink.allViolations());
    }

    private record Watching(RawWs ws, ConsoleSession session, List<String> ids) {}

    private Watching watching(int sinkFailAt) throws Exception {
        RecordingSink.install();
        RawWs ws = RawWs.open(WsLab.port());
        ws.sendText(WsLab.auth("dev-operator-token"));
        WsLab.next(ws, 5000);
        ConsoleSession session = WsLab.onlySession();
        int before = console.commands.get();
        for (int i = 0; i < 3; i++) {
            ws.sendText(WsLab.command("vac-1"));
        }
        List<String> ids = List.of("cmd-" + (before + 1), "cmd-" + (before + 2), "cmd-" + (before + 3));
        GatewayLab.waitUntil(Duration.ofSeconds(5), () -> console.getsFor(ids.get(2)) > 0, "watchers polling");
        if (sinkFailAt > 0) {
            for (int i = 0; i < 3; i++) {
                WsLab.next(ws, 5000);
            }
            RecordingSink sink = (RecordingSink) session.sink();
            sink.failSendAt = sink.sends.get() + 1;
            ws.sendText("{\"schema_version\":1,\"type\":\"nope\"}");
        }
        return new Watching(ws, session, ids);
    }

    private void assertQuiet(Watching w) throws Exception {
        WsLab.awaitNoSessions(Duration.ofSeconds(3));
        assertTrue(WsLab.threadsEnded(w.session, Duration.ofSeconds(1)), "writer and watchers ended");
        long[] gets = w.ids.stream().mapToLong(console::getsFor).toArray();
        Thread.sleep(1000);
        assertTrue(java.util.Arrays.equals(gets, w.ids.stream().mapToLong(console::getsFor).toArray()),
                "no GET after the session ended");
        assertTrue(w.session.ctx().isDone());
    }

    @Test
    void clientCloseDuringAWatch() throws Exception {
        for (int run = 0; run < 10; run++) {
            Watching w = watching(0);
            w.ws.sendClose(1000, "");
            RawWs.Message m;
            do {
                m = w.ws.message(5000);
            } while (m.opcode() == 1);
            assertTrue(m.isClose());
            assertEquals(1000, m.closeCode());
            w.ws.close();
            assertQuiet(w);
        }
    }

    @Test
    void abruptDropDuringAWatch() throws Exception {
        for (int run = 0; run < 10; run++) {
            Watching w = watching(0);
            w.ws.reset();
            assertQuiet(w);
        }
    }

    @Test
    void injectedSendFailureEndsWithEofAndNoCloseFrame() throws Exception {
        for (int run = 0; run < 10; run++) {
            Watching w = watching(1);
            RawWs.Read r;
            do {
                r = w.ws.read(5000);
            } while (r.frame() != null && r.frame().opcode() == 1);
            assertTrue(r.frame() == null, "no close frame of any code: " + r.frame());
            assertTrue(r.eof() || r.reset(), "EOF after an injected send failure: " + r);
            w.ws.close();
            assertQuiet(w);
        }
    }

    /**
     * The design names FreezingTcpProxy; the console stub's held response does the same job here: the watcher GET
     * is in flight when the client closes, and the stub sees the gateway drop it.
     */
    @Test
    void inFlightGetIsAbortedOnClientClose() throws Exception {
        console.getDelayMs = 10_000;
        for (int run = 0; run < 10; run++) {
            int before = WsLab.stub().consoleHeldEof.get();
            Watching w = watching(0);
            Thread.sleep(300);
            w.ws.sendClose(1000, "");
            w.ws.close();
            assertQuiet(w);
            GatewayLab.waitUntil(Duration.ofSeconds(2), () -> WsLab.stub().consoleHeldEof.get() > before,
                    "the held GET saw the client disconnect");
        }
    }

    @Test
    void faultInARequestEndsWithEofNotSpring1011() throws Exception {
        faultInARequest(false);
    }

    /** The binary-frame guard: a fault while handling a binary message also ends in EOF, never 1011. */
    @Test
    void faultInABinaryRequestEndsWithEofNotSpring1011() throws Exception {
        faultInARequest(true);
    }

    private void faultInARequest(boolean binary) throws Exception {
        ConsoleControl real = ConsoleControl.of(new dev.fleetrelay.gateway.connect.ControlClient(
                "http://127.0.0.1:" + WsLab.stub().port(), "dev-internal-only", "dev-operator-token"));
        ConsoleHooks.control = new ConsoleControl() {
            @Override
            public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
                throw new IllegalStateException("injected fault");
            }

            @Override
            public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
                return real.get(ctx, path, bearerToken, type);
            }
        };
        RecordingSink.install();
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = WsLab.onlySession();
            if (binary) {
                ws.sendBinary(WsLab.command("vac-1").getBytes(java.nio.charset.StandardCharsets.UTF_8));
            } else {
                ws.sendText(WsLab.command("vac-1"));
            }
            RawWs.Read r = ws.read(5000);
            assertTrue(r.frame() == null, "no frame (no 1011): " + r.frame());
            assertTrue(r.eof() || r.reset());
            WsLab.awaitNoSessions(Duration.ofSeconds(3));
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)));
            RecordingSink sink = (RecordingSink) session.sink();
            assertFalse(sink.closes.isEmpty());
            for (String close : sink.closes) {
                assertTrue(close.startsWith("ws-writer-"), close);
            }
        }
    }

    @Test
    void faultInAfterConnectionEstablished() throws Exception {
        java.util.concurrent.atomic.AtomicReference<ConsoleSession> captured =
                new java.util.concurrent.atomic.AtomicReference<>();
        ConsoleHooks.afterEstablished = session -> {
            captured.set(session);
            throw new IllegalStateException("injected fault after established");
        };
        try (RawWs ws = RawWs.open(WsLab.port())) {
            RawWs.Read r = ws.read(5000);
            assertTrue(r.frame() == null, "no frame (no 1011): " + r.frame());
            assertTrue(r.eof() || r.reset());
        }
        WsLab.awaitNoSessions(Duration.ofSeconds(3));
        ConsoleSession session = captured.get();
        assertTrue(session != null);
        assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)), "writer and watchers ended");
        RecordingSink sink = (RecordingSink) session.sink();
        assertFalse(sink.closes.isEmpty());
        for (String close : sink.closes) {
            assertTrue(close.startsWith("ws-writer-"), close);
        }
    }
}
