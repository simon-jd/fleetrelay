package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.memory.MemoryStore;
import java.time.Clock;
import java.time.Duration;
import org.junit.jupiter.api.Test;

/**
 * Port of {@code internal/controlhttp/server_test.go}. Same setup: memory store, nil presence, 1 s lease TTL,
 * internal token {@code secret}, no dev tokens. Status only, as the Go tests assert.
 */
class ServerTest {

    private static ControlApiApplication.Running server(Wiring.ReadyCheck ready) {
        return ControlApiApplication.start(new Wiring(new MemoryStore(), null, ready,
                new Wiring.Tokens("secret", "", ""), dev.fleetrelay.config.ListenAddress.parse("127.0.0.1:0"),
                Duration.ofSeconds(1), Clock.systemUTC()));
    }

    /** {@code TestInternalEndpointRequiresSharedToken}: POST /v1/sessions with no body and no headers is 403. */
    @Test
    void testInternalEndpointRequiresSharedToken() throws Exception {
        try (ControlApiApplication.Running app = server(() -> {})) {
            RawHttp.Response r = RawHttp.exchange(app.port(), RawHttp.request("POST", "/v1/sessions", (byte[]) null));
            assertThat(r.status()).isEqualTo(403);
        }
    }

    /** {@code TestReadinessFailsClosed}: a ready func returning ErrUnavailable makes GET /readyz 503. */
    @Test
    void testReadinessFailsClosed() throws Exception {
        try (ControlApiApplication.Running app = server(() -> {
            throw ControlException.of(ErrorKind.UNAVAILABLE);
        })) {
            assertThat(RawHttp.get(app.port(), "/readyz").status()).isEqualTo(503);
        }
    }
}
