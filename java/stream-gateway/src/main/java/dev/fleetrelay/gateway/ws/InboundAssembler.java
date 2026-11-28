package dev.fleetrelay.gateway.ws;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

/**
 * Reassembles partial messages on the container thread and enforces Go's {@code SetReadLimit(1 << 20)} in UTF-8
 * bytes. Tomcat delivers text chunks on code-point boundaries; a high surrogate at the end of a chunk is still
 * carried to the next one. One growable buffer per message, released after the message.
 */
final class InboundAssembler {

    static final int LIMIT = 1 << 20;
    /** coder/websocket stores the limit plus one and prints that value. */
    static final String LIMIT_REASON = "read limited at " + (LIMIT + 1) + " bytes";

    private static final byte[] EMPTY = new byte[0];

    /** Outcome of one chunk. {@code message} is set when the message is complete. */
    record Result(byte[] message, boolean overflow) {
        static final Result PARTIAL = new Result(null, false);
        static final Result OVERFLOW = new Result(null, true);
    }

    private byte[] buf = EMPTY;
    private int len;
    private boolean discarding;
    private char carry;

    Result text(String chunk, boolean last) {
        String s = chunk;
        if (carry != 0) {
            s = carry + s;
            carry = 0;
        }
        if (!last && !s.isEmpty() && Character.isHighSurrogate(s.charAt(s.length() - 1))) {
            carry = s.charAt(s.length() - 1);
            s = s.substring(0, s.length() - 1);
        }
        return append(s.getBytes(StandardCharsets.UTF_8), last);
    }

    Result binary(ByteBuffer chunk, boolean last) {
        byte[] b = new byte[chunk.remaining()];
        chunk.duplicate().get(b);
        return append(b, last);
    }

    private Result append(byte[] b, boolean last) {
        if (discarding) {
            if (last) {
                discarding = false;
                carry = 0;
            }
            return Result.PARTIAL;
        }
        if ((long) len + b.length > LIMIT) {
            buf = EMPTY;
            len = 0;
            carry = 0;
            discarding = !last;
            return Result.OVERFLOW;
        }
        if (len + b.length > buf.length) {
            int cap = Math.max(256, buf.length);
            while (cap < len + b.length) {
                cap = Math.min(LIMIT, cap * 2);
            }
            buf = Arrays.copyOf(buf, cap);
        }
        System.arraycopy(b, 0, buf, len, b.length);
        len += b.length;
        if (!last) {
            return Result.PARTIAL;
        }
        byte[] message = Arrays.copyOf(buf, len);
        buf = EMPTY;
        len = 0;
        return new Result(message, false);
    }
}
