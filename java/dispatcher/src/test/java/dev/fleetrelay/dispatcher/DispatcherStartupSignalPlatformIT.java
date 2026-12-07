package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import org.junit.jupiter.api.BeforeAll;

/**
 * {@link DispatcherStartupSignalIT} again with {@code -Dfleetrelay.threads=platform} (the failsafe execution {@code platform-threads}); Java
 * children get the property through {@link Support#threadOpts()}.
 */
class DispatcherStartupSignalPlatformIT extends DispatcherStartupSignalIT {

    @BeforeAll
    static void requirePlatformThreadModel() {
        assertThat(StoreThreads.mode()).isEqualTo(ThreadModel.PLATFORM);
    }
}
