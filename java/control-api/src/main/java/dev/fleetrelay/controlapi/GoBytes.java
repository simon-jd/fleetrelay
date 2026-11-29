package dev.fleetrelay.controlapi;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.Map;

/**
 * Go strings are byte strings. This keeps the bytes Go would keep where control-api receives them raw (header values,
 * environment values, Redis values) and turns invalid UTF-8 into what Go's {@code encoding/json} would produce.
 *
 * <p>Go walks invalid UTF-8 with {@code utf8.DecodeRune}: every byte that does not start a valid sequence is one
 * {@code RuneError} of size 1. Java's decoder replaces a maximal subpart with one U+FFFD instead ({@code E2 82} is one
 * replacement in Java, two in Go).
 */
final class GoBytes {

    private GoBytes() {}

    /**
     * Length of the valid UTF-8 sequence at {@code off} (1 to 4), or 0 when {@code utf8.DecodeRune} returns
     * {@code RuneError, 1} there (an invalid or truncated sequence, an overlong form, an encoded surrogate or a code
     * point above U+10FFFF).
     */
    static int validLength(byte[] b, int off, int end) {
        int c0 = b[off] & 0xff;
        if (c0 < 0x80) {
            return 1;
        }
        int need;
        int lo = 0x80;
        int hi = 0xBF;
        if (c0 >= 0xC2 && c0 <= 0xDF) {
            need = 1;
        } else if (c0 == 0xE0) {
            need = 2;
            lo = 0xA0;
        } else if ((c0 >= 0xE1 && c0 <= 0xEC) || c0 == 0xEE || c0 == 0xEF) {
            need = 2;
        } else if (c0 == 0xED) {
            need = 2;
            hi = 0x9F;
        } else if (c0 == 0xF0) {
            need = 3;
            lo = 0x90;
        } else if (c0 >= 0xF1 && c0 <= 0xF3) {
            need = 3;
        } else if (c0 == 0xF4) {
            need = 3;
            hi = 0x8F;
        } else {
            return 0;
        }
        if (end - off <= need) {
            return 0;
        }
        int c1 = b[off + 1] & 0xff;
        if (c1 < lo || c1 > hi) {
            return 0;
        }
        for (int i = 2; i <= need; i++) {
            int c = b[off + i] & 0xff;
            if (c < 0x80 || c > 0xBF) {
                return 0;
            }
        }
        return need + 1;
    }

    /** Invalid bytes are replaced as {@code json.Unmarshal} replaces them inside strings: one U+FFFD per byte. */
    static String decodeReplacing(byte[] b) {
        return decode(b, "�");
    }

    /**
     * A raw byte string as a Java string that keeps every byte: valid UTF-8 decodes normally and each invalid byte
     * {@code v} becomes the unpaired low surrogate {@code U+DC00+v}. No valid UTF-8 decodes to an unpaired surrogate,
     * so distinct byte strings stay distinct strings (control-api replaces every unpaired surrogate escape in JSON
     * input with U+FFFD, AM13 b). {@link #escapeMarkers} writes each marker as Go's JSON encoder writes an invalid
     * byte.
     */
    static String keepBytes(byte[] b) {
        return decode(b, null);
    }

    /** {@link #keepBytes} applied to a header value, whose octets Tomcat hands over as ISO-8859-1 characters. */
    static String keepHeaderBytes(String headerValue) {
        return keepBytes(headerValue.getBytes(StandardCharsets.ISO_8859_1));
    }

    static boolean hasMarkers(String s) {
        for (int i = 0; i < s.length(); i++) {
            if (Character.isSurrogate(s.charAt(i))) {
                return true;
            }
        }
        return false;
    }

    /**
     * A string with markers in the form PostgreSQL refuses, as it refuses the raw invalid bytes pgx sends for Go: a
     * NUL is put before each marker. Any statement that binds it fails, and it never equals a stored value.
     */
    static String refusedByPostgres(String marked) {
        StringBuilder sb = new StringBuilder(marked.length() + 4);
        for (int i = 0; i < marked.length(); i++) {
            char c = marked.charAt(i);
            if (Character.isHighSurrogate(c) && i + 1 < marked.length() && Character.isLowSurrogate(marked.charAt(i + 1))) {
                sb.append(c).append(marked.charAt(++i));
            } else if (Character.isSurrogate(c)) {
                sb.append('\u0000').append(c);
            } else {
                sb.append(c);
            }
        }
        return sb.toString();
    }

    /**
     * Encoded JSON text in which each unpaired surrogate (a {@link #keepBytes} marker; JSON input never yields one)
     * becomes {@code �}, the escape Go's {@code encodeState.string} writes for each invalid byte. Valid pairs
     * are kept.
     */
    static String escapeMarkers(String json) {
        if (!hasMarkers(json)) {
            return json;
        }
        StringBuilder sb = new StringBuilder(json.length() + 16);
        for (int i = 0; i < json.length(); i++) {
            char c = json.charAt(i);
            if (Character.isHighSurrogate(c) && i + 1 < json.length() && Character.isLowSurrogate(json.charAt(i + 1))) {
                sb.append(c).append(json.charAt(++i));
            } else if (Character.isSurrogate(c)) {
                sb.append("\\ufffd");
            } else {
                sb.append(c);
            }
        }
        return sb.toString();
    }

    private static String decode(byte[] b, String replacement) {
        StringBuilder sb = new StringBuilder(b.length);
        int i = 0;
        while (i < b.length) {
            int n = validLength(b, i, b.length);
            if (n == 1) {
                sb.append((char) b[i]);
                i++;
            } else if (n == 0) {
                if (replacement != null) {
                    sb.append(replacement);
                } else {
                    sb.append((char) (0xDC00 | (b[i] & 0xff)));
                }
                i++;
            } else {
                sb.append(new String(b, i, n, StandardCharsets.UTF_8));
                i += n;
            }
        }
        return sb.toString();
    }

    /**
     * The process environment as raw bytes, as Go's {@code syscall} package reads it: {@code /proc/self/environ}
     * entries split at the first {@code =}, the first entry of a repeated key winning. {@link System#getenv} decodes
     * values with the platform charset, so a non-UTF-8 value would no longer have Go's bytes.
     */
    static Map<String, byte[]> rawEnvironment() {
        byte[] all;
        try {
            all = Files.readAllBytes(Path.of("/proc/self/environ"));
        } catch (IOException | RuntimeException e) {
            Map<String, byte[]> fallback = new HashMap<>();
            System.getenv().forEach((k, v) -> fallback.put(k, v.getBytes(StandardCharsets.UTF_8)));
            return fallback;
        }
        Map<String, byte[]> env = new HashMap<>();
        int start = 0;
        for (int i = 0; i <= all.length; i++) {
            if (i == all.length || all[i] == 0) {
                for (int j = start; j < i; j++) {
                    if (all[j] == '=') {
                        String key = new String(all, start, j - start, StandardCharsets.UTF_8);
                        byte[] value = java.util.Arrays.copyOfRange(all, j + 1, i);
                        env.putIfAbsent(key, value);
                        break;
                    }
                }
                start = i + 1;
            }
        }
        return env;
    }
}
