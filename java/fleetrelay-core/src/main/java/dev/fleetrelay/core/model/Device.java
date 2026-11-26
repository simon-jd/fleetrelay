package dev.fleetrelay.core.model;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.json.GoTime;
import java.time.Instant;
import java.util.List;

/**
 * {@code control.Device}. {@code capabilities} may be {@code null} (Go nil slice, JSON {@code null}).
 */
@JsonPropertyOrder({"device_id", "display_name", "adapter_type", "capabilities", "last_seen_at", "state"})
public record Device(
        @JsonProperty("device_id") String id,
        @JsonProperty("display_name") String displayName,
        @JsonProperty("adapter_type") String adapterType,
        @JsonProperty("capabilities") List<String> capabilities,
        @JsonProperty("last_seen_at") GoTime.Value lastSeenAt,
        @JsonProperty("state") String state) {

    public Device {
        id = id == null ? "" : id;
        displayName = displayName == null ? "" : displayName;
        adapterType = adapterType == null ? "" : adapterType;
        capabilities = capabilities == null ? null : List.copyOf(capabilities);
        lastSeenAt = lastSeenAt == null ? GoTime.ZERO : lastSeenAt;
        state = state == null ? "" : state;
    }

    public Device withLastSeenAt(Instant t) {
        return new Device(id, displayName, adapterType, capabilities, GoTime.utc(t), state);
    }

    public Device withState(String s) {
        return new Device(id, displayName, adapterType, capabilities, lastSeenAt, s);
    }
}
