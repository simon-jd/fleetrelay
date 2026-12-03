package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import com.zaxxer.hikari.HikariDataSource;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * I2, "the lock stays outside the pool": the dispatcher's advisory lock lives on its own connection, so a pool of
 * one still serves store calls while the lock is held, the pool never counts the leadership connection, and
 * replacing the pool's connections leaves the lock holder alone.
 */
@ResourceLock("fleetrelay-dispatcher-leadership")
class LeadershipPoolIsolationIT {

    private PostgresTestSupport pg;
    private PostgresStore store;
    private DispatcherLeadership leader;

    @AfterEach
    void cleanup() {
        if (leader != null) {
            leader.close();
        }
        if (store != null) {
            store.close();
        }
        if (pg != null) {
            pg.close();
        }
    }

    @Test
    void aPoolOfOneServesStoreCallsWhileTheLockIsHeld() throws Exception {
        pg = PostgresTestSupport.create();
        store = PostgresStore.open(pg.dsn + "&pool_max_conns=1");
        leader = store.tryDispatcherLeadership().orElseThrow();
        assertThat(store.listDevices()).isNull();
        store.ping();
        HikariDataSource hikari = (HikariDataSource) store.dataSource();
        assertThat(hikari.getHikariPoolMXBean().getTotalConnections()).as("pool connections").isEqualTo(1);
        int poolPid = poolBackendPid();
        assertThat(poolPid).isNotEqualTo(leader.backendPid());
        assertThat(lockHolders()).as("advisory lock holders").isEqualTo(leader.backendPid());
        leader.check();
    }

    @Test
    void replacingThePoolConnectionsLeavesTheLockHolderAlone() throws Exception {
        pg = PostgresTestSupport.create();
        store = PostgresStore.open(pg.dsn + "&pool_max_conns=1");
        leader = store.tryDispatcherLeadership().orElseThrow();
        int holder = leader.backendPid();
        int before = poolBackendPid();
        ((HikariDataSource) store.dataSource()).getHikariPoolMXBean().softEvictConnections();
        int after = before;
        long until = System.nanoTime() + Duration.ofSeconds(10).toNanos();
        while (after == before && System.nanoTime() < until) {
            Thread.sleep(50);
            after = poolBackendPid();
        }
        assertThat(after).as("the pool's backend after softEvictConnections").isNotEqualTo(before);
        assertThat(leader.backendPid()).isEqualTo(holder);
        assertThat(lockHolders()).isEqualTo(holder);
        leader.check();
        assertThat(DispatcherLeadership.tryAcquire(PgUrl.parse(pg.dsn))).as("a second session").isEmpty();
    }

    private int poolBackendPid() throws SQLException {
        try (Connection c = store.dataSource().getConnection(); Statement st = c.createStatement();
                ResultSet rs = st.executeQuery("SELECT pg_backend_pid()")) {
            rs.next();
            return rs.getInt(1);
        }
    }

    /** The single backend holding the dispatcher's advisory lock. */
    private int lockHolders() {
        return pg.pool.sql("""
                SELECT pid FROM pg_locks
                WHERE locktype='advisory' AND granted AND objsubid=1
                  AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                  AND classid = (hashtext('fleetrelay-dispatcher-v1')::bigint >> 32)::int::oid
                  AND objid = hashtext('fleetrelay-dispatcher-v1')::oid
                """).query(Integer.class).single();
    }
}
