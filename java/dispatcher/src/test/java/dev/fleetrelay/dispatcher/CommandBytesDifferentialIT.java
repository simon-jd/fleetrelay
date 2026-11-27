package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.GoBinaries;
import dev.fleetrelay.testsupport.ManagedProcess;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * Go and Java publish the same stream fields and the same non-timestamp rows. The current delivery keeps the payload
 * number spelling and the {@code +02:00} offset. A second delivery whose attempt JSON is null is retired by both
 * runs: {@code published_at} is set and no stream entry carries that outbox id.
 */
@Timeout(600)
class CommandBytesDifferentialIT {

    private static final String NUMBERS =
            "{\"n0\":0.12345678901234567890,\"n1\":1.50,\"n2\":100.00,\"n3\":0.0001}";

    @Test
    void goAndJavaPublishTheSameBytes() throws Exception {
        try (PrivateDb origin = PrivateDb.open(); PrivateDb goDb = PrivateDb.open(); PrivateDb javaDb = PrivateDb.open();
                PrivateRedis redis = PrivateRedis.start()) {
            Instant now = Instant.now();
            Command command = Support.seedCommand(origin.store, now, Duration.ofMinutes(30));
            String gateway = "gw-" + UUID.randomUUID();
            DeviceSession session = Support.registerGateway(origin.store, command, gateway, now);
            origin.store.createAttempt(command.id(), gateway, session.generation(), now, now.plusSeconds(3));
            String raw = origin.jdbc.sql("""
                    SELECT payload::text FROM outbox WHERE kind='command.delivery' AND published_at IS NULL
                    """).query(String.class).single();
            Delivery delivery = GoJson.read(raw, Delivery.class);
            Instant expires = Instant.parse("2026-11-27T10:00:00Z");
            Command rewritten = new Command(delivery.command().id(), delivery.command().idempotencyKey(),
                    delivery.command().operatorId(), delivery.command().deviceId(), delivery.command().deviceSequence(),
                    delivery.command().leaseId(), delivery.command().leaseEpoch(), delivery.command().type(), NUMBERS,
                    delivery.command().deliveryPolicy(), new GoTime.Value(expires, 7200), delivery.command().status(),
                    delivery.command().resultDetail(), delivery.command().createdAt(), delivery.command().updatedAt());
            origin.jdbc.sql("UPDATE outbox SET payload=?::jsonb WHERE kind='command.delivery' AND published_at IS NULL")
                    .param(GoJson.write(new Delivery(rewritten, delivery.attempt()))).update();
            origin.jdbc.sql("UPDATE command_attempts SET attempt_deadline = now() + interval '2 hours'").update();
            String stored = origin.jdbc.sql("""
                    SELECT payload::text FROM outbox WHERE kind='command.delivery' AND published_at IS NULL
                    """).query(String.class).single();
            assertThat(stored).contains("0.12345678901234567890", "1.50", "100.00", "0.0001", "+02:00");
            String spliced = nullAttempt(stored);
            assertThat(spliced.replace(" ", "")).contains("\"attempt\":null");
            assertThat(spliced).contains(command.id());
            String nullOutboxId = UUID.randomUUID().toString();
            origin.jdbc.sql("""
                    INSERT INTO outbox(outbox_id, aggregate_id, kind, payload, business_key, created_at,
                        next_publish_at, publication_failures)
                    SELECT ?::uuid, aggregate_id, kind, ?::jsonb, ?, created_at, next_publish_at, publication_failures
                    FROM outbox WHERE kind='command.delivery' AND published_at IS NULL
                    """).param(nullOutboxId).param(spliced).param("null-attempt-" + nullOutboxId).update();
            String storedNull = origin.jdbc.sql("SELECT payload::text FROM outbox WHERE outbox_id=?::uuid")
                    .param(nullOutboxId).query(String.class).single();
            assertThat(storedNull.replace(" ", "")).contains("\"attempt\":null").contains(command.id());
            goDb.copyFrom(origin);
            javaDb.copyFrom(origin);
            String stream = RedisKeys.gatewayCommands(gateway);
            redis.probe.flushdb();
            Capture go = run(GoBinaries.resolve().resolve("dispatcher"), goDb, redis);
            redis.probe.flushdb();
            Capture java = run(Support.launcher(), javaDb, redis);
            assertThat(go.lengths.get(stream)).isEqualTo(1L);
            assertThat(go.lengths.get(RedisKeys.FLEET_EVENTS)).isGreaterThanOrEqualTo(1L);
            String commandField = go.fields.get(stream).get(0).get("command");
            assertThat(commandField).contains("0.12345678901234567890", "1.50", "100.00", "0.0001", "+02:00");
            assertThat(java.lengths).isEqualTo(go.lengths);
            assertThat(java.fields).isEqualTo(go.fields);
            assertThat(published(goDb, nullOutboxId)).isTrue();
            assertThat(published(javaDb, nullOutboxId)).isTrue();
            assertNoStreamEntry(go, nullOutboxId);
            assertNoStreamEntry(java, nullOutboxId);
            assertThat(javaDb.snapshot()).isEqualTo(goDb.snapshot());
        }
    }

