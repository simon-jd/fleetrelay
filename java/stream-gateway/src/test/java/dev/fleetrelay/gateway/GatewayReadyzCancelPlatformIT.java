package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link GatewayReadyzCancelIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class GatewayReadyzCancelPlatformIT extends GatewayReadyzCancelIT {

    @BeforeAll
    static void requirePlatformThreadModelGatewayReadyzCancel() {
        PlatformThreadsGuard.require();
    }
}
