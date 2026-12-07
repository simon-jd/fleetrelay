package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link HungStoreReplyIT} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class HungStoreReplyPlatformIT extends HungStoreReplyIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
