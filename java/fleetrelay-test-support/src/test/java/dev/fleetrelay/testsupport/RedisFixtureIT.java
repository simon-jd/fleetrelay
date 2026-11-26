package dev.fleetrelay.testsupport;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.Test;

/** Redis answers PING. Skips only when Docker is absent and FLEETRELAY_TEST_REDIS_ADDR is unset. */
class RedisFixtureIT {

    @Test
    void pingAndCloseIsIdempotent() throws Exception {
        RedisFixture fx = RedisFixture.open();
        try {
            assertThat(fx.address).contains(":");
            assertThat(RedisFixture.ping(fx.address)).isEqualTo("PONG");
            String url = System.getenv("FLEETRELAY_TEST_REDIS_ADDR");
            if (url == null || url.isBlank()) {
                assertThat(RedisFixture.imageTag()).isEqualTo("redis:8.2-alpine");
            }
        } finally {
            fx.close();
        }
        assertThat(fx.closed()).isTrue();
        fx.close();
        RedisFixture again = RedisFixture.open();
        try {
            assertThat(RedisFixture.ping(again.address)).isEqualTo("PONG");
        } finally {
            again.close();
        }
    }
}
