package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link GatewayHttpDefaultsDiffIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class GatewayHttpDefaultsDiffPlatformIT extends GatewayHttpDefaultsDiffIT {

    @BeforeAll
    static void requirePlatformThreadModelGatewayHttpDefaultsDiff() {
        PlatformThreadsGuard.require();
    }
}
