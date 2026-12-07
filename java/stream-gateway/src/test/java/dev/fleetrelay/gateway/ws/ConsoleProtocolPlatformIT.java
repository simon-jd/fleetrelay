package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/** {@link ConsoleProtocolIT} with {@code fleetrelay.threads=platform} (the {@code platform-threads} Failsafe execution). */
class ConsoleProtocolPlatformIT extends ConsoleProtocolIT {

    @BeforeAll
    static void requirePlatformThreadModelConsoleProtocol() {
        PlatformThreadsGuard.require();
    }
}
