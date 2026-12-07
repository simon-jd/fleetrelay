package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link GatewayReadyzRedisCancelIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class GatewayReadyzRedisCancelPlatformIT extends GatewayReadyzRedisCancelIT {

    @BeforeAll
    static void requirePlatformThreadModelGatewayReadyzRedisCancel() {
        PlatformThreadsGuard.require();
    }
}
