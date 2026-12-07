package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.ThreadLimitException;
import dev.fleetrelay.gateway.ThreadModel;
import dev.fleetrelay.runtime.Ctx;
import java.lang.reflect.Proxy;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.web.socket.WebSocketSession;
import org.springframework.web.socket.adapter.NativeWebSocketSession;

/**
 * The console session's thread sites per mode (design §3.3 G5w, G5c): the writer thread's type, name and daemon flag;
 * where watcher GETs run; that platform-mode watchers are tasks on the gateway's shared pools that {@code end()}
 * cancels; that a CLOSING session's watcher issues no further GET; and that a writer with no permit left takes the
 * handler's existing fault path (the no-byte abort, no close text).
 */
@Timeout(30)
class ConsoleSessionThreadsTest {

    private final List<GatewayThreads> created = new ArrayList<>();

    @AfterEach
    void cleanUp() {
        ConsoleHooks.reset();
        ConsoleHooks.LIVE.clear();
        created.forEach(GatewayThreads::destroy);
    }

    private GatewayThreads platform(GatewayThreads.Budget budget) {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, budget);
        created.add(threads);
        return threads;
    }

    /** Commands are created PENDING_TRANSPORT and stay so; each GET records the thread it ran on. */
    static final class RecordingControl implements ConsoleControl {
        final List<Thread> getThreads = Collections.synchronizedList(new ArrayList<>());
        final AtomicInteger gets = new AtomicInteger();
        final AtomicInteger created = new AtomicInteger();

        @Override
        @SuppressWarnings("unchecked")
        public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
            return (T) WatchLoopTest.parse(WatchLoopTest.command("c" + created.incrementAndGet(), "d",
                    "PENDING_TRANSPORT", WsLab.FAR));
        }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
            getThreads.add(Thread.currentThread());
            gets.incrementAndGet();
            return (T) WatchLoopTest.parse(WatchLoopTest.command(path.substring(path.lastIndexOf('/') + 1), "d",
                    "PENDING_TRANSPORT", WsLab.FAR));
        }
    }

    private static void request(ConsoleSession session) {
        session.handle(WsLab.auth("dev-operator-token").getBytes(StandardCharsets.UTF_8));
        session.handle(WsLab.command("d").getBytes(StandardCharsets.UTF_8));
    }

    private static void await(Duration bound, java.util.function.BooleanSupplier condition, String what)
            throws InterruptedException {
        long deadline = System.nanoTime() + bound.toNanos();
        while (!condition.getAsBoolean()) {
            if (System.nanoTime() - deadline > 0) {
                throw new AssertionError("timed out waiting for " + what);
            }
            Thread.sleep(5);
        }
    }

    @Test
    void defaultModeWriterIsAVirtualThreadNamedAsBefore() throws Exception {
        ConsoleSession session = new ConsoleSession("w1", new ConsoleUnitTest.QuietSink(),
                new EnvelopeReplayTest.StubControl(), "a", "b", new GatewayThreads(ThreadModel.VIRTUAL, null));
        session.start();
        Thread writer = session.writerThread();
        assertNotNull(writer);
        assertTrue(writer.isVirtual());
        assertEquals("ws-writer-w1", writer.getName());
        session.closed();
        assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(2)));
    }

    @Test
    void platformModeWriterIsADaemonPlatformThreadFromTheBudget() throws Exception {
        GatewayThreads threads = platform(GatewayThreads.LAB_BUDGET);
        assertEquals(30, threads.availableSessionPermits());
        ConsoleSession session = new ConsoleSession("w2", new ConsoleUnitTest.QuietSink(),
                new EnvelopeReplayTest.StubControl(), "a", "b", threads);
        session.start();
        Thread writer = session.writerThread();
        assertNotNull(writer);
        assertFalse(writer.isVirtual());
        assertTrue(writer.isDaemon());
        assertEquals("ws-writer-w2", writer.getName());
        assertEquals(29, threads.availableSessionPermits());
        session.closed();
        assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(2)));
        await(Duration.ofSeconds(2), () -> threads.availableSessionPermits() == 30, "the writer's permit released");
    }

    @Test
    void defaultModeWatchersAreVirtualThreadsOfTheSession() throws Exception {
        RecordingControl control = new RecordingControl();
        ConsoleSession session = new ConsoleSession("v1", new EnvelopeReplayTest.NoSink(), control, "dev-operator-token",
                "dev-viewer-token", new GatewayThreads(ThreadModel.VIRTUAL, null));
        try {
            request(session);
            await(Duration.ofSeconds(2), () -> control.gets.get() >= 2, "watcher GETs");
            assertEquals(1, session.watcherThreads().size());
            assertEquals(List.of(), session.watchTasks());
            assertEquals(1, session.liveWatchers());
            Thread t = control.getThreads.get(0);
            assertTrue(t.isVirtual());
            assertTrue(t.getName().startsWith("ws-watch-v1-"), t.getName());
        } finally {
            session.closed();
        }
        assertTrue(WsLab.threadsEnded(session, Duration.ofSeconds(2)));
    }

    @Test
    void platformModeWatchersAreTasksOnTheSharedPoolsAndEndCancelsThem() throws Exception {
        GatewayThreads threads = platform(GatewayThreads.LAB_BUDGET);
        RecordingControl control = new RecordingControl();
        ConsoleSession session = new ConsoleSession("p1", new EnvelopeReplayTest.NoSink(), control,
                "dev-operator-token", "dev-viewer-token", threads);
        request(session);
        session.handle(WsLab.command("d").getBytes(StandardCharsets.UTF_8));
        await(Duration.ofSeconds(2), () -> control.gets.get() >= 4, "watcher GETs");
        assertEquals(List.of(), session.watcherThreads(), "no thread per watcher");
        assertEquals(2, session.watchTasks().size());
        assertEquals(2, session.liveWatchers());
        for (Thread t : List.copyOf(control.getThreads)) {
            assertFalse(t.isVirtual(), t.getName());
            assertTrue(t.isDaemon(), t.getName());
            assertTrue(t.getName().startsWith("ws-watch-get-"), t.getName());
        }
        List<WatchTask> tasks = session.watchTasks();
        session.closed();
        for (WatchTask task : tasks) {
            assertTrue(task.awaitFinished(Duration.ofSeconds(1)), "end() stops the task");
        }
        assertEquals(0, session.liveWatchers());
        int gets = control.gets.get();
        Thread.sleep(500);
        assertTrue(control.gets.get() <= gets + 1, "no GET after end() (one may have been in flight)");
        assertEquals(30, threads.availableSessionPermits(), "watchers take no session permit");
    }

    @Test
    void endFinishesTheWatcherTasksItselfWithoutWaitingForATick() throws Exception {
        GatewayThreads threads = platform(GatewayThreads.LAB_BUDGET);
        RecordingControl control = new RecordingControl();
        ConsoleSession session = new ConsoleSession("p3", new EnvelopeReplayTest.NoSink(), control,
                "dev-operator-token", "dev-viewer-token", threads);
        request(session);
        session.handle(WsLab.command("d").getBytes(StandardCharsets.UTF_8));
        await(Duration.ofSeconds(2), () -> control.gets.get() >= 2, "watcher GETs");
        // Hold the one tick thread: from here no scheduled step can run, so a task finishes only through end().
        CountDownLatch holding = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        threads.watchTick().execute(() -> {
            holding.countDown();
            try {
                release.await(10, TimeUnit.SECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        });
        try {
            assertTrue(holding.await(2, TimeUnit.SECONDS), "tick thread held");
            // More than one tick: every GET that was running has returned and each task waits for its next tick.
            Thread.sleep(3 * 200);
            List<WatchTask> tasks = session.watchTasks();
            assertEquals(2, tasks.size());
            for (WatchTask task : tasks) {
                assertFalse(task.finished(), "a waiting task has not finished on its own");
            }
            int gets = control.gets.get();
            session.closed();
            for (WatchTask task : tasks) {
                assertTrue(task.finished(), "end() finished the waiting task without its tick");
            }
            assertEquals(0, session.liveWatchers());
            assertEquals(gets, control.gets.get(), "no GET started while the tick thread was held");
        } finally {
            release.countDown();
        }
    }

    @Test
    void aClosingSessionsWatcherTaskIssuesNoFurtherGet() throws Exception {
        GatewayThreads threads = platform(GatewayThreads.LAB_BUDGET);
        RecordingControl control = new RecordingControl();
        ConsoleSession session = new ConsoleSession("p2", new EnvelopeReplayTest.NoSink(), control,
                "dev-operator-token", "dev-viewer-token", threads);
        try {
            request(session);
            await(Duration.ofSeconds(2), () -> control.gets.get() >= 1, "a watcher GET");
            WatchTask task = session.watchTasks().get(0);
            session.requestClose(1013, "resume required");
            assertEquals(ConsoleSession.Kind.CLOSING, session.phase().kind());
            assertTrue(task.awaitFinished(Duration.ofMillis(400)), "finishes at its next step, at most a tick later");
            int gets = control.gets.get();
            Thread.sleep(500);
            assertEquals(gets, control.gets.get(), "no control-api call once the phase is not OPEN");
            assertEquals(0, session.liveWatchers());
        } finally {
            session.closed();
        }
    }

    @Test
    void platformWriterWithoutAPermitThrowsAndStartsNoThread() {
        GatewayThreads threads = platform(new GatewayThreads.Budget(16, 9));
        for (int i = 0; i < 9; i++) {
            threads.sessionThread("held-" + i, () -> {});
        }
        assertEquals(0, threads.availableSessionPermits());
        ConsoleUnitTest.QuietSink sink = new ConsoleUnitTest.QuietSink();
        ConsoleSession session = new ConsoleSession("nopermit", sink, new EnvelopeReplayTest.StubControl(), "a", "b",
                threads);
        assertThrows(ThreadLimitException.class, session::start);
        assertNull(session.writerThread());
    }

    /** The handler's existing fault path: abort the transport with the no-byte close, no new close code or text. */
    @Test
    void platformWriterWithoutAPermitTakesTheHandlersFaultPath() {
        GatewayThreads threads = platform(new GatewayThreads.Budget(16, 9));
        for (int i = 0; i < 9; i++) {
            threads.sessionThread("held-" + i, () -> {});
        }
        ConsoleUnitTest.QuietSink sink = new ConsoleUnitTest.QuietSink();
        ConsoleHooks.sinkWrapper = ignored -> sink;
        Map<String, Object> attributes = new HashMap<>();
        WebSocketSession spring = (WebSocketSession) Proxy.newProxyInstance(getClass().getClassLoader(),
                new Class<?>[] {WebSocketSession.class, NativeWebSocketSession.class}, (proxy, method, args) -> {
                    return switch (method.getName()) {
                        case "getAttributes" -> attributes;
                        case "getNativeSession" -> null;
                        default -> throw new IllegalStateException("unexpected call: " + method.getName());
                    };
                });
        ConsoleHandler handler = new ConsoleHandler(new EnvelopeReplayTest.StubControl(), "a", "b", threads);
        assertDoesNotThrow(() -> handler.afterConnectionEstablished(spring));
        ConsoleSession console = assertInstanceOf(ConsoleSession.class, attributes.get(ConsoleSession.ATTRIBUTE));
        assertEquals(ConsoleSession.Kind.ABORTING, console.phase().kind());
        assertNull(console.writerThread());
        assertEquals(List.of("1000 "), sink.closes, "the no-byte abort, as for any fault before a writer exists");
    }

    @Test
    void defaultConstructorsKeepTheDefaultModel() {
        ConsoleSession session = new ConsoleSession("d", new EnvelopeReplayTest.NoSink(),
                new EnvelopeReplayTest.StubControl(), "a", "b");
        assertEquals(ThreadModel.VIRTUAL, session.threads().model());
        session.closed();
    }
}
