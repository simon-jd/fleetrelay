package dev.fleetrelay.devicesim;

import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.ZonedDateTime;
import java.util.Objects;

/**
 * Go 1.26 {@code slog.NewJSONHandler(os.Stdout, nil)}: one JSON object per line, keys {@code time}, {@code level},
 * {@code msg}, then the attributes in call order.
 *
 * <p>{@code time} is {@code RFC3339Nano} in the local zone (trailing fractional zeros removed). A {@link Duration} is
 * an integer of nanoseconds, an error is its message, {@code null} is JSON {@code null}. Strings use slog's escaping:
 * {@code <}, {@code >} and {@code &} are not escaped; U+2028 and U+2029 are; control bytes other than
 * newline, carriage return and tab are six-character backslash-u escapes.
 */
final class Slog {

    private final PrintStream out;
    private final Clock clock;

    Slog(PrintStream out, Clock clock) {
        this.out = Objects.requireNonNull(out, "out");
        this.clock = Objects.requireNonNull(clock, "clock");
    }

    static Slog stdout() {
        return stdout(System.getenv());
    }

    static Slog stdout(java.util.Map<String, String> env) {
        return new Slog(new PrintStream(new java.io.FileOutputStream(java.io.FileDescriptor.out), true,
                StandardCharsets.UTF_8), Clock.system(goLocalZone(env)));
    }

    /** The zone {@code time} is written in. */
    ZoneId zone() {
        return clock.getZone();
    }

    /** Go's {@code platformZoneSources}, searched for a relative {@code TZ} name. */
    private static final java.util.List<String> ZONE_SOURCES = java.util.List.of(
            "/usr/share/zoneinfo/", "/usr/share/lib/zoneinfo/", "/usr/lib/locale/TZ/", "/etc/zoneinfo/");

    /**
     * Go's {@code time.Local} ({@code initLocal}). {@code TZ} unset: {@code /etc/localtime}, or UTC when it is missing.
     * A leading {@code :} is dropped. Empty or {@code UTC}: UTC. An absolute path: that zone file, or UTC. Any other
     * name: the file of that name in Go's zone directories, or UTC when there is none (so a POSIX rule such as
     * {@code XYZ-3} is UTC, as in Go). A zone file must start with the TZif magic, as Go's loader requires. Where Go
     * loads a zone, the JVM zone named by the file's real path below {@code zoneinfo/} is used, so {@code localtime},
     * {@code posixrules} and {@code /etc/localtime} resolve to their target zone. A {@code TZ} the JVM cannot name as a
     * path (non-ASCII under an ASCII locale) has no loadable file, so it is UTC, as in Go. Not modelled: Go's fallback
     * to the zoneinfo.zip of its GOROOT, which only a binary that still finds its GOROOT uses (the lab's Go images are
     * built with {@code -trimpath} and log UTC for such a name, as Java does).
     */
    static ZoneId goLocalZone(java.util.Map<String, String> env) {
        try {
            String tz = env.get("TZ");
            if (tz == null) {
                java.nio.file.Path local = java.nio.file.Path.of("/etc/localtime");
                return isZoneFile(local) ? ZoneId.systemDefault() : ZoneOffset.UTC;
            }
            if (tz.startsWith(":")) {
                tz = tz.substring(1);
            }
            if (tz.isEmpty() || tz.equals("UTC")) {
                return ZoneOffset.UTC;
            }
            if (tz.startsWith("/")) {
                java.nio.file.Path file = java.nio.file.Path.of(tz);
                return isZoneFile(file) ? zoneOf(file, null) : ZoneOffset.UTC;
            }
            for (String dir : ZONE_SOURCES) {
                java.nio.file.Path file = java.nio.file.Path.of(dir + tz);
                if (isZoneFile(file)) {
                    return zoneOf(file, tz);
                }
            }
            return ZoneOffset.UTC;
        } catch (RuntimeException e) {
            return ZoneOffset.UTC;
        }
    }

    /** Go's {@code loadLocation} accepts only TZif data. */
    private static boolean isZoneFile(java.nio.file.Path file) {
        try (java.io.InputStream in = java.nio.file.Files.newInputStream(file)) {
            byte[] magic = in.readNBytes(4);
            return magic.length == 4 && magic[0] == 'T' && magic[1] == 'Z' && magic[2] == 'i' && magic[3] == 'f';
        } catch (java.io.IOException | RuntimeException e) {
            return false;
        }
    }

