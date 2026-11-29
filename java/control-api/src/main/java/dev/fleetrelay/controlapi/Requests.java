package dev.fleetrelay.controlapi;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonSetter;
import com.fasterxml.jackson.annotation.Nulls;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.json.RawJson;
import dev.fleetrelay.core.model.Device;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Consumer;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.annotation.JsonDeserialize;

/**
 * The anonymous request structs of {@code server.go}, decoded with Go's rules (contract AM13 a, b):
 *
 * <ul>
 *   <li>a JSON {@code null} leaves a string, integer, struct or time field unchanged (Go's no-op) and sets a slice
 *       or pointer to nil;
 *   <li>a repeated object key decodes into the same struct again, and a repeated array decodes into the same slice
 *       with Go's backing-array reuse ({@link DeviceIn#writeCapabilities});
 *   <li>every unpaired UTF-16 surrogate in a decoded string becomes U+FFFD, as Go's {@code unquote} does; the raw
 *       {@code payload} text is left verbatim.
 * </ul>
 */
final class Requests {

    private Requests() {}

    /** Go's {@code unquote} for an escape that is not part of a valid pair: each unpaired surrogate is U+FFFD. */
    static String goString(String s) {
        if (s == null) {
            return null;
        }
        StringBuilder out = null;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            boolean unpaired;
            if (Character.isHighSurrogate(c)) {
                unpaired = i + 1 >= s.length() || !Character.isLowSurrogate(s.charAt(i + 1));
                if (!unpaired) {
                    if (out != null) {
                        out.append(c).append(s.charAt(i + 1));
                    }
                    i++;
                    continue;
                }
            } else {
                unpaired = Character.isLowSurrogate(c);
            }
            if (unpaired && out == null) {
                out = new StringBuilder(s.length());
                out.append(s, 0, i);
            }
            if (out != null) {
                out.append(unpaired ? '�' : c);
            }
        }
        return out == null ? s : out.toString();
    }

    /**
     * {@code control.Device} as decoded in {@code session}. Every setter call is recorded, so a repeated outer
     * {@code "device"} key replays the next object's writes in order onto the same struct, as Go decodes into it.
     * ({@code @JsonMerge} is not used: Jackson's merge path silently ignores a non-object token where Go fails.)
     */
    static final class DeviceIn {
        String id = "";
        String displayName = "";
        String adapterType = "";
        /** The field value: nil ({@code null}), or the first {@code len} entries of {@link #backing}. */
        List<String> capabilities;
        /** Go's backing array: the last value written at each index. */
        final List<String> backing = new ArrayList<>();
        GoTime.Value lastSeenAt = GoTime.ZERO;
        String state = "";
        final List<Consumer<DeviceIn>> writes = new ArrayList<>();

        private void record(Consumer<DeviceIn> write) {
            write.accept(this);
            writes.add(write);
        }

        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP)
        void setId(String v) {
            record(d -> d.id = v);
        }

        @JsonProperty("display_name") @JsonSetter(nulls = Nulls.SKIP)
        void setDisplayName(String v) {
            record(d -> d.displayName = v);
        }

        @JsonProperty("adapter_type") @JsonSetter(nulls = Nulls.SKIP)
        void setAdapterType(String v) {
            record(d -> d.adapterType = v);
        }

        /** A JSON {@code null} element arrives as {@code null}: Go keeps the element it decodes into. */
        @JsonProperty("capabilities")
        void setCapabilities(List<String> v) {
            List<String> elements = v == null ? null : new ArrayList<>(v);
            record(d -> d.writeCapabilities(elements));
        }

        @JsonProperty("last_seen_at") @JsonSetter(nulls = Nulls.SKIP)
        void setLastSeenAt(GoTime.Value v) {
            record(d -> d.lastSeenAt = v);
        }

        @JsonProperty("state") @JsonSetter(nulls = Nulls.SKIP)
        void setState(String v) {
            record(d -> d.state = v);
        }

        /**
         * Go's {@code array} decoding into this slice: JSON {@code null} is a nil slice and {@code []} an empty
         * non-nil one, and either drops the backing array. Otherwise element {@code i} decodes into
         * {@code backing[i]}: a value overwrites it, a {@code null} keeps it, and an index past the end starts as
         * {@code ""}. The slice is {@code backing[0..n)}.
         */
        void writeCapabilities(List<String> elements) {
            if (elements == null) {
                capabilities = null;
                backing.clear();
                return;
            }
            if (elements.isEmpty()) {
                capabilities = new ArrayList<>();
                backing.clear();
                return;
            }
            for (int i = 0; i < elements.size(); i++) {
                String v = elements.get(i);
                if (i >= backing.size()) {
                    backing.add("");
                }
                if (v != null) {
                    backing.set(i, v);
                }
            }
            capabilities = new ArrayList<>(backing.subList(0, elements.size()));
        }

        /** A repeated outer {@code "device"} key: replay the next object's writes, in order, onto this struct. */
        void overlay(DeviceIn next) {
            for (Consumer<DeviceIn> write : next.writes) {
                write.accept(this);
                writes.add(write);
            }
        }

        Device toDevice() {
            List<String> caps = null;
            if (capabilities != null) {
                caps = new ArrayList<>(capabilities.size());
                for (String c : capabilities) {
                    caps.add(goString(c));
                }
            }
            return new Device(goString(id), goString(displayName), goString(adapterType), caps, lastSeenAt,
                    goString(state));
        }
    }

    static final class SessionIn {
        DeviceIn device = new DeviceIn();
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";

        @JsonProperty("device") @JsonSetter(nulls = Nulls.SKIP)
        void setDevice(DeviceIn next) {
            device.overlay(next);
        }

        String gateway() {
            return goString(gatewayId);
        }
    }

    static final class LeaseIn {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        /** {@code *int}: absent or {@code null} is nil; a fraction, exponent or string fails. */
        @JsonProperty("ttl_seconds") public Long ttlSeconds;

        LeaseIn normalized() {
            deviceId = goString(deviceId);
            return this;
        }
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

        CommandIn normalized() {
            deviceId = goString(deviceId);
            leaseId = goString(leaseId);
            idempotencyKey = goString(idempotencyKey);
            type = goString(type);
            deliveryPolicy = goString(deliveryPolicy);
            return this;
        }
    }

    static final class DispatchIn {
        @JsonProperty("device_id") @JsonSetter(nulls = Nulls.SKIP) public String deviceId = "";
        @JsonProperty("gateway_id") @JsonSetter(nulls = Nulls.SKIP) public String gatewayId = "";
        @JsonProperty("session_generation") @JsonSetter(nulls = Nulls.SKIP) @JsonDeserialize(using = Uint64.class)
        public long generation;

        DispatchIn normalized() {
            deviceId = goString(deviceId);
            gatewayId = goString(gatewayId);
            return this;
        }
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

        AckIn normalized() {
            deviceId = goString(deviceId);
            gatewayId = goString(gatewayId);
            result = goString(result);
            detail = goString(detail);
            return this;
        }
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
