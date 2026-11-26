package dev.fleetrelay.config;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

/**
 * Every row was produced by running {@code config-gen.go.txt} (Go's own {@code Atoi}, {@code SplitHostPort}
 * and {@code LookupPort}). This test fails when the Java parsers disagree with that table.
 */
class ConfigDifferentialTest {

    @Test
    void matchesTheGoTable() throws IOException {
        String text = fixture();
        assertThat(text).contains("INT \"4294967296\" 3 0");
        assertThat(text).contains("INT \"4294967297\" 3 1");
        assertThat(text).contains("INT \"9223372036854775808\" 3 3");
        int applied = 0;
        for (String rawLine : text.split("\n", -1)) {
            String line = rawLine.endsWith("\r") ? rawLine.substring(0, rawLine.length() - 1) : rawLine;
            if (line.isEmpty() || line.startsWith("#")) {
                continue;
            }
            apply(line);
            applied++;
        }
        assertThat(applied).isGreaterThan(80);
    }

    private static void apply(String line) {
        Scan s = new Scan(line);
        switch (s.token()) {
            case "STR" -> {
                String raw = s.quoted();
                String def = s.quoted();
                String want = s.quoted();
                s.end();
                assertThat(config(raw).str("K", def)).as(line).isEqualTo(want);
            }
            case "REQ" -> {
                String key = s.quoted();
                String raw = s.quoted();
                String status = s.token();
                GoConfig cfg = config(key, raw);
                if ("OK".equals(status)) {
                    String want = s.quoted();
                    s.end();
                    assertThat(cfg.required(key)).as(line).isEqualTo(want);
                } else if ("ERR".equals(status)) {
                    String err = s.quoted();
                    s.end();
                    assertThatThrownBy(() -> cfg.required(key)).as(line)
                            .isInstanceOf(IllegalStateException.class)
                            .hasMessage(err);
                } else {
                    throw new AssertionError(line);
                }
            }
            case "INT" -> {
                String raw = s.quoted();
                long def = s.longToken();
                long want = s.longToken();
                s.end();
                assertThat(config(raw).dispatcherInt("K", def)).as(line).isEqualTo(want);
            }
            case "DELAY" -> {
                String raw = s.quoted();
                long def = s.longToken();
                long want = s.longToken();
                s.end();
                assertThat(config(raw).simDelayMs("K", def)).as(line).isEqualTo(want);
            }
            case "TRUE" -> {
                String raw = s.quoted();
                boolean want = Boolean.parseBoolean(s.token());
                s.end();
                assertThat(config(raw).exactTrue("K")).as(line).isEqualTo(want);
            }
            case "OPT" -> {
                String raw = s.quoted();
                String want = s.quoted();
                s.end();
                assertThat(config(raw).optional("K")).as(line).isEqualTo(want);
            }
            case "FIELDS" -> {
                String raw = s.quoted();
                int n = (int) s.longToken();
                List<String> want = new ArrayList<>();
                for (int i = 0; i < n; i++) {
                    want.add(s.quoted());
                }
                s.end();
                assertThat(GoConfig.fields(raw)).as(line).isEqualTo(want);
            }
            case "COMMA" -> {
                String raw = s.quoted();
                int n = (int) s.longToken();
                List<String> want = new ArrayList<>();
                for (int i = 0; i < n; i++) {
                    want.add(s.quoted());
                }
                s.end();
                assertThat(GoConfig.splitComma(raw)).as(line).isEqualTo(want);
            }
            case "ADDR" -> {
                String addr = s.quoted();
                String status = s.token();
                if ("OK".equals(status)) {
                    String host = s.quoted();
                    String zone = s.quoted();
                    int port = (int) s.longToken();
                    s.end();
                    ListenAddress got = ListenAddress.parse(addr);
                    assertThat(got.host()).as(line).isEqualTo(host);
                    assertThat(got.zone()).as(line).isEqualTo(zone);
                    assertThat(got.port()).as(line).isEqualTo(port);
                } else if ("ERR".equals(status)) {
                    String err = s.quoted();
                    s.end();
                    assertThatThrownBy(() -> ListenAddress.parse(addr)).as(line)
                            .isInstanceOf(IllegalArgumentException.class)
                            .hasMessage(err);
                } else {
                    throw new AssertionError(line);
                }
            }
            default -> throw new AssertionError(line);
        }
    }

    private static GoConfig config(String raw) {
        return config("K", raw);
    }

    private static GoConfig config(String key, String raw) {
        return raw.isEmpty() ? GoConfig.of(Map.of()) : GoConfig.of(Map.of(key, raw));
    }

    private static String fixture() throws IOException {
        try (InputStream in = ConfigDifferentialTest.class.getResourceAsStream("/go-fixtures/config-differential.txt")) {
            if (in == null) {
                throw new IOException("missing go-fixtures/config-differential.txt");
            }
            return new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
    }

    /** Space-separated tokens. Strings are {@code strconv.Quote} literals. */
    private static final class Scan {
        private final String line;
        private int i;

        Scan(String line) {
            this.line = line;
        }

        String token() {
            skip();
            if (i >= line.length() || line.charAt(i) == '"') {
                throw new AssertionError("expected bare token in " + line);
            }
            int start = i;
            while (i < line.length() && line.charAt(i) != ' ') {
                i++;
            }
            return line.substring(start, i);
        }

        long longToken() {
            return Long.parseLong(token());
        }

        String quoted() {
            skip();
            if (i >= line.length() || line.charAt(i) != '"') {
                throw new AssertionError("expected quoted string in " + line);
            }
            i++;
            StringBuilder sb = new StringBuilder();
            while (i < line.length()) {
                char c = line.charAt(i);
                if (c == '"') {
                    i++;
                    return sb.toString();
                }
                if (c != '\\') {
                    sb.append(c);
                    i++;
                    continue;
                }
                i++;
                if (i >= line.length()) {
                    throw new AssertionError("bad escape in " + line);
                }
                char e = line.charAt(i++);
                switch (e) {
                    case 'a' -> sb.append('\u0007');
                    case 'b' -> sb.append('\b');
                    case 'f' -> sb.append('\f');
                    case 'n' -> sb.append('\n');
                    case 'r' -> sb.append('\r');
                    case 't' -> sb.append('\t');
                    case 'v' -> sb.append('\u000B');
                    case '\\', '"' -> sb.append(e);
                    case 'x' -> sb.append((char) hex(2));
                    case 'u' -> sb.append((char) hex(4));
                    case 'U' -> sb.appendCodePoint(hex(8));
                    default -> throw new AssertionError("bad escape \\" + e + " in " + line);
                }
            }
            throw new AssertionError("unterminated string in " + line);
        }

        void end() {
            skip();
            if (i != line.length()) {
                throw new AssertionError("trailing junk in " + line + " at " + i);
            }
        }

        private int hex(int n) {
            if (i + n > line.length()) {
                throw new AssertionError("short hex in " + line);
            }
            int v = 0;
            for (int k = 0; k < n; k++) {
                char c = line.charAt(i++);
                v <<= 4;
                if (c >= '0' && c <= '9') {
                    v += c - '0';
                } else if (c >= 'a' && c <= 'f') {
                    v += c - 'a' + 10;
                } else if (c >= 'A' && c <= 'F') {
                    v += c - 'A' + 10;
                } else {
                    throw new AssertionError("bad hex in " + line);
                }
            }
            return v;
        }

        private void skip() {
            while (i < line.length() && line.charAt(i) == ' ') {
                i++;
            }
        }
    }
}
