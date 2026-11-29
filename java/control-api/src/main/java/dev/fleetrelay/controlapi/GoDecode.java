package dev.fleetrelay.controlapi;

import dev.fleetrelay.core.json.GoJson;
import jakarta.servlet.http.HttpServletRequest;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.Iterator;
import tools.jackson.core.JsonParser;
import tools.jackson.databind.DeserializationContext;
import tools.jackson.databind.ObjectReader;
import tools.jackson.databind.ValueDeserializer;
import tools.jackson.databind.deser.DeserializationProblemHandler;
import tools.jackson.databind.deser.SettableBeanProperty;
import tools.jackson.databind.deser.bean.BeanDeserializerBase;

/**
 * {@code decode} in {@code server.go}: {@code http.MaxBytesReader(w, r.Body, 1<<20)} plus one
 * {@code json.Decoder.Decode} with {@code DisallowUnknownFields}.
 *
 * <p>The decoder reads the body the way Go's {@code json.Decoder} does (512 bytes, then {@code cap - len} with
 * {@code cap} growing to {@code 2*cap + 512}) and stops at the end of the first JSON value, so the bytes it consumed
 * and the cap flag match Go's for the unread-body rule in {@link ControlFilter}. The value bytes are then bound with
 * {@link GoJson#restReader()}. Go matches field names with {@code foldName}; Java's case-insensitive matching misses
 * the non-ASCII members of a fold set (U+017F folds to {@code S}), so a problem handler retries unknown names with
 * Go's fold before the reader rejects them.
 */
final class GoDecode {

    static final int MAX_BYTES = 1 << 20;
    static final String CAP_HIT = GoDecode.class.getName() + ".capHit";
    static final String INTERNAL_DECODE = GoDecode.class.getName() + ".internalDecode";

    private static final ObjectReader READER =
            GoJson.restReader().withHandler(new FoldHandler()).with(java.util.Locale.ROOT);

    private GoDecode() {}

    /** Any decode failure: the caller answers 400 {@code invalid request}. */
    static final class InvalidRequest extends Exception {
        InvalidRequest(String message, Throwable cause) {
            super(message, cause, false, false);
        }
    }

    /**
     * Decodes the request body into {@code type}. Returns {@code null} for the JSON literal {@code null}; the caller
     * then uses the zero value, as Go's {@code Decode} into a struct leaves it untouched.
     *
     * @param internalRoute Go's {@code internal} wrapper passes the same {@code *Request}, so {@code decode} replaces
     *     {@code w.req.Body}; {@link ControlFilter} needs that for its {@code Expect} rule
     */
    static <T> T decode(HttpServletRequest request, Class<T> type, boolean internalRoute) throws InvalidRequest {
        if (internalRoute) {
            request.setAttribute(INTERNAL_DECODE, Boolean.TRUE);
        }
        byte[] value;
        try {
            value = firstValue(request);
        } catch (IOException e) {
            throw new InvalidRequest("read: " + e.getMessage(), e);
        }
        requireUtf8(value);
        try {
            // Bound from the decoded text, so Jackson's byte-source encoding detection (UTF-16/32 from zero
            // bytes) never runs; the scanner has already rejected every raw NUL, as Go's does.
            return READER.forType(type).readValue(new String(value, StandardCharsets.UTF_8));
        } catch (RuntimeException e) {
            throw new InvalidRequest(e.getMessage(), e);
        }
    }

    /**
     * Deviation D-20 (AM13 c): the value must be strict UTF-8 (RFC 8259 section 8.1). Invalid bytes, overlong forms,
     * encoded surrogates and code points above U+10FFFF are 400; Go would replace them with U+FFFD in strings and
     * keep them raw in a RawMessage. Jackson's lenient decoding (C0 AF read as '/') never runs.
     */
    static void requireUtf8(byte[] value) throws InvalidRequest {
        try {
            StandardCharsets.UTF_8.newDecoder()
                    .onMalformedInput(CodingErrorAction.REPORT)
                    .onUnmappableCharacter(CodingErrorAction.REPORT)
                    .decode(ByteBuffer.wrap(value));
        } catch (CharacterCodingException e) {
            throw new InvalidRequest("invalid UTF-8", e);
        }
    }

    private static byte[] firstValue(HttpServletRequest request) throws IOException, InvalidRequest {
        if (request.getContentLengthLong() == 0
                || (request.getContentLengthLong() < 0 && request.getHeader("Transfer-Encoding") == null)) {
            // Go's body is http.NoBody (Content-Length 0, or neither Content-Length nor Transfer-Encoding):
            // Decode returns io.EOF without reading, so no 100 Continue is sent.
            throw new InvalidRequest("EOF", null);
        }
        byte[] value = scanFirstValue(request);
        if (request.getContentLengthLong() < 0) {
            seeChunkedEnd(request.getInputStream());
        }
        return value;
    }

