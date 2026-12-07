package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/** {@link WsLifecycleIT} with {@code fleetrelay.threads=platform} (the {@code platform-threads} Failsafe execution). */
class WsLifecyclePlatformIT extends WsLifecycleIT {

    @BeforeAll
    static void requirePlatformThreadModelWsLifecycle() {
        PlatformThreadsGuard.require();
    }
}
