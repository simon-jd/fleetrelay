package dev.fleetrelay.core.json;

import tools.jackson.core.JsonGenerator;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.core.TokenStreamLocation;
import tools.jackson.core.io.ContentReference;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.SerializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.ValueSerializer;

/**
 * Jackson (de)serializers for a {@code json.RawMessage} held as a Java {@link String}. The captured text is a slice of
 * the original input, then {@link GoJson#compact}: number spelling, escapes and duplicate keys are not re-parsed
 * through a tree. A raw value whose input bytes are not well-formed UTF-8 is refused: Go keeps those bytes, and a
 * Java string cannot.
 */
public final class RawJson {

    private RawJson() {}

    /** Writes the raw text compacted, like {@code json.Marshal} of a {@code json.RawMessage}. */
    public static final class Serializer extends ValueSerializer<String> {
        @Override
        public void serialize(String value, JsonGenerator gen, SerializationContext ctxt) {
            if (value == null) {
                gen.writeNull();
                return;
            }
            gen.writeRawValue(GoJson.compact(value));
        }
    }

    /**
     * Copies the current value's source bytes and compacts them. JSON {@code null} is the text {@code null}, matching
     * {@code json.RawMessage.UnmarshalJSON}.
     */
    public static final class Deserializer extends ValueDeserializer<String> {
        @Override
        public String deserialize(JsonParser p, DeserializationContext ctxt) {
            if (p.currentToken() == JsonToken.VALUE_NULL) {
                return "null";
            }
            // Strings are lazy: until the token is finished, currentLocation() sits one past the
            // opening quote, so the slice is a single quote and compact fails. Objects and arrays
            // are completed by skipChildren(); finishToken() on a start marker only consumes '{'.
            TokenStreamLocation start = p.currentTokenLocation();
            JsonToken token = p.currentToken();
            if (token == JsonToken.START_OBJECT || token == JsonToken.START_ARRAY) {
                p.skipChildren();
            } else {
                p.finishToken();
            }
            TokenStreamLocation end = p.currentLocation();
            if (GoInput.substitutedBetween(start, end)) {
                // Go's json.RawMessage keeps ill-formed UTF-8 bytes as they are; a Java string cannot. Refuse the
                // value rather than hold different bytes than Go (fail closed).
                return (String) ctxt.reportInputMismatch(this,
                        "json.RawMessage holds ill-formed UTF-8, which RawJson cannot keep byte for byte");
            }
            return GoJson.compact(slice(start, end));
        }

        /** JSON {@code null} is the four bytes {@code null}. A missing field is not this value. */
        @Override
        public String getNullValue(DeserializationContext ctxt) {
            return "null";
        }

        /**
         * A missing field is Go's nil {@code json.RawMessage} (len 0). The default delegates to
         * {@link #getNullValue}, which would store the text {@code null} and hide the difference
         * {@code service.go} uses when it replaces only a nil payload with an empty object.
         */
        @Override
        public Object getAbsentValue(DeserializationContext ctxt) {
            return null;
        }
    }

    /**
     * Source text from {@code start} inclusive to {@code end} exclusive. Offsets come from the parser location, which
     * requires {@code INCLUDE_SOURCE_IN_LOCATION}.
     */
    static String slice(TokenStreamLocation start, TokenStreamLocation end) {
        ContentReference ref = start.contentReference();
        Object raw = ref == null ? null : ref.getRawContent();
        if (raw == null) {
            throw new IllegalStateException("JSON source is not available");
        }
        if (raw instanceof String s) {
            int a = offset(start.getCharOffset(), s.length());
            int b = offset(end.getCharOffset(), s.length());
            if (b < a) {
                throw new IllegalStateException("JSON source slice is inverted");
            }
            return s.substring(a, b);
        }
        if (raw instanceof char[] chars) {
            int base = Math.max(ref.contentOffset(), 0);
            int a = offset(start.getCharOffset() - base, chars.length);
            int b = offset(end.getCharOffset() - base, chars.length);
            return new String(chars, a, b - a);
        }
        if (raw instanceof byte[] bytes) {
            int base = Math.max(ref.contentOffset(), 0);
            long a = start.getByteOffset() >= 0 ? start.getByteOffset() : start.getCharOffset();
            long b = end.getByteOffset() >= 0 ? end.getByteOffset() : end.getCharOffset();
            int from = offset(a - base, bytes.length);
            int to = offset(b - base, bytes.length);
            return new String(bytes, from, to - from, java.nio.charset.StandardCharsets.UTF_8);
        }
        throw new IllegalStateException("unsupported JSON source " + raw.getClass().getName());
    }

    private static int offset(long value, int length) {
        if (value < 0 || value > length) {
            throw new IllegalStateException("JSON source offset " + value + " outside 0.." + length);
        }
        return (int) value;
    }
}
