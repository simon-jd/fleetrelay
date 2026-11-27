package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.RetryCandidate;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import java.net.InetSocketAddress;
import java.net.URI;
import java.sql.Connection;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.LockSupport;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** Retry bounds, both 3s attempt deadlines, and the frozen-list batch budget. */
@Timeout(180)
class RetryScanIT {

    @Test
    void maxAttemptsMatchesTheProductionParser() {
        assertThat(DispatcherApplication.maxAttempts(GoConfig.of(Map.of()))).isEqualTo(3);
        for (String raw : List.of("0", "-1", "nope", "3")) {
            assertThat(DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", raw))))
                    .isEqualTo(3);
        }
        assertThat(DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", "4294967296"))))
                .isEqualTo(0);
        assertThat(DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", "4294967297"))))
                .isEqualTo(1);
        assertThat(DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", "4294967295"))))
                .isEqualTo(-1);
    }

    @Test
    void attemptCapUsesUnsignedCompare() {
        try (Lab lab = Lab.open()) {
            for (String raw : List.of("absent", "0", "-1", "nope")) {
                int max = "absent".equals(raw)
                        ? DispatcherApplication.maxAttempts(GoConfig.of(Map.of()))
                        : DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", raw)));
                Arranged under = arrange(lab, 2, "DISPATCHED");
                scan(lab, max);
                assertThat(attempts(lab, under.commandId)).isEqualTo(3);
                assertThat(status(lab, under.commandId)).isEqualTo("DISPATCHED");
                Arranged atCap = arrange(lab, 3, "DISPATCHED");
                scan(lab, max);
                assertThat(attempts(lab, atCap.commandId)).isEqualTo(3);
                assertThat(status(lab, atCap.commandId)).isEqualTo("ACK_TIMEOUT");
                assertThat(lab.count(
                        "SELECT count(*) FROM outbox WHERE aggregate_id=? AND kind='command.status'", atCap.commandId))
                        .isEqualTo(1);
            }
            Arranged zero = arrange(lab, 1, "DISPATCHED");
            scan(lab, DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", "4294967296"))));
            assertThat(status(lab, zero.commandId)).isEqualTo("ACK_TIMEOUT");
            assertThat(attempts(lab, zero.commandId)).isEqualTo(1);
            Arranged one = arrange(lab, 1, "DISPATCHED");
            scan(lab, DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", "4294967297"))));
            assertThat(status(lab, one.commandId)).isEqualTo("ACK_TIMEOUT");
            Arranged huge = arrange(lab, 3, "DISPATCHED");
            scan(lab, DispatcherApplication.maxAttempts(GoConfig.of(Map.of("MAX_DELIVERY_ATTEMPTS", "4294967295"))));
            assertThat(attempts(lab, huge.commandId)).isEqualTo(4);
            assertThat(status(lab, huge.commandId)).isEqualTo("DISPATCHED");
            Arranged pending = arrange(lab, 3, "PENDING_TRANSPORT");
            scan(lab, 3);
            assertThat(status(lab, pending.commandId)).isEqualTo("PENDING_TRANSPORT");
            assertThat(attempts(lab, pending.commandId)).isEqualTo(3);
        }
    }

    @Test
    void presenceFailuresCreateNoAttemptAndALiveGatewayCreatesOneWithoutXadd() {
        try (Lab lab = Lab.open()) {
            Arranged missing = arrange(lab, 1, "DISPATCHED");
            lab.probe.del(RedisKeys.presence(missing.deviceId));
            scan(lab, 3);
            assertThat(attempts(lab, missing.commandId)).isEqualTo(1);
            retire(lab, missing.commandId);

            Arranged bad = arrange(lab, 1, "DISPATCHED");
            lab.probe.set(RedisKeys.presence(bad.deviceId), "{");
            scan(lab, 3);
            assertThat(attempts(lab, bad.commandId)).isEqualTo(1);
            retire(lab, bad.commandId);

            Arranged emptyGateway = arrange(lab, 1, "DISPATCHED");
            lab.probe.set(RedisKeys.presence(emptyGateway.deviceId),
                    Support.presenceJson("", "instance-1", emptyGateway.generation));
            scan(lab, 3);
            assertThat(attempts(lab, emptyGateway.commandId)).isEqualTo(1);
            retire(lab, emptyGateway.commandId);

            Arranged emptyInstance = arrange(lab, 1, "DISPATCHED");
            lab.probe.set(RedisKeys.presence(emptyInstance.deviceId),
                    Support.presenceJson(emptyInstance.gateway, "", emptyInstance.generation));
            lab.probe.set(RedisKeys.gatewayAlive(emptyInstance.gateway), "");
            scan(lab, 3);
            assertThat(attempts(lab, emptyInstance.commandId)).isEqualTo(1);
            retire(lab, emptyInstance.commandId);

            Arranged noAlive = arrange(lab, 1, "DISPATCHED");
            lab.probe.del(RedisKeys.gatewayAlive(noAlive.gateway));
            scan(lab, 3);
            assertThat(attempts(lab, noAlive.commandId)).isEqualTo(1);
            retire(lab, noAlive.commandId);

            Arranged wrong = arrange(lab, 1, "DISPATCHED");
            lab.probe.set(RedisKeys.gatewayAlive(wrong.gateway), "other");
            scan(lab, 3);
            assertThat(attempts(lab, wrong.commandId)).isEqualTo(1);
            retire(lab, wrong.commandId);

            Arranged live = arrange(lab, 1, "DISPATCHED");
            lab.probe.del(RedisKeys.gatewayCommands(live.gateway));
            scan(lab, 3);
            assertThat(attempts(lab, live.commandId)).isEqualTo(2);
            assertThat(status(lab, live.commandId)).isEqualTo("DISPATCHED");
            assertThat(lab.probe.xlen(RedisKeys.gatewayCommands(live.gateway))).isZero();
        }
    }

    @Test
    void bothCreateAttemptPathsStoreThreeSecondsAndConfirmMovesTheDeadline() {
        try (Lab lab = Lab.open()) {
            Instant now = Instant.now();
            Command command = lab.command(now);
            String gateway = "deadline-" + UUID.randomUUID();
            DeviceSession session = Support.registerGateway(lab.store, command, gateway, now);
            lab.presence(command.deviceId(), gateway, session.generation());
            Outbox.publish(DispatchStore.of(lab.store), lab.ops, lab.pending(command.id(), "command.created"));
            assertThat(gap(lab, command.id(), "attempt_deadline", "routed_at")).isCloseTo(3.0, within());
            String id = lab.queryString(
                    "SELECT outbox_id::text FROM outbox WHERE aggregate_id=? AND kind='command.delivery' "
                            + "AND published_at IS NULL", command.id());
            Instant routedAt = lab.jdbc.sql("""
                    SELECT routed_at FROM command_attempts WHERE command_id=?::uuid ORDER BY attempt DESC LIMIT 1
                    """).param(command.id()).query(java.time.OffsetDateTime.class).single().toInstant();
            double before = gap(lab, command.id(), "attempt_deadline", "routed_at");
            Instant published = Instant.now();
            lab.store.markOutboxPublished(id, published);
            double shift = (published.toEpochMilli() - routedAt.toEpochMilli()) / 1000.0;
            assertThat(gap(lab, command.id(), "attempt_deadline", "routed_at")).isCloseTo(before + shift, within());
            Double after = lab.jdbc.sql("""
                    SELECT EXTRACT(EPOCH FROM (a.attempt_deadline - o.published_at))
                    FROM command_attempts a JOIN outbox o ON o.outbox_id=?::uuid
                    WHERE a.command_id=?::uuid ORDER BY a.attempt DESC LIMIT 1
                    """).param(id).param(command.id()).query(Double.class).single();
            assertThat(after).isCloseTo(3.0, within());

            Arranged due = arrange(lab, 1, "DISPATCHED");
            long beforeAttempts = attempts(lab, due.commandId());
            scan(lab, 3);
            assertThat(attempts(lab, due.commandId())).isEqualTo(beforeAttempts + 1);
            assertThat(gap(lab, due.commandId(), "attempt_deadline", "routed_at")).isCloseTo(3.0, within());
        }
    }

    @Test
    void frozenListAndLockedResolveReturnInsideTheBatchBudget() throws Exception {
        try (Lab lab = Lab.open()) {
            URI uri = URI.create(lab.fixture.dsn);
            try (FreezingTcpProxy proxy = FreezingTcpProxy.open(new InetSocketAddress(uri.getHost(), uri.getPort()))) {
                String dsn = Support.retarget(lab.fixture.dsn, "127.0.0.1", proxy.listenAddress().getPort());
                try (PostgresStore proxied = PostgresStore.open(dsn)) {
                    proxy.freeze();
                    long started = System.nanoTime();
                    Ctx ctx = Ctx.background().withTimeout(Duration.ofSeconds(15));
                    try {
                        RetryScan.scan(ctx, DispatchStore.of(proxied), lab.ops, 3);
                        assertThat(Duration.ofNanos(System.nanoTime() - started))
                                .isBetween(Duration.ofMillis(14_500), Duration.ofMillis(16_000));
                        long follow = System.nanoTime();
                        assertThatThrownBy(() -> ctx.call(() -> null)).isInstanceOf(RuntimeException.class);
                        assertThat(Duration.ofNanos(System.nanoTime() - follow)).isLessThan(Duration.ofSeconds(1));
                    } finally {
                        ctx.cancel();
                        proxy.thaw();
                    }
                }
            }
            Arranged first = arrange(lab, 1, "DISPATCHED");
            Arranged second = arrange(lab, 1, "DISPATCHED");
            lab.exec("UPDATE command_attempts SET attempt_deadline=now()-interval '2 minutes' WHERE command_id=?::uuid",
                    first.commandId);
            lab.exec("UPDATE command_attempts SET attempt_deadline=now()-interval '1 second' WHERE command_id=?::uuid",
                    second.commandId);
            try (Connection hold = lab.store.dataSource().getConnection()) {
                hold.setAutoCommit(false);
                try (Statement st = hold.createStatement()) {
                    st.execute("SELECT command_id FROM commands WHERE command_id='" + first.commandId
                            + "'::uuid FOR UPDATE");
                }
                long started = System.nanoTime();
                Ctx ctx = Ctx.background().withTimeout(Duration.ofSeconds(15));
                try {
                    RetryScan.scan(ctx, DispatchStore.of(lab.store), lab.ops, 3);
                    assertThat(Duration.ofNanos(System.nanoTime() - started))
                            .isBetween(Duration.ofMillis(14_500), Duration.ofMillis(16_000));
                    long follow = System.nanoTime();
                    assertThatThrownBy(() -> ctx.call(() -> null)).isInstanceOf(RuntimeException.class);
                    assertThat(Duration.ofNanos(System.nanoTime() - follow)).isLessThan(Duration.ofSeconds(1));
                } finally {
                    ctx.cancel();
                    hold.rollback();
                }
            }
        }
    }

    @Test
    void productionLoopPublishesAfterAHungRetry() {
        try (Lab lab = Lab.open()) {
            AtomicBoolean parked = new AtomicBoolean();
            AtomicInteger lists = new AtomicInteger();
            Support.ForwardingStore store = new Support.ForwardingStore(DispatchStore.of(lab.store)) {
                @Override
                public List<RetryCandidate> listRetryCandidates(Instant now, int limit) {
                    if (lists.getAndIncrement() == 0) {
                        parked.set(true);
                        while (!Thread.currentThread().isInterrupted()) {
                            LockSupport.parkNanos(20_000_000L);
                        }
                        Thread.interrupted();
                    }
                    return real.listRetryCandidates(now, limit);
                }
            };
            String id = UUID.randomUUID().toString();
            try (Support.Loop loop = new Support.Loop(store, new Support.NoopLead(), lab.ops, 3, () -> {})) {
                long wait = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                while (!parked.get() && System.nanoTime() < wait) {
                    Support.sleep(Duration.ofMillis(20));
                }
                assertThat(parked).isTrue();
                long parkedAt = System.nanoTime();
                lab.exec("INSERT INTO outbox(outbox_id,aggregate_id,kind,payload,business_key) "
                        + "VALUES(?::uuid,'row','lease.changed','{}',?)", id, id);
                Boolean published = false;
                long end = System.nanoTime() + Duration.ofSeconds(20).toNanos();
                while (System.nanoTime() < end) {
                    published = lab.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                            .param(id).query(Boolean.class).single();
                    if (Boolean.TRUE.equals(published)) {
                        break;
                    }
                    Support.sleep(Duration.ofMillis(50));
                }
                assertThat(published).isTrue();
                assertThat(Duration.ofNanos(System.nanoTime() - parkedAt))
                        .isBetween(Duration.ofMillis(14_500), Duration.ofMillis(18_500));
                assertThat(loop.signal.isDone()).isFalse();
            }
        }
    }

    private record Arranged(String commandId, String deviceId, String gateway, long generation) {}

    private static Arranged arrange(Lab lab, int attempts, String status) {
        Instant now = Instant.now();
        Command command = Support.seedCommand(lab.store, now, Duration.ofMinutes(30));
        String gateway = "retry-" + UUID.randomUUID();
        DeviceSession session = Support.registerGateway(lab.store, command, gateway, now);
        lab.presence(command.deviceId(), gateway, session.generation());
        for (int i = 0; i < attempts; i++) {
            Instant routed = Instant.now();
            lab.store.createAttempt(command.id(), gateway, session.generation(), routed, routed.plusSeconds(3));
            String id = lab.queryString("SELECT outbox_id::text FROM outbox WHERE aggregate_id=? "
                    + "AND kind='command.delivery' AND published_at IS NULL", command.id());
            lab.store.markOutboxPublished(id, Instant.now());
            lab.exec("UPDATE command_attempts SET attempt_deadline=now()-interval '1 second' "
                    + "WHERE command_id=?::uuid AND attempt_deadline>now()", command.id());
        }
        lab.exec("UPDATE commands SET status=? WHERE command_id=?::uuid", status, command.id());
        return new Arranged(command.id(), command.deviceId(), gateway, session.generation());
    }

    private static void scan(Lab lab, int maxAttempts) {
        Ctx ctx = Ctx.background().withTimeout(Duration.ofSeconds(8));
        try {
            RetryScan.scan(ctx, DispatchStore.of(lab.store), lab.ops, maxAttempts);
        } finally {
            ctx.cancel();
        }
    }

    private static void retire(Lab lab, String commandId) {
        lab.exec("UPDATE commands SET status='CANCELLED' WHERE command_id=?::uuid", commandId);
    }

    private static long attempts(Lab lab, String commandId) {
        return lab.count("SELECT count(*) FROM command_attempts WHERE command_id=?::uuid", commandId);
    }

    private static String status(Lab lab, String commandId) {
        return lab.queryString("SELECT status FROM commands WHERE command_id=?::uuid", commandId);
    }

    private static double gap(Lab lab, String commandId, String left, String right) {
        return lab.jdbc.sql("SELECT EXTRACT(EPOCH FROM (" + left + " - " + right
                + ")) FROM command_attempts WHERE command_id=?::uuid ORDER BY attempt DESC LIMIT 1")
                .param(commandId).query(Double.class).single();
    }

    private static org.assertj.core.data.Offset<Double> within() {
        return org.assertj.core.data.Offset.offset(0.01);
    }
}
