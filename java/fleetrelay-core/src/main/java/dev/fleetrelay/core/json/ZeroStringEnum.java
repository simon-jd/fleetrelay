package dev.fleetrelay.core.json;

import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.BeanProperty;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.JavaType;
import tools.jackson.databind.ValueDeserializer;

/**
 * Decodes a Go string enum. The JSON string {@code ""} is the zero value, stored as null so
 * {@link EmptyJsonString} writes it back as {@code ""}. Any other string must be an enum name.
 * Numbers and booleans are rejected; this is not scalar coercion.
 */
public final class ZeroStringEnum extends ValueDeserializer<Object> {

    private final Class<? extends Enum<?>> enumType;

    public ZeroStringEnum() {
        this.enumType = null;
    }

    private ZeroStringEnum(Class<? extends Enum<?>> enumType) {
        this.enumType = enumType;
    }

    @Override
    public ValueDeserializer<?> createContextual(DeserializationContext ctxt, BeanProperty property) {
        JavaType type = property == null ? ctxt.getContextualType() : property.getType();
        if (type == null || !type.getRawClass().isEnum()) {
            return this;
        }
        @SuppressWarnings("unchecked")
        Class<? extends Enum<?>> raw = (Class<? extends Enum<?>>) type.getRawClass();
        return new ZeroStringEnum(raw);
    }

    @Override
    public Object getNullValue(DeserializationContext ctxt) {
        return null;
    }

    @Override
    public Object deserialize(JsonParser p, DeserializationContext ctxt) {
        if (p.currentToken() == JsonToken.VALUE_NULL) {
            return null;
        }
        if (enumType == null || p.currentToken() != JsonToken.VALUE_STRING) {
            Class<?> target = enumType == null ? Enum.class : enumType;
            return ctxt.handleUnexpectedToken(target, p);
        }
        String text = p.getValueAsString();
        if (text.isEmpty()) {
            return null;
        }
        for (Object constant : enumType.getEnumConstants()) {
            if (((Enum<?>) constant).name().equals(text)) {
                return constant;
            }
        }
        return ctxt.handleWeirdStringValue(enumType, text, "not a named constant");
    }
}
