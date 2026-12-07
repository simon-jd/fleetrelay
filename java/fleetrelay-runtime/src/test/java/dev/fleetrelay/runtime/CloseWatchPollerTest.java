package dev.fleetrelay.runtime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assertions.fail;

import com.sun.management.HotSpotDiagnosticMXBean;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Proxy;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Semaphore;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.atomic.AtomicReferenceArray;
import java.util.concurrent.locks.LockSupport;
import java.util.function.BooleanSupplier;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * The shared CloseWatch poller: table reads per tick (T1), idle (T2), detection (T3), the stop/fire terminal
 * transition (T4), isolation of a slow or throwing cancel (T5), no lost wake-up (T6) and the poller thread (T7).
 * Seams replace the kernel tables, and T6 shortens the tick; every other test runs on the production 10 ms tick.
 */
class CloseWatchPollerTest {

    private static final long TICK_MS = 10;
    private static final String REMOTE = "0100007F:C350";
    private static final String REMOTE6 = "0000000000000000FFFF00000100007F:C350";
    private static final Pattern NAME = Pattern.compile("\"name\":\\s*\"((?:[^\"\\\\]|\\\\.)*)\"");
    private static final Pattern VIRTUAL = Pattern.compile("\"virtual\":\\s*true");

    private final FakeTables tables = new FakeTables();
    private final List<CloseWatch> started = new ArrayList<>();
    private final AtomicLong scans = new AtomicLong();

    @BeforeEach
    void quiet() {
        resetSeams();
        awaitIdle();
        CloseWatch.tablesForTest = tables;
        CloseWatch.afterScanForTest = scans::incrementAndGet;
    }

    @AfterEach
    void cleanUp() {
        for (CloseWatch watch : started) {
            watch.stop();
        }
        started.clear();
        resetSeams();
        awaitIdle();
    }

    /** T1: 200 watches with IPv4 and v4-mapped keys; each table is read at most once per tick. */
    @Test
    void readsEachTableAtMostOncePerTick() {
        tables.set(header(), header6());
        AtomicLong lastV4 = new AtomicLong();
        AtomicLong lastV6 = new AtomicLong();
        AtomicLong maxV4 = new AtomicLong();
        AtomicLong maxV6 = new AtomicLong();
        AtomicLong ticks = new AtomicLong();
        AtomicLong firstAt = new AtomicLong();
        AtomicLong sixtiethAt = new AtomicLong();
        CloseWatch.afterScanForTest = () -> {
            long v4 = tables.readsV4.get();
            long v6 = tables.readsV6.get();
            maxV4.accumulateAndGet(v4 - lastV4.getAndSet(v4), Math::max);
            maxV6.accumulateAndGet(v6 - lastV6.getAndSet(v6), Math::max);
            long tick = ticks.incrementAndGet();
            if (tick == 1) {
                firstAt.set(System.nanoTime());
            } else if (tick == 60) {
                sixtiethAt.set(System.nanoTime());
            }
        };
        for (int i = 0; i < 200; i++) {
            start(List.of(key(i), key6(i)), Ctx.background().withCancel());
        }
        await(Duration.ofSeconds(10), () -> ticks.get() >= 60, "60 ticks");
        long tickCount = ticks.get();
        double meanTickMs = (sixtiethAt.get() - firstAt.get()) / 59.0 / 1e6;
        System.out.printf("T1: %d ticks, %d tcp reads, %d tcp6 reads, max per tick %d/%d, mean tick %.2f ms%n",
                tickCount, tables.readsV4.get(), tables.readsV6.get(), maxV4.get(), maxV6.get(), meanTickMs);
        // The poller parks a full tick after every pass, so 59 ticks can never take less than 59 x 10 ms; the upper
        // bound is loose (5x) for a loaded host and only catches a tick that is far too long.
        assertTrue(meanTickMs >= TICK_MS, "the tick is 10 ms, mean was " + meanTickMs + " ms");
        assertTrue(meanTickMs <= 5 * TICK_MS, "the tick is 10 ms, mean was " + meanTickMs + " ms");
        assertEquals(1, maxV4.get(), "tcp reads in one tick");
        assertEquals(1, maxV6.get(), "tcp6 reads in one tick");
        assertTrue(tables.readsV4.get() <= ticks.get() && tables.readsV6.get() <= ticks.get(),
                "reads never exceed the tick count");
        assertTrue(tables.readsV4.get() >= 50, "the poller read the table on the ticks it made");
    }

