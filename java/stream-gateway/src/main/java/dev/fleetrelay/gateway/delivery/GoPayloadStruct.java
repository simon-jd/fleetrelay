package dev.fleetrelay.gateway.delivery;

import com.google.protobuf.ListValue;
import com.google.protobuf.NullValue;
import com.google.protobuf.Struct;
import com.google.protobuf.Value;
import java.math.BigInteger;
import java.util.ArrayDeque;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.core.ObjectReadContext;
import tools.jackson.core.StreamReadConstraints;
import tools.jackson.core.TokenStreamFactory;
import tools.jackson.core.json.JsonFactory;

/**
 * {@code json.Unmarshal} into {@code map[string]any} and {@code structpb.NewStruct}, the conversion
 * {@code routeMessage} applies to a command payload (cmd/stream-gateway/main.go:273-275).
 *
 * <p>The number text is read as written and converted the way {@code strconv.ParseFloat} does it
 * ({@code encoding/json} {@code convertNumber}), path for path: the exact and Eisel-Lemire fast paths first, then
 * the 800-digit decimal, whose decimal point past 310 is out of range and before -330 is a signed zero. No
 * significant digits is a signed zero, and any range error is a null at that key.
 * Invalid JSON, JSON {@code null}, and any non-object leave the map empty, so the Struct is empty. A range error
 * does not drop the other keys. An escaped surrogate that is not the first half of an escaped pair becomes U+FFFD
 * in keys and strings, as {@code encoding/json}'s {@code unquote} does.
 *
 * <p>The walk keeps its own stack, so a payload nested up to {@code encoding/json}'s limit does not use the JVM
 * stack.
 */
final class GoPayloadStruct {

    /** {@code encoding/json} nesting limit: depth 10_000 is accepted, 10_001 is not. */
    static final int MAX_NESTING = 10_000;

    /** Digits kept by {@code strconv}'s decimal before the sticky bit, {@code len(decimal.d)}. */
    private static final int MAX_DIGITS = 800;

    /** {@code readFloat}'s {@code maxMantDigits}: 10^19 fits in a uint64. */
    private static final int MANTISSA_DIGITS = 19;

    /** {@code float64MantBits}. */
    private static final int MANT_BITS = 52;

    /** {@code float64pow10}: the powers of ten a float64 holds exactly. */
    private static final double[] EXACT_POW10 = {
        1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9,
        1e10, 1e11, 1e12, 1e13, 1e14, 1e15, 1e16, 1e17, 1e18, 1e19,
        1e20, 1e21, 1e22,
    };

    /** {@code pow10Min} and {@code pow10Max} of {@code internal/strconv/pow10tab.go}. */
    private static final int POW10_MIN = -348;
    private static final int POW10_MAX = 347;

    /**
     * {@code pow10Tab}, built the way {@code pow10gen.go} builds it: 10^e scaled by a power of two into
     * [2^127, 2^128) and truncated to an integer, split into high and low 64 bits.
     */
    private static final long[] POW10_HI = new long[POW10_MAX - POW10_MIN + 1];
    private static final long[] POW10_LO = new long[POW10_MAX - POW10_MIN + 1];

    static {
        for (int e = POW10_MIN; e <= POW10_MAX; e++) {
            BigInteger scaled;
            if (e >= 0) {
                BigInteger power = BigInteger.TEN.pow(e);
                int shift = 128 - power.bitLength();
                scaled = shift >= 0 ? power.shiftLeft(shift) : power.shiftRight(-shift);
            } else {
                // 10^-e lies strictly between two powers of two, so the quotient has exactly 128 bits.
                BigInteger power = BigInteger.TEN.pow(-e);
                scaled = BigInteger.ONE.shiftLeft(127 + power.bitLength()).divide(power);
            }
            POW10_HI[e - POW10_MIN] = scaled.shiftRight(64).longValue();
            POW10_LO[e - POW10_MIN] = scaled.longValue();
        }
    }

    private static final Value NULL = Value.newBuilder().setNullValue(NullValue.NULL_VALUE).build();

