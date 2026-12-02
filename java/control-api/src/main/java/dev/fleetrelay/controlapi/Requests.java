package dev.fleetrelay.controlapi;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonSetter;
import com.fasterxml.jackson.annotation.Nulls;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.json.RawJson;
import dev.fleetrelay.core.model.Device;
import java.util.ArrayList;
import java.util.List;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.annotation.JsonDeserialize;

/**
 * The anonymous request structs of {@code server.go}, field for field and in Go's order, bound by
 * {@link dev.fleetrelay.core.json.GoJson#restReader()}, which applies Go's decoding rules (contract AM13 a, b; P3-4):
 *
 * <ul>
 *   <li>a JSON {@code null} leaves a string, integer, struct or time field unchanged (Go's no-op, declared here with
 *       {@code Nulls.SKIP}) and sets a slice or pointer to nil;
 *   <li>a repeated object key decodes into the same struct again, and a repeated array decodes into the same slice
 *       with Go's backing-array reuse (the reader's struct merge and {@code GoStringSlice}); this needs the struct
 *       and slice members to be fields;
 *   <li>names match exactly first, then under Go's {@code foldName}; ill-formed UTF-8 and unpaired surrogate escapes
 *       decode to U+FFFD; the raw {@code payload} text is kept verbatim.
 * </ul>
 */
final class Requests {

    private Requests() {}

    /** {@code control.Device} as decoded in {@code session}. */
    static final class DeviceIn {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) String id = "";
        @JsonProperty("display_name") @JsonSetter(nulls = Nulls.SKIP) String displayName = "";
        @JsonProperty("adapter_type") @JsonSetter(nulls = Nulls.SKIP) String adapterType = "";
        /** {@code []string}: nil ({@code null}), or Go's slice with its backing array. */
        @JsonProperty("capabilities") List<String> capabilities;
        @JsonProperty("last_seen_at") @JsonSetter(nulls = Nulls.SKIP) GoTime.Value lastSeenAt = GoTime.ZERO;
        @JsonProperty("state") @JsonSetter(nulls = Nulls.SKIP) String state = "";

        Device toDevice() {
            return new Device(id, displayName, adapterType, capabilities == null ? null : new ArrayList<>(capabilities),
                    lastSeenAt, state);
        }
    }

    static final class SessionIn {
        @JsonProperty("device") @JsonSetter(nulls = Nulls.SKIP) DeviceIn device = new DeviceIn();
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";
    }

    static final class LeaseIn {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        /** {@code *int}: absent or {@code null} is nil; a fraction, exponent or string fails. */
        @JsonProperty("ttl_seconds") public Long ttlSeconds;
    }

    static final class CommandIn {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("lease_id") @JsonSetter(nulls = Nulls.SKIP) public String leaseId = "";
        @JsonProperty("idempotency_key") @JsonSetter(nulls = Nulls.SKIP) public String idempotencyKey = "";
        @JsonProperty("command_type") @JsonSetter(nulls = Nulls.SKIP) public String type = "";
        /** {@code json.RawMessage}: absent stays nil ({@code null}); JSON null is the text {@code null}. Verbatim. */
        @JsonProperty("payload") @JsonDeserialize(using = RawJson.Deserializer.class) public String payload;
        @JsonProperty("delivery_policy") @JsonSetter(nulls = Nulls.SKIP) public String deliveryPolicy = "";
        @JsonProperty("expires_at") @JsonSetter(nulls = Nulls.SKIP) public GoTime.Value expiresAt = GoTime.ZERO;
    }

    static final class DispatchIn {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";
        @JsonProperty("session_generation") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long generation;
    }

    static final class AckIn {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";
        @JsonProperty("session_generation") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long generation;
        @JsonProperty("lease_epoch") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long leaseEpoch;
        @JsonProperty("device_sequence") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long deviceSequence;
        @JsonProperty("result") @JsonSetter(nulls = Nulls.SKIP) public String result = "";
        @JsonProperty("detail") @JsonSetter(nulls = Nulls.SKIP) public String detail = "";
    }

    /**
     * {@code uint64}: Go's {@code strconv.ParseUint(literal, 10, 64)}, so a sign, fraction or exponent fails. A value
     * above {@code Long.MAX_VALUE} also fails here, where Go would accept it (deviation D-7).
     */
    static final class Uint64 extends ValueDeserializer<Long> {
        @Override
        public Long deserialize(JsonParser p, DeserializationContext ctxt) {
            if (p.currentToken() != JsonToken.VALUE_NUMBER_INT) {
                return (Long) ctxt.handleUnexpectedToken(Long.class, p);
            }
            String text = p.getText();
            if (text.startsWith("-")) {
                throw new IllegalArgumentException("json: cannot unmarshal number " + text + " into uint64");
            }
            return Long.parseLong(text);
        }
    }
}