    /**
     * Go's chunkedReader returns io.EOF together with the last data when the terminating chunk is already
     * buffered, so the decoder's read marks the body read to its end. Read what is buffered (at most one decoder
     * buffer, never blocking) so the end of a chunked body is seen the same way.
     */
    private static void seeChunkedEnd(java.io.InputStream in) throws IOException {
        byte[] scratch = new byte[512];
        int budget = 512;
        while (budget > 0 && in.available() > 0) {
            int n = in.read(scratch, 0, Math.min(budget, Math.min(scratch.length, in.available())));
            if (n < 0) {
                return;
            }
            budget -= n;
        }
    }

    private static byte[] scanFirstValue(HttpServletRequest request) throws IOException, InvalidRequest {
        Capped in = new Capped(request.getInputStream(), request);
        byte[] buf = new byte[0];
        int len = 0;
        int scanp = 0;
        ValueEnd scan = new ValueEnd();
        for (;;) {
            while (scanp < len) {
                int r = scan.step(buf[scanp] & 0xff);
                if (r == ValueEnd.END_BEFORE) {
                    return Arrays.copyOf(buf, scanp);
                }
                scanp++;
                if (r == ValueEnd.END_AT) {
                    return Arrays.copyOf(buf, scanp);
                }
                if (r == ValueEnd.ERROR) {
                    throw new InvalidRequest("syntax error", null);
                }
            }
            if (in.eof) {
                if (scan.completeAtEof()) {
                    return Arrays.copyOf(buf, len);
                }
                throw new InvalidRequest(scan.started() ? "unexpected EOF" : "EOF", null);
            }
            if (in.tooLarge) {
                throw new InvalidRequest("http: request body too large", null);
            }
            if (buf.length - len < 512) {
                buf = Arrays.copyOf(buf, 2 * buf.length + 512);
            }
            int n = in.read(buf, len, buf.length - len);
            if (n > 0) {
                len += n;
            }
        }
    }

    /** {@code maxBytesReader.Read}, with the server's {@code requestTooLarge} flag kept as a request attribute. */
    private static final class Capped {
        private final InputStream in;
        private final HttpServletRequest request;
        private long remaining = MAX_BYTES;
        boolean eof;
        boolean tooLarge;

        Capped(InputStream in, HttpServletRequest request) {
            this.in = in;
            this.request = request;
        }

        int read(byte[] b, int off, int len) throws IOException {
            if (len - 1 > remaining) {
                len = (int) remaining + 1;
            }
            int n = in.read(b, off, len);
            if (n < 0) {
                eof = true;
                return 0;
            }
            if (n <= remaining) {
                remaining -= n;
                return n;
            }
            n = (int) remaining;
            remaining = 0;
            tooLarge = true;
            request.setAttribute(CAP_HIT, Boolean.TRUE);
            return n;
        }
    }

    /**
     * Go's {@code encoding/json} scanner ({@code scanner.go}) as {@code Decoder.readValue} drives it, one step per
     * input byte. It fails at the byte Go fails at (any byte below 0x20 in a string, NUL anywhere, a bad escape, a
     * misplaced comma, nesting past {@link GoJson#MAX_NESTING}), so the bytes read before the error, which decide the
     * unread-body rule in {@link ControlFilter}, are Go's. Objects and arrays end at their closing bracket; strings,
     * numbers and literals end one byte later (Go's delayed {@code scanEnd}) or at EOF.
     */
    static final class ValueEnd {
        static final int CONTINUE = 0;
        static final int END_AT = 1;
        static final int END_BEFORE = 2;
        static final int ERROR = 3;

        private enum St {
            BEGIN_VALUE, BEGIN_VALUE_OR_EMPTY, BEGIN_STRING_OR_EMPTY, BEGIN_STRING, END_VALUE, END_TOP,
            IN_STRING, IN_STRING_ESC, ESC_U, ESC_U1, ESC_U12, ESC_U123,
            NEG, ONE, ZERO, DOT, DOT0, E, E_SIGN, E0,
            T, TR, TRU, F, FA, FAL, FALS, N, NU, NUL, ERROR
        }

        private static final byte OBJECT_KEY = 0;
        private static final byte OBJECT_VALUE = 1;
        private static final byte ARRAY_VALUE = 2;

        private St step = St.BEGIN_VALUE;
        private byte[] parse = new byte[16];
        private int depth;
        private boolean endTop;
        private boolean started;

        boolean started() {
            return started;
        }

        /** {@code dec.scan.step(&dec.scan, ' ') == scanEnd} at EOF. */
        boolean completeAtEof() {
            return run(' ') == Code.END;
        }

