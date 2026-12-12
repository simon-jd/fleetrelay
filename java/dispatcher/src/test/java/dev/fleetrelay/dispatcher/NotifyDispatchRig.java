package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoClock;
import dev.fleetrelay.runtime.ManualClock;
import dev.fleetrelay.store.CommandListener;
import java.sql.SQLException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;

/** One real leader, an isolated Redis and a dispatch clock advanced only by the test. */
final class NotifyDispatchRig implements AutoCloseable {
    static final Duration TICK = Duration.ofMillis(250);

    private final PrivateDb db;
    private final Probe probe;
    private final ManualClock time = new ManualClock(0);
    private final NotifyPhaseClock phase;
    private final CommandListener.Factory factory;
    private final Ctx stop = Ctx.background().withCancel();
    private final CountDownLatch armed = new CountDownLatch(3);
    private final CountDownLatch listening = new CountDownLatch(1);
    private final AtomicInteger claimEntries = new AtomicInteger();
    private final AtomicInteger wakes = new AtomicInteger();
    private final AtomicInteger finishedWakes = new AtomicInteger();
    private final List<List<OutboxItem>> claims = new CopyOnWriteArrayList<>();
    private final List<Append> appends = new CopyOnWriteArrayList<>();
    private final List<StreamEntry> setup;
    private final FutureTask<Void> loop;
    private volatile Thread dispatchWorker;

    record StreamEntry(String stream, String id, Map<String, String> fields) {}
    record Append(String stream, Map<String, String> fields, String id, long ackNanos, String error) {}

    NotifyDispatchRig(PrivateDb db, PrivateRedis redis) {
        this(db, redis, null, db.store::openCommandListener);
    }

    NotifyDispatchRig(PrivateDb db, PrivateRedis redis, NotifyPhaseClock phase) {
        this(db, redis, phase, db.store::openCommandListener);
    }

    NotifyDispatchRig(PrivateDb db, PrivateRedis redis, NotifyPhaseClock phase, CommandListener.Factory factory) {
        this(db, redis, phase, factory, null, null);
    }

    NotifyDispatchRig(PrivateDb db, PrivateRedis redis, IdleListenerShutdown shutdown) {
        this(db, redis, null, shutdown, shutdown, null);
    }

    NotifyDispatchRig(PrivateDb db, PrivateRedis redis, ContendedScan scans) {
        this(db, redis, null, scans::openListener, null, scans);
    }

    private NotifyDispatchRig(PrivateDb db, PrivateRedis redis, NotifyPhaseClock phase,
            CommandListener.Factory factory, IdleListenerShutdown shutdown, ContendedScan scans) {
        this.factory = factory;
        this.phase = phase;
        this.db = db;
        this.probe = redis.probe;
        var store = DispatchStore.of(db.store);
        var leadership = Leadership.of(db.store.tryDispatcherLeadership().orElseThrow());
        RedisOps client;
        try {
            client = new LettuceRedisOps(redis.address);
        } catch (RuntimeException | Error failure) {
            leadership.close();
            throw failure;
        }
        try {
            // Registering the device and acquiring its lease create real fleet events.
            Outbox.processOutboxBatch(stop, store, client);
            assertThat(db.unpublished()).isZero();
            setup = streamEntries();
            var observed = new Support.ForwardingStore(store) {
                @Override
                public List<OutboxItem> claimOutbox(int limit) {
                    claimEntries.incrementAndGet();
                    long entry = System.nanoTime();
                    List<OutboxItem> items = super.claimOutbox(limit);
                    if (phase != null) {
                        phase.claimed(entry, items);
                    }
                    claims.add(List.copyOf(items));
                    return items;
                }
            };
            DispatchStore monitored = scans == null ? observed : scans.observe(observed);
            loop = new FutureTask<>(() -> {
                Leadership lead = shutdown == null ? leadership : shutdown.observe(leadership);
                DispatcherLoop.run(stop, monitored, lead, recording(client, shutdown), observedClock(), 3,
                        () -> {}, factory == null ? null : this::openListener);
                return null;
            });
            Thread.ofVirtual().name("test-dispatch-loop").start(loop);
        } catch (RuntimeException | Error failure) {
            try {
                client.close();
            } finally {
                leadership.close();
            }
            throw failure;
        }
    }

