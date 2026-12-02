package dev.fleetrelay.core.json;

import com.fasterxml.jackson.annotation.JsonMerge;
import java.io.IOException;
import java.io.Writer;
import java.lang.reflect.Field;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import tools.jackson.core.JacksonException;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.core.SerializableString;
import tools.jackson.core.TokenStreamContext;
import tools.jackson.core.json.JsonReadContext;
import tools.jackson.core.sym.PropertyNameMatcher;
import tools.jackson.core.util.JsonParserDelegate;
import tools.jackson.databind.AnnotationIntrospector;
import tools.jackson.databind.BeanDescription;
import tools.jackson.databind.DeserializationConfig;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.JavaType;
import tools.jackson.databind.PropertyName;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.annotation.JsonDeserialize;
import tools.jackson.databind.cfg.MapperConfig;
import tools.jackson.databind.deser.SettableBeanProperty;
import tools.jackson.databind.deser.ValueDeserializerModifier;
import tools.jackson.databind.deser.bean.BeanDeserializerBase;
import tools.jackson.databind.deser.std.DelegatingDeserializer;
import tools.jackson.databind.introspect.Annotated;
import tools.jackson.databind.introspect.AnnotatedField;
import tools.jackson.databind.introspect.AnnotatedMember;
import tools.jackson.databind.introspect.AnnotatedMethod;
import tools.jackson.databind.introspect.NopAnnotationIntrospector;
import tools.jackson.databind.jsontype.TypeDeserializer;
import tools.jackson.databind.module.SimpleDeserializers;
import tools.jackson.databind.type.CollectionType;

/**
 * Go's struct field matching ({@code encoding/json} {@code decode.go} {@code object}): an exact name match first, then
 * a match under {@code foldName}, where the first declared field wins a fold tie. No locale is involved.
 *
 * <p>Every bean deserializer (POJOs, records, builders) is wrapped in a {@link NamesDeserializer}. On each call it
 * hands its delegate a parser that reports each member name of that object as the bean's canonical property name
 * ({@link Names#canon}); the mappers turn {@code ACCEPT_CASE_INSENSITIVE_PROPERTIES} off, so Jackson then matches the
 * canonical name exactly. A name Go would not match is reported unchanged, so {@code DisallowUnknownFields} still
 * fails on it and error texts carry the name as sent. Names inside nested values are left to the nested bean's own
 * wrapper; map keys and tree keys are never renamed.
 *
 * <p>For the REST reader the wrapper also refuses a non-object token on Jackson's merge path (a repeated struct key
 * whose later value is not an object: Go's {@code UnmarshalTypeError}), and {@code List<String>} binds to
 * {@link GoStringSlice}.
 */
final class GoNames {

    private GoNames() {}

    /**
     * Go's {@code foldName} as far as it can reach an ASCII name: ASCII {@code a-z} upper-cased, U+017F (long s) to
     * {@code S}, U+212A (Kelvin sign) to {@code K}. These are the only non-ASCII runes whose
     * {@code unicode.SimpleFold} orbit holds an ASCII letter; every other rune is left as it is, so it can never fold
     * onto an ASCII name (U+0130 and U+0131 are their own orbits in Go).
     */
    static String fold(String name) {
        StringBuilder sb = null;
        for (int i = 0; i < name.length(); ) {
            int cp = name.codePointAt(i);
            int f = foldRune(cp);
            if (f != cp && sb == null) {
                sb = new StringBuilder(name.length());
                sb.append(name, 0, i);
            }
            if (sb != null) {
                sb.appendCodePoint(f);
            }
            i += Character.charCount(cp);
        }
        return sb == null ? name : sb.toString();
    }

    /** One rune of {@link #fold}: the value Go's {@code foldName} gives it when that value is ASCII, else itself. */
    static int foldRune(int cp) {
        if (cp >= 'a' && cp <= 'z') {
            return cp - ('a' - 'A');
        }
        if (cp == 0x017F) {
            return 'S';
        }
        if (cp == 0x212A) {
            return 'K';
        }
        return cp;
    }

    static boolean isAscii(String s) {
        for (int i = 0; i < s.length(); i++) {
            if (s.charAt(i) >= 0x80) {
                return false;
            }
        }
        return true;
    }

    /** The modifier that wraps bean deserializers. */
    static ValueDeserializerModifier modifier(boolean rest) {
        return new Modifier(rest);
    }

