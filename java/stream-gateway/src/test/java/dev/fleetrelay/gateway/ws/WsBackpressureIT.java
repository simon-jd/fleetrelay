package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.GatewayApplication;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RawWs;
import dev.fleetrelay.relay.Outbound;
import dev.fleetrelay.relay.SlowConsumerException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.LockSupport;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * W3. A lease or command push that overflows the 64-slot queue closes with 1013 {@code resume required}; a watcher
 * push that overflows is dropped, that watcher stops, and the socket stays open; the queue never exceeds 64.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = WsBackpressureIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(600)
class WsBackpressureIT {

    public static class Init extends GatewayLab {
        public Init() {
            super("WsBackpressureIT");
        }
    }

    static final String BIG = "x".repeat(64 * 1024);
    WsLab.Console console;

    @BeforeEach
    void ready() {
        GatewayLab.awaitReady();
        console = WsLab.install();
        ConsoleHooks.reset();
        RecordingSink.install();
    }

    @AfterEach
    void sinksClean() {
        assertEquals(List.of(), RecordingSink.allViolations());
    }

    /** Sends big command requests, then leases, until the session leaves OPEN. Returns the POST count then. */
    private int overflowWithLeases(RawWs ws, ConsoleSession session) throws Exception {
        console.payloadPad = BIG;
        for (int i = 0; i < 400 && session.open(); i++) {
            ws.sendText(i < 40 ? WsLab.command("vac-1") : WsLab.lease("vac-1"));
            if (i % 20 == 19) {
                Thread.sleep(20);
            }
        }
        GatewayLab.waitUntil(Duration.ofSeconds(10), () -> !session.open(), "session leaves OPEN");
        assertEquals(ConsoleSession.Kind.CLOSING, session.phase().kind());
        assertEquals(1013, session.phase().code());
        return posts();
    }

    private static int posts() {
        return (int) WsLab.stub().consoleHits().stream().filter(h -> h.request().method().equals("POST")).count();
    }

    /** Test class and thread model, for the recorded readings ({@code fleetrelay.threads} unset is virtual). */
    private String runLabel() {
        return "class=" + getClass().getSimpleName()
                + " threads=" + System.getProperty("fleetrelay.threads", "virtual");
    }

