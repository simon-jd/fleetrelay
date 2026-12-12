package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.CommandListener;
import dev.fleetrelay.store.ListenerTrace;
import java.net.SocketTimeoutException;
import java.sql.SQLException;
import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/** Only the listener travels through the two bridges. The second login waits for the test thread. */
final class FrozenSubscription implements CommandListener.Factory {
    final ListenerTrace first = new ListenerTrace();
    final ListenerTrace next = new ListenerTrace();
    final AtomicInteger opens = new AtomicInteger();
    final AtomicInteger idlePolls = new AtomicInteger();
    final CountDownLatch healthy = new CountDownLatch(1);
    final CountDownLatch resumePoll = new CountDownLatch(1);
    final CountDownLatch retry = new CountDownLatch(1);
    final CountDownLatch allowLogin = new CountDownLatch(1);
    final CountDownLatch registered = new CountDownLatch(1);

    private final String firstDsn;
    private final String nextDsn;
    private volatile long started;
    private volatile long failed;
    private volatile long closed;
    private volatile long retryAt;
    private volatile boolean releasedAtRetry;
    private volatile SQLException failure;

    FrozenSubscription(String firstDsn, String nextDsn) {
        this.firstDsn = firstDsn;
        this.nextDsn = nextDsn;
    }

    @Override
    public CommandListener open() throws SQLException, InterruptedException {
        int attempt = opens.incrementAndGet();
        if (attempt == 2) {
            retryAt = System.nanoTime();
            releasedAtRetry = first.released();
            retry.countDown();
            allowLogin.await();
            CommandListener result = next.open(nextDsn);
            registered.countDown();
            return result;
        }
        if (attempt != 1) {
            throw new SQLException("unexpected third listener login");
        }
        CommandListener session = first.open(firstDsn);
        return new CommandListener() {
            @Override
            public boolean poll() throws SQLException {
                boolean wake = session.poll();
                if (!wake) {
                    idlePolls.incrementAndGet();
                }
                return wake;
            }

            @Override
            public void heartbeat() throws SQLException {
                started = System.nanoTime();
                try {
                    session.heartbeat();
                } catch (SQLException e) {
                    failure = e;
                    failed = System.nanoTime();
                    throw e;
                }
                healthy.countDown();
                try {
                    resumePoll.await();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new SQLException("listener interrupted at healthy heartbeat boundary", e);
                }
            }

            @Override
            public void close() throws SQLException {
                session.close();
                closed = System.nanoTime();
            }
        };
    }

    void verifyFrozen(long freeze, int healthyPolls) throws Exception {
        assertThat(retry.await(11, TimeUnit.SECONDS)).as("first retry while the bridge stays frozen").isTrue();
        assertThat(first.heartbeats()).as("one successful and one failed JDBC heartbeat").isEqualTo(2);
        assertThat(idlePolls.get()).as("finite receives continued after freeze").isGreaterThan(healthyPolls);
        assertThat(started - freeze).as("heartbeat start after freeze (ns)")
                .isBetween(Duration.ofSeconds(5).toNanos(), Duration.ofSeconds(6).toNanos());
        assertThat(first.queryTimeoutMillis()).as("effective driver timeout at SELECT 1").isEqualTo(2_000);
        assertThat((Throwable) failure).as("stalled JDBC read").isNotNull().hasRootCauseInstanceOf(SocketTimeoutException.class);
        assertThat(failed - started).as("stalled heartbeat duration (ns)")
                .isBetween(0L, Duration.ofSeconds(3).toNanos());
        assertThat(closed - failed).as("local close after stalled heartbeat").isGreaterThanOrEqualTo(0L);
        assertThat(releasedAtRetry).as("client closed and timeout executor terminated on retry entry").isTrue();
        assertThat(retryAt - closed).as("first reconnect backoff (ns)")
                .isGreaterThanOrEqualTo(Duration.ofMillis(100).toNanos());
        assertThat(retryAt - freeze).as("reached retry within 11 s")
                .isLessThanOrEqualTo(Duration.ofSeconds(11).toNanos());
    }
}
