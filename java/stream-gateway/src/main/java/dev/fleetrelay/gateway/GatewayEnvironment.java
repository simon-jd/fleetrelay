package dev.fleetrelay.gateway;

import dev.fleetrelay.config.GoConfig;
import dev.fleetrelay.config.ListenAddress;
import java.time.Instant;
import java.util.concurrent.atomic.AtomicReference;
import org.springframework.stereotype.Component;

/**
 * Process environment for the gateway. Empty values fall through to the defaults in
 * {@code cmd/stream-gateway/main.go}. Tests install a {@link GoConfig} override before the context refreshes.
 * {@code WS_ORIGINS} is read on every handshake by the console socket, through {@link #config()}.
 */
@Component
public final class GatewayEnvironment {

    private static final AtomicReference<GoConfig> OVERRIDE = new AtomicReference<>();

    private final GoConfig config;
    private final String instance;

    public GatewayEnvironment() {
        this.config = config();
        Instant now = Instant.now();
        long unixNano = Math.addExact(Math.multiplyExact(now.getEpochSecond(), 1_000_000_000L), now.getNano());
        this.instance = gatewayId() + ":" + ProcessHandle.current().pid() + ":" + unixNano;
    }

    /** Install a test environment. {@code null} restores the process environment. */
    public static void use(GoConfig config) {
        OVERRIDE.set(config);
    }

    public static void clear() {
        OVERRIDE.set(null);
    }

    public static GoConfig config() {
        GoConfig installed = OVERRIDE.get();
        return installed == null ? GoConfig.system() : installed;
    }

    public String gatewayId() {
        return config.str("GATEWAY_ID", "gateway-a");
    }

    public String redisAddr() {
        return config.str("REDIS_ADDR", "redis:6379");
    }

    public String controlApiUrl() {
        return config.str("CONTROL_API_URL", "http://control-api:8080");
    }

    public String internalToken() {
        return config.str("INTERNAL_SHARED_TOKEN", "dev-internal-only");
    }

    public String operatorToken() {
        return config.str("DEV_OPERATOR_TOKEN", "dev-operator-token");
    }

    /** The viewer token of the console path. */
    public String viewerToken() {
        return config.str("DEV_VIEWER_TOKEN", "dev-viewer-token");
    }

    public ListenAddress grpcListen() {
        return ListenAddress.parse(config.str("GRPC_ADDR", ":9090"));
    }

    public ListenAddress httpListen() {
        return ListenAddress.parse(config.str("HTTP_ADDR", ":8081"));
    }

    /** {@code {gatewayId}:{pid}:{unixNano}}, computed once. */
    public String instance() {
        return instance;
    }
}
