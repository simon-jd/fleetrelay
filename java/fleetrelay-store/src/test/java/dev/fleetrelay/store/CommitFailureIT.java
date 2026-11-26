package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.core.model.Device;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.dao.CannotAcquireLockException;
import org.springframework.dao.CannotSerializeTransactionException;
import org.springframework.dao.DataAccessException;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.transaction.TransactionSystemException;

/**
 * Commit failure is a {@link DataAccessException}. A plain {@code SQLException} with SQLState 40001 is
 * {@link CannotAcquireLockException}. Rollback failure still leaves no rows and a usable pool: the physical
 * connection is closed on the caller thread.
 */
class CommitFailureIT {

    private PostgresTestSupport pg;
    private HikariDataSource hikari;

    @BeforeEach
    void open() {
        pg = PostgresTestSupport.create();
        hikari = (HikariDataSource) pg.store.dataSource();
    }

    @AfterEach
    void shut() {
        if (pg != null) {
            pg.close();
        }
    }

    @Test
    void nullSqlStateCommitBecomesResourceFailure() {
        assertThat(register(JdbcProbes.Fail.COMMIT_NULL_STATE))
                .isInstanceOf(DataAccessResourceFailureException.class)
                .hasCauseInstanceOf(TransactionSystemException.class);
    }

    @Test
    void sqlState40001IsCannotAcquireLock() {
        assertThat(register(JdbcProbes.Fail.COMMIT_40001))
                .isInstanceOf(CannotAcquireLockException.class)
                .isNotInstanceOf(CannotSerializeTransactionException.class);
    }

    @Test
    void rollbackFailureStillReleasesTheConnection() {
        Throwable error = register(JdbcProbes.Fail.COMMIT_AND_ROLLBACK);
        assertThat(error).isInstanceOf(DataAccessException.class);
        Throwable rollbackFailure = null;
        for (Throwable current = error; current != null; current = current.getCause()) {
            assertThat(current.getSuppressed()).as(current.toString()).isEmpty();
            if (current instanceof TransactionSystemException) {
                rollbackFailure = current;
            }
        }
        assertThat(rollbackFailure).isNotNull();
    }

    private Throwable register(JdbcProbes.Fail fail) {
        String deviceId = UUID.randomUUID().toString();
        PostgresStore store = new PostgresStore(JdbcProbes.failing(hikari, fail), hikari, PgUrl.parse(pg.dsn));
        Throwable error = null;
        try {
            store.registerSession(new Device(deviceId, "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a",
                    Instant.now());
        } catch (Throwable t) {
            error = t;
        }
        assertThat(error).isNotNull();
        assertThat(count("devices", deviceId)).isZero();
        assertThat(count("device_sessions", deviceId)).isZero();
        assertThat(pg.pool.sql("SELECT count(*) FROM outbox WHERE aggregate_id=?").param(deviceId)
                .query(Long.class).single()).isZero();
        awaitIdle();
        pg.store.ping();
        return error;
    }

    private long count(String table, String deviceId) {
        return pg.pool.sql("SELECT count(*) FROM " + table + " WHERE device_id=?").param(deviceId)
                .query(Long.class).single();
    }

    private void awaitIdle() {
        long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        int active = -1;
        while (System.nanoTime() < end) {
            active = hikari.getHikariPoolMXBean().getActiveConnections();
            if (active == 0) {
                return;
            }
            try {
                Thread.sleep(20);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                break;
            }
        }
        assertThat(active).isZero();
    }
}
