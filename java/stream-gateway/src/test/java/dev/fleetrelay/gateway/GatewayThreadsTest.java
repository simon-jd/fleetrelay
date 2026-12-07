package dev.fleetrelay.gateway;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Supplier;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

/** The gateway's {@code fleetrelay.threads} reader, the pids budget and the platform-only pools (design §3.1, §3.5, §3.6). */
@Timeout(60)
class GatewayThreadsTest {

    @TempDir
    Path dir;

    // ------------------------------------------------------------------ the reader

    @Test
    void parseAcceptsOnlyTheTwoValues() {
        assertThat(GatewayThreads.parse(null)).isEqualTo(ThreadModel.VIRTUAL);
        assertThat(GatewayThreads.parse("virtual")).isEqualTo(ThreadModel.VIRTUAL);
        assertThat(GatewayThreads.parse("platform")).isEqualTo(ThreadModel.PLATFORM);
        for (String bad : List.of("", "Platform", "VIRTUAL", " platform", "platform ", "bogus")) {
            assertThatThrownBy(() -> GatewayThreads.parse(bad))
                    .isInstanceOf(IllegalStateException.class)
                    .hasMessage("fleetrelay.threads must be virtual or platform, got \"" + bad + "\"");
        }
    }

    @Test
    void readerCachesAValidValueAndRejectsAnInvalidOneOnEveryCall() {
        AtomicInteger reads = new AtomicInteger();
        AtomicReference<String> value = new AtomicReference<>("platform");
        Supplier<String> source = () -> {
            reads.incrementAndGet();
            return value.get();
        };
        GatewayThreads.Reader reader = new GatewayThreads.Reader(source);
        assertThat(reader.get()).isEqualTo(ThreadModel.PLATFORM);
        value.set("virtual");
        assertThat(reader.get()).isEqualTo(ThreadModel.PLATFORM);
        assertThat(reads).hasValue(1);

        GatewayThreads.Reader unset = new GatewayThreads.Reader(() -> null);
        assertThat(unset.get()).isEqualTo(ThreadModel.VIRTUAL);

        AtomicInteger badReads = new AtomicInteger();
        GatewayThreads.Reader bad = new GatewayThreads.Reader(() -> {
            badReads.incrementAndGet();
            return "bogus";
        });
        for (int i = 0; i < 3; i++) {
            assertThatThrownBy(bad::get).isExactlyInstanceOf(IllegalStateException.class);
        }
        assertThat(badReads).hasValue(3);
    }

    @Test
    void theJvmModeMatchesTheProperty() {
        assertThat(GatewayThreads.mode()).isEqualTo(GatewayThreads.parse(System.getProperty("fleetrelay.threads")));
    }

    // ------------------------------------------------------------------ the budget

    @Test
    void budgetFormulaAtTheLabAndTheOverrides() {
        assertThat(GatewayThreads.LAB_BUDGET).isEqualTo(new GatewayThreads.Budget(16, 30));
        assertThat(GatewayThreads.Budget.forPids(128)).isEqualTo(new GatewayThreads.Budget(16, 30));
        assertThat(GatewayThreads.Budget.forPids(1_145)).isEqualTo(new GatewayThreads.Budget(63, 1_000));
        assertThat(GatewayThreads.Budget.forPids(5_395)).isEqualTo(new GatewayThreads.Budget(313, 5_000));
        assertThat(GatewayThreads.Budget.unlimited()).isEqualTo(new GatewayThreads.Budget(61, 963));
        assertThat(GatewayThreads.Budget.forPids(107)).isEqualTo(new GatewayThreads.Budget(16, 9));
        assertThat(GatewayThreads.Budget.forPids(106)).isEqualTo(new GatewayThreads.Budget(16, 8));
    }

    @Test
    void containerRootReadsItsOwnPidsMax() throws IOException {
        assertThat(budget("0::/\n", "128\n")).isEqualTo(GatewayThreads.LAB_BUDGET);
        assertThat(budget("0::/\n", "1145\n")).isEqualTo(new GatewayThreads.Budget(63, 1_000));
        assertThat(budget("0::/\n", "max\n")).isEqualTo(GatewayThreads.Budget.unlimited());
        assertThat(budget("0::/\n", "garbage\n")).isEqualTo(GatewayThreads.LAB_BUDGET);
        assertThat(budget("0::/\n", "")).isEqualTo(GatewayThreads.LAB_BUDGET);
        assertThat(budget("0::/\n", null)).isEqualTo(GatewayThreads.LAB_BUDGET);
    }

    @Test
    void everyOtherCaseIsTheLabLimit() throws IOException {
        // A host process under a user session: its pids.max is a host value, never used.
        assertThat(budget("0::/user.slice/user-1000.slice/session-2.scope\n", "151266\n"))
                .isEqualTo(GatewayThreads.LAB_BUDGET);
        // cgroup v1: no 0:: line.
        assertThat(budget("12:pids:/\n11:memory:/\n", "4000\n")).isEqualTo(GatewayThreads.LAB_BUDGET);
        // Hybrid: a 0:: line among v1 lines.
        assertThat(budget("1:name=systemd:/\n0::/\n", "4000\n")).isEqualTo(GatewayThreads.LAB_BUDGET);
        // Missing /proc/self/cgroup.
        assertThat(GatewayThreads.budgetFrom(dir.resolve("absent"), dir)).isEqualTo(GatewayThreads.LAB_BUDGET);
    }

