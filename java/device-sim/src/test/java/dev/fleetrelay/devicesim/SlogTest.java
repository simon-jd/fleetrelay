package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.time.ZonedDateTime;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.MethodSource;

/**
 * {@link Slog} against Go 1.26 {@code slog.NewJSONHandler}. Every expected line below is the byte-exact output of a Go
 * 1.26.8 program that builds the same record ({@code slog.NewRecord} with the same time, level, message and attrs) and
 * passes it to {@code slog.NewJSONHandler(os.Stdout, nil)}.
 *
 * <p>Escapes in the expected strings are written with a doubled backslash in the Java literals, so each one is the
 * six characters backslash, u and four hex digits, exactly as slog writes them.
 */
@Timeout(value = 30, unit = TimeUnit.SECONDS)
class SlogTest {

    /** 2026-11-27T10:15:30Z, nanos 0. */
    private static final Instant T0 = Instant.parse("2026-11-27T10:15:30Z");

    private static final ZoneOffset MINUS_8 = ZoneOffset.ofHours(-8);

    /** U+1F600, a surrogate pair in Java and four bytes in UTF-8. */
    private static final String EMOJI = new String(Character.toChars(0x1F600));

    /** Captures what one {@link Slog} writes. */
    private static final class Capture {
        final ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        final Slog slog;

        Capture(Clock clock) {
            slog = new Slog(new PrintStream(bytes, true, StandardCharsets.UTF_8), clock);
        }

        Capture(Instant instant, ZoneId zone) {
            this(Clock.fixed(instant, zone));
        }

        String text() {
            return bytes.toString(StandardCharsets.UTF_8);
        }
    }

    private static Capture utc() {
        return new Capture(T0, ZoneOffset.UTC);
    }

