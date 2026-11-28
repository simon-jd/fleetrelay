package dev.fleetrelay.gateway.ws;

import java.io.ByteArrayOutputStream;

/**
 * Port of Go {@code encoding/json} {@code checkValid} and {@code unquoteBytes}. Iterative: depth is bounded by Go's
 * {@code maxNestingDepth} (10000), with no Java recursion. Whitespace is SP, HT, LF and CR only; any byte after the
 * top-level value other than whitespace is an error; there is no length limit on names, numbers or strings. String
 * bytes are not checked for UTF-8 (Go's scanner does not check them either).
 */
final class GoScanner {

    static final int MAX_DEPTH = 10_000;

    private static final byte OBJ = 1;
    private static final byte ARR = 2;

    private GoScanner() {}

    static boolean isSpace(int c) {
        return c == ' ' || c == '\t' || c == '\n' || c == '\r';
    }

    static int skipWs(byte[] b, int i, int end) {
        while (i < end && isSpace(b[i])) {
            i++;
        }
        return i;
    }

    /** {@code checkValid}: exactly one JSON value, optionally surrounded by whitespace. */
    static boolean checkValid(byte[] b) {
        return checkValid(b, 0, b.length);
    }

    static boolean checkValid(byte[] b, int from, int end) {
        byte[] stack = new byte[64];
        int depth = 0;
        int i = skipWs(b, from, end);
        if (i >= end) {
            return false;
        }
        // Parse a value at i.
        value:
        while (true) {
            if (i >= end) {
                return false;
            }
            int c = b[i] & 0xFF;
            if (c == '{' || c == '[') {
                if (depth + 1 > MAX_DEPTH) {
                    return false;
                }
                if (depth == stack.length) {
                    stack = java.util.Arrays.copyOf(stack, stack.length * 2);
                }
                stack[depth++] = c == '{' ? OBJ : ARR;
                i = skipWs(b, i + 1, end);
                if (i >= end) {
                    return false;
                }
                if (c == '{') {
                    if (b[i] == '}') {
                        depth--;
                        i++;
                    } else {
                        i = key(b, i, end);
                        if (i < 0) {
                            return false;
                        }
                        continue value;
                    }
                } else {
                    if (b[i] == ']') {
                        depth--;
                        i++;
                    } else {
                        continue value;
                    }
                }
            } else if (c == '"') {
                i = stringEnd(b, i, end);
                if (i < 0) {
                    return false;
                }
            } else if (c == '-' || (c >= '0' && c <= '9')) {
                i = numberEnd(b, i, end);
                if (i < 0) {
                    return false;
                }
            } else if (c == 't') {
                i = literal(b, i, end, "true");
                if (i < 0) {
                    return false;
                }
            } else if (c == 'f') {
                i = literal(b, i, end, "false");
                if (i < 0) {
                    return false;
                }
            } else if (c == 'n') {
                i = literal(b, i, end, "null");
                if (i < 0) {
                    return false;
                }
            } else {
                return false;
            }
            // After a value.
            while (true) {
                i = skipWs(b, i, end);
                if (depth == 0) {
                    return i == end;
                }
                if (i >= end) {
                    return false;
                }
                int d = b[i];
                if (stack[depth - 1] == OBJ) {
                    if (d == ',') {
                        i = skipWs(b, i + 1, end);
                        i = key(b, i, end);
                        if (i < 0) {
                            return false;
                        }
                        continue value;
                    }
                    if (d == '}') {
                        depth--;
                        i++;
                        continue;
                    }
                    return false;
                }
                if (d == ',') {
                    i = skipWs(b, i + 1, end);
                    continue value;
                }
                if (d == ']') {
                    depth--;
                    i++;
                    continue;
                }
                return false;
            }
        }
    }

    /** Parses {@code "key" ws : ws} and returns the index of the value, or -1. */
    private static int key(byte[] b, int i, int end) {
        if (i >= end || b[i] != '"') {
            return -1;
        }
        i = stringEnd(b, i, end);
        if (i < 0) {
            return -1;
        }
        i = skipWs(b, i, end);
        if (i >= end || b[i] != ':') {
            return -1;
        }
        return skipWs(b, i + 1, end);
    }

    private static int literal(byte[] b, int i, int end, String word) {
        int n = word.length();
        if (i + n > end) {
            return -1;
        }
        for (int k = 0; k < n; k++) {
            if (b[i + k] != word.charAt(k)) {
                return -1;
            }
        }
        return i + n;
    }

    /** Index after the closing quote of the string starting at {@code i}, or -1. */
    static int stringEnd(byte[] b, int i, int end) {
        i++;
        while (i < end) {
            int c = b[i] & 0xFF;
            if (c == '"') {
                return i + 1;
            }
            if (c < 0x20) {
                return -1;
            }
            if (c == '\\') {
                if (i + 1 >= end) {
                    return -1;
                }
                int e = b[i + 1];
                switch (e) {
                    case '"', '\\', '/', 'b', 'f', 'n', 'r', 't' -> i += 2;
                    case 'u' -> {
                        if (i + 6 > end) {
                            return -1;
                        }
                        for (int k = 2; k < 6; k++) {
                            if (hex(b[i + k]) < 0) {
                                return -1;
                            }
                        }
                        i += 6;
                    }
                    default -> {
                        return -1;
                    }
                }
                continue;
            }
            i++;
        }
        return -1;
    }

