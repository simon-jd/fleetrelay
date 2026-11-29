package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import io.lettuce.core.api.StatefulRedisConnection;
import java.lang.reflect.Proxy;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CyclicBarrier;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;

/** The shared Redis connect (AM12 H2): one attempt per round, immune to waiter interrupts, retried after failure. */
class RedisPresenceTest {

    @SuppressWarnings("unchecked")
    private static StatefulRedisConnection<String, byte[]> fakeConnection() {
        return (StatefulRedisConnection<String, byte[]>) Proxy.newProxyInstance(
                RedisPresenceTest.class.getClassLoader(), new Class<?>[] {StatefulRedisConnection.class},
                (proxy, method, args) -> switch (method.getName()) {
                    case "hashCode" -> System.identityHashCode(proxy);
                    case "equals" -> proxy == args[0];
                    case "toString" -> "fake-connection";
                    default -> null;
                });
    }

    /**
     * Ten callers, twenty rounds, exactly one connect attempt per round. The {@code afterEmptyRead} seam holds every
     * caller after it saw no connection until all ten have seen it, so the {@code compareAndSet} race is forced on
     * every round: a version that installs its placeholder with {@code set} makes ten attempts (evidence:
     * build/diagnostics/round-1/redis-cas-mutation.log).
     */
    @Test
    void concurrentCallersShareOneAttempt() throws Exception {
        for (int round = 0; round < 20; round++) {
            AtomicInteger attempts = new AtomicInteger();
            CompletableFuture<StatefulRedisConnection<String, byte[]>> pending = new CompletableFuture<>();
            RedisPresence presence = new RedisPresence(() -> {
                attempts.incrementAndGet();
                return pending;
            });
            CyclicBarrier allSawEmpty = new CyclicBarrier(10);
            presence.afterEmptyRead = () -> {
                try {
                    allSawEmpty.await(5, TimeUnit.SECONDS);
                } catch (Exception e) {
                    throw new IllegalStateException(e);
                }
            };
            CyclicBarrier barrier = new CyclicBarrier(10);
            List<Object> results = new CopyOnWriteArrayList<>();
            List<Thread> threads = new ArrayList<>();
            for (int i = 0; i < 10; i++) {
                threads.add(Thread.ofVirtual().start(() -> {
                    try {
                        barrier.await(5, TimeUnit.SECONDS);
                        results.add(presence.connection());
                    } catch (Exception e) {
                        results.add(e);
                    }
                }));
            }
            Thread.sleep(50);
            StatefulRedisConnection<String, byte[]> connection = fakeConnection();
            pending.complete(connection);
            for (Thread t : threads) {
                t.join(5000);
            }
            assertThat(attempts.get()).as("round %d", round).isEqualTo(1);
            assertThat(results).hasSize(10).allMatch(r -> r == connection);
        }
    }

    /** An interrupted waiter fails alone; the attempt still completes and its connection is kept and reused. */
    @Test
    void interruptedWaiterLeavesTheAttemptAlone() throws Exception {
        AtomicInteger attempts = new AtomicInteger();
        CompletableFuture<StatefulRedisConnection<String, byte[]>> pending = new CompletableFuture<>();
        RedisPresence presence = new RedisPresence(() -> {
            attempts.incrementAndGet();
            return pending;
        });
        List<Throwable> failure = new CopyOnWriteArrayList<>();
        Thread waiter = Thread.ofVirtual().start(() -> {
            try {
                presence.connection();
            } catch (RuntimeException e) {
                failure.add(e);
            }
        });
        Thread.sleep(100);
        waiter.interrupt();
        waiter.join(5000);
        assertThat(failure).hasSize(1);
        assertThat(waiter.isAlive()).isFalse();
        StatefulRedisConnection<String, byte[]> late = fakeConnection();
        pending.complete(late);
        assertThat(presence.currentAttempt()).isCompletedWithValue(late);
        assertThat(presence.connection()).isSameAs(late);
        assertThat(attempts.get()).isEqualTo(1);
    }

