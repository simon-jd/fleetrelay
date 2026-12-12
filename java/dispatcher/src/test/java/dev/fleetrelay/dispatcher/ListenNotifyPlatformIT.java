package dev.fleetrelay.dispatcher;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import org.junit.jupiter.api.BeforeAll;

class ListenNotifyPlatformIT extends ListenNotifyIT {
    @BeforeAll
    static void requirePlatformThreadModel() {
        assertThat(StoreThreads.mode()).isEqualTo(ThreadModel.PLATFORM);
    }
}