    @Test
    void lineIsTimeLevelMsgThenAttrsInCallOrderWithTrailingNewline() {
        Capture c = utc();
        c.slog.warn("device disconnected", "error", "boom", "retry", Duration.ofSeconds(1));
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"WARN\",\"msg\":\"device disconnected\","
                        + "\"error\":\"boom\",\"retry\":1000000000}\n");
    }

    @Test
    void attrsKeepCallOrderNotKeyOrder() {
        Capture c = utc();
        c.slog.info("command acknowledged", "z", "1", "command_id", "cmd-1", "a", "2",
                "result", "ACK_RESULT_SUCCEEDED");
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"command acknowledged\","
                        + "\"z\":\"1\",\"command_id\":\"cmd-1\",\"a\":\"2\",\"result\":\"ACK_RESULT_SUCCEEDED\"}\n");
    }

    @Test
    void oneLinePerCallEachEndingInNewline() {
        Capture c = utc();
        c.slog.info("first");
        c.slog.error("second", "k", "v");
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"first\"}\n"
                        + "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"ERROR\",\"msg\":\"second\",\"k\":\"v\"}\n");
    }

    static Stream<Arguments> levels() {
        return Stream.of(
                Arguments.of("INFO", "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"m\"}\n"),
                Arguments.of("WARN", "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"WARN\",\"msg\":\"m\"}\n"),
                Arguments.of("ERROR", "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"ERROR\",\"msg\":\"m\"}\n"));
    }

    @ParameterizedTest(name = "{0}")
    @MethodSource("levels")
    void levelNames(String level, String expected) {
        Capture c = utc();
        switch (level) {
            case "INFO" -> c.slog.info("m");
            case "WARN" -> c.slog.warn("m");
            case "ERROR" -> c.slog.error("m");
            default -> throw new IllegalArgumentException(level);
        }
        assertThat(c.text()).isEqualTo(expected);
    }

    static Stream<Arguments> times() {
        return Stream.of(
                // UTC: "Z", no fraction when nanos are 0, trailing fractional zeros removed.
                Arguments.of(T0, ZoneOffset.UTC, "2026-11-27T10:15:30Z"),
                Arguments.of(T0.plusNanos(123_456_789), ZoneOffset.UTC, "2026-11-27T10:15:30.123456789Z"),
                Arguments.of(T0.plusNanos(120_000_000), ZoneOffset.UTC, "2026-11-27T10:15:30.12Z"),
                Arguments.of(T0.plusNanos(1), ZoneOffset.UTC, "2026-11-27T10:15:30.000000001Z"),
                Arguments.of(T0.plusNanos(100), ZoneOffset.UTC, "2026-11-27T10:15:30.0000001Z"),
                Arguments.of(T0.plusNanos(500_000_000), ZoneOffset.UTC, "2026-11-27T10:15:30.5Z"),
                // -08:00: local wall time and a numeric offset; the date moves back across midnight and the year.
                Arguments.of(T0.plusNanos(500_000_000), MINUS_8, "2026-11-27T02:15:30.5-08:00"),
                Arguments.of(T0, MINUS_8, "2026-11-27T02:15:30-08:00"),
                Arguments.of(Instant.parse("2026-01-01T03:00:00Z"), MINUS_8, "2025-12-31T19:00:00-08:00"),
                // A positive offset with minutes.
                Arguments.of(T0, ZoneOffset.ofHoursMinutes(5, 30), "2026-11-27T15:45:30+05:30"));
    }

    @ParameterizedTest(name = "{0} in {1} -> {2}")
    @MethodSource("times")
    void timeIsRfc3339NanoInTheClockZone(Instant instant, ZoneOffset zone, String expected) {
        Capture c = new Capture(instant, zone);
        c.slog.info("t");
        assertThat(c.text()).isEqualTo("{\"time\":\"" + expected + "\",\"level\":\"INFO\",\"msg\":\"t\"}\n");
        assertThat(Slog.rfc3339Nano(ZonedDateTime.ofInstant(instant, zone))).isEqualTo(expected);
    }

    @Test
    void timeIsReadFromTheClockAtEachCall() {
        Clock[] clock = {Clock.fixed(T0, ZoneOffset.UTC)};
        Clock moving = new Clock() {
            @Override
            public ZoneId getZone() {
                return clock[0].getZone();
            }

            @Override
            public Clock withZone(ZoneId zone) {
                throw new UnsupportedOperationException();
            }

            @Override
            public Instant instant() {
                return clock[0].instant();
            }
        };
        Capture c = new Capture(moving);
        c.slog.info("a");
        clock[0] = Clock.fixed(T0.plusMillis(250), MINUS_8);
        c.slog.info("b");
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"a\"}\n"
                        + "{\"time\":\"2026-11-27T02:15:30.25-08:00\",\"level\":\"INFO\",\"msg\":\"b\"}\n");
    }

    @Test
    void durationIsIntegerNanoseconds() {
        Capture c = utc();
        c.slog.info("d", "a", Duration.ofMillis(1500), "b", Duration.ofSeconds(8), "c", Duration.ZERO,
                "retry", Duration.ofSeconds(1));
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"d\","
                        + "\"a\":1500000000,\"b\":8000000000,\"c\":0,\"retry\":1000000000}\n");
    }

    @Test
    void reconnectRetrySequenceIsNanosecondIntegers() {
        Capture c = utc();
        for (long s : new long[] {1, 2, 4, 8, 8}) {
            c.slog.warn("device disconnected", "error", null, "retry", Duration.ofSeconds(s));
        }
        String prefix = "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"WARN\",\"msg\":\"device disconnected\","
                + "\"error\":null,\"retry\":";
        assertThat(c.text()).isEqualTo(
                prefix + "1000000000}\n" + prefix + "2000000000}\n" + prefix + "4000000000}\n"
                        + prefix + "8000000000}\n" + prefix + "8000000000}\n");
    }

    @Test
    void throwableIsItsMessageAndNullIsNull() {
        Capture c = utc();
        c.slog.info("e", "error", new IOException("dial tcp: connection refused"), "nil", null,
                "nomsg", new IllegalStateException((String) null));
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"e\","
                        + "\"error\":\"dial tcp: connection refused\",\"nil\":null,\"nomsg\":null}\n");
    }

    @Test
    void throwableMessageIsEscapedLikeAnyString() {
        Capture c = utc();
        c.slog.error("open execution journal", "error",
                new Exception("journal already owned: resource temporarily unavailable \"<x>\"\n"));
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"ERROR\",\"msg\":\"open execution journal\","
                        + "\"error\":\"journal already owned: resource temporarily unavailable \\\"<x>\\\"\\n\"}\n");
    }

    @Test
    void longAndIntegerAreNumbersAndStringsStayQuoted() {
        Capture c = utc();
        c.slog.info("n", "a", 42L, "b", Long.MAX_VALUE, "c", -5L, "d", 7, "s", "42");
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"n\","
                        + "\"a\":42,\"b\":9223372036854775807,\"c\":-5,\"d\":7,\"s\":\"42\"}\n");
    }

    @Test
    void escapingMatchesSlogNotEncodingJsonHtmlEscaping() {
        // msg: < > & raw; U+2028 and U+2029 escaped; newline, CR, tab short escapes; 0x01, 0x1f, 0x00 as six-character
        // escapes; quote and backslash escaped; DEL raw; a surrogate pair and a Latin-1 letter raw.
        String msg = "<b>&amp;" + (char) 0x2028 + (char) 0x2029 + "\n\r\t" + (char) 0x01 + (char) 0x1f + (char) 0x00
                + "\"\\" + (char) 0x7f + EMOJI + (char) 0xE9;
        String value = "v<>&" + (char) 0x2028;
        String ctl = "" + (char) 0x08 + (char) 0x0c + (char) 0x0b;
        Capture c = utc();
        c.slog.info(msg, "k\"ey", value, "ctl", ctl);
        String expected = "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"<b>&amp;"
                + "\\u2028\\u2029\\n\\r\\t\\u0001\\u001f\\u0000\\\"\\\\" + (char) 0x7f + EMOJI + (char) 0xE9
                + "\",\"k\\\"ey\":\"v<>&\\u2028\",\"ctl\":\"\\u0008\\u000c\\u000b\"}\n";
        assertThat(c.text()).isEqualTo(expected);
        // Raw bytes: '<' is 0x3C, never the six bytes of an escape; the emoji is its 4-byte UTF-8 form.
        byte[] raw = c.bytes.toByteArray();
        assertThat(new String(raw, StandardCharsets.UTF_8)).doesNotContain("\\u003c", "\\u003e", "\\u0026");
        assertThat(indexOf(raw, new byte[] {(byte) 0xF0, (byte) 0x9F, (byte) 0x98, (byte) 0x80})).isPositive();
    }

    @Test
    void everyControlCharacterBelowSpaceIsEscaped() {
        StringBuilder in = new StringBuilder();
        StringBuilder want = new StringBuilder();
        for (char ch = 0; ch < 0x20; ch++) {
            in.append(ch);
            switch (ch) {
                case '\n' -> want.append("\\n");
                case '\r' -> want.append("\\r");
                case '\t' -> want.append("\\t");
                default -> want.append(String.format("\\u%04x", (int) ch));
            }
        }
        Capture c = utc();
        c.slog.info("m", "ctl", in.toString());
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"INFO\",\"msg\":\"m\",\"ctl\":\"" + want + "\"}\n");
        // Lower-case hex, as Go writes it.
        assertThat(c.text()).contains("\\u001f", "\\u000b").doesNotContain("\\u001F", "\\u000B");
    }

    @Test
    void journalIdsWithHtmlCharactersAreNotHtmlEscapedInLogs() {
        Capture c = utc();
        c.slog.warn("injected simulator exit after durable result before ACK", "command_id",
                "<id>&" + (char) 0x2028 + "x");
        assertThat(c.text()).isEqualTo(
                "{\"time\":\"2026-11-27T10:15:30Z\",\"level\":\"WARN\","
                        + "\"msg\":\"injected simulator exit after durable result before ACK\","
                        + "\"command_id\":\"<id>&\\u2028x\"}\n");
    }

    private static int indexOf(byte[] haystack, byte[] needle) {
        outer:
        for (int i = 0; i + needle.length <= haystack.length; i++) {
            for (int j = 0; j < needle.length; j++) {
                if (haystack[i + j] != needle[j]) {
                    continue outer;
                }
            }
            return i;
        }
        return -1;
    }

    /** Review R0-A7-4, R1-S2-TZ-POSIX: Go's time.Local rules (initLocal) for TZ. */
    @Test
    void tzFollowsGosTimeLocalRules() {
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", ""))).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", ":"))).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "UTC"))).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "XYZ-3"))).as("a POSIX rule with no zone file")
                .isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "Invalid/Zone"))).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "/nonexistent/zone"))).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "America/Los_Angeles")))
                .isEqualTo(ZoneId.of("America/Los_Angeles"));
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", ":America/Los_Angeles")))
                .isEqualTo(ZoneId.of("America/Los_Angeles"));
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "/usr/share/zoneinfo/America/Los_Angeles")))
                .isEqualTo(ZoneId.of("America/Los_Angeles"));
        assertThat(Slog.goLocalZone(java.util.Map.of())).as("TZ unset, /etc/localtime present")
                .isEqualTo(ZoneId.systemDefault());
    }

    /**
     * Review R2-TZ-EDGES, R2-TZ-CRASH: symlinked zone files resolve to their target zone, a file that is not TZif is no
     * zone (UTC, as Go's loader refuses it), and a TZ the JVM cannot name as a path is UTC instead of an exception.
     */
    @Test
    void tzZoneFilesResolveByRealPathAndNeedTzifMagic(@org.junit.jupiter.api.io.TempDir java.nio.file.Path tmp)
            throws Exception {
        ZoneId local = zoneOfRealPath(java.nio.file.Path.of("/etc/localtime"));
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "/etc/localtime"))).isEqualTo(local);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", ":/etc/localtime"))).isEqualTo(local);
        java.nio.file.Path posixrules = java.nio.file.Path.of("/usr/share/zoneinfo/posixrules");
        if (java.nio.file.Files.exists(posixrules)) {
            assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "posixrules"))).isEqualTo(zoneOfRealPath(posixrules));
        }
        java.nio.file.Path localtime = java.nio.file.Path.of("/usr/share/zoneinfo/localtime");
        if (java.nio.file.Files.exists(localtime)) {
            assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "localtime"))).isEqualTo(zoneOfRealPath(localtime));
        }
        java.nio.file.Path notTzif = tmp.resolve("not-a-zone");
        java.nio.file.Files.writeString(notTzif, "plain text, not TZif");
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", notTzif.toString()))).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.goLocalZone(java.util.Map.of("TZ", "Asia/\u0000"))).as("not a path at all")
                .isEqualTo(ZoneOffset.UTC);
    }

    /** Review V2-SLOGERRNO-3: the no-argument stdout() that main calls reads this process's TZ. */
    @Test
    void noArgumentStdoutUsesThisProcessTz() {
        assertThat(Slog.stdout().zone()).isEqualTo(Slog.goLocalZone(System.getenv()));
    }

    private static ZoneId zoneOfRealPath(java.nio.file.Path file) throws java.io.IOException {
        String real = file.toRealPath().toString();
        return ZoneId.of(real.substring(real.indexOf("/zoneinfo/") + "/zoneinfo/".length()));
    }

    /** Review R1-T1-SLOG-WIRING: the Slog that stdout() builds uses those rules, not the JVM default zone. */
    @Test
    void stdoutUsesGosLocalZone() {
        assertThat(Slog.stdout(java.util.Map.of("TZ", "")).zone()).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.stdout(java.util.Map.of("TZ", "XYZ-3")).zone()).isEqualTo(ZoneOffset.UTC);
        assertThat(Slog.stdout(java.util.Map.of("TZ", "Asia/Tokyo")).zone()).isEqualTo(ZoneId.of("Asia/Tokyo"));
    }
}