    /** A failed attempt clears the shared reference, so the next call makes a new attempt. */
    @Test
    void failureIsRetriedByTheNextCall() {
        AtomicInteger attempts = new AtomicInteger();
        RedisPresence presence = new RedisPresence(() -> {
            if (attempts.incrementAndGet() == 1) {
                return CompletableFuture.failedFuture(new IllegalStateException("connection refused"));
            }
            return CompletableFuture.completedFuture(fakeConnection());
        });
        assertThatThrownBy(presence::connection).hasMessageContaining("connection refused");
        assertThat(presence.currentAttempt()).isNull();
        assertThat(presence.connection()).isNotNull();
        assertThat(attempts.get()).isEqualTo(2);
    }

    /** A synchronous throw from the connector completes the placeholder exceptionally instead of hanging waiters. */
    @Test
    void synchronousThrowFailsTheAttempt() {
        AtomicInteger attempts = new AtomicInteger();
        RedisPresence presence = new RedisPresence(() -> {
            attempts.incrementAndGet();
            throw new IllegalArgumentException("bad address");
        });
        assertThatThrownBy(presence::connection).hasMessageContaining("bad address");
        assertThatThrownBy(presence::connection).hasMessageContaining("bad address");
        assertThat(attempts.get()).isEqualTo(2);
    }

    /** R2-P1: go-redis v9.22 dialConn repeats a failed TCP dial up to 5 times, 100 ms apart, inside one connect. */
    @Test
    void failedDialsAreRepeatedInsideOneConnect() {
        AtomicInteger attempts = new AtomicInteger();
        RedisPresence presence = new RedisPresence(() -> attempts.incrementAndGet() <= 3
                ? CompletableFuture.failedFuture(new java.net.ConnectException("Connection refused"))
                : CompletableFuture.completedFuture(fakeConnection()));
        long started = System.nanoTime();
        assertThat(presence.connection()).isNotNull();
        long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        assertThat(attempts.get()).isEqualTo(4);
        assertThat(millis).isBetween(300L, 1500L);
    }