    /** T2: after every watch has been stopped the reads stop within two ticks and stay constant. */
    @Test
    void readsNothingWhenIdle() throws InterruptedException {
        tables.set(header(), header6());
        List<CloseWatch> watches = new ArrayList<>();
        for (int i = 0; i < 20; i++) {
            watches.add(start(List.of(key(i), key6(i)), Ctx.background().withCancel()));
        }
        awaitScans(3);
        for (CloseWatch watch : watches) {
            watch.stop();
        }
        long v4AtStop = tables.readsV4.get();
        long v6AtStop = tables.readsV6.get();
        long until = System.nanoTime() + Duration.ofSeconds(1).toNanos();
        while (CloseWatch.pollerRunningForTest() && System.nanoTime() < until) {
            Thread.sleep(1);
        }
        long v4 = tables.readsV4.get();
        long v6 = tables.readsV6.get();
        Thread.sleep(300);
        System.out.printf("T2: reads after the last stop %d/%d, then %d/%d over 300 ms%n", v4 - v4AtStop,
                v6 - v6AtStop, tables.readsV4.get() - v4, tables.readsV6.get() - v6);
        assertTrue(v4 - v4AtStop <= 2 && v6 - v6AtStop <= 2, "reads stopped within two ticks");
        assertEquals(v4, tables.readsV4.get(), "no tcp read while idle");
        assertEquals(v6, tables.readsV6.get(), "no tcp6 read while idle");
        assertFalse(CloseWatch.pollerRunningForTest(), "the poller went idle");
        assertEquals(0, CloseWatch.registeredForTest());
    }

    /**
     * T3: among 50 watches only those whose row leaves ESTABLISHED are cancelled; a missing row, a row that stays
     * ESTABLISHED and a watch without keys never are.
     */
    @Test
    void cancelsExactlyTheClosedOnes() throws InterruptedException {
        String[] closedStates = {"02", "04", "06", "07", "08", "0A", "0B"};
        int n = 50;
        Ctx[] ctxs = new Ctx[n];
        long[] firedAt = new long[n];
        CountDownLatch closedFired = new CountDownLatch(20);
        StringBuilder before = new StringBuilder(header());
        StringBuilder after = new StringBuilder(header());
        for (int i = 0; i < n; i++) {
            ctxs[i] = Ctx.background().withCancel();
            int index = i;
            ctxs[i].addListener(() -> {
                firedAt[index] = System.nanoTime();
                if (index < 20) {
                    closedFired.countDown();
                }
            });
            if (i < 20) {
                before.append(row(i, key(i).local(), REMOTE, "01"));
                after.append(row(i, key(i).local(), REMOTE, closedStates[i % closedStates.length]));
            } else if (i < 40) {
                before.append(row(i, key(i).local(), REMOTE, "01"));
                after.append(row(i, key(i).local(), REMOTE, "01"));
            }
            // 40..44: no row at all; 45..49: no keys.
            start(i < 45 ? List.of(key(i)) : List.of(), ctxs[i]);
        }
        tables.set(before.toString(), header6());
        awaitScans(3);
        for (Ctx ctx : ctxs) {
            assertFalse(ctx.isDone(), "nothing closed yet");
        }
        long changed = System.nanoTime();
        tables.set(after.toString(), header6());
        assertTrue(closedFired.await(1, TimeUnit.SECONDS), "every closed row cancelled within 1 s");
        awaitScans(30);
        long worst = 0;
        List<Long> latencies = new ArrayList<>();
        for (int i = 0; i < n; i++) {
            if (i < 20) {
                assertTrue(ctxs[i].isDone(), "closed row " + i);
                long latency = TimeUnit.NANOSECONDS.toMicros(firedAt[i] - changed);
                latencies.add(latency);
                worst = Math.max(worst, latency);
            } else {
                assertFalse(ctxs[i].isDone(), "watch " + i + " must not be cancelled");
            }
        }
        System.out.printf("T3: latencies (us) %s, worst %d%n", latencies, worst);
        assertTrue(worst <= 1_000_000, "worst latency within 1 s");
    }

