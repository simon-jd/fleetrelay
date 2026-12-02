package dev.fleetrelay.core.json;

import java.util.AbstractList;
import java.util.Arrays;
import java.util.List;
import java.util.RandomAccess;
import tools.jackson.core.JacksonException;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.DeserializationConfig;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.type.LogicalType;

/**
 * A Go {@code []string} as {@code encoding/json} decodes into it ({@code decode.go} {@code array}): the visible
 * elements plus Go's backing array. Decoding an array into an existing slice writes element {@code i} into slot
 * {@code i} of the existing backing array, so a JSON {@code null} element keeps whatever that slot already held, and a
 * slot past the end of the backing array starts as {@code ""} (Go grows the array with zero values). A JSON {@code []}
 * makes a new empty slice with an empty backing array; a JSON {@code null} field is a nil slice ({@code null} in Java).
 *
 * <p>The REST reader binds every {@code List<String>} to this type (REST only: the mapper and the journal reader use
 * plain lists). Read-only for callers.
 */
public final class GoStringSlice extends AbstractList<String> implements RandomAccess {

    private String[] backing;
    private int len;

    /** An empty, non-nil slice. */
    public GoStringSlice() {
        this.backing = new String[0];
    }

    private GoStringSlice(String[] backing, int len) {
        this.backing = backing;
        this.len = len;
    }

    /** A slice holding {@code values}, whose backing array is exactly those values. */
    public static GoStringSlice of(List<String> values) {
        String[] b = new String[values.size()];
        for (int i = 0; i < b.length; i++) {
            String v = values.get(i);
            b[i] = v == null ? "" : v;
        }
        return new GoStringSlice(b, b.length);
    }

    @Override
    public String get(int index) {
        if (index < 0 || index >= len) {
            throw new IndexOutOfBoundsException("index " + index + " out of length " + len);
        }
        return backing[index];
    }

    @Override
    public int size() {
        return len;
    }

    /** Number of slots in the backing array (tests). */
    int backingLength() {
        return backing.length;
    }

    /** Element {@code i} of the array being decoded: grows the backing array with {@code ""} when needed. */
    private void ensureSlot(int i) {
        if (i >= backing.length) {
            int n = Math.max(i + 1, backing.length * 2);
            String[] b = Arrays.copyOf(backing, n);
            Arrays.fill(b, backing.length, n, "");
            backing = b;
        }
    }

    /**
     * Binds a JSON array of strings with Go's rules. Any element that is not a string or {@code null} (a nested
     * array, an object, a number or a boolean) is a type error, as Go's {@code literalStore} and {@code array}
     * report; so is any value other than an array.
     */
    public static final class Deserializer extends ValueDeserializer<List<String>> {

        @Override
        public List<String> deserialize(JsonParser p, DeserializationContext ctxt) throws JacksonException {
            return decode(p, ctxt, null);
        }

        @Override
        public List<String> deserialize(JsonParser p, DeserializationContext ctxt, List<String> intoValue)
                throws JacksonException {
            GoStringSlice into = intoValue instanceof GoStringSlice s ? s
                    : intoValue == null ? null : of(intoValue);
            return decode(p, ctxt, into);
        }

        @SuppressWarnings("unchecked")
        private static List<String> decode(JsonParser p, DeserializationContext ctxt, GoStringSlice into)
                throws JacksonException {
            if (p.currentToken() != JsonToken.START_ARRAY) {
                return (List<String>) ctxt.handleUnexpectedToken(List.class, p);
            }
            GoStringSlice slice = into != null ? into : new GoStringSlice();
            int i = 0;
            for (JsonToken t = p.nextToken(); t != JsonToken.END_ARRAY; t = p.nextToken()) {
                if (t == JsonToken.VALUE_STRING) {
                    slice.ensureSlot(i);
                    slice.backing[i] = p.getString();
                } else if (t == JsonToken.VALUE_NULL) {
                    // Go's literalStore of null into a string is a no-op: the slot keeps its value.
                    slice.ensureSlot(i);
                } else {
                    return (List<String>) ctxt.handleUnexpectedToken(String.class, p);
                }
                i++;
            }
            if (i == 0) {
                // reflect.MakeSlice(v.Type(), 0, 0): a new empty slice, the old backing array is dropped.
                slice.backing = new String[0];
            }
            slice.len = i;
            return slice;
        }

        @Override
        public Boolean supportsUpdate(DeserializationConfig config) {
            return Boolean.TRUE;
        }

        @Override
        public LogicalType logicalType() {
            return LogicalType.Collection;
        }

        @Override
        public Object getEmptyValue(DeserializationContext ctxt) {
            return new GoStringSlice();
        }
    }
}
