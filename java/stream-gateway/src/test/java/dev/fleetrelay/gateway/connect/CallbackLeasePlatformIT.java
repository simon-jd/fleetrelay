package dev.fleetrelay.gateway.connect;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

class CallbackLeasePlatformIT extends CallbackLeaseTest {
    @BeforeAll
    static void requirePlatform() {
        PlatformThreadsGuard.require();
    }
}
