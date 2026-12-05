package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import java.net.InetAddress;
import java.net.ServerSocket;
import java.sql.SQLException;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * {@link PgPhysicalDataSource#wakeCreators}: which pool workers a borrow may wake, without PostgreSQL. A worker
 * whose last dial failed is in Hikari's backoff sleep; a worker inside a dial is never interrupted; the dial after a
 * wake starts with the wake's interrupt cleared, so it reaches the server.
 */
@Timeout(60)
class PoolCreatorWakeTest {

    private static final PgBounds BOUNDS = PgBounds.DEFAULT.withLogin(Duration.ofSeconds(1));

    private static PgPhysicalDataSource source(int port) {
        PgUrl url = PgUrl.build("postgres://fleetrelay:x@127.0.0.1:" + port + "/fleetrelay?sslmode=disable",
                PgUrl.Sources.test(Map.of(), List.of())).url;
        return new PgPhysicalDataSource(url.jdbcUrl(), BOUNDS.poolProperties(url), 1);
    }

    private static int refusedPort() throws Exception {
        try (ServerSocket s = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            return s.getLocalPort();
        }
    }

    @Test
    void aWakeEndsTheBackoffSleepOfAWorkerWhoseDialFailed() throws Exception {
        PgPhysicalDataSource physical = source(refusedPort());
        assertThat(physical.creatorBackingOff()).isFalse();
        CountDownLatch failed = new CountDownLatch(1);
        CountDownLatch woke = new CountDownLatch(1);
        Thread worker = physical.poolThread(() -> {
            try {
                physical.getConnection().close();
            } catch (SQLException expected) {
                failed.countDown();
            }
            try {
                Thread.sleep(30_000); // stands for Hikari's backoff sleep
            } catch (InterruptedException e) {
                woke.countDown();
            }
        });
        worker.start();
        assertThat(failed.await(10, TimeUnit.SECONDS)).isTrue();
        assertThat(physical.creatorBackingOff()).isTrue();
        assertThat(physical.wakeCreators()).as("workers woken (one creator task to queue in place of each)")
                .isEqualTo(1);
        assertThat(woke.await(5, TimeUnit.SECONDS)).as("the backoff sleep ended").isTrue();
        assertThat(physical.creatorBackingOff()).isFalse();
        worker.join(5_000);
        assertThat(worker.isAlive()).isFalse();
    }

    @Test
    void aThreadThatIsNotAPoolWorkerIsNeverRecordedOrWoken() throws Exception {
        PgPhysicalDataSource physical = source(refusedPort());
        try {
            physical.getConnection().close();
        } catch (SQLException expected) {
            // refused
        }
        assertThat(physical.creatorBackingOff()).isFalse();
        assertThat(physical.wakeCreators()).isZero();
        assertThat(Thread.currentThread().isInterrupted()).isFalse();
    }

    @Test
    void aWorkerInsideADialIsNotInterruptedByAWake() throws Exception {
        try (SilentListener silent = new SilentListener()) {
            PgPhysicalDataSource physical = source(silent.port());
            AtomicReference<Throwable> second = new AtomicReference<>();
            AtomicBoolean interruptedAfter = new AtomicBoolean(true);
            AtomicLong dialMillis = new AtomicLong();
            CountDownLatch failedOnce = new CountDownLatch(1);
            // The first dial fails at the 1 s login bound (the worker is then backing off); the second dial is
            // still waiting for the silent server when the wake comes.
            Thread worker = physical.poolThread(() -> {
                try {
                    physical.getConnection().close();
                } catch (SQLException expected) {
                    failedOnce.countDown();
                }
                long start = System.nanoTime();
                try {
                    physical.getConnection().close();
                } catch (SQLException e) {
                    second.set(e);
                }
                dialMillis.set(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - start));
                interruptedAfter.set(Thread.currentThread().isInterrupted());
            });
            worker.start();
            assertThat(failedOnce.await(10, TimeUnit.SECONDS)).isTrue();
            // The second dial is waiting for the silent server's answer: wait until it has been accepted.
            long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
            while (silent.acceptedCount() < 2 && System.nanoTime() < until) {
                Thread.sleep(5);
            }
            assertThat(silent.acceptedCount()).isEqualTo(2);
            assertThat(physical.creatorBackingOff()).as("a dial in progress is not backing off").isFalse();
            assertThat(physical.wakeCreators()).as("a worker inside a dial is not woken").isZero();
            worker.join(10_000);
            assertThat(worker.isAlive()).isFalse();
            assertThat(second.get()).as("the silent server never answers the login").isNotNull();
            assertThat(dialMillis.get()).as("the dial ran to its 1 s login bound").isGreaterThanOrEqualTo(900);
            assertThat(interruptedAfter.get()).isFalse();
        }
    }

    @Test
    void theDialAfterAWakeStartsWithTheWakesInterruptCleared() throws Exception {
        try (SilentListener silent = new SilentListener()) {
            PgPhysicalDataSource physical = source(silent.port());
            CountDownLatch failed = new CountDownLatch(1);
            AtomicBoolean sawWake = new AtomicBoolean();
            AtomicReference<Throwable> after = new AtomicReference<>();
            Thread worker = physical.poolThread(() -> {
                try {
                    physical.getConnection().close();
                } catch (SQLException expected) {
                    failed.countDown();
                }
                // Hikari's loop can see the wake's interrupt before its next dial; keep the flag set (no sleep).
                long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(10);
                while (!Thread.currentThread().isInterrupted() && System.nanoTime() < until) {
                    Thread.onSpinWait();
                }
                sawWake.set(Thread.currentThread().isInterrupted());
                try {
                    physical.getConnection().close();
                } catch (SQLException e) {
                    after.set(e);
                }
            });
            worker.start();
            assertThat(failed.await(10, TimeUnit.SECONDS)).isTrue();
            assertThat(silent.acceptedCount()).isEqualTo(1);
            assertThat(physical.creatorBackingOff()).isTrue();
            assertThat(physical.wakeCreators()).isEqualTo(1);
            worker.join(10_000);
            assertThat(worker.isAlive()).isFalse();
            assertThat(sawWake.get()).as("the wake interrupted the worker").isTrue();
            // With the interrupt still set, the socket connect would fail before reaching the listener.
            assertThat(silent.acceptedCount()).as("the dial after the wake reached the server").isEqualTo(2);
            assertThat(after.get()).hasStackTraceContaining("timed out");
        }
    }

    @Test
    void aWakeAfterTheLoginsStopDoesNothing() throws Exception {
        PgPhysicalDataSource physical = source(refusedPort());
        CountDownLatch failed = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicBoolean interrupted = new AtomicBoolean();
        Thread worker = physical.poolThread(() -> {
            try {
                physical.getConnection().close();
            } catch (SQLException expected) {
                failed.countDown();
            }
            try {
                release.await();
            } catch (InterruptedException e) {
                interrupted.set(true);
            }
        });
        System.setProperty("fleetrelay.store.skip-creator-interrupt", "true");
        try {
            worker.start();
            assertThat(failed.await(10, TimeUnit.SECONDS)).isTrue();
            physical.stopLogins();
            assertThat(physical.wakeCreators()).as("nothing to queue once the pool is closing").isZero();
            Thread.sleep(200);
            release.countDown();
            worker.join(5_000);
            assertThat(interrupted.get()).as("no wake once the pool is closing").isFalse();
        } finally {
            System.clearProperty("fleetrelay.store.skip-creator-interrupt");
        }
    }
}
