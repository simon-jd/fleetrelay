package dev.fleetrelay.core.json;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.Arrays;
import java.util.List;
import tools.jackson.core.JsonGenerator;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.core.ObjectReadContext;
import tools.jackson.core.SerializableString;
import tools.jackson.core.StreamReadConstraints;
import tools.jackson.core.StreamReadFeature;
import tools.jackson.core.TokenStreamLocation;
import tools.jackson.core.io.CharacterEscapes;
import tools.jackson.core.io.IOContext;
import tools.jackson.core.io.SerializedString;
import tools.jackson.core.json.JsonFactory;
import tools.jackson.core.json.JsonFactoryBuilder;
import tools.jackson.core.type.TypeReference;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.MapperFeature;
import tools.jackson.databind.ObjectReader;
import tools.jackson.databind.SerializationContext;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.ValueSerializer;
import tools.jackson.databind.cfg.CoercionAction;
import tools.jackson.databind.cfg.CoercionInputShape;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.module.SimpleModule;
import tools.jackson.databind.type.LogicalType;

/**
 * JSON that matches Go's {@code encoding/json} (v1, {@code !goexperiment.jsonv2}) for the FleetRelay model: struct
 * field order ({@code @JsonPropertyOrder}), {@code time.Time} as RFC 3339 nano with its offset, raw payloads compacted
 * the way {@code json.Marshal} compacts a {@code json.RawMessage}, and Go's HTML string escaping.
 *
 * <p>Three readers, because the Go services do not decode the same way:
 *
 * <ul>
 *   <li>{@link #mapper()} / {@link #read} — {@code json.Unmarshal}: case-insensitive names, unknown fields ignored,
 *       trailing data rejected, no scalar coercion. WebSocket envelopes use this. The gateway unmarshals with
 *       {@code json.Unmarshal}, which accepts the console's {@code sent_at}.
 *   <li>{@link #restReader()} — control-api's {@code Decoder} with {@code DisallowUnknownFields}: unknown fields
 *       fail, trailing data is ignored.
 *   <li>{@link #strictReader()} — the device-sim journal: unknown fields fail, trailing data is rejected, and the
 *       document is limited to {@link #JOURNAL_LIMIT} bytes ({@code io.LimitReader}).
 * </ul>
 */
public final class GoJson {

    /** {@code encoding/json.maxNestingDepth}. Depth 10000 is accepted; 10001 is not. */
    public static final int MAX_NESTING = 10_000;

    /** device-sim journal {@code io.LimitReader} cap, 16 MiB. */
    public static final int JOURNAL_LIMIT = 16 << 20;

    private static final int LINE_SEPARATOR = 0x2028;
    private static final int PARAGRAPH_SEPARATOR = 0x2029;

    private static final JsonMapper MAPPER = build(false, true, 0);
    private static final JsonMapper REST = build(true, false, 0);
    private static final JsonMapper STRICT = build(true, true, JOURNAL_LIMIT);
    private static final TypeReference<List<String>> STRING_LIST = new TypeReference<>() {};

    private GoJson() {}

    /** {@code json.Unmarshal} rules. */
    public static JsonMapper mapper() {
        return MAPPER;
    }

    /** control-api request body reader. */
    public static ObjectReader restReader() {
        return REST.reader();
    }

    /** device-sim journal reader. */
    public static ObjectReader strictReader() {
        return STRICT.reader();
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
        try {
            compactBytes(text.getBytes(StandardCharsets.UTF_8));
            return true;
        } catch (IllegalArgumentException e) {
            return false;
        }
    }

    /**
     * {@code appendCompact(..., escapeHTML=true)}, which is what {@code json.Marshal} applies to a
     * {@code json.RawMessage}. Number spelling, backslash-u escapes and duplicate keys are copied; insignificant
     * whitespace is removed; {@code <}, {@code >}, {@code &}, U+2028 and U+2029 inside strings become
     * {@code \u005cu003c}, {@code \u005cu003e}, {@code \u005cu0026}, {@code \u005cu2028} and {@code \u005cu2029}.
     * Invalid JSON throws.
     */
    public static String compact(String raw) {
        if (raw == null) {
            throw new IllegalArgumentException("invalid JSON");
        }
        return new String(compactBytes(raw.getBytes(StandardCharsets.UTF_8)), StandardCharsets.UTF_8);
    }

