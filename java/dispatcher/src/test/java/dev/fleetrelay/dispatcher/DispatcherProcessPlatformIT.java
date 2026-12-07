package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import org.junit.jupiter.api.BeforeAll;

/**
 * {@link DispatcherProcessIT} again with {@code -Dfleetrelay.threads=platform} (the failsafe execution {@code platform-threads}); Java
 * children get the property through {@link Support#threadOpts()}.
 */
class DispatcherProcessPlatformIT extends DispatcherProcessIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        assertThat(StoreThreads.mode()).isEqualTo(ThreadModel.PLATFORM);
    }
}