    private static final JsonFactory JSON = JsonFactory.builder()
            .streamReadConstraints(StreamReadConstraints.builder()
                    .maxNestingDepth(MAX_NESTING)
                    .maxNumberLength(Integer.MAX_VALUE)
                    .maxStringLength(Integer.MAX_VALUE)
                    .maxNameLength(Integer.MAX_VALUE)
                    .build())
            .disable(TokenStreamFactory.Feature.CHARSET_DETECTION)
            .build();

    private GoPayloadStruct() {}

    static Struct convert(String json) {
        try (JsonParser parser = JSON.createParser(ObjectReadContext.empty(), goEscapes(json))) {
            if (parser.nextToken() != JsonToken.START_OBJECT) {
                return Struct.getDefaultInstance();
            }
            Struct struct = readStruct(parser);
            if (parser.nextToken() != null) {
                return Struct.getDefaultInstance();
            }
            return struct;
        } catch (RuntimeException invalid) {
            return Struct.getDefaultInstance();
        }
    }

    /** One open object or array. {@code key} is the member whose value is being read. */
    private static final class Frame {
        final Struct.Builder struct;
        final ListValue.Builder list;
        String key;

        Frame(Struct.Builder struct, ListValue.Builder list) {
            this.struct = struct;
            this.list = list;
        }

        void add(Value value) {
            if (struct != null) {
                struct.putFields(key, value);
            } else {
                list.addValues(value);
            }
        }

        Value value() {
            return struct != null
                    ? Value.newBuilder().setStructValue(struct).build()
                    : Value.newBuilder().setListValue(list).build();
        }
    }

    /** Current token is {@code START_OBJECT}. Returns on the matching {@code END_OBJECT}. */
    private static Struct readStruct(JsonParser parser) {
        ArrayDeque<Frame> open = new ArrayDeque<>();
        Frame top = new Frame(Struct.newBuilder(), null);
        while (true) {
            JsonToken token = parser.nextToken();
            if (token == JsonToken.END_OBJECT || token == JsonToken.END_ARRAY) {
                if (open.isEmpty()) {
                    return top.struct.build();
                }
                Value done = top.value();
                top = open.pop();
                top.add(done);
                continue;
            }
            if (top.struct != null) {
                if (token != JsonToken.PROPERTY_NAME) {
                    throw new IllegalArgumentException("unexpected JSON token " + token);
                }
                top.key = parser.currentName();
                token = parser.nextToken();
            }
            if (token == JsonToken.START_OBJECT) {
                open.push(top);
                top = new Frame(Struct.newBuilder(), null);
            } else if (token == JsonToken.START_ARRAY) {
                open.push(top);
                top = new Frame(null, ListValue.newBuilder());
            } else {
                top.add(scalar(parser, token));
            }
        }
    }

    private static Value scalar(JsonParser parser, JsonToken token) {
        if (token == JsonToken.VALUE_NULL) {
            return NULL;
        }
        if (token == JsonToken.VALUE_TRUE) {
            return Value.newBuilder().setBoolValue(true).build();
        }
        if (token == JsonToken.VALUE_FALSE) {
            return Value.newBuilder().setBoolValue(false).build();
        }
        if (token == JsonToken.VALUE_STRING) {
            return Value.newBuilder().setStringValue(parser.getString()).build();
        }
        if (token == JsonToken.VALUE_NUMBER_INT || token == JsonToken.VALUE_NUMBER_FLOAT) {
            return number(parser.getString());
        }
        throw new IllegalArgumentException("unexpected JSON token " + token);
    }