    /** Byte-level {@link #compact(String)} for inputs that are not valid Unicode. */
    static byte[] compactBytes(byte[] src) {
        if (src == null) {
            throw new IllegalArgumentException("invalid JSON");
        }
        Scanner scan = new Scanner();
        ByteArrayOutputStream out = new ByteArrayOutputStream(src.length);
        for (int i = 0; i < src.length; i++) {
            int b = src[i] & 0xff;
            if (b == '<' || b == '>' || b == '&') {
                appendU(out, b);
                scan.step(b);
                scan.requireOk();
                continue;
            }
            if (b == 0xE2 && i + 2 < src.length && src[i + 1] == (byte) 0x80 && (src[i + 2] & ~1) == (byte) 0xA8) {
                appendU(out, src[i + 2] == (byte) 0xA8 ? LINE_SEPARATOR : PARAGRAPH_SEPARATOR);
                for (int k = 0; k < 3; k++) {
                    scan.step(src[i + k] & 0xff);
                    scan.requireOk();
                }
                i += 2;
                continue;
            }
            int op = scan.step(b);
            scan.requireOk();
            if (op < Scanner.SCAN_SKIP_SPACE) {
                out.write(b);
            }
        }
        scan.eof();
        scan.requireOk();
        return out.toByteArray();
    }

    private static void appendU(ByteArrayOutputStream out, int cp) {
        out.write('\\');
        out.write('u');
        String hex = String.format("%04x", cp);
        out.write(hex.charAt(0));
        out.write(hex.charAt(1));
        out.write(hex.charAt(2));
        out.write(hex.charAt(3));
    }

