package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.time.Duration;
import java.util.Optional;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.postgresql.PGConnection;
import org.springframework.jdbc.core.simple.JdbcClient;

/**
 * Advisory leadership on its dedicated connection. Termination is only {@code pg_terminate_backend} of the captured
 * leader pid. Another session's {@code pg_advisory_lock(1)} must survive that.
 */
@ResourceLock("fleetrelay-dispatcher-leadership")
class DispatcherLeadershipIT {

    private PostgresTestSupport pg;
    private DispatcherLeadership leader;
    private Connection other;

    @AfterEach
    void cleanup() throws Exception {
        if (other != null) {
            try {
                other.createStatement().execute("SELECT pg_advisory_unlock(1)");
            } catch (Exception ignored) {
                // the session may already be gone
            }
            other.close();
            other = null;
        }
        if (leader != null) {
            leader.close();
            leader = null;
        }
        if (pg != null) {
            pg.close();
            pg = null;
        }
    }

    @Test
    void singleLeaderUntilReleaseAndLossIsDetected() throws Exception {
        pg = PostgresTestSupport.create();
        PgUrl url = PgUrl.parse(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(url).orElseThrow();
        assertThat(DispatcherLeadership.tryAcquire(url)).isEmpty();
        pg.store.close();
        leader.check();
        PostgresStore again = PostgresStore.open(pg.dsn);
        try {
            assertThat(again.tryDispatcherLeadership()).isEmpty();
            int poolPid = JdbcClient.create(again.dataSource()).sql("SELECT pg_backend_pid()")
                    .query(Integer.class).single();
            assertThat(leader.backendPid()).isNotEqualTo(poolPid);
        } finally {
            again.close();
        }
        int queries = leader.queryCount();
        leader.close();
        assertThat(leader.queryCount()).isEqualTo(queries);
        leader.close();
        DispatcherLeadership next = DispatcherLeadership.tryAcquire(url).orElseThrow();
        next.close();
        leader = null;
    }

    @Test
    void failedCheckIsTerminal() throws Exception {
        pg = PostgresTestSupport.create();
        PgUrl url = PgUrl.parse(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(url).orElseThrow();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        leader.armAfterHeld(entered, release);
        AtomicReference<Throwable> error = new AtomicReference<>();
        AtomicBoolean interrupted = new AtomicBoolean();
        Thread checker = new Thread(() -> {
            try {
                leader.check();
            } catch (Throwable t) {
                error.set(t);
                interrupted.set(Thread.currentThread().isInterrupted());
            }
        });
        checker.start();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
        int queries = leader.queryCount();
        checker.interrupt();
        assertThat(checker.join(Duration.ofSeconds(5))).isTrue();
        assertThat(error.get()).isInstanceOf(StoreException.class);
        assertThat(interrupted).isTrue();
        assertThat(leader.phase()).isEqualTo(DispatcherLeadership.Phase.LOST);
        assertThatThrownBy(leader::check).isInstanceOf(IllegalStateException.class).hasMessage(DispatcherLeadership.LOST);
        assertThatThrownBy(leader::backendPid).isInstanceOf(IllegalStateException.class);
        assertThat(leader.queryCount()).isEqualTo(queries);
        assertThat(DispatcherLeadership.tryAcquire(url)).isEmpty();
        leader.close();
        DispatcherLeadership next = DispatcherLeadership.tryAcquire(url).orElseThrow();
        next.close();
        leader = null;
    }

    @Test
    void closeDuringHeldDoesNotReturnSuccess() throws Exception {
        pg = PostgresTestSupport.create();
        PgUrl url = PgUrl.parse(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(url).orElseThrow();
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        leader.armAfterHeld(entered, release);
        AtomicReference<Throwable> error = new AtomicReference<>();
        Thread checker = new Thread(() -> {
            try {
                leader.check();
            } catch (Throwable t) {
                error.set(t);
            }
        });
        checker.start();
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
        returnsWithin(Duration.ofMillis(500), leader::close);
        release.countDown();
        assertThat(checker.join(Duration.ofSeconds(2))).isTrue();
        Throwable thrown = error.get();
        if (thrown instanceof IllegalStateException) {
            assertThat(thrown).hasMessage(DispatcherLeadership.LOST);
        } else {
            assertThat(thrown).isInstanceOf(StoreException.class);
        }
        DispatcherLeadership probe = awaitLeader(pg.dsn);
        probe.close();
        leader = null;
    }

    @Test
    void terminateOnlyThatBackend() throws Exception {
        pg = PostgresTestSupport.create();
        PgUrl url = PgUrl.parse(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(url).orElseThrow();
        int pid = leader.backendPid();
        other = DriverManager.getConnection(url.jdbcUrl(), url.properties());
        other.createStatement().execute("SELECT pg_advisory_lock(1)");
        int otherPid = other.unwrap(PGConnection.class).getBackendPID();
        pg.pool.sql("SELECT pg_terminate_backend(?)").param(pid).query(Boolean.class).single();
        assertThatThrownBy(leader::check).isInstanceOf(StoreException.class);
        assertThat(leader.phase()).isEqualTo(DispatcherLeadership.Phase.LOST);
        try (ResultSet rs = other.createStatement().executeQuery("SELECT 1")) {
            assertThat(rs.next()).isTrue();
            assertThat(rs.getInt(1)).isEqualTo(1);
        }
        Boolean held = pg.pool.sql("SELECT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=?"
                        + " AND classid=0 AND objid=1 AND granted)")
                .param(otherPid).query(Boolean.class).single();
        assertThat(held).isTrue();
        leader.close();
        leader = null;
    }

    private static void returnsWithin(Duration bound, Runnable action) throws InterruptedException {
        AtomicReference<Throwable> error = new AtomicReference<>();
        Thread thread = new Thread(() -> {
            try {
                action.run();
            } catch (Throwable t) {
                error.set(t);
            }
        });
        thread.setDaemon(true);
        thread.start();
        assertThat(thread.join(bound)).as("returned within " + bound).isTrue();
        if (error.get() != null) {
            throw new AssertionError(error.get());
        }
    }

    private static DispatcherLeadership awaitLeader(String dsn) throws InterruptedException {
        PgUrl url = PgUrl.parse(dsn);
        long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < end) {
            Optional<DispatcherLeadership> got = DispatcherLeadership.tryAcquire(url);
            if (got.isPresent()) {
                return got.get();
            }
            Thread.sleep(50);
        }
        throw new AssertionError("lock did not become free");
    }
}
