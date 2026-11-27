package dev.fleetrelay.gateway;

import dev.fleetrelay.gateway.delivery.DeliveryLoop;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.runtime.Ctx;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.context.SmartLifecycle;
import org.springframework.stereotype.Component;

/** Claims the alive key and starts liveness and delivery before gRPC accepts streams. */
@Component
public class GatewayClaim implements SmartLifecycle {

    private static final Logger log = LoggerFactory.getLogger(GatewayClaim.class);

    private final GatewayEnvironment environment;
    private final GatewayRedis redis;
    private final DeliveryLoop delivery;
    private volatile LivenessLoop liveness;
    private volatile boolean running;

    public GatewayClaim(GatewayEnvironment environment, GatewayRedis redis, DeliveryLoop delivery) {
        this.environment = environment;
        this.redis = redis;
        this.delivery = delivery;
    }

    public LivenessLoop liveness() {
        return liveness;
    }

    @Override
    public void start() {
        try {
            redis.start(environment.redisAddr());
            redis.claimAlive(environment.gatewayId(), environment.instance());
        } catch (RuntimeException failure) {
            log.error("register gateway liveness: {}", failure.toString());
            throw failure;
        }
        Ctx root = GatewaySignals.ctx();
        LivenessLoop loop = new LivenessLoop(redis, environment.gatewayId(), environment.instance());
        loop.start(root);
        liveness = loop;
        delivery.start(root);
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
        return Integer.MIN_VALUE + 10;
    }
}
