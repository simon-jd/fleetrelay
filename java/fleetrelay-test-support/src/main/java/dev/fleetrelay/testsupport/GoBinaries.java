package dev.fleetrelay.testsupport;

import java.io.IOException;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;

/**
 * Directory of Go service binaries. {@code FLEETRELAY_GO_BIN_DIR} wins. Otherwise the binaries are built once into
 * {@code build/go-bin} by {@code java/scripts/go-bin}, under a file lock so two JVMs share one build.
 */
public final class GoBinaries {

    static final String[] BINARIES = {"control-api", "dispatcher", "stream-gateway", "device-sim", "wsprobe"};

    /**
     * {@link FileChannel#lock()} is JVM-wide: a second thread in this process throws
     * {@link java.nio.channels.OverlappingFileLockException} instead of waiting. This monitor serializes threads;
     * the file lock still serializes other processes.
     */
    private static final Object JVM_LOCK = new Object();

    private GoBinaries() {
    }

    public static Path resolve() {
        return resolve(System.getenv("FLEETRELAY_GO_BIN_DIR"), Worktree.root(), null);
    }

    static Path resolve(String configured, Path root, Path outOverride) {
        if (configured != null && !configured.isBlank()) {
            return Path.of(configured.trim());
        }
        Path out = outOverride != null ? outOverride : root.resolve("build/go-bin");
        Path lockPath = root.resolve("build/go-bin.lock");
        synchronized (JVM_LOCK) {
            try {
                Files.createDirectories(lockPath.getParent());
                try (FileChannel channel = FileChannel.open(lockPath, StandardOpenOption.CREATE,
                        StandardOpenOption.WRITE); FileLock ignored = channel.lock()) {
                    if (!built(out)) {
                        int code = runGoBin(root, out);
                        if (code != 0 || !built(out)) {
                            throw new IllegalStateException("java/scripts/go-bin exited " + code);
                        }
                    }
                }
            } catch (IOException | InterruptedException e) {
                if (e instanceof InterruptedException) {
                    Thread.currentThread().interrupt();
                }
                throw new IllegalStateException("cannot resolve Go binaries", e);
            }
        }
        return out.toAbsolutePath().normalize();
    }

    static boolean built(Path out) {
        for (String name : BINARIES) {
            if (!Files.isExecutable(out.resolve(name))) {
                return false;
            }
        }
        return true;
    }

    private static int runGoBin(Path root, Path out) throws IOException, InterruptedException {
        Path script = root.resolve("java/scripts/go-bin");
        ProcessBuilder builder = new ProcessBuilder(script.toString(), "--out", out.toAbsolutePath().toString());
        builder.directory(root.toFile());
        builder.inheritIO();
        // The child must not take the same POSIX lock this thread already holds.
        builder.environment().put("FLEETRELAY_GO_BIN_LOCK_HELD", "1");
        return builder.start().waitFor();
    }
}
