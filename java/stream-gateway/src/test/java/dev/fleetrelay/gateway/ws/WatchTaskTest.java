package dev.fleetrelay.gateway.ws;

import static org.junit.jupiter.api.Assertions.assertDoesNotThrow;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.ThreadModel;
import dev.fleetrelay.gateway.connect.ControlClient.ControlCallException;
import dev.fleetrelay.relay.SlowConsumerException;
import dev.fleetrelay.runtime.Ctx;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.IntFunction;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * {@link WatchTask}, the platform-mode watcher (design §3.3 G5c), against a stub control-api with scripted delays:
 * Go's one-slot ticker (a GET that overruns a tick is followed by one immediate GET, other missed ticks are dropped,
 * exactly as {@link WatchLoop} does), the deadline, a GET error continues, a failed push stops, a terminal status
 * stops, {@code cancel()} interrupts nothing, and shut-down pools finish the task without throwing.
 */
@Timeout(30)
class WatchTaskTest {

    private static final String FAR = "2031-01-01T00:00:00Z";

    private GatewayThreads threads;

    @BeforeEach
    void pools() {
        threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
    }

    @AfterEach
    void destroy() {
        threads.destroy();
    }

    /** Answers from {@code status(n)}; GET n (0-based) sleeps {@code delayMs(n)} first and records its times. */
    static class Scripted implements ConsoleControl {
        final IntFunction<String> status;
        final IntFunction<Long> delayMs;
        final AtomicInteger gets = new AtomicInteger();
        final List<long[]> times = Collections.synchronizedList(new ArrayList<>());
        final List<Boolean> interrupted = Collections.synchronizedList(new ArrayList<>());
        volatile long t0;

        Scripted(IntFunction<String> status, IntFunction<Long> delayMs) {
            this.status = status;
            this.delayMs = delayMs;
        }

        @Override
        public <T> T post(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
            throw new AssertionError("no POST");
        }