    /**
     * The module's deserializer lookup. For the REST reader it binds a declared {@code List<String>} or
     * {@code Collection<String>} to {@link GoStringSlice}; it is consulted with the declared type, before Jackson maps
     * an abstract collection type to {@code ArrayList}.
     */
    static SimpleDeserializers deserializers(boolean rest) {
        return new Lookup(rest);
    }

    /**
     * Turns on Jackson's merge for exactly the members Go decodes into again on a repeated key: struct-valued members
     * (non-record classes that Jackson binds as beans) and {@code []string}. Scalars get no merge information at all,
     * so their {@code @JsonSetter(nulls = SKIP)} still applies; with {@code defaultMergeable(true)} Jackson 3.1 skips
     * the null settings of every property whose deserializer cannot update ({@code _resolveMergeAndNullSettings}).
     * An explicit {@code @JsonMerge} on a member is left to Jackson.
     */
    static AnnotationIntrospector mergeIntrospector() {
        return new MergeIntrospector();
    }

    private static final class MergeIntrospector extends NopAnnotationIntrospector {
        private static final long serialVersionUID = 1L;

        @Override
        public Boolean findMergeInfo(MapperConfig<?> config, Annotated a) {
            if (a.hasAnnotation(JsonMerge.class) || a.hasAnnotation(JsonDeserialize.class)) {
                return null;
            }
            JavaType type;
            if (a instanceof AnnotatedField f) {
                type = f.getType();
            } else if (a instanceof AnnotatedMethod m && m.getParameterCount() == 1) {
                type = m.getParameterType(0);
            } else if (a instanceof AnnotatedMethod m && m.getParameterCount() == 0) {
                type = m.getType();
            } else {
                return null;
            }
            return mergeable(type) ? Boolean.TRUE : null;
        }

        static boolean mergeable(JavaType type) {
            Class<?> raw = type.getRawClass();
            if (raw == List.class || raw == Collection.class) {
                return type.getContentType() != null && type.getContentType().getRawClass() == String.class;
            }
            return !raw.isPrimitive() && !raw.isEnum() && !raw.isRecord() && !raw.isInterface() && !raw.isArray()
                    && !java.lang.reflect.Modifier.isAbstract(raw.getModifiers())
                    && !raw.getName().startsWith("java.") && !Map.class.isAssignableFrom(raw)
                    && !Collection.class.isAssignableFrom(raw) && raw != GoTime.Value.class;
        }
    }

    private static final class Lookup extends SimpleDeserializers {
        private static final long serialVersionUID = 1L;

        private final boolean rest;

        Lookup(boolean rest) {
            this.rest = rest;
        }

        @Override
        public ValueDeserializer<?> findCollectionDeserializer(CollectionType type, DeserializationConfig config,
                BeanDescription.Supplier beanDescRef, TypeDeserializer elementTypeDeserializer,
                ValueDeserializer<?> elementDeserializer) {
            Class<?> raw = type.getRawClass();
            if (rest && type.getContentType().getRawClass() == String.class && elementDeserializer == null
                    && (raw == List.class || raw == Collection.class || raw == GoStringSlice.class)) {
                return new GoStringSlice.Deserializer();
            }
            return super.findCollectionDeserializer(type, config, beanDescRef, elementTypeDeserializer,
                    elementDeserializer);
        }
    }

    private static final class Modifier extends ValueDeserializerModifier {
        private static final long serialVersionUID = 1L;

        private final boolean rest;

        Modifier(boolean rest) {
            this.rest = rest;
        }

        @Override
        public ValueDeserializer<?> modifyDeserializer(DeserializationConfig config,
                BeanDescription.Supplier beanDescRef, ValueDeserializer<?> deserializer) {
            if (deserializer instanceof BeanDeserializerBase) {
                return new NamesDeserializer(deserializer, rest);
            }
            return deserializer;
        }
    }

    /**
     * The names of one bean: its properties, creator properties and their aliases, and the first of them (declared
     * order) for each folded name.
     */
    static final class Names {
        private final Set<String> exact = new HashSet<>();
        private final Map<String, String> folded = new HashMap<>();

        void add(String name) {
            if (name == null || !exact.add(name)) {
                return;
            }
            // A non-ASCII declared name matches exactly only: no FleetRelay type has one (GoNamesTest pins it).
            if (isAscii(name)) {
                folded.putIfAbsent(fold(name), name);
            }
        }

