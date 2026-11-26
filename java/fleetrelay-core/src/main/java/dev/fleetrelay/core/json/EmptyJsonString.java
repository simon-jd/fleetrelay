package dev.fleetrelay.core.json;

import tools.jackson.core.JsonGenerator;
import tools.jackson.databind.SerializationContext;
import tools.jackson.databind.ValueSerializer;

/**
 * Writes JSON {@code null} as {@code ""}. Go's zero {@code string} fields (command status, delivery policy) marshal
 * that way; the Java fields stay null so no empty enum constant is invented.
 */
public final class EmptyJsonString extends ValueSerializer<Object> {

    @Override
    public void serialize(Object value, JsonGenerator gen, SerializationContext ctxt) {
        gen.writeString("");
    }
}
