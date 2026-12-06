package dev.fleetrelay.loadgen;

import java.time.Instant;

/**
 * Once-a-second timeout sweep. {@link Loadgen}'s interval thread calls {@link #tick} while the sender is still
 * running, so a command that is never received becomes a timeout before the sender finishes.
 */
final class RunSweep {

    private final CommandTracker tracker;

    RunSweep(CommandTracker tracker) {
        this.tracker = tracker;
    }

    void tick(Instant now) {
        if (tracker != null && now != null) {
            tracker.sweep(now);
        }
    }
}
