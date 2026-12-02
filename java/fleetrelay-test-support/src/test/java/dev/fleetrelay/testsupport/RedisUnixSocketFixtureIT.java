package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Test;

/** PING through the unix socket of a private Redis; close stops it and removes the socket directory. */
class RedisUnixSocketFixtureIT {

    @Test
    void pingThroughTheSocketThenCloseRemovesTheDirectory() throws Exception {
        RedisUnixSocketFixture fx = RedisUnixSocketFixture.open();
        Path directory = fx.directory();
        try {
            assertThat(fx.socketPath).isEqualTo(directory.resolve("redis.sock"));
            assertThat(fx.socketPath.toString()).contains("/");
            assertThat(Files.exists(fx.socketPath)).isTrue();
            assertThat(RedisUnixSocketFixture.ping(fx.socketPath)).isEqualTo("PONG");
        } finally {
            fx.close();
        }
        assertThat(fx.closed()).isTrue();
        assertThat(Files.exists(directory)).isFalse();
        fx.close();
        assertThatThrownBy(() -> RedisUnixSocketFixture.ping(fx.socketPath)).isInstanceOf(IOException.class);
    }

    @Test
    void eachOpenIsItsOwnServerWithoutTcp() throws Exception {
        assertThat(List.of(RedisUnixSocketFixture.command())).containsSequence("--port", "0")
                .containsSequence("--unixsocket", "/frj-redis-socket/redis.sock");
        try (RedisUnixSocketFixture a = RedisUnixSocketFixture.open();
                RedisUnixSocketFixture b = RedisUnixSocketFixture.open()) {
            assertThat(a.socketPath).isNotEqualTo(b.socketPath);
            assertThat(RedisUnixSocketFixture.ping(a.socketPath)).isEqualTo("PONG");
            assertThat(RedisUnixSocketFixture.ping(b.socketPath)).isEqualTo("PONG");
        }
    }
}
