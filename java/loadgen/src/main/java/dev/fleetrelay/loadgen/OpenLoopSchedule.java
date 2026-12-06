package dev.fleetrelay.loadgen;

import java.time.Instant;

/**
 * Command {@code i} is due at {@code t0 + i/rate}. The index is never skipped and the intended time is never
 * reassigned, so a late sender cannot hide the lag by bursting onto a fresh schedule.
 */
final class OpenLoopSchedule {

    private final Instant t0;
    private final double ratePerSecond;

    OpenLoopSchedule(Instant t0, double ratePerSecond) {
        if (!(ratePerSecond > 0) || Double.isInfinite(ratePerSecond)) {
            throw new IllegalArgumentException("rate must be > 0");
        }
        this.t0 = t0;
        this.ratePerSecond = ratePerSecond;
    }

    Instant t0() {
        return t0;
    }

    /** Intended send time of command {@code index}, rounded to the nearest nanosecond. */
    Instant intended(long index) {
        if (index < 0) {
            throw new IllegalArgumentException("index must be >= 0");
        }
        long offsetNanos = Math.round(index * 1_000_000_000.0 / ratePerSecond);
        return t0.plusNanos(offsetNanos);
    }

    static int deviceIndex(long commandIndex, int devices) {
        if (devices < 1) {
            throw new IllegalArgumentException("devices must be >= 1");
        }
        return (int) Math.floorMod(commandIndex, devices);
    }
}
