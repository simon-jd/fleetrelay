package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link PgRestartUnderLoadIT} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class PgRestartUnderLoadPlatformIT extends PgRestartUnderLoadIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
