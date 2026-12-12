package dev.fleetrelay.controlapi;

import dev.fleetrelay.store.ThreadModel;
import org.junit.jupiter.api.BeforeAll;

class TerminalRowImmutabilityPlatformIT extends TerminalRowImmutabilityTest {
    @BeforeAll
    static void requirePlatform() {
        TestThreads.requirePlatform();
    }

    @Override
    ThreadModel expectedMode() {
        return ThreadModel.PLATFORM;
    }
}
