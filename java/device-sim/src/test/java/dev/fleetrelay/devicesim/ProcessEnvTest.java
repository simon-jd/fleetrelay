package dev.fleetrelay.devicesim;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.json.GoJson;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.databind.JsonNode;

/**
 * Byte-exact environment (review R0-A7-1, V0-A7-1, R0-A7-2, V0-A7-2). Go's {@code os.Getenv} returns raw bytes; the
 * JVM decodes the environment with the locale's {@code sun.jnu.encoding}. The simulator reads
 * {@code /proc/self/environ}, decodes valid UTF-8 itself (so the POSIX locale no longer mangles {@code DEVICE_ID}), and
 * fails closed (exit 1, {@code open execution journal}) when {@code DEVICE_JOURNAL_PATH} cannot be addressed byte for
 * byte or {@code DEVICE_ID} is not valid UTF-8. It never opens or locks a different file than the configured one.
 */
@Timeout(value = 3, unit = TimeUnit.MINUTES)
class ProcessEnvTest {

    private static final String MAIN = "dev.fleetrelay.devicesim.DeviceSimApplication";
    private static final Duration CHILD = Duration.ofSeconds(60);

    @TempDir
    Path tmp;

    // -------------------------------------------------------------------------------------------------------------
    // Unit: parsing and the fail-closed rule.

    @Test
    void parseKeepsRawBytesAndTheFirstEntryForAKey() {
        byte[] environ = bytes("A=1", "B=", "NOEQ", "C=x=y", "A=2", "DEVICE_ID=\u00e9");
        ProcessEnv env = ProcessEnv.parse(environ);
        Map<String, String> values = env.values();
        assertThat(values).containsEntry("A", "1").containsEntry("B", "").containsEntry("C", "x=y")
                .containsEntry("DEVICE_ID", "\u00e9").doesNotContainKey("NOEQ");
        assertThat(env.raw("DEVICE_ID")).containsExactly(0xC3, 0xA9);
        assertThat(env.problem(UTF_8)).isNull();
        assertThat(env.problem(StandardCharsets.US_ASCII)).as("DEVICE_ID needs only valid UTF-8").isNull();
    }

    @Test
    void journalPathMustBeValidUtf8AndRepresentableInTheFileNameEncoding() {
        assertThat(ProcessEnv.parse(bytes("DEVICE_JOURNAL_PATH=/tmp/j.json")).problem(StandardCharsets.US_ASCII))
                .isNull();
        ProcessEnv accent = ProcessEnv.parse(bytes("DEVICE_JOURNAL_PATH=/tmp/journ\u00e9.json"));
        assertThat(accent.problem(UTF_8)).isNull();
        assertThat(accent.problem(StandardCharsets.US_ASCII))
                .startsWith("DEVICE_JOURNAL_PATH cannot be represented in the JVM file name encoding US-ASCII");
        ProcessEnv ff = ProcessEnv.parse(concat("DEVICE_JOURNAL_PATH=/tmp/journ".getBytes(UTF_8),
                new byte[] {(byte) 0xFF}, ".json".getBytes(UTF_8)));
        assertThat(ff.problem(UTF_8)).isEqualTo("DEVICE_JOURNAL_PATH is not valid UTF-8; this JVM cannot open that exact path");
        assertThat(ff.values().get("DEVICE_JOURNAL_PATH")).isEqualTo("/tmp/journ\uFFFD.json");
        ProcessEnv id = ProcessEnv.parse(concat("DEVICE_ID=dev".getBytes(UTF_8), new byte[] {(byte) 0xC0, (byte) 0xB1}));
        assertThat(id.problem(UTF_8)).isEqualTo("DEVICE_ID is not valid UTF-8; a DeviceHello with it cannot be marshaled");
        assertThat(ProcessEnv.parse(new byte[0]).problem(UTF_8)).isNull();
    }

