package dev.fleetrelay.gateway;

import org.springframework.core.Ordered;
import org.springframework.context.SmartLifecycle;
import org.springframework.stereotype.Component;

/**
 * Becomes ready after the gRPC lifecycle bean (same phase, later order) so {@code /readyz} stays 503 until the
 * server is accepting streams.
 */
@Component
public class GatewayServing implements SmartLifecycle, Ordered {

    private volatile boolean running;

    public boolean ready() {
        return running;
    }

    @Override
    public void start() {
        running = true;
    }

    @Override
    public void stop() {
        running = false;
    }

    @Override
    public boolean isRunning() {
        return running;
    }

    @Override
    public int getPhase() {
        return Integer.MAX_VALUE;
    }

    @Override
    public int getOrder() {
        return Ordered.LOWEST_PRECEDENCE;
    }
}