    @Test
    void platformRefusesABudgetBelowTheLabNeed() {
        assertThatThrownBy(() -> new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.Budget.forPids(106)))
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("8 session threads");
        GatewayThreads at107 = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.Budget.forPids(107));
        try {
            assertThat(at107.availableSessionPermits()).isEqualTo(9);
        } finally {
            at107.destroy();
        }
    }

    // ------------------------------------------------------------------ default mode creates nothing

    @Test
    void defaultModeHoldsOnlyTheMode() throws Exception {
        int before = platformThreadCount();
        GatewayThreads threads = new GatewayThreads(ThreadModel.VIRTUAL, null);
        assertThat(threads.model()).isEqualTo(ThreadModel.VIRTUAL);
        assertThat(threads.budget()).isNull();
        assertThat(threads.availableSessionPermits()).isEqualTo(-1);
        assertThatThrownBy(threads::heartbeat).isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(threads::watchTick).isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(threads::watchGets).isInstanceOf(IllegalStateException.class);
        assertThatThrownBy(threads::newTomcatPool).isInstanceOf(IllegalStateException.class);
        assertThat(platformThreadCount()).isEqualTo(before);

        GatewayThreads.SessionThread session = threads.sessionThread("connect-x", () -> { });
        assertThat(session.thread().isVirtual()).isTrue();
        assertThat(session.thread().getName()).isEqualTo("connect-x");
        assertThat(session.thread().getState()).isEqualTo(Thread.State.NEW);
        threads.destroy();
    }

    @Test
    void forJvmInTheDefaultModeReadsNoFile() {
        if (GatewayThreads.mode().isVirtual()) {
            GatewayThreads threads = GatewayThreads.forJvm();
            assertThat(threads.model()).isEqualTo(ThreadModel.VIRTUAL);
            assertThat(threads.budget()).isNull();
        } else {
            GatewayThreads threads = GatewayThreads.forJvm();
            try {
                assertThat(threads.budget()).isEqualTo(GatewayThreads.LAB_BUDGET);
            } finally {
                threads.destroy();
            }
        }
    }

    // ------------------------------------------------------------------ platform pools

    @Test
    void platformPoolsArePrestartedDaemonThreads() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        try {
            ScheduledThreadPoolExecutor heartbeat = (ScheduledThreadPoolExecutor) threads.heartbeat();
            ScheduledThreadPoolExecutor tick = (ScheduledThreadPoolExecutor) threads.watchTick();
            ThreadPoolExecutor gets = (ThreadPoolExecutor) threads.watchGets();
            assertThat(heartbeat.getPoolSize()).isEqualTo(1);
            assertThat(tick.getPoolSize()).isEqualTo(1);
            assertThat(gets.getPoolSize()).isEqualTo(GatewayThreads.WATCH_GET_THREADS);
            assertThat(threadOf(heartbeat)).satisfies(t -> {
                assertThat(t.isVirtual()).isFalse();
                assertThat(t.isDaemon()).isTrue();
                assertThat(t.getName()).isEqualTo("connect-heartbeat");
            });
            assertThat(threadOf(tick).getName()).isEqualTo("ws-watch-tick");
            assertThat(threadOf(gets).getName()).startsWith("ws-watch-get-");
            ThreadPoolExecutor tomcat = threads.newTomcatPool();
            try {
                assertThat(tomcat.getPoolSize()).isEqualTo(24);
                assertThat(threadOf(tomcat).getName()).startsWith("http-pt-");
                assertThat(threadOf(tomcat).isDaemon()).isTrue();
            } finally {
                tomcat.shutdown();
            }
        } finally {
            threads.destroy();
        }
    }

    @Test
    void sessionThreadsUseThePermitBudget() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.Budget.forPids(107));
        CountDownLatch release = new CountDownLatch(1);
        List<Thread> started = new ArrayList<>();
        try {
            for (int i = 0; i < 9; i++) {
                GatewayThreads.SessionThread session = threads.sessionThread("connect-" + i, () -> await(release));
                assertThat(session.thread().isVirtual()).isFalse();
                assertThat(session.thread().isDaemon()).isTrue();
                assertThat(session.thread().getName()).isEqualTo("connect-" + i);
                session.start();
                started.add(session.thread());
            }
            assertThat(threads.availableSessionPermits()).isZero();
            assertThatThrownBy(() -> threads.sessionThread("connect-10", () -> { }))
                    .isInstanceOf(ThreadLimitException.class)
                    .isInstanceOf(java.util.concurrent.RejectedExecutionException.class);
            release.countDown();
            for (Thread t : started) {
                t.join(5_000);
            }
            awaitPermits(threads, 9);
        } finally {
            release.countDown();
            threads.destroy();
        }
    }

    @Test
    void aThrowingBodyReleasesItsPermitOnce() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        try {
            Thread.UncaughtExceptionHandler quiet = (t, e) -> { };
            GatewayThreads.SessionThread session = threads.sessionThread("connect-throw", () -> {
                throw new IllegalStateException("boom");
            });
            session.thread().setUncaughtExceptionHandler(quiet);
            session.start();
            session.thread().join(5_000);
            awaitPermits(threads, 30);
        } finally {
            threads.destroy();
        }
    }

    @Test
    void aFailedStartReleasesThePermitExactlyOnce() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        CountDownLatch release = new CountDownLatch(1);
        try {
            GatewayThreads.SessionThread session = threads.sessionThread("connect-fail", () -> await(release));
            assertThat(threads.availableSessionPermits()).isEqualTo(29);
            // Started outside the wrapper, so the wrapper's start() fails with IllegalThreadStateException.
            session.thread().start();
            assertThatThrownBy(session::start)
                    .isInstanceOf(ThreadLimitException.class)
                    .hasCauseInstanceOf(IllegalThreadStateException.class);
            assertThat(threads.availableSessionPermits()).isEqualTo(30);
            release.countDown();
            session.thread().join(5_000);
            // The body's finally does not release a second time.
            assertThat(threads.availableSessionPermits()).isEqualTo(30);
        } finally {
            release.countDown();
            threads.destroy();
        }
    }

    // ------------------------------------------------------------------ destroy (design §3.6)

    @Test
    void destroyShutsDownWithoutInterruptOrWait() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        CountDownLatch running = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicReference<Boolean> interrupted = new AtomicReference<>();
        threads.watchGets().submit(() -> {
            running.countDown();
            await(release);
            interrupted.set(Thread.currentThread().isInterrupted());
        });
        assertThat(running.await(5, TimeUnit.SECONDS)).isTrue();
        AtomicInteger ticks = new AtomicInteger();
        threads.heartbeat().scheduleWithFixedDelay(ticks::incrementAndGet, 1, 1, TimeUnit.HOURS);
        threads.watchTick().schedule(ticks::incrementAndGet, 1, TimeUnit.HOURS);

        long start = System.nanoTime();
        threads.destroy();
        assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start)).isLessThan(1_000);
        assertThat(threads.heartbeat().isShutdown()).isTrue();
        assertThat(threads.watchTick().isShutdown()).isTrue();
        assertThat(threads.watchGets().isShutdown()).isTrue();
        // Pending delayed and periodic tasks are dropped; the schedulers terminate at once.
        assertThat(threads.heartbeat().awaitTermination(5, TimeUnit.SECONDS)).isTrue();
        assertThat(threads.watchTick().awaitTermination(5, TimeUnit.SECONDS)).isTrue();
        assertThat(ticks).hasValue(0);
        // The running GET was not interrupted and completes.
        assertThat(threads.watchGets().isTerminated()).isFalse();
        release.countDown();
        assertThat(threads.watchGets().awaitTermination(5, TimeUnit.SECONDS)).isTrue();
        assertThat(interrupted.get()).isFalse();
    }

    @Test
    void afterDestroyANewPulseRunsWithoutATicker() throws Exception {
        GatewayThreads threads = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        threads.destroy();
        dev.fleetrelay.gateway.connect.PulseProbe probe =
                dev.fleetrelay.gateway.connect.PulseProbe.start(threads, java.time.Duration.ofMillis(20));
        Thread.sleep(100);
        assertThat(probe.poll()).isFalse();
        probe.stop();
    }

    // ------------------------------------------------------------------ helpers

    private GatewayThreads.Budget budget(String cgroup, String pidsMax) throws IOException {
        Path root = Files.createTempDirectory(dir, "cg");
        Path proc = root.resolve("cgroup");
        Files.writeString(proc, cgroup, StandardCharsets.UTF_8);
        if (pidsMax != null) {
            Files.writeString(root.resolve("pids.max"), pidsMax, StandardCharsets.UTF_8);
        }
        return GatewayThreads.budgetFrom(proc, root);
    }

    private static Thread threadOf(ThreadPoolExecutor pool) throws Exception {
        AtomicReference<Thread> seen = new AtomicReference<>();
        pool.submit(() -> seen.set(Thread.currentThread())).get(5, TimeUnit.SECONDS);
        return seen.get();
    }

    /** Live platform threads with a name a platform-mode pool would use. */
    private static int platformThreadCount() {
        return (int) Thread.getAllStackTraces().keySet().stream()
                .map(Thread::getName)
                .filter(n -> n.equals("connect-heartbeat") || n.equals("ws-watch-tick") || n.startsWith("ws-watch-get-")
                        || n.startsWith("http-pt-") || n.startsWith("grpc-pt-"))
                .count();
    }

    private static void awaitPermits(GatewayThreads threads, int expected) throws InterruptedException {
        long deadline = System.nanoTime() + TimeUnit.SECONDS.toNanos(5);
        while (threads.availableSessionPermits() != expected && System.nanoTime() < deadline) {
            Thread.sleep(5);
        }
        assertThat(threads.availableSessionPermits()).isEqualTo(expected);
    }

    private static void await(CountDownLatch latch) {
        try {
            latch.await();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }
}