    /** load() reads the kernel's bytes: byte-exact, and equal to a parse of /proc/self/environ. */
    @Test
    void loadReadsProcSelfEnvironAndIsByteExact() throws Exception {
        ProcessEnv env = ProcessEnv.load();
        assertThat(env.byteExact()).as("not the System.getenv fallback").isTrue();
        assertThat(env.source()).isEqualTo(ProcessEnv.PROC_ENVIRON);
        assertThat(env.values()).isEqualTo(ProcessEnv.parse(Files.readAllBytes(ProcessEnv.PROC_ENVIRON)).values());
        assertThat(env.values()).containsEntry("PATH", System.getenv("PATH"));
    }

    /** The injected environ file wins over the JVM view: its raw 0xFF byte is seen and fails closed. */
    @Test
    void loadUsesTheEnvironBytesNotTheJvmView() throws Exception {
        Path environ = tmp.resolve("environ");
        Files.write(environ, concat("DEVICE_JOURNAL_PATH=/tmp/journ".getBytes(UTF_8), new byte[] {(byte) 0xFF},
                ".json".getBytes(UTF_8)));
        ProcessEnv env = ProcessEnv.load(environ, Map.of("DEVICE_JOURNAL_PATH", "/tmp/journ\uFFFD.json"));
        assertThat(env.byteExact()).isTrue();
        assertThat(env.raw("DEVICE_JOURNAL_PATH")).contains((byte) 0xFF);
        assertThat(env.problem(UTF_8)).isEqualTo("DEVICE_JOURNAL_PATH is not valid UTF-8; this JVM cannot open that exact path");
    }

    /**
     * Review R1-ENV-R1-1: when /proc/self/environ cannot be read (missing, or EACCES for a non-dumpable process), only
     * the JVM-decoded view is left. A journal path then fails closed, and so does a DEVICE_ID holding U+FFFD; memory
     * mode with a clean DEVICE_ID still starts.
     */
    @Test
    void unreadableEnvironFallsBackOnlyWhereNoExactBytesAreNeeded() throws Exception {
        Path missing = tmp.resolve("missing-environ");
        ProcessEnv path = ProcessEnv.load(missing, Map.of("DEVICE_JOURNAL_PATH", "/tmp/journ\uFFFD.json"));
        assertThat(path.byteExact()).isFalse();
        assertThat(path.problem(UTF_8)).isEqualTo("cannot read " + missing
                + ": no such file or directory; the exact bytes of DEVICE_JOURNAL_PATH are unknown");
        assertThat(ProcessEnv.load(missing, Map.of("DEVICE_JOURNAL_PATH", "/tmp/plain.json")).problem(UTF_8))
                .as("even an ASCII path: its bytes cannot be confirmed").isNotNull();
        String notAscii = "cannot read " + missing + ": no such file or directory; DEVICE_ID is not ASCII and its "
                + "exact bytes are unknown";
        assertThat(ProcessEnv.load(missing, Map.of("DEVICE_ID", "dev\uFFFD")).problem(UTF_8)).isEqualTo(notAscii);
        // Review R2-ENV-SINGLEBYTE / V2-ENV-R2-1: an ISO-8859-1 JVM decodes C3 A9 as two characters and never yields
        // U+FFFD, so any non-ASCII id fails closed when the bytes cannot be confirmed.
        assertThat(ProcessEnv.load(missing, Map.of("DEVICE_ID", "vacuum-floor-\u00c3\u00a9")).problem(UTF_8))
                .isEqualTo(notAscii);
        assertThat(ProcessEnv.load(missing, Map.of("DEVICE_ID", "dev\u00ff")).problem(UTF_8)).isEqualTo(notAscii);
        assertThat(ProcessEnv.load(missing, Map.of("DEVICE_ID", "vacuum-floor-2")).problem(UTF_8)).isNull();
        assertThat(ProcessEnv.load(missing, Map.of()).values()).isEmpty();

        Path denied = tmp.resolve("denied-environ");
        Files.write(denied, bytes("DEVICE_JOURNAL_PATH=/tmp/j.json"));
        Files.setPosixFilePermissions(denied, java.nio.file.attribute.PosixFilePermissions.fromString("---------"));
        ProcessEnv deniedEnv = ProcessEnv.load(denied, Map.of("DEVICE_JOURNAL_PATH", "/tmp/j.json"));
        if (Files.isReadable(denied)) {
            // Root reads a mode-000 file, so there is no EACCES to observe; the bytes are then exact.
            assertThat(deniedEnv.byteExact()).isTrue();
            assertThat(deniedEnv.problem(UTF_8)).isNull();
        } else {
            assertThat(deniedEnv.problem(UTF_8)).isEqualTo("cannot read " + denied
                    + ": permission denied; the exact bytes of DEVICE_JOURNAL_PATH are unknown");
        }
    }

