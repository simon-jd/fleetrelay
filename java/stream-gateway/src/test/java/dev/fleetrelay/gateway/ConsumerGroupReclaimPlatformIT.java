package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link ConsumerGroupReclaimIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class ConsumerGroupReclaimPlatformIT extends ConsumerGroupReclaimIT {

    @BeforeAll
    static void requirePlatformThreadModelConsumerGroupReclaim() {
        PlatformThreadsGuard.require();
    }
}