    /** Replaces the attempt object with JSON null. The command object, including its id, stays. */
    private static String nullAttempt(String payload) {
        int brace = -1;
        for (int from = 0; from < payload.length(); ) {
            int i = payload.indexOf("\"attempt\":", from);
            if (i < 0) {
                break;
            }
            int j = i + "\"attempt\":".length();
            while (j < payload.length() && payload.charAt(j) == ' ') {
                j++;
            }
            if (j < payload.length() && payload.charAt(j) == '{') {
                brace = j;
                break;
            }
            from = i + 1;
        }
        assertThat(brace).isPositive();
        return payload.substring(0, brace) + "null" + payload.substring(endOfObject(payload, brace));
    }

    /** Index just after the object that opens at {@code openBrace}. Strings and escapes are skipped. */
    private static int endOfObject(String json, int openBrace) {
        int depth = 0;
        boolean inString = false;
        boolean escape = false;
        for (int i = openBrace; i < json.length(); i++) {
            char c = json.charAt(i);
            if (inString) {
                if (escape) {
                    escape = false;
                } else if (c == '\\') {
                    escape = true;
                } else if (c == '"') {
                    inString = false;
                }
                continue;
            }
            if (c == '"') {
                inString = true;
            } else if (c == '{') {
                depth++;
            } else if (c == '}') {
                depth--;
                if (depth == 0) {
                    return i + 1;
                }
            }
        }
        throw new AssertionError("unclosed attempt object");
    }

    private static boolean published(PrivateDb db, String outboxId) {
        return Boolean.TRUE.equals(db.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                .param(outboxId).query(Boolean.class).single());
    }

    private static void assertNoStreamEntry(Capture capture, String outboxId) {
        for (List<Map<String, String>> messages : capture.fields.values()) {
            for (Map<String, String> message : messages) {
                assertThat(message.get("delivery_id")).isNotEqualTo(outboxId);
                assertThat(message.get("event_id")).isNotEqualTo(outboxId);
            }
        }
    }

    private static Capture run(java.nio.file.Path binary, PrivateDb db, PrivateRedis redis) throws Exception {
        int port = FreePort.ephemeral();
        Map<String, String> env = new java.util.HashMap<>();
        env.put("DATABASE_URL", db.dsn);
        env.put("REDIS_ADDR", redis.address);
        env.put("METRICS_ADDR", "127.0.0.1:" + port);
        ManagedProcess process = ManagedProcess.start(binary, env);
        try {
            long end = System.nanoTime() + Duration.ofSeconds(30).toNanos();
            while (System.nanoTime() < end) {
                if (!process.alive()) {
                    throw new IllegalStateException("dispatcher exited\n" + Support.tail(process));
                }
                if (db.unpublished() == 0) {
                    break;
                }
                Support.sleep(Duration.ofMillis(100));
            }
            if (db.unpublished() != 0) {
                throw new IllegalStateException("unpublished " + db.unpublished() + "\n" + Support.tail(process));
            }
            Capture capture = capture(redis.probe);
            int code = process.stop(Duration.ofSeconds(8));
            assertThat(code).isZero();
            return capture;
        } finally {
            if (process.alive()) {
                process.stop(Duration.ofSeconds(3));
            }
            process.close();
        }
    }

    private static Capture capture(Probe probe) {
        List<String> keys = new ArrayList<>(probe.keys("relay:*"));
        Collections.sort(keys);
        Map<String, Long> lengths = new LinkedHashMap<>();
        Map<String, List<Map<String, String>>> fields = new LinkedHashMap<>();
        for (String key : keys) {
            lengths.put(key, probe.xlen(key));
            fields.put(key, probe.fields(key));
        }
        return new Capture(lengths, fields);
    }

    private record Capture(Map<String, Long> lengths, Map<String, List<Map<String, String>>> fields) {}
}
