package dev.fleetrelay.core.json;

import java.time.DateTimeException;
import java.time.Instant;
import java.time.LocalDate;
import java.time.LocalDateTime;
import java.time.ZoneOffset;

/**
 * Go {@code time.Time} JSON text: RFC 3339 with up to nine fractional digits, trailing zeros trimmed, and the offset
 * Go keeps. Offset 0 is written as {@code Z}; any other offset is {@code ±hh:mm}. Parsing matches Go 1.26
 * {@code time.Parse(time.RFC3339)} (the fast path and its fallback), which is what {@code UnmarshalJSON} uses.
 *
 * <p>The offset is stored as whole seconds so values outside {@link ZoneOffset}'s ±18 h range still round-trip.
 * {@code +00:00} and {@code Z} both become offset 0.
 */
public final class GoTime {

    /**
     * An absolute instant plus the UTC offset, in seconds, that Go's {@code time.Time} location records. Model fields
     * use this instead of a bare {@link Instant} so a request's {@code expires_at} offset is echoed.
     */
    public record Value(Instant instant, int offsetSeconds) implements Comparable<Value> {

        public Value {
            if (instant == null) {
                throw new IllegalArgumentException("instant is required");
            }
        }

        /** The absolute instant, for PostgreSQL binds and comparisons. */
        public Instant toInstant() {
            return instant;
        }

        /** {@code t.IsZero()}. */
        public boolean isZero() {
            return instant.equals(ZERO.instant);
        }

        /** {@code t.After(other)}. */
        public boolean isAfter(Instant other) {
            return instant.isAfter(other);
        }

        @Override
        public int compareTo(Value other) {
            return instant.compareTo(other.instant);
        }
    }

    /** Go's zero {@code time.Time}: {@code 0001-01-01T00:00:00Z}. Model records use it instead of {@code null}. */
    public static final Value ZERO = new Value(Instant.parse("0001-01-01T00:00:00Z"), 0);

    private static final int MINUTES_PER_HOUR = 60;
    private static final int SECONDS_PER_MINUTE = 60;

    private GoTime() {}

    /**
     * A clock instant or a PostgreSQL {@code timestamptz}. pgx builds scanned {@code timestamptz} values with
     * {@code time.Unix}, which is {@code time.Local}, and the service never sets {@code ScanLocation}. The shipped
     * Go image runs with {@code Local=UTC}, so Go writes {@code Z}. The offset here is fixed at UTC to match that
     * deployed service.
     */
    public static Value utc(Instant instant) {
        return instant == null ? ZERO : new Value(instant, 0);
    }

    /**
     * A timestamp read back from PostgreSQL. pgx returns {@code time.Local} (no {@code ScanLocation}) and the Go
     * image runs with {@code Local=UTC}, so Go's {@code MarshalJSON} ends in {@code Z}. This method fixes UTC to
     * match the deployed Go service.
     */
    public static Value fromPostgres(Instant instant) {
        return utc(instant);
    }

    /** {@code t.IsZero()} (a {@code null} value counts as zero). */
    public static boolean isZero(Value t) {
        return t == null || t.isZero();
    }

    /**
     * {@code time.Time.MarshalJSON} without the surrounding quotes. Offset 0 is {@code Z}. An offset whose absolute
     * hour is 24 or more, or a year outside 0..9999, is rejected the way {@code appendStrictRFC3339} rejects it.
     */
    public static String format(Value t) {
        int offset = t.offsetSeconds();
        int abs = Math.abs(offset);
        int hours = abs / 3600;
        if (hours >= 24) {
            throw new IllegalArgumentException("Time.MarshalJSON: timezone hour outside of range [0,23]");
        }
        Instant wall = t.instant().plusSeconds(offset);
        LocalDateTime u;
        try {
            u = LocalDateTime.ofInstant(wall, ZoneOffset.UTC);
        } catch (DateTimeException e) {
            throw new IllegalArgumentException("Time.MarshalJSON: year outside of range [0,9999]", e);
        }
        if (u.getYear() < 0 || u.getYear() > 9999) {
            throw new IllegalArgumentException("Time.MarshalJSON: year outside of range [0,9999]");
        }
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
        if (offset == 0) {
            return sb.append('Z').toString();
        }
        sb.append(offset < 0 ? '-' : '+');
        pad(sb, hours, 2).append(':');
        pad(sb, (abs % 3600) / SECONDS_PER_MINUTE, 2);
        return sb.toString();
    }

    /** {@code time.Parse(time.RFC3339)} as of Go 1.26. */
    public static Value parse(String text) {
        if (text == null) {
            throw parseError("null", "value is empty");
        }
        Parser p = new Parser(text);
        int year = p.longYear();
        p.literal('-');
        int month = p.fixed("month", 1, 12);
        p.literal('-');
        int day = p.fixedUnchecked();
        p.literal('T');
        int hour = p.flexHour();
        p.literal(':');
        int min = p.fixed("minute", 0, 59);
        p.literal(':');
        int sec = p.fixed("second", 0, 59);
        int nanos = 0;
        if (p.remaining() >= 2 && (p.peek() == '.' || p.peek() == ',') && p.digitAt(1)) {
            nanos = p.fraction();
        }
        int offset = p.zone();
        if (p.remaining() != 0) {
            throw parseError(text, "extra text: " + p.rest());
        }
        if (day < 1 || day > daysIn(year, month)) {
            throw parseError(text, "day out of range");
        }
        try {
            long epoch = LocalDateTime.of(year, month, day, hour, min, sec, nanos).toEpochSecond(ZoneOffset.UTC);
            return new Value(Instant.ofEpochSecond(epoch - offset, nanos), offset);
        } catch (DateTimeException e) {
            throw parseError(text, e.getMessage());
        }
    }

