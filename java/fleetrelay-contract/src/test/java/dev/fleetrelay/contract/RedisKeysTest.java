package dev.fleetrelay.contract;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.util.List;
import org.junit.jupiter.api.Test;

/** Inventory §5.1 key and stream names, and the §5.2 consumer group, as the Go services spell them. */
class RedisKeysTest {

    @Test
    void fixedStreamsAndGroupMatchTheGoLiterals() {
        assertThat(RedisKeys.FLEET_EVENTS).isEqualTo("relay:fleet:events");
        assertThat(RedisKeys.TELEMETRY).isEqualTo("relay:telemetry");
        assertThat(RedisKeys.DELIVERY_GROUP).isEqualTo("fleetrelay-delivery");
    }

    @Test
    void parameterizedKeysMatchTheGoConcatenation() {
        assertThat(RedisKeys.presence("vacuum-floor-2")).isEqualTo("relay:presence:vacuum-floor-2");
        assertThat(RedisKeys.gatewayAlive("gateway-a")).isEqualTo("relay:gateway:gateway-a:alive");
        assertThat(RedisKeys.gatewayCommands("gateway-a")).isEqualTo("relay:gateway:gateway-a:commands");
        assertThat(RedisKeys.presence("")).isEqualTo("relay:presence:");
        assertThat(RedisKeys.gatewayAlive("")).isEqualTo("relay:gateway::alive");
        assertThat(RedisKeys.gatewayCommands("")).isEqualTo("relay:gateway::commands");
    }

    @Test
    void prefixesAreTheLiteralsTheGoCodeConcatenates() {
        assertThat(RedisKeys.PRESENCE_PREFIX).isEqualTo("relay:presence:");
        assertThat(RedisKeys.GATEWAY_PREFIX).isEqualTo("relay:gateway:");
        assertThat(RedisKeys.ALIVE_SUFFIX).isEqualTo(":alive");
        assertThat(RedisKeys.COMMANDS_SUFFIX).isEqualTo(":commands");
        assertThat(List.of(
                        RedisKeys.presence("d"),
                        RedisKeys.gatewayAlive("g"),
                        RedisKeys.gatewayCommands("g"),
                        RedisKeys.FLEET_EVENTS,
                        RedisKeys.TELEMETRY))
                .doesNotHaveDuplicates();
    }

    @Test
    void nullIdsAreRejected() {
        assertThatThrownBy(() -> RedisKeys.presence(null)).isInstanceOf(NullPointerException.class);
        assertThatThrownBy(() -> RedisKeys.gatewayAlive(null)).isInstanceOf(NullPointerException.class);
        assertThatThrownBy(() -> RedisKeys.gatewayCommands(null)).isInstanceOf(NullPointerException.class);
    }
}
