package dev.fleetrelay.contract.ws;

import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import tools.jackson.databind.JsonNode;

/**
 * Inbound (browser to server) WebSocket JSON envelope.
 *
 * <p>Mirrors {@code envelope} in {@code cmd/stream-gateway/main.go}: field names are snake_case and must not change.
 * {@code payload}'s shape depends on {@code type}. Outbound frames use {@link WsFrame}, which has the sorted key
 * order of the Go gateway's map-based {@code push}.
 */
@JsonInclude(JsonInclude.Include.NON_NULL)
public record WsEnvelope(
        @JsonProperty("schema_version") int schemaVersion,
        @JsonProperty("message_id") String messageId,
        @JsonProperty("type") String type,
        @JsonProperty("device_id") String deviceId,
        /**
         * Not J1-compliant. The contract inventory lists this inbound field as raw JSON ({@code json.RawMessage}),
         * but the value is a {@link JsonNode}. Do not re-serialize it: that would not reproduce the original token,
         * and it would not reproduce {@code withDevice}, which decodes the payload and marshals a
         * {@code map[string]any} (float64 numbers, sorted keys). The gateway port must hold the token raw or
         * reproduce that map semantics.
         */
        @JsonProperty("payload") JsonNode payload) {

    /** The only schema version the Go gateway accepts and emits. */
    public static final int SCHEMA_VERSION = 1;

    /** Missing or JSON-null strings are Go's zero value. {@code payload} stays null when absent. */
    public WsEnvelope {
        messageId = messageId == null ? "" : messageId;
        type = type == null ? "" : type;
        deviceId = deviceId == null ? "" : deviceId;
    }
}
