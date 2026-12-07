package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.GatewayThreads;
import dev.fleetrelay.gateway.ThreadModel;

/**
 * The thread model console unit tests run in: the default (virtual) one unless the JVM runs with
 * {@code fleetrelay.threads=platform} (the {@code *PlatformIT} execution), where one shared platform
 * {@link GatewayThreads} at the lab's budget stands in for the gateway's bean.
 */
final class ConsoleThreads {

    private static GatewayThreads platform;

    private ConsoleThreads() {}

    static synchronized GatewayThreads forJvmMode() {
        if (GatewayThreads.mode().isVirtual()) {
            return new GatewayThreads(ThreadModel.VIRTUAL, null);
        }
        if (platform == null) {
            platform = new GatewayThreads(ThreadModel.PLATFORM, GatewayThreads.LAB_BUDGET);
        }
        return platform;
    }

    static ConsoleSession session(String id, SessionSink sink, ConsoleControl control, String operatorToken,
            String viewerToken) {
        return new ConsoleSession(id, sink, control, operatorToken, viewerToken, forJvmMode());
    }
}