        /** Go's match for {@code name}: itself when exact, the first declared fold match, else {@code name}. */
        String canon(String name) {
            if (name == null || exact.contains(name)) {
                return name;
            }
            String c = folded.get(fold(name));
            return c == null ? name : c;
        }

        /**
         * Go keeps the first declared field for a folded name. Creator properties (a record's components) come in
         * constructor order; the others in the order their fields are declared, where Jackson's own order would be
         * alphabetical. FleetRelay types have no fold ties (GoNamesTest), so the order only decides constructed
         * cases.
         */
        static Names of(BeanDeserializerBase bean, DeserializationConfig config) {
            Names names = new Names();
            List<SettableBeanProperty> props = new ArrayList<>();
            bean.creatorProperties().forEachRemaining(props::add);
            List<SettableBeanProperty> others = new ArrayList<>();
            bean.properties().forEachRemaining(p -> {
                if (!props.contains(p)) {
                    others.add(p);
                }
            });
            others.sort(Comparator.comparingInt(Names::declarationIndex));
            props.addAll(others);
            for (SettableBeanProperty p : props) {
                names.add(p.getName());
            }
            for (SettableBeanProperty p : props) {
                List<PropertyName> aliases = p.findAliases(config);
                if (aliases != null) {
                    for (PropertyName a : aliases) {
                        names.add(a.getSimpleName());
                    }
                }
            }
            return names;
        }

        /** Index of the property's field among its class's declared fields; properties without a field go last. */
        private static int declarationIndex(SettableBeanProperty p) {
            AnnotatedMember m = p.getMember();
            if (m != null && m.getMember() instanceof Field f) {
                Field[] fields = f.getDeclaringClass().getDeclaredFields();
                for (int i = 0; i < fields.length; i++) {
                    if (fields[i].equals(f)) {
                        return i;
                    }
                }
            }
            return Integer.MAX_VALUE;
        }
    }

    /** Wraps one bean deserializer; see {@link GoNames}. */
    static final class NamesDeserializer extends DelegatingDeserializer {
        private final boolean mergeCheck;
        private volatile Names names;

        NamesDeserializer(ValueDeserializer<?> delegate, boolean mergeCheck) {
            super(delegate);
            this.mergeCheck = mergeCheck;
        }

        @Override
        protected ValueDeserializer<?> newDelegatingInstance(ValueDeserializer<?> newDelegatee) {
            return new NamesDeserializer(newDelegatee, mergeCheck);
        }

        Names names(DeserializationContext ctxt) {
            Names n = names;
            if (n == null) {
                ValueDeserializer<?> d = getDelegatee();
                n = d instanceof BeanDeserializerBase bean ? Names.of(bean, ctxt.getConfig()) : new Names();
                names = n;
            }
            return n;
        }

        private JsonParser wrap(JsonParser p, DeserializationContext ctxt) {
            JsonToken t = p.currentToken();
            if (t != JsonToken.START_OBJECT && t != JsonToken.PROPERTY_NAME) {
                return p;
            }
            NamesParser w = new NamesParser(p, p.streamReadContext().getNestingDepth(), names(ctxt));
            w.fix();
            return w;
        }

        @Override
        public Object deserialize(JsonParser p, DeserializationContext ctxt) throws JacksonException {
            return getDelegatee().deserialize(wrap(p, ctxt), ctxt);
        }

        @SuppressWarnings({"unchecked", "rawtypes"})
        @Override
        public Object deserialize(JsonParser p, DeserializationContext ctxt, Object intoValue) throws JacksonException {
            JsonToken t = p.currentToken();
            if (mergeCheck && t != JsonToken.START_OBJECT && t != JsonToken.PROPERTY_NAME
                    && t != JsonToken.END_OBJECT) {
                // Jackson's bean merge returns the bean unchanged for a non-object token; Go's object decode of a
                // string, array, number or boolean into a struct is an UnmarshalTypeError.
                return ctxt.handleUnexpectedToken(handledType(), p);
            }
            return ((ValueDeserializer) getDelegatee()).deserialize(wrap(p, ctxt), ctxt, intoValue);
        }

        @Override
        public Object deserializeWithType(JsonParser p, DeserializationContext ctxt, TypeDeserializer typeDeserializer)
                throws JacksonException {
            return getDelegatee().deserializeWithType(wrap(p, ctxt), ctxt, typeDeserializer);
        }
    }

