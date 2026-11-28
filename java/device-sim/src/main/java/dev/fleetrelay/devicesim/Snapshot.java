package dev.fleetrelay.devicesim;

import java.util.HashMap;
import java.util.Map;
import java.util.Objects;

/**
 * An immutable journal state. {@code lastSequence}, {@code leaseEpoch} and {@code effects} are Go {@code uint64}
 * values in {@code long} bit patterns; compare them with {@link Long#compareUnsigned}.
 */
record Snapshot(int version, String deviceId, long lastSequence, long leaseEpoch, long effects,
                Map<String, CachedResult> executed) {

    Snapshot {
        Objects.requireNonNull(deviceId, "deviceId");
        executed = Map.copyOf(executed);
    }

    static Snapshot fresh(String deviceId) {
        return new Snapshot(1, deviceId, 0, 0, 0, Map.of());
    }

    static Snapshot of(JournalFile f) {
        return new Snapshot(f.version, f.deviceId, f.lastSequence, f.leaseEpoch, f.simulatedEffects, f.executed());
    }

    /** The snapshot after one new successful execution; a new map, so the current one is never touched. */
    Snapshot withExecution(String commandId, CachedResult result, long sequence, long epoch) {
        Map<String, CachedResult> next = new HashMap<>(executed);
        next.put(commandId, result);
        return new Snapshot(version, deviceId, sequence, epoch, effects + 1, next);
    }
}