    private static JsonMapper build(boolean unknownFail, boolean trailingFail, int byteLimit) {
        // byteLimit is io.LimitReader, not maxDocumentLength. A file longer than the cap is still
        // accepted when the bytes inside the cap are one value plus whitespace. maxDocumentLength
        // would reject that file before parsing. 0 means the reader is not capped (unmarshal, REST).
        StreamReadConstraints limits = StreamReadConstraints.builder()
                .maxNestingDepth(MAX_NESTING)
                .maxNumberLength(10_000)
                .maxStringLength(Math.max(byteLimit, 32 << 20))
                .build();
        JsonFactory factory = new SourceFactory(JsonFactory.builder()
                .streamReadConstraints(limits)
                .enable(StreamReadFeature.INCLUDE_SOURCE_IN_LOCATION)
                .characterEscapes(new GoEscapes()), byteLimit);
        SimpleModule module = new SimpleModule("go-compat");
        module.addSerializer(GoTime.Value.class, new GoValueSerializer());
        module.addDeserializer(GoTime.Value.class, new GoValueDeserializer());
        module.addSerializer(Instant.class, new InstantSerializer());
        module.addDeserializer(Instant.class, new InstantDeserializer());
        JsonMapper.Builder builder = JsonMapper.builder(factory)
                .addModule(module)
                .disable(DeserializationFeature.FAIL_ON_NULL_FOR_PRIMITIVES)
                .disable(DeserializationFeature.ACCEPT_FLOAT_AS_INT)
                .disable(MapperFeature.ALLOW_COERCION_OF_SCALARS)
                .enable(MapperFeature.ACCEPT_CASE_INSENSITIVE_PROPERTIES)
                .withCoercionConfig(LogicalType.Integer, cfg -> {
                    cfg.setCoercion(CoercionInputShape.String, CoercionAction.Fail);
                    cfg.setCoercion(CoercionInputShape.Float, CoercionAction.Fail);
                    cfg.setCoercion(CoercionInputShape.Boolean, CoercionAction.Fail);
                })
                .withCoercionConfig(LogicalType.Textual, cfg -> {
                    cfg.setCoercion(CoercionInputShape.Integer, CoercionAction.Fail);
                    cfg.setCoercion(CoercionInputShape.Float, CoercionAction.Fail);
                    cfg.setCoercion(CoercionInputShape.Boolean, CoercionAction.Fail);
                });
        if (unknownFail) {
            builder = builder.enable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES);
        } else {
            builder = builder.disable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES);
        }
        if (trailingFail) {
            builder = builder.enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
        } else {
            builder = builder.disable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
        }
        return builder.build();
    }

    private static final class GoValueSerializer extends ValueSerializer<GoTime.Value> {
        @Override
        public void serialize(GoTime.Value value, JsonGenerator gen, SerializationContext ctxt) {
            gen.writeString(GoTime.format(value));
        }
    }

    /**
     * {@code time.Time.UnmarshalJSON} parses the raw quoted text. It does not unescape, so a JSON string whose
     * offset is {@code \u002b} is rejected. {@link JsonParser#getValueAsString()} would turn that into {@code +}.
     */
    private static final class GoValueDeserializer extends ValueDeserializer<GoTime.Value> {
        @Override
        public GoTime.Value deserialize(JsonParser p, DeserializationContext ctxt) {
            if (p.currentToken() == JsonToken.VALUE_NULL) {
                return GoTime.ZERO;
            }
            if (p.currentToken() != JsonToken.VALUE_STRING) {
                return (GoTime.Value) ctxt.handleUnexpectedToken(GoTime.Value.class, p);
            }
            TokenStreamLocation start = p.currentTokenLocation();
            p.finishToken();
            String raw = RawJson.slice(start, p.currentLocation());
            if (raw.length() < 2 || raw.charAt(0) != '"' || raw.charAt(raw.length() - 1) != '"') {
                return (GoTime.Value) ctxt.handleWeirdStringValue(
                        GoTime.Value.class, raw, "timestamp is not a JSON string");
            }
            String text = raw.substring(1, raw.length() - 1);
            try {
                return GoTime.parse(text);
            } catch (RuntimeException e) {
                return (GoTime.Value) ctxt.handleWeirdStringValue(GoTime.Value.class, text, e.getMessage());
            }
        }
    }

    /**
     * Parser factory whose content reference is a {@link String}, {@code char[]}, or {@code byte[]}, so
     * {@link RawJson#slice} can copy the original token. Input streams and readers are buffered first.
     * A positive {@code byteLimit} keeps only the first that many bytes, matching {@code io.LimitReader}.
     */
    private static final class SourceFactory extends JsonFactory {
        private final int byteLimit;

        SourceFactory(JsonFactoryBuilder builder, int byteLimit) {
            super(builder);
            this.byteLimit = byteLimit;
        }

        @Override
        public JsonParser createParser(ObjectReadContext readCtxt, String content) {
            if (byteLimit > 0) {
                byte[] utf8 = content.getBytes(StandardCharsets.UTF_8);
                if (utf8.length > byteLimit) {
                    return createParser(readCtxt, utf8, 0, byteLimit);
                }
            }
            // Always the char[] path. Above 32 KiB the stock factory wraps a StringReader, and slice cannot
            // see that source. The content reference stays the original String, so char offsets still match.
            int strLen = content.length();
            IOContext ioCtxt = _createContext(_createContentReference(content), true);
            try {
                char[] buf = ioCtxt.allocTokenBuffer(strLen);
                content.getChars(0, strLen, buf, 0);
                return _createParser(readCtxt, ioCtxt, buf, 0, strLen, true);
            } catch (RuntimeException e) {
                _releaseOnFailedConstruction(ioCtxt, e);
                throw e;
            }
        }

        @Override
        public JsonParser createParser(ObjectReadContext readCtxt, byte[] data, int offset, int len) {
            if (byteLimit > 0 && len > byteLimit) {
                len = byteLimit;
            }
            return super.createParser(readCtxt, data, offset, len);
        }

        @Override
        public JsonParser createParser(ObjectReadContext readCtxt, char[] content, int offset, int len) {
            return createParser(readCtxt, new String(content, offset, len));
        }

        @Override
        public JsonParser createParser(ObjectReadContext readCtxt, InputStream in) {
            try {
                byte[] data = readCapped(in);
                return createParser(readCtxt, data, 0, data.length);
            } catch (IOException e) {
                throw _wrapIOFailure(e);
            }
        }

        @Override
        public JsonParser createParser(ObjectReadContext readCtxt, Reader r) {
            try {
                if (byteLimit <= 0) {
                    return createParser(readCtxt, readFully(r));
                }
                // Consumed up to and including the code point that crosses the cap, and no further.
                // An unpaired surrogate encodes exactly as String.getBytes(UTF_8) encodes it.
                byte[] utf8 = CappedUtf8.encode(r, byteLimit);
                return createParser(readCtxt, utf8, 0, utf8.length);
            } catch (IOException e) {
                throw _wrapIOFailure(e);
            }
        }

        @Override
        public JsonParser createParser(ObjectReadContext readCtxt, File f) {
            try (InputStream in = new FileInputStream(f)) {
                byte[] data = readCapped(in);
                return createParser(readCtxt, data, 0, data.length);
            } catch (IOException e) {
                throw _wrapIOFailure(e);
            }
        }

        @Override
        public JsonParser createParser(ObjectReadContext readCtxt, Path p) {
            try (InputStream in = Files.newInputStream(p)) {
                byte[] data = readCapped(in);
                return createParser(readCtxt, data, 0, data.length);
            } catch (IOException e) {
                throw _wrapIOFailure(e);
            }
        }

        /** Does not close {@code in}. A positive cap stops after that many bytes; the rest stays unread. */
        private byte[] readCapped(InputStream in) throws IOException {
            if (byteLimit <= 0) {
                return in.readAllBytes();
            }
            byte[] buf = new byte[byteLimit];
            int n = 0;
            while (n < byteLimit) {
                int r = in.read(buf, n, byteLimit - n);
                if (r < 0) {
                    break;
                }
                n += r;
            }
            if (n == buf.length) {
                return buf;
            }
            return Arrays.copyOf(buf, n);
        }

        /** Does not close {@code r}. */
        private static String readFully(Reader r) throws IOException {
            StringBuilder sb = new StringBuilder();
            char[] tmp = new char[8192];
            int n;
            while ((n = r.read(tmp)) >= 0) {
                if (n > 0) {
                    sb.append(tmp, 0, n);
                }
            }
            return sb.toString();
        }

    }

    /** An {@link Instant} has no offset of its own; format it the way pgx's UTC scan formats, with {@code Z}. */
    private static final class InstantSerializer extends ValueSerializer<Instant> {
        @Override
        public void serialize(Instant value, JsonGenerator gen, SerializationContext ctxt) {
            gen.writeString(GoTime.format(GoTime.utc(value)));
        }
    }

    private static final class InstantDeserializer extends ValueDeserializer<Instant> {
        @Override
        public Instant deserialize(JsonParser p, DeserializationContext ctxt) {
            String text = p.getValueAsString();
            try {
                return GoTime.parse(text).toInstant();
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

    /**
     * Iterative port of {@code encoding/json/scanner.go}. One {@code step} call per input byte, so a document nested
     * to {@link #MAX_NESTING} does not use the JVM stack.
     */
    private static final class Scanner {
        static final int SCAN_SKIP_SPACE = 9;

        private static final int BEGIN_VALUE = 0;
        private static final int BEGIN_VALUE_OR_EMPTY = 1;
        private static final int BEGIN_STRING_OR_EMPTY = 2;
        private static final int BEGIN_STRING = 3;
        private static final int END_VALUE = 4;
        private static final int END_TOP = 5;
        private static final int IN_STRING = 6;
        private static final int IN_STRING_ESC = 7;
        private static final int IN_STRING_U = 8;
        private static final int IN_STRING_U1 = 9;
        private static final int IN_STRING_U2 = 10;
        private static final int IN_STRING_U3 = 11;
        private static final int NEG = 12;
        private static final int D0 = 13;
        private static final int D1 = 14;
        private static final int DOT = 15;
        private static final int DOT0 = 16;
        private static final int EXP = 17;
        private static final int EXP_SIGN = 18;
        private static final int EXP0 = 19;
        private static final int T = 20;
        private static final int TR = 21;
        private static final int TRU = 22;
        private static final int F = 23;
        private static final int FA = 24;
        private static final int FAL = 25;
        private static final int FALS = 26;
        private static final int N = 27;
        private static final int NU = 28;
        private static final int NUL = 29;
        private static final int ERROR = 30;

        private static final int PARSE_OBJECT_KEY = 0;
        private static final int PARSE_OBJECT_VALUE = 1;
        private static final int PARSE_ARRAY_VALUE = 2;

        private int state = BEGIN_VALUE;
        private final int[] parseState = new int[MAX_NESTING + 1];
        private int parseLen;
        private boolean endTop;
        private String error;

        int step(int c) {
            return switch (state) {
                case BEGIN_VALUE -> beginValue(c);
                case BEGIN_VALUE_OR_EMPTY -> beginValueOrEmpty(c);
                case BEGIN_STRING_OR_EMPTY -> beginStringOrEmpty(c);
                case BEGIN_STRING -> beginString(c);
                case END_VALUE -> endValue(c);
                case END_TOP -> endTop(c);
                case IN_STRING -> inString(c);
                case IN_STRING_ESC -> inStringEsc(c);
                case IN_STRING_U -> inStringU(c, IN_STRING_U1);
                case IN_STRING_U1 -> inStringU(c, IN_STRING_U2);
                case IN_STRING_U2 -> inStringU(c, IN_STRING_U3);
                case IN_STRING_U3 -> inStringU(c, IN_STRING);
                case NEG -> neg(c);
                case D0 -> digit0(c);
                case D1 -> digit1(c);
                case DOT -> dot(c);
                case DOT0 -> dot0(c);
                case EXP -> exp(c);
                case EXP_SIGN -> expSign(c);
                case EXP0 -> exp0(c);
                case T -> literal(c, 'r', TR, "in literal true (expecting 'r')");
                case TR -> literal(c, 'u', TRU, "in literal true (expecting 'u')");
                case TRU -> literalEnd(c, 'e', "in literal true (expecting 'e')");
                case F -> literal(c, 'a', FA, "in literal false (expecting 'a')");
                case FA -> literal(c, 'l', FAL, "in literal false (expecting 'l')");
                case FAL -> literal(c, 's', FALS, "in literal false (expecting 's')");
                case FALS -> literalEnd(c, 'e', "in literal false (expecting 'e')");
                case N -> literal(c, 'u', NU, "in literal null (expecting 'u')");
                case NU -> literal(c, 'l', NUL, "in literal null (expecting 'l')");
                case NUL -> literalEnd(c, 'l', "in literal null (expecting 'l')");
                default -> SCAN_SKIP_SPACE + 2;
            };
        }

        void eof() {
            if (error != null || endTop) {
                return;
            }
            step(' ');
            if (endTop || error != null) {
                return;
            }
            error = "unexpected end of JSON input";
        }

        void requireOk() {
            if (error != null) {
                throw new IllegalArgumentException(error);
            }
        }

        private int beginValueOrEmpty(int c) {
            if (isSpace(c)) {
                return SCAN_SKIP_SPACE;
            }
            if (c == ']') {
                return endValue(c);
            }
            return beginValue(c);
        }

        private int beginValue(int c) {
            if (isSpace(c)) {
                return SCAN_SKIP_SPACE;
            }
            switch (c) {
                case '{':
                    state = BEGIN_STRING_OR_EMPTY;
                    return push(c, PARSE_OBJECT_KEY);
                case '[':
                    state = BEGIN_VALUE_OR_EMPTY;
                    return push(c, PARSE_ARRAY_VALUE);
                case '"':
                    state = IN_STRING;
                    return 1;
                case '-':
                    state = NEG;
                    return 1;
                case '0':
                    state = D0;
                    return 1;
                case 't':
                    state = T;
                    return 1;
                case 'f':
                    state = F;
                    return 1;
                case 'n':
                    state = N;
                    return 1;
                default:
                    if (c >= '1' && c <= '9') {
                        state = D1;
                        return 1;
                    }
                    return fail(c, "looking for beginning of value");
            }
        }

        private int beginStringOrEmpty(int c) {
            if (isSpace(c)) {
                return SCAN_SKIP_SPACE;
            }
            if (c == '}') {
                parseState[parseLen - 1] = PARSE_OBJECT_VALUE;
                return endValue(c);
            }
            return beginString(c);
        }

        private int beginString(int c) {
            if (isSpace(c)) {
                return SCAN_SKIP_SPACE;
            }
            if (c == '"') {
                state = IN_STRING;
                return 1;
            }
            return fail(c, "looking for beginning of object key string");
        }

        private int endValue(int c) {
            if (parseLen == 0) {
                state = END_TOP;
                endTop = true;
                return endTop(c);
            }
            if (isSpace(c)) {
                state = END_VALUE;
                return SCAN_SKIP_SPACE;
            }
            switch (parseState[parseLen - 1]) {
                case PARSE_OBJECT_KEY:
                    if (c == ':') {
                        parseState[parseLen - 1] = PARSE_OBJECT_VALUE;
                        state = BEGIN_VALUE;
                        return 3;
                    }
                    return fail(c, "after object key");
                case PARSE_OBJECT_VALUE:
                    if (c == ',') {
                        parseState[parseLen - 1] = PARSE_OBJECT_KEY;
                        state = BEGIN_STRING;
                        return 4;
                    }
                    if (c == '}') {
                        pop();
                        return 5;
                    }
                    return fail(c, "after object key:value pair");
                case PARSE_ARRAY_VALUE:
                    if (c == ',') {
                        state = BEGIN_VALUE;
                        return 7;
                    }
                    if (c == ']') {
                        pop();
                        return 8;
                    }
                    return fail(c, "after array element");
                default:
                    return fail(c, "");
            }
        }

        private int endTop(int c) {
            if (!isSpace(c)) {
                fail(c, "after top-level value");
            }
            return SCAN_SKIP_SPACE + 1;
        }

        private int inString(int c) {
            if (c == '"') {
                state = END_VALUE;
                return 0;
            }
            if (c == '\\') {
                state = IN_STRING_ESC;
                return 0;
            }
            if (c < 0x20) {
                return fail(c, "in string literal");
            }
            return 0;
        }

        private int inStringEsc(int c) {
            switch (c) {
                case 'b', 'f', 'n', 'r', 't', '\\', '/', '"':
                    state = IN_STRING;
                    return 0;
                case 'u':
                    state = IN_STRING_U;
                    return 0;
                default:
                    return fail(c, "in string escape code");
            }
        }

        private int inStringU(int c, int next) {
            boolean hex = (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
            if (!hex) {
                return fail(c, "in \\u hexadecimal character escape");
            }
            state = next;
            return 0;
        }

        private int neg(int c) {
            if (c == '0') {
                state = D0;
                return 0;
            }
            if (c >= '1' && c <= '9') {
                state = D1;
                return 0;
            }
            return fail(c, "in numeric literal");
        }

        private int digit1(int c) {
            if (c >= '0' && c <= '9') {
                state = D1;
                return 0;
            }
            return digit0(c);
        }

        private int digit0(int c) {
            if (c == '.') {
                state = DOT;
                return 0;
            }
            if (c == 'e' || c == 'E') {
                state = EXP;
                return 0;
            }
            return endValue(c);
        }

        private int dot(int c) {
            if (c >= '0' && c <= '9') {
                state = DOT0;
                return 0;
            }
            return fail(c, "after decimal point in numeric literal");
        }

        private int dot0(int c) {
            if (c >= '0' && c <= '9') {
                return 0;
            }
            if (c == 'e' || c == 'E') {
                state = EXP;
                return 0;
            }
            return endValue(c);
        }

        private int exp(int c) {
            if (c == '+' || c == '-') {
                state = EXP_SIGN;
                return 0;
            }
            return expSign(c);
        }

        private int expSign(int c) {
            if (c >= '0' && c <= '9') {
                state = EXP0;
                return 0;
            }
            return fail(c, "in exponent of numeric literal");
        }

        private int exp0(int c) {
            if (c >= '0' && c <= '9') {
                return 0;
            }
            return endValue(c);
        }

        private int literal(int c, int expect, int next, String context) {
            if (c == expect) {
                state = next;
                return 0;
            }
            return fail(c, context);
        }

        private int literalEnd(int c, int expect, String context) {
            if (c == expect) {
                state = END_VALUE;
                return 0;
            }
            return fail(c, context);
        }

        private int push(int c, int kind) {
            parseState[parseLen++] = kind;
            if (parseLen <= MAX_NESTING) {
                return 2;
            }
            return fail(c, "exceeded max depth");
        }

        private void pop() {
            parseLen--;
            if (parseLen == 0) {
                state = END_TOP;
                endTop = true;
            } else {
                state = END_VALUE;
            }
        }

        private int fail(int c, String context) {
            state = ERROR;
            error = "invalid character '" + (char) c + "' " + context;
            return SCAN_SKIP_SPACE + 2;
        }

        private static boolean isSpace(int c) {
            return c == ' ' || c == '\t' || c == '\n' || c == '\r';
        }
    }
}
