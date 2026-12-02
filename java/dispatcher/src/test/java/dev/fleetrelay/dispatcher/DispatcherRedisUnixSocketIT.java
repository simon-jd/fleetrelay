package dev.fleetrelay.dispatcher;

import static org.junit.jupiter.api.Assertions.assertEquals;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.testsupport.RedisUnixSocketFixture;
import io.lettuce.core.Range;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.StreamMessage;
import io.lettuce.core.api.StatefulRedisConnection;
import java.time.Duration;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** {@code REDIS_ADDR} starting with {@code /} is the dispatcher's unix socket. The row is an outbox XADD. */
@Timeout(180)
class DispatcherRedisUnixSocketIT {

    @Test
    void xaddWritesAnOutboxRow() {
        try (RedisUnixSocketFixture fixture = RedisUnixSocketFixture.open()) {
            String socket = fixture.socketPath.toString();
            String stream = RedisKeys.gatewayCommands("unix-gw");
            Map<String, String> row = new LinkedHashMap<>();
            row.put("delivery_id", "d-unix");
            row.put("attempt", "1");
            row.put("command_id", "c-unix");
            row.put("command", "{\"command_id\":\"c-unix\"}");
            row.put("generation", "7");
            String id;
            try (LettuceRedisOps ops = new LettuceRedisOps(socket)) {
                id = ops.xadd(stream, 0, row);
            }
            RedisClient probe = RedisClient.create(RedisURI.Builder.socket(socket).withTimeout(Duration.ofSeconds(2)).build());
            try (StatefulRedisConnection<String, String> connection = probe.connect()) {
                List<StreamMessage<String, String>> found = connection.sync().xrange(stream, Range.unbounded());
                assertEquals(1, found.size());
                assertEquals(id, found.get(0).getId());
                assertEquals(row, found.get(0).getBody());
            } finally {
                probe.shutdown();
            }
        }
    }
}