    /**
     * {@code unquote}'s surrogate rule, applied to the escapes in the text before Jackson reads it. A backslash-u
     * escape of a high surrogate followed by an escape of a low surrogate is a pair and stays. Any other escaped
     * surrogate becomes the escape of U+FFFD, as {@code utf16.DecodeRune} gives (decode.go unquoteBytes). Jackson
     * would keep such an escape as a lone char in a string and reject it in a key. Other escapes, including an
     * escaped backslash, are copied as they are. A backslash outside a string is invalid JSON either way.
     */
    static String goEscapes(String json) {
        StringBuilder out = null;
        int copied = 0;
        int n = json.length();
        for (int i = 0; i < n; i++) {
            if (json.charAt(i) != '\\') {
                continue;
            }
            int unit = escapedUnit(json, i);
            if (unit < 0) {
                i++;
                continue;
            }
            if (Character.isSurrogate((char) unit)) {
                int next = escapedUnit(json, i + 6);
                if (Character.isHighSurrogate((char) unit) && next >= 0 && Character.isLowSurrogate((char) next)) {
                    i += 11;
                    continue;
                }
                if (out == null) {
                    out = new StringBuilder(n);
                }
                out.append(json, copied, i).append("\\uFFFD");
                copied = i + 6;
            }
            i += 5;
        }
        return out == null ? json : out.append(json, copied, n).toString();
    }

    /** The code unit of the backslash-u escape at {@code at}, or -1 when there is none ({@code getu4}). */
    private static int escapedUnit(String text, int at) {
        if (at + 6 > text.length() || text.charAt(at) != '\\' || text.charAt(at + 1) != 'u') {
            return -1;
        }
        int unit = 0;
        for (int k = at + 2; k < at + 6; k++) {
            char c = text.charAt(k);
            int digit;
            if (c >= '0' && c <= '9') {
                digit = c - '0';
            } else if (c >= 'a' && c <= 'f') {
                digit = c - 'a' + 10;
            } else if (c >= 'A' && c <= 'F') {
                digit = c - 'A' + 10;
            } else {
                return -1;
            }
            unit = unit * 16 + digit;
        }
        return unit;
    }

    /**
     * {@code strconv.ParseFloat(literal, 64)}. A range error is {@code null} (the key is still set).
     * Underflow and an all-zero literal keep the sign bit.
     */
    private static Value number(String literal) {
        Double value = parseFloat(literal);
        if (value == null) {
            return NULL;
        }
        return Value.newBuilder().setNumberValue(value).build();
    }

    /**
     * {@code atof64} of Go 1.26.8 ({@code internal/strconv/atof.go}) for a JSON number: {@code readFloat}, then
     * {@code atof64exact} when no digit was dropped, then {@code eiselLemire64} (confirmed with the next mantissa
     * when digits were dropped), and only when those cannot decide, the capped decimal of {@link #decimalFloat}.
     * The order matters: the fast paths count every digit, the slow path does not, so for a literal with more than
     * {@link #MAX_DIGITS} integer digits the result depends on which path Go takes. {@code null} is a syntax or
     * range error.
     */
    static Double parseFloat(String literal) {
        // readFloat: 19 significant digits in the mantissa, every digit counted for the decimal point.
        int n = literal.length();
        int i = 0;
        boolean neg = false;
        if (i < n && (literal.charAt(i) == '-' || literal.charAt(i) == '+')) {
            neg = literal.charAt(i) == '-';
            i++;
        }
        long mantissa = 0;
        boolean trunc = false;
        boolean sawDot = false;
        boolean sawDigits = false;
        int nd = 0;
        int ndMant = 0;
        int dp = 0;
        for (; i < n; i++) {
            char c = literal.charAt(i);
            if (c == '.') {
                if (sawDot) {
                    break;
                }
                sawDot = true;
                dp = nd;
                continue;
            }
            if (c >= '0' && c <= '9') {
                sawDigits = true;
                if (c == '0' && nd == 0) {
                    dp--;
                    continue;
                }
                nd++;
                if (ndMant < MANTISSA_DIGITS) {
                    mantissa = mantissa * 10 + (c - '0');
                    ndMant++;
                } else if (c != '0') {
                    trunc = true;
                }
                continue;
            }
            break;
        }
        if (!sawDigits) {
            return null;
        }
        if (!sawDot) {
            dp = nd;
        }
        if (i < n && (literal.charAt(i) == 'e' || literal.charAt(i) == 'E')) {
            i++;
            if (i >= n) {
                return null;
            }
            int sign = 1;
            char mark = literal.charAt(i);
            if (mark == '+' || mark == '-') {
                if (mark == '-') {
                    sign = -1;
                }
                i++;
            }
            if (i >= n || literal.charAt(i) < '0' || literal.charAt(i) > '9') {
                return null;
            }
            int e = 0;
            for (; i < n; i++) {
                char c = literal.charAt(i);
                if (c < '0' || c > '9') {
                    break;
                }
                if (e < 10_000) {
                    e = e * 10 + (c - '0');
                }
            }
            dp += e * sign;
        }
        if (i != n) {
            return null;
        }
        int exp = mantissa != 0 ? dp - ndMant : 0;
        if (!trunc) {
            Double exact = atof64exact(mantissa, exp, neg);
            if (exact != null) {
                return exact;
            }
        }
        Double fast = eiselLemire64(mantissa, exp, neg);
        if (fast != null) {
            if (!trunc) {
                return fast;
            }
            // Digits were dropped: the value lies between mantissa and mantissa+1 at this exponent.
            Double up = eiselLemire64(mantissa + 1, exp, neg);
            if (up != null && up.doubleValue() == fast.doubleValue()) {
                return fast;
            }
        }
        return decimalFloat(literal);
    }