    void awaitReady() throws InterruptedException {
        assertThat(listening.await(5, TimeUnit.SECONDS)).as("LISTEN completed").isTrue();
        awaitTimers();
    }

    void awaitTimers() throws InterruptedException {
        assertThat(armed.await(5, TimeUnit.SECONDS)).as("outbox, retry and leadership timers armed").isTrue();
    }

    private GoClock observedClock() {
        GoClock clock = phase == null ? time : phase;
        return new GoClock() {
            @Override
            public long nanoTime() {
                return clock.nanoTime();
            }
            @Override
            public ClockTask schedule(long deadline, Runnable callback) {
                if (Thread.currentThread().getName().equals("dispatch")) {
                    dispatchWorker = Thread.currentThread();
                }
                ClockTask task = clock.schedule(deadline, callback);
                armed.countDown();
                return task;
            }
        };
    }

    private CommandListener openListener() throws SQLException, InterruptedException {
        CommandListener session = factory.open();
        listening.countDown();
        return new CommandListener() {
            private boolean previousWake;
            @Override
            public boolean poll() throws SQLException {
                if (previousWake) {
                    finishedWakes.incrementAndGet(); // worker returned from the synchronous scan
                    previousWake = false;
                }
                previousWake = session.poll();
                if (previousWake) {
                    wakes.incrementAndGet();
                }
                return previousWake;
            }
            @Override
            public void heartbeat() throws SQLException {
                session.heartbeat();
            }
            @Override
            public void close() throws SQLException {
                session.close();
            }
        };
    }

    private RedisOps recording(RedisOps client, IdleListenerShutdown shutdown) {
        return new RedisOps() {
            @Override
            public String get(String key) {
                return client.get(key);
            }
            @Override
            public String xadd(String stream, long maxLen, Map<String, String> fields) {
                try {
                    String id = client.xadd(stream, maxLen, fields);
                    long ackNanos = System.nanoTime();
                    appends.add(new Append(stream, Map.copyOf(fields), id, ackNanos, null));
                    return id;
                } catch (RuntimeException e) {
                    appends.add(new Append(stream, Map.copyOf(fields), null, 0, e.toString()));
                    throw e;
                }
            }
            @Override
            public void ping() {
                client.ping();
            }
            @Override
            public void close() {
                if (shutdown == null) {
                    client.close();
                } else {
                    shutdown.closeRedis(client);
                }
            }
        };
    }

    /** All streams, including keys created only by an erroneous publication. */
    private List<StreamEntry> streamEntries() {
        List<StreamEntry> result = new ArrayList<>();
        for (String stream : probe.streamKeys()) {
            for (var message : probe.xrange(stream)) {
                result.add(new StreamEntry(stream, message.getId(), Map.copyOf(message.getBody())));
            }
        }
        return result;
    }

    void emptyWake() throws InterruptedException {
        int before = claims.size();
        int completed = finishedWakes.get();
        db.jdbc.sql("SELECT pg_notify('fleetrelay_command_created', '')").query((rs, row) -> true).single();
        await("empty notification batch returned", () -> finishedWakes.get() == completed + 1);
        assertThat(claims.subList(before, claims.size())).containsExactly(List.<OutboxItem>of());
        assertNoAppends();
    }

    void advance(Duration duration) {
        time.advance(duration);
    }

