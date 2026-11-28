package dev.fleetrelay.gateway.ws;

import java.io.ByteArrayOutputStream;
import java.math.BigDecimal;
import java.math.RoundingMode;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Gateway-local port of Go's {@code withDevice} (main.go:307-316): {@code json.Unmarshal} into
 * {@code map[string]any}, set {@code device_id}, {@code json.Marshal}. Objects become maps (duplicate keys: last
 * wins), numbers become float64, strings are unquoted the Go way. Output keys are sorted by unsigned UTF-8 bytes,
 * floats use encoding/json's layout and strings use HTML-safe escaping. Parsing and encoding are iterative.
 */
final class GoMapJson {

    /** JSON {@code null} inside a decoded tree. */
    static final Object NULL = new Object() {
        @Override
        public String toString() {
            return "null";
        }
    };

    /** {@code withDevice} failed: Go returns an error, or panics on a {@code null} payload (F28). */
    static final class DeviceIdRequired extends Exception {
        DeviceIdRequired(String detail) {
            super(detail, null, false, false);
        }
    }

    private static final char[] HEX = "0123456789abcdef".toCharArray();

    private GoMapJson() {}

    static byte[] withDevice(byte[] payload, String deviceId) throws DeviceIdRequired {
        Map<String, Object> map;
        if (payload == null || payload.length == 0) {
            map = new LinkedHashMap<>();
        } else {
            if (!GoScanner.checkValid(payload)) {
                throw new DeviceIdRequired("invalid JSON");
            }
            Object tree = parse(payload);
            if (tree == NULL) {
                throw new DeviceIdRequired("nil map (Go panics)");
            }
            if (!(tree instanceof Map)) {
                throw new DeviceIdRequired("not an object");
            }
            @SuppressWarnings("unchecked")
            Map<String, Object> m = (Map<String, Object>) tree;
            map = m;
        }
        map.put("device_id", deviceId);
        return encode(map);
    }

    /** Parse valid JSON into a tree. Throws {@link DeviceIdRequired} when a number overflows float64. */
    static Object parse(byte[] b) throws DeviceIdRequired {
        int end = b.length;
        ArrayDeque<Object> containers = new ArrayDeque<>();
        ArrayDeque<String> keys = new ArrayDeque<>();
        boolean rangeError = false;
        boolean expectKey = false;
        Object root = null;
        int i = GoScanner.skipWs(b, 0, end);
        while (i < end) {
            int c = b[i];
            Object value;
            boolean opened = false;
            if (c == ',') {
                expectKey = containers.peek() instanceof Map;
                i++;
                continue;
            }
            if (c == ':' || GoScanner.isSpace(c)) {
                i++;
                continue;
            }
            if (c == '}' || c == ']') {
                // The container was attached to its parent when it was opened.
                Object done = containers.pop();
                i++;
                if (containers.isEmpty()) {
                    root = done;
                    break;
                }
                continue;
            }
            if (c == '{' || c == '[') {
                value = c == '{' ? new LinkedHashMap<String, Object>() : new ArrayList<Object>();
                opened = true;
                i++;
            } else if (c == '"') {
                int e = GoScanner.stringEnd(b, i, end);
                String s = new String(GoScanner.unquote(b, i, e), StandardCharsets.UTF_8);
                i = e;
                if (expectKey) {
                    keys.push(s);
                    expectKey = false;
                    continue;
                }
                value = s;
            } else if (c == 't') {
                value = Boolean.TRUE;
                i += 4;
            } else if (c == 'f') {
                value = Boolean.FALSE;
                i += 5;
            } else if (c == 'n') {
                value = NULL;
                i += 4;
            } else {
                int e = GoScanner.numberEnd(b, i, end);
                double d = Double.parseDouble(new String(b, i, e - i, StandardCharsets.US_ASCII));
                if (Double.isInfinite(d)) {
                    rangeError = true;
                }
                value = d;
                i = e;
            }
            if (containers.isEmpty()) {
                if (opened) {
                    containers.push(value);
                    expectKey = value instanceof Map;
                    continue;
                }
                root = value;
                break;
            }
            attach(containers.peek(), keys, value);
            if (opened) {
                containers.push(value);
                expectKey = value instanceof Map;
            }
        }
        if (rangeError) {
            throw new DeviceIdRequired("number out of range");
        }
        return root;
    }

