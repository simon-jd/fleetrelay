package dev.fleetrelay.gateway.ws;

import java.nio.charset.StandardCharsets;
import java.util.Arrays;

/**
 * {@code json.Unmarshal(b, &msg)} for the gateway's {@code envelope} struct (main.go:295-301), byte for byte.
 *
 * <p>A syntax error leaves every field at its zero value. Otherwise the top-level object's members are applied in
 * order: an exact or case-folded key match ({@link #foldMatches}) assigns the field; JSON {@code null} is a no-op for
 * the scalar fields; a value of the wrong type is a sticky error (Go {@code saveError}) and decoding continues, so a
 * later duplicate still assigns. {@code payload} keeps the raw value span, last occurrence wins, including the
 * literal {@code null}. Callers pass sanitized bytes (see {@link GoUtf8#sanitize}).
 */
final class EnvelopeDecoder {

    private EnvelopeDecoder() {}

    /** Decoded envelope. {@code payload} is null when absent. */
    record Envelope(boolean err, long schemaVersion, String messageId, String type, String deviceId, byte[] payload) {

        boolean valid() {
            return !err && schemaVersion == 1;
        }
    }

    static Envelope decode(byte[] b) {
        if (!GoScanner.checkValid(b)) {
            return new Envelope(true, 0, "", "", "", null);
        }
        int end = b.length;
        int i = GoScanner.skipWs(b, 0, end);
        if (b[i] != '{') {
            // null is a no-op on a struct; any other non-object is a type error. Both are invalid envelopes.
            return new Envelope(b[i] != 'n', 0, "", "", "", null);
        }
        boolean err = false;
        long sv = 0;
        String messageId = "";
        String type = "";
        String deviceId = "";
        byte[] payload = null;
        i = GoScanner.skipWs(b, i + 1, end);
        if (b[i] == '}') {
            return new Envelope(false, 0, "", "", "", null);
        }
        while (true) {
            int keyEnd = GoScanner.stringEnd(b, i, end);
            byte[] key = GoScanner.unquote(b, i, keyEnd);
            i = GoScanner.skipWs(b, keyEnd, end);
            i = GoScanner.skipWs(b, i + 1, end); // past ':'
            int valueStart = i;
            int valueEnd = GoScanner.valueEnd(b, i, end);
            int c = b[valueStart];
            if (foldMatches(key, "schema_version")) {
                if (c == 'n') {
                    // no-op
                } else if (c == '-' || (c >= '0' && c <= '9')) {
                    Long parsed = parseInt64(b, valueStart, valueEnd);
                    if (parsed == null) {
                        err = true;
                    } else {
                        sv = parsed;
                    }
                } else {
                    err = true;
                }
            } else if (foldMatches(key, "message_id")) {
                String s = stringValue(b, valueStart, valueEnd);
                if (s != null) {
                    messageId = s;
                } else if (c != 'n') {
                    err = true;
                }
            } else if (foldMatches(key, "type")) {
                String s = stringValue(b, valueStart, valueEnd);
                if (s != null) {
                    type = s;
                } else if (c != 'n') {
                    err = true;
                }
            } else if (foldMatches(key, "device_id")) {
                String s = stringValue(b, valueStart, valueEnd);
                if (s != null) {
                    deviceId = s;
                } else if (c != 'n') {
                    err = true;
                }
            } else if (foldMatches(key, "payload")) {
                payload = Arrays.copyOfRange(b, valueStart, valueEnd);
            }
            i = GoScanner.skipWs(b, valueEnd, end);
            if (b[i] == '}') {
                break;
            }
            i = GoScanner.skipWs(b, i + 1, end); // past ','
        }
        return new Envelope(err, sv, messageId, type, deviceId, payload);
    }

    /** The unquoted string at a string token, or null when the value is not a string. */
    static String stringValue(byte[] b, int start, int end) {
        if (b[start] != '"') {
            return null;
        }
        return new String(GoScanner.unquote(b, start, end), StandardCharsets.UTF_8);
    }

    /** {@code strconv.ParseInt(lit, 10, 64)}; null on syntax error or overflow. */
    static Long parseInt64(byte[] b, int start, int end) {
        int i = start;
        boolean negative = false;
        if (b[i] == '-') {
            negative = true;
            i++;
        }
        if (i >= end) {
            return null;
        }
        long v = 0;
        for (; i < end; i++) {
            int d = b[i] - '0';
            if (d < 0 || d > 9) {
                return null;
            }
            // accumulate as a negative number to cover Long.MIN_VALUE
            if (v < (Long.MIN_VALUE + d) / 10) {
                return null;
            }
            v = v * 10 - d;
        }
        if (!negative) {
            if (v == Long.MIN_VALUE) {
                return null;
            }
            v = -v;
        }
        return v;
    }

    /**
     * Go field matching: an exact match, or equal after {@code foldName}. For ASCII targets this is ASCII
     * case-insensitive comparison rune by rune, where U+017F also matches {@code s} and U+212A also matches
     * {@code k}; no other non-ASCII rune folds onto ASCII.
     */
    static boolean foldMatches(byte[] key, String target) {
        int i = 0;
        int t = 0;
        int n = target.length();
        while (i < key.length) {
            if (t >= n) {
                return false;
            }
            char want = Character.toUpperCase(target.charAt(t));
            int c = key[i] & 0xFF;
            if (c < 0x80) {
                int up = (c >= 'a' && c <= 'z') ? c - 32 : c;
                if (up != want) {
                    return false;
                }
                i++;
            } else {
                int size = GoUtf8.runeSize(key, i, key.length);
                if (size == 0) {
                    return false;
                }
                int cp = GoUtf8.decode(key, i, size);
                if (!((cp == 0x17F && want == 'S') || (cp == 0x212A && want == 'K'))) {
                    return false;
                }
                i += size;
            }
            t++;
        }
        return t == n;
    }
}
