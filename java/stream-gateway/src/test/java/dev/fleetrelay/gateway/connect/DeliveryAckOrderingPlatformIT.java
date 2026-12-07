package dev.fleetrelay.gateway.connect;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/** {@link DeliveryAckOrderingIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class DeliveryAckOrderingPlatformIT extends DeliveryAckOrderingIT {

    @BeforeAll
    static void requirePlatformThreadModelDeliveryAckOrdering() {
        PlatformThreadsGuard.require();
    }
}