    /**
     * Reports the member names of the object at nesting depth {@code depth} as {@link Names#canon} gives them. When
     * the delegate's read context is a {@link JsonReadContext} (the byte parser every GoJson reader uses), the
     * canonical name is also stored there, so the delegate itself and anything that asks the context see it too.
     */
    static final class NamesParser extends JsonParserDelegate {
        private final int depth;
        private final Names names;

        NamesParser(JsonParser delegate, int depth, Names names) {
            super(delegate);
            this.depth = depth;
            this.names = names;
        }

        /** The current token is a member name of the object this wrapper renames for. */
        private boolean here() {
            if (delegate.currentToken() != JsonToken.PROPERTY_NAME) {
                return false;
            }
            TokenStreamContext ctx = delegate.streamReadContext();
            return ctx != null && ctx.getNestingDepth() == depth;
        }

        /** The canonical name when the current token is one of this object's member names, else {@code null}. */
        private String canonHere() {
            if (!here()) {
                return null;
            }
            return names.canon(delegate.currentName());
        }

        void fix() {
            if (!here()) {
                return;
            }
            String name = delegate.currentName();
            String canon = names.canon(name);
            if (canon != null && !canon.equals(name) && delegate.streamReadContext() instanceof JsonReadContext rc) {
                rc.setCurrentName(canon);
            }
        }

        @Override
        public String currentName() {
            String c = canonHere();
            return c != null ? c : delegate.currentName();
        }

        @Override
        public JsonToken nextToken() throws JacksonException {
            JsonToken t = delegate.nextToken();
            fix();
            return t;
        }

        @Override
        public JsonToken nextValue() throws JacksonException {
            JsonToken t = nextToken();
            if (t == JsonToken.PROPERTY_NAME) {
                t = nextToken();
            }
            return t;
        }

        @Override
        public String nextName() throws JacksonException {
            return nextToken() == JsonToken.PROPERTY_NAME ? currentName() : null;
        }

        @Override
        public boolean nextName(SerializableString str) throws JacksonException {
            return nextToken() == JsonToken.PROPERTY_NAME && str.getValue().equals(currentName());
        }

        @Override
        public int nextNameMatch(PropertyNameMatcher matcher) throws JacksonException {
            String name = nextName();
            if (name != null) {
                return matcher.matchName(name);
            }
            return currentToken() == JsonToken.END_OBJECT
                    ? PropertyNameMatcher.MATCH_END_OBJECT : PropertyNameMatcher.MATCH_ODD_TOKEN;
        }

        @Override
        public int currentNameMatch(PropertyNameMatcher matcher) {
            JsonToken t = currentToken();
            if (t == JsonToken.PROPERTY_NAME) {
                return matcher.matchName(currentName());
            }
            return t == JsonToken.END_OBJECT
                    ? PropertyNameMatcher.MATCH_END_OBJECT : PropertyNameMatcher.MATCH_ODD_TOKEN;
        }

        @Override
        public String getString() throws JacksonException {
            String c = canonHere();
            return c != null ? c : delegate.getString();
        }

        @Override
        public boolean hasStringCharacters() {
            return canonHere() == null && delegate.hasStringCharacters();
        }

        @Override
        public char[] getStringCharacters() throws JacksonException {
            String c = canonHere();
            return c != null ? c.toCharArray() : delegate.getStringCharacters();
        }

        @Override
        public int getStringLength() throws JacksonException {
            String c = canonHere();
            return c != null ? c.length() : delegate.getStringLength();
        }

        @Override
        public int getStringOffset() throws JacksonException {
            return canonHere() != null ? 0 : delegate.getStringOffset();
        }

        @Override
        public int getString(Writer writer) throws JacksonException {
            String c = canonHere();
            if (c == null) {
                return delegate.getString(writer);
            }
            try {
                writer.write(c);
            } catch (IOException e) {
                throw tools.jackson.core.exc.JacksonIOException.construct(e);
            }
            return c.length();
        }

        @Override
        public String getValueAsString() throws JacksonException {
            String c = canonHere();
            return c != null ? c : delegate.getValueAsString();
        }

        @Override
        public String getValueAsString(String defaultValue) throws JacksonException {
            String c = canonHere();
            return c != null ? c : delegate.getValueAsString(defaultValue);
        }
    }
}
