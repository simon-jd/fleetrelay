package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.config.ListenAddress;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.core.model.RetryCandidate;
import dev.fleetrelay.store.OutboxStats;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import java.net.http.HttpResponse;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;

/**
 * P5-3 sites D2 (the dispatcher's Tomcat executor) and D3 (the /readyz and /metrics workers) in both thread models,
 * with the mode passed explicitly; the property is unset in this JVM, so the three-argument start is the default.
 */
@Timeout(60)
class DispatcherHttpThreadsTest {

    @Test
    void unsetPropertyMeansVirtual() {
        assertThat(System.getProperty(StoreThreads.PROPERTY)).isNull();
        assertThat(StoreThreads.mode()).isEqualTo(ThreadModel.VIRTUAL);
    }

    @Test
    void defaultModeKeepsTheVirtualExecutorAndWorkers() throws Exception {
        DispatcherHttp.Server server = DispatcherHttp.start(ListenAddress.parse("127.0.0.1:0"), new StubStore(),
                new Support.NoopRedis());
        try {
            assertThat(server.probes()).isNull();
            assertThat(server.executor()).isNotInstanceOf(ThreadPoolExecutor.class);
            Thread task = threadOf(server.executor());
            assertThat(task.isVirtual()).isTrue();
            assertThat(task.getName()).isEmpty();
            assertServes(server);
        } finally {
            server.shutdown();
        }
        assertThat(server.executor().isTerminated()).isTrue();
        Thread worker = workerThread(new DispatcherHttp(new StubStore(), new Support.NoopRedis()), "readyz");
        assertThat(worker.isVirtual()).isTrue();
        assertThat(worker.getName()).isEqualTo("readyz");
        Thread metrics = workerThread(new DispatcherHttp(new StubStore(), new Support.NoopRedis()), "metrics");
        assertThat(metrics.isVirtual()).isTrue();
        assertThat(metrics.getName()).isEqualTo("metrics");
    }

    @Test
    void platformModeUsesTwoFixedPrestartedPools() throws Exception {
        DispatcherHttp.Server server = DispatcherHttp.start(ListenAddress.parse("127.0.0.1:0"), new StubStore(),
                new Support.NoopRedis(), ThreadModel.PLATFORM);
        try {
            assertFixed((ThreadPoolExecutor) server.executor(), StoreThreads.DISPATCHER_HTTP_THREADS);
            assertFixed((ThreadPoolExecutor) server.probes(), StoreThreads.DISPATCHER_PROBE_THREADS);
            Thread task = threadOf(server.executor());
            assertThat(task.isVirtual()).isFalse();
            assertThat(task.isDaemon()).isTrue();
            assertThat(task.getName()).matches("dispatcher-http-[0-7]");
            Thread probe = threadOf(server.probes());
            assertThat(probe.isVirtual()).isFalse();
            assertThat(probe.isDaemon()).isTrue();
            assertThat(probe.getName()).matches("dispatcher-probe-[0-7]");
            assertServes(server);
        } finally {
            server.shutdown();
        }
    }

    /** A held /readyz runs on a probe-pool thread, its store call on a virtual {@code ctx-call} worker (AM1). */
    @Test
    void platformReadyzRunsOnTheProbePool(@TempDir Path dir) throws Exception {
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        StubStore store = new StubStore() {
            @Override
            public void ping() {
                entered.countDown();
                try {
                    release.await();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                }
            }
        };
        DispatcherHttp.Server server = DispatcherHttp.start(ListenAddress.parse("127.0.0.1:0"), store,
                new Support.NoopRedis(), ThreadModel.PLATFORM);
        try {
            CompletableFuture<HttpResponse<String>> ready = CompletableFuture.supplyAsync(
                    () -> Support.get("http://127.0.0.1:" + server.port() + "/readyz", Duration.ofSeconds(20)));
            assertThat(entered.await(10, TimeUnit.SECONDS)).isTrue();
            ThreadInventory dump = ThreadInventory.dumpSelf(dir.resolve("threads.json"));
            assertThat(dump.matching(t -> !t.virtual() && t.name().startsWith("dispatcher-probe-")
                    && t.stackContains("DispatcherHttp"))).hasSize(1);
            assertThat(dump.virtualCount("readyz")).isZero();
            assertThat(dump.matching(t -> t.virtual() && t.name().equals("ctx-call")
                    && t.stackContains("DispatcherHttpThreadsTest"))).hasSize(1);
            release.countDown();
            HttpResponse<String> reply = ready.get(20, TimeUnit.SECONDS);
            assertThat(reply.statusCode()).isEqualTo(200);
            assertThat(reply.body()).isEqualTo("{\"status\":\"ok\"}");
        } finally {
            release.countDown();
            server.shutdown();
        }
    }