    /** Index after the number starting at {@code i}, or -1. */
    static int numberEnd(byte[] b, int i, int end) {
        if (b[i] == '-') {
            i++;
            if (i >= end) {
                return -1;
            }
        }
        if (b[i] == '0') {
            i++;
        } else if (b[i] >= '1' && b[i] <= '9') {
            while (i < end && b[i] >= '0' && b[i] <= '9') {
                i++;
            }
        } else {
            return -1;
        }
        if (i < end && b[i] == '.') {
            i++;
            if (i >= end || b[i] < '0' || b[i] > '9') {
                return -1;
            }
            while (i < end && b[i] >= '0' && b[i] <= '9') {
                i++;
            }
        }
        if (i < end && (b[i] == 'e' || b[i] == 'E')) {
            i++;
            if (i < end && (b[i] == '+' || b[i] == '-')) {
                i++;
            }
            if (i >= end || b[i] < '0' || b[i] > '9') {
                return -1;
            }
            while (i < end && b[i] >= '0' && b[i] <= '9') {
                i++;
            }
        }
        return i;
    }

    static int hex(int c) {
        if (c >= '0' && c <= '9') {
            return c - '0';
        }
        if (c >= 'a' && c <= 'f') {
            return c - 'a' + 10;
        }
        if (c >= 'A' && c <= 'F') {
            return c - 'A' + 10;
        }
        return -1;
    }

    /** End of the (valid) value starting at {@code i}. */
    static int valueEnd(byte[] b, int i, int end) {
        int c = b[i];
        if (c == '"') {
            return stringEnd(b, i, end);
        }
        if (c == '{' || c == '[') {
            int depth = 0;
            while (i < end) {
                int d = b[i];
                if (d == '"') {
                    i = stringEnd(b, i, end);
                    continue;
                }
                if (d == '{' || d == '[') {
                    depth++;
                } else if (d == '}' || d == ']') {
                    depth--;
                    if (depth == 0) {
                        return i + 1;
                    }
                }
                i++;
            }
            return end;
        }
        while (i < end) {
            int d = b[i];
            if (d == ',' || d == '}' || d == ']' || isSpace(d)) {
                return i;
            }
            i++;
        }
        return i;
    }

    /**
     * Go {@code unquoteBytes} for the (valid) string token {@code b[start..end)} including quotes. A lone or
     * mismatched surrogate escape becomes U+FFFD; an invalid UTF-8 byte becomes U+FFFD.
     */
    static byte[] unquote(byte[] b, int start, int end) {
        int from = start + 1;
        int to = end - 1;
        boolean simple = true;
        for (int i = from; i < to; i++) {
            int c = b[i] & 0xFF;
            if (c == '\\' || c >= 0x80) {
                simple = false;
                break;
            }
        }
        if (simple) {
            return java.util.Arrays.copyOfRange(b, from, to);
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(to - from);
        int r = from;
        while (r < to) {
            int c = b[r] & 0xFF;
            if (c == '\\') {
                int e = b[r + 1];
                switch (e) {
                    case '"', '\\', '/', '\'' -> {
                        out.write(e);
                        r += 2;
                    }
                    case 'b' -> {
                        out.write('\b');
                        r += 2;
                    }
                    case 'f' -> {
                        out.write('\f');
                        r += 2;
                    }
                    case 'n' -> {
                        out.write('\n');
                        r += 2;
                    }
                    case 'r' -> {
                        out.write('\r');
                        r += 2;
                    }
                    case 't' -> {
                        out.write('\t');
                        r += 2;
                    }
                    default -> { // 'u'
                        int rr = getu4(b, r, to);
                        r += 6;
                        if (rr >= 0xD800 && rr < 0xE000) {
                            int rr1 = getu4(b, r, to);
                            if (rr < 0xDC00 && rr1 >= 0xDC00 && rr1 < 0xE000) {
                                r += 6;
                                GoUtf8.encode(out, 0x10000 + ((rr - 0xD800) << 10) + (rr1 - 0xDC00));
                                break;
                            }
                            rr = 0xFFFD;
                        }
                        GoUtf8.encode(out, rr);
                    }
                }
            } else if (c < 0x80) {
                out.write(c);
                r++;
            } else {
                int n = GoUtf8.runeSize(b, r, to);
                if (n == 0) {
                    out.write(GoUtf8.REPLACEMENT, 0, 3);
                    r++;
                } else {
                    out.write(b, r, n);
                    r += n;
                }
            }
        }
        return out.toByteArray();
    }

    /** Go {@code getu4}: the value of {@code \\uXXXX} at {@code i}, or -1. */
    private static int getu4(byte[] b, int i, int to) {
        if (i + 6 > to || b[i] != '\\' || b[i + 1] != 'u') {
            return -1;
        }
        int v = 0;
        for (int k = 2; k < 6; k++) {
            int h = hex(b[i + k]);
            if (h < 0) {
                return -1;
            }
            v = (v << 4) | h;
        }
        return v;
    }
}
