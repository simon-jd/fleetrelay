package dev.fleetrelay.core.json;

import java.time.Instant;
import java.util.List;
import tools.jackson.core.JacksonException;
import tools.jackson.core.JsonGenerator;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.core.SerializableString;
import tools.jackson.core.io.CharacterEscapes;
import tools.jackson.core.io.SerializedString;
import tools.jackson.core.json.JsonFactory;
import tools.jackson.core.type.TypeReference;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.SerializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.ValueSerializer;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.module.SimpleModule;

/**
 * JSON that matches Go's {@code encoding/json} output for the FleetRelay model: struct field order (declared with
 * {@code @JsonPropertyOrder} on each record), {@code time.Time} as RFC 3339 nano, raw payloads compacted, and Go's
 * string escaping (angle brackets, ampersand, U+2028 and U+2029 as unicode escapes; other control characters as
 * lowercase unicode escapes). Decoding ignores unknown fields like Go.
 */
public final class GoJson {

    private static final int LINE_SEPARATOR = 0x2028;
    private static final int PARAGRAPH_SEPARATOR = 0x2029;

    private static final JsonMapper MAPPER = build();
    private static final TypeReference<List<String>> STRING_LIST = new TypeReference<>() {};

    private GoJson() {}

    public static JsonMapper mapper() {
        return MAPPER;
    }

    /** {@code json.Marshal(v)}. */
    public static String write(Object value) {
        return MAPPER.writeValueAsString(value);
    }

    /** {@code json.Unmarshal(text, &v)}. */
    public static <T> T read(String text, Class<T> type) {
        return MAPPER.readValue(text, type);
    }

    /** {@code json.Unmarshal(text, &[]string)}; the JSON literal {@code null} gives {@code null} (Go nil slice). */
    public static List<String> readStringList(String text) {
        return MAPPER.readValue(text, STRING_LIST);
    }

    /** {@code json.Valid}: exactly one JSON value, optionally surrounded by whitespace. */
    public static boolean valid(String text) {
        if (text == null) {
            return false;
        }
        try (JsonParser p = MAPPER.createParser(text)) {
            JsonToken t = p.nextToken();
            if (t == null) {
                return false;
            }
            p.skipChildren();
            return p.nextToken() == null;
        } catch (JacksonException e) {
            return false;
        }
    }

    /**
     * {@code json.Compact} with HTML escaping, which is what {@code json.Marshal} does to a {@code json.RawMessage}:
     * insignificant whitespace is removed, the bytes of strings are kept except for angle brackets, ampersand and
     * U+2028/U+2029. The input must already be valid JSON.
     */
    public static String compact(String raw) {
        StringBuilder out = new StringBuilder(raw.length());
        boolean inString = false;
        for (int i = 0; i < raw.length(); i++) {
            char c = raw.charAt(i);
            if (inString) {
                if (c == '\\') {
                    out.append(c);
                    if (i + 1 < raw.length()) {
                        out.append(raw.charAt(++i));
                    }
                } else if (c == '"') {
                    out.append(c);
                    inString = false;
                } else if (c == '<' || c == '>' || c == '&' || c == LINE_SEPARATOR || c == PARAGRAPH_SEPARATOR) {
                    out.append(String.format("\\u%04x", (int) c));
                } else {
                    out.append(c);
                }
            } else if (c == '"') {
                out.append(c);
                inString = true;
            } else if (c != ' ' && c != '\t' && c != '\n' && c != '\r') {
                out.append(c);
            }
        }
        return out.toString();
    }

    private static JsonMapper build() {
        SimpleModule module = new SimpleModule("go-compat");
        module.addSerializer(Instant.class, new InstantSerializer());
        module.addDeserializer(Instant.class, new InstantDeserializer());
        JsonFactory factory = JsonFactory.builder().characterEscapes(new GoEscapes()).build();
        return JsonMapper.builder(factory)
                .addModule(module)
                .disable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
                .disable(DeserializationFeature.FAIL_ON_NULL_FOR_PRIMITIVES)
                .build();
    }

    private static final class InstantSerializer extends ValueSerializer<Instant> {
        @Override
        public void serialize(Instant value, JsonGenerator gen, SerializationContext ctxt) {
            gen.writeString(GoTime.format(value));
        }
    }

    private static final class InstantDeserializer extends ValueDeserializer<Instant> {
        @Override
        public Instant deserialize(JsonParser p, DeserializationContext ctxt) {
            String text = p.getValueAsString();
            try {
                return GoTime.parse(text);
            } catch (RuntimeException e) {
                return (Instant) ctxt.handleWeirdStringValue(Instant.class, text, e.getMessage());
            }
        }
    }

    /** Go's {@code encodeState.string} escaping with {@code escapeHTML=true}. */
    private static final class GoEscapes extends CharacterEscapes {
        private final int[] ascii;

        GoEscapes() {
            int[] codes = CharacterEscapes.standardAsciiEscapesForJSON();
            for (int c = 0; c < 0x20; c++) {
                codes[c] = (c == '\b' || c == '\f' || c == '\n' || c == '\r' || c == '\t')
                        ? codes[c]
                        : CharacterEscapes.ESCAPE_CUSTOM;
            }
            codes['<'] = CharacterEscapes.ESCAPE_CUSTOM;
            codes['>'] = CharacterEscapes.ESCAPE_CUSTOM;
            codes['&'] = CharacterEscapes.ESCAPE_CUSTOM;
            this.ascii = codes;
        }

        @Override
        public int[] getEscapeCodesForAscii() {
            return ascii;
        }

        @Override
        public SerializableString getEscapeSequence(int ch) {
            if (ch < 0x20 || ch == '<' || ch == '>' || ch == '&' || ch == LINE_SEPARATOR || ch == PARAGRAPH_SEPARATOR) {
                return new SerializedString(String.format("\\u%04x", ch));
            }
            return null;
        }
    }
}
