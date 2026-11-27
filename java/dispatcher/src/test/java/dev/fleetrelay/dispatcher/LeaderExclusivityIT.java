package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.store.PgUrl;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import io.lettuce.core.StreamMessage;
import java.net.URI;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.parallel.ResourceLock;

/**
 * No resident standby. The successor starts only after the leader has exited. A second process during a quiet period
 * exits 1. A {@code WRONGTYPE} defer is published later as the same attempt.
 */
@Timeout(180)
@ResourceLock("fleetrelay-dispatcher-leadership")
class LeaderExclusivityIT {

    @Test
    void successorPublishesEveryRowCommittedBeforeItStarts() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            insertDue(db, "seed-" + UUID.randomUUID());
            PgUrl otherUrl = PgUrl.parse(db.dsn);
            Connection other = DriverManager.getConnection(otherUrl.jdbcUrl(), otherUrl.properties());
            int otherPid;
            try (Statement st = other.createStatement()) {
                st.execute("SELECT pg_advisory_lock(1)");
                try (ResultSet rs = st.executeQuery("SELECT pg_backend_pid()")) {
                    rs.next();
                    otherPid = rs.getInt(1);
                }
            }
            int port = FreePort.ephemeral();
            ManagedProcess leader = ManagedProcess.start(Support.launcher(), env(db.dsn, redis.address, port));
            AtomicBoolean inserting = new AtomicBoolean(true);
            Thread inserter = Thread.ofVirtual().start(() -> {
                while (inserting.get()) {
                    insertDue(db, "tick-" + UUID.randomUUID());
                    Support.sleep(Duration.ofMillis(100));
                }
            });
            try {
                leader.awaitHttp200(URI.create("http://127.0.0.1:" + port + "/healthz"), Duration.ofSeconds(20));
                awaitRecentEvent(redis.probe, Duration.ofSeconds(15));
                int pid = advisoryPid(db);
                long t = redis.probe.timeMillis();
                long terminated = System.nanoTime();
                Boolean killed = db.jdbc.sql("SELECT pg_terminate_backend(?)").param(pid).query(Boolean.class).single();
                assertThat(killed).isTrue();
                while (redis.probe.timeMillis() < t + 3000) {
                    if (System.nanoTime() - terminated > Duration.ofSeconds(8).toNanos()) {
                        break;
                    }
                    Support.sleep(Duration.ofMillis(20));
                }
                long newestAtWindow = newestEvent(redis.probe);
                Duration left = Duration.ofNanos(Duration.ofSeconds(8).toNanos() - (System.nanoTime() - terminated));
                if (left.isNegative()) {
                    left = Duration.ZERO;
                }
                int code = Support.awaitExit(leader, left);
                long newestAtExit = newestEvent(redis.probe);
                assertThat(code).isZero();
                assertThat(newestAtWindow).isLessThanOrEqualTo(t + 3000);
                assertThat(newestAtExit).isLessThanOrEqualTo(t + 3000);
                assertThat(eventInWindow(redis.probe, t)).isTrue();
                Boolean otherAlive = db.jdbc.sql("SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE pid=?)")
                        .param(otherPid).query(Boolean.class).single();
                assertThat(otherAlive).isTrue();
                insertDue(db, "gap-" + UUID.randomUUID());
                inserting.set(false);
                inserter.join(2000);
                long before = db.unpublished();
                assertThat(before).isGreaterThan(0);
                int successorPort = FreePort.ephemeral();
                ManagedProcess successor = ManagedProcess.start(Support.launcher(),
                        env(db.dsn, redis.address, successorPort));
                try {
                    successor.awaitHttp200(URI.create("http://127.0.0.1:" + successorPort + "/healthz"),
                            Duration.ofSeconds(20));
                    awaitUnpublished(db, successor, Duration.ofSeconds(30));
                } finally {
                    if (successor.alive()) {
                        successor.stop(Duration.ofSeconds(5));
                    }
                    successor.close();
                }
            } finally {
                inserting.set(false);
                if (leader.alive()) {
                    leader.stop(Duration.ofSeconds(3));
                }
                leader.close();
                other.close();
            }
        }
    }

    @Test
    void quiescentPeerExitsWithoutPublishing() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            insertDue(db, "quiet-" + UUID.randomUUID());
            int port = FreePort.ephemeral();
            ManagedProcess leader = ManagedProcess.start(Support.launcher(), env(db.dsn, redis.address, port));
            try {
                leader.awaitHttp200(URI.create("http://127.0.0.1:" + port + "/healthz"), Duration.ofSeconds(20));
                awaitUnpublished(db, leader, Duration.ofSeconds(20));
                long first = redis.probe.xlen(RedisKeys.FLEET_EVENTS);
                Support.sleep(Duration.ofSeconds(1));
                long second = redis.probe.xlen(RedisKeys.FLEET_EVENTS);
                assertThat(second).isEqualTo(first).isGreaterThan(0);
                int otherPort = FreePort.ephemeral();
                ManagedProcess peer = ManagedProcess.start(Support.launcher(), env(db.dsn, redis.address, otherPort));
                try {
                    int code = Support.awaitExit(peer, Duration.ofSeconds(15));
                    assertThat(code).isEqualTo(1);
                    assertThat(Support.tail(peer)).contains("another dispatcher is already active");
                } finally {
                    if (peer.alive()) {
                        peer.stop(Duration.ofSeconds(2));
                    }
                    peer.close();
                }
                assertThat(redis.probe.xlen(RedisKeys.FLEET_EVENTS)).isEqualTo(second);
                assertThat(leader.alive()).isTrue();
            } finally {
                if (leader.alive()) {
                    leader.stop(Duration.ofSeconds(5));
                }
                leader.close();
            }
        }
    }

    @Test
    void wrongTypeDefersTheSameAttempt() throws Exception {
        try (PrivateDb db = PrivateDb.open(); PrivateRedis redis = PrivateRedis.start()) {
            Instant now = Instant.now();
            Command command = Support.seedCommand(db.store, now, Duration.ofMinutes(10));
            String gateway = "gw-" + UUID.randomUUID();
            DeviceSession session = Support.registerGateway(db.store, command, gateway, now);
            db.store.createAttempt(command.id(), gateway, session.generation(), now, now.plusSeconds(3));
            String stream = RedisKeys.gatewayCommands(gateway);
            redis.probe.set(stream, "not-a-stream");
            int port = FreePort.ephemeral();
            ManagedProcess leader = ManagedProcess.start(Support.launcher(), env(db.dsn, redis.address, port));
            try {
                leader.awaitHttp200(URI.create("http://127.0.0.1:" + port + "/healthz"), Duration.ofSeconds(20));
                awaitFailures(db, leader, Duration.ofSeconds(20));
                int pid = advisoryPid(db);
                db.jdbc.sql("SELECT pg_terminate_backend(?)").param(pid).query(Boolean.class).single();
                int code = Support.awaitExit(leader, Duration.ofSeconds(8));
                assertThat(code).isZero();
            } finally {
                if (leader.alive()) {
                    leader.stop(Duration.ofSeconds(3));
                }
                leader.close();
            }
            redis.probe.del(stream);
            db.jdbc.sql("UPDATE command_attempts SET attempt_deadline = now() - interval '1 second'").update();
            db.jdbc.sql("UPDATE outbox SET next_publish_at = now() + interval '60 seconds' "
                    + "WHERE kind='command.delivery'").update();
            int successorPort = FreePort.ephemeral();
            ManagedProcess successor = ManagedProcess.start(Support.launcher(),
                    env(db.dsn, redis.address, successorPort));
            try {
                successor.awaitHttp200(URI.create("http://127.0.0.1:" + successorPort + "/healthz"),
                        Duration.ofSeconds(20));
                Support.sleep(Duration.ofMillis(2500));
                Long attempts = db.jdbc.sql("SELECT count(*) FROM command_attempts").query(Long.class).single();
                assertThat(attempts).isEqualTo(1);
                assertThat(redis.probe.xlen(stream)).isZero();
                String status = db.jdbc.sql("SELECT status FROM commands").query(String.class).single();
                assertThat(status).isNotEqualTo("ACK_TIMEOUT");
                db.jdbc.sql("UPDATE outbox SET next_publish_at = now() WHERE kind='command.delivery'").update();
                awaitUnpublished(db, successor, Duration.ofSeconds(15));
                Instant readAt = Instant.now();
                List<Map<String, String>> fields = redis.probe.fields(stream);
                assertThat(fields).hasSize(1);
                assertThat(fields.get(0).get("command_id")).isEqualTo(command.id());
                assertThat(fields.get(0).get("attempt")).isEqualTo("1");
                String deliveryId = fields.get(0).get("delivery_id");
                assertThat(deliveryId).isNotBlank();
                Instant published = db.jdbc.sql("SELECT published_at FROM outbox WHERE outbox_id=?::uuid")
                        .param(deliveryId).query(Instant.class).single();
                assertThat(readAt).isBefore(published.plusSeconds(3));
                assertThat(db.jdbc.sql("SELECT count(*) FROM command_attempts").query(Long.class).single())
                        .isEqualTo(1);
                assertThat(db.jdbc.sql("SELECT count(*) FROM outbox WHERE kind='command.delivery'")
                        .query(Long.class).single()).isEqualTo(1);
                assertThat(db.jdbc.sql("SELECT status FROM commands").query(String.class).single())
                        .isNotEqualTo("ACK_TIMEOUT");
                assertThat(db.jdbc.sql("SELECT expires_at > now() + interval '30 seconds' FROM commands")
                        .query(Boolean.class).single()).isTrue();
            } finally {
                if (successor.alive()) {
                    successor.stop(Duration.ofSeconds(5));
                }
                successor.close();
            }
        }
    }

    private static Map<String, String> env(String dsn, String redis, int port) {
        Map<String, String> env = new HashMap<>();
        env.put("DATABASE_URL", dsn);
        env.put("REDIS_ADDR", redis);
        env.put("METRICS_ADDR", "127.0.0.1:" + port);
        return env;
    }

    private static void insertDue(PrivateDb db, String key) {
        String id = UUID.randomUUID().toString();
        db.jdbc.sql("INSERT INTO outbox(outbox_id,aggregate_id,kind,payload,business_key) "
                + "VALUES(?::uuid,?, 'lease.changed','{}',?)").param(id).param(key).param(key).update();
    }

    private static int advisoryPid(PrivateDb db) {
        List<Integer> pids = db.jdbc.sql("""
                SELECT pid FROM pg_locks
                WHERE locktype='advisory' AND granted AND objsubid=1
                  AND classid = (hashtext('fleetrelay-dispatcher-v1')::bigint >> 32)::int
                  AND objid = hashtext('fleetrelay-dispatcher-v1')
                """).query(Integer.class).list();
        if (pids.isEmpty()) {
            List<String> rows = db.jdbc.sql("""
                    SELECT locktype||' classid='||classid||' objid='||objid||' sub='||objsubid
                    ||' pid='||pid||' granted='||granted FROM pg_locks WHERE locktype='advisory'
                    """).query(String.class).list();
            throw new AssertionError("dispatcher advisory lock not visible: " + rows);
        }
        return pids.get(0);
    }

    private static void awaitRecentEvent(Probe probe, Duration bound) {
        long end = System.nanoTime() + bound.toNanos();
        while (System.nanoTime() < end) {
            long now = probe.timeMillis();
            for (StreamMessage<String, String> message : probe.xrange(RedisKeys.FLEET_EVENTS)) {
                long ms = Probe.streamMillis(message.getId());
                if (ms >= now - 500 && ms <= now) {
                    return;
                }
            }
            Support.sleep(Duration.ofMillis(50));
        }
        throw new AssertionError("no fleet event in the last 500ms");
    }

    private static long newestEvent(Probe probe) {
        long newest = Long.MIN_VALUE;
        for (StreamMessage<String, String> message : probe.xrange(RedisKeys.FLEET_EVENTS)) {
            newest = Math.max(newest, Probe.streamMillis(message.getId()));
        }
        if (newest == Long.MIN_VALUE) {
            throw new AssertionError("fleet event stream is empty");
        }
        return newest;
    }

    private static boolean eventInWindow(Probe probe, long t) {
        for (StreamMessage<String, String> message : probe.xrange(RedisKeys.FLEET_EVENTS)) {
            long ms = Probe.streamMillis(message.getId());
            if (ms >= t - 1000 && ms <= t) {
                return true;
            }
        }
        return false;
    }

    private static void awaitUnpublished(PrivateDb db, ManagedProcess process, Duration bound) {
        long end = System.nanoTime() + bound.toNanos();
        while (System.nanoTime() < end) {
            if (!process.alive()) {
                throw new IllegalStateException("dispatcher exited early\n" + Support.tail(process));
            }
            if (db.unpublished() == 0) {
                return;
            }
            Support.sleep(Duration.ofMillis(50));
        }
        throw new IllegalStateException("unpublished " + db.unpublished() + "\n" + Support.tail(process));
    }

    private static void awaitFailures(PrivateDb db, ManagedProcess process, Duration bound) {
        long end = System.nanoTime() + bound.toNanos();
        while (System.nanoTime() < end) {
            if (!process.alive()) {
                throw new IllegalStateException("dispatcher exited early\n" + Support.tail(process));
            }
            Long failures = db.jdbc.sql("""
                    SELECT COALESCE(MAX(publication_failures),0) FROM outbox WHERE kind='command.delivery'
                    """).query(Long.class).single();
            if (failures >= 1) {
                return;
            }
            Support.sleep(Duration.ofMillis(50));
        }
        throw new IllegalStateException("delivery was not deferred\n" + Support.tail(process));
    }
}