    private static int daysIn(int year, int month) {
        return LocalDate.of(year, month, 1).lengthOfMonth();
    }

    private static IllegalArgumentException parseError(String text, String detail) {
        return new IllegalArgumentException(
                "parsing time \"" + text + "\" as \"2006-01-02T15:04:05Z07:00\": " + detail);
    }

    private static StringBuilder pad(StringBuilder sb, int v, int width) {
        String s = Integer.toString(v);
        for (int i = s.length(); i < width; i++) {
            sb.append('0');
        }
        return sb.append(s);
    }

    /**
     * The general {@code time.Parse} fallback for layout {@code RFC3339}. It is a superset of {@code parseRFC3339}:
     * one-digit hours, a comma fraction, offset hour 24 and offset minute 60.
     */
    private static final class Parser {
        private final String text;
        private int i;

        Parser(String text) {
            this.text = text;
        }

        int remaining() {
            return text.length() - i;
        }

        char peek() {
            return text.charAt(i);
        }

        boolean digitAt(int ahead) {
            int j = i + ahead;
            return j < text.length() && isDigit(text.charAt(j));
        }

        String rest() {
            return text.substring(i);
        }

        void literal(char c) {
            if (i >= text.length() || text.charAt(i) != c) {
                throw parseError(text, "cannot parse \"" + rest() + "\" as \"" + c + "\"");
            }
            i++;
        }

        int longYear() {
            if (remaining() < 4 || !isDigit(text.charAt(i))) {
                throw parseError(text, "cannot parse \"" + rest() + "\" as \"2006\"");
            }
            int year = (text.charAt(i) - '0') * 1000
                    + (text.charAt(i + 1) - '0') * 100
                    + (text.charAt(i + 2) - '0') * 10
                    + (text.charAt(i + 3) - '0');
            if (!isDigit(text.charAt(i + 1)) || !isDigit(text.charAt(i + 2)) || !isDigit(text.charAt(i + 3))) {
                throw parseError(text, "cannot parse \"" + rest() + "\" as \"2006\"");
            }
            i += 4;
            return year;
        }

        /** Exactly two digits, then a range check. A non-digit is a syntax error, not a range error. */
        int fixed(String field, int min, int max) {
            int n = readFixed();
            if (n < min || n > max) {
                throw parseError(text, field + " out of range");
            }
            return n;
        }

        /** Two digits whose range is checked by the caller (the day, against the month). */
        int fixedUnchecked() {
            return readFixed();
        }

        /** One or two digits, hour 0..23. Hour 24 is out of range, matching {@code stdHour}. */
        int flexHour() {
            if (i >= text.length() || !isDigit(text.charAt(i))) {
                throw parseError(text, "cannot parse \"" + rest() + "\" as \"15\"");
            }
            int n = text.charAt(i) - '0';
            i++;
            if (i < text.length() && isDigit(text.charAt(i))) {
                n = n * 10 + (text.charAt(i) - '0');
                i++;
            }
            if (n >= 24) {
                throw parseError(text, "hour out of range");
            }
            return n;
        }

        /**
         * Any run of fraction digits, truncated to nine (Go's {@code parseNanoseconds} keeps the first ten bytes,
         * including the separator). A comma is accepted, same as a dot.
         */
        int fraction() {
            int start = i;
            i++;
            int digits = 0;
            while (i < text.length() && isDigit(text.charAt(i))) {
                i++;
                digits++;
            }
            int take = Math.min(digits, 9);
            int ns = 0;
            for (int k = 0; k < take; k++) {
                ns = ns * 10 + (text.charAt(start + 1 + k) - '0');
            }
            for (int k = take; k < 9; k++) {
                ns *= 10;
            }
            return ns;
        }

        /**
         * {@code Z} or {@code ±hh:mm}. Offset hour 24 and minute 60 are accepted ({@code hr > 24} / {@code mm > 60});
         * {@code +25:00} is not. {@code Z} and {@code +00:00} are offset 0.
         */
        int zone() {
            if (i < text.length() && text.charAt(i) == 'Z') {
                i++;
                return 0;
            }
            if (remaining() < 6 || (text.charAt(i) != '+' && text.charAt(i) != '-')) {
                throw parseError(text, "cannot parse \"" + rest() + "\" as \"Z07:00\"");
            }
            char sign = text.charAt(i);
            i++;
            if (text.charAt(i + 2) != ':') {
                throw parseError(text, "cannot parse \"" + text.substring(i - 1) + "\" as \"Z07:00\"");
            }
            int hr = readZonePart();
            i++; // colon, already checked
            int mm = readZonePart();
            if (hr > 24) {
                throw parseError(text, "time zone offset hour out of range");
            }
            if (mm > 60) {
                throw parseError(text, "time zone offset minute out of range");
            }
            int seconds = (hr * MINUTES_PER_HOUR + mm) * SECONDS_PER_MINUTE;
            return sign == '-' ? -seconds : seconds;
        }

        private int readFixed() {
            if (remaining() < 2 || !isDigit(text.charAt(i)) || !isDigit(text.charAt(i + 1))) {
                throw parseError(text, "cannot parse \"" + rest() + "\"");
            }
            int n = (text.charAt(i) - '0') * 10 + (text.charAt(i + 1) - '0');
            i += 2;
            return n;
        }

        private int readZonePart() {
            if (!isDigit(text.charAt(i)) || !isDigit(text.charAt(i + 1))) {
                throw parseError(text, "cannot parse \"" + rest() + "\" as \"Z07:00\"");
            }
            int n = (text.charAt(i) - '0') * 10 + (text.charAt(i + 1) - '0');
            i += 2;
            return n;
        }

        private static boolean isDigit(char c) {
            return c >= '0' && c <= '9';
        }
    }
}
