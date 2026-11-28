package dev.fleetrelay.devicesim;

import java.io.IOException;
import java.nio.file.Path;

/**
 * The six persist steps as separate calls, so a test disk can do the real work up to one step and then fail there.
 * {@link JournalPersist#write} owns the order and the removal of the temp file; a disk never deletes it.
 */
interface JournalDisk {

    /** A created temp file and the descriptor that created it. */
    record Temp(Path path, int fd) {}

    /** One {@code O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC} open, mode {@code 0600}, of {@code dir/.fleetrelay-journal-<n>}. */
    Temp create(Path dir) throws IOException;

    /** Every byte, on the creating descriptor. */
    void write(Temp temp, byte[] data) throws IOException;

    /** {@code fsync} of the creating descriptor. */
    void force(Temp temp) throws IOException;

    /** {@code close} of the creating descriptor. Called exactly once after a successful {@link #create}. */
    void close(Temp temp) throws IOException;

    /** {@code rename(2)} of the temp over {@code target}. */
    void move(Temp temp, Path target) throws IOException;

    /** Open {@code dir} read-only, {@code fsync} it, close it. */
    void fsyncDir(Path dir) throws IOException;
}
