package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.DeviceSession;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** {@code TestOutboxBatchPublishesNewCommittedIntentWithoutAnotherTick} and {@code TestOutboxBatchMakesProgressPastPoisonRows}. */
@Timeout(60)
class OutboxProgressIntegrationIT {

    @Test
    void oneBatchPublishesTheNewDelivery() {
        try (Lab lab = Lab.open()) {
            Instant now = Instant.now();
            Command command = lab.command(now);
            String gateway = "followup-" + UUID.randomUUID();
            DeviceSession session = Support.registerGateway(lab.store, command, gateway, now);
            String stream = RedisKeys.gatewayCommands(gateway);
            try {
                lab.presence(command.deviceId(), gateway, session.generation());
                lab.batch();
                List<Map<String, String>> messages = lab.probe.fields(stream);
                assertThat(messages).hasSize(1);
                String intentId = lab.queryString(
                        "SELECT outbox_id::text FROM outbox WHERE aggregate_id=? AND kind='command.delivery'",
                        command.id());
                Boolean handled = lab.jdbc.sql(
                        "SELECT published_at IS NOT NULL FROM outbox WHERE aggregate_id=? AND kind='command.delivery'")
                        .param(command.id()).query(Boolean.class).single();
                assertThat(handled).isTrue();
                assertThat(messages.get(0)).containsEntry("delivery_id", intentId)
                        .containsEntry("command_id", command.id())
                        .containsEntry("attempt", "1");
            } finally {
                lab.cleanupKeys(stream, RedisKeys.presence(command.deviceId()), RedisKeys.gatewayAlive(gateway));
            }
        }
    }

    @Test
    void progressPastPoisonRows() {
        try (Lab lab = Lab.open()) {
            lab.exec("""
                    INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at)
                    SELECT 'poison-'||n,'command.delivery','"invalid-delivery"'::jsonb,'poison-'||n,
                           now()-interval '1 minute'
                    FROM generate_series(1,64) n
                    """);
            String healthyId = UUID.randomUUID().toString();
            lab.exec("INSERT INTO outbox(outbox_id,aggregate_id,kind,payload,business_key) "
                    + "VALUES(?::uuid,'healthy','lease.changed','{}',?)", healthyId, healthyId);
            for (int i = 0; i < 3; i++) {
                lab.batch();
            }
            Boolean handled = lab.jdbc.sql("SELECT published_at IS NOT NULL FROM outbox WHERE outbox_id=?::uuid")
                    .param(healthyId).query(Boolean.class).single();
            assertThat(handled).isTrue();
            boolean found = false;
            String streamId = null;
            for (var message : lab.probe.xrange(RedisKeys.FLEET_EVENTS)) {
                if (healthyId.equals(message.getBody().get("event_id"))) {
                    found = true;
                    streamId = message.getId();
                }
            }
            assertThat(found).isTrue();
            lab.probe.xdel(RedisKeys.FLEET_EVENTS, streamId);
            assertThat(lab.count("SELECT count(*) FROM outbox WHERE published_at IS NULL")).isEqualTo(64);
        }
    }
}
