package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link ClearedRouteStoreBoundIT} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class ClearedRouteStoreBoundPlatformIT extends ClearedRouteStoreBoundIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
