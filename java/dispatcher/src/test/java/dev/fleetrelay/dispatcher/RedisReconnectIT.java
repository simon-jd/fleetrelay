package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * One dispatcher connection across Redis restarts, the F07 negative control (the start copy's client), and a frozen
 * command timeout.
 */
@Timeout(180)
class RedisReconnectIT {

    @Test
    void restartsKeepASingleConnection() throws Exception {
        try (Lab lab = Lab.open(); PrivateRedis redis = PrivateRedis.start()) {
            LettuceRedisOps ops = new LettuceRedisOps(redis.address);
            try (Support.Loop loop = new Support.Loop(DispatchStore.of(lab.store), new Support.NoopLead(), ops, 3,
                    () -> {})) {
            for (int i = 0; i < 3; i++) {
                AtomicBoolean over = new AtomicBoolean();
                AtomicInteger samples = new AtomicInteger();
                AtomicBoolean polling = new AtomicBoolean(true);
                Thread poller = Thread.ofVirtual().start(() -> {
                    while (polling.get()) {
                        int count = redis.probe.dispatcherConnections();
                        samples.incrementAndGet();
                        if (count > 1) {
                            over.set(true);
                        }
                        Support.sleep(Duration.ofMillis(100));
                    }
                });
                // A3: Redis stays down for 2 s while a due row forces XADD attempts. The row is inserted after the
                // stop, so it cannot be published before the outage.
                redis.container.stop();
                String id = insertDue(lab, "restart-" + i + "-" + UUID.randomUUID());
                Thread kicker = keepDue(lab, id);
                Support.sleep(Duration.ofSeconds(2));
                redis.container.start();
                redis.awaitPing(Duration.ofSeconds(10));
                long restarted = System.nanoTime();
                assertPublished(lab, id, Duration.ofSeconds(15));
                kicker.interrupt();
                kicker.join(2000);
                long settle = Duration.ofSeconds(5).toNanos() - (System.nanoTime() - restarted);
                if (settle > 0) {
                    Support.sleep(Duration.ofNanos(settle));
                }
                polling.set(false);
                poller.join(2000);
                assertThat(samples.get()).isGreaterThanOrEqualTo(50);
                assertThat(over).isFalse();
                assertThat(redis.container.getMappedPort(6379)).isEqualTo(redis.hostPort);
                assertThat(redis.probe.dispatcherConnections()).isEqualTo(1);
            }
            }
        }
    }

    @Test
    void autoReconnectWithoutClosingTheOldConnectionExceedsOne() throws Exception {
        try (Lab lab = Lab.open(); PrivateRedis redis = PrivateRedis.start()) {
            RedisOps ops = new StartCopyRedisOps(redis.address);
            try (Support.Loop loop = new Support.Loop(DispatchStore.of(lab.store), new Support.NoopLead(), ops, 3,
                    () -> {})) {
            String before = insertDue(lab, "f07-before-" + UUID.randomUUID());
            assertPublished(lab, before, Duration.ofSeconds(15));
            // The leak must come from the restart: one connection before it.
            assertThat(redis.probe.dispatcherConnections()).isEqualTo(1);
            redis.container.stop();
            String id = insertDue(lab, "f07-" + UUID.randomUUID());
            Thread kicker = keepDue(lab, id);
            Support.sleep(Duration.ofSeconds(2));
            redis.container.start();
            redis.awaitPing(Duration.ofSeconds(10));
            boolean sawExtra = false;
            long end = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            while (System.nanoTime() < end) {
                if (redis.probe.dispatcherConnections() > 1) {
                    sawExtra = true;
                    break;
                }
                Support.sleep(Duration.ofMillis(100));
            }
            kicker.interrupt();
            kicker.join(2000);
            assertThat(sawExtra).isTrue();
            }
        }
    }

    @Test
    void frozenCommandsDeferInsideTheTimeoutAndPublishAfterThaw() throws Exception {
        try (Lab lab = Lab.open(); PrivateRedis redis = PrivateRedis.start();
                dev.fleetrelay.testsupport.FreezingTcpProxy proxy = dev.fleetrelay.testsupport.FreezingTcpProxy.open(
                        new java.net.InetSocketAddress("127.0.0.1", redis.hostPort))) {
            String via = "127.0.0.1:" + proxy.listenAddress().getPort();
            LettuceRedisOps real = new LettuceRedisOps(via);
            AtomicLong failures = new AtomicLong();
            java.util.List<Long> took = new java.util.concurrent.CopyOnWriteArrayList<>();
            RedisOps timing = new RedisOps() {
                @Override
                public String get(String key) {
                    return real.get(key);
                }

                @Override
                public String xadd(String stream, long maxLen, Map<String, String> fields) {
                    long started = System.nanoTime();
                    try {
                        return real.xadd(stream, maxLen, fields);
                    } catch (RuntimeException e) {
                        took.add(System.nanoTime() - started);
                        failures.incrementAndGet();
                        throw e;
                    }
                }

                @Override
                public void ping() {
                    real.ping();
                }

                @Override
                public void close() {
                    real.close();
                }
            };
            real.ping();
            lab.exec("CREATE TABLE backoff_seen(delta_us bigint)");
            lab.exec("""
                    CREATE FUNCTION record_backoff() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                      IF NEW.publication_failures = 1 AND OLD.publication_failures = 0 THEN
                        INSERT INTO backoff_seen(delta_us) VALUES (
                          (EXTRACT(EPOCH FROM (NEW.next_publish_at - clock_timestamp())) * 1000000)::bigint);
                      END IF;
                      RETURN NEW;
                    END $$
                    """);
            lab.exec("CREATE TRIGGER record_backoff BEFORE UPDATE ON outbox "
                    + "FOR EACH ROW EXECUTE FUNCTION record_backoff()");
            String first = insertDue(lab, "frozen-a-" + UUID.randomUUID());
            String second = insertDue(lab, "frozen-b-" + UUID.randomUUID());
            AtomicBoolean over = new AtomicBoolean();
            Thread poller = Thread.ofVirtual().start(() -> {
                while (!Thread.currentThread().isInterrupted()) {
                    if (redis.probe.dispatcherConnections() > 1) {
                        over.set(true);
                    }
                    Support.sleep(Duration.ofMillis(100));
                }
            });
            proxy.freeze();
            try (Support.Loop loop = new Support.Loop(DispatchStore.of(lab.store), new Support.NoopLead(), timing, 3,
                    () -> {})) {
                long waited = System.nanoTime() + Duration.ofSeconds(12).toNanos();
                while (failures.get() < 2 && System.nanoTime() < waited) {
                    Support.sleep(Duration.ofMillis(50));
                }
                assertThat(failures.get()).isGreaterThanOrEqualTo(2);
                assertThat(took).hasSizeGreaterThanOrEqualTo(2);
                for (int i = 0; i < 2; i++) {
                    assertThat(Duration.ofNanos(took.get(i)))
                            .isBetween(Duration.ofMillis(1500), Duration.ofMillis(3000));
                }
                Long delta = lab.jdbc.sql("SELECT delta_us FROM backoff_seen LIMIT 1").query(Long.class).optional()
                        .orElse(null);
                assertThat(delta).isNotNull();
                assertThat(delta).isBetween(499_000L, 1_000_000L);
                proxy.thaw();
                long thawed = System.nanoTime();
                assertPublished(lab, first, Duration.ofSeconds(8));
                assertPublished(lab, second, Duration.ofSeconds(8));
                assertThat(Duration.ofNanos(System.nanoTime() - thawed)).isLessThan(Duration.ofSeconds(8));
                assertThat(over).isFalse();
            } finally {
                poller.interrupt();
                poller.join(2000);
            }
        }
    }

    /** Keeps {@code id} due every 100 ms, so the loop retries XADD instead of waiting out the backoff. */
    private static Thread keepDue(Lab lab, String id) {
        return Thread.ofVirtual().start(() -> {
            while (!Thread.currentThread().isInterrupted()) {
                lab.exec("UPDATE outbox SET next_publish_at=now() WHERE outbox_id=?::uuid AND published_at IS NULL",
                        id);
                try {
                    Thread.sleep(100);
                } catch (InterruptedException e) {
                    return;
                }
            }
        });
    }

    private static String insertDue(Lab lab, String key) {
        String id = UUID.randomUUID().toString();
        lab.exec("INSERT INTO outbox(outbox_id,aggregate_id,kind,payload,business_key) "
                + "VALUES(?::uuid,?, 'lease.changed','{}',?)", id, key, key);
        return id;
    }

    private static void assertPublished(Lab lab, String id, Duration bound) {
        long end = System.nanoTime() + bound.toNanos();
        while (System.nanoTime() < end) {
            Boolean published = lab.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                    .param(id).query(Boolean.class).single();
            if (Boolean.TRUE.equals(published)) {
                return;
            }
            Support.sleep(Duration.ofMillis(50));
        }
        throw new AssertionError("row " + id + " stayed unpublished");
    }
}
