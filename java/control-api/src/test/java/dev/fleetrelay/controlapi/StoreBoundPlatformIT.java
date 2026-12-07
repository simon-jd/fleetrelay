package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link StoreBoundTest} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class StoreBoundPlatformIT extends StoreBoundTest {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