    /** The JVM zone for a zone file: its real path below {@code zoneinfo/}, else {@code name}, else the default. */
    private static ZoneId zoneOf(java.nio.file.Path file, String name) {
        try {
            String real = file.toRealPath().toString();
            int at = real.indexOf("/zoneinfo/");
            if (at >= 0) {
                return ZoneId.of(real.substring(at + "/zoneinfo/".length()));
            }
        } catch (java.io.IOException | java.time.DateTimeException e) {
            // Fall through to the name.
        }
        if (name != null) {
            try {
                return ZoneId.of(name);
            } catch (java.time.DateTimeException e) {
                // Fall through to the default.
            }
        }
        return ZoneId.systemDefault();
    }

    void info(String msg, Object... attrs) {
        log("INFO", msg, attrs);
    }

    void warn(String msg, Object... attrs) {
        log("WARN", msg, attrs);
    }

    void error(String msg, Object... attrs) {
        log("ERROR", msg, attrs);
    }

    void log(String level, String msg, Object... attrs) {
        StringBuilder b = new StringBuilder(128);
        b.append("{\"time\":\"").append(rfc3339Nano(ZonedDateTime.now(clock))).append("\",\"level\":\"")
                .append(level).append("\",\"msg\":");
        string(b, msg);
        for (int i = 0; i + 1 < attrs.length; i += 2) {
            b.append(',');
            string(b, String.valueOf(attrs[i]));
            b.append(':');
            value(b, attrs[i + 1]);
        }
        b.append("}\n");
        synchronized (this) {
            out.print(b);
            out.flush();
        }
    }

    private static void value(StringBuilder b, Object v) {
        if (v == null) {
            b.append("null");
        } else if (v instanceof Duration d) {
            b.append(d.toNanos());
        } else if (v instanceof Long || v instanceof Integer) {
            b.append(v);
        } else if (v instanceof Throwable t) {
            String m = t.getMessage();
            if (m == null) {
                b.append("null");
            } else {
                string(b, m);
            }
        } else {
            string(b, v.toString());
        }
    }

    /** Go {@code time.RFC3339Nano}: {@code 2006-01-02T15:04:05.999999999Z07:00}. */
    static String rfc3339Nano(ZonedDateTime t) {
        StringBuilder b = new StringBuilder(35);
        int year = t.getYear();
        pad(b, year, 4);
        b.append('-');
        pad(b, t.getMonthValue(), 2);
        b.append('-');
        pad(b, t.getDayOfMonth(), 2);
        b.append('T');
        pad(b, t.getHour(), 2);
        b.append(':');
        pad(b, t.getMinute(), 2);
        b.append(':');
        pad(b, t.getSecond(), 2);
        int nanos = t.getNano();
        if (nanos != 0) {
            String frac = String.format("%09d", nanos);
            int end = frac.length();
            while (end > 0 && frac.charAt(end - 1) == '0') {
                end--;
            }
            b.append('.').append(frac, 0, end);
        }
        int offset = t.getOffset().getTotalSeconds();
        if (offset == 0) {
            b.append('Z');
        } else {
            b.append(offset < 0 ? '-' : '+');
            int abs = Math.abs(offset);
            pad(b, abs / 3600, 2);
            b.append(':');
            pad(b, (abs / 60) % 60, 2);
        }
        return b.toString();
    }

    private static void pad(StringBuilder b, int v, int width) {
        String s = Integer.toString(v);
        for (int i = s.length(); i < width; i++) {
            b.append('0');
        }
        b.append(s);
    }

    /** slog's {@code appendEscapedJSONString}, without HTML escaping. */
    static void string(StringBuilder b, String s) {
        b.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> b.append("\\\"");
                case '\\' -> b.append("\\\\");
                case '\n' -> b.append("\\n");
                case '\r' -> b.append("\\r");
                case '\t' -> b.append("\\t");
                case ' ' -> b.append("\\u2028");
                case ' ' -> b.append("\\u2029");
                default -> {
                    if (c < 0x20) {
                        b.append(String.format("\\u%04x", (int) c));
                    } else if (Character.isSurrogate(c)) {
                        if (Character.isHighSurrogate(c) && i + 1 < s.length() && Character.isLowSurrogate(s.charAt(i + 1))) {
                            b.append(c).append(s.charAt(i + 1));
                            i++;
                        } else {
                            b.append("\\ufffd");
                        }
                    } else {
                        b.append(c);
                    }
                }
            }
        }
        b.append('"');
    }
}
