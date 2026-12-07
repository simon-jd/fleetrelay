package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link ControlApiStopInFlightIT} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class ControlApiStopInFlightPlatformIT extends ControlApiStopInFlightIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
