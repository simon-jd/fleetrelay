package dev.fleetrelay.controlapi;

import dev.fleetrelay.store.ThreadModel;
import org.junit.jupiter.api.BeforeAll;

class TerminalCachePlatformIT extends TerminalCacheIT {
    @BeforeAll
    static void requirePlatformThreadModel() {
        TestThreads.requirePlatform();
    }

    @Override
    ThreadModel expectedMode() {
        return ThreadModel.PLATFORM;
    }
}
