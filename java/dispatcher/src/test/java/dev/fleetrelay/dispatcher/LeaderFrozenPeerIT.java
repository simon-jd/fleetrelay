package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoSelect;
import dev.fleetrelay.runtime.GoTicker;
import dev.fleetrelay.runtime.WorkerGroup;
import dev.fleetrelay.store.DispatcherLeadership;
import dev.fleetrelay.store.PgUrl;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.net.InetSocketAddress;
import java.net.URI;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.Optional;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * A frozen leadership connection stops new publications. The pool stays on the direct URL. Negative controls are
 * test-local runners: the method passes only when that broken wiring trips the shared assertion.
 */
@Timeout(180)
@ResourceLock("fleetrelay-dispatcher-leadership")
class LeaderFrozenPeerIT {

    @Test
    void frozenLeadershipPublishesNothingThatStartsAfterLoss() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                FreezingTcpProxy proxy = FreezingTcpProxy.open(upstream(db.dsn))) {
            for (int i = 0; i < 64; i++) {
                String id = UUID.randomUUID().toString();
                db.jdbc.sql("INSERT INTO outbox(outbox_id,aggregate_id,kind,payload,business_key) "
                        + "VALUES(?::uuid,?, 'lease.changed','{}',?)")
                        .param(id).param("frozen-" + i).param("frozen-" + id).update();
            }
            CopyOnWriteArrayList<String> claimed = new CopyOnWriteArrayList<>();
            DispatchStore store = new Support.ForwardingStore(DispatchStore.of(db.store)) {
                @Override
                public List<OutboxItem> claimOutbox(int limit) {
                    List<OutboxItem> items = super.claimOutbox(limit);
                    for (OutboxItem item : items) {
                        claimed.add(item.id());
                    }
                    return items;
                }
            };
            RecordingRedis recording = new RecordingRedis(new LettuceRedisOps(redis.address), true);
            AtomicReference<String> listenerProblem = new AtomicReference<>();
            Ctx signal = Ctx.background().withCancel();
            signal.addListener(() -> {
                int inFlight = recording.inFlight.get();
                if (inFlight != 1) {
                    listenerProblem.set("inFlight " + inFlight);
                }
                recording.lostAt.compareAndSet(Long.MAX_VALUE, System.nanoTime());
            });
            CopyOnWriteArrayList<String> closeProblems = new CopyOnWriteArrayList<>();
            DispatcherLeadership acquired = DispatcherLeadership.tryAcquire(PgUrl.parse(proxied(db.dsn, proxy)))
                    .orElseThrow(() -> new AssertionError("leadership through the proxy was not acquired"));
            Leadership lead = new Leadership() {
                @Override
                public void check() {
                    acquired.check();
                }

                @Override
                public void close() {
                    WorkerGroup group = DispatcherLoop.current;
                    if (group == null) {
                        closeProblems.add("current");
                    } else {
                        if (group.joinedSnapshot().size() != 2) {
                            closeProblems.add("snapshot " + group.joinedSnapshot().size());
                        }
                        for (Thread thread : group.joinedSnapshot()) {
                            if (thread.isAlive()) {
                                closeProblems.add(thread.getName() + " alive");
                            }
                        }
                    }
                    if (recording.inFlight.get() != 0) {
                        closeProblems.add("inFlight " + recording.inFlight.get());
                    }
                    if (!signal.isDone()) {
                        closeProblems.add("signal");
                    }
                    acquired.close();
                }
            };
            AtomicReference<Throwable> boom = new AtomicReference<>();
            Thread loop = Thread.ofVirtual().name("dispatcher-loop").start(() -> {
                try {
                    DispatcherLoop.run(signal, store, lead, recording, DispatcherClock.INSTANCE, 3,
                            () -> Support.sleep(Duration.ofSeconds(1)));
                } catch (Throwable thrown) {
                    boom.set(thrown);
                }
            });
            try {
                long waitInFlight = System.nanoTime() + Duration.ofSeconds(10).toNanos();
                while (recording.inFlight.get() < 1 && System.nanoTime() < waitInFlight) {
                    Support.sleep(Duration.ofMillis(20));
                }
                assertThat(recording.inFlight.get()).isGreaterThanOrEqualTo(1);
                long frozenAt = System.nanoTime();
                proxy.freeze();
                long waitLoss = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                while (recording.lostAt.get() == Long.MAX_VALUE && System.nanoTime() < waitLoss) {
                    Support.sleep(Duration.ofMillis(20));
                }
                assertThat(recording.lostAt.get()).isNotEqualTo(Long.MAX_VALUE);
                assertThat(Duration.ofNanos(recording.lostAt.get() - frozenAt)).isLessThanOrEqualTo(Duration.ofSeconds(4));
                long joinEnd = System.nanoTime() + Duration.ofSeconds(20).toNanos();
                while (loop.isAlive() && System.nanoTime() < joinEnd) {
                    loop.join(Duration.ofMillis(200));
                }
                assertThat(loop.isAlive()).isFalse();
                assertThat(boom.get()).isNull();
                assertThat(listenerProblem.get()).isNull();
                assertThat(closeProblems).isEmpty();
                long lost = recording.lostAt.get();
                assertThat(recording.successStarts.stream().filter(started -> started > lost).count()).isZero();
                assertThat(recording.successStarts.stream().anyMatch(started -> started < frozenAt)).isTrue();
                List<String> missed = new ArrayList<>();
                for (String id : claimed) {
                    if (!recording.entered.contains(id)) {
                        missed.add(id);
                    }
                }
                assertThat(missed).isNotEmpty();
                for (String id : missed) {
                    Integer failures = db.jdbc.sql("SELECT publication_failures FROM outbox WHERE outbox_id=?::uuid")
                            .param(id).query(Integer.class).single();
                    Boolean published = db.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                            .param(id).query(Boolean.class).single();
                    assertThat(failures).isZero();
                    assertThat(published).isFalse();
                }
            } finally {
                signal.cancel();
                if (loop.isAlive()) {
                    loop.join(Duration.ofSeconds(5));
                }
                recording.close();
            }
        }
    }

    @Test
    void forkedProcessExitsWhenThePeerFreezes() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start();
                FreezingTcpProxy proxy = FreezingTcpProxy.open(upstream(db.dsn))) {
            int port = FreePort.ephemeral();
            ManagedProcess process = ManagedProcess.start(Support.launcher(), env(proxiedJdbc(db.dsn, proxy),
                    redis.address, port));
            try {
                process.awaitHttp200(URI.create("http://127.0.0.1:" + port + "/healthz"), Duration.ofSeconds(20));
                proxy.freeze();
                process.awaitLogLine("dispatcher leadership lost; stopping", Duration.ofSeconds(20));
                int code = Support.awaitExit(process, Duration.ofSeconds(20));
                assertThat(code).isZero();
            } finally {
                if (process.alive()) {
                    process.stop(Duration.ofSeconds(3));
                }
                process.close();
            }
            proxy.cut();
            Optional<DispatcherLeadership> recovered = Optional.empty();
            long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            while (recovered.isEmpty() && System.nanoTime() < end) {
                recovered = DispatcherLeadership.tryAcquire(PgUrl.parse(db.dsn));
                if (recovered.isEmpty()) {
                    Support.sleep(Duration.ofMillis(100));
                }
            }
            assertThat(recovered).isPresent();
            recovered.get().close();
        }
    }

    @Test
    void closeBeforeShutdownWhileDispatchIsInFlight() throws Exception {
        tripWithin(20, () -> {
            Ctx signal = Ctx.background().withCancel();
            AtomicInteger inFlight = new AtomicInteger();
            AtomicReference<Thread> dispatch = new AtomicReference<>();
            Leadership lead = drainingLead(dispatch, inFlight);
            WorkerGroup group = WorkerGroup.start(signal, () -> {});
            try {
                group.worker("dispatch", () -> {
                    dispatch.set(Thread.currentThread());
                    inFlight.set(1);
                    try {
                        Thread.sleep(30_000);
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                    } finally {
                        inFlight.set(0);
                    }
                });
                long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                while (inFlight.get() == 0 && System.nanoTime() < end) {
                    Support.sleep(Duration.ofMillis(5));
                }
                try {
                    lead.close();
                    throw new AssertionError("close returned");
                } catch (AssertionError tripped) {
                    signal.cancel();
                    group.shutdown();
                    throw tripped;
                }
            } finally {
                signal.cancel();
            }
        });
    }

    @Test
    void leadershipWorkerClosesWhileDispatchIsInFlight() throws Exception {
        tripWithin(20, () -> {
            Ctx signal = Ctx.background().withCancel();
            AtomicInteger inFlight = new AtomicInteger();
            AtomicReference<Thread> dispatch = new AtomicReference<>();
            Leadership lead = drainingLead(dispatch, inFlight);
            WorkerGroup group = WorkerGroup.start(signal, () -> {});
            group.worker("dispatch", () -> {
                dispatch.set(Thread.currentThread());
                inFlight.set(1);
                try {
                    Thread.sleep(30_000);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                } finally {
                    inFlight.set(0);
                }
            });
            group.worker("leadership", () -> {
                long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                while (inFlight.get() == 0 && System.nanoTime() < end) {
                    Support.sleep(Duration.ofMillis(5));
                }
                lead.close();
            });
            Support.sleep(Duration.ofMillis(500));
            group.shutdown();
        });
    }

    @Test
    void checkThatDoesNotCancelStillPublishes() throws Exception {
        QueueStore store = new QueueStore();
        RecordingRedis recording = new RecordingRedis(new Support.NoopRedis(), false);
        AtomicLong failedAt = new AtomicLong();
        Leadership lead = new Leadership() {
            @Override
            public void check() {
                failedAt.compareAndSet(0, System.nanoTime());
                throw new IllegalStateException("lost");
            }

            @Override
            public void close() {}
        };
        ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
        try {
            Future<Long> future = executor.submit(() -> {
                Ctx signal = Ctx.background().withCancel();
                WorkerGroup group = WorkerGroup.start(signal, () -> {});
                group.worker("leadership", () -> leadershipWithoutCancel(group, lead));
                group.worker("dispatch", () -> dispatch(group, store, recording, true));
                long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                while (failedAt.get() == 0 && System.nanoTime() < end) {
                    Support.sleep(Duration.ofMillis(10));
                }
                long failed = failedAt.get();
                if (failed == 0) {
                    signal.cancel();
                    group.shutdown();
                    throw new AssertionError("check never failed");
                }
                long window = System.nanoTime() + Duration.ofSeconds(1).toNanos();
                while (System.nanoTime() < window) {
                    store.add();
                    Support.sleep(Duration.ofMillis(50));
                }
                long after = recording.successStarts.stream().filter(started -> started > failed).count();
                signal.cancel();
                group.shutdown();
                if (after < 1) {
                    throw new AssertionError("no XADD after the check failure");
                }
                return after;
            });
            assertThat(future.get(20, TimeUnit.SECONDS)).isGreaterThan(0);
        } finally {
            executor.shutdownNow();
        }
    }

    @Test
    void backgroundBatchPublishesAfterLoss() throws Exception {
        QueueStore store = new QueueStore();
        store.add();
        store.add();
        RecordingRedis recording = new RecordingRedis(new Support.NoopRedis(), true);
        Ctx signal = Ctx.background().withCancel();
        signal.addListener(() -> recording.lostAt.compareAndSet(Long.MAX_VALUE, System.nanoTime()));
        ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
        try {
            Future<Long> future = executor.submit(() -> {
                WorkerGroup group = WorkerGroup.start(signal, () -> {});
                group.worker("leadership", () -> {
                    long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                    while (recording.inFlight.get() == 0 && System.nanoTime() < end) {
                        Support.sleep(Duration.ofMillis(5));
                    }
                    signal.cancel();
                });
                group.worker("dispatch", () -> dispatch(group, store, recording, false));
                while (!signal.isDone()) {
                    try {
                        group.ctx().awaitDone(Duration.ofMillis(50));
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                        signal.cancel();
                    }
                }
                Support.sleep(Duration.ofSeconds(1));
                group.shutdown();
                long lost = recording.lostAt.get();
                return recording.successStarts.stream().filter(started -> started > lost).count();
            });
            assertThat(future.get(20, TimeUnit.SECONDS)).isGreaterThan(0);
        } finally {
            signal.cancel();
            executor.shutdownNow();
        }
    }

    /** The future must complete with {@code release before drain}. A normal return or a timeout fails the method. */
    private static void tripWithin(long seconds, ThrowingRunnable body) throws Exception {
        ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
        try {
            Future<?> future = executor.submit(() -> {
                body.run();
                return null;
            });
            try {
                future.get(seconds, TimeUnit.SECONDS);
                throw new AssertionError("wiring still met the invariant");
            } catch (ExecutionException e) {
                assertThat(e.getCause()).isInstanceOf(AssertionError.class).hasMessage("release before drain");
            } catch (TimeoutException e) {
                future.cancel(true);
                throw e;
            }
        } finally {
            executor.shutdownNow();
        }
    }

    private static Leadership drainingLead(AtomicReference<Thread> dispatch, AtomicInteger inFlight) {
        return new Leadership() {
            @Override
            public void check() {}

            @Override
            public void close() {
                Thread worker = dispatch.get();
                if (worker != null && worker.isAlive() && inFlight.get() == 1) {
                    throw new AssertionError("release before drain");
                }
            }
        };
    }

    private static void leadershipWithoutCancel(WorkerGroup group, Leadership lead) {
        GoTicker ticker = GoTicker.start(DispatcherClock.INSTANCE, Duration.ofMillis(50));
        try {
            GoSelect.loop(group.ctx(), GoSelect.tick(ticker, () -> {
                try {
                    lead.check();
                } catch (RuntimeException ignored) {
                    // The broken worker returns. It does not cancel the signal.
                }
            }));
        } finally {
            ticker.stop();
        }
    }

    /** {@code boundToGroup} false is control (c): the batch context is not a child of the group. */
    private static void dispatch(WorkerGroup group, DispatchStore store, RedisOps redis, boolean boundToGroup) {
        GoTicker ticker = GoTicker.start(DispatcherClock.INSTANCE, Duration.ofMillis(50));
        try {
            GoSelect.loop(group.ctx(), GoSelect.tick(ticker, () -> {
                Ctx parent = boundToGroup ? group.ctx() : Ctx.background();
                Ctx batch = parent.withTimeout(Duration.ofSeconds(15));
                try {
                    batch.call(() -> {
                        Outbox.processOutboxBatch(batch, store, redis);
                        return null;
                    });
                } catch (Exception ignored) {
                    // A cancelled batch is the production arm's behaviour. Control (c) does not cancel.
                } finally {
                    batch.cancel();
                }
            }));
        } finally {
            ticker.stop();
        }
    }

    private static InetSocketAddress upstream(String dsn) {
        URI uri = URI.create(dsn);
        return new InetSocketAddress(uri.getHost(), uri.getPort());
    }

    private static String proxied(String dsn, FreezingTcpProxy proxy) {
        return Support.retarget(dsn, "127.0.0.1", proxy.listenAddress().getPort());
    }

    /**
     * Pool connections have no socket timeout unless the URL sets one. A frozen proxy then makes
     * {@code Connection.close} wait on ROLLBACK, and Hikari shutdown does not return. Two seconds is inside the
     * test's exit bound and above the leadership check.
     */
    private static String proxiedJdbc(String dsn, FreezingTcpProxy proxy) {
        URI uri = URI.create(proxied(dsn, proxy));
        String info = uri.getUserInfo() == null ? "" : uri.getUserInfo();
        String user = info;
        String password = "";
        int colon = info.indexOf(':');
        if (colon >= 0) {
            user = info.substring(0, colon);
            password = info.substring(colon + 1);
        }
        return "jdbc:postgresql://127.0.0.1:" + uri.getPort() + uri.getPath() + "?user=" + encode(user)
                + "&password=" + encode(password) + "&socketTimeout=2";
    }

    private static String encode(String value) {
        return java.net.URLEncoder.encode(value, java.nio.charset.StandardCharsets.UTF_8).replace("+", "%20");
    }

    private static java.util.Map<String, String> env(String dsn, String redis, int port) {
        java.util.Map<String, String> env = new java.util.HashMap<>();
        env.put("DATABASE_URL", dsn);
        env.put("REDIS_ADDR", redis);
        env.put("METRICS_ADDR", "127.0.0.1:" + port);
        return env;
    }

    @FunctionalInterface
    private interface ThrowingRunnable {
        void run() throws Exception;
    }

    /** In-memory due rows for the negative controls. A fake {@code XADD} is enough there. */
    private static final class QueueStore extends Support.ForwardingStore {
        private final ConcurrentLinkedQueue<OutboxItem> due = new ConcurrentLinkedQueue<>();
        private final java.util.Set<String> published = ConcurrentHashMap.newKeySet();

        private QueueStore() {}

        void add() {
            String id = UUID.randomUUID().toString();
            due.add(new OutboxItem(id, id, "lease.changed", "{}", GoTime.utc(Instant.now()), 0));
        }

        @Override
        public List<OutboxItem> claimOutbox(int limit) {
            List<OutboxItem> out = new ArrayList<>();
            for (int i = 0; i < limit; i++) {
                OutboxItem item = due.poll();
                if (item == null) {
                    break;
                }
                out.add(item);
            }
            return out;
        }

        @Override
        public void markOutboxPublished(String id, Instant now) {
            published.add(id);
        }

        @Override
        public boolean deferOutbox(OutboxItem item, Duration delay) {
            due.add(item);
            return true;
        }
    }
}
