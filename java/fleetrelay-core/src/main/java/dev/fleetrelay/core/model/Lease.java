package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.json.GoTime;
import java.time.Instant;

/** {@code control.Lease}; {@code status} is ACTIVE, RELEASED or EXPIRED. */
@JsonPropertyOrder({"lease_id", "device_id", "operator_id", "lease_epoch", "expires_at", "status"})
public record Lease(
        @JsonProperty("lease_id") String id,
        @JsonProperty("device_id") String deviceId,
        @JsonProperty("operator_id") String operatorId,
        @JsonProperty("lease_epoch") long epoch,
        @JsonProperty("expires_at") GoTime.Value expiresAt,
        @JsonProperty("status") String status) {

    public static final String ACTIVE = "ACTIVE";
    public static final String RELEASED = "RELEASED";
    public static final String EXPIRED = "EXPIRED";

    public Lease {
        id = id == null ? "" : id;
        deviceId = deviceId == null ? "" : deviceId;
        operatorId = operatorId == null ? "" : operatorId;
        expiresAt = expiresAt == null ? GoTime.ZERO : expiresAt;
        status = status == null ? "" : status;
    }

    /** {@code l.Status == "ACTIVE" && l.ExpiresAt.After(now)}. */
    public boolean active(Instant now) {
        return ACTIVE.equals(status) && expiresAt.isAfter(now);
    }

    public Lease withStatus(String s) {
        return new Lease(id, deviceId, operatorId, epoch, expiresAt, s);
    }

    public Lease withExpiresAt(Instant t) {
        return new Lease(id, deviceId, operatorId, epoch, GoTime.utc(t), status);
    }
}
