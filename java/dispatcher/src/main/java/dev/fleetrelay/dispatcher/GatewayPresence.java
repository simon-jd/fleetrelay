package dev.fleetrelay.dispatcher;

import com.fasterxml.jackson.annotation.JsonProperty;
import dev.fleetrelay.core.json.GoJson;
import java.math.BigInteger;

/** {@code presence} in {@code cmd/dispatcher/main.go}. */
public record GatewayPresence(
        @JsonProperty("gateway_id") String gatewayId,
        @JsonProperty("gateway_instance") String gatewayInstance,
        @JsonProperty("session_id") String sessionId,
        @JsonProperty("generation") BigInteger rawGeneration) {

    private static final BigInteger MAX_UINT64 = BigInteger.ONE.shiftLeft(64).subtract(BigInteger.ONE);

    public GatewayPresence {
        gatewayId = gatewayId == null ? "" : gatewayId;
        gatewayInstance = gatewayInstance == null ? "" : gatewayInstance;
        sessionId = sessionId == null ? "" : sessionId;
        rawGeneration = rawGeneration == null ? BigInteger.ZERO : rawGeneration;
        if (rawGeneration.signum() < 0 || rawGeneration.compareTo(MAX_UINT64) > 0) {
            throw new IllegalArgumentException("json: cannot unmarshal number " + rawGeneration
                    + " into Go struct field presence.generation of type uint64");
        }
    }

    public long generation() {
        return rawGeneration.longValue();
    }

    static GatewayPresence parse(String raw) {
        GatewayPresence parsed = GoJson.read(raw, GatewayPresence.class);
        return parsed == null ? new GatewayPresence(null, null, null, null) : parsed;
    }
}
