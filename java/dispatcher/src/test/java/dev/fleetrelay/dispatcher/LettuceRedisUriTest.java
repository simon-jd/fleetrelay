package dev.fleetrelay.dispatcher;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;

import io.lettuce.core.RedisURI;
import org.junit.jupiter.api.Test;

/** A leading {@code /} is a unix socket. A host:port keeps today's parsing and the same timeout. */
class LettuceRedisUriTest {

    @Test
    void slashAddressIsAUnixSocket() {
        RedisURI uri = LettuceRedisOps.uri("/x/r.sock");
        assertEquals("/x/r.sock", uri.getSocket());
        assertEquals(Outbox.PUBLICATION_TIMEOUT, uri.getTimeout());
    }

    @Test
    void hostPortIsTcpWithTheSameTimeout() {
        RedisURI uri = LettuceRedisOps.uri("127.0.0.1:6379");
        assertNull(uri.getSocket());
        assertEquals("127.0.0.1", uri.getHost());
        assertEquals(6379, uri.getPort());
        assertEquals(Outbox.PUBLICATION_TIMEOUT, uri.getTimeout());
        RedisURI v6 = LettuceRedisOps.uri("[::1]:6379");
        assertNull(v6.getSocket());
        assertEquals("::1", v6.getHost());
        assertEquals(6379, v6.getPort());
        assertEquals(Outbox.PUBLICATION_TIMEOUT, v6.getTimeout());
        assertThrows(IllegalArgumentException.class, () -> LettuceRedisOps.uri("r.sock"));
    }
}