    /** {@code atof64exact}: one correctly rounded float64 operation on an exact integer and power of ten. */
    private static Double atof64exact(long mantissa, int exp, boolean neg) {
        if ((mantissa >>> MANT_BITS) != 0) {
            return null;
        }
        double f = (double) mantissa;
        if (neg) {
            f = -f;
        }
        if (exp == 0) {
            return f;
        }
        if (exp > 0 && exp <= 15 + 22) {
            if (exp > 22) {
                f *= EXACT_POW10[exp - 22];
                exp = 22;
            }
            if (f > 1e15 || f < -1e15) {
                return null;
            }
            return f * EXACT_POW10[exp];
        }
        if (exp < 0 && exp >= -22) {
            return f / EXACT_POW10[-exp];
        }
        return null;
    }

    /**
     * {@code eiselLemire64} ({@code internal/strconv/atofeisel.go}). {@code man} is unsigned. {@code null} is Go's
     * {@code ok == false}: the exponent is outside the table, the product cannot decide the rounding, or the result
     * is subnormal, infinite or NaN.
     */
    static Double eiselLemire64(long man, int exp10, boolean neg) {
        if (man == 0) {
            return neg ? -0.0 : 0.0;
        }
        if (exp10 < POW10_MIN || exp10 > POW10_MAX) {
            return null;
        }
        long powHi = POW10_HI[exp10 - POW10_MIN];
        long powLo = POW10_LO[exp10 - POW10_MIN];
        // pow10: 1 + mulLog2_10(e), an arithmetic shift as in Go.
        int exp2 = 1 + ((exp10 * 108853) >> 15);

        int clz = Long.numberOfLeadingZeros(man);
        man <<= clz;
        // uint64(exp2+63-float64Bias) - uint64(clz), kept as the same 64-bit pattern.
        long retExp2 = (long) (exp2 + 63 + 1023) - clz;

        long xHi = Math.unsignedMultiplyHigh(man, powHi);
        long xLo = man * powHi;

        if ((xHi & 0x1FF) == 0x1FF && Long.compareUnsigned(xLo + man, man) < 0) {
            long yHi = Math.unsignedMultiplyHigh(man, powLo);
            long yLo = man * powLo;
            long mergedHi = xHi;
            long mergedLo = xLo + yHi;
            if (Long.compareUnsigned(mergedLo, xLo) < 0) {
                mergedHi++;
            }
            if ((mergedHi & 0x1FF) == 0x1FF && mergedLo + 1 == 0 && Long.compareUnsigned(yLo + man, man) < 0) {
                return null;
            }
            xHi = mergedHi;
            xLo = mergedLo;
        }

        long msb = xHi >>> 63;
        long retMantissa = xHi >>> (int) (msb + 9);
        retExp2 -= 1 ^ msb;

        if (xLo == 0 && (xHi & 0x1FF) == 0 && (retMantissa & 3) == 1) {
            return null;
        }

        retMantissa += retMantissa & 1;
        retMantissa >>>= 1;
        if ((retMantissa >>> 53) > 0) {
            retMantissa >>>= 1;
            retExp2 += 1;
        }
        if (Long.compareUnsigned(retExp2 - 1, 0x7FF - 1) >= 0) {
            return null;
        }
        long retBits = (retExp2 << MANT_BITS) | (retMantissa & ((1L << MANT_BITS) - 1));
        if (neg) {
            retBits |= 0x8000_0000_0000_0000L;
        }
        return Double.longBitsToDouble(retBits);
    }

