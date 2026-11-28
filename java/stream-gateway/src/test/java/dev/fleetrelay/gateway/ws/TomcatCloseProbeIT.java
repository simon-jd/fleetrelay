package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RawWs;
import jakarta.websocket.Session;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * Tomcat 11 close facts the writer relies on (design 4.6). g1 (stuck send at the deadline: EOF, no close frame)
 * and g2 (idle 1013 frame) are WsBackpressureIT b and a. Here: g3 the abnormal close-send bound, g4 a client close
 * while the writer is stuck, g5 an idle abort writes no byte, g6 an Integer timeout is ignored, g7 an interrupt
 * before a blocking send gives 1001.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = TomcatCloseProbeIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
class TomcatCloseProbeIT {

    public static class Init extends GatewayLab {
        public Init() {
            super("TomcatCloseProbeIT");
        }
    }

    WsLab.Console console;

    @BeforeEach
    void ready() {
        GatewayLab.awaitReady();
        console = WsLab.install();
    }

    @AfterEach
    void hooks() {
        ConsoleHooks.reset();
    }

    /** A session whose writer is stuck in a send to a client that stopped reading. */
    private ConsoleSession stuck(RawWs ws) throws Exception {
        ws.sendText(WsLab.auth("dev-operator-token"));
        WsLab.next(ws, 5000);
        ConsoleSession session = WsLab.onlySession();
        console.payloadPad = "z".repeat(256 * 1024);
        for (int i = 0; i < 8; i++) {
            ws.sendText(WsLab.command("vac-1"));
        }
        GatewayLab.waitUntil(Duration.ofSeconds(10), () -> session.outbound().reliableSize() > 0,
                "frames queue behind a stuck send");
        return session;
    }

