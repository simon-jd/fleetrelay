package dev.fleetrelay.devicesim;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import tools.jackson.core.JsonGenerator;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.SerializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.ValueSerializer;

/**
 * The only reader of the journal's {@code executed} object.
 *
 * <p>The token must be an object (a whole-field {@code null} never reaches here; the binder stores {@code null}). Each
 * value must be an object or {@code null}; an array, number, string or boolean fails without being handed to the bean
 * reader. A {@code null} value is a new zero {@link CachedResult} (Go decodes {@code null} into a zero struct), so
 * validation reports {@code invalid cached result} instead of throwing. Every other value is read into a new
 * {@link CachedResult}, never into an earlier instance. A key repeated inside one object keeps the later value.
 */
final class ExecutedCodec extends ValueDeserializer<Map<String, CachedResult>> {

    @Override
    public Map<String, CachedResult> deserialize(JsonParser p, DeserializationContext ctxt) {
        if (p.currentToken() != JsonToken.START_OBJECT) {
            return ctxt.reportInputMismatch(this,
                    "cannot unmarshal %s into Go struct field journalSnapshot.executed of type map[string]main.cachedResult",
                    p.currentToken());
        }
        Map<String, CachedResult> member = new LinkedHashMap<>();
        JsonToken t;
        while ((t = p.nextToken()) == JsonToken.PROPERTY_NAME) {
            String id = p.currentName();
            JsonToken value = p.nextToken();
            CachedResult entry;
            if (value == JsonToken.VALUE_NULL) {
                entry = new CachedResult();
            } else if (value == JsonToken.START_OBJECT) {
                entry = ctxt.readValue(p, CachedResult.class);
            } else {
                return ctxt.reportInputMismatch(this,
                        "cannot unmarshal %s into Go value of type main.cachedResult", value);
            }
            member.put(id, entry);
        }
        if (t != JsonToken.END_OBJECT) {
            return ctxt.reportInputMismatch(this, "unexpected token %s in executed", t);
        }
        return member;
    }

    /** Go's map key order for {@code map[string]T}: unsigned comparison of the UTF-8 bytes. */
    static List<Map.Entry<String, CachedResult>> sorted(Map<String, CachedResult> map) {
        List<Keyed> keyed = new ArrayList<>(map.size());
        for (Map.Entry<String, CachedResult> e : map.entrySet()) {
            keyed.add(new Keyed(e.getKey().getBytes(StandardCharsets.UTF_8), e));
        }
        keyed.sort((a, b) -> Arrays.compareUnsigned(a.utf8, b.utf8));
        List<Map.Entry<String, CachedResult>> out = new ArrayList<>(keyed.size());
        for (Keyed k : keyed) {
            out.add(k.entry);
        }
        return out;
    }

    private record Keyed(byte[] utf8, Map.Entry<String, CachedResult> entry) {}

    static final class Writer extends ValueSerializer<Map<String, CachedResult>> {
        @Override
        public void serialize(Map<String, CachedResult> value, JsonGenerator gen, SerializationContext ctxt) {
            gen.writeStartObject();
            for (Map.Entry<String, CachedResult> e : sorted(value)) {
                gen.writeName(e.getKey());
                ctxt.writeValue(gen, e.getValue());
            }
            gen.writeEndObject();
        }
    }

    /** Insertion-ordered copy in Go's key order; what the journal writer hands to {@code GoJson.write}. */
    static Map<String, CachedResult> sortedCopy(Map<String, CachedResult> map) {
        Map<String, CachedResult> out = new LinkedHashMap<>();
        for (Map.Entry<String, CachedResult> e : sorted(map)) {
            out.put(e.getKey(), e.getValue());
        }
        return out;
    }
}
