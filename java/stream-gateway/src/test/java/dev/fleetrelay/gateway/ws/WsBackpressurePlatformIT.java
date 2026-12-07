package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/** {@link WsBackpressureIT} with {@code fleetrelay.threads=platform} (the {@code platform-threads} Failsafe execution). */
class WsBackpressurePlatformIT extends WsBackpressureIT {

    @BeforeAll
    static void requirePlatformThreadModelWsBackpressure() {
        PlatformThreadsGuard.require();
    }
}
