package dev.fleetrelay.devicesim;

import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.CharBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.Charset;
import java.nio.charset.CharsetEncoder;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * The environment exactly as the kernel passed it ({@code /proc/self/environ}), decoded as UTF-8 here rather than by
 * the JVM, whose decoding follows the locale ({@code sun.jnu.encoding}; ASCII under the POSIX locale).
 *
 * <p>Go's {@code os.Getenv} returns the raw bytes. A value that is valid UTF-8 decodes to the same text Go uses, under
 * any locale. Two values cannot be handled byte for byte, and the simulator then fails closed at startup instead of
 * silently using a different value (review R0-A7-1, V0-A7-1, V0-A7-2):
 *
 * <ul>
 *   <li>{@code DEVICE_JOURNAL_PATH} that is not valid UTF-8, or that this JVM's file-name encoding cannot represent
 *       byte for byte. Java would otherwise open and lock a different file than Go, and the lock would not exclude a
 *       Go owner of the configured path.
 *   <li>{@code DEVICE_ID} that is not valid UTF-8. Go cannot marshal a {@code DeviceHello} with it.
 * </ul>
 *
 * <p>When {@code /proc/self/environ} cannot be read (no {@code /proc}, or a non-dumpable process, which gets
 * {@code EACCES}), only the JVM-decoded {@link System#getenv()} is available and the raw bytes are unknown. A non-empty
 * {@code DEVICE_JOURNAL_PATH} then fails closed, and so does a {@code DEVICE_ID} that is not ASCII (the JVM may have
 * decoded it with any charset, and a single-byte one never yields U+FFFD).
 */
final class ProcessEnv {

    static final Path PROC_ENVIRON = Path.of("/proc/self/environ");

    private final Map<String, byte[]> raw;
    /** Why the raw environment could not be read, or {@code null} when these are the kernel's bytes. */
    private final String unreadable;
    /** The environ file these bytes were read from, or {@code null}. */
    private final Path source;

    private ProcessEnv(Map<String, byte[]> raw, String unreadable, Path source) {
        this.raw = raw;
        this.unreadable = unreadable;
        this.source = source;
    }

    /** {@code /proc/self/environ}; when it cannot be read, {@link System#getenv()} marked as not byte-exact. */
    static ProcessEnv load() {
        return load(PROC_ENVIRON, System.getenv());
    }

    static ProcessEnv load(Path environ, Map<String, String> jvmDecoded) {
        try {
            ProcessEnv parsed = parse(Files.readAllBytes(environ));
            return new ProcessEnv(parsed.raw, null, environ);
        } catch (IOException | RuntimeException e) {
            String reason = e instanceof IOException io ? JournalCodec.errnoText(io) : e.toString();
            return fromJvm(jvmDecoded, "cannot read " + environ + ": " + reason);
        }
    }

    /** True when the values are the kernel's bytes, false for the {@link System#getenv()} fallback. */
    boolean byteExact() {
        return unreadable == null;
    }

    Path source() {
        return source;
    }

    /** NUL-separated {@code KEY=VALUE} entries. The first entry for a key wins, as in glibc and Go. */
    static ProcessEnv parse(byte[] environ) {
        Map<String, byte[]> raw = new LinkedHashMap<>();
        int start = 0;
        for (int i = 0; i <= environ.length; i++) {
            if (i == environ.length || environ[i] == 0) {
                int eq = -1;
                for (int j = start; j < i; j++) {
                    if (environ[j] == '=') {
                        eq = j;
                        break;
                    }
                }
                if (eq > start) {
                    String key = new String(environ, start, eq - start, StandardCharsets.ISO_8859_1);
                    raw.putIfAbsent(key, Arrays.copyOfRange(environ, eq + 1, i));
                }
                start = i + 1;
            }
        }
        return new ProcessEnv(raw, null, null);
    }

    /** The JVM-decoded environment: never byte-exact, so {@link #problem} fails closed on a journal path. */
    static ProcessEnv fromJvm(Map<String, String> env, String why) {
        Map<String, byte[]> raw = new LinkedHashMap<>();
        env.forEach((k, v) -> raw.put(k, v.getBytes(StandardCharsets.UTF_8)));
        return new ProcessEnv(raw, why, null);
    }

    /** Every value decoded as UTF-8 (an ill-formed sequence becomes U+FFFD), for {@code GoConfig.of}. */
    Map<String, String> values() {
        Map<String, String> out = new LinkedHashMap<>();
        raw.forEach((k, v) -> out.put(k, new String(v, StandardCharsets.UTF_8)));
        return out;
    }

    byte[] raw(String key) {
        byte[] v = raw.get(key);
        return v == null ? new byte[0] : v.clone();
    }

    /** The JVM's file-name encoding: what {@code Path.of(String)} encodes path strings with. */
    static Charset fileNameCharset() {
        try {
            return Charset.forName(System.getProperty("sun.jnu.encoding", "UTF-8"));
        } catch (RuntimeException e) {
            return Charset.defaultCharset();
        }
    }

    /** Why the journal settings cannot be used byte for byte, or {@code null} when they can. */
    String problem(Charset fileNames) {
        byte[] path = raw("DEVICE_JOURNAL_PATH");
        if (unreadable != null) {
            if (path.length > 0) {
                return unreadable + "; the exact bytes of DEVICE_JOURNAL_PATH are unknown";
            }
            // The JVM may have decoded a non-ASCII DEVICE_ID with any charset (a single-byte locale never produces
            // U+FFFD), so only an ASCII id is known to be the configured bytes.
            if (!isAscii(raw("DEVICE_ID"))) {
                return unreadable + "; DEVICE_ID is not ASCII and its exact bytes are unknown";
            }
            return null;
        }
        if (path.length > 0) {
            if (!JournalCodec.isWellFormedUtf8(path)) {
                return "DEVICE_JOURNAL_PATH is not valid UTF-8; this JVM cannot open that exact path";
            }
            String text = new String(path, StandardCharsets.UTF_8);
            if (!Arrays.equals(encode(text, fileNames), path)) {
                return "DEVICE_JOURNAL_PATH cannot be represented in the JVM file name encoding " + fileNames.name()
                        + " (sun.jnu.encoding); run with a UTF-8 locale such as LANG=C.UTF-8";
            }
        }
        if (!JournalCodec.isWellFormedUtf8(raw("DEVICE_ID"))) {
            return "DEVICE_ID is not valid UTF-8; a DeviceHello with it cannot be marshaled";
        }
        return null;
    }

    private static boolean isAscii(byte[] bytes) {
        for (byte b : bytes) {
            if (b < 0) {
                return false;
            }
        }
        return true;
    }

    private static byte[] encode(String text, Charset charset) {
        CharsetEncoder encoder = charset.newEncoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT);
        try {
            ByteBuffer b = encoder.encode(CharBuffer.wrap(text));
            byte[] out = new byte[b.remaining()];
            b.get(out);
            return out;
        } catch (CharacterCodingException e) {
            return null;
        }
    }
}