        @Override
        @SuppressWarnings("unchecked")
        public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
            int n = gets.getAndIncrement();
            long start = (System.nanoTime() - t0) / 1_000_000;
            long delay = delayMs.apply(n);
            boolean wasInterrupted = false;
            if (delay > 0) {
                try {
                    Thread.sleep(delay);
                } catch (InterruptedException e) {
                    wasInterrupted = true;
                }
            }
            interrupted.add(wasInterrupted || Thread.currentThread().isInterrupted());
            times.add(new long[] {start, (System.nanoTime() - t0) / 1_000_000});
            String answer = status.apply(n);
            if (answer == null) {
                throw new ControlCallException("control-api 500 Internal Server Error: boom");
            }
            return (T) WatchLoopTest.parse(WatchLoopTest.command("c", "device-from-get", answer, FAR));
        }
    }

    private WatchTask task(WatchLoop.Sink sink, ConsoleControl control, Ctx ctx, String expires) {
        return new WatchTask(sink, control, ctx, "t",
                WatchLoopTest.parse(WatchLoopTest.command("c", "d", "PENDING_TRANSPORT", expires)),
                threads.watchTick(), threads.watchGets(), null);
    }

    /** GET 1 at 200 ms takes 500 ms: the ticks at 400 and 600 ms fold into one immediate GET, then 800, 1000 ms. */
    @Test
    void anOverrunIsFollowedByOneImmediateGetAndLaterMissedTicksAreDropped() throws Exception {
        List<long[]> task = overrun(true);
        List<long[]> loop = overrun(false);
        for (List<long[]> times : List.of(task, loop)) {
            assertTrue(times.size() >= 4, "GETs: " + times.size());
            long firstEnd = times.get(0)[1];
            assertTrue(Math.abs(times.get(0)[0] - 200) <= 60, "first GET at 200 ms: " + times.get(0)[0]);
            assertTrue(times.get(1)[0] - firstEnd <= 40, "immediate GET after the overrun: " + times.get(1)[0]
                    + " after " + firstEnd);
            assertTrue(Math.abs(times.get(2)[0] - 800) <= 60, "next GET at the 800 ms tick: " + times.get(2)[0]);
            assertTrue(Math.abs(times.get(3)[0] - 1000) <= 60, "then 1000 ms: " + times.get(3)[0]);
        }
    }

    /** Runs the overrun script on a WatchTask (platform) or a WatchLoop thread (default) for the same timeline. */
    private List<long[]> overrun(boolean asTask) throws Exception {
        Scripted control = new Scripted(n -> "PENDING_TRANSPORT", n -> n == 0 ? 500L : 0L);
        Ctx ctx = Ctx.background().withCancel();
        WatchLoop.Sink sink = frame -> true;
        Command command = WatchLoopTest.parse(WatchLoopTest.command("c", "d", "PENDING_TRANSPORT", FAR));
        if (asTask) {
            WatchTask t = new WatchTask(sink, control, ctx, "t", command, threads.watchTick(), threads.watchGets(),
                    null);
            control.t0 = System.nanoTime();
            t.start();
            Thread.sleep(1150);
            ctx.cancel();
            assertTrue(t.awaitFinished(Duration.ofSeconds(1)));
        } else {
            WatchLoop loop = new WatchLoop(sink, control, ctx, "t", command);
            control.t0 = System.nanoTime();
            Thread th = Thread.ofVirtual().start(loop);
            Thread.sleep(1150);
            ctx.cancel();
            th.join(Duration.ofSeconds(1));
            assertFalse(th.isAlive());
        }
        return List.copyOf(control.times);
    }

    @Test
    void getErrorsContinueAndAChangeIsPushedWithTheGetsDeviceId() throws Exception {
        Scripted control = new Scripted(n -> n < 2 ? null : "DISPATCHED", n -> 0L);
        List<String> pushed = Collections.synchronizedList(new ArrayList<>());
        Ctx ctx = Ctx.background().withCancel();
        WatchTask t = task(frame -> pushed.add(new String(frame, StandardCharsets.UTF_8)), control, ctx, FAR);
        control.t0 = System.nanoTime();
        t.start();
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (control.gets.get() < 5 && System.nanoTime() < deadline) {
            Thread.sleep(20);
        }
        ctx.cancel();
        assertTrue(t.awaitFinished(Duration.ofSeconds(1)));
        assertTrue(control.gets.get() >= 5);
        assertEquals(1, pushed.size(), pushed.toString());
        assertTrue(pushed.get(0).startsWith("{\"device_id\":\"device-from-get\","), pushed.get(0));
    }

    @Test
    void aFailedPushStopsWithNoFurtherGetAndRecordsTheDrop() throws Exception {
        Scripted control = new Scripted(n -> "DISPATCHED", n -> 0L);
        WatchTask t = task(frame -> {
            throw new SlowConsumerException();
        }, control, Ctx.background().withCancel(), FAR);
        t.start();
        assertTrue(t.awaitFinished(Duration.ofSeconds(2)));
        assertTrue(t.droppedNanos() != 0);
        Thread.sleep(500);
        assertEquals(1, control.gets.get());
    }

    @Test
    void aTerminalStatusStopsAndZeroExpiryNeverPolls() throws Exception {
        Scripted control = new Scripted(n -> "SUCCEEDED", n -> 0L);
        List<byte[]> pushed = new ArrayList<>();
        WatchTask terminal = task(pushed::add, control, Ctx.background().withCancel(), FAR);
        terminal.start();
        assertTrue(terminal.awaitFinished(Duration.ofSeconds(2)));
        assertEquals(1, pushed.size());
        assertEquals(1, control.gets.get());
        WatchTask zero = task(frame -> true, control, Ctx.background().withCancel(), "0001-01-01T00:00:00Z");
        zero.start();
        assertTrue(zero.finished(), "returns at once");
        assertEquals(1, control.gets.get());
    }

    @Test
    void theDeadlineIsExpiresAtPlusTenSeconds() throws Exception {
        Scripted control = new Scripted(n -> "PENDING_TRANSPORT", n -> 0L);
        String expires = java.time.Instant.now().minusMillis(9_500).toString();
        long t0 = System.nanoTime();
        WatchTask t = task(frame -> true, control, Ctx.background().withCancel(), expires);
        t.start();
        assertTrue(t.awaitFinished(Duration.ofSeconds(3)));
        long took = (System.nanoTime() - t0) / 1_000_000;
        assertTrue(took >= 300 && took < 1500, "returned near expires_at + 10 s: " + took + " ms");
        assertTrue(control.gets.get() <= 3);
    }

    /** cancel() never interrupts a running GET; the task finishes when that GET returns. */
    @Test
    void cancelInterruptsNothingAndFinishesAfterTheRunningGet() throws Exception {
        Scripted control = new Scripted(n -> "PENDING_TRANSPORT", n -> 400L);
        WatchTask t = task(frame -> true, control, Ctx.background().withCancel(), FAR);
        control.t0 = System.nanoTime();
        t.start();
        long deadline = System.nanoTime() + Duration.ofSeconds(2).toNanos();
        while (control.gets.get() < 1 && System.nanoTime() < deadline) {
            Thread.sleep(5);
        }
        t.cancel();
        assertFalse(t.finished(), "the GET is still running");
        assertTrue(t.awaitFinished(Duration.ofSeconds(2)));
        assertEquals(List.of(false), control.interrupted);
        Thread.sleep(400);
        assertEquals(1, control.gets.get(), "no GET after cancel()");
    }

    /** After the gateway's pools are shut down (§3.6) a step or a new task finishes without throwing. */
    @Test
    void shutDownPoolsFinishTheTaskWithoutThrowing() throws Exception {
        Scripted control = new Scripted(n -> "PENDING_TRANSPORT", n -> 0L);
        WatchTask running = task(frame -> true, control, Ctx.background().withCancel(), FAR);
        running.start();
        threads.destroy();
        // shutdown() drops the pending step without running it; the task holds no thread, and the session's end()
        // (cancel) finishes it.
        Thread.sleep(300);
        assertEquals(0, control.gets.get(), "the dropped tick issues no GET");
        assertDoesNotThrow(running::cancel);
        assertTrue(running.awaitFinished(Duration.ofSeconds(1)));
        WatchTask late = task(frame -> true, control, Ctx.background().withCancel(), FAR);
        assertDoesNotThrow(late::start);
        assertTrue(late.finished());
        assertDoesNotThrow(late::step);
    }

    @Test
    void theWatchPoolsArePlatformDaemonsWithTheirNames() throws Exception {
        Scripted control = new Scripted(n -> "PENDING_TRANSPORT", n -> 0L) {
            @Override
            public <T> T get(Ctx ctx, String path, String bearerToken, Class<T> type) {
                Thread self = Thread.currentThread();
                if (self.isVirtual() || !self.isDaemon() || !self.getName().startsWith("ws-watch-get-")) {
                    throw new AssertionError("GET on " + self);
                }
                return super.get(ctx, path, bearerToken, type);
            }
        };
        List<String> stepThreads = Collections.synchronizedList(new ArrayList<>());
        Ctx ctx = Ctx.background().withCancel();
        WatchTask t = task(frame -> true, control, ctx, FAR);
        threads.watchTick().execute(() -> stepThreads.add(Thread.currentThread().getName()));
        t.start();
        long deadline = System.nanoTime() + Duration.ofSeconds(2).toNanos();
        while (control.gets.get() < 2 && System.nanoTime() < deadline) {
            Thread.sleep(10);
        }
        ctx.cancel();
        assertTrue(t.awaitFinished(Duration.ofSeconds(1)));
        assertTrue(control.gets.get() >= 2, "GETs ran on the GET pool");
        assertEquals(List.of("ws-watch-tick"), stepThreads);
    }
}
