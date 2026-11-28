package dev.fleetrelay.devicesim;

import java.io.IOException;
import java.nio.file.FileSystemException;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.concurrent.ThreadLocalRandom;

/**
 * Production persist steps: {@link PosixIo} for the temp file and the directory, {@link Files#move} with
 * {@code ATOMIC_MOVE} ({@code rename(2)}, which replaces the target) for the publish.
 *
 * <p>The temp file is written, synced and closed on the descriptor that created it. There is no {@code FileChannel},
 * no second open, no {@code fdatasync}, and no copy fallback when an atomic move is not supported.
 */
final class NioJournalDisk implements JournalDisk {

    static final NioJournalDisk INSTANCE = new NioJournalDisk();

    static final String TEMP_PREFIX = ".fleetrelay-journal-";

    /** {@code os.CreateTemp} gives up after this many name collisions. */
    private static final int MAX_TRIES = 10_000;

    private NioJournalDisk() {}

    @Override
    public Temp create(Path dir) throws IOException {
        for (int i = 0; i < MAX_TRIES; i++) {
            // os.CreateTemp's random part: the decimal of a uint32.
            Path path = dir.resolve(TEMP_PREFIX + Integer.toUnsignedString(ThreadLocalRandom.current().nextInt()));
            try {
                int fd = PosixIo.open(path.toString(),
                        PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_EXCL | PosixIo.O_CLOEXEC, 0600);
                return new Temp(path, fd);
            } catch (PosixIo.PosixException e) {
                if (e.errno() == PosixIo.EEXIST) {
                    continue;
                }
                // os.CreateTemp returns OpenFile's *PathError unchanged: "open <name>: <errno>".
                throw e;
            }
        }
        throw new IOException("createtemp " + dir.resolve(TEMP_PREFIX) + "*: file exists");
    }

    @Override
    public void write(Temp temp, byte[] data) throws IOException {
        PosixIo.writeFully(temp.fd(), data, temp.path().toString());
    }

    @Override
    public void force(Temp temp) throws IOException {
        PosixIo.fsync(temp.fd(), temp.path().toString());
    }

    @Override
    public void close(Temp temp) throws IOException {
        PosixIo.close(temp.fd(), temp.path().toString());
    }

    @Override
    public void move(Temp temp, Path target) throws IOException {
        // os.Rename on Unix: a new name that is an existing directory is EEXIST, and rename(2) is not called.
        if (Files.isDirectory(target, LinkOption.NOFOLLOW_LINKS)) {
            throw new IOException("rename " + temp.path() + " " + target + ": file exists");
        }
        try {
            Files.move(temp.path(), target, StandardCopyOption.ATOMIC_MOVE);
        } catch (FileSystemException e) {
            // os.Rename's *LinkError: "rename <old> <new>: <errno>".
            throw new IOException("rename " + temp.path() + " " + target + ": " + JournalCodec.errnoText(e), e);
        }
    }

    @Override
    public void fsyncDir(Path dir) throws IOException {
        // os.Open(dir): O_RDONLY|O_CLOEXEC, no O_DIRECTORY. The deferred Close's error is discarded.
        int fd = PosixIo.open(dir.toString(), PosixIo.O_RDONLY | PosixIo.O_CLOEXEC, 0);
        try {
            PosixIo.fsync(fd, dir.toString());
        } finally {
            PosixIo.closeQuietly(fd);
        }
    }
}
