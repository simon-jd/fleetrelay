package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link LargeStatusReplyRetireIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class LargeStatusReplyRetirePlatformIT extends LargeStatusReplyRetireIT {

    @BeforeAll
    static void requirePlatformThreadModelLargeStatusReplyRetire() {
        PlatformThreadsGuard.require();
    }
}
