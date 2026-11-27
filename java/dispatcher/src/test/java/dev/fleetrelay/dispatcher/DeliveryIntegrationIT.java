package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.store.PostgresStore;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** {@code TestRedisPublicationFailureReusesDurableDelivery} and {@code TestConfirmationFailureDefersSameDelivery}. */
@Timeout(120)
class DeliveryIntegrationIT {

    @Test
    void publicationFailureReusesDurableDelivery() {
        for (boolean after : new boolean[] {false, true}) {
            failure(after);
        }
    }

    private static void failure(boolean after) {
        try (Lab lab = Lab.open()) {
            Instant now = Instant.now();
            Command command = lab.command(now);
            String gateway = "gw-" + UUID.randomUUID();
            DeviceSession session = Support.registerGateway(lab.store, command, gateway, now);
            String stream = RedisKeys.gatewayCommands(gateway);
            try {
                lab.presence(command.deviceId(), gateway, session.generation());
                OutboxItem created = lab.pending(command.id(), "command.created");
                Outbox.publish(DispatchStore.of(lab.store), lab.ops, created);
                OutboxItem intent = lab.pending(command.id(), "command.delivery");
                FaultRedis broken = new FaultRedis(lab.ops);
                broken.after = after;
                assertThatThrownBy(() -> Outbox.publish(DispatchStore.of(lab.store), broken, intent))
                        .hasMessageContaining("injected XADD response failure");
                if (!after) {
                    for (int i = 0; i < 4; i++) {
                        FaultRedis again = new FaultRedis(lab.ops);
                        assertThatThrownBy(() -> Outbox.publish(DispatchStore.of(lab.store), again, intent))
                                .hasMessageContaining("injected XADD response failure");
                    }
                }
                long wantBefore = after ? 1 : 0;
                assertThat(lab.probe.xlen(stream)).isEqualTo(wantBefore);
                lab.exec("UPDATE command_attempts SET attempt_deadline=? WHERE command_id=?::uuid",
                        java.sql.Timestamp.from(now.minusSeconds(1)), command.id());
                Ctx ctx = Ctx.background().withTimeout(Duration.ofSeconds(8));
                try {
                    RetryScan.scan(ctx, DispatchStore.of(lab.store), lab.ops, 3);
                } finally {
                    ctx.cancel();
                }
                String dsn = lab.fixture.dsn;
                lab.store.close();
                try (PostgresStore recovered = PostgresStore.open(dsn)) {
                    DispatchStore store = DispatchStore.of(recovered);
                    OutboxItem replay = pending(recovered, command.id(), "command.delivery");
                    assertThat(replay.id()).isEqualTo(intent.id());
                    assertThat(replay.payload()).isEqualTo(intent.payload());
                    Outbox.publish(store, lab.ops, created);
                    Outbox.publish(store, lab.ops, replay);
                    recovered.markOutboxPublished(replay.id(), Instant.now());
                    List<Map<String, String>> messages = lab.probe.fields(stream);
                    assertThat(messages).hasSize((int) wantBefore + 1);
                    for (Map<String, String> message : messages) {
                        assertThat(message).containsEntry("delivery_id", intent.id())
                                .containsEntry("command_id", command.id())
                                .containsEntry("attempt", "1");
                    }
                    var jdbc = org.springframework.jdbc.core.simple.JdbcClient.create(recovered.dataSource());
                    long attempts = jdbc.sql("SELECT count(*) FROM command_attempts WHERE command_id=?::uuid")
                            .param(command.id()).query(Long.class).single();
                    long intents = jdbc.sql(
                            "SELECT count(*) FROM outbox WHERE aggregate_id=? AND kind='command.delivery'")
                            .param(command.id()).query(Long.class).single();
                    assertThat(attempts).isEqualTo(1);
                    assertThat(intents).isEqualTo(1);
                }
            } finally {
                lab.cleanupKeys(stream, RedisKeys.presence(command.deviceId()), RedisKeys.gatewayAlive(gateway));
            }
        }
    }

    @Test
    void confirmationFailureDefersSameDelivery() {
        try (Lab lab = Lab.open()) {
            Instant now = Instant.now();
            Command command = lab.command(now);
            String gateway = "confirm-" + UUID.randomUUID();
            DeviceSession session = Support.registerGateway(lab.store, command, gateway, now);
            lab.store.createAttempt(command.id(), gateway, session.generation(), now, now.plusSeconds(3));
            OutboxItem intent = lab.pending(command.id(), "command.delivery");
            String stream = RedisKeys.gatewayCommands(gateway);
            try {
                lab.exec("""
                        CREATE FUNCTION reject_confirmation() RETURNS trigger LANGUAGE plpgsql AS $$
                        BEGIN
                          IF NEW.kind='command.delivery' AND NEW.published_at IS NOT NULL THEN
                            RAISE EXCEPTION 'injected confirmation failure';
                          END IF;
                          RETURN NEW;
                        END $$
                        """);
                lab.exec("CREATE TRIGGER reject_confirmation BEFORE UPDATE ON outbox "
                        + "FOR EACH ROW EXECUTE FUNCTION reject_confirmation()");
                lab.batch();
                Boolean deferred = lab.jdbc.sql("""
                        SELECT publication_failures=1 AND published_at IS NULL AND next_publish_at>now()
                        FROM outbox WHERE outbox_id=?::uuid
                        """).param(intent.id()).query(Boolean.class).single();
                assertThat(deferred).isTrue();
                assertThat(lab.probe.xlen(stream)).isEqualTo(1);
                lab.exec("DROP TRIGGER reject_confirmation ON outbox");
                lab.exec("UPDATE outbox SET next_publish_at=now() WHERE outbox_id=?::uuid", intent.id());
                lab.batch();
                List<Map<String, String>> messages = lab.probe.fields(stream);
                assertThat(messages).hasSize(2);
                for (Map<String, String> message : messages) {
                    assertThat(message).containsEntry("delivery_id", intent.id()).containsEntry("attempt", "1");
                }
                long attempts = lab.count("SELECT count(*) FROM command_attempts");
                Boolean handled = lab.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                        .param(intent.id()).query(Boolean.class).single();
                assertThat(attempts).isEqualTo(1);
                assertThat(handled).isTrue();
            } finally {
                lab.cleanupKeys(stream);
            }
        }
    }

    private static OutboxItem pending(PostgresStore store, String aggregateId, String kind) {
        for (OutboxItem item : store.claimOutbox(100)) {
            if (item.aggregateId().equals(aggregateId) && item.kind().equals(kind)) {
                return item;
            }
        }
        throw new AssertionError("missing " + kind + " for " + aggregateId);
    }
}
