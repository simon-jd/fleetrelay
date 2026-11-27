package dev.fleetrelay.gateway;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import java.util.concurrent.atomic.AtomicBoolean;
import org.springframework.boot.web.server.servlet.context.ServletWebServerApplicationContext;
import org.springframework.boot.web.server.WebServer;
import org.springframework.context.ApplicationContext;
import org.springframework.context.event.ContextClosedEvent;
import org.springframework.context.event.EventListener;
import org.springframework.stereotype.Component;

/**
 * Deletes the alive key with the compare-and-delete script, then stops Tomcat with a 5 second bound. Does not cancel
 * the root context and does not exit the process.
 */
@Component
public class GatewayShutdown {

    private final GatewayEnvironment environment;
    private final GatewayRedis redis;
    private final AtomicBoolean done = new AtomicBoolean();

    public GatewayShutdown(GatewayEnvironment environment, GatewayRedis redis) {
        this.environment = environment;
        this.redis = redis;
    }

    @EventListener
    public void onClose(ContextClosedEvent event) {
        if (!done.compareAndSet(false, true)) {
            return;
        }
        try {
            redis.deleteIfMatch(RedisKeys.gatewayAlive(environment.gatewayId()), environment.instance());
        } catch (RuntimeException ignored) {
            // The key expires on its own if Redis is already gone.
        }
        stopTomcat(event.getApplicationContext());
    }

    private static void stopTomcat(ApplicationContext context) {
        if (!(context instanceof ServletWebServerApplicationContext web)) {
            return;
        }
        WebServer server;
        try {
            server = web.getWebServer();
        } catch (RuntimeException missing) {
            return;
        }
        Thread stopper = new Thread(() -> {
            try {
                server.stop();
            } catch (RuntimeException ignored) {
                // The 5 second bound still applies.
            }
        });
        stopper.start();
        try {
            stopper.join(5000);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }
}
