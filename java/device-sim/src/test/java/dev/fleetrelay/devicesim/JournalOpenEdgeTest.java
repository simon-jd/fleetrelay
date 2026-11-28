package dev.fleetrelay.devicesim;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.runtime.Ctx;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.regex.Pattern;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.Arguments;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.MethodSource;

/**
 * Journal open edge cases checked against the Go code (review findings of 2026-11-27).
 *
 * <p>Locale: Jackson lower-cases property names with the mapper's locale. Under {@code tr} or {@code az},
 * {@code "devİce_id"} (U+0130) would lower-case to {@code device_id} and match, and {@code "DEVICE_ID"} would not
 * match, while Go's name folding never depends on a locale. Each locale row runs {@code DeviceState.open} in a fresh
 * child JVM started with that default locale (a cached property map built under another locale cannot hide the bug)
 * and compares the verdict and bytes with Go's {@code journalcheck open}.
 *
 * <p>Open errors: an existing journal that cannot be opened is reported as Go's {@code open <path>: <errno>} without
 * the {@code invalid journal} prefix, and a read failure as {@code invalid journal; refusing execution: read <path>:
 * <errno>}, exactly as Go's {@code openDeviceState}.
 */
@Timeout(value = 180, unit = TimeUnit.SECONDS)
class JournalOpenEdgeTest {

    private static final String DEVICE = "X";
    private static final String CANONICAL_EMPTY =
            "{\"version\":1,\"device_id\":\"X\",\"last_sequence\":0,\"lease_epoch\":0,\"simulated_effects\":0,\"executed\":{}}";

    @TempDir
    Path tmp;

    @ParameterizedTest(name = "{0}_{1}: {2}")
    @CsvSource(delimiter = '|', value = {
        "tr|TR|dotted capital I (U+0130) in device_id|reject",
        "az|AZ|dotted capital I (U+0130) in device_id|reject",
        "en|US|dotted capital I (U+0130) in device_id|reject",
        "tr|TR|upper-case keys with I|accept",
        "az|AZ|upper-case keys with I|accept",
        "en|US|upper-case keys with I|accept",
    })
    void nameMatchingDoesNotDependOnTheLocale(String language, String country, String row, String expect)
            throws Exception {
        String json = row.startsWith("dotted")
                ? "{\"version\":1,\"devİce_id\":\"X\",\"executed\":{},\"simulated_effects\":0}"
                : "{\"VERSION\":1,\"DEVICE_ID\":\"X\",\"LAST_SEQUENCE\":0,\"LEASE_EPOCH\":0,\"SIMULATED_EFFECTS\":0,"
                        + "\"EXECUTED\":{}}";
        Path goDir = Files.createDirectories(tmp.resolve("go-" + language));
        Path javaDir = Files.createDirectories(tmp.resolve("java-" + language));
        Files.writeString(goDir.resolve("journal.json"), json, UTF_8);
        Files.writeString(javaDir.resolve("journal.json"), json, UTF_8);

        GoTool.Result go = GoTool.run(Duration.ofMinutes(1),
                GoTool.journalcheck().toString(), "open", goDir.resolve("journal.json").toString(), DEVICE);
        List<String> cmd = new ArrayList<>(GoTool.javaCommand(
                "dev.fleetrelay.devicesim.JournalOpenProbeMain", javaDir.resolve("journal.json").toString(), DEVICE));
        cmd.add(1, "-Duser.language=" + language);
        cmd.add(2, "-Duser.country=" + country);
        GoTool.Result java = GoTool.run(null, Duration.ofMinutes(1), Map.of(), null, cmd.toArray(String[]::new));

        int expected = expect.equals("accept") ? 0 : 1;
        assertThat(go.exit()).as("Go verdict, stderr: %s", go.stderr()).isEqualTo(expected);
        assertThat(java.exit()).as("Java verdict under %s_%s, stderr: %s", language, country, java.stderr())
                .isEqualTo(expected);
        if (expected == 0) {
            assertThat(java.stdoutText()).isEqualTo(CANONICAL_EMPTY);
            assertThat(java.stdout()).isEqualTo(go.stdout());
        } else {
            assertThat(java.stderr()).startsWith("invalid journal; refusing execution: ");
        }
    }

