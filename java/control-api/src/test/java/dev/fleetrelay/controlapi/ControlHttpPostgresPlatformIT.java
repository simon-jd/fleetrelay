package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link ControlHttpPostgresIT} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class ControlHttpPostgresPlatformIT extends ControlHttpPostgresIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