    @SuppressWarnings("unchecked")
    private static void attach(Object container, ArrayDeque<String> keys, Object value) {
        if (container instanceof Map) {
            ((Map<String, Object>) container).put(keys.pop(), value);
        } else {
            ((List<Object>) container).add(value);
        }
    }

    /** {@code json.Marshal} of a decoded tree (maps with sorted keys). */
    static byte[] encode(Object root) {
        ByteArrayOutputStream out = new ByteArrayOutputStream(256);
        ArrayDeque<Frame> stack = new ArrayDeque<>();
        Object pending = root;
        while (true) {
            if (pending != null) {
                Object v = pending;
                pending = null;
                if (v instanceof Map<?, ?> map) {
                    out.write('{');
                    List<Map.Entry<byte[], Object>> entries = new ArrayList<>(map.size());
                    for (Map.Entry<?, ?> e : map.entrySet()) {
                        entries.add(Map.entry(((String) e.getKey()).getBytes(StandardCharsets.UTF_8), e.getValue()));
                    }
                    entries.sort((x, y) -> Arrays.compareUnsigned(x.getKey(), y.getKey()));
                    stack.push(new Frame(true, entries.iterator()));
                } else if (v instanceof List<?> list) {
                    out.write('[');
                    stack.push(new Frame(false, list.iterator()));
                } else {
                    writeScalar(out, v);
                }
            }
            Frame top = stack.peek();
            if (top == null) {
                return out.toByteArray();
            }
            if (top.it.hasNext()) {
                if (top.count++ > 0) {
                    out.write(',');
                }
                Object next = top.it.next();
                if (top.object) {
                    @SuppressWarnings("unchecked")
                    Map.Entry<byte[], Object> e = (Map.Entry<byte[], Object>) next;
                    writeString(out, e.getKey());
                    out.write(':');
                    pending = e.getValue();
                } else {
                    pending = next;
                }
            } else {
                out.write(top.object ? '}' : ']');
                stack.pop();
            }
        }
    }

    private static final class Frame {
        final boolean object;
        final Iterator<?> it;
        int count;

        Frame(boolean object, Iterator<?> it) {
            this.object = object;
            this.it = it;
        }
    }

    private static void writeScalar(ByteArrayOutputStream out, Object v) {
        if (v == NULL) {
            out.writeBytes("null".getBytes(StandardCharsets.US_ASCII));
        } else if (v instanceof Boolean bool) {
            out.writeBytes(bool.toString().getBytes(StandardCharsets.US_ASCII));
        } else if (v instanceof Double d) {
            out.writeBytes(formatFloat(d).getBytes(StandardCharsets.US_ASCII));
        } else {
            writeString(out, ((String) v).getBytes(StandardCharsets.UTF_8));
        }
    }