    /**
     * Go's slow path, {@code decimal.set} and {@code floatBits}. The decimal keeps {@link #MAX_DIGITS} digits and
     * takes its decimal point from that capped count, so a literal with more integer digits than that is read as if
     * the digits past the cap were not there. This is Go's value whenever {@link #parseFloat} gets here. The kept
     * digits plus a sticky 1 are rounded once by {@link Double#parseDouble}, as {@code floatBits} rounds the
     * truncated decimal.
     */
    private static Double decimalFloat(String literal) {
        int n = literal.length();
        int i = 0;
        boolean neg = false;
        if (i < n && (literal.charAt(i) == '-' || literal.charAt(i) == '+')) {
            neg = literal.charAt(i) == '-';
            i++;
        }
        boolean sawDot = false;
        boolean sawDigit = false;
        int point = 0;
        int digits = 0;
        boolean sticky = false;
        StringBuilder significant = new StringBuilder(Math.min(n, MAX_DIGITS + 1));
        for (; i < n; i++) {
            char c = literal.charAt(i);
            if (c == '.') {
                if (sawDot) {
                    return null;
                }
                sawDot = true;
                point = digits;
                continue;
            }
            if (c >= '0' && c <= '9') {
                sawDigit = true;
                if (c == '0' && digits == 0) {
                    point--;
                    continue;
                }
                if (digits < MAX_DIGITS) {
                    significant.append(c);
                    digits++;
                } else if (c != '0') {
                    sticky = true;
                }
                continue;
            }
            break;
        }
        if (!sawDigit) {
            return null;
        }
        if (!sawDot) {
            point = digits;
        }
        if (i < n && (literal.charAt(i) == 'e' || literal.charAt(i) == 'E')) {
            i++;
            if (i >= n) {
                return null;
            }
            int sign = 1;
            char mark = literal.charAt(i);
            if (mark == '+' || mark == '-') {
                if (mark == '-') {
                    sign = -1;
                }
                i++;
            }
            if (i >= n || literal.charAt(i) < '0' || literal.charAt(i) > '9') {
                return null;
            }
            int exponent = 0;
            for (; i < n; i++) {
                char c = literal.charAt(i);
                if (c < '0' || c > '9') {
                    break;
                }
                if (exponent < 10_000) {
                    exponent = exponent * 10 + (c - '0');
                }
            }
            point += exponent * sign;
        }
        if (i != n) {
            return null;
        }
        if (digits == 0) {
            return neg ? -0.0 : 0.0;
        }
        if (point > 310) {
            return null;
        }
        if (point < -330) {
            return neg ? -0.0 : 0.0;
        }
        if (sticky) {
            significant.append('1');
            digits++;
        }
        int exp = point - digits;
        StringBuilder text = new StringBuilder(significant.length() + 16);
        if (neg) {
            text.append('-');
        }
        text.append(significant);
        if (exp != 0) {
            text.append('e');
            text.append(exp);
        }
        double value;
        try {
            value = Double.parseDouble(text.toString());
        } catch (NumberFormatException rejected) {
            return null;
        }
        if (!Double.isFinite(value)) {
            return null;
        }
        return value;
    }
}
