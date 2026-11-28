package dev.fleetrelay.devicesim;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.fail;

import dev.fleetrelay.core.json.GoJson;
import java.io.BufferedReader;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.regex.Pattern;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.io.TempDir;
import tools.jackson.databind.JsonNode;

/**
 * S5 (design "S5 OwnerLockInteropTest", amendments A10, A11): the Java owner lock is {@code flock(2)} on
 * {@code <journal>.lock}, the same lock the Go simulator takes, so the two runtimes exclude each other.
 *
 * <ul>
 *   <li>While Go {@code lockprobe hold} holds the lock, the Java simulator process exits 1 with the single slog line
 *       {@code open execution journal} / {@code journal already owned: resource temporarily unavailable}, for an
 *       absolute journal path and for a bare {@code journal.json} resolved against the working directory.
 *   <li>While an in-process {@link DeviceState} holds the lock, Go {@code lockprobe try} (Go's
 *       {@code openDeviceState}) reports {@code journal already owned:}, and a second Java process exits 1 with the
 *       same text. After {@code close}, the same Go probe acquires the lock, which proves the probe works.
 *   <li>After the Go holder exits, a Java open succeeds.
 * </ul>
 */
@Timeout(value = 5, unit = TimeUnit.MINUTES)
class OwnerLockInteropTest {

    private static final String OWNED = "journal already owned: resource temporarily unavailable";
    private static final String DEVICE = "sim-1";
    private static final Duration CHILD_TIMEOUT = Duration.ofSeconds(60);
    private static final Pattern RFC3339_NANO =
            Pattern.compile("\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d*[1-9])?(Z|[+-]\\d{2}:\\d{2})");
    /** The whole stdout: one slog line, keys time, level, msg, error, and nothing else. */
    private static final Pattern OWNED_LINE = Pattern.compile("\\{\"time\":\"[^\"]+\",\"level\":\"ERROR\","
            + "\"msg\":\"open execution journal\",\"error\":\"" + Pattern.quote(OWNED) + "\"}\n");

    @TempDir
    Path tmp;

    @Test
    void goHolderMakesJavaSimulatorExitOne() throws Exception {
        Path journal = tmp.resolve("journal.json");
        Path lockFile = tmp.resolve("journal.json.lock");
        Process hold = startHold(lockFile);
        try {
            // The Java process sees Go's flock: absolute path ...
            Child absolute = runSimulator(null, journal.toString());
            assertOwnedExit(absolute);
            // ... and a bare relative path, whose lock is journal.json.lock in the working directory (A11).
            Child relative = runSimulator(tmp, "journal.json");
            assertOwnedExit(relative);

            // In process, the same text.
            assertThatThrownBy(() -> DeviceState.open(journal.toString(), DEVICE))
                    .isInstanceOf(DeviceState.JournalException.class)
                    .hasMessage(OWNED);

            assertThat(hold.isAlive()).as("Go holder still holds the lock").isTrue();
            assertThat(Files.exists(journal)).as("no journal written by a process that did not get the lock")
                    .isFalse();
            assertThat(Files.isRegularFile(lockFile)).isTrue();

            hold.getOutputStream().close();
            assertThat(hold.waitFor(30, TimeUnit.SECONDS)).as("Go holder exits on stdin EOF").isTrue();
            assertThat(hold.exitValue()).isZero();
        } finally {
            stop(hold);
        }

        // Released: Java now acquires it, and the lock file is kept.
        try (DeviceState state = DeviceState.open(journal.toString(), DEVICE)) {
            assertThat(state.persistent()).isTrue();
            assertThat(state.snapshot().effects()).isZero();
        }
        assertThat(Files.isRegularFile(lockFile)).isTrue();
    }

    @Test
    void javaHolderExcludesGoAndASecondJavaProcess() throws Exception {
        Path journal = tmp.resolve("journal.json");
        Path lockprobe = GoTool.lockprobe();
        try (DeviceState state = DeviceState.open(journal.toString(), DEVICE)) {
            GoTool.Result owned = GoTool.run(CHILD_TIMEOUT, lockprobe.toString(), "try", journal.toString(), DEVICE);
            assertThat(owned.exit()).as("Go try while Java holds; stdout %s stderr %s", owned.stdoutText(),
                    owned.stderr()).isZero();
            assertThat(owned.stdoutText()).contains("journal already owned:");
            // Go's own text equals the text Java writes for the same errno.
            assertThat(owned.stdoutText()).isEqualTo(OWNED + "\n");

            Child second = runSimulator(null, journal.toString());
            assertOwnedExit(second);

            assertThat(state.snapshot().effects()).isZero();
            assertThat(state.failed()).isFalse();
        }

        // Control: the same probe acquires the lock once Java has released it.
        GoTool.Result acquired = GoTool.run(CHILD_TIMEOUT, lockprobe.toString(), "try", journal.toString(), DEVICE);
        assertThat(acquired.exit()).as("Go try after Java close; stdout %s stderr %s", acquired.stdoutText(),
                acquired.stderr()).isEqualTo(1);
        assertThat(acquired.stdoutText()).isEqualTo("acquired\n");

        // And Java acquires it again after the Go probe exited.
        try (DeviceState again = DeviceState.open(journal.toString(), DEVICE)) {
            assertThat(again.persistent()).isTrue();
        }
    }