    /** T3, failed reads: a table that cannot be read counts as empty for that tick, so nothing is cancelled. */
    @Test
    void failedReadIsAnEmptyTable() throws InterruptedException {
        Ctx ctx = Ctx.background().withCancel();
        tables.set(header() + row(0, key(0).local(), REMOTE, "08"), header6());
        tables.fail = true;
        start(List.of(key(0)), ctx);
        awaitScans(10);
        assertFalse(ctx.isDone(), "an unreadable table never cancels");
        tables.fail = false;
        assertTrue(ctx.awaitDone(Duration.ofSeconds(1)), "cancelled once the table reads again");
    }

    /** T3 on the production path: real {@code /proc/net} tables and keys built from a request's addresses. */
    @Test
    void realTablesCancelOnlyTheDepartedClient() throws Exception {
        resetSeams();
        CloseWatch.afterScanForTest = scans::incrementAndGet;
        try (ServerSocket server = new ServerSocket()) {
            server.bind(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0));
            Socket leaving = new Socket(InetAddress.getLoopbackAddress(), server.getLocalPort());
            Socket leavingServer = server.accept();
            Socket staying = new Socket(InetAddress.getLoopbackAddress(), server.getLocalPort());
            Socket stayingServer = server.accept();
            try {
                Ctx leavingCtx = Ctx.background().withCancel();
                Ctx stayingCtx = Ctx.background().withCancel();
                started.add(CloseWatch.start(request(leavingServer), leavingCtx));
                started.add(CloseWatch.start(request(stayingServer), stayingCtx));
                awaitScans(5);
                assertFalse(leavingCtx.isDone());
                assertFalse(stayingCtx.isDone());
                long closed = System.nanoTime();
                leaving.close();
                assertTrue(leavingCtx.awaitDone(Duration.ofSeconds(2)), "the departed client is noticed");
                System.out.printf("T3 real tables: noticed after %d us%n",
                        TimeUnit.NANOSECONDS.toMicros(System.nanoTime() - closed));
                awaitScans(10);
                assertFalse(stayingCtx.isDone(), "a connection that stays ESTABLISHED is not cancelled");
            } finally {
                leaving.close();
                leavingServer.close();
                staying.close();
                stayingServer.close();
            }
        }
    }

    /**
     * T4: 10,000 watches whose rows turn closed while {@code stop()} runs concurrently. Each ends in exactly one of
     * two outcomes: stop won and the context is never cancelled, or the poller won and the cancel's listener had run
     * (or the 200 ms bound had passed) when stop returned. The hook widens the window between decision and cancel.
     * This observes "no cancel after stop() returns"; that the decision itself is one compare-and-set on each side is
     * checked by reading the code (a non-atomic read-then-write window is too narrow for this test to hit).
     */
    @Test
    void stopAndFireDecideOnce() throws InterruptedException {
        int rounds = 100;
        int perRound = 100;
        CloseWatch.beforeCancelForTest = () -> spin(ThreadLocalRandom.current().nextLong(500_000));
        String established = rows(perRound, "01");
        String closed = rows(perRound, "06");
        tables.set(established, header6());
        start(List.of(new CloseWatch.TcpKey(false, "0100007F:0001", REMOTE)), Ctx.background().withCancel());
        int stopWon = 0;
        int pollerWon = 0;
        int boundHit = 0;
        List<String> violations = new ArrayList<>();
        for (int round = 0; round < rounds; round++) {
            tables.set(established, header6());
            Ctx[] ctxs = new Ctx[perRound];
            CloseWatch[] watches = new CloseWatch[perRound];
            AtomicInteger[] cancels = new AtomicInteger[perRound];
            for (int i = 0; i < perRound; i++) {
                ctxs[i] = Ctx.background().withCancel();
                cancels[i] = new AtomicInteger();
                AtomicInteger count = cancels[i];
                ctxs[i].addListener(count::incrementAndGet);
                watches[i] = CloseWatch.start(List.of(key(i)), ctxs[i]);
            }
            awaitScans(2);
            boolean[] returnedAtReturn = new boolean[perRound];
            long[] stopNanos = new long[perRound];
            CountDownLatch go = new CountDownLatch(1);
            Thread[] stoppers = new Thread[perRound];
            for (int i = 0; i < perRound; i++) {
                int index = i;
                long delay = ThreadLocalRandom.current().nextLong(15_000_000L);
                stoppers[i] = Thread.ofVirtual().start(() -> {
                    awaitQuietly(go);
                    LockSupport.parkNanos(delay);
                    long t0 = System.nanoTime();
                    watches[index].stop();
                    stopNanos[index] = System.nanoTime() - t0;
                    // The listener has run (not merely the context marked done): ctx.cancel() publishes the
                    // cause before it runs listeners, and stop() must wait for the cancel to return.
                    returnedAtReturn[index] = cancels[index].get() == 1;
                });
            }
            // The next pass, at most one tick away, sees the closed rows while the stops are spread over 1.5 ticks.
            tables.set(closed, header6());
            go.countDown();
            for (Thread stopper : stoppers) {
                stopper.join();
            }
            awaitScans(3);
            for (int i = 0; i < perRound; i++) {
                boolean finalDone = ctxs[i].isDone();
                if (cancels[i].get() > 1) {
                    violations.add("round " + round + " watch " + i + ": cancelled twice");
                } else if (!finalDone) {
                    stopWon++;
                } else if (returnedAtReturn[i]) {
                    pollerWon++;
                } else if (stopNanos[i] >= 200_000_000L) {
                    pollerWon++;
                    boundHit++;
                } else {
                    violations.add("round " + round + " watch " + i + ": cancelled after stop() returned in "
                            + TimeUnit.NANOSECONDS.toMicros(stopNanos[i]) + " us");
                }
            }
        }
        System.out.printf("T4: %d iterations, stop won %d, poller won %d (200 ms bound %d), violations %d%n",
                rounds * perRound, stopWon, pollerWon, boundHit, violations.size());
        assertEquals(List.of(), violations.subList(0, Math.min(10, violations.size())));
        assertEquals(rounds * perRound, stopWon + pollerWon);
        assertTrue(stopWon > 0 && pollerWon > 0, "both outcomes were exercised");
    }

    /** T5: A's cancel listener blocks for 500 ms; B, closed in the same tick, is still cancelled within 100 ms. */
    @Test
    void slowCancelDoesNotHoldUpOthers() throws InterruptedException {
        isolation(() -> sleepQuietly(500));
    }

    /** T5, second case: A's cancel listener throws. */
    @Test
    void throwingCancelDoesNotHoldUpOthers() throws InterruptedException {
        isolation(() -> {
            throw new IllegalStateException("listener failure (expected by the test)");
        });
    }

    private void isolation(Runnable listenerOfA) throws InterruptedException {
        String keyA = key(1).local();
        String keyB = key(2).local();
        tables.set(header() + row(1, keyA, REMOTE, "01") + row(2, keyB, REMOTE, "01"), header6());
        Ctx a = Ctx.background().withCancel();
        Ctx b = Ctx.background().withCancel();
        AtomicLong bAt = new AtomicLong();
        CountDownLatch bFired = new CountDownLatch(1);
        a.addListener(listenerOfA);
        b.addListener(() -> {
            bAt.set(System.nanoTime());
            bFired.countDown();
        });
        start(List.of(key(1)), a);
        start(List.of(key(2)), b);
        start(List.of(key(3)), Ctx.background().withCancel());
        awaitScans(3);
        long changed = System.nanoTime();
        tables.set(header() + row(1, keyA, REMOTE, "08") + row(2, keyB, REMOTE, "08"), header6());
        // Ctx wakes waiters before it runs listeners, so wait for B's listener rather than for B to be done.
        assertTrue(bFired.await(2, TimeUnit.SECONDS), "B cancelled");
        long latency = TimeUnit.NANOSECONDS.toMillis(bAt.get() - changed);
        assertTrue(latency >= 0, "B's listener ran after the row change");
        System.out.printf("T5: B cancelled %d ms after its row changed%n", latency);
        assertTrue(latency <= 100, "B cancelled within 100 ms of its row change, was " + latency + " ms");
        assertTrue(a.isDone(), "A cancelled");
        long before = scans.get();
        awaitScans(3);
        assertTrue(scans.get() >= before + 3, "the poller keeps polling");
    }

    /**
     * T6: 10,000 cycles in which the registry goes from empty to one watch whose row is already closed, racing the
     * poller's own idle decision. Each cycle registers a watch A that never closes; the poller stops A at the end of a
     * pass (from the scan hook), so the registry is empty and the poller will decide to go idle after its pause. The
     * test thread then starts watch B, whose row is already closed, after a delay from that stop, without
     * synchronising with the poller, so B's {@code start} lands before, during and after the idle decision: odd cycles
     * pick the delay anywhere in 3 ticks, even cycles within half a tick of the moment this host's poller was measured
     * (200 calibration cycles, median) to publish that it is idle. B must be cancelled within 1 s. A second part
     * repeats 2,000 cycles that start B only once the old poller has published that it is idle, which exercises the
     * relaunch path rather than the race.
     */
    @Test
    void noLostWakeUp() throws InterruptedException {
        long tick = 100_000L;
        CloseWatch.tickNanosForTest = tick;
        CloseWatch.TcpKey open = key(0);
        CloseWatch.TcpKey closed = key(1);
        tables.set(header() + row(0, open.local(), REMOTE, "01") + row(1, closed.local(), REMOTE, "06"), header6());
        AtomicReference<CloseWatch> toStop = new AtomicReference<>();
        AtomicLong stoppedAt = new AtomicLong();
        Semaphore stopped = new Semaphore(0);
        CloseWatch.afterScanForTest = () -> {
            CloseWatch a = toStop.getAndSet(null);
            if (a != null) {
                a.stop();
                stoppedAt.set(System.nanoTime());
                stopped.release();
            }
        };
        // Calibration: how long after the last stop this host's poller publishes that it is idle (reading the flag
        // takes the registry lock, so these cycles only measure and do not race).
        long[] idleAfter = new long[200];
        for (int i = 0; i < idleAfter.length; i++) {
            toStop.set(CloseWatch.start(List.of(open), Ctx.background().withCancel()));
            assertTrue(stopped.tryAcquire(1, TimeUnit.SECONDS), "calibration " + i + ": the poller scanned A");
            long until = System.nanoTime() + Duration.ofSeconds(1).toNanos();
            while (CloseWatch.pollerRunningForTest()) {
                if (System.nanoTime() > until) {
                    fail("calibration " + i + ": the poller did not go idle within 1 s");
                }
                Thread.onSpinWait();
            }
            idleAfter[i] = System.nanoTime() - stoppedAt.get();
        }
        Arrays.sort(idleAfter);
        long centre = idleAfter[idleAfter.length / 2];
        int cycles = 10_000;
        int aimed = 0;
        for (int i = 0; i < cycles; i++) {
            CloseWatch a = CloseWatch.start(List.of(open), Ctx.background().withCancel());
            toStop.set(a);
            assertTrue(stopped.tryAcquire(1, TimeUnit.SECONDS), "cycle " + i + ": the poller scanned A");
            // Odd cycles: anywhere in 3 ticks after the stop. Even cycles: within half a tick of the calibrated idle
            // decision, where a start that the idle check could lose would land.
            long delay = i % 2 == 1 ? ThreadLocalRandom.current().nextLong(3 * tick)
                    : Math.max(0, centre - tick / 2 + ThreadLocalRandom.current().nextLong(tick));
            aimed += i % 2 == 0 ? 1 : 0;
            spin(stoppedAt.get() + delay - System.nanoTime());
            raceOne(i, "racing, " + delay / 1000 + " us after the last stop", closed);
        }
        CloseWatch.afterScanForTest = null;
        int relaunches = 2_000;
        for (int i = 0; i < relaunches; i++) {
            await(Duration.ofSeconds(1), () -> !CloseWatch.pollerRunningForTest(), "the poller published idle");
            raceOne(i, "after idle", closed);
        }
        System.out.printf("T6: idle published %d us (median) after the last stop; %d racing cycles (%d aimed at it),"
                + " %d after idle, every watch cancelled%n", centre / 1000, cycles, aimed, relaunches);
    }

    private static void raceOne(int cycle, String how, CloseWatch.TcpKey closed) throws InterruptedException {
        Ctx ctx = Ctx.background().withCancel();
        CloseWatch watch = CloseWatch.start(List.of(closed), ctx);
        boolean cancelled = ctx.awaitDone(Duration.ofSeconds(1));
        watch.stop();
        if (!cancelled) {
            fail("cycle " + cycle + " (" + how + "): the watch was not cancelled within 1 s (lost wake-up)");
        }
    }

    /** T7: with 200 registered watches exactly one live thread is named req-close, and it is virtual. */
    @Test
    void onePollerThread() {
        tables.set(header(), header6());
        for (int i = 0; i < 200; i++) {
            start(List.of(key(i), key6(i)), Ctx.background().withCancel());
        }
        awaitScans(3);
        List<Boolean> pollers = reqCloseThreads();
        System.out.printf("T7: req-close threads with 200 watches: %s%n", pollers);
        assertEquals(List.of(true), pollers, "exactly one virtual req-close thread");
        for (CloseWatch watch : started) {
            watch.stop();
        }
        started.clear();
        await(Duration.ofSeconds(2), () -> reqCloseThreads().isEmpty(), "no req-close thread once idle");
    }

    // ---- helpers ----

    private CloseWatch start(List<CloseWatch.TcpKey> keys, Ctx ctx) {
        CloseWatch watch = CloseWatch.start(keys, ctx);
        started.add(watch);
        return watch;
    }

    private void awaitScans(int more) {
        long target = scans.get() + more;
        await(Duration.ofSeconds(5), () -> scans.get() >= target, more + " more scans");
    }

    private static void resetSeams() {
        CloseWatch.tablesForTest = null;
        CloseWatch.tickNanosForTest = 0;
        CloseWatch.afterScanForTest = null;
        CloseWatch.beforeCancelForTest = null;
        CloseWatch.onIdleForTest = null;
    }

    private static void awaitIdle() {
        await(Duration.ofSeconds(5),
                () -> CloseWatch.registeredForTest() == 0 && !CloseWatch.pollerRunningForTest()
                        && reqCloseThreads().isEmpty(),
                "no registered watch and no req-close thread");
    }

    private static void await(Duration budget, BooleanSupplier condition, String what) {
        long until = System.nanoTime() + budget.toNanos();
        while (!condition.getAsBoolean()) {
            if (System.nanoTime() > until) {
                fail("timed out waiting for " + what);
            }
            LockSupport.parkNanos(1_000_000L);
        }
    }

    private static void spin(long nanos) {
        long until = System.nanoTime() + nanos;
        while (System.nanoTime() < until) {
            Thread.onSpinWait();
        }
    }

    private static void sleepQuietly(long millis) {
        try {
            Thread.sleep(millis);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static void awaitQuietly(CountDownLatch latch) {
        try {
            latch.await();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    /** Virtual flag of each live thread named req-close, read from the JVM's JSON thread dump. */
    private static List<Boolean> reqCloseThreads() {
        Path directory = null;
        try {
            directory = Files.createTempDirectory("close-watch-threads");
            Path dump = directory.resolve("threads.json");
            ManagementFactory.getPlatformMXBean(HotSpotDiagnosticMXBean.class)
                    .dumpThreads(dump.toString(), HotSpotDiagnosticMXBean.ThreadDumpFormat.JSON);
            String[] threads = Files.readString(dump).split("\"tid\":");
            List<Boolean> found = new ArrayList<>();
            for (int i = 1; i < threads.length; i++) {
                String thread = threads[i];
                int stack = thread.indexOf("\"stack\"");
                String head = stack < 0 ? thread : thread.substring(0, stack);
                Matcher name = NAME.matcher(head);
                if (name.find() && "req-close".equals(name.group(1))) {
                    found.add(VIRTUAL.matcher(head).find());
                }
            }
            return found;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        } finally {
            if (directory != null) {
                try {
                    Files.deleteIfExists(directory.resolve("threads.json"));
                    Files.deleteIfExists(directory);
                } catch (IOException ignored) {
                    // A temp file left behind does not change the result.
                }
            }
        }
    }

    private static HttpServletRequest request(Socket accepted) {
        return (HttpServletRequest) Proxy.newProxyInstance(CloseWatchPollerTest.class.getClassLoader(),
                new Class<?>[] {HttpServletRequest.class}, (proxy, method, args) -> switch (method.getName()) {
                    case "getLocalAddr" -> accepted.getLocalAddress().getHostAddress();
                    case "getRemoteAddr" -> accepted.getInetAddress().getHostAddress();
                    case "getLocalPort" -> accepted.getLocalPort();
                    case "getRemotePort" -> accepted.getPort();
                    default -> throw new UnsupportedOperationException(method.getName());
                });
    }

    private static CloseWatch.TcpKey key(int i) {
        return new CloseWatch.TcpKey(false, String.format("0100007F:%04X", 1000 + i), REMOTE);
    }

    private static CloseWatch.TcpKey key6(int i) {
        return new CloseWatch.TcpKey(true, String.format("0000000000000000FFFF00000100007F:%04X", 1000 + i), REMOTE6);
    }

    private static String rows(int n, String state) {
        StringBuilder table = new StringBuilder(header());
        for (int i = 0; i < n; i++) {
            table.append(row(i, key(i).local(), REMOTE, state));
        }
        return table.toString();
    }

    private static String header() {
        return "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n";
    }

    private static String header6() {
        return "  sl  local_address                         remote_address                        st tx_queue rx_queue"
                + " tr tm->when retrnsmt   uid  timeout inode\n";
    }

    private static String row(int sl, String local, String remote, String state) {
        String body = String.format(
                "%4d: %s %s %s 00000000:00000000 00:00000000 00000000  1000        0 %d 1 0000000000000000 20 4 30 10 -1",
                sl, local, remote, state, 10_000 + sl);
        return body + "\n";
    }

    /** Table seam: two swappable tables, read counters and a failure switch. */
    private static final class FakeTables implements CloseWatch.Tables {
        private final AtomicReferenceArray<String> current = new AtomicReferenceArray<>(new String[] {"", ""});
        private final AtomicLong readsV4 = new AtomicLong();
        private final AtomicLong readsV6 = new AtomicLong();
        private volatile boolean fail;

        void set(String tcp, String tcp6) {
            current.set(0, tcp);
            current.set(1, tcp6);
        }

        @Override
        public String read(boolean v6) throws IOException {
            (v6 ? readsV6 : readsV4).incrementAndGet();
            if (fail) {
                throw new IOException("unreadable (test)");
            }
            return current.get(v6 ? 1 : 0);
        }
    }
}
