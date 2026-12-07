package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.model.Device;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * Platform thread model, real PostgreSQL: a store call made on a platform thread and blocked in a lock wait ends
 * shortly after its caller is interrupted, through the store's interrupt bridge, long before the 35 s call bound:
 * {@link OperationCancelledException}, the interrupt flag kept, the transaction rolled back, the broken connection out
 * of the pool. The control shows the bridge is what ends it: with the call bound off there is no watchdog and no
 * bridge, and the interrupted platform caller stays blocked until the lock is released (the documented gap of the
 * platform variant with the bound at 0).
 */
class StoreInterruptBridgePlatformIT {

    /** Far below the 35 s call bound; the bridge itself takes about 10 ms plus the close. */
    private static final Duration ENDS_WITHIN = Duration.ofSeconds(2);

    private PostgresTestSupport pg;

    @BeforeAll
    static void requirePlatformThreadModel() {
        assertThat(StoreThreads.mode()).as("fleetrelay.threads").isEqualTo(ThreadModel.PLATFORM);
    }

    @AfterEach
    void shut() {
        if (pg != null) {
            pg.close();
        }
    }

    @Test
    void anInterruptedPlatformCallerInALockWaitEndsThroughTheBridge() throws Exception {
        pg = PostgresTestSupport.create();
        PostgresStore store = PostgresStore.open(pg.dsn + "&pool_max_conns=2", PgBounds.DEFAULT);
        assertThat(store.deadline()).isNotNull();
        PgUrl url = PgUrl.parse(pg.dsn);
        try (Connection blocker = DriverManager.getConnection(url.jdbcUrl(), url.properties())) {
            String deviceId = UUID.randomUUID().toString();
            lock(blocker, deviceId, true);
            Blocked call = registerOnPlatformThread(store, deviceId);
            awaitLockWait(deviceId, call.thread);
            assertThat(store.deadline().bridged()).as("the platform caller is registered").isEqualTo(1);
            assertThat(store.deadline().bridgeScheduled()).isTrue();
            long start = System.nanoTime();
            call.thread.interrupt();
            assertThat(call.thread.join(ENDS_WITHIN)).as("call ended after the interrupt").isTrue();
            long ms = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start);
            lock(blocker, deviceId, false);
            assertThat(ms).isLessThan(ENDS_WITHIN.toMillis());
            assertThat(call.error.get()).isInstanceOf(OperationCancelledException.class);
            assertThat(call.error.get().getCause()).isNotNull();
            assertThat(call.interrupted).as("interrupt flag kept").isTrue();
            assertThat(pg.pool.sql("SELECT count(*) FROM devices WHERE device_id=?").param(deviceId)
                    .query(Long.class).single()).as("rolled back").isZero();
            assertThat(store.deadline().bridged()).isZero();
            assertThat(store.deadline().bridgeScheduled()).isFalse();
            store.ping();
        } finally {
            store.close();
        }
    }

    @Test
    void withTheCallBoundOffThereIsNoBridgeAndTheInterruptDoesNotEndTheCall() throws Exception {
        pg = PostgresTestSupport.create();
        PostgresStore store = PostgresStore.open(pg.dsn + "&pool_max_conns=2",
                PgBounds.DEFAULT.withCall(Duration.ZERO));
        assertThat(store.deadline()).as("no watchdog with the call bound at 0").isNull();
        PgUrl url = PgUrl.parse(pg.dsn);
        try (Connection blocker = DriverManager.getConnection(url.jdbcUrl(), url.properties())) {
            String deviceId = UUID.randomUUID().toString();
            lock(blocker, deviceId, true);
            Blocked call = registerOnPlatformThread(store, deviceId);
            awaitLockWait(deviceId, call.thread);
            call.thread.interrupt();
            assertThat(call.thread.join(Duration.ofMillis(1500))).as("still blocked after the interrupt").isFalse();
            lock(blocker, deviceId, false);
            assertThat(call.thread.join(Duration.ofSeconds(10))).isTrue();
        } finally {
            store.close();
        }
    }

    private record Blocked(Thread thread, AtomicReference<Throwable> error, AtomicBoolean interrupted) {}

    private static Blocked registerOnPlatformThread(PostgresStore store, String deviceId) {
        AtomicReference<Throwable> error = new AtomicReference<>();
        AtomicBoolean interrupted = new AtomicBoolean();
        Thread thread = Thread.ofPlatform().daemon().name("platform-caller").start(() -> {
            try {
                store.registerSession(new Device(deviceId, "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a",
                        Instant.now());
            } catch (Throwable t) {
                error.set(t);
                interrupted.set(Thread.currentThread().isInterrupted());
            }
        });
        return new Blocked(thread, error, interrupted);
    }

    private static void lock(Connection blocker, String deviceId, boolean take) throws Exception {
        String sql = take ? "SELECT pg_advisory_lock(hashtext(?))" : "SELECT pg_advisory_unlock(hashtext(?))";
        try (PreparedStatement st = blocker.prepareStatement(sql)) {
            st.setString(1, deviceId);
            st.execute();
        }
    }

    private void awaitLockWait(String deviceId, Thread call) throws InterruptedException {
        long end = System.nanoTime() + Duration.ofSeconds(10).toNanos();
        while (System.nanoTime() < end && call.isAlive()) {
            Long blocked = pg.pool.sql("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted"
                            + " AND objid=hashtext(?)::oid")
                    .param(deviceId).query(Long.class).single();
            if (blocked != null && blocked > 0) {
                return;
            }
            Thread.sleep(20);
        }
        throw new AssertionError("the call never waited on the lock; alive=" + call.isAlive());
    }
}