    void expectSerializedDelivery(String command, int expectedClaims, ContendedScan scans) throws Exception {
        await("timed outbox, retry and notification handlers returned", () ->
                claims.size() >= expectedClaims && scans.retries.get() >= 1 && finishedWakes.get() >= 1
                && ContendedScan.parkedIn(dispatchWorker, "dev.fleetrelay.runtime.GoSelect", "await"));
        assertThat(claimEntries.get()).isEqualTo(expectedClaims);
        assertThat(scans.retries.get()).isOne();
        assertThat(scans.maxActive.get()).as("simultaneous store scan entries").isOne();
        assertThat(wakes.get()).isOne();
        awaitPublished(command);
        verifyDelivery(command, claims.stream().filter(rows -> !rows.isEmpty()).toList(), 1);
    }

    void emptyTick() throws InterruptedException {
        int before = claims.size();
        time.advance(TICK);
        await("timer returned empty SQL claim", () -> claims.size() > before);
        assertThat(claims.subList(before, claims.size())).containsExactly(List.<OutboxItem>of());
        assertNoAppends();
    }

    void checkLeadershipTick(int leader) throws InterruptedException {
        // Advance each outbox cycle separately so no timer work is pending at the next create.
        for (int i = 0; i < 4; i++) {
            emptyTick();
        }
        await("original leader completed its scheduled SQL check", () -> db.jdbc.sql("""
                SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() AND pid=?
                AND state='idle' AND query LIKE '%FROM pg_locks%'
                """).param(leader).query(Integer.class).single() == 1);
        assertThat(HalfOpenRig.lockHolders(db)).containsExactly(leader);
    }

    void assertNoAppends() {
        assertThat(appends).isEmpty();
        assertThat(streamEntries()).containsExactlyInAnyOrderElementsOf(setup);
    }

    void expectDelivery(String command, boolean notified, int claimsBefore, int wakesBefore) throws Exception {
        if (notified) {
            await("notification batch returned", () -> finishedWakes.get() == wakesBefore + 1);
        } else {
            time.advance(Duration.ofMillis(249));
            assertThat(wakes.get()).isEqualTo(wakesBefore);
            assertThat(claims).hasSize(claimsBefore);
            assertNoAppends();
            time.advance(Duration.ofMillis(1));
        }
        awaitPublished(command);
        verifyDelivery(command, claims.subList(claimsBefore, claims.size()), 1);
        assertThat(wakes.get()).isEqualTo(wakesBefore + (notified ? 1 : 0));
    }

    void expectNextWake(String command, int claimsBefore) throws InterruptedException {
        await("new subscription finished its first wake with the clock stopped", () -> finishedWakes.get() == 1);
        awaitPublished(command);
        verifyDelivery(command, claims.subList(claimsBefore, claims.size()), 2);
        assertThat(wakes.get()).isOne();
    }

    void expectTimedDelivery(String command, boolean notify, long d, long c0, long c1) throws Exception {
        try {
            awaitPublished(command);
        } catch (AssertionError timeout) {
            throw new AssertionError("D=" + d + " C0=" + c0 + " C1=" + c1 + " " + appends + " " + phase.trace(), timeout);
        }
        verifyDelivery(command, claims.stream().filter(rows -> !rows.isEmpty()).toList(), 1);
        Append ack = appends.getFirst();
        try {
            phase.verify(d, c0, c1, ack.ackNanos(), command, notify);
        } catch (AssertionError failure) {
            throw new AssertionError("XADD " + ack, failure);
        }
        if (notify) {
            await("creator wake processed", () -> finishedWakes.get() == 1);
        }
        assertThat(wakes.get()).isEqualTo(notify ? 1 : 0);
    }

    private void awaitPublished(String command) throws InterruptedException {
        await("durable delivery marked published", () -> db.jdbc.sql("""
                SELECT count(*) FROM outbox WHERE aggregate_id=? AND kind='command.delivery' AND published_at IS NOT NULL
                """).param(command).query(Integer.class).single() == 1);
    }

