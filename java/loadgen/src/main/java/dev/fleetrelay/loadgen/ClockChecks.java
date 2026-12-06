package dev.fleetrelay.loadgen;

import java.time.Instant;
import java.util.List;

/**
 * P4-2's clock bracket: {@code commands.created_at} (control-api's clock, written by the service) lies between the
 * loadgen's wall-clock submit start and submit response, with 1 ms of tolerance. A failed check voids the run.
 * The comparison does not use PostgreSQL's {@code now()}.
 */
final class ClockChecks {

    record Check(String phase, Instant submitStart, Instant submitEnd, Instant createdAt,
                 long createdMinusStartNanos, long endMinusCreatedNanos, boolean ok, String detail) {}

    private ClockChecks() {}

    static boolean within(Instant submitStart, Instant submitEnd, Instant createdAt) {
        return !createdAt.isBefore(submitStart.minusMillis(1)) && !createdAt.isAfter(submitEnd.plusMillis(1));
    }

    /** True when any recorded check failed. An empty list has not failed. */
    static boolean failed(List<Check> checks) {
        for (Check check : checks) {
            if (!check.ok()) {
                return true;
            }
        }
        return false;
    }

    static Check of(String phase, Instant submitStart, Instant submitEnd, Instant createdAt, String detail) {
        if (createdAt == null) {
            return new Check(phase, submitStart, submitEnd, null, 0, 0, false,
                    detail == null ? "created_at missing" : detail);
        }
        boolean ok = within(submitStart, submitEnd, createdAt);
        return new Check(phase, submitStart, submitEnd, createdAt,
                java.time.Duration.between(submitStart, createdAt).toNanos(),
                java.time.Duration.between(createdAt, submitEnd).toNanos(),
                ok, ok ? null : detail);
    }
}
