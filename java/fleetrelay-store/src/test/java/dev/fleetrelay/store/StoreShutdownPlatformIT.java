package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import org.junit.jupiter.api.BeforeAll;

/** {@link StoreShutdownTest} with {@code fleetrelay.threads=platform} (the module's {@code platform-threads} Failsafe execution). */
class StoreShutdownPlatformIT extends StoreShutdownTest {

    @BeforeAll
    static void requirePlatformThreadModel() {
        assertThat(StoreThreads.mode()).as("fleetrelay.threads").isEqualTo(ThreadModel.PLATFORM);
    }
}
