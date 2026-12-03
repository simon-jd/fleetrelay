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
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;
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
 * before a blocking send gives 1001, g8 a fault during a multi-part message writes no close frame, g9 the same
 * probe while the writer's send still holds Tomcat's remote, g10 a blocking send in that state throws and sends
 * no close.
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

    /**
     * The authenticated frame is an async send. Tomcat sets the remote to {@code TEXT_FULL_WRITING} before the bytes
     * are readable and back to {@code OPEN} only in the write's completion handler, so the client can already have
     * read that frame while {@code sendText} still throws {@code IllegalStateException} from {@code textStart}. The
     * test catches that and Tomcat never reaches the interrupt path that closes with 1001. Park the writer on its
     * poll hook, which {@code SessionWriter.loop} reaches only after {@code awaitSend} has returned, and probe that
     * connection's session.
     */
    @Test
    void g7_interruptBeforeABlockingSendGives1001() throws Exception {
        Set<String> before = new HashSet<>(ConsoleHooks.live().keySet());
        try (RawWs ws = RawWs.open(WsLab.port())) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = sessionOpened(before);
            try (IdleHold idle = new IdleHold(session)) {
                idle.awaitParked();
                probeInterrupt(session, ws);
            }
        }
    }

    /**
     * The window g7 lost, held open on every run. One command frame is larger than the client socket buffer, and
     * this test does not read it until the remote is {@code TEXT_FULL_WRITING}. The guarded probe is already waiting
     * on the idle gate: for 300 ms it must not run, and the remote must stay {@code TEXT_FULL_WRITING}. Only then
     * does the client drain the in-flight data. The probe runs once the writer parks, and it still requires 1001.
     */
    @Test
    void g9_interruptWhileTheWriterHoldsTheRemoteGives1001() throws Exception {
        console.payloadPad = "z".repeat(8 << 20);
        Set<String> before = new HashSet<>(ConsoleHooks.live().keySet());
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ConsoleSession session = openHeld(ws, before);
            probeOnceTheWriterParks(session, ws);
        }
    }

    /**
     * The failure g7 used to hit, opened on every run. While the writer's send holds the remote in
     * {@code TEXT_FULL_WRITING} and the client has not read it, an interrupt and a blocking {@code sendText} throw
     * {@code IllegalStateException} and write nothing. After that data is drained, one read is the original
     * signature: no frame, no EOF, no reset, timeout. That timeout reproduces the failure. It is not a pass for the
     * 1001 probe. The session is still open. A second command holds the remote again; the idle gate then lets the
     * same guarded probe require 1001.
     */
    @Test
    void g10_aBlockingSendWhileTheWriterHoldsTheRemoteThrowsAndSendsNoClose() throws Exception {
        console.payloadPad = "z".repeat(8 << 20);
        Set<String> before = new HashSet<>(ConsoleHooks.live().keySet());
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ConsoleSession session = openHeld(ws, before);
            Session nativeSession = nativeSession(session);
            Throwable rejected = sendTextWhileHeld(nativeSession);
            assertTrue(rejected instanceof IllegalStateException, "expected IllegalStateException, got " + rejected);
            assertTrue(rejected.getMessage() != null && rejected.getMessage().contains("TEXT_FULL_WRITING"),
                    "exception message: " + rejected.getMessage());
            RawWs.Message data = ws.message(15_000);
            assertEquals(1, data.opcode(), "draining the in-flight send: " + data.end());
            RawWs.Read quiet = ws.read(3_000);
            assertTrue(quiet.frame() == null && !quiet.eof() && !quiet.reset() && quiet.timeout()
                            && quiet.partial() == 0 && quiet.declared() == -1,
                    "original failure signature: " + quiet);
            assertTrue(ConsoleHooks.live().get(session.id()) == session, "unguarded send closed the session");
            ws.sendText(WsLab.command("vac-1"));
            awaitTextFullWriting(nativeSession);
            probeOnceTheWriterParks(session, ws);
        }
    }

    /**
     * Authenticate, then one padded command, and do not read it until Tomcat's remote is {@code TEXT_FULL_WRITING}.
     * {@code before} is the live-session ids captured before this connection was opened.
     */
    private ConsoleSession openHeld(RawWs ws, Set<String> before) throws Exception {
        ws.sendText(WsLab.auth("dev-operator-token"));
        WsLab.next(ws, 5000);
        ConsoleSession session = sessionOpened(before);
        GatewayLab.waitUntil(Duration.ofSeconds(5), () -> session.writer().lastSendDoneNanos() != 0,
                "authenticated frame sent");
        ws.sendText(WsLab.command("vac-1"));
        awaitTextFullWriting(nativeSession(session));
        return session;
    }

    /** Waits until {@code remoteState} is {@code TEXT_FULL_WRITING}. The client must not be reading. */
    private static void awaitTextFullWriting(Session nativeSession) throws Exception {
        String last = "";
        long deadline = System.nanoTime() + Duration.ofSeconds(10).toNanos();
        boolean held = false;
        while (System.nanoTime() < deadline) {
            try {
                last = remoteState(nativeSession);
                if ("TEXT_FULL_WRITING".equals(last)) {
                    held = true;
                    break;
                }
            } catch (Exception e) {
                last = e.getClass().getSimpleName() + ": " + e.getMessage();
            }
            Thread.sleep(20);
        }
        assertTrue(held, "writer send holds Tomcat's remote, last=" + last);
    }

    /**
     * Interrupt, then one blocking {@code sendText}, while the caller still has not read the in-flight message.
     * Returns the exception {@code sendText} threw, or null when it returned.
     */
    private static Throwable sendTextWhileHeld(Session nativeSession) throws InterruptedException {
        AtomicReference<Throwable> thrown = new AtomicReference<>();
        Thread t = Thread.ofVirtual().start(() -> {
            Thread.currentThread().interrupt();
            try {
                nativeSession.getBasicRemote().sendText("x");
            } catch (Exception caught) {
                thrown.set(caught);
            }
        });
        assertTrue(t.join(Duration.ofSeconds(6)), "unguarded probe did not return");
        return thrown.get();
    }

    /** The session registered for the connection opened after {@code before} was captured. */
    private static ConsoleSession sessionOpened(Set<String> before) {
        ConsoleSession found = null;
        for (Map.Entry<String, ConsoleSession> entry : ConsoleHooks.live().entrySet()) {
            if (before.contains(entry.getKey())) {
                continue;
            }
            if (found != null) {
                throw new AssertionError("more than one new console session");
            }
            found = entry.getValue();
        }
        if (found == null) {
            throw new AssertionError("this connection's session was not registered, live=" + ConsoleHooks.live().size());
        }
        return found;
    }

    /**
     * Parks {@code session}'s writer on the poll hook once the authenticated frame has been sent and the outbound
     * queue is empty, so the writer cannot start another Tomcat send under the probe.
     *
     * <p>The hook's position is what guarantees the previous send has completed. {@code SessionWriter.loop} calls
     * {@code ConsoleHooks.beforeWriterPoll} only after {@code awaitSend} has returned, and {@code awaitSend} returns
     * only after {@code pending.get} completes. That completion runs after Tomcat has returned the remote to
     * {@code OPEN} and released the message semaphore. {@code lastSendDoneNanos() != 0} does not mean the in-flight
     * send has finished: it is set when the authenticated frame completes, and it only keeps the hook from parking
     * before that first send. A queue that still holds frames is not parked: the hook returns and the writer sends
     * them.
     */
    private static final class IdleHold implements AutoCloseable {
        private final ConsoleSession session;
        private final AtomicBoolean hold = new AtomicBoolean(true);
        private final AtomicBoolean parked = new AtomicBoolean();

        IdleHold(ConsoleSession session) {
            this.session = session;
            ConsoleHooks.beforeWriterPoll = candidate -> {
                if (candidate != session) {
                    return;
                }
                while (hold.get()) {
                    if (candidate.outbound().reliableSize() > 0 || candidate.writer().lastSendDoneNanos() == 0) {
                        parked.set(false);
                        return;
                    }
                    parked.set(true);
                    LockSupport.parkNanos(1_000_000L);
                }
                parked.set(false);
            };
        }

        void awaitParked() {
            GatewayLab.waitUntil(Duration.ofSeconds(8), parked::get, "writer idle before the interrupt probe");
        }

        @Override
        public void close() {
            hold.set(false);
            Thread writer = session.writerThread();
            if (writer != null) {
                LockSupport.unpark(writer);
            }
            ConsoleHooks.beforeWriterPoll = null;
        }
    }

    /**
     * Interrupt this thread, then one blocking send. The caller has already waited until the remote is open.
     * Tomcat's close write uses the abnormal close-send timeout (5 s, set by the writer) and runs on this thread
     * before it returns.
     */
    private static void guardedSend(Session nativeSession) {
        Thread.currentThread().interrupt();
        try {
            nativeSession.getBasicRemote().sendText("x");
        } catch (Exception expected) {
            // Tomcat closes the session with 1001 when the remote was OPEN
        }
    }

    /**
     * Arms the guarded probe while the remote is still {@code TEXT_FULL_WRITING} and the client has not read the
     * in-flight message. The probe must not run during the next 300 ms. The client then drains that message, and
     * the probe, which waited for the idle park, must produce a 1001 close. The close-frame wait starts when the
     * send starts and is at most 12 s; the join is at most 6 s.
     */
    private static void probeOnceTheWriterParks(ConsoleSession session, RawWs ws) throws Exception {
        Session nativeSession = nativeSession(session);
        try (IdleHold idle = new IdleHold(session)) {
            AtomicBoolean entered = new AtomicBoolean();
            AtomicBoolean fired = new AtomicBoolean();
            AtomicLong started = new AtomicLong();
            Thread t = Thread.ofVirtual().start(() -> {
                entered.set(true);
                idle.awaitParked();
                fired.set(true);
                long now = System.nanoTime();
                started.set(now == 0L ? 1L : now);
                guardedSend(nativeSession);
            });
            GatewayLab.waitUntil(Duration.ofSeconds(2), entered::get, "guarded probe thread started");
            long until = System.nanoTime() + Duration.ofMillis(300).toNanos();
            while (true) {
                assertTrue(!fired.get(), "guarded probe ran while the remote was still TEXT_FULL_WRITING");
                assertEquals("TEXT_FULL_WRITING", remoteState(nativeSession));
                if (System.nanoTime() >= until) {
                    break;
                }
                Thread.sleep(20);
            }
            RawWs.Message data = ws.message(15_000);
            assertEquals(1, data.opcode(), "draining the in-flight send: " + data.end());
            assertTrue(t.join(Duration.ofSeconds(6)), "probe thread still inside Tomcat's close write");
            long t0 = started.get();
            assertTrue(fired.get() && t0 != 0, "guarded probe did not send");
            require1001(t0, ws);
        }
    }

    /**
     * Interrupt, then one blocking send. Tomcat's close write uses the abnormal close-send timeout (5 s, set by the
     * writer) and runs on this thread before it returns, so the join covers that bound and the read uses whatever
     * remains of 12 s.
     */
    private static void probeInterrupt(ConsoleSession session, RawWs ws) throws Exception {
        Session nativeSession = nativeSession(session);
        long t0 = System.nanoTime();
        Thread t = Thread.ofVirtual().start(() -> guardedSend(nativeSession));
        assertTrue(t.join(Duration.ofSeconds(6)), "probe thread still inside Tomcat's close write");
        require1001(t0, ws);
    }

    private static void require1001(long t0, RawWs ws) throws Exception {
        long leftMs = TimeUnit.NANOSECONDS.toMillis(Duration.ofSeconds(12).toNanos() - (System.nanoTime() - t0));
        assertTrue(leftMs > 0, "close-frame budget spent in the probe thread");
        RawWs.Message m = ws.message((int) Math.min(leftMs, 10_000));
        assertTrue(m.isClose(), "close frame expected: " + m.end());
        assertEquals(1001, m.closeCode());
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
        Object impl = remoteBase(session);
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

    /** {@code WsRemoteEndpointImplBase.StateMachine}'s state name ({@code OPEN}, {@code TEXT_FULL_WRITING}, ...). */
    static String remoteState(Session session) throws Exception {
        Object impl = remoteBase(session);
        Field machineField = declared(impl.getClass(), "stateMachine");
        machineField.setAccessible(true);
        Object machine = machineField.get(impl);
        Field state = declared(machine.getClass(), "state");
        state.setAccessible(true);
        return String.valueOf(state.get(machine));
    }

    private static Field declared(Class<?> type, String name) throws NoSuchFieldException {
        for (Class<?> c = type; c != null; c = c.getSuperclass()) {
            for (Field field : c.getDeclaredFields()) {
                if (field.getName().equals(name)) {
                    return field;
                }
            }
        }
        throw new NoSuchFieldException(name);
    }

    private static Object remoteBase(Session session) throws Exception {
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
        return base.get(remote);
    }
}
