package dev.fleetrelay.contract.ws;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;

/**
 * An outbound (server to browser) WebSocket frame. The Go gateway builds every frame with
 * {@code json.Marshal(map[string]any{"schema_version": 1, "type": typ, "device_id": device, "payload": payload})},
 * so keys come out sorted ({@code device_id, payload, schema_version, type}), {@code device_id} is always present
 * ({@code ""} for connection-level frames) and there is no {@code message_id}.
 *
 * <p>{@code payload} is any value Jackson can write: one of the payload records in this package, or a model object
 * (e.g. a command for {@code command.status}). Write frames with a Go-compatible mapper (HTML-escaping, RFC 3339 nano
 * times) to match the Go bytes.
 */
@JsonPropertyOrder({"device_id", "payload", "schema_version", "type"})
public record WsFrame(
        @JsonProperty("device_id") String deviceId,
        @JsonProperty("payload") Object payload,
        @JsonProperty("schema_version") int schemaVersion,
        @JsonProperty("type") String type) {

    public WsFrame {
        deviceId = deviceId == null ? "" : deviceId;
    }

    /** {@code push(q, typ, device, payload)}. */
    public static WsFrame push(String type, String deviceId, Object payload) {
        return new WsFrame(deviceId, payload, WsEnvelope.SCHEMA_VERSION, type);
    }

    /** {@code push(q, "error", device, map[string]string{"message": message})}. */
    public static WsFrame error(String deviceId, String message) {
        return push("error", deviceId, new WsPayloads.ErrorMessage(message));
    }
}
