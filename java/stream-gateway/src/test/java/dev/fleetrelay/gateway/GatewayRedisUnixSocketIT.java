package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.testsupport.RedisUnixSocketFixture;
import io.lettuce.core.Limit;
import io.lettuce.core.Range;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.StreamMessage;
import io.lettuce.core.api.StatefulRedisConnection;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** {@code REDIS_ADDR} starting with {@code /} is the consumer connection's unix socket. */
@Timeout(180)
class GatewayRedisUnixSocketIT {

    @Test
    void consumerGroupReadAndAck() {
        try (RedisUnixSocketFixture fixture = RedisUnixSocketFixture.open()) {
            String socket = fixture.socketPath.toString();
            String stream = RedisKeys.gatewayCommands("unix-gw");
            GatewayRedis redis = new GatewayRedis();
            redis.start(socket);
            try {
                redis.createGroup(stream);
                String written;
                RedisURI probeUri = RedisURI.Builder.socket(socket).withTimeout(Duration.ofSeconds(3)).build();
                RedisClient probe = RedisClient.create(probeUri);
                try (StatefulRedisConnection<String, String> connection = probe.connect()) {
                    written = connection.sync().xadd(stream, Map.of("command", "{\"command_id\":\"c\"}", "generation", "1"));
                    List<StreamMessage<String, String>> rows = redis.readGroup(stream, "unix-gw");
                    assertEquals(1, rows.size());
                    assertEquals(written, rows.get(0).getId());
                    assertEquals("{\"command_id\":\"c\"}", rows.get(0).getBody().get("command"));
                    redis.ackDelivery(stream, written);
                    assertTrue(connection.sync().xpending(stream, RedisKeys.DELIVERY_GROUP, Range.unbounded(), Limit.from(10)).isEmpty());
                    assertTrue(connection.sync().xrange(stream, Range.unbounded()).isEmpty());
                } finally {
                    probe.shutdown();
                }
            } finally {
                redis.close();
            }
        }
    }
}
