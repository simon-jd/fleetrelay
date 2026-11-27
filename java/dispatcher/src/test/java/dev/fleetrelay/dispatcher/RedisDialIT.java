package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import io.lettuce.core.RedisCommandExecutionException;
import java.net.InetSocketAddress;
import java.time.Duration;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** Dial cancel, dial timeout, close-during-dial, a stuck XADD, and a WRONGTYPE that keeps the connection. */
@Timeout(90)
class RedisDialIT {

    @Test
    void closeAndPingReturnWhileDialIsStuck() throws Exception {
        withFrozenProxy((proxy, via, redis) -> {
            proxy.freeze();
            try (LettuceRedisOps ops = new LettuceRedisOps(via)) {
                Thread dial = Thread.ofVirtual().start(() -> {
                    try {
                        ops.ping();
                    } catch (RuntimeException ignored) {
                        // The dial is cancelled by close or fails fast.
                    }
                });
                Support.sleep(Duration.ofMillis(200));
                long pingStarted = System.nanoTime();
                assertThatThrownBy(ops::ping).isInstanceOf(IllegalStateException.class);
                assertThat(Duration.ofNanos(System.nanoTime() - pingStarted)).isLessThan(Duration.ofSeconds(1));
                long closeStarted = System.nanoTime();
                ops.close();
                assertThat(Duration.ofNanos(System.nanoTime() - closeStarted)).isLessThan(Duration.ofSeconds(1));
                dial.join(2000);
            }
        });
    }

    @Test
    void cancelledAndTimedOutDialsLeaveIdle() throws Exception {
        withFrozenProxy((proxy, via, redis) -> {
            proxy.freeze();
            try (LettuceRedisOps ops = new LettuceRedisOps(via)) {
                Thread dial = Thread.ofVirtual().start(() -> {
                    try {
                        ops.ping();
                    } catch (RuntimeException ignored) {
                        // interrupted dial
                    }
                });
                Support.sleep(Duration.ofMillis(500));
                dial.interrupt();
                dial.join(2000);
                assertThat(dial.isAlive()).isFalse();
                assertThat(ops.state()).isEqualTo(LettuceRedisOps.State.IDLE);
            }
            try (LettuceRedisOps ops = new LettuceRedisOps(via)) {
                long started = System.nanoTime();
                assertThatThrownBy(ops::ping).isInstanceOf(RuntimeException.class);
                assertThat(Duration.ofNanos(System.nanoTime() - started))
                        .isBetween(Duration.ofMillis(1500), Duration.ofMillis(3000));
                assertThat(ops.state()).isEqualTo(LettuceRedisOps.State.IDLE);
                proxy.thaw();
                long again = System.nanoTime();
                ops.xadd("relay:dial:probe", 0, Map.of("k", "v"));
                assertThat(Duration.ofNanos(System.nanoTime() - again)).isLessThan(Duration.ofSeconds(1));
                Support.sleep(Duration.ofSeconds(3));
                assertThat(redis.probe.dispatcherConnections()).isEqualTo(1);
            }
        });
    }

    @Test
    void stuckXaddFailsInsideTheCommandTimeout() throws Exception {
        withFrozenProxy((proxy, via, redis) -> {
            try (LettuceRedisOps ops = new LettuceRedisOps(via)) {
                ops.ping();
                proxy.freeze();
                long started = System.nanoTime();
                assertThatThrownBy(() -> ops.xadd("relay:dial:stuck", 0, Map.of("k", "v")))
                        .isInstanceOf(RuntimeException.class);
                assertThat(Duration.ofNanos(System.nanoTime() - started))
                        .isBetween(Duration.ofMillis(1500), Duration.ofMillis(3000));
            }
        });
    }

    @Test
    void wrongTypeKeepsTheConnection() throws Exception {
        try (PrivateRedis redis = PrivateRedis.start(); LettuceRedisOps ops = new LettuceRedisOps(redis.address)) {
            redis.probe.set("not-a-stream", "x");
            assertThatThrownBy(() -> ops.xadd("not-a-stream", 0, Map.of("a", "b")))
                    .isInstanceOf(RedisCommandExecutionException.class);
            assertThat(ops.state()).isEqualTo(LettuceRedisOps.State.OPEN);
            ops.ping();
            assertThat(ops.state()).isEqualTo(LettuceRedisOps.State.OPEN);
        }
    }

    @FunctionalInterface
    interface FrozenCase {
        void run(DialProxy proxy, String via, PrivateRedis redis) throws Exception;
    }

    private static void withFrozenProxy(FrozenCase body) throws Exception {
        try (PrivateRedis redis = PrivateRedis.start();
                DialProxy proxy = DialProxy.open(new InetSocketAddress("127.0.0.1", redis.hostPort))) {
            String via = "127.0.0.1:" + proxy.listenAddress().getPort();
            body.run(proxy, via, redis);
        }
    }
}
