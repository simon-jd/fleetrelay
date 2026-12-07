package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.core.model.Device;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/**
 * Interrupting the caller inside a lock wait rolls the transaction back and keeps the flag set. The caller is a
 * virtual thread in the default thread model and a platform thread in platform mode ({@link TestThreads}), where the
 * store's interrupt bridge ends the call.
 */
class StoreCancelIT {

    private PostgresTestSupport pg;

    @AfterEach
    void shut() {
        if (pg != null) {
            pg.close();
        }
    }

    @Test
    void interruptedRegisterSessionRollsBack() throws Exception {
        pg = PostgresTestSupport.create();
        PostgresStore store = PostgresStore.open(pg.dsn + "&pool_max_conns=2");
        HikariDataSource hikari = (HikariDataSource) store.dataSource();
        PgUrl url = PgUrl.parse(pg.dsn);
        try (Connection blocker = DriverManager.getConnection(url.jdbcUrl(), url.properties())) {
            for (int i = 0; i < 3; i++) {
                String deviceId = UUID.randomUUID().toString();
                try (PreparedStatement lock = blocker.prepareStatement("SELECT pg_advisory_lock(hashtext(?))")) {
                    lock.setString(1, deviceId);
                    lock.execute();
                }
                AtomicReference<Throwable> error = new AtomicReference<>();
                AtomicBoolean interrupted = new AtomicBoolean();
                Thread call = TestThreads.callerThread().start(() -> {
                    try {
                        store.registerSession(new Device(deviceId, "", "sim", List.of("PAUSE_TASK"), null, null),
                                "gw-a", Instant.now());
                    } catch (Throwable t) {
                        error.set(t);
                        interrupted.set(Thread.currentThread().isInterrupted());
                    }
                });
                long end = System.nanoTime() + Duration.ofSeconds(10).toNanos();
                boolean waiting = false;
                while (System.nanoTime() < end && call.isAlive()) {
                    Long blocked = pg.pool.sql("SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted"
                                    + " AND objid=hashtext(?)::oid")
                            .param(deviceId).query(Long.class).single();
                    if (blocked != null && blocked > 0) {
                        waiting = true;
                        break;
                    }
                    Thread.sleep(20);
                }
                assertThat(waiting).as("attempt %s alive=%s error=%s", i, call.isAlive(), error.get()).isTrue();
                call.interrupt();
                assertThat(call.join(Duration.ofSeconds(10))).as("attempt " + i).isTrue();
                try (PreparedStatement unlock = blocker.prepareStatement("SELECT pg_advisory_unlock(hashtext(?))")) {
                    unlock.setString(1, deviceId);
                    unlock.execute();
                }
                assertThat(error.get()).as("attempt " + i).isInstanceOf(OperationCancelledException.class);
                assertThat(((OperationCancelledException) error.get()).getCause()).isNotNull();
                assertThat(interrupted).as("attempt " + i).isTrue();
                assertThat(pg.pool.sql("SELECT count(*) FROM devices WHERE device_id=?").param(deviceId)
                        .query(Long.class).single()).isZero();
                assertThat(pg.pool.sql("SELECT count(*) FROM device_sessions WHERE device_id=?").param(deviceId)
                        .query(Long.class).single()).isZero();
                long leakEnd = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                Long leaked = null;
                while (System.nanoTime() < leakEnd) {
                    leaked = pg.pool.sql("SELECT count(*) FROM pg_locks WHERE locktype='advisory'"
                                    + " AND objid=hashtext(?)::oid")
                            .param(deviceId).query(Long.class).single();
                    if (leaked != null && leaked == 0L) {
                        break;
                    }
                    Thread.sleep(20);
                }
                assertThat(leaked).as("attempt %s advisory lock", i).isZero();
                awaitIdle(hikari);
                store.ping();
            }
        } finally {
            store.close();
        }
    }

    private static void awaitIdle(HikariDataSource hikari) throws InterruptedException {
        long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        int active = -1;
        while (System.nanoTime() < end) {
            active = hikari.getHikariPoolMXBean().getActiveConnections();
            if (active == 0) {
                return;
            }
            Thread.sleep(20);
        }
        assertThat(active).isZero();
    }
}
