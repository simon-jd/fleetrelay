package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.util.Optional;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * A peer that accepts and then stops forwarding. Every test asserts the proxy accepted no extra connection: a query
 * timeout would open one to send {@code CancelRequest}. The blocked check runs on a platform thread.
 */
@ResourceLock("fleetrelay-dispatcher-leadership")
class FrozenPeerLeadershipIT {

    private PostgresTestSupport pg;
    private FrozenProxy proxy;
    private DispatcherLeadership leader;

    @AfterEach
    void cleanup() {
        if (leader != null) {
            leader.close();
            leader = null;
        }
        if (proxy != null) {
            proxy.close();
            proxy = null;
        }
        if (pg != null) {
            pg.close();
            pg = null;
        }
    }

    @Test
    void tryAcquireOnFrozenProxyFails() throws Exception {
        pg = PostgresTestSupport.create();
        proxy = FrozenProxy.inFrontOf(pg.dsn);
        proxy.freeze();
        String via = proxy.retarget(pg.dsn);
        AtomicReference<Throwable> error = new AtomicReference<>();
        Thread attempt = new Thread(() -> {
            try {
                DispatcherLeadership.tryAcquire(PgUrl.parse(via));
                error.set(new AssertionError("acquired"));
            } catch (Throwable t) {
                error.set(t);
            }
        });
        attempt.setDaemon(true);
        attempt.start();
        assertThat(attempt.join(Duration.ofSeconds(3))).isTrue();
        assertThat(error.get()).isInstanceOf(StoreException.class);
        assertThat(proxy.extraAccepts()).isZero();
        proxy.close();
        proxy = null;
        DispatcherLeadership direct = awaitLeader(pg.dsn);
        direct.close();
    }

    @Test
    void closeOnFrozenIdleLeaderIsBounded() throws Exception {
        pg = PostgresTestSupport.create();
        proxy = FrozenProxy.inFrontOf(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(PgUrl.parse(proxy.retarget(pg.dsn))).orElseThrow();
        leader.check();
        proxy.freeze();
        returnsWithin(Duration.ofMillis(2500), leader::close);
        assertThat(proxy.extraAccepts()).isZero();
        returnsWithin(Duration.ofMillis(200), leader::close);
        assertThat(proxy.extraAccepts()).isZero();
        leader = null;
        proxy.close();
        proxy = null;
        DispatcherLeadership direct = awaitLeader(pg.dsn);
        direct.close();
    }

    @Test
    void closeDuringBlockedCheck() throws Exception {
        pg = PostgresTestSupport.create();
        proxy = FrozenProxy.inFrontOf(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(PgUrl.parse(proxy.retarget(pg.dsn))).orElseThrow();
        proxy.freeze();
        AtomicReference<Throwable> error = new AtomicReference<>();
        long[] finished = new long[1];
        Thread checker = new Thread(() -> {
            try {
                leader.check();
            } catch (Throwable t) {
                error.set(t);
            } finally {
                finished[0] = System.nanoTime();
            }
        });
        checker.start();
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (leader.phase() != DispatcherLeadership.Phase.CHECKING) {
            if (System.nanoTime() > deadline) {
                throw new AssertionError("check did not enter CHECKING");
            }
            Thread.sleep(10);
        }
        Thread.sleep(300);
        long[] closedAt = new long[1];
        returnsWithin(Duration.ofMillis(1000), () -> {
            leader.close();
            closedAt[0] = System.nanoTime();
        });
        assertThat(checker.join(Duration.ofMillis(1000))).isTrue();
        assertThat(finished[0] - closedAt[0]).isLessThanOrEqualTo(Duration.ofMillis(1000).toNanos());
        assertThat(error.get()).isInstanceOf(Exception.class);
        assertThat(proxy.extraAccepts()).isZero();
        leader = null;
        proxy.close();
        proxy = null;
        DispatcherLeadership direct = awaitLeader(pg.dsn);
        direct.close();
    }

    @Test
    void failedCheckKeepsTheLockUntilClose() throws Exception {
        pg = PostgresTestSupport.create();
        proxy = FrozenProxy.inFrontOf(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(PgUrl.parse(proxy.retarget(pg.dsn))).orElseThrow();
        proxy.freeze();
        LeadershipShutdownHarness.Outcome outcome = LeadershipShutdownHarness.onFailedCheck(leader, () ->
                assertThat(DispatcherLeadership.tryAcquire(PgUrl.parse(pg.dsn))).isEmpty());
        assertThat(outcome.events()).containsExactly("cancel", "worker-returned", "close");
        assertThat(outcome.checkNanos()).isLessThanOrEqualTo(Duration.ofSeconds(3).toNanos());
        assertThat(proxy.extraAccepts()).isZero();
        leader = null;
        proxy.close();
        proxy = null;
        DispatcherLeadership direct = awaitLeader(pg.dsn);
        direct.close();
    }

    /**
     * The harness's bounded joins: with the leader's read bound off a frozen check never returns, and the harness
     * fails within its 10 s check join instead of hanging the build.
     */
    @Test
    void shutdownHarnessFailsInsteadOfHanging() throws Exception {
        pg = PostgresTestSupport.create();
        proxy = FrozenProxy.inFrontOf(pg.dsn);
        leader = DispatcherLeadership.tryAcquire(PgUrl.parse(proxy.retarget(pg.dsn)),
                PgBounds.DEFAULT.withLeaderRead(Duration.ZERO)).orElseThrow();
        proxy.freeze();
        AtomicReference<Throwable> error = new AtomicReference<>();
        Thread harness = new Thread(() -> {
            try {
                LeadershipShutdownHarness.onFailedCheck(leader, () -> {});
            } catch (Throwable t) {
                error.set(t);
            }
        });
        harness.setDaemon(true);
        long t0 = System.nanoTime();
        harness.start();
        assertThat(harness.join(Duration.ofSeconds(12))).as("harness returned within 12 s").isTrue();
        assertThat(Duration.ofNanos(System.nanoTime() - t0)).isGreaterThanOrEqualTo(
                LeadershipShutdownHarness.CHECK_JOIN);
        assertThat(error.get()).isInstanceOf(AssertionError.class)
                .hasMessageContaining("leadership check did not return");
        leader.close();
        leader = null;
        proxy.close();
        proxy = null;
        DispatcherLeadership direct = awaitLeader(pg.dsn);
        direct.close();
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