        /** One input byte, as {@code readValue}'s switch sees it. */
        int step(int c) {
            if (c != ' ' && c != '\t' && c != '\r' && c != '\n') {
                started = true;
            }
            Code code = run(c);
            switch (code) {
                case END:
                    return END_BEFORE;
                case END_OBJECT, END_ARRAY:
                    // readValue invents a space: stateEndValue(' ') is scanEnd only for the top-level close.
                    return depth == 0 ? END_AT : CONTINUE;
                case ERROR:
                    return ERROR;
                default:
                    return CONTINUE;
            }
        }

        private enum Code { CONTINUE, BEGIN, END_OBJECT, END_ARRAY, SKIP, END, ERROR }

        private static boolean isSpace(int c) {
            return c == ' ' || c == '\t' || c == '\r' || c == '\n';
        }

        private static boolean isHex(int c) {
            return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') || (c >= 'A' && c <= 'F');
        }

        private Code error() {
            step = St.ERROR;
            return Code.ERROR;
        }

        private Code push(byte state) {
            if (depth == parse.length) {
                parse = Arrays.copyOf(parse, parse.length * 2);
            }
            parse[depth++] = state;
            return depth <= GoJson.MAX_NESTING ? Code.BEGIN : error();
        }

        private void pop() {
            depth--;
            if (depth == 0) {
                step = St.END_TOP;
                endTop = true;
            } else {
                step = St.END_VALUE;
            }
        }

        private Code run(int c) {
            switch (step) {
                case BEGIN_VALUE_OR_EMPTY:
                    if (isSpace(c)) {
                        return Code.SKIP;
                    }
                    if (c == ']') {
                        return endValue(c);
                    }
                    return beginValue(c);
                case BEGIN_VALUE:
                    return beginValue(c);
                case BEGIN_STRING_OR_EMPTY:
                    if (isSpace(c)) {
                        return Code.SKIP;
                    }
                    if (c == '}') {
                        parse[depth - 1] = OBJECT_VALUE;
                        return endValue(c);
                    }
                    return beginString(c);
                case BEGIN_STRING:
                    return beginString(c);
                case END_VALUE:
                    return endValue(c);
                case END_TOP:
                    if (!isSpace(c)) {
                        step = St.ERROR; // complained about on the next call, as Go does
                    }
                    return Code.END;
                case IN_STRING:
                    if (c == '"') {
                        step = St.END_VALUE;
                        return Code.CONTINUE;
                    }
                    if (c == '\\') {
                        step = St.IN_STRING_ESC;
                        return Code.CONTINUE;
                    }
                    if (c < 0x20) {
                        return error();
                    }
                    return Code.CONTINUE;
                case IN_STRING_ESC:
                    switch (c) {
                        case 'b', 'f', 'n', 'r', 't', '\\', '/', '"' -> {
                            step = St.IN_STRING;
                            return Code.CONTINUE;
                        }
                        case 'u' -> {
                            step = St.ESC_U;
                            return Code.CONTINUE;
                        }
                        default -> {
                            return error();
                        }
                    }
                case ESC_U:
                    return hex(c, St.ESC_U1);
                case ESC_U1:
                    return hex(c, St.ESC_U12);
                case ESC_U12:
                    return hex(c, St.ESC_U123);
                case ESC_U123:
                    return hex(c, St.IN_STRING);
                case NEG:
                    if (c == '0') {
                        step = St.ZERO;
                        return Code.CONTINUE;
                    }
                    if (c >= '1' && c <= '9') {
                        step = St.ONE;
                        return Code.CONTINUE;
                    }
                    return error();
                case ONE:
                    if (c >= '0' && c <= '9') {
                        return Code.CONTINUE;
                    }
                    return zero(c);
                case ZERO:
                    return zero(c);
                case DOT:
                    if (c >= '0' && c <= '9') {
                        step = St.DOT0;
                        return Code.CONTINUE;
                    }
                    return error();
                case DOT0:
                    if (c >= '0' && c <= '9') {
                        return Code.CONTINUE;
                    }
                    if (c == 'e' || c == 'E') {
                        step = St.E;
                        return Code.CONTINUE;
                    }
                    return endValue(c);
                case E:
                    if (c == '+' || c == '-') {
                        step = St.E_SIGN;
                        return Code.CONTINUE;
                    }
                    return eSign(c);
                case E_SIGN:
                    return eSign(c);
                case E0:
                    if (c >= '0' && c <= '9') {
                        return Code.CONTINUE;
                    }
                    return endValue(c);
                case T:
                    return literal(c, 'r', St.TR);
                case TR:
                    return literal(c, 'u', St.TRU);
                case TRU:
                    return literal(c, 'e', St.END_VALUE);
                case F:
                    return literal(c, 'a', St.FA);
                case FA:
                    return literal(c, 'l', St.FAL);
                case FAL:
                    return literal(c, 's', St.FALS);
                case FALS:
                    return literal(c, 'e', St.END_VALUE);
                case N:
                    return literal(c, 'u', St.NU);
                case NU:
                    return literal(c, 'l', St.NUL);
                case NUL:
                    return literal(c, 'l', St.END_VALUE);
                default:
                    return Code.ERROR;
            }
        }

