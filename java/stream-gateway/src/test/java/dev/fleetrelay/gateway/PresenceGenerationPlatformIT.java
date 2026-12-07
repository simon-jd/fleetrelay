package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link PresenceGenerationIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class PresenceGenerationPlatformIT extends PresenceGenerationIT {

    @BeforeAll
    static void requirePlatformThreadModelPresenceGeneration() {
        PlatformThreadsGuard.require();
    }
}
