package dev.fleetrelay.core.json;

import java.io.IOException;
import java.io.Reader;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

/**
 * UTF-8 of a {@link Reader}, truncated to a byte limit. Does not close the reader.
 */
final class CappedUtf8 {

    private CappedUtf8() {}

    /**
     * Encodes {@code r} as UTF-8 and returns at most {@code limit} bytes.
     * The reader is consumed up to and including the code point that crosses the cap, and no further.
     * An unpaired surrogate encodes exactly as {@code String.getBytes(UTF_8)} encodes it.
     */
    static byte[] encode(Reader r, int limit) throws IOException {
        if (limit <= 0) {
            return new byte[0];
        }
        byte[] out = new byte[limit];
        int filled = 0;
        char[] buf = new char[8192];
        int carry = -1;
        while (filled < limit) {
            int budget = limit - filled;
            int pending = carry >= 0 ? 1 : 0;
            // A held high surrogate is one byte on its own, or four with a following low surrogate.
            // When one byte fills the cap, peek before consuming the next char.
            if (carry >= 0 && budget == 1) {
                int next = encodeCarryAtLastByte(r, out, filled, limit, carry, buf);
                if (next < 0) {
                    continue;
                }
                filled = next;
                break;
            }
            int len = Math.min(buf.length, Math.max(1, (budget - pending) / 3));
            int n = r.read(buf, 0, len);
            if (n < 0) {
                if (carry >= 0) {
                    filled = append(out, filled, limit, new String(new char[] {(char) carry}));
                }
                break;
            }
            if (n == 0) {
                continue;
            }
            int end = n;
            int nextCarry = -1;
            if (Character.isHighSurrogate(buf[n - 1])) {
                nextCarry = buf[n - 1];
                end = n - 1;
            }
            int extra = carry >= 0 ? 1 : 0;
            if (extra + end > 0) {
                char[] chunk = new char[extra + end];
                int p = 0;
                if (carry >= 0) {
                    chunk[p++] = (char) carry;
                }
                if (end > 0) {
                    System.arraycopy(buf, 0, chunk, p, end);
                }
                // Chunks end on a code-point boundary, so this matches a slice of String.getBytes.
                filled = append(out, filled, limit, new String(chunk));
            }
            carry = nextCarry;
        }
        return filled == out.length ? out : Arrays.copyOf(out, filled);
    }

    /**
     * {@code carry} is an already-consumed high surrogate and one byte remains. A following low surrogate
     * belongs to that code point and is consumed; any other char stays in the reader.
     */
    private static int encodeCarryAtLastByte(Reader r, byte[] out, int filled, int limit, int carry, char[] buf)
            throws IOException {
        boolean marked = r.markSupported();
        if (marked) {
            r.mark(1);
        }
        int n = r.read(buf, 0, 1);
        if (n < 0) {
            return append(out, filled, limit, new String(new char[] {(char) carry}));
        }
        if (n == 0) {
            return -1;
        }
        if (Character.isLowSurrogate(buf[0])) {
            return append(out, filled, limit, new String(new char[] {(char) carry, buf[0]}));
        }
        if (marked) {
            r.reset();
        }
        return append(out, filled, limit, new String(new char[] {(char) carry}));
    }

    private static int append(byte[] out, int filled, int limit, String chunk) {
        byte[] bytes = chunk.getBytes(StandardCharsets.UTF_8);
        int n = Math.min(bytes.length, limit - filled);
        if (n > 0) {
            System.arraycopy(bytes, 0, out, filled, n);
            filled += n;
        }
        return filled;
    }
}
