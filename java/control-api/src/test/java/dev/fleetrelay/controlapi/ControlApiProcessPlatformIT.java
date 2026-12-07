package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link ControlApiProcessIT} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class ControlApiProcessPlatformIT extends ControlApiProcessIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