    /**
     * Review R0-a4-F1 / V0-F1: the running simulator process is the holder, not an in-process DeviceState. While it
     * sits in its reconnect loop, Go {@code openDeviceState} and a second simulator are refused. SIGHUP keeps its
     * default action, as in Go (review R0-A7-3): it is not caught, the process dies by the signal, and the kernel
     * releases the lock with the process, so Go then acquires it.
     */
    @Test
    void runningJavaSimulatorHoldsTheLockUntilItDies() throws Exception {
        Path journal = tmp.resolve("journal.json");
        Path lockprobe = GoTool.lockprobe();
        // Started with SIGHUP at its default action, whatever the build inherited (nohup ignores it).
        Process holder = startRunningSimulator(journal, "--default-signal=HUP");
        try {
            GoTool.Result owned = GoTool.run(CHILD_TIMEOUT, lockprobe.toString(), "try", journal.toString(), DEVICE);
            assertThat(owned.exit()).as("Go try while the simulator process holds; stdout %s stderr %s",
                    owned.stdoutText(), owned.stderr()).isZero();
            assertThat(owned.stdoutText()).isEqualTo(OWNED + "\n");

            assertOwnedExit(runSimulator(null, journal.toString()));
            assertThat(holder.isAlive()).as("the holder is still running").isTrue();

            assertThat(signalMask(holder.pid(), "SigIgn:") & 1L).as("SIGHUP not ignored").isZero();
            long caught = signalMask(holder.pid(), "SigCgt:");
            assertThat(caught & 1L).as("SIGHUP is not caught (SigCgt %s)", Long.toHexString(caught)).isZero();
            assertThat(caught & (1L << 14)).as("SIGTERM is caught by GoSignal (SigCgt %s)", Long.toHexString(caught))
                    .isNotZero();
            Process kill = new ProcessBuilder("kill", "-HUP", Long.toString(holder.pid())).start();
            assertThat(kill.waitFor(10, TimeUnit.SECONDS)).isTrue();
            assertThat(kill.exitValue()).isZero();
            assertThat(holder.waitFor(30, TimeUnit.SECONDS)).as("SIGHUP ended the simulator").isTrue();
            assertThat(holder.exitValue()).as("128 + SIGHUP").isEqualTo(129);
        } finally {
            if (holder.isAlive()) {
                holder.destroyForcibly();
                holder.waitFor(10, TimeUnit.SECONDS);
            }
        }
        GoTool.Result acquired = GoTool.run(CHILD_TIMEOUT, lockprobe.toString(), "try", journal.toString(), DEVICE);
        assertThat(acquired.exit()).as("Go try after the holder died; stdout %s stderr %s", acquired.stdoutText(),
                acquired.stderr()).isEqualTo(1);
        assertThat(acquired.stdoutText()).isEqualTo("acquired\n");
    }

    // ---------------------------------------------------------------------------------------------------------------
    // helpers
    // ---------------------------------------------------------------------------------------------------------------

