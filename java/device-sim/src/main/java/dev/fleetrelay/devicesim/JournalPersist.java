package dev.fleetrelay.devicesim;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * {@code persistSnapshot} in {@code journal.go}: temp file in the journal's directory, write, fsync, close, rename over
 * the path, then fsync the directory.
 *
 * <p>The temp file is deleted here in {@code finally} (Go's {@code defer os.Remove}); after a successful rename its
 * name no longer exists, so the published journal is never deleted. A write or fsync error wins over a later close
 * error. After a directory-fsync failure the new file may already be published; the caller fails closed.
 */
final class JournalPersist {

    private JournalPersist() {}

    /** The directory Go's {@code filepath.Dir} gives: the parent, or {@code .} for a bare file name. */
    static Path directoryOf(Path path) {
        Path parent = path.getParent();
        return parent != null ? parent : Path.of(".");
    }

    static void write(JournalDisk disk, Path path, byte[] bytes) throws Exception {
        JournalCodec.requireSize(bytes);
        Path dir = directoryOf(path);
        JournalDisk.Temp temp = disk.create(dir);
        try {
            Throwable failure = null;
            try {
                disk.write(temp, bytes);
                disk.force(temp);
            } catch (Throwable t) {
                failure = t;
            }
            try {
                disk.close(temp);
            } catch (Throwable t) {
                if (failure == null) {
                    failure = t;
                } else {
                    failure.addSuppressed(t);
                }
            }
            if (failure != null) {
                throw rethrow(failure);
            }
            disk.move(temp, path);
            disk.fsyncDir(dir);
        } finally {
            try {
                Files.deleteIfExists(temp.path());
            } catch (IOException | RuntimeException ignored) {
                // Go discards os.Remove's error as well.
            }
        }
    }

    private static Exception rethrow(Throwable t) {
        if (t instanceof Exception e) {
            return e;
        }
        if (t instanceof Error e) {
            throw e;
        }
        return new IllegalStateException(t);
    }
}
