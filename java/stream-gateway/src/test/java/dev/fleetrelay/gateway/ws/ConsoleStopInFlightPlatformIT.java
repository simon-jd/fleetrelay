package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.PlatformThreadsGuard;
import org.junit.jupiter.api.BeforeAll;

/** {@link ConsoleStopInFlightIT} with {@code fleetrelay.threads=platform} (the {@code platform-threads} Failsafe execution). */
class ConsoleStopInFlightPlatformIT extends ConsoleStopInFlightIT {

    @BeforeAll
    static void requirePlatformThreadModelConsoleStopInFlight() {
        PlatformThreadsGuard.require();
    }
}