    @Test
    void journalPathThatIsADirectoryFailsWithGosReadText() throws Exception {
        Path goPath = Files.createDirectories(tmp.resolve("go/journal.json"));
        Path javaPath = Files.createDirectories(tmp.resolve("java/journal.json"));
        assertSameOpenError(goPath, javaPath, "invalid journal; refusing execution: read ", ": is a directory");
    }

    @Test
    void unreadableJournalFailsWithGosOpenText() throws Exception {
        Path goPath = Files.createDirectories(tmp.resolve("go")).resolve("journal.json");
        Path javaPath = Files.createDirectories(tmp.resolve("java")).resolve("journal.json");
        for (Path p : List.of(goPath, javaPath)) {
            Files.writeString(p, CANONICAL_EMPTY, UTF_8);
            Files.setPosixFilePermissions(p, PosixFilePermissions.fromString("-w-------"));
        }
        assertThat(Files.isReadable(javaPath)).as("this test needs a non-root user").isFalse();
        assertSameOpenError(goPath, javaPath, "open ", ": permission denied");
    }

    static Stream<Arguments> goTextRows() {
        String entry = "{\"result\":1,\"detail\":\"d\",\"fingerprint\":\"" + "ab".repeat(32)
                + "\",\"sequence\":1,\"lease_epoch\":1,\"bogus\":true}";
        return Stream.of(
                Arguments.of("object, then a second object", utf8("{} {}")),
                Arguments.of("object, then garbage", utf8("{}x")),
                Arguments.of("object, then an unterminated string", utf8("{} \"abc")),
                Arguments.of("null, then a value", utf8("null 5")),
                Arguments.of("null, then garbage", utf8("null x")),
                Arguments.of("null directly followed by a letter", utf8("nullx")),
                Arguments.of("null directly followed by a digit", utf8("null5")),
                Arguments.of("null directly followed by an underscore", utf8("null_")),
                Arguments.of("object, then 0x00", utf8("{}\u0000")),
                Arguments.of("object, whitespace, then 0x00", utf8("{} \n\u0000 x")),
                Arguments.of("object, then an ill-formed UTF-8 byte", bytes(utf8("{} "), (byte) 0xFF)),
                Arguments.of("null, then an ill-formed UTF-8 byte", bytes(utf8("null"), (byte) 0xC0, (byte) 0xB1)),
                Arguments.of("unknown field, then 0x00 (the first value's error wins)", utf8("{\"x\":1}\u0000")),
                Arguments.of("null directly followed by a letter, then 0x00", utf8("nullx\u0000")),
                Arguments.of("null directly followed by an underscore, then 0xFF", bytes(utf8("null_ "), (byte) 0xFF)),
                Arguments.of("lone-surrogate detail, then 0x00 (Go decodes U+FFFD, then trailing data)",
                        utf8("{\"executed\":{\"a\":{\"detail\":\"\\ud800\"}},\"simulated_effects\":1}\u0000")),
                Arguments.of("unknown top-level field", utf8("{\"version\":1,\"x\":1}")),
                Arguments.of("unknown field inside an executed entry",
                        utf8("{\"version\":1,\"simulated_effects\":1,\"executed\":{\"a\":" + entry + "}}")),
                Arguments.of("unknown field whose name needs quoting", utf8("{\"a\\\"b\\n\\u2028\u00e9\":1}")));
    }

    /**
     * Review V0-A7-3 / R0-A7-5: anything after the value is Go's literal {@code journal has trailing data}, and an
     * unknown field is Go's {@code json: unknown field %q}, byte for byte with {@code journalcheck open}.
     */
    @ParameterizedTest(name = "{0}")
    @MethodSource("goTextRows")
    void trailingDataAndUnknownFieldsUseGosText(String name, byte[] json) throws Exception {
        Path goPath = Files.createDirectories(tmp.resolve("go")).resolve("journal.json");
        Path javaPath = Files.createDirectories(tmp.resolve("java")).resolve("journal.json");
        Files.write(goPath, json);
        Files.write(javaPath, json);
        GoTool.Result go = GoTool.run(Duration.ofMinutes(1),
                GoTool.journalcheck().toString(), "open", goPath.toString(), DEVICE);
        assertThat(go.exit()).as("Go rejects; stderr %s", go.stderr()).isEqualTo(1);
        try (DeviceState s = DeviceState.open(javaPath.toString(), DEVICE)) {
            throw new AssertionError("Java opened " + name + ": " + s.snapshot());
        } catch (DeviceState.JournalException e) {
            assertThat(e.getMessage()).isEqualTo(go.stderr().strip());
        }
    }