    /** Go {@code appendString(..., escapeHTML=true)} on UTF-8 bytes. */
    static void writeString(ByteArrayOutputStream out, byte[] s) {
        out.write('"');
        int i = 0;
        int start = 0;
        while (i < s.length) {
            int b = s[i] & 0xFF;
            if (b < 0x80) {
                if (b >= 0x20 && b != '"' && b != '\\' && b != '<' && b != '>' && b != '&') {
                    i++;
                    continue;
                }
                out.write(s, start, i - start);
                switch (b) {
                    case '\\', '"' -> {
                        out.write('\\');
                        out.write(b);
                    }
                    case '\b' -> {
                        out.write('\\');
                        out.write('b');
                    }
                    case '\f' -> {
                        out.write('\\');
                        out.write('f');
                    }
                    case '\n' -> {
                        out.write('\\');
                        out.write('n');
                    }
                    case '\r' -> {
                        out.write('\\');
                        out.write('r');
                    }
                    case '\t' -> {
                        out.write('\\');
                        out.write('t');
                    }
                    default -> {
                        out.write('\\');
                        out.write('u');
                        out.write('0');
                        out.write('0');
                        out.write(HEX[b >> 4]);
                        out.write(HEX[b & 0xF]);
                    }
                }
                i++;
                start = i;
                continue;
            }
            int n = GoUtf8.runeSize(s, i, s.length);
            if (n == 0) {
                out.write(s, start, i - start);
                out.writeBytes("\\ufffd".getBytes(StandardCharsets.US_ASCII));
                i++;
                start = i;
                continue;
            }
            int cp = GoUtf8.decode(s, i, n);
            if (cp == 0x2028 || cp == 0x2029) {
                out.write(s, start, i - start);
                out.writeBytes(("\\u202" + HEX[cp & 0xF]).getBytes(StandardCharsets.US_ASCII));
                i += n;
                start = i;
                continue;
            }
            i += n;
        }
        out.write(s, start, s.length - start);
        out.write('"');
    }

    /** encoding/json {@code floatEncoder} for float64. */
    static String formatFloat(double f) {
        if (f == 0) {
            return (Double.doubleToRawLongBits(f) < 0) ? "-0" : "0";
        }
        double abs = Math.abs(f);
        boolean exp = abs < 1e-6 || abs >= 1e21;
        String[] de = shortest(abs);
        String digits = de[0];
        int pointExp = Integer.parseInt(de[1]); // value = 0.digits * 10^pointExp
        StringBuilder b = new StringBuilder(32);
        if (f < 0) {
            b.append('-');
        }
        if (!exp) {
            if (pointExp <= 0) {
                b.append("0.");
                b.append("0".repeat(-pointExp));
                b.append(digits);
            } else if (pointExp >= digits.length()) {
                b.append(digits);
                b.append("0".repeat(pointExp - digits.length()));
            } else {
                b.append(digits, 0, pointExp);
                b.append('.');
                b.append(digits, pointExp, digits.length());
            }
            return b.toString();
        }
        b.append(digits.charAt(0));
        if (digits.length() > 1) {
            b.append('.');
            b.append(digits, 1, digits.length());
        }
        int e = pointExp - 1;
        b.append('e');
        b.append(e < 0 ? '-' : '+');
        int ae = Math.abs(e);
        // strconv writes at least two exponent digits; encoding/json trims e-07 to e-7 (negative only).
        if (ae < 10 && e >= 0) {
            b.append('0');
        }
        b.append(ae);
        return b.toString();
    }

    /**
     * Shortest decimal that round-trips, closest to the value: {digits, pointExp} with value = 0.digits * 10^exp.
     * The JDK picks a 2-digit result when a 1-digit one exists but is farther away; Go picks the 1-digit one.
     */
    static String[] shortest(double abs) {
        BigDecimal jdk = new BigDecimal(Double.toString(abs)).stripTrailingZeros();
        String digits = jdk.unscaledValue().toString();
        int pointExp = digits.length() - jdk.scale();
        if (digits.length() == 2) {
            BigDecimal exact = new BigDecimal(abs);
            BigDecimal best = null;
            for (RoundingMode mode : new RoundingMode[] {RoundingMode.FLOOR, RoundingMode.CEILING}) {
                BigDecimal one = exact.round(new java.math.MathContext(1, mode));
                if (one.signum() > 0 && one.doubleValue() == abs) {
                    if (best == null
                            || one.subtract(exact).abs().compareTo(best.subtract(exact).abs()) < 0) {
                        best = one;
                    }
                }
            }
            if (best != null) {
                BigDecimal s = best.stripTrailingZeros();
                digits = s.unscaledValue().toString();
                pointExp = digits.length() - s.scale();
            }
        }
        return new String[] {digits, Integer.toString(pointExp)};
    }
}
