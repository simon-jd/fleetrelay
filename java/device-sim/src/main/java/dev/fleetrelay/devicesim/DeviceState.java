package dev.fleetrelay.devicesim;

import dev.fleetrelay.runtime.CanceledException;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.HashSet;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.ThreadLocalRandom;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.BooleanSupplier;

/**
 * {@code deviceState} in {@code journal.go}: the owner lock, the journal snapshot, and {@code execute}.
 *
 * <p>One {@link ReentrantLock} covers all of {@code execute}, including the adapter delay and the persist, plus
 * {@code failed} and the dropped-ACK set. A duplicate id therefore has one simulated effect: the cache lookup and the
 * insert both run under the lock, after the wait. The next snapshot is installed only after the persist returns. Any
 * {@link Throwable} from the persist leaves {@code failed} set and the previous snapshot installed, and every later
 * {@code execute} fails with {@value #PERSIST_FAILED} until the process restarts.
 */
final class DeviceState implements AutoCloseable {

    static final String PERSIST_FAILED = "journal persistence failed; restart required";
    static final String CAPACITY_REACHED = "simulator journal capacity reached";
    static final String SUCCEEDED_DETAIL = "executed by deterministic simulator";

    /** Go {@code timestamppb.CheckValid} bounds: 0001-01-01T00:00:00Z and 9999-12-31T23:59:59Z. */
    private static final long MIN_SECONDS = -62_135_596_800L;
    private static final long MAX_SECONDS = 253_402_300_799L;

    /** The adapter delay. Returns true when the delay elapsed, false when {@code ctx} won. */
    @FunctionalInterface
    interface Waiter {
        boolean await(Ctx ctx, long delayNanos);
    }

    /** {@code execute}'s three results: an ACK (with {@code fresh}), or a failure and no ACK. */
    record Execution(Relay.CommandAck ack, boolean fresh, Throwable failure) {
        static Execution failed(Throwable failure) {
            return new Execution(null, false, failure);
        }
    }

    /** {@code openDeviceState} failed. The message is Go's error text. */
    static final class JournalException extends Exception {
        JournalException(String message, Throwable cause) {
            super(message, cause);
        }
    }

    /** An execute error with Go's text and no Java stack noise in the message. */
    static final class ExecuteError extends RuntimeException {
        ExecuteError(String message) {
            super(message);
        }
    }

    private final ReentrantLock mu = new ReentrantLock();
    private final Set<String> dropped = new HashSet<>();
    private final AtomicInteger lockFd = new AtomicInteger(-1);
    private final JournalDisk disk;
    private final Clock clock;
    private final Waiter waiter;
    private Snapshot snapshot;
    private volatile Path path;
    private boolean failed;

    private DeviceState(String device, JournalDisk disk, Clock clock, Waiter waiter) {
        this.snapshot = Snapshot.fresh(device);
        this.disk = Objects.requireNonNull(disk, "disk");
        this.clock = Objects.requireNonNull(clock, "clock");
        this.waiter = Objects.requireNonNull(waiter, "waiter");
    }

    /** {@code newDeviceState}: memory only, no lock, no file. */
    static DeviceState memory(String device) {
        return new DeviceState(device, NioJournalDisk.INSTANCE, Clock.systemUTC(), productionWaiter());
    }

    static DeviceState memory(String device, Clock clock, Waiter waiter) {
        return new DeviceState(device, NioJournalDisk.INSTANCE, clock, waiter);
    }

    /** {@code openDeviceState(path, device)}. An empty path is memory only. */
    static DeviceState open(String path, String device) throws JournalException {
        return open(path, device, NioJournalDisk.INSTANCE, Clock.systemUTC(), productionWaiter());
    }

