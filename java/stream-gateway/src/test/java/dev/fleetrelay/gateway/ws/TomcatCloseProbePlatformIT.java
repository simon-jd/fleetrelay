package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/** {@link TomcatCloseProbeIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class TomcatCloseProbePlatformIT extends TomcatCloseProbeIT {

    @BeforeAll
    static void requirePlatformThreadModelTomcatCloseProbe() {
        PlatformThreadsGuard.require();
    }
}
