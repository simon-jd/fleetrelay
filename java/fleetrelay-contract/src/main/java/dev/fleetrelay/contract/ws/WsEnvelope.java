package dev.fleetrelay.contract.ws;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import tools.jackson.databind.JsonNode;

/**
 * WebSocket JSON envelope exchanged between stream-gateway and the browser console.
 *
 * <p>Mirrors {@code envelope} in {@code cmd/stream-gateway/main.go}: field names are snake_case and must not change.
 * The Go gateway builds server pushes as a map without {@code message_id}, so a null id is omitted on output rather
 * than serialised as {@code ""} or {@code null}. {@code payload} stays raw JSON; its shape depends on {@code type}.
 */
@JsonInclude(JsonInclude.Include.NON_NULL)
public record WsEnvelope(
        @JsonProperty("schema_version") int schemaVersion,
        @JsonProperty("message_id") String messageId,
        @JsonProperty("type") String type,
        @JsonProperty("device_id") String deviceId,
        @JsonProperty("payload") JsonNode payload) {

    /** The only schema version the Go gateway emits. */
    public static final int SCHEMA_VERSION = 1;

    /** A server push in the form the Go gateway produces ({@code schema_version} 1, no {@code message_id}). */
    public static WsEnvelope push(String type, String deviceId, JsonNode payload) {
        return new WsEnvelope(SCHEMA_VERSION, null, type, deviceId, payload);
    }
}