    // -------------------------------------------------------------------------------------------------------------
    // Child JVMs.

    /** A valid journal at a byte path with 0xFF: Go would open and lock exactly it; Java refuses to start. */
    @Test
    void nonUtf8JournalPathFailsClosedAndTouchesNothing() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("ff"));
        String journal = "{\"version\":1,\"device_id\":\"sim-1\",\"last_sequence\":0,\"lease_epoch\":0,"
                + "\"simulated_effects\":0,\"executed\":{}}";
        List<String> cmd = new ArrayList<>(List.of("/bin/sh", "-c",
                "p=\"$1$(printf '\\377').json\"; printf '%s' \"$2\" > \"$p\"; shift 2; "
                        + "DEVICE_JOURNAL_PATH=\"$p\"; export DEVICE_JOURNAL_PATH; exec \"$@\"",
                "sh", dir + "/journ", journal));
        cmd.addAll(GoTool.javaCommand(MAIN));
        Child c = run(cmd, Map.of("LANG", "C.UTF-8", "DEVICE_ID", "sim-1", "GATEWAY_GRPC_ADDR", "127.0.0.1:1"));
        assertOpenExecutionJournal(c, "DEVICE_JOURNAL_PATH is not valid UTF-8; this JVM cannot open that exact path");
        try (Stream<Path> entries = Files.list(dir)) {
            assertThat(entries.toList()).as("only the configured journal; no lock, no U+FFFD file").hasSize(1);
        }
    }

    /**
     * POSIX locale (no LANG, no LC_*): the JVM's own decoding is ASCII, yet a valid UTF-8 DEVICE_ID is used as Go uses
     * it, so the Go-compatible journal written for that device is accepted.
     */
    @Test
    void posixLocaleStillUsesTheUtf8DeviceIdLikeGo() throws Exception {
        String device = "vacuum-floor-\u00e9";
        Path journal = tmp.resolve("posix-journal.json");
        Snapshot one = Snapshot.fresh(device).withExecution("cmd-a",
                new CachedResult(1, DeviceState.SUCCEEDED_DETAIL, "ab".repeat(32), 4, 2), 4, 2);
        Files.write(journal, JournalCodec.encode(one));
        Path goCopy = tmp.resolve("go-posix-journal.json");
        Files.write(goCopy, JournalCodec.encode(one));
        GoTool.Result go = GoTool.run(CHILD, GoTool.journalcheck().toString(), "open", goCopy.toString(), device);
        assertThat(go.exit()).as("Go accepts the journal for %s: %s", device, go.stderr()).isZero();

        GoTool.Result settings = GoTool.run(null, CHILD, Map.of(), null,
                posix(List.of(javaBinary(), "-XshowSettings:properties", "-version")).toArray(String[]::new));
        assertThat(settings.stderr()).as("the child JVM really decodes the environment as ASCII")
                .contains("sun.jnu.encoding = ANSI_X3.4-1968");

        List<String> cmd = posix(List.of("DEVICE_ID=" + device, "DEVICE_JOURNAL_PATH=" + journal,
                "GATEWAY_GRPC_ADDR=127.0.0.1:1"));
        cmd.addAll(GoTool.javaCommand(MAIN));
        Child c = runUntil(cmd, "\"device disconnected\"");
        assertThat(c.stdout()).as("journal accepted; stderr %s", c.stderr()).contains("\"device disconnected\"")
                .doesNotContain("open execution journal");
    }

    /** POSIX locale and a non-ASCII path: a Go-shaped refusal, not an uncaught InvalidPathException. */
    @Test
    void posixLocaleNonAsciiJournalPathFailsClosedWithoutAStackTrace() throws Exception {
        Path dir = Files.createDirectories(tmp.resolve("posix-path"));
        List<String> cmd = posix(List.of("DEVICE_ID=sim-1", "DEVICE_JOURNAL_PATH=" + dir + "/journ\u00e9.json",
                "GATEWAY_GRPC_ADDR=127.0.0.1:1"));
        cmd.addAll(GoTool.javaCommand(MAIN));
        Child c = run(cmd, Map.of());
        assertOpenExecutionJournal(c, "DEVICE_JOURNAL_PATH cannot be represented in the JVM file name encoding "
                + "US-ASCII (sun.jnu.encoding); run with a UTF-8 locale such as LANG=C.UTF-8");
        assertThat(c.stderr()).doesNotContain("Exception");
        try (Stream<Path> entries = Files.list(dir)) {
            assertThat(entries.toList()).isEmpty();
        }
    }

    /**
     * Review R2-TZ-CRASH / V2-SLOGERRNO-1: under the POSIX locale a non-ASCII TZ cannot be a JVM path. Go finds no zone
     * file and logs UTC; the simulator does the same and runs, instead of crashing in Slog before main's first line.
     */
    @Test
    void posixLocaleNonAsciiTzRunsAndLogsUtcLikeGo() throws Exception {
        List<String> cmd = posix(List.of("TZ=Asia/T\u00f6kyo", "DEVICE_ID=sim-1", "GATEWAY_GRPC_ADDR=127.0.0.1:1"));
        cmd.addAll(GoTool.javaCommand(MAIN));
        Child c = runUntil(cmd, "\"device disconnected\"");
        assertThat(c.stderr()).doesNotContain("Exception");
        assertThat(firstSlogTime(c)).as("stdout %s", c.stdout()).endsWith("Z");
    }

    /**
     * Review V2-SLOGERRNO-3, R2-TEST-NITS: the zone main's no-argument Slog.stdout() picks from this process's TZ:
     * TZ='' is UTC (Go's rule) and TZ=Asia/Tokyo is +09:00, whatever the host's own zone.
     */
    @Test
    void mainLogsInTheZoneGoWouldPickFromTz() throws Exception {
        for (String[] row : new String[][] {{"", "Z"}, {"Asia/Tokyo", "+09:00"}}) {
            List<String> cmd = new ArrayList<>(List.of("env", "TZ=" + row[0], "DEVICE_ID=sim-1",
                    "GATEWAY_GRPC_ADDR=127.0.0.1:1"));
            cmd.addAll(GoTool.javaCommand(MAIN));
            Child c = runUntil(cmd, "\"device disconnected\"");
            assertThat(firstSlogTime(c)).as("TZ=%s; stdout %s", row[0], c.stdout()).endsWith(row[1]);
        }
    }

    private static String firstSlogTime(Child c) {
        String first = c.stdout().lines().findFirst().orElseThrow(() -> new AssertionError("no slog line: " + c));
        return GoJson.mapper().readTree(first).get("time").asString();
    }

    @Test
    void nonUtf8DeviceIdFailsClosed() throws Exception {
        List<String> cmd = new ArrayList<>(List.of("/bin/sh", "-c",
                "DEVICE_ID=\"dev$(printf '\\377')\"; export DEVICE_ID; exec \"$@\"", "sh"));
        cmd.addAll(GoTool.javaCommand(MAIN));
        Child c = run(cmd, Map.of("GATEWAY_GRPC_ADDR", "127.0.0.1:1"));
        assertOpenExecutionJournal(c, "DEVICE_ID is not valid UTF-8; a DeviceHello with it cannot be marshaled");
    }

    // -------------------------------------------------------------------------------------------------------------
    // helpers

    private record Child(int exit, String stdout, String stderr) {}

    private static void assertOpenExecutionJournal(Child c, String error) {
        assertThat(c.exit()).as("exit; stdout %s stderr %s", c.stdout(), c.stderr()).isEqualTo(1);
        List<String> lines = c.stdout().lines().toList();
        assertThat(lines).hasSize(1);
        JsonNode line = GoJson.mapper().readTree(lines.get(0));
        assertThat(line.get("level").asString()).isEqualTo("ERROR");
        assertThat(line.get("msg").asString()).isEqualTo("open execution journal");
        assertThat(line.get("error").asString()).isEqualTo(error);
    }

    private static String javaBinary() {
        return Path.of(System.getProperty("java.home"), "bin", "java").toString();
    }

    /** {@code env -i PATH=...} followed by the given assignments and command: the POSIX locale. */
    private static List<String> posix(List<String> rest) {
        List<String> cmd = new ArrayList<>(List.of("env", "-i", "PATH=" + System.getenv("PATH")));
        cmd.addAll(rest);
        return cmd;
    }

    private static Child run(List<String> cmd, Map<String, String> env) throws Exception {
        ProcessBuilder pb = new ProcessBuilder(cmd);
        pb.environment().keySet().removeIf(k -> k.startsWith("DEVICE_") || k.equals("SIM_EXIT_AFTER_PERSIST")
                || k.equals("DROP_FIRST_ACK") || k.equals("ADAPTER_DELAY_MS"));
        pb.environment().putAll(env);
        Process p = pb.start();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        ByteArrayOutputStream err = new ByteArrayOutputStream();
        Thread to = pump(p.getInputStream(), out);
        Thread te = pump(p.getErrorStream(), err);
        try {
            p.getOutputStream().close();
            long deadline = System.nanoTime() + CHILD.toNanos();
            while (!p.waitFor(20, TimeUnit.MILLISECONDS)) {
                synchronized (out) {
                    // Failing closed means exiting before the reconnect loop; a started simulator fails at once.
                    assertThat(out.toString(UTF_8)).as("the simulator started instead of failing closed")
                            .doesNotContain("\"device disconnected\"");
                }
                assertThat(System.nanoTime()).as("child exited within " + CHILD).isLessThan(deadline);
            }
            to.join(5000);
            te.join(5000);
            synchronized (out) {
                return new Child(p.exitValue(), out.toString(UTF_8), err.toString(UTF_8));
            }
        } finally {
            p.descendants().forEach(ProcessHandle::destroyForcibly);
            p.destroyForcibly();
            p.waitFor(10, TimeUnit.SECONDS);
        }
    }

    /** Runs until stdout contains {@code marker} (or the child exits), then kills it. */
    private static Child runUntil(List<String> cmd, String marker) throws Exception {
        Process p = new ProcessBuilder(cmd).start();
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        ByteArrayOutputStream err = new ByteArrayOutputStream();
        Thread to = pump(p.getInputStream(), out);
        Thread te = pump(p.getErrorStream(), err);
        try {
            long deadline = System.nanoTime() + CHILD.toNanos();
            while (System.nanoTime() < deadline && p.isAlive()) {
                synchronized (out) {
                    if (out.toString(UTF_8).contains(marker)) {
                        break;
                    }
                }
                Thread.sleep(20);
            }
        } finally {
            p.descendants().forEach(ProcessHandle::destroyForcibly);
            p.destroyForcibly();
            p.waitFor(10, TimeUnit.SECONDS);
            to.join(5000);
            te.join(5000);
        }
        synchronized (out) {
            return new Child(p.exitValue(), out.toString(UTF_8), err.toString(UTF_8));
        }
    }

    private static Thread pump(java.io.InputStream in, ByteArrayOutputStream sink) {
        return Thread.ofPlatform().daemon().start(() -> {
            byte[] buf = new byte[8192];
            try (in) {
                int n;
                while ((n = in.read(buf)) >= 0) {
                    synchronized (sink) {
                        sink.write(buf, 0, n);
                    }
                }
            } catch (java.io.IOException ignored) {
                // The child was killed.
            }
        });
    }

    private static byte[] bytes(String... entries) {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        for (String e : entries) {
            b.writeBytes(e.getBytes(UTF_8));
            b.write(0);
        }
        return b.toByteArray();
    }

    private static byte[] concat(byte[]... parts) {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        for (byte[] p : parts) {
            b.writeBytes(p);
        }
        b.write(0);
        return b.toByteArray();
    }
}