    /**
     * Shutdown: Tomcat's executor is closed (it waits, interrupts nothing) and the probe pool is shut down without a
     * wait or an interrupt, so a worker still running completes, as an unawaited virtual worker does by default.
     */
    @Test
    void platformShutdownNeitherWaitsForNorInterruptsAProbeWorker() throws Exception {
        DispatcherHttp.Server server = DispatcherHttp.start(ListenAddress.parse("127.0.0.1:0"), new StubStore(),
                new Support.NoopRedis(), ThreadModel.PLATFORM);
        CountDownLatch running = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicBoolean interrupted = new AtomicBoolean();
        CountDownLatch done = new CountDownLatch(1);
        ExecutorService probes = server.probes();
        probes.execute(() -> {
            running.countDown();
            try {
                release.await();
            } catch (InterruptedException e) {
                interrupted.set(true);
            }
            done.countDown();
        });
        assertThat(running.await(5, TimeUnit.SECONDS)).isTrue();
        long started = System.nanoTime();
        server.shutdown();
        assertThat(Duration.ofNanos(System.nanoTime() - started)).isLessThan(Duration.ofSeconds(4));
        assertThat(server.executor().isTerminated()).isTrue();
        assertThat(probes.isShutdown()).isTrue();
        assertThat(probes.isTerminated()).isFalse();
        release.countDown();
        assertThat(done.await(5, TimeUnit.SECONDS)).isTrue();
        assertThat(interrupted).isFalse();
        assertThat(probes.awaitTermination(5, TimeUnit.SECONDS)).isTrue();
    }

    @Test
    void platformWorkerSubmitsToItsPool() throws Exception {
        ThreadPoolExecutor pool = DispatcherHttp.fixedPool(2, "dispatcher-probe-");
        try {
            Thread worker = workerThread(new DispatcherHttp(new StubStore(), new Support.NoopRedis(), pool), "readyz");
            assertThat(worker.isVirtual()).isFalse();
            assertThat(worker.getName()).matches("dispatcher-probe-[01]");
        } finally {
            pool.shutdown();
        }
    }

    private static void assertFixed(ThreadPoolExecutor pool, int size) {
        assertThat(pool.getCorePoolSize()).isEqualTo(size);
        assertThat(pool.getMaximumPoolSize()).isEqualTo(size);
        assertThat(pool.getPoolSize()).as("prestarted").isEqualTo(size);
        assertThat(pool.getQueue()).isInstanceOf(LinkedBlockingQueue.class);
    }

    private static void assertServes(DispatcherHttp.Server server) {
        String base = "http://127.0.0.1:" + server.port();
        HttpResponse<String> health = Support.get(base + "/healthz", Duration.ofSeconds(5));
        assertThat(health.statusCode()).isEqualTo(200);
        assertThat(health.body()).isEqualTo("{\"status\":\"ok\"}");
        HttpResponse<String> ready = Support.get(base + "/readyz", Duration.ofSeconds(5));
        assertThat(ready.statusCode()).isEqualTo(200);
        assertThat(ready.body()).isEqualTo("{\"status\":\"ok\"}");
        HttpResponse<String> metrics = Support.get(base + "/metrics", Duration.ofSeconds(5));
        assertThat(metrics.statusCode()).isEqualTo(200);
        assertThat(metrics.body()).isEqualTo(MetricsText.exposition(new OutboxStats(0, 0, 0.0)));
    }

    private static Thread threadOf(ExecutorService executor) throws Exception {
        return executor.submit(Thread::currentThread).get(5, TimeUnit.SECONDS);
    }

    private static Thread workerThread(DispatcherHttp servlet, String name) throws Exception {
        AtomicReference<Thread> seen = new AtomicReference<>();
        CountDownLatch ran = new CountDownLatch(1);
        servlet.worker(name, () -> {
            seen.set(Thread.currentThread());
            ran.countDown();
        });
        assertThat(ran.await(5, TimeUnit.SECONDS)).isTrue();
        return seen.get();
    }

    /** Answers {@code ping} and {@code outboxStats}; nothing else is called by the HTTP server. */
    static class StubStore implements DispatchStore {
        @Override
        public void ping() {}

        @Override
        public OutboxStats outboxStats() {
            return new OutboxStats(0, 0, 0.0);
        }

        @Override
        public List<OutboxItem> claimOutbox(int limit) {
            throw new UnsupportedOperationException();
        }

        @Override
        public void markOutboxPublished(String id, Instant now) {
            throw new UnsupportedOperationException();
        }

        @Override
        public boolean deliveryCurrent(Delivery delivery, Instant now) {
            throw new UnsupportedOperationException();
        }

        @Override
        public PrepareResult prepareOutboxCommand(String id, Instant now) {
            throw new UnsupportedOperationException();
        }

        @Override
        public CommandAttempt createAttempt(String id, String gateway, long generation, Instant routed,
                Instant deadline) {
            throw new UnsupportedOperationException();
        }

        @Override
        public List<RetryCandidate> listRetryCandidates(Instant now, int limit) {
            throw new UnsupportedOperationException();
        }

        @Override
        public DeadlineResolution resolveAttemptDeadline(String id, int maxAttempts, Instant now) {
            throw new UnsupportedOperationException();
        }

        @Override
        public boolean deferOutbox(OutboxItem item, Duration delay) {
            throw new UnsupportedOperationException();
        }
    }
}
