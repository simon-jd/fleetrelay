package dev.fleetrelay.gateway.ws;

import java.io.ByteArrayOutputStream;

/**
 * Go {@code utf8.DecodeRune} rules. An invalid sequence has size 1, so each byte that does not start a complete
 * valid sequence becomes one U+FFFD. The JDK decoder replaces a maximal invalid prefix with a single U+FFFD, which
 * gives fewer replacement characters for the same input.
 */
final class GoUtf8 {

    static final byte[] REPLACEMENT = {(byte) 0xEF, (byte) 0xBF, (byte) 0xBD};

    private GoUtf8() {}

    /** Size of the valid rune starting at {@code i}, or 0 when Go would report {@code (RuneError, 1)}. */
    static int runeSize(byte[] b, int i, int end) {
        int b0 = b[i] & 0xFF;
        if (b0 < 0x80) {
            return 1;
        }
        int need;
        int lo = 0x80;
        int hi = 0xBF;
        if (b0 >= 0xC2 && b0 <= 0xDF) {
            need = 2;
        } else if (b0 == 0xE0) {
            need = 3;
            lo = 0xA0;
        } else if ((b0 >= 0xE1 && b0 <= 0xEC) || b0 == 0xEE || b0 == 0xEF) {
            need = 3;
        } else if (b0 == 0xED) {
            need = 3;
            hi = 0x9F;
        } else if (b0 == 0xF0) {
            need = 4;
            lo = 0x90;
        } else if (b0 >= 0xF1 && b0 <= 0xF3) {
            need = 4;
        } else if (b0 == 0xF4) {
            need = 4;
            hi = 0x8F;
        } else {
            return 0;
        }
        if (i + need > end) {
            return 0;
        }
        int b1 = b[i + 1] & 0xFF;
        if (b1 < lo || b1 > hi) {
            return 0;
        }
        for (int k = 2; k < need; k++) {
            int bk = b[i + k] & 0xFF;
            if (bk < 0x80 || bk > 0xBF) {
                return 0;
            }
        }
        return need;
    }

    static boolean valid(byte[] b) {
        int i = 0;
        while (i < b.length) {
            int n = runeSize(b, i, b.length);
            if (n == 0) {
                return false;
            }
            i += n;
        }
        return true;
    }

    /** Replace each invalid byte with U+FFFD. Returns {@code b} itself when it is already valid. */
    static byte[] sanitize(byte[] b) {
        if (valid(b)) {
            return b;
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(b.length + 16);
        int i = 0;
        while (i < b.length) {
            int n = runeSize(b, i, b.length);
            if (n == 0) {
                out.write(REPLACEMENT, 0, 3);
                i++;
            } else {
                out.write(b, i, n);
                i += n;
            }
        }
        return out.toByteArray();
    }

    /** Decode the rune at {@code i} (assumed valid, size {@code n}). */
    static int decode(byte[] b, int i, int n) {
        int b0 = b[i] & 0xFF;
        return switch (n) {
            case 1 -> b0;
            case 2 -> ((b0 & 0x1F) << 6) | (b[i + 1] & 0x3F);
            case 3 -> ((b0 & 0x0F) << 12) | ((b[i + 1] & 0x3F) << 6) | (b[i + 2] & 0x3F);
            default -> ((b0 & 0x07) << 18) | ((b[i + 1] & 0x3F) << 12) | ((b[i + 2] & 0x3F) << 6) | (b[i + 3] & 0x3F);
        };
    }

    static void encode(ByteArrayOutputStream out, int cp) {
        if (cp < 0x80) {
            out.write(cp);
        } else if (cp < 0x800) {
            out.write(0xC0 | (cp >> 6));
            out.write(0x80 | (cp & 0x3F));
        } else if (cp < 0x10000) {
            out.write(0xE0 | (cp >> 12));
            out.write(0x80 | ((cp >> 6) & 0x3F));
            out.write(0x80 | (cp & 0x3F));
        } else {
            out.write(0xF0 | (cp >> 18));
            out.write(0x80 | ((cp >> 12) & 0x3F));
            out.write(0x80 | ((cp >> 6) & 0x3F));
            out.write(0x80 | (cp & 0x3F));
        }
    }
}
