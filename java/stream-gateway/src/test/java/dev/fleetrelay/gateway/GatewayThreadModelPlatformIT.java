package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link GatewayThreadModelIT} with {@code fleetrelay.threads=platform}: the child gateway runs in platform mode and the
 * inventory asserts the lab pool sizes and the task count (design §5.3).
 */
class GatewayThreadModelPlatformIT extends GatewayThreadModelIT {

    @BeforeAll
    static void requirePlatformThreadModelForInventory() {
        PlatformThreadsGuard.require();
    }
}
