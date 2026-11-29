package dev.fleetrelay.controlapi;

import dev.fleetrelay.core.json.GoTime;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.time.Instant;

/**
 * Go {@code slog.NewJSONHandler(os.Stdout, nil)}: one JSON object per line with {@code time} (RFC 3339 nano, trailing
 * fraction zeros removed, UTC per contract AM4), {@code level}, {@code msg}, then the attributes in call order. Each
 * line is written and flushed at once, so a following {@link Runtime#halt} loses nothing.
 */
final class Slog {

    private static final OutputStream OUT = new FileOutputStream(FileDescriptor.out);

    private Slog() {}

    static void info(String msg, Object... attrs) {
        log("INFO", msg, attrs);
    }

    static void warn(String msg, Object... attrs) {
        log("WARN", msg, attrs);
    }

    static void error(String msg, Object... attrs) {
        log("ERROR", msg, attrs);
    }

    static String line(Instant now, String level, String msg, Object... attrs) {
        StringBuilder sb = new StringBuilder(128);
        sb.append("{\"time\":");
        string(sb, GoTime.format(GoTime.utc(now)));
        sb.append(",\"level\":");
        string(sb, level);
        sb.append(",\"msg\":");
        string(sb, msg);
        for (int i = 0; i + 1 < attrs.length; i += 2) {
            sb.append(',');
            string(sb, String.valueOf(attrs[i]));
            sb.append(':');
            string(sb, String.valueOf(attrs[i + 1]));
        }
        return sb.append("}\n").toString();
    }

    private static synchronized void log(String level, String msg, Object... attrs) {
        try {
            OUT.write(line(Instant.now(), level, msg, attrs).getBytes(StandardCharsets.UTF_8));
            OUT.flush();
        } catch (IOException ignored) {
            // stdout closed; nothing else to report to
        }
    }

    /** slog's {@code appendEscapedJSONString}: no HTML escaping; control characters, U+2028 and U+2029 escaped. */
    static void string(StringBuilder sb, String s) {
        sb.append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"' -> sb.append("\\\"");
                case '\\' -> sb.append("\\\\");
                case '\n' -> sb.append("\\n");
                case '\r' -> sb.append("\\r");
                case '\t' -> sb.append("\\t");
                case ' ' -> sb.append("\\u2028");
                case ' ' -> sb.append("\\u2029");
                default -> {
                    if (c < 0x20) {
                        sb.append(String.format("\\u%04x", (int) c));
                    } else {
                        sb.append(c);
                    }
                }
            }
        }
        sb.append('"');
    }
}
