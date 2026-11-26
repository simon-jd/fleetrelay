package dev.fleetrelay.core.json;

import tools.jackson.core.JsonGenerator;
import tools.jackson.core.JsonParser;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.SerializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.ValueSerializer;

/** Jackson (de)serializers for a {@code json.RawMessage} held as a Java {@link String}. */
public final class RawJson {

    private RawJson() {}

    /** Writes the raw text compacted, like {@code json.Marshal} of a {@code json.RawMessage}. */
    public static final class Serializer extends ValueSerializer<String> {
        @Override
        public void serialize(String value, JsonGenerator gen, SerializationContext ctxt) {
            gen.writeRawValue(GoJson.compact(value));
        }
    }

    /**
     * Captures the nested JSON value as text. Unlike Go (which keeps the exact bytes) the value is re-serialized
     * from a tree, so number spellings such as {@code 1e5} may be normalised; member order is preserved.
     */
    public static final class Deserializer extends ValueDeserializer<String> {
        @Override
        public String deserialize(JsonParser p, DeserializationContext ctxt) {
            JsonNode node = ctxt.readTree(p);
            return GoJson.compact(node.toString());
        }

        @Override
        public String getNullValue(DeserializationContext ctxt) {
            return "null";
        }
    }
}
