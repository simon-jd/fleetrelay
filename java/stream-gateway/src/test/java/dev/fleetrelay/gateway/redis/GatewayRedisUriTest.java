package dev.fleetrelay.gateway.redis;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import io.lettuce.core.RedisURI;
import java.time.Duration;
import org.junit.jupiter.api.Test;

/** A leading {@code /} is a unix socket. The timeout is the one {@code start} already passes for TCP. */
class GatewayRedisUriTest {

    @Test
    void slashAddressIsAUnixSocket() {
        RedisURI three = GatewayRedis.uri("/x/r.sock", Duration.ofSeconds(3));
        assertEquals("/x/r.sock", three.getSocket());
        assertEquals(Duration.ofSeconds(3), three.getTimeout());
        RedisURI five = GatewayRedis.uri("/x/r.sock", Duration.ofSeconds(5));
        assertEquals("/x/r.sock", five.getSocket());
        assertEquals(Duration.ofSeconds(5), five.getTimeout());
    }

    @Test
    void hostPortKeepsTheSameTimeout() {
        RedisURI uri = GatewayRedis.uri("127.0.0.1:6379", Duration.ofSeconds(5));
        assertNull(uri.getSocket());
        assertEquals("127.0.0.1", uri.getHost());
        assertEquals(6379, uri.getPort());
        assertEquals(Duration.ofSeconds(5), uri.getTimeout());
        assertThrows(IllegalArgumentException.class, () -> GatewayRedis.uri("r.sock", Duration.ofSeconds(3)));
    }
}