    private void verifyDelivery(String command, List<List<OutboxItem>> passes, int totalAppends) {
        assertThat(passes).hasSize(2);
        assertThat(passes.get(0)).singleElement().satisfies(row -> {
            assertThat(row.kind()).isEqualTo("command.created");
            assertThat(row.aggregateId()).isEqualTo(command);
        });
        assertThat(passes.get(1)).hasSize(1);
        OutboxItem row = passes.get(1).getFirst();
        assertThat(row.kind()).isEqualTo("command.delivery");
        assertThat(row.aggregateId()).isEqualTo(command);
        Delivery intent = GoJson.read(row.payload(), Delivery.class);
        var attempt = intent.attempt();
        assertThat(db.jdbc.sql("""
                SELECT count(*) FROM command_attempts WHERE command_id=?::uuid AND attempt=?
                    AND target_gateway_id=? AND target_session_generation=?
                """).param(command).param(attempt.attempt()).param(attempt.targetGatewayId())
                .param(attempt.targetSessionGeneration()).query(Integer.class).single()).isEqualTo(1);
        assertThat(appends).hasSize(totalAppends);
        Append append = appends.getLast();
        assertThat(append.error()).isNull();
        assertThat(append.stream()).isEqualTo(RedisKeys.gatewayCommands(attempt.targetGatewayId()));
        assertThat(append.fields()).containsEntry("command_id", command).containsEntry("delivery_id", row.id())
                .containsEntry("attempt", Integer.toString(attempt.attempt()))
                .containsEntry("generation", Long.toString(attempt.targetSessionGeneration()));
        assertThat(GoJson.read(append.fields().get("command"), Command.class)).isEqualTo(intent.command());
        var expected = new ArrayList<>(setup);
        for (Append recorded : appends) {
            expected.add(new StreamEntry(recorded.stream(), recorded.id(), recorded.fields()));
        }
        assertThat(streamEntries()).containsExactlyInAnyOrderElementsOf(expected);
    }

    void assertQuiescentAfterReplay(int expectedAppends, int expectedWakes) throws InterruptedException {
        // A fresh wake fences the previous wake's work without advancing the dispatch timer.
        int before = claims.size();
        List<StreamEntry> entries = streamEntries();
        db.jdbc.sql("SELECT pg_notify('fleetrelay_command_created', '')").query((rs, row) -> true).single();
        await("final empty batch returned", () -> finishedWakes.get() >= expectedWakes + 1);
        assertThat(wakes.get()).isEqualTo(expectedWakes + 1);
        assertThat(claims.subList(before, claims.size())).containsExactly(List.<OutboxItem>of());
        assertThat(appends).hasSize(expectedAppends);
        assertThat(streamEntries()).containsExactlyInAnyOrderElementsOf(entries);
    }

    void awaitLossOnNextLeadershipTick() throws InterruptedException {
        var group = DispatcherLoop.current;
        time.advance(Duration.ofSeconds(1));
        assertThat(stop.awaitDone(Duration.ofSeconds(5))).as("failed leadership check cancelled the signal").isTrue();
        // A coincident timer could already have entered a scan. Fence its exit before taking the claim baseline.
        await("cancelled group stopped its timed dispatcher", () -> group.ctx().isDone() &&
                group.joinedSnapshot().stream().anyMatch(t -> t.getName().equals("dispatch") && !t.isAlive()));
    }

    int claimEntries() {
        return claimEntries.get();
    }

    void awaitExit() throws Exception {
        loop.get(10, TimeUnit.SECONDS);
    }

    int claims() {
        return claims.size();
    }

    int wakes() {
        return wakes.get();
    }

    static void await(String condition, BooleanSupplier predicate) throws InterruptedException {
        long until = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (!predicate.getAsBoolean()) {
            if (System.nanoTime() >= until) {
                throw new AssertionError(condition);
            }
            Thread.sleep(5);
        }
    }

    @Override
    public void close() throws Exception {
        stop.cancel();
        awaitExit();
    }
}
