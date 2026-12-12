package dev.fleetrelay.controlapi;

import dev.fleetrelay.core.model.Device;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.locks.ReentrantLock;
import java.util.function.LongSupplier;
import java.util.function.Supplier;

/**
 * Keeps the last device list, rows and presence together, for a short time (docs/java-port/phase7/P7-6.md). The age
 * counts from the start of the read that produced the list, so a slow read gets no extra lifetime and a hit never
 * extends it. One read runs at a time; readers that find the list expired wait for it.
 */
final class DeviceListCache implements Supplier<List<Device>> {
    /** Milliseconds a list may be reused; unset or 0 reads the store and Redis on every request. */
    static final String TTL_PROPERTY = "fleetrelay.control-api.devices-ttl-ms";

    /** One finished read. {@code devices} is {@code null} for an empty PostgreSQL table and after a failure. */
    private record Read(long number, long startedAt, List<Device> devices, RuntimeException failure) {
        List<Device> result() {
            if (failure != null) {
                throw failure;
            }
            return devices;
        }
    }

    private final Supplier<List<Device>> source;
    private final long ttlNanos;
    private final LongSupplier nanos;
    private final ReentrantLock lock = new ReentrantLock();
    /** Reads started so far; written under {@link #lock}. */
    private volatile long started;
    private Read last;

    DeviceListCache(Supplier<List<Device>> source, long ttlNanos, LongSupplier nanos) {
        this.source = source;
        this.ttlNanos = ttlNanos;
        this.nanos = nanos;
    }

    /** {@code source} itself when {@code ttlMillis} is {@code null} or 0. */
    static Supplier<List<Device>> wrap(Supplier<List<Device>> source, String ttlMillis) {
        long ttl;
        try {
            ttl = ttlMillis == null ? 0 : Long.parseLong(ttlMillis);
        } catch (NumberFormatException e) {
            throw new IllegalArgumentException(TTL_PROPERTY + " must be 0 or a positive integer", e);
        }
        if (ttl < 0) {
            throw new IllegalArgumentException(TTL_PROPERTY + " must be 0 or a positive integer");
        }
        return ttl == 0 ? source
                : new DeviceListCache(source, TimeUnit.MILLISECONDS.toNanos(ttl), System::nanoTime);
    }

    @Override
    public List<Device> get() {
        long startedBefore = started;
        try {
            lock.lockInterruptibly(); // the route's time bound interrupts a reader that waits too long
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new IllegalStateException("interrupted waiting for the device list", e);
        }
        try {
            if (last != null && last.number() > startedBefore) {
                return last.result(); // began after this request arrived: as fresh as a read of its own
            }
            long now = nanos.getAsLong();
            if (last == null || last.failure() != null || now - last.startedAt() >= ttlNanos) {
                last = read(now);
            }
            return last.result();
        } finally {
            lock.unlock();
        }
    }

    private Read read(long now) {
        long number = ++started;
        try {
            return new Read(number, now, source.get(), null);
        } catch (RuntimeException e) {
            return new Read(number, now, null, e);
        }
    }

    /** Readers waiting for the read in progress (test visibility). */
    int waiting() {
        return lock.getQueueLength();
    }
}
