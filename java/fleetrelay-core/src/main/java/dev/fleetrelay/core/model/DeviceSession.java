package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.json.GoTime;
import java.time.Instant;

/** {@code control.DeviceSession}. */
@JsonPropertyOrder({"session_id", "device_id", "gateway_id", "session_generation", "started_at"})
public record DeviceSession(
        @JsonProperty("session_id") String id,
        @JsonProperty("device_id") String deviceId,
        @JsonProperty("gateway_id") String gatewayId,
        @JsonProperty("session_generation") long generation,
        @JsonProperty("started_at") Instant startedAt) {

    public DeviceSession {
        id = id == null ? "" : id;
        deviceId = deviceId == null ? "" : deviceId;
        gatewayId = gatewayId == null ? "" : gatewayId;
        startedAt = startedAt == null ? GoTime.ZERO : startedAt;
    }
}