    /** Five failed dials end the connect with the last dial error, after four 100 ms pauses (none after the last). */
    @Test
    void fiveFailedDialsFailTheConnect() {
        AtomicInteger attempts = new AtomicInteger();
        RedisPresence presence = new RedisPresence(() -> CompletableFuture.failedFuture(
                new java.net.ConnectException("refused " + attempts.incrementAndGet())));
        long started = System.nanoTime();
        assertThatThrownBy(presence::connection).hasMessageContaining("refused 5");
        long millis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started);
        assertThat(attempts.get()).isEqualTo(5);
        assertThat(millis).isBetween(400L, 1500L);
        assertThat(presence.currentAttempt()).isNull();
    }

    /** An address net.Dial rejects is a dial error too (redis://..., port 99999, no port). */
    @Test
    void rejectedAddressIsADialError() {
        AtomicInteger attempts = new AtomicInteger();
        RedisPresence presence = new RedisPresence(() -> {
            attempts.incrementAndGet();
            return CompletableFuture.completedFuture(null).thenApply(x -> {
                RedisPresence.uri("redis://127.0.0.1:1");
                return fakeConnection();
            });
        });
        assertThatThrownBy(presence::connection).hasMessageContaining("dial tcp redis://127.0.0.1:1");
        assertThat(attempts.get()).isEqualTo(5);
    }

    /** dialErrorsNum: after PoolSize failed connects, a connect fails at once with the last dial error. */
    @Test
    void saturatedDialErrorsFailWithoutDialling() {
        AtomicInteger attempts = new AtomicInteger();
        try (RedisPresence presence = new RedisPresence(() -> CompletableFuture.failedFuture(
                new java.net.ConnectException("refused " + attempts.incrementAndGet())))) {
            presence.poolSize = 2;
            assertThatThrownBy(presence::connection).hasMessageContaining("refused 5");
            assertThatThrownBy(presence::connection).hasMessageContaining("refused 10");
            long started = System.nanoTime();
            // the last dial error: the second connect's, or tryDial's once it has probed (go-redis setLastDialError)
            assertThatThrownBy(presence::connection).hasCauseInstanceOf(RedisPresence.CircuitOpen.class)
                    .satisfies(e -> assertThat(e.getMessage()).containsAnyOf("refused 10", "dial tcp : "));
            assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)).isLessThan(100L);
            assertThat(attempts.get()).isEqualTo(10);
        }
    }

    /** R2-P2: go-redis shouldRetry and isBadConn for server error replies. */
    @Test
    void errorRepliesFollowGoRedisRetryAndBadConnRules() {
        for (String retried : new String[] {"LOADING Redis is loading the dataset in memory",
                "READONLY You can't write against a read only replica.", "CLUSTERDOWN The cluster is down",
                "TRYAGAIN Multiple keys request during rehashing of slot", "MASTERDOWN Link with MASTER is down",
                "NOREPLICAS Not enough good replicas to write.", "ERR max number of clients reached",
                "ERR Error running script: -READONLY You can't write against a read only replica."}) {
            assertThat(RedisPresence.retryableReply(retried)).as(retried).isTrue();
        }
        for (String kept : new String[] {"WRONGTYPE Operation against a key holding the wrong kind of value",
                "ERR unknown command", "NOAUTH Authentication required.", "LOADING", "MOVED 1 127.0.0.1:7000",
                "BUSY Redis is busy running a script."}) {
            assertThat(RedisPresence.retryableReply(kept)).as(kept).isFalse();
        }
        try (RedisPresence presence = new RedisPresence("127.0.0.1:7000")) {
            assertThat(presence.badConnReply("READONLY You can't write against a read only replica.")).isTrue();
            assertThat(presence.badConnReply("MOVED 3999 127.0.0.1:7000")).isTrue();
            assertThat(presence.badConnReply("MOVED 3999 127.0.0.1:7001")).isFalse();
            assertThat(presence.badConnReply("WRONGTYPE Operation against a key holding the wrong kind of value"))
                    .isFalse();
            assertThat(presence.badConnReply("LOADING Redis is loading the dataset in memory")).isFalse();
        }
    }

    /** AM14 c: go-redis dials network "unix" for an Addr starting with "/"; other forms keep net.Dial's rules. */
    @Test
    void slashAddressIsAUnixSocket() {
        io.lettuce.core.RedisURI uri = RedisPresence.uri("/x/r.sock");
        assertThat(uri.getSocket()).isEqualTo("/x/r.sock");
        assertThat(uri.getTimeout()).isEqualTo(RedisPresence.COMMAND_TIMEOUT);
        assertThatThrownBy(() -> RedisPresence.uri("r.sock")).isInstanceOf(RedisPresence.DialFailure.class)
                .hasMessageStartingWith("dial tcp r.sock: ");
        assertThatThrownBy(() -> RedisPresence.uri("")).isInstanceOf(RedisPresence.DialFailure.class)
                .hasMessageStartingWith("dial tcp : ");
        assertThat(RedisPresence.uri("127.0.0.1:6379").getSocket()).isNull();
    }

    /**
     * R4-1: go-redis counts one dial error per caller's failed dialConn. Four callers that share one failed connect
     * count four, so with PoolSize 4 the circuit is open afterwards: the next connect fails at once with the last
     * dial error and dials nothing.
     */
    @Test
    void everyWaitingCallerCountsADialError() throws Exception {
        AtomicInteger attempts = new AtomicInteger();
        try (RedisPresence presence = new RedisPresence(() -> CompletableFuture.failedFuture(
                new java.net.ConnectException("refused " + attempts.incrementAndGet())))) {
            presence.poolSize = 4;
            CyclicBarrier start = new CyclicBarrier(4);
            List<Throwable> failures = new CopyOnWriteArrayList<>();
            List<Thread> threads = new ArrayList<>();
            for (int i = 0; i < 4; i++) {
                threads.add(Thread.ofVirtual().start(() -> {
                    try {
                        start.await(5, TimeUnit.SECONDS);
                        presence.connection();
                    } catch (Exception e) {
                        failures.add(e);
                    }
                }));
            }
            for (Thread t : threads) {
                t.join(5000);
            }
            assertThat(failures).hasSize(4).allMatch(e -> e.getMessage().contains("refused 5"));
            assertThat(attempts.get()).as("one shared connect of five dials").isEqualTo(5);
            long started = System.nanoTime();
            // the last dial error: the shared connect's, or tryDial's once it has probed (go-redis setLastDialError)
            assertThatThrownBy(presence::connection).isInstanceOf(IllegalStateException.class)
                    .hasCauseInstanceOf(RedisPresence.CircuitOpen.class)
                    .satisfies(e -> assertThat(e.getMessage()).containsAnyOf("refused 5", "dial tcp : "));
            assertThat(TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - started)).isLessThan(100L);
            assertThat(attempts.get()).as("circuit open: no new dial").isEqualTo(5);
        }
    }
}
