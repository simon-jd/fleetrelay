package dev.fleetrelay.controlapi;

import org.junit.jupiter.api.BeforeAll;

/**
 * {@link ReadyTimeoutTest} again with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution).
 */
class ReadyTimeoutPlatformIT extends ReadyTimeoutTest {

    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }
}