    /**
     * Review V2-HUP-NOHUP-1: a SIGHUP that is ignored at start stays ignored, as in Go (os/signal leaves an ignored
     * SIGHUP ignored). The simulator survives SIGHUP and keeps the lock; SIGTERM then ends it with exit 0, and the lock
     * is released with the process.
     */
    @Test
    void anInheritedIgnoredSighupStaysIgnoredLikeGo() throws Exception {
        Path journal = tmp.resolve("journal.json");
        Path lockprobe = GoTool.lockprobe();
        Process holder = startRunningSimulator(journal, "--ignore-signal=HUP");
        try {
            assertThat(signalMask(holder.pid(), "SigIgn:") & 1L).as("SIGHUP inherited as ignored").isNotZero();
            sendSignal("-HUP", holder.pid());
            assertThat(holder.waitFor(2, TimeUnit.SECONDS)).as("still running after an ignored SIGHUP").isFalse();
            GoTool.Result owned = GoTool.run(CHILD_TIMEOUT, lockprobe.toString(), "try", journal.toString(), DEVICE);
            assertThat(owned.exit()).as("lock still held; stdout %s", owned.stdoutText()).isZero();
            sendSignal("-TERM", holder.pid());
            assertThat(holder.waitFor(30, TimeUnit.SECONDS)).as("SIGTERM ended the simulator").isTrue();
            assertThat(holder.exitValue()).as("SIGTERM is a clean exit, as in Go").isZero();
        } finally {
            if (holder.isAlive()) {
                holder.destroyForcibly();
                holder.waitFor(10, TimeUnit.SECONDS);
            }
        }
        GoTool.Result acquired = GoTool.run(CHILD_TIMEOUT, lockprobe.toString(), "try", journal.toString(), DEVICE);
        assertThat(acquired.exit()).isEqualTo(1);
        assertThat(acquired.stdoutText()).isEqualTo("acquired\n");
    }

    private static void sendSignal(String signal, long pid) throws Exception {
        Process kill = new ProcessBuilder("kill", signal, Long.toString(pid)).start();
        assertThat(kill.waitFor(10, TimeUnit.SECONDS)).isTrue();
        assertThat(kill.exitValue()).isZero();
    }

    /**
     * Starts the simulator against a dead gateway, with {@code env <hupMode>} setting the SIGHUP disposition it
     * starts with, and returns once it is in its reconnect loop (lock held). {@code env} execs the JVM in place, so
     * the process id is the simulator's.
     */
    private static Process startRunningSimulator(Path journal, String hupMode) throws Exception {
        List<String> cmd = new ArrayList<>(List.of("env", hupMode));
        cmd.addAll(GoTool.javaCommand("dev.fleetrelay.devicesim.DeviceSimApplication"));
        ProcessBuilder pb = new ProcessBuilder(cmd);
        Map<String, String> env = pb.environment();
        env.remove("ADAPTER_DELAY_MS");
        env.remove("DROP_FIRST_ACK");
        env.remove("SIM_EXIT_AFTER_PERSIST");
        env.put("DEVICE_JOURNAL_PATH", journal.toString());
        env.put("DEVICE_ID", DEVICE);
        env.put("GATEWAY_GRPC_ADDR", "127.0.0.1:1");
        Process p = pb.start();
        try {
            Capture out = new Capture(p.getInputStream());
            Capture err = new Capture(p.getErrorStream());
            p.getOutputStream().close();
            long deadline = System.nanoTime() + CHILD_TIMEOUT.toNanos();
            while (!out.text().contains("\"device disconnected\"")) {
                if (!p.isAlive() || System.nanoTime() > deadline) {
                    fail("the simulator did not reach its reconnect loop (alive " + p.isAlive() + "):\n" + out.text()
                            + "\nstderr:\n" + err.text());
                }
                Thread.sleep(20);
            }
            return p;
        } catch (Throwable t) {
            p.destroyForcibly();
            p.waitFor(10, TimeUnit.SECONDS);
            throw t;
        }
    }

    /** A signal mask line of {@code /proc/<pid>/status} ({@code SigCgt:}, {@code SigIgn:}): bit n-1 is signal n. */
    private static long signalMask(long pid, String field) throws IOException {
        for (String line : Files.readAllLines(Path.of("/proc", Long.toString(pid), "status"))) {
            if (line.startsWith(field)) {
                return Long.parseUnsignedLong(line.substring(field.length()).strip(), 16);
            }
        }
        throw new AssertionError("no " + field + " line for pid " + pid);
    }

    private static void assertOwnedExit(Child child) {
        String out = child.stdout();
        assertThat(child.exit()).as("simulator exit; stdout %s stderr %s", out, child.stderr()).isEqualTo(1);
        assertThat(out).as("stdout is exactly one line").endsWith("\n");
        assertThat(out.lines().toList()).as("stdout lines").hasSize(1);
        assertThat(out).matches(OWNED_LINE);

        JsonNode line = GoJson.mapper().readTree(out.strip());
        List<String> keys = new ArrayList<>();
        line.properties().forEach(e -> keys.add(e.getKey()));
        assertThat(keys).containsExactly("time", "level", "msg", "error");
        assertThat(line.get("level").asString()).isEqualTo("ERROR");
        assertThat(line.get("msg").asString()).isEqualTo("open execution journal");
        assertThat(line.get("error").asString()).isEqualTo(OWNED);
        assertThat(line.get("time").asString()).matches(RFC3339_NANO);
    }