    /**
     * The session's reliable queue holds exactly 64: once the session's writer, watchers and read loop have ended
     * (nothing else polls or pushes), push one-byte frames until the queue rejects one. With the relay-level fact
     * that a bounded {@link Outbound} never holds more than its capacity, this shows the queue never exceeded 64.
     */
    private void assertQueueCapacity64(ConsoleSession session, String where) throws InterruptedException {
        assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)),
                where + ": session threads ended before the probe");
        Outbound queue = session.outbound();
        int sizeBefore = queue.reliableSize();
        int accepted = 0;
        boolean rejected = false;
        // Bounded so a queue without a limit fails here instead of looping.
        for (int i = 0; i < 1024 && !rejected; i++) {
            try {
                queue.pushReliable(new byte[] {'x'});
                accepted++;
            } catch (SlowConsumerException full) {
                rejected = true;
            }
        }
        System.out.println("P5-5 probe " + runLabel() + " " + where + " sizeBefore=" + sizeBefore
                + " accepted=" + accepted + " capacity=" + (sizeBefore + accepted) + " rejected=" + rejected);
        assertTrue(rejected, where + ": the queue rejected a push (sizeBefore=" + sizeBefore + ")");
        assertEquals(64, sizeBefore + accepted, where + ": queue capacity (sizeBefore=" + sizeBefore + ")");
    }

    @Test
    void a_resumedClientGetsBufferedFramesThen1013() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = WsLab.onlySession();
            int postsAtClose = overflowWithLeases(ws, session);
            // Resume only after the writer has reached its close step with the stalled send still in flight: the
            // close frame must wait for that send (W4: no close overlaps a send).
            Thread.sleep(300);
            int data = 0;
            RawWs.Message m;
            while (true) {
                m = ws.message(10_000);
                if (m.opcode() != 1) {
                    break;
                }
                data++;
            }
            assertTrue(m.isClose(), "expected a close frame, got " + m.end());
            assertEquals(1013, m.closeCode());
            assertEquals("resume required", m.closeReason());
            assertTrue(data > 0, "buffered frames arrive before the close");
            ws.sendClose(1013, "");
            assertEquals(postsAtClose, posts(), "no control-api call after the overflowing one");
            WsLab.awaitNoSessions(Duration.ofSeconds(5));
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)));
            assertQueueCapacity64(session, "a");
        }
    }

    @Test
    void b_clientThatNeverReadsIsAbortedWithoutACloseFrame() throws Exception {
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = WsLab.onlySession();
            int postsAtClose = overflowWithLeases(ws, session);
            long overflowAt = System.nanoTime();
            WsLab.awaitNoSessions(Duration.ofSeconds(6));
            assertTrue(System.nanoTime() - overflowAt < Duration.ofSeconds(6).toNanos());
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)), "session threads ended");
            assertEquals(postsAtClose, posts());
            assertQueueCapacity64(session, "b");
            int frames = 0;
            int messages = 0;
            boolean inMessage = false;
            java.io.ByteArrayOutputStream message = new java.io.ByteArrayOutputStream();
            RawWs.Read r;
            while (true) {
                r = ws.read(10_000);
                if (r.frame() == null) {
                    break;
                }
                RawWs.Frame f = r.frame();
                assertFalse(f.opcode() == 8, "no close frame of any code, got "
                        + (f.opcode() == 8 ? f.closeCode() : 0));
                // Frames arrive in order: a text frame opens a message, continuations follow until FIN.
                assertEquals(inMessage ? 0 : 1, f.opcode(), "frame " + frames + " continuation order");
                message.write(f.payload(), 0, f.payload().length);
                inMessage = !f.fin();
                if (f.fin()) {
                    dev.fleetrelay.core.json.GoJson.mapper().readTree(message.toString(java.nio.charset.StandardCharsets.UTF_8));
                    message.reset();
                    messages++;
                }
                frames++;
            }
            assertTrue(r.eof(), "EOF (FIN) after the data, got " + r);
            assertTrue(messages > 0, "complete messages before EOF");
            // At most one frame is cut, and it is cut short of its own declared length.
            // A cut inside the frame header (before the length is known) leaves at most 10 header bytes.
            assertTrue(r.partial() == 0 || (r.declared() < 0 ? r.partial() <= 10 : r.partial() < r.fullLength()),
                    "partial bytes " + r.partial() + " of a " + r.fullLength() + "-byte frame");
        }
    }

    private static final Pattern N = Pattern.compile("\"pad\":\"n=(\\d+);");

    @Test
    void c_watcherOverflowIsDroppedAndTheSocketStaysOpen() throws Exception {
        // Each GET answers a new status (flip) carrying its GET number, with a 64 KiB payload.
        console.payloadPad = "";
        console.defaultStatus = n -> n % 2 == 0 ? "DISPATCHED" : "PENDING_TRANSPORT";
        WsLab.Console big = new WsLab.Console() {
            @Override
            String pad(String id) {
                return "n=" + getsFor(id) + ";" + BIG;
            }
        };
        big.defaultStatus = n -> n % 2 == 0 ? "DISPATCHED" : "PENDING_TRANSPORT";
        WsLab.stub().console = big;
        List<ConsoleSession.WatchDrop> watcherDrops = java.util.Collections.synchronizedList(new ArrayList<>());
        ConsoleHooks.onWatcherDrop = watcherDrops::add;
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = WsLab.onlySession();
            List<String> ids = new ArrayList<>();
            for (int i = 0; i < 6; i++) {
                ws.sendText(WsLab.command("vac-1"));
                String created = WsLab.next(ws, 5000);
                Matcher id = Pattern.compile("\"command_id\":\"(cmd-\\d+)\"").matcher(created);
                assertTrue(id.find());
                ids.add(id.group(1));
            }
            // Stop reading. Watchers keep pushing big frames until the queue overflows.
            // Test-side sampler (replaces the removed high-water mark): the largest queue size seen from the stall to
            // the drop assertion. The writer cannot complete a send, so the queue fills and then stays full for more
            // than a second before that assertion; a 1 ms sampler sees it full.
            AtomicInteger sampledMax = new AtomicInteger();
            AtomicInteger sampledAtAssert = new AtomicInteger(-1);
            AtomicBoolean sampling = new AtomicBoolean(true);
            Thread sampler = Thread.ofVirtual().start(() -> {
                while (sampling.get()) {
                    sampledMax.accumulateAndGet(session.outbound().reliableSize(), Math::max);
                    LockSupport.parkNanos(1_000_000);
                }
            });
            try {
                long stallStart = System.nanoTime();
                GatewayLab.waitUntil(Duration.ofSeconds(20), () -> stoppedWatchers(big, ids).size() > 0,
                        "a watcher stopped after a dropped push");
                Map<String, Long> getsAtStop = new HashMap<>();
                Thread.sleep(1500);
                List<String> stopped = stoppedWatchers(big, ids);
                for (String id : stopped) {
                    getsAtStop.put(id, big.getsFor(id));
                }
                assertFalse(stopped.isEmpty());
                // Every stopped watcher stopped because a push was dropped, and its thread ended within 1 s of the
                // drop.
                List<ConsoleSession.WatchDrop> drops = List.copyOf(watcherDrops);
                assertFalse(drops.isEmpty(), "a watcher push overflowed");
                List<String> dropped = drops.stream().map(ConsoleSession.WatchDrop::commandId).toList();
                for (String id : stopped) {
                    assertTrue(dropped.contains(id), id + " stopped without a dropped push: " + dropped);
                }
                for (ConsoleSession.WatchDrop drop : drops) {
                    assertTrue(drop.exitedNanos() - drop.droppedNanos() < Duration.ofSeconds(1).toNanos(),
                            drop + " watcher thread ended within 1 s of the drop");
                }
                sampledAtAssert.set(sampledMax.get());
                assertEquals(64, sampledAtAssert.get(), "the queue filled before the drop");
                // Hold past 5 s (close budget) and well short of nothing: the socket stays open with no close.
                long held = System.nanoTime() - stallStart;
                if (held < Duration.ofSeconds(8).toNanos()) {
                    Thread.sleep(Duration.ofNanos(Duration.ofSeconds(8).toNanos() - held));
                }
                assertTrue(session.open(), "still OPEN after a watcher overflow");
                assertEquals(-1L, session.sink().asyncSendTimeout());
                Object blocking = session.sink().property(SessionSink.BLOCKING_SEND_TIMEOUT);
                assertTrue(blocking instanceof Long, "BLOCKING_SEND_TIMEOUT is a Long: " + blocking);
                assertEquals(5000L, blocking);
                for (String id : stopped) {
                    assertEquals(getsAtStop.get(id), big.getsFor(id), "no further GET for " + id);
                }
                // Resume reading: no error frame, and no status for a stopped command from a GET after the stop.
                AtomicBoolean error = new AtomicBoolean();
                for (String text : WsLab.drain(ws, Duration.ofSeconds(2))) {
                    if (text.contains("\"type\":\"error\"")) {
                        error.set(true);
                    }
                    for (String id : stopped) {
                        if (text.contains("\"command_id\":\"" + id + "\"")) {
                            Matcher n = N.matcher(text);
                            assertTrue(n.find());
                            assertTrue(Long.parseLong(n.group(1)) <= getsAtStop.get(id));
                        }
                    }
                }
                assertFalse(error.get(), "no error frame after a watcher overflow");
                for (String id : stopped) {
                    assertEquals(getsAtStop.get(id), big.getsFor(id));
                }
            } finally {
                sampling.set(false);
                sampler.join();
                System.out.println("P5-5 W3(c) " + runLabel() + " sampledAtAssert="
                        + sampledAtAssert.get() + " sampledMax=" + sampledMax.get());
            }
            ws.sendClose(1000, "");
            assertEquals(1000, ws.message(5000).closeCode());
            WsLab.awaitNoSessions(Duration.ofSeconds(5));
            assertQueueCapacity64(session, "c");
        }
    }

    private static List<String> stoppedWatchers(WsLab.Console console, List<String> ids) {
        List<String> stopped = new ArrayList<>();
        long now = System.nanoTime();
        for (String id : ids) {
            List<HttpStub.ConsoleHit> gets = WsLab.stub().consoleHits().stream()
                    .filter(h -> h.request().path().equals("/v1/commands/" + id)).toList();
            if (!gets.isEmpty() && now - gets.get(gets.size() - 1).nano() > Duration.ofMillis(1200).toNanos()) {
                stopped.add(id);
            }
        }
        return stopped;
    }

    /**
     * The command half of the 1013 rule: the create-time command.status push overflows. The commands are created
     * SUCCEEDED (UI-terminal), so no watcher starts and only create pushes fill the queue.
     */
    @Test
    void e_commandCreatePushOverflowCloses1013() throws Exception {
        console.payloadPad = BIG;
        console.createStatus = "SUCCEEDED";
        // Before every lease or command push (all of them on the read loop here): the POST count and the queue size.
        List<int[]> strictPushes = Collections.synchronizedList(new ArrayList<>());
        ConsoleHooks.beforeStrictPush = s -> strictPushes.add(new int[] {posts(), s.outbound().reliableSize()});
        try (RawWs ws = RawWs.open(WsLab.port(), 4096)) {
            ws.sendText(WsLab.auth("dev-operator-token"));
            WsLab.next(ws, 5000);
            ConsoleSession session = WsLab.onlySession();
            for (int i = 0; i < 400 && session.open(); i++) {
                ws.sendText(WsLab.command("vac-1"));
                if (i % 20 == 19) {
                    Thread.sleep(20);
                }
            }
            GatewayLab.waitUntil(Duration.ofSeconds(10), () -> !session.open(), "session leaves OPEN");
            assertEquals(ConsoleSession.Kind.CLOSING, session.phase().kind());
            assertEquals(1013, session.phase().code());
            int postsAtClose = posts();
            int created = console.commands.get();
            assertEquals(postsAtClose, created, "every POST was a command.request");
            RawWs.Message m;
            int data = 0;
            while (true) {
                m = ws.message(10_000);
                if (m.opcode() != 1) {
                    break;
                }
                data++;
            }
            assertTrue(m.isClose(), "expected a close frame, got " + m.end());
            assertEquals(1013, m.closeCode());
            assertEquals("resume required", m.closeReason());
            assertTrue(data > 0);
            ws.sendClose(1013, "");
            assertEquals(postsAtClose, posts(), "no control-api call after the overflowing one");
            assertTrue(WsLab.stub().consoleHits().stream().noneMatch(h -> h.request().method().equals("GET")),
                    "no watcher GET: SUCCEEDED starts no watcher");
            // The last hooked push is the overflowing one (no POST after it), and the queue held 64 when it ran: the
            // read loop runs the hook and then the push, and only the writer (which can only lower it) runs between.
            List<int[]> hooked = List.copyOf(strictPushes);
            assertFalse(hooked.isEmpty(), "the strict-push hook ran");
            int[] overflowing = hooked.get(hooked.size() - 1);
            System.out.println("P5-5 W3(e) " + runLabel() + " hookSize=" + overflowing[1]
                    + " hookPosts=" + overflowing[0] + " postsAtClose=" + postsAtClose + " hooked=" + hooked.size());
            assertEquals(postsAtClose, overflowing[0], "the last hooked push is the one that overflowed");
            assertEquals(64, overflowing[1], "the queue was full at the overflowing push");
            assertEquals(0, session.liveWatchers());
            WsLab.awaitNoSessions(Duration.ofSeconds(5));
            assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(1)));
            assertQueueCapacity64(session, "e");
        } finally {
            ConsoleHooks.beforeStrictPush = null;
        }
    }

    @Test
    void d_overflowWhileTheWriterIsSendingAlwaysCloses1013() throws Exception {
        WsLab.Console flipping = WsLab.install();
        // 64 KiB frames: the server socket buffer (autotuned to MiBs) absorbs fewer frames before the writer waits.
        flipping.payloadPad = "y".repeat(64 * 1024);
        flipping.defaultStatus = n -> n % 2 == 0 ? "DISPATCHED" : "PENDING_TRANSPORT";
        int qualifying = 0;
        int attempts = 0;
        List<String> outcomes = new ArrayList<>();
        while (qualifying < 20 && attempts < 60) {
            attempts++;
            RecordingSink.install();
            WsLab.stub().reset();
            WsLab.stub().console = flipping;
            // Deterministic qualification (the writer is actively sending at the overflow, design §9 W3(d)): at the
            // first lease push of the burst, wait (parked, not spinning) for a send to complete, hold the writer at
            // its next queue poll, fill the queue to 64 with small frames, and let that lease push overflow. The
            // close request then comes a few milliseconds after a completed send; the held writer is released as
            // soon as the session leaves OPEN.
            java.util.concurrent.atomic.AtomicBoolean burst = new java.util.concurrent.atomic.AtomicBoolean();
            java.util.concurrent.atomic.AtomicBoolean holdWriter = new java.util.concurrent.atomic.AtomicBoolean();
            java.util.concurrent.atomic.AtomicBoolean writerHeld = new java.util.concurrent.atomic.AtomicBoolean();
            java.util.concurrent.atomic.AtomicInteger postsAtHook = new java.util.concurrent.atomic.AtomicInteger(-1);
            byte[] filler = ConsoleSession.frame("resume.complete", "",
                    dev.fleetrelay.contract.ws.WsPayloads.ResumeComplete.GO_DEFAULT);
            ConsoleHooks.beforeWriterPoll = s -> {
                while (holdWriter.get() && s.open()) {
                    writerHeld.set(true);
                    java.util.concurrent.locks.LockSupport.parkNanos(1_000_000);
                }
            };
            ConsoleHooks.beforeStrictPush = s -> {
                if (!burst.compareAndSet(true, false)) {
                    return;
                }
                long deadline = System.nanoTime() + Duration.ofSeconds(2).toNanos();
                long since = s.writer().lastSendDoneNanos();
                while (System.nanoTime() < deadline && s.writer().lastSendDoneNanos() == since) {
                    java.util.concurrent.locks.LockSupport.parkNanos(200_000);
                }
                holdWriter.set(true);
                postsAtHook.set(posts());
                // Wake a writer waiting in its poll, then fill only once it is parked at the gate.
                try {
                    s.outbound().pushReliable(filler);
                } catch (dev.fleetrelay.relay.SlowConsumerException full) {
                    // already full
                }
                long held = System.nanoTime() + Duration.ofSeconds(2).toNanos();
                while (!writerHeld.get() && System.nanoTime() < held) {
                    java.util.concurrent.locks.LockSupport.parkNanos(200_000);
                }
                while (s.outbound().reliableSize() < 64) {
                    try {
                        s.outbound().pushReliable(filler);
                    } catch (dev.fleetrelay.relay.SlowConsumerException full) {
                        break;
                    }
                }
            };
            // A small receive window makes the steady reader, not socket buffering, pace the writer.
            ConsoleSession session;
            try (RawWs ws = RawWs.open(WsLab.port(), 16384)) {
                ws.sendText(WsLab.auth("dev-operator-token"));
                WsLab.next(ws, 5000);
                session = WsLab.onlySession();
                List<RawWs.Message> got = java.util.Collections.synchronizedList(new ArrayList<>());
                Thread reader = Thread.ofVirtual().start(() -> {
                    try {
                        while (true) {
                            RawWs.Message m = ws.message(15_000);
                            got.add(m);
                            if (m.opcode() != 1) {
                                return;
                            }
                            Thread.sleep(5);
                        }
                    } catch (Exception ignored) {
                        // socket closed
                    }
                });
                for (int i = 0; i < 40; i++) {
                    // Paced so the watchers' first pushes do not overflow (a watcher stops on a dropped push).
                    while (session.outbound().reliableSize() > 16) {
                        Thread.sleep(2);
                    }
                    ws.sendText(WsLab.command("vac-1"));
                }
                Thread.sleep(400);
                burst.set(true);
                // The design's burst is 300; the loop stops at the overflow, 1500 is only a cap.
                for (int i = 0; i < 1500 && session.open(); i++) {
                    ws.sendText(WsLab.lease("vac-1"));
                }
                long until = System.nanoTime() + Duration.ofSeconds(10).toNanos();
                while (session.open() && System.nanoTime() < until) {
                    Thread.sleep(20);
                }
                if (session.open()) {
                    RecordingSink sink = (RecordingSink) session.sink();
                    throw new AssertionError("no overflow in 10 s: queue=" + session.outbound().reliableSize()
                            + " posts=" + posts()
                            + " gets=" + WsLab.stub().consoleHits().stream()
                                    .filter(h -> h.request().method().equals("GET")).count()
                            + " sends=" + sink.sends.get() + " pendingOnReturn=" + sink.pendingOnReturn.get()
                            + " lastSendAgeMs=" + (System.nanoTime() - session.writer().lastSendDoneNanos()) / 1_000_000
                            + " received=" + got.size() + " watchers=" + session.liveWatchers());
                }
                int postsAtClose = posts();
                reader.join(Duration.ofSeconds(20));
                assertFalse(got.isEmpty());
                RawWs.Message last = got.get(got.size() - 1);
                assertTrue(last.isClose(), "attempt " + attempts + " ended with " + last.end());
                assertEquals(1013, last.closeCode(), "never 1001");
                assertEquals("resume required", last.closeReason());
                assertEquals(List.of(), RecordingSink.allViolations());
                assertEquals(0, session.writer().interruptsCleared(), "nothing interrupted the writer");
                assertEquals(postsAtClose, posts());
                assertEquals(postsAtHook.get(), postsAtClose, "the hooked lease push is the one that overflowed");
                ws.sendClose(1013, "");
                long gap = session.closeRequestedNanos() - session.sendDoneAtCloseNanos();
                boolean qualifies = session.sendDoneAtCloseNanos() != 0 && gap < Duration.ofMillis(50).toNanos();
                if (qualifies) {
                    qualifying++;
                }
                outcomes.add(attempts + ":" + (qualifies ? "q" : "n") + "/" + (gap / 1_000_000) + "ms");
            }
            WsLab.awaitNoSessions(Duration.ofSeconds(10));
            assertQueueCapacity64(session, "d attempt " + attempts);
        }
        System.out.println("W3(d) qualifying=" + qualifying + " attempts=" + attempts + " outcomes=" + outcomes);
        assertEquals(20, qualifying, "qualifying runs in " + attempts + " attempts: " + outcomes);
        assertNotNull(outcomes);
    }
}
