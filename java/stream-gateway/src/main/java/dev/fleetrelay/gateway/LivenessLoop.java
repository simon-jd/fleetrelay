package dev.fleetrelay.gateway;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import java.time.Duration;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** Refreshes the alive key once a second on the shared connection. The first fire is one second after start. */
public final class LivenessLoop {

    private static final Logger log = LoggerFactory.getLogger(LivenessLoop.class);

    private final GatewayRedis redis;
    private final String gatewayId;
    private final String instance;
    private volatile Thread thread;

    public LivenessLoop(GatewayRedis redis, String gatewayId, String instance) {
        this.redis = redis;
        this.gatewayId = gatewayId;
        this.instance = instance;
    }

    public void start(Ctx root) {
        thread = Thread.ofVirtual().name("liveness-" + gatewayId).start(() -> run(root));
    }

    public Thread thread() {
        return thread;
    }

    private void run(Ctx root) {
        String key = RedisKeys.gatewayAlive(gatewayId);
        while (root.err() == null) {
            if (!pause(root, Duration.ofSeconds(1))) {
                return;
            }
            if (root.err() != null) {
                return;
            }
            try {
                long result = redis.refreshAlive(key, instance);
                if (result < 0) {
                    log.error("gateway liveness ownership lost; stopping");
                    root.cancel();
                    return;
                }
            } catch (RuntimeException failure) {
                if (root.err() == null) {
                    log.warn("refresh gateway liveness: {}", failure.toString());
                }
            }
        }
    }

    private static boolean pause(Ctx root, Duration duration) {
        try {
            return !root.awaitDone(duration);
        } catch (InterruptedException interrupted) {
            Thread.interrupted();
            return root.err() == null;
        }
    }
}
