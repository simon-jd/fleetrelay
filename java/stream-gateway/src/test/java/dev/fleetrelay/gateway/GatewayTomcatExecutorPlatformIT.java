package dev.fleetrelay.gateway;

import org.junit.jupiter.api.BeforeAll;

/** {@link GatewayTomcatExecutorTest} with {@code fleetrelay.threads=platform}: the platform-mode context starts. */
class GatewayTomcatExecutorPlatformIT extends GatewayTomcatExecutorTest {

    @BeforeAll
    static void requirePlatformThreadModelTomcatExecutor() {
        PlatformThreadsGuard.require();
    }
}