    /** {@code lockprobe hold <lockfile>}, returned once it has printed {@code locked}; stdin stays open. */
    private static Process startHold(Path lockFile) throws Exception {
        ProcessBuilder pb = new ProcessBuilder(GoTool.lockprobe().toString(), "hold", lockFile.toString());
        Process p = pb.start();
        try {
            CompletableFuture<byte[]> err = GoTool.drain(p.getErrorStream());
            BufferedReader out = new BufferedReader(new InputStreamReader(p.getInputStream(), StandardCharsets.UTF_8));
            CompletableFuture<String> first = CompletableFuture.supplyAsync(() -> {
                try {
                    return out.readLine();
                } catch (IOException e) {
                    return null;
                }
            }, runnable -> Thread.ofPlatform().daemon().start(runnable));
            String line;
            try {
                line = first.get(30, TimeUnit.SECONDS);
            } catch (TimeoutException e) {
                throw new AssertionError("lockprobe hold did not report the lock within 30 s");
            }
            if (!"locked".equals(line)) {
                p.waitFor(10, TimeUnit.SECONDS);
                throw new AssertionError("lockprobe hold printed " + line + " (alive " + p.isAlive() + ", stderr "
                        + new String(err.getNow(new byte[0]), StandardCharsets.UTF_8) + ")");
            }
            return p;
        } catch (Throwable t) {
            stop(p);
            throw t;
        }
    }

    private static void stop(Process p) throws InterruptedException {
        try {
            p.getOutputStream().close();
        } catch (IOException ignored) {
            // Already closed.
        }
        if (!p.waitFor(10, TimeUnit.SECONDS)) {
            p.destroyForcibly();
            p.waitFor(10, TimeUnit.SECONDS);
        }
    }

    /** A finished simulator process. */
    private record Child(int exit, String stdout, String stderr) {}

    /**
     * Runs {@code DeviceSimApplication} in a child JVM against a dead gateway. Returns when it exits; fails at once if
     * it reaches the reconnect loop (it got the lock), and kills it on every path.
     */
    private static Child runSimulator(Path workingDir, String journalPath) throws Exception {
        ProcessBuilder pb = new ProcessBuilder(GoTool.javaCommand("dev.fleetrelay.devicesim.DeviceSimApplication"));
        if (workingDir != null) {
            pb.directory(workingDir.toFile());
        }
        Map<String, String> env = pb.environment();
        env.remove("ADAPTER_DELAY_MS");
        env.remove("DROP_FIRST_ACK");
        env.remove("SIM_EXIT_AFTER_PERSIST");
        env.put("DEVICE_JOURNAL_PATH", journalPath);
        env.put("DEVICE_ID", DEVICE);
        env.put("GATEWAY_GRPC_ADDR", "127.0.0.1:1");
        Process p = pb.start();
        try {
            Capture out = new Capture(p.getInputStream());
            Capture err = new Capture(p.getErrorStream());
            p.getOutputStream().close();
            long deadline = System.nanoTime() + CHILD_TIMEOUT.toNanos();
            while (!p.waitFor(50, TimeUnit.MILLISECONDS)) {
                String sofar = out.text();
                if (sofar.contains("\"device disconnected\"")) {
                    fail("the simulator got past the owner lock and is in the reconnect loop:\n" + sofar
                            + "\nstderr:\n" + err.text());
                }
                if (System.nanoTime() > deadline) {
                    fail("the simulator did not exit within " + CHILD_TIMEOUT + ":\n" + sofar + "\nstderr:\n"
                            + err.text());
                }
            }
            out.join();
            err.join();
            return new Child(p.exitValue(), out.text(), err.text());
        } finally {
            if (p.isAlive()) {
                p.destroyForcibly();
                p.waitFor(10, TimeUnit.SECONDS);
            }
        }
    }

    /** Copies a child stream into memory as it arrives, so the test can look at it before the process exits. */
    private static final class Capture {
        private final ByteArrayOutputStream buf = new ByteArrayOutputStream();
        private final Thread thread;

        Capture(InputStream in) {
            thread = Thread.ofPlatform().daemon().start(() -> {
                byte[] chunk = new byte[8192];
                try (in) {
                    int n;
                    while ((n = in.read(chunk)) >= 0) {
                        synchronized (buf) {
                            buf.write(chunk, 0, n);
                        }
                    }
                } catch (IOException ignored) {
                    // The process was killed.
                }
            });
        }

        String text() {
            synchronized (buf) {
                return buf.toString(StandardCharsets.UTF_8);
            }
        }

        void join() throws InterruptedException {
            thread.join(TimeUnit.SECONDS.toMillis(10));
        }
    }
}
