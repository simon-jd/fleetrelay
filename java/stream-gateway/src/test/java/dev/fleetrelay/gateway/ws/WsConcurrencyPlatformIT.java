package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/** {@link WsConcurrencyIT} with {@code fleetrelay.threads=platform} (the {@code platform-threads} Failsafe execution). */
class WsConcurrencyPlatformIT extends WsConcurrencyIT {

    @BeforeAll
    static void requirePlatformThreadModelWsConcurrency() {
        PlatformThreadsGuard.require();
    }
}
