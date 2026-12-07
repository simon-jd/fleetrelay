package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/**
 * {@link WatchLoopTest} with {@code fleetrelay.threads=platform} (the {@code platform-threads} Failsafe execution): every
 * case drives {@link WatchTask} on the shared platform tick scheduler and GET pool instead of a {@link WatchLoop} thread.
 */
class WatchLoopPlatformIT extends WatchLoopTest {

    @BeforeAll
    static void requirePlatformThreadModelWatchLoop() {
        PlatformThreadsGuard.require();
    }
}
