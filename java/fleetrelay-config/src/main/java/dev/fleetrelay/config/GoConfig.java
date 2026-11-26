package dev.fleetrelay.config;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Objects;

/**
 * One environment for one process, with the parsing rules in inventory §9.
 *
 * <p>Empty and absent are the same string to Go's {@code os.Getenv} ({@code ""}). {@code str} is {@code env}
 * (empty means the default, no trimming). {@code optional} is {@code os.Getenv}. {@code required} panics in Go
 * with {@code k + " is required"} (exit 2); here that is an {@link IllegalStateException} with the same text.
 * {@code exactTrue} is the device-sim check {@code env(k, "false") == "true"}: only the exact bytes {@code true}
 * enable the flag. {@code dispatcherInt} is {@code uint32(envInt(k, def))} on a 64-bit Go int, so
 * {@code 2^32} becomes {@code 0}, {@code 2^32+1} becomes {@code 1}, and a value outside int64 falls back to
 * {@code def} (the dispatcher passes {@code 3}). {@code simDelayMs} is device-sim {@code duration}: any
 * {@code Atoi} error uses the default, and negatives are kept (the caller fires immediately).
 */
public final class GoConfig {

    private final Map<String, String> env;

    private GoConfig(Map<String, String> env) {
        this.env = env;
    }

    /** The process environment. {@code null} from {@link System#getenv(String)} is {@code ""}. */
    public static GoConfig system() {
        return new GoConfig(System.getenv());
    }

    /**
     * An explicit environment. A missing key and a key mapped to {@code ""} are both unset. The map is copied.
     */
    public static GoConfig of(Map<String, String> env) {
        return new GoConfig(Map.copyOf(env));
    }

    /** {@code env(k, def)}: the value when it is non-empty, otherwise {@code def}. No trimming. */
    public String str(String key, String defaultValue) {
        Objects.requireNonNull(defaultValue, "defaultValue");
        String v = getenv(key);
        return v.isEmpty() ? defaultValue : v;
    }

    /**
     * {@code os.Getenv}. Unset and empty are both {@code ""}, which is how {@code DATABASE_URL},
     * {@code REDIS_ADDR} (control-api) and {@code DEVICE_JOURNAL_PATH} are read.
     */
    public String optional(String key) {
        return getenv(key);
    }

    /** {@code required}: non-empty, or {@code IllegalStateException} with {@code "<key> is required"}. */
    public String required(String key) {
        String v = getenv(key);
        if (v.isEmpty()) {
            throw new IllegalStateException(key + " is required");
        }
        return v;
    }

    /** {@code true} only when the raw value is exactly {@code true}. {@code TRUE}, {@code 1} and empty are false. */
    public boolean exactTrue(String key) {
        return "true".equals(getenv(key));
    }

    /**
     * {@code uint32(envInt(key, def))} as a long in {@code 0 .. 4294967295}.
     *
     * <p>{@code Atoi} error or a parsed value {@code < 1} returns {@code uint32(def)}. A parsed value that fits
     * in a 64-bit Go int is then truncated to 32 bits: {@code 4294967296} is {@code 0} and {@code 4294967297}
     * is {@code 1}. A digit string outside int64 is an {@code Atoi} range error, so the dispatcher default
     * {@code 3} is kept. No trimming; base 10, leading {@code +} accepted, underscores rejected.
     */
    public long dispatcherInt(String key, long defaultValue) {
        String raw = getenv(key);
        long v = defaultValue;
        if (!raw.isEmpty()) {
            GoAtoi.Parsed parsed = GoAtoi.parse(raw);
            if (!parsed.error() && parsed.value() >= 1) {
                v = parsed.value();
            }
        }
        return v & 0xFFFFFFFFL;
    }

    /**
     * Device-sim {@code duration} result: the millisecond count, not a {@code time.Duration} scaled by
     * {@code time.Millisecond}. Invalid text (including anything outside int64) returns {@code def}. Zero and
     * negatives are returned as parsed; the simulator treats a negative delay as immediate.
     */
    public long simDelayMs(String key, long defaultValue) {
        String raw = getenv(key);
        if (raw.isEmpty()) {
            return defaultValue;
        }
        GoAtoi.Parsed parsed = GoAtoi.parse(raw);
        if (parsed.error()) {
            return defaultValue;
        }
        return parsed.value();
    }

    /**
     * {@code strings.Fields}, Go's {@code unicode.IsSpace}. The gateway splits {@code WS_ORIGINS} this way
     * (default {@code localhost:* 127.0.0.1:*}).
     */
    public static List<String> fields(String value) {
        Objects.requireNonNull(value, "value");
        List<String> out = new ArrayList<>();
        int i = 0;
        while (i < value.length()) {
            int cp = value.codePointAt(i);
            if (isGoSpace(cp)) {
                i += Character.charCount(cp);
                continue;
            }
            int start = i;
            i += Character.charCount(cp);
            while (i < value.length()) {
                int next = value.codePointAt(i);
                if (isGoSpace(next)) {
                    break;
                }
                i += Character.charCount(next);
            }
            out.add(value.substring(start, i));
        }
        return List.copyOf(out);
    }

    /**
     * {@code strings.Split(value, ",")} then {@code strings.TrimSpace} on each piece, including empties.
     * Device-sim splits {@code GATEWAY_GRPC_ADDR} this way before dialing.
     */
    public static List<String> splitComma(String value) {
        Objects.requireNonNull(value, "value");
        String[] parts = value.split(",", -1);
        List<String> out = new ArrayList<>(parts.length);
        for (String part : parts) {
            out.add(trimGoSpace(part));
        }
        return List.copyOf(out);
    }

    private String getenv(String key) {
        Objects.requireNonNull(key, "key");
        String v = env.get(key);
        return v == null ? "" : v;
    }

    /** Go {@code unicode.IsSpace}: Latin-1 specials, then the White_Space property above U+00FF. */
    static boolean isGoSpace(int cp) {
        if (cp <= 0xFF) {
            return cp == '\t' || cp == '\n' || cp == '\u000B' || cp == '\f' || cp == '\r'
                    || cp == ' ' || cp == 0x85 || cp == 0xA0;
        }
        return cp == 0x1680
                || (cp >= 0x2000 && cp <= 0x200A)
                || cp == 0x2028 || cp == 0x2029
                || cp == 0x202F
                || cp == 0x205F
                || cp == 0x3000;
    }

    private static String trimGoSpace(String s) {
        int start = 0;
        int end = s.length();
        while (start < end) {
            int cp = s.codePointAt(start);
            if (!isGoSpace(cp)) {
                break;
            }
            start += Character.charCount(cp);
        }
        while (end > start) {
            int cp = s.codePointBefore(end);
            if (!isGoSpace(cp)) {
                break;
            }
            end -= Character.charCount(cp);
        }
        return start == 0 && end == s.length() ? s : s.substring(start, end);
    }
}
