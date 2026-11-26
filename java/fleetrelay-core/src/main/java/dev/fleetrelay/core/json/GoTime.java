package dev.fleetrelay.core.json;

import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.regex.Pattern;

/** Go {@code time.Time} JSON text (RFC 3339 with up to 9 fractional digits, trailing zeros trimmed). */
public final class GoTime {

    /** Go's zero {@code time.Time}: {@code 0001-01-01T00:00:00Z}. Model records use it instead of {@code null}. */
    public static final Instant ZERO = Instant.parse("0001-01-01T00:00:00Z");

    private static final Pattern RFC3339 =
            Pattern.compile("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d{1,9})?(Z|[+-]\\d{2}:\\d{2})");

    private GoTime() {}

    /** {@code t.IsZero()} (a {@code null} instant counts as zero). */
    public static boolean isZero(Instant t) {
        return t == null || t.equals(ZERO);
    }

    /** {@code time.RFC3339Nano} in UTC, e.g. {@code 2026-08-31T20:00:00.5Z}. */
    public static String format(Instant t) {
        OffsetDateTime u = t.atOffset(ZoneOffset.UTC);
        StringBuilder sb = new StringBuilder(35);
        pad(sb, u.getYear(), 4).append('-');
        pad(sb, u.getMonthValue(), 2).append('-');
        pad(sb, u.getDayOfMonth(), 2).append('T');
        pad(sb, u.getHour(), 2).append(':');
        pad(sb, u.getMinute(), 2).append(':');
        pad(sb, u.getSecond(), 2);
        int nanos = u.getNano();
        if (nanos != 0) {
            String frac = String.format("%09d", nanos);
            int end = frac.length();
            while (frac.charAt(end - 1) == '0') {
                end--;
            }
            sb.append('.').append(frac, 0, end);
        }
        return sb.append('Z').toString();
    }

    /** {@code time.Time.UnmarshalJSON} for the RFC 3339 forms Go accepts. */
    public static Instant parse(String text) {
        if (!RFC3339.matcher(text).matches()) {
            throw new IllegalArgumentException("parsing time \"" + text + "\" as RFC 3339");
        }
        return OffsetDateTime.parse(text).toInstant();
    }

    private static StringBuilder pad(StringBuilder sb, int v, int width) {
        String s = Integer.toString(v);
        for (int i = s.length(); i < width; i++) {
            sb.append('0');
        }
        return sb.append(s);
    }
}