    static DeviceState open(String path, String device, JournalDisk disk, Clock clock, Waiter waiter)
            throws JournalException {
        DeviceState s = new DeviceState(device, disk, clock, waiter);
        if (path.isEmpty()) {
            return s;
        }
        int fd;
        try {
            PosixIo.ensureAmd64();
            fd = PosixIo.open(path + ".lock", PosixIo.O_RDWR | PosixIo.O_CREAT | PosixIo.O_CLOEXEC, 0600);
        } catch (PosixIo.PosixException e) {
            throw new JournalException(e.getMessage(), e);
        }
        try {
            PosixIo.flock(fd, PosixIo.LOCK_EX | PosixIo.LOCK_NB);
        } catch (PosixIo.PosixException e) {
            PosixIo.closeQuietly(fd);
            throw new JournalException("journal already owned: " + e.errnoText(), e);
        }
        s.lockFd.set(fd);
        Path file = Path.of(path);
        s.path = file;
        // os.Open: ENOENT is a fresh journal; any other open error is returned as is ("open <path>: <errno>"). A read
        // error happens inside Decode and is wrapped ("invalid journal; refusing execution: read <path>: <errno>").
        InputStream in;
        try {
            in = Files.newInputStream(file);
        } catch (NoSuchFileException e) {
            return s;
        } catch (IOException e) {
            s.close();
            throw new JournalException("open " + path + ": " + JournalCodec.errnoText(e), e);
        }
        byte[] prefix;
        try (in) {
            prefix = JournalCodec.readCapped(in);
        } catch (IOException e) {
            s.close();
            throw new JournalException(
                    "invalid journal; refusing execution: read " + path + ": " + JournalCodec.errnoText(e), e);
        }
        try {
            JournalFile f = JournalCodec.decode(prefix, device);
            String invalid = JournalCodec.validate(f, device);
            if (invalid != null) {
                throw new JournalCodec.InvalidJournal(invalid);
            }
            s.snapshot = Snapshot.of(f);
        } catch (JournalCodec.InvalidJournal | RuntimeException e) {
            s.close();
            throw new JournalException("invalid journal; refusing execution: " + e.getMessage(), e);
        }
        return s;
    }

    /** Go's {@code select} on a timer and {@code ctx.Done()}; a tie between two ready cases is chosen at random. */
    static Waiter productionWaiter() {
        return waiter(() -> ThreadLocalRandom.current().nextBoolean());
    }

    static Waiter waiter(BooleanSupplier timerWinsTie) {
        return (ctx, delayNanos) -> {
            if (delayNanos <= 0) {
                // NewTimer of a non-positive duration has already fired.
                return !ctx.isDone() || timerWinsTie.getAsBoolean();
            }
            try {
                return !ctx.awaitDone(Duration.ofNanos(delayNanos));
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                return false;
            }
        };
    }

