package dev.fleetrelay.gateway;

import dev.fleetrelay.runtime.Ctx;

/** The process root context. {@code main} publishes the {@code GoSignal} context. Tests publish a cancelable child. */
public final class GatewaySignals {

    private static volatile Ctx root;

    private GatewaySignals() {}

    public static void publish(Ctx ctx) {
        if (ctx == null) {
            throw new NullPointerException("ctx");
        }
        root = ctx;
    }

    public static Ctx ctx() {
        Ctx current = root;
        if (current == null) {
            throw new IllegalStateException("gateway root context is not published");
        }
        return current;
    }

    public static void clear() {
        root = null;
    }
}