        private Code beginValue(int c) {
            if (isSpace(c)) {
                return Code.SKIP;
            }
            switch (c) {
                case '{' -> {
                    step = St.BEGIN_STRING_OR_EMPTY;
                    return push(OBJECT_KEY);
                }
                case '[' -> {
                    step = St.BEGIN_VALUE_OR_EMPTY;
                    return push(ARRAY_VALUE);
                }
                case '"' -> step = St.IN_STRING;
                case '-' -> step = St.NEG;
                case '0' -> step = St.ZERO;
                case 't' -> step = St.T;
                case 'f' -> step = St.F;
                case 'n' -> step = St.N;
                default -> {
                    if (c >= '1' && c <= '9') {
                        step = St.ONE;
                    } else {
                        return error();
                    }
                }
            }
            return Code.BEGIN;
        }

        private Code beginString(int c) {
            if (isSpace(c)) {
                return Code.SKIP;
            }
            if (c == '"') {
                step = St.IN_STRING;
                return Code.BEGIN;
            }
            return error();
        }

        private Code endValue(int c) {
            if (depth == 0) {
                step = St.END_TOP;
                endTop = true;
                return run(c);
            }
            if (isSpace(c)) {
                step = St.END_VALUE;
                return Code.SKIP;
            }
            switch (parse[depth - 1]) {
                case OBJECT_KEY -> {
                    if (c == ':') {
                        parse[depth - 1] = OBJECT_VALUE;
                        step = St.BEGIN_VALUE;
                        return Code.CONTINUE;
                    }
                    return error();
                }
                case OBJECT_VALUE -> {
                    if (c == ',') {
                        parse[depth - 1] = OBJECT_KEY;
                        step = St.BEGIN_STRING;
                        return Code.CONTINUE;
                    }
                    if (c == '}') {
                        pop();
                        return Code.END_OBJECT;
                    }
                    return error();
                }
                default -> {
                    if (c == ',') {
                        step = St.BEGIN_VALUE;
                        return Code.CONTINUE;
                    }
                    if (c == ']') {
                        pop();
                        return Code.END_ARRAY;
                    }
                    return error();
                }
            }
        }

        private Code zero(int c) {
            if (c == '.') {
                step = St.DOT;
                return Code.CONTINUE;
            }
            if (c == 'e' || c == 'E') {
                step = St.E;
                return Code.CONTINUE;
            }
            return endValue(c);
        }

        private Code eSign(int c) {
            if (c >= '0' && c <= '9') {
                step = St.E0;
                return Code.CONTINUE;
            }
            return error();
        }

        private Code hex(int c, St next) {
            if (isHex(c)) {
                step = next;
                return Code.CONTINUE;
            }
            return error();
        }

        private Code literal(int c, int want, St next) {
            if (c == want) {
                step = next;
                return Code.CONTINUE;
            }
            return error();
        }
    }

    /**
     * Go's {@code foldName} as far as it matters for ASCII field names: ASCII letters upper-cased, U+017F (long s)
     * to {@code S} and U+212A (Kelvin) to {@code K}, the only non-ASCII runes whose {@code unicode.SimpleFold}
     * orbit contains an ASCII letter. Every other rune is left unchanged, so it never matches an ASCII name
     * (Go folds U+0130 and U+0131 to themselves).
     */
    static String goFold(String name) {
        StringBuilder sb = new StringBuilder(name.length());
        name.codePoints().forEach(cp -> sb.appendCodePoint(foldRune(cp)));
        return sb.toString();
    }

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

    /** Retries an unknown property with Go's fold before {@code DisallowUnknownFields} rejects it. */
    static final class FoldHandler extends DeserializationProblemHandler {
        @Override
        public boolean handleUnknownProperty(DeserializationContext ctxt, JsonParser p,
                ValueDeserializer<?> deserializer, Object beanOrClass, String propertyName) {
            if (beanOrClass instanceof Class<?> || !(deserializer instanceof BeanDeserializerBase bean)) {
                return false;
            }
            String key = goFold(propertyName);
            Iterator<SettableBeanProperty> it = bean.properties();
            while (it.hasNext()) {
                SettableBeanProperty prop = it.next();
                if (goFold(prop.getName()).equals(key)) {
                    prop.deserializeAndSet(p, ctxt, beanOrClass);
                    return true;
                }
            }
            return false;
        }
    }
}
