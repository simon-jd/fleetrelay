package dev.fleetrelay.devicesim;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;

/**
 * Builds and runs the Go helpers in go-fixtures. Each helper is compiled beside an unmodified copy of
 * {@code cmd/device-sim/journal.go}, inside the repository's Go module, so its decisions are the Go simulator's own.
 *
 * <p>The build directory is {@code target/_go-tools/<name>} of this module when the module sits inside the repository
 * (the leading underscore keeps it out of {@code ./...}), otherwise {@code <repo>/build/_p2-8-gotools-<pid>/<name>}.
 */
final class GoTool {

    private static final Map<String, Path> BUILT = new HashMap<>();

    private GoTool() {}

    /** The {@code journalcheck} binary ({@code journalcheck-main.go.txt}). */
    static Path journalcheck() {
        return build("journalcheck", "journalcheck-main.go.txt");
    }

    /** The {@code lockprobe} binary ({@code lockprobe-main.go.txt}). */
    static Path lockprobe() {
        return build("lockprobe", "lockprobe-main.go.txt");
    }

    static synchronized Path build(String name, String source) {
        Path cached = BUILT.get(name);
        if (cached != null) {
            return cached;
        }
        Path repo = TestFixtures.repoRoot();
        Path module = TestFixtures.moduleDir();
        Path dir = module.startsWith(repo)
                ? module.resolve("target/_go-tools").resolve(name)
                : repo.resolve("build/_p2-8-gotools-" + ProcessHandle.current().pid()).resolve(name);
        try {
            deleteTree(dir);
            Files.createDirectories(dir);
            Files.copy(repo.resolve("cmd/device-sim/journal.go"), dir.resolve("journal.go"),
                    StandardCopyOption.REPLACE_EXISTING);
            Files.copy(TestFixtures.fixture(source), dir.resolve("main.go"), StandardCopyOption.REPLACE_EXISTING);
            Path binary = dir.resolve(name);
            Result r = run(dir, Duration.ofMinutes(5), Map.of(), null, "go", "build", "-o", binary.toString(), ".");
            if (r.exit() != 0) {
                throw new IllegalStateException("go build " + name + " exited " + r.exit() + ": " + r.stderr());
            }
            BUILT.put(name, binary);
            return binary;
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /** A finished process: exit code, raw stdout, stderr text. */
    record Result(int exit, byte[] stdout, String stderr) {
        String stdoutText() {
            return new String(stdout, StandardCharsets.UTF_8);
        }
    }

    /** Runs {@code command} in {@code dir} with extra {@code env}; kills it after {@code timeout}. */
    static Result run(Path dir, Duration timeout, Map<String, String> env, byte[] stdin, String... command) {
        ProcessBuilder pb = new ProcessBuilder(command);
        if (dir != null) {
            pb.directory(dir.toFile());
        }
        pb.environment().putAll(env);
        try {
            Process p = pb.start();
            CompletableFuture<byte[]> out = drain(p.getInputStream());
            CompletableFuture<byte[]> err = drain(p.getErrorStream());
            if (stdin != null) {
                p.getOutputStream().write(stdin);
            }
            p.getOutputStream().close();
            if (!p.waitFor(timeout.toMillis(), TimeUnit.MILLISECONDS)) {
                p.destroyForcibly();
                p.waitFor(10, TimeUnit.SECONDS);
                throw new IllegalStateException("timed out after " + timeout + ": " + Arrays.toString(command)
                        + "\nstderr: " + new String(err.join(), StandardCharsets.UTF_8));
            }
            return new Result(p.exitValue(), out.join(), new String(err.join(), StandardCharsets.UTF_8));
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException(e);
        }
    }

    static Result run(Duration timeout, String... command) {
        return run(null, timeout, Map.of(), null, command);
    }

    static CompletableFuture<byte[]> drain(InputStream in) {
        return CompletableFuture.supplyAsync(() -> {
            try (in) {
                ByteArrayOutputStream buf = new ByteArrayOutputStream();
                in.transferTo(buf);
                return buf.toByteArray();
            } catch (IOException e) {
                return new byte[0];
            }
        }, runnable -> Thread.ofPlatform().daemon().start(runnable));
    }

    /** The command line that starts {@code mainClass} in a new JVM on this test JVM's class path. */
    static List<String> javaCommand(String mainClass, String... args) {
        List<String> cmd = new ArrayList<>();
        cmd.add(Path.of(System.getProperty("java.home"), "bin", "java").toString());
        cmd.add("--enable-native-access=ALL-UNNAMED");
        cmd.add("-cp");
        cmd.add(System.getProperty("java.class.path"));
        cmd.add(mainClass);
        cmd.addAll(List.of(args));
        return cmd;
    }

    static void deleteTree(Path dir) throws IOException {
        if (!Files.exists(dir)) {
            return;
        }
        try (Stream<Path> walk = Files.walk(dir)) {
            for (Path p : walk.sorted(Comparator.reverseOrder()).toList()) {
                Files.deleteIfExists(p);
            }
        }
    }
}
