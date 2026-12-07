package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertFalse;

import org.junit.jupiter.api.BeforeAll;

/** {@link GatewayProcessExitIT} with {@code fleetrelay.threads=platform}, forwarded to every child gateway. */
class GatewayProcessExitPlatformIT extends GatewayProcessExitIT {

    @BeforeAll
    static void requirePlatformThreadModelProcessExit() {
        PlatformThreadsGuard.require();
    }

    @Override
    void afterSigterm(String output) {
        assertFalse(output.contains("Exception in thread"), output);
        assertFalse(output.contains("RejectedExecutionException"), output);
    }
}
