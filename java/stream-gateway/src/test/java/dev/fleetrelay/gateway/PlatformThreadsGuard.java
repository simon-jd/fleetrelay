package dev.fleetrelay.gateway;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Path;

/**
 * Guard for every {@code *PlatformIT} of stream-gateway: the run must be in platform mode (a run that lost the
 * property fails), and the budget the reader computes in this JVM must be the lab's (C = 16, A = 30), so a host or
 * runner where the limit rule would give other sizes fails instead of counting as platform-mode evidence.
 */
public final class PlatformThreadsGuard {

    private PlatformThreadsGuard() {
    }

    public static void require() {
        assertThat(GatewayThreads.mode()).as("fleetrelay.threads").isEqualTo(ThreadModel.PLATFORM);
        GatewayThreads.Budget budget =
                GatewayThreads.budgetFrom(Path.of("/proc/self/cgroup"), Path.of("/sys/fs/cgroup"));
        assertThat(budget).as("platform budget in this JVM").isEqualTo(GatewayThreads.LAB_BUDGET);
        assertThat(budget.callbackThreads()).isEqualTo(16);
        assertThat(budget.sessionPermits()).isEqualTo(30);
    }
}