    @Test
    void g4_clientCloseWhileTheWriterIsStuckEndsTheSession() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ConsoleSession session = stuck(ws);
            long t0 = System.nanoTime();
            ws.sendClose(1000, "client bye");
            WsLab.awaitNoSessions(Duration.ofSeconds(6));
            assertTrue(System.nanoTime() - t0 < Duration.ofSeconds(6).toNanos());
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)));
        }
    }

    @Test
    void g5_idleAbortWritesNoByte() throws Exception {
        AtomicReference<ConsoleSession> ref = new AtomicReference<>();
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = WsLab.onlySession();
            ref.set(session);
            session.fault(new IllegalStateException("probe g5"));
            RawWs.Read r = ws.read(5000);
            assertTrue(r.frame() == null && r.partial() == 0, "no byte: " + r);
            assertTrue(r.eof() || r.reset());
        }
        WsLab.awaitNoSessions(Duration.ofSeconds(3));
        assertTrue(WsLab.threadsEnded(ref.get(), Duration.ofSeconds(1)));
    }

    @Test
    void g3_abnormalCloseSendTimeoutBoundsTheClose() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ConsoleSession session = stuck(ws);
            Session nativeSession = nativeSession(session);
            nativeSession.getUserProperties().put(SessionSink.ABNORMAL_SESSION_CLOSE_SEND_TIMEOUT, 2000L);
            // Not the writer: this probes Tomcat directly, on a session the test then discards.
            long t0 = System.nanoTime();
            Thread closer = Thread.ofVirtual().start(() -> {
                try {
                    nativeSession.close(new jakarta.websocket.CloseReason(
                            jakarta.websocket.CloseReason.CloseCodes.TRY_AGAIN_LATER, "probe"));
                } catch (Exception ignored) {
                    // the socket may already be gone
                }
            });
            closer.join(Duration.ofSeconds(5));
            assertTrue(!closer.isAlive() && System.nanoTime() - t0 < Duration.ofSeconds(3).toNanos(),
                    "close returned within the bound");
            WsLab.awaitNoSessions(Duration.ofSeconds(6));
        }
    }

    /**
     * g8 (R1-CON-2): a fault while a multi-part message (sent in 8 KiB parts) is still in flight to a client that
     * keeps draining it ends in EOF with no close frame of any code (Go: CloseNow). Between two parts the message
     * lock is briefly free; the zero blocking timeout fails a close write there too. The 8 MiB message drains for
     * about a second, so the abort runs with the send pending; the test asserts that. The earlier abort (a 1 ms
     * close-send timeout) also passed this gate in 20 runs, so it does not reproduce the between-parts 1011.
     */
    @Test
    void g8_faultWhileAMultiPartMessageIsInFlightWritesNoCloseFrame() throws Exception {
        console.payloadPad = "m".repeat(8 << 20);
        for (int run = 0; run < 20; run++) {
            try (RawWs ws = RawWs.open(WsLab.port(), 8192)) {
                ws.sendText(WsLab.auth("dev-operator-token"));
                WsLab.next(ws, 5000);
                ConsoleSession session = WsLab.onlySession();
                ws.sendText(WsLab.command("vac-1"));
                java.util.List<RawWs.Read> reads = java.util.Collections.synchronizedList(new java.util.ArrayList<>());
                Thread reader = Thread.ofVirtual().start(() -> {
                    try {
                        while (true) {
                            RawWs.Read r = ws.read(10_000);
                            reads.add(r);
                            if (r.frame() == null) {
                                return;
                            }
                            java.util.concurrent.locks.LockSupport.parkNanos(500_000);
                        }
                    } catch (Exception ignored) {
                        // the socket was closed
                    }
                });
                GatewayLab.waitUntil(Duration.ofSeconds(10), () -> reads.size() > 20, "the big message is draining");
                session.fault(new IllegalStateException("probe g8"));
                WsLab.awaitNoSessions(Duration.ofSeconds(3));
                assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)));
                reader.join(Duration.ofSeconds(15));
                assertEquals(1, session.writer().abortsWithSendInFlight(), "run " + run + ": aborted mid-message");
                RawWs.Read last = reads.get(reads.size() - 1);
                for (RawWs.Read r : reads) {
                    if (r.frame() != null) {
                        assertTrue(r.frame().opcode() != 8, "run " + run + ": close frame "
                                + r.frame().closeCode() + " after a fault (Go: CloseNow, no frame)");
                    }
                }
                assertTrue(last.eof() || last.reset(), "run " + run + ": " + last);
            }
        }
    }

    @Test
    void g6_integerTimeoutIsIgnoredAndLongIsHonoured() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = WsLab.onlySession();
            Session nativeSession = nativeSession(session);
            assertEquals(5000L, blockingTimeout(nativeSession));
            nativeSession.getUserProperties().put(SessionSink.BLOCKING_SEND_TIMEOUT, Integer.valueOf(-1));
            assertEquals(20000L, blockingTimeout(nativeSession), "an Integer falls back to Tomcat's default");
            nativeSession.getUserProperties().put(SessionSink.BLOCKING_SEND_TIMEOUT, Long.valueOf(-1));
            assertEquals(-1L, blockingTimeout(nativeSession));
            ws.sendClose(1000, "");
        }
    }

    @Test
    void g7_interruptBeforeABlockingSendGives1001() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            Session nativeSession = nativeSession(WsLab.onlySession());
            Thread t = Thread.ofVirtual().start(() -> {
                Thread.currentThread().interrupt();
                try {
                    nativeSession.getBasicRemote().sendText("x");
                } catch (Exception expected) {
                    // Tomcat closes the session with 1001
                }
            });
            t.join(Duration.ofSeconds(5));
            RawWs.Message m = ws.message(5000);
            assertTrue(m.isClose(), "close frame expected: " + m.end());
            assertEquals(1001, m.closeCode());
        }
    }

    static Session nativeSession(ConsoleSession session) throws Exception {
        SessionSink sink = session.sink();
        if (sink instanceof RecordingSink recording) {
            sink = recording.inner;
        }
        Field f = SessionSink.Tomcat.class.getDeclaredField("session");
        f.setAccessible(true);
        return (Session) f.get(sink);
    }

    /** Tomcat's effective blocking send timeout ({@code WsRemoteEndpointImplBase.getBlockingSendTimeout}). */
    static long blockingTimeout(Session session) throws Exception {
        Object remote = session.getBasicRemote();
        Field base = null;
        for (Class<?> c = remote.getClass(); c != null && base == null; c = c.getSuperclass()) {
            for (Field f : c.getDeclaredFields()) {
                if (f.getName().equals("base")) {
                    base = f;
                }
            }
        }
        base.setAccessible(true);
        Object impl = base.get(remote);
        Method m = null;
        for (Class<?> c = impl.getClass(); c != null && m == null; c = c.getSuperclass()) {
            for (Method candidate : c.getDeclaredMethods()) {
                if (candidate.getName().equals("getBlockingSendTimeout") && candidate.getParameterCount() == 0) {
                    m = candidate;
                }
            }
        }
        m.setAccessible(true);
        return ((Number) m.invoke(impl)).longValue();
    }
}
