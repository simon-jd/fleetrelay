package dev.fleetrelay.dispatcher;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import org.springframework.jdbc.core.simple.JdbcClient;

/** Schema-isolated Postgres plus the shared Redis. Leadership tests use {@link PrivateDb} instead. */
final class Lab implements AutoCloseable {

    final PostgresFixture fixture;
    final PostgresStore store;
    final JdbcClient jdbc;
    final RedisFixture redis;
    final Probe probe;
    final LettuceRedisOps ops;

    private Lab(PostgresFixture fixture, PostgresStore store, RedisFixture redis, Probe probe, LettuceRedisOps ops) {
        this.fixture = fixture;
        this.store = store;
        this.jdbc = JdbcClient.create(store.dataSource());
        this.redis = redis;
        this.probe = probe;
        this.ops = ops;
    }

    static Lab open() {
        PostgresFixture fixture = PostgresFixture.open();
        PostgresStore store = null;
        RedisFixture redis = null;
        Probe probe = null;
        LettuceRedisOps ops = null;
        try {
            store = PostgresStore.open(fixture.dsn);
            redis = RedisFixture.open();
            probe = new Probe(redis.address);
            ops = new LettuceRedisOps(redis.address);
            return new Lab(fixture, store, redis, probe, ops);
        } catch (Throwable failure) {
            if (ops != null) {
                ops.close();
            }
            if (probe != null) {
                probe.close();
            }
            if (redis != null) {
                redis.close();
            }
            if (store != null) {
                store.close();
            }
            fixture.close();
            if (failure instanceof RuntimeException runtime) {
                throw runtime;
            }
            if (failure instanceof Error error) {
                throw error;
            }
            throw new IllegalStateException(failure);
        }
    }

    void presence(String deviceId, String gateway, long generation) {
        probe.set(RedisKeys.presence(deviceId), Support.presenceJson(gateway, "instance-1", generation));
        probe.set(RedisKeys.gatewayAlive(gateway), "instance-1");
    }

    void cleanupKeys(String... keys) {
        probe.del(keys);
    }

    OutboxItem pending(String aggregateId, String kind) {
        List<OutboxItem> rows = store.claimOutbox(100);
        for (OutboxItem item : rows) {
            if (item.aggregateId().equals(aggregateId) && item.kind().equals(kind)) {
                return item;
            }
        }
        throw new AssertionError("missing " + kind + " for " + aggregateId);
    }

    void batch() {
        Ctx ctx = Ctx.background().withTimeout(Duration.ofSeconds(8));
        try {
            Outbox.processOutboxBatch(ctx, DispatchStore.of(store), ops);
        } finally {
            ctx.cancel();
        }
    }

    long count(String sql, Object... args) {
        var spec = jdbc.sql(sql);
        for (Object arg : args) {
            spec = spec.param(arg);
        }
        return spec.query(Long.class).single();
    }

    String queryString(String sql, Object... args) {
        var spec = jdbc.sql(sql);
        for (Object arg : args) {
            spec = spec.param(arg);
        }
        return spec.query(String.class).optional().orElse(null);
    }

    void exec(String sql, Object... args) {
        var spec = jdbc.sql(sql);
        for (Object arg : args) {
            spec = spec.param(arg);
        }
        spec.update();
    }

    Command command(Instant now) {
        return Support.seedCommand(store, now, Duration.ofMinutes(10));
    }

    @Override
    public void close() {
        RuntimeException primary = null;
        try {
            ops.close();
        } catch (RuntimeException e) {
            primary = e;
        }
        try {
            probe.close();
        } catch (RuntimeException e) {
            primary = primary == null ? e : primary;
        }
        try {
            redis.close();
        } catch (RuntimeException e) {
            primary = primary == null ? e : primary;
        }
        try {
            store.close();
        } catch (RuntimeException e) {
            primary = primary == null ? e : primary;
        }
        try {
            fixture.close();
        } catch (RuntimeException e) {
            if (primary == null) {
                primary = e;
            }
        }
        if (primary != null) {
            throw primary;
        }
    }
}