    /**
     * {@code execute}. Rejections are ACKs with {@code ACK_RESULT_REJECTED}; a failure has no ACK. Order: failed,
     * invalid_command, stale_session, fingerprint, cache, stale_lease, stale_sequence, expired, capacity, wait.
     */
    Execution execute(Ctx ctx, String device, long generation, Relay.Command c, long delayNanos) {
        mu.lock();
        try {
            if (failed) {
                return Execution.failed(new ExecuteError(PERSIST_FAILED));
            }
            Relay.CommandAck.Builder ack = Relay.CommandAck.newBuilder()
                    .setCommandId(c.getCommandId())
                    .setDeviceId(device)
                    .setSessionGeneration(generation)
                    .setLeaseEpoch(c.getLeaseEpoch())
                    .setDeviceSequence(c.getDeviceSequence());
            if (c.getCommandId().isEmpty() || c.getDeviceSequence() == 0 || c.getLeaseEpoch() == 0
                    || !c.hasExpiresAt() || !validTimestamp(c.getExpiresAt().getSeconds(), c.getExpiresAt().getNanos())) {
                return reject(ack, "invalid_command");
            }
            if (c.getSessionGeneration() != generation) {
                return reject(ack, "stale_session");
            }
            String fingerprint;
            try {
                fingerprint = CommandDigest.hex(c);
            } catch (RuntimeException e) {
                return Execution.failed(e);
            }
            Snapshot current = snapshot;
            CachedResult cached = current.executed().get(c.getCommandId());
            if (cached != null) {
                if (!cached.fingerprint().equals(fingerprint)) {
                    return reject(ack, "command_fingerprint_conflict");
                }
                ack.setResultValue(cached.result()).setDetail(cached.detail());
                return new Execution(ack.build(), false, null);
            }
            if (Long.compareUnsigned(c.getLeaseEpoch(), current.leaseEpoch()) < 0) {
                return reject(ack, "stale_lease");
            }
            if (Long.compareUnsigned(c.getDeviceSequence(), current.lastSequence()) <= 0) {
                return reject(ack, "stale_sequence");
            }
            Instant expires = Instant.ofEpochSecond(c.getExpiresAt().getSeconds(), c.getExpiresAt().getNanos());
            if (!expires.isAfter(clock.instant())) {
                return reject(ack, "expired");
            }
            if (current.executed().size() >= JournalCodec.MAX_ENTRIES) {
                return Execution.failed(new ExecuteError(CAPACITY_REACHED));
            }
            if (!waiter.await(ctx, delayNanos)) {
                Throwable err = ctx.err();
                return Execution.failed(err != null ? err : new CanceledException(null));
            }
            ack.setResult(Relay.AckResult.ACK_RESULT_SUCCEEDED).setDetail(SUCCEEDED_DETAIL);
            Snapshot next = current.withExecution(c.getCommandId(),
                    new CachedResult(Relay.AckResult.ACK_RESULT_SUCCEEDED_VALUE, SUCCEEDED_DETAIL, fingerprint,
                            c.getDeviceSequence(), c.getLeaseEpoch()),
                    c.getDeviceSequence(), c.getLeaseEpoch());
            Path target = path;
            if (target != null) {
                // Set before the persist and cleared only after the new snapshot is installed: whatever escapes the
                // persist (IOException, RuntimeException, Error) leaves this process refusing to execute.
                failed = true;
                try {
                    JournalPersist.write(disk, target, JournalCodec.encode(next));
                } catch (Exception e) {
                    return Execution.failed(e);
                }
                snapshot = next;
                failed = false;
            } else {
                snapshot = next;
            }
            return new Execution(ack.build(), true, null);
        } finally {
            mu.unlock();
        }
    }

    private static Execution reject(Relay.CommandAck.Builder ack, String detail) {
        ack.setResult(Relay.AckResult.ACK_RESULT_REJECTED).setDetail(detail);
        return new Execution(ack.build(), false, null);
    }

    static boolean validTimestamp(long seconds, int nanos) {
        return seconds >= MIN_SECONDS && seconds <= MAX_SECONDS && nanos >= 0 && nanos < 1_000_000_000;
    }

    /**
     * {@code DROP_FIRST_ACK}: true the first time this process asks for {@code commandId}, and records it. Per id, not
     * one flag for the process.
     */
    boolean firstDrop(String commandId) {
        mu.lock();
        try {
            return dropped.add(commandId);
        } finally {
            mu.unlock();
        }
    }

    /** True when a journal path is set ({@code state.path != ""}). */
    boolean persistent() {
        return path != null;
    }

    /** Releases the owner lock (closing the descriptor drops the flock). Idempotent. The lock file is kept. */
    @Override
    public void close() {
        int fd = lockFd.getAndSet(-1);
        if (fd >= 0) {
            PosixIo.closeQuietly(fd);
        }
    }

    // Test seams, package-private.

    Snapshot snapshot() {
        mu.lock();
        try {
            return snapshot;
        } finally {
            mu.unlock();
        }
    }

    boolean failed() {
        mu.lock();
        try {
            return failed;
        } finally {
            mu.unlock();
        }
    }

    Path path() {
        return path;
    }

    /** The Go tests reassign {@code s.path} while the lock stays owned. */
    void setPath(Path path) {
        this.path = path;
    }
}
