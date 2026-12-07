package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link ConnectStateMachineIT} with {@code fleetrelay.threads=platform} (the platform-threads Failsafe execution). */
class ConnectStateMachinePlatformIT extends ConnectStateMachineIT {

    @BeforeAll
    static void requirePlatformThreadModelConnectStateMachine() {
        PlatformThreadsGuard.require();
    }
}
