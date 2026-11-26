package dev.fleetrelay.contract;

import java.util.Objects;

/**
 * Redis key and stream names the Go services actually read and write (inventory §5.1 and §5.2).
 * Names are concatenated the same way as the Go literals; an empty id is not rejected.
 */
public final class RedisKeys {

    /** Dispatcher outbox events and gateway {@code device.alert} frames. {@code MAXLEN ~ 10000}. */
    public static final String FLEET_EVENTS = "relay:fleet:events";

    /** Gateway telemetry frames. {@code MAXLEN ~ 10000}. */
    public static final String TELEMETRY = "relay:telemetry";

    /** Gateway consumer group on {@link #gatewayCommands(String)}. Created with id {@code 0} and {@code MKSTREAM}. */
    public static final String DELIVERY_GROUP = "fleetrelay-delivery";

    /** {@code relay:presence:} before the device id. */
    public static final String PRESENCE_PREFIX = "relay:presence:";

    /** {@code relay:gateway:} before the gateway id. */
    public static final String GATEWAY_PREFIX = "relay:gateway:";

    /** Suffix of the gateway liveness string. */
    public static final String ALIVE_SUFFIX = ":alive";

    /** Suffix of the per-gateway command stream. */
    public static final String COMMANDS_SUFFIX = ":commands";

    private RedisKeys() {}

    /** {@code relay:presence:{deviceId}}. JSON owner, TTL 20 s. */
    public static String presence(String deviceId) {
        Objects.requireNonNull(deviceId, "deviceId");
        return PRESENCE_PREFIX + deviceId;
    }

    /** {@code relay:gateway:{gatewayId}:alive}. Instance value, {@code SET NX PX 3000}. */
    public static String gatewayAlive(String gatewayId) {
        Objects.requireNonNull(gatewayId, "gatewayId");
        return GATEWAY_PREFIX + gatewayId + ALIVE_SUFFIX;
    }

    /** {@code relay:gateway:{gatewayId}:commands}. No {@code MAXLEN}; entries are deleted after ack. */
    public static String gatewayCommands(String gatewayId) {
        Objects.requireNonNull(gatewayId, "gatewayId");
        return GATEWAY_PREFIX + gatewayId + COMMANDS_SUFFIX;
    }
}
