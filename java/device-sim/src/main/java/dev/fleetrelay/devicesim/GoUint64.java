package dev.fleetrelay.devicesim;

import tools.jackson.core.JsonGenerator;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.SerializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.ValueSerializer;

/**
 * A Go {@code uint64} journal field held in a Java {@code long} bit pattern.
 *
 * <p>Reading takes the raw integer token and applies {@code strconv.ParseUint(text, 10, 64)}, which is what
 * {@code encoding/json} does for a {@code uint64}: digits only (no sign, so {@code -0} fails), no fraction or exponent,
 * and at most {@code 2^64-1}. Any other token fails. Writing emits the unsigned decimal, so a value above
 * {@code 2^63-1} is not written as a negative number.
 */
final class GoUint64 {

    private GoUint64() {}

    /** {@code strconv.ParseUint(text, 10, 64)} on a JSON integer literal, or empty when Go would fail. */
    static Long parse(String text) {
        if (text == null || text.isEmpty()) {
            return null;
        }
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (c < '0' || c > '9') {
                return null;
            }
        }
        try {
            return Long.parseUnsignedLong(text);
        } catch (NumberFormatException e) {
            return null;
        }
    }

    static final class Reader extends ValueDeserializer<Long> {
        @Override
        public Long deserialize(JsonParser p, DeserializationContext ctxt) {
            if (p.currentToken() != JsonToken.VALUE_NUMBER_INT) {
                return ctxt.reportInputMismatch(this,
                        "cannot unmarshal %s into Go value of type uint64", p.currentToken());
            }
            String text = p.getText();
            Long value = parse(text);
            if (value == null) {
                return ctxt.reportInputMismatch(this, "cannot unmarshal number %s into Go value of type uint64", text);
            }
            return value;
        }
    }

    static final class Writer extends ValueSerializer<Long> {
        @Override
        public void serialize(Long value, JsonGenerator gen, SerializationContext ctxt) {
            gen.writeNumber(Long.toUnsignedString(value));
        }
    }
}
