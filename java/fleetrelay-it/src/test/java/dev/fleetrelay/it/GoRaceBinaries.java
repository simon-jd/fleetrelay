package dev.fleetrelay.it;

import dev.fleetrelay.testsupport.GoBinaries;
import java.io.IOException;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.util.List;
import java.util.concurrent.CompletionException;
import java.util.concurrent.TimeUnit;

/** Builds the local race-enabled set, or accepts an explicit FLEETRELAY_GO_BIN_DIR. */
final class GoRaceBinaries {
    private GoRaceBinaries() {
    }

    static Path resolve() throws IOException {
        String configured = System.getenv("FLEETRELAY_GO_BIN_DIR");
        if (configured == null || configured.isBlank()) {
            throw new IllegalStateException("run via Maven Failsafe or supply FLEETRELAY_GO_BIN_DIR with race binaries");
        }
        Path dir = GoBinaries.resolve().toAbsolutePath().normalize();
        if (Boolean.getBoolean("fleetrelay.build.race")) {
            Path root = RealServicesDeliverCommandToSimulatorIT.repoRoot();
            if (!dir.equals(root.resolve("build/go-race-bin"))) {
                throw new IllegalStateException("unexpected directory for the local race build: " + dir);
            }
            build(root, dir);
        }
        return dir;
    }

    private static synchronized void build(Path root, Path dir) throws IOException {
        Files.createDirectories(dir);
        Path log = root.resolve("build/go-race-bin.log");
        try (FileChannel channel = FileChannel.open(root.resolve("build/go-race-bin.lock"),
                StandardOpenOption.CREATE, StandardOpenOption.WRITE); FileLock ignored = channel.lock()) {
            run(List.of("go", "build", "-race", "-o", dir + "/", "./cmd/..."), root, log, Duration.ofMinutes(10));
        }
    }

    static void requireRace(Path binary) throws IOException {
        Path metadata = Files.createTempFile("go-buildinfo-", ".txt");
        try {
            run(List.of("go", "version", "-m", binary.toString()), binary.getParent(), metadata, Duration.ofMinutes(1));
            boolean race = Files.readAllLines(metadata, StandardCharsets.UTF_8).stream()
                    .map(String::strip).anyMatch("build\t-race=true"::equals);
            if (!Files.isExecutable(binary) || !race) {
                throw new IOException(binary + " requires a Go executable built with -race");
            }
        } finally {
            Files.deleteIfExists(metadata);
        }
    }

    /** Isolate the Go tool and any compiler/linker children in one process group. */
    static void run(List<String> args, Path cwd, Path log, Duration bound) throws IOException {
        var command = new java.util.ArrayList<>(List.of("setsid"));
        command.addAll(args);
        Process process = new ProcessBuilder(command).directory(cwd.toFile()).redirectErrorStream(true)
                .redirectOutput(log.toFile()).start();
        boolean completed = false;
        try {
            if (!process.waitFor(bound.toMillis(), TimeUnit.MILLISECONDS)) {
                throw new IOException(args + " timed out after " + bound);
            }
            completed = true;
            if (process.exitValue() != 0) {
                throw new IOException(args + " exited " + process.exitValue() + ": " + Files.readString(log));
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IOException("interrupted running " + args, e);
        } finally {
            if (!completed) {
                terminate(process);
            }
        }
    }

    private static void terminate(Process process) throws IOException {
        long group = process.pid();
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        // Cancellation may have arrived before setsid(2). Stop the direct child as well.
        process.destroyForcibly();
        boolean interrupted = Thread.interrupted();
        try {
            do {
                Process kill = new ProcessBuilder("/bin/kill", "-KILL", "--", "-" + group)
                        .redirectError(ProcessBuilder.Redirect.DISCARD).start();
                awaitExit(kill, deadline);
                awaitExit(process, deadline);
                if (!hasLiveMembers(group, deadline)) {
                    return;
                }
                try {
                    Thread.sleep(10);
                } catch (InterruptedException e) {
                    interrupted = true;
                }
            } while (System.nanoTime() < deadline);
            throw new IOException("live build processes remain in session " + group);
        } finally {
            if (interrupted) {
                Thread.currentThread().interrupt();
            }
        }
    }

    /** A zombie cannot write output. Its external parent decides when to reap it. */
    static boolean hasLiveMembers(long session, long deadline) throws IOException {
        Process ps = new ProcessBuilder("ps", "-s", Long.toString(session), "-o", "state=").start();
        awaitExit(ps, deadline);
        String error = new String(ps.getErrorStream().readAllBytes(), StandardCharsets.UTF_8);
        if (!error.isBlank() || ps.exitValue() > 1) {
            throw new IOException("could not inspect build session " + session + ": " + error);
        }
        return new String(ps.getInputStream().readAllBytes(), StandardCharsets.US_ASCII).lines()
                .map(String::strip).anyMatch(state -> !state.isEmpty() && !state.equals("Z") && !state.equals("X"));
    }

    private static void awaitExit(Process process, long deadline) throws IOException {
        try {
            process.onExit().orTimeout(Math.max(0L, deadline - System.nanoTime()), TimeUnit.NANOSECONDS).join();
        } catch (CompletionException e) {
            process.destroyForcibly();
            throw new IOException("timed out cleaning up build process " + process.pid(), e);
        }
    }
}
