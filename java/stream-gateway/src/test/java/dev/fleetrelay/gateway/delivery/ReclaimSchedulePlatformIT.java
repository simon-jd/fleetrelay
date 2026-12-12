package dev.fleetrelay.gateway.delivery;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

class ReclaimSchedulePlatformIT extends ReclaimScheduleIT {
    @BeforeAll
    static void requirePlatform() {
        PlatformThreadsGuard.require();
    }
}