    /**
     * Review R0-A3-F1: a failed publish is Go's {@code *LinkError} text. Go's {@code os.Rename} answers a target that
     * is an existing directory with {@code EEXIST} without calling {@code rename(2)} (checked with a Go probe, which
     * printed {@code rename <temp> <dir>: file exists}); the process then fails closed.
     */
    @Test
    void aFailedRenameUsesGosLinkErrorText() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("rename"));
        try (DeviceState s = DeviceState.open(dir.resolve("journal.json").toString(), DEVICE)) {
            Path target = Files.createDirectories(dir.resolve("target.json"));
            Files.writeString(target.resolve("keep"), "x", UTF_8);
            s.setPath(target);
            DeviceState.Execution r = s.execute(Ctx.background(), DEVICE, 1, TestFixtures.command("cmd-1", 1, 1, 1), 0);
            assertThat(r.ack()).isNull();
            assertThat(r.failure().getMessage()).matches(Pattern.quote("rename " + dir + "/"
                    + NioJournalDisk.TEMP_PREFIX) + "[0-9]+ " + Pattern.quote(target + ": file exists"));
            assertThat(s.failed()).isTrue();
            try (Stream<Path> entries = Files.list(dir)) {
                assertThat(entries.map(p -> p.getFileName().toString()).sorted().toList())
                        .as("the temp file was removed").containsExactly("journal.json.lock", "target.json");
            }
        }
    }

    private static byte[] utf8(String s) {
        return s.getBytes(UTF_8);
    }

    private static byte[] bytes(byte[] head, byte... tail) {
        byte[] out = java.util.Arrays.copyOf(head, head.length + tail.length);
        System.arraycopy(tail, 0, out, head.length, tail.length);
        return out;
    }

    /** Review R2-ERRNO-NIO: a symlink loop at the journal path is Go's ELOOP text, without the JDK's suffix. */
    @Test
    void symlinkLoopFailsWithGosOpenText() throws Exception {
        Path goPath = Files.createDirectories(tmp.resolve("go")).resolve("journal.json");
        Path javaPath = Files.createDirectories(tmp.resolve("java")).resolve("journal.json");
        Files.createSymbolicLink(goPath, goPath.getFileName());
        Files.createSymbolicLink(javaPath, javaPath.getFileName());
        assertSameOpenError(goPath, javaPath, "open ", ": too many levels of symbolic links");
    }

    /**
     * Review V2-P-R2-1: a rename(2) failure is Go's *LinkError text with Go's errno string (here ENOENT for a temp that
     * is gone), not the java.nio message.
     */
    @Test
    void aRenameErrnoUsesGosLinkErrorText() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("rename-errno"));
        Path gone = dir.resolve(NioJournalDisk.TEMP_PREFIX + "1");
        Path target = dir.resolve("journal.json");
        java.io.IOException e = org.junit.jupiter.api.Assertions.assertThrows(java.io.IOException.class,
                () -> NioJournalDisk.INSTANCE.move(new JournalDisk.Temp(gone, -1), target));
        assertThat(e.getMessage()).isEqualTo("rename " + gone + " " + target + ": no such file or directory");
    }

    private static void assertSameOpenError(Path goPath, Path javaPath, String prefix, String suffix) {
        GoTool.Result go = GoTool.run(Duration.ofMinutes(1),
                GoTool.journalcheck().toString(), "open", goPath.toString(), DEVICE);
        assertThat(go.exit()).isEqualTo(1);
        String goText = go.stderr().strip();
        assertThat(goText).isEqualTo(prefix + goPath + suffix);
        String javaText = null;
        try (DeviceState s = DeviceState.open(javaPath.toString(), DEVICE)) {
            throw new AssertionError("Java opened " + javaPath + ": " + s.snapshot());
        } catch (DeviceState.JournalException e) {
            javaText = e.getMessage();
        }
        assertThat(javaText).isEqualTo(prefix + javaPath + suffix);
        // The lock was released on the failure path: a second open fails with the same text, not "already owned".
        try (DeviceState s = DeviceState.open(javaPath.toString(), DEVICE)) {
            throw new AssertionError("Java opened " + javaPath + " on retry");
        } catch (DeviceState.JournalException e) {
            assertThat(e.getMessage()).isEqualTo(javaText);
        }
    }
}
