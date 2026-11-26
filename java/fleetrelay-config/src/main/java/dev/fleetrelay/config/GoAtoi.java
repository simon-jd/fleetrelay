package dev.fleetrelay.config;

import java.math.BigInteger;

/**
 * {@code strconv.Atoi} on a 64-bit Go {@code int} (inventory §9, dispatcher {@code envInt}).
 *
 * <p>Success values and the ok/error split match Go 1.26. The numeric value returned with a range error is not
 * kept: every caller treats any error as "use the default".
 */
final class GoAtoi {

    /** 2^64-1, the largest value {@code ParseUint} accepts at bitSize 64. */
    private static final BigInteger MAX_UINT64 = new BigInteger("18446744073709551615");

    /** 2^63. Positive values at or above this are an int64 range error; the negation is {@link Long#MIN_VALUE}. */
    private static final BigInteger SIGNED_CUTOFF = BigInteger.ONE.shiftLeft(63);

    record Parsed(long value, boolean error) {}

    private GoAtoi() {}

    static Parsed parse(String s) {
        if (s.isEmpty()) {
            return new Parsed(0, true);
        }
        int start = 0;
        boolean neg = false;
        char sign = s.charAt(0);
        if (sign == '+') {
            start = 1;
        } else if (sign == '-') {
            neg = true;
            start = 1;
        }
        if (start == s.length()) {
            return new Parsed(0, true);
        }
        for (int i = start; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c < '0' || c > '9') {
                return new Parsed(0, true);
            }
        }
        BigInteger un = new BigInteger(s.substring(start));
        if (un.compareTo(MAX_UINT64) > 0) {
            return new Parsed(0, true);
        }
        if (!neg && un.compareTo(SIGNED_CUTOFF) >= 0) {
            return new Parsed(0, true);
        }
        if (neg && un.compareTo(SIGNED_CUTOFF) > 0) {
            return new Parsed(0, true);
        }
        if (neg && un.equals(SIGNED_CUTOFF)) {
            return new Parsed(Long.MIN_VALUE, false);
        }
        long n = un.longValue();
        return new Parsed(neg ? -n : n, false);
    }
}
