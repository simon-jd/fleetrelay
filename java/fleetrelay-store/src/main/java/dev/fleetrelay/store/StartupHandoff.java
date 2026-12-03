package dev.fleetrelay.store;

import java.util.function.Consumer;

/**
 * A stage-owned slot for a resource created on a {@code Ctx.call} worker. The worker publishes before it returns.
 * {@code Ctx.call} drops that return value when the caller is interrupted during the join, so the caller inspects
 * this slot after the join and {@link #releaseIfUnhanded} is the only release until {@link #handOff}.
 */
public final class StartupHandoff<T> {

    private T value;
    private boolean present;
    private boolean handed;

    /** Records {@code resource}. A later publish replaces it; only the latest is released. */
    public synchronized void publish(T resource) {
        value = resource;
        present = resource != null;
    }

    /** The caller now owns {@code value}. A later {@link #releaseIfUnhanded} does nothing. */
    public synchronized T handOff() {
        handed = true;
        return value;
    }

    public synchronized boolean handedOff() {
        return handed;
    }

    /**
     * If the slot holds a resource the caller never took, runs {@code release} once, outside this monitor, and
     * returns true. A second call, and a call after {@link #handOff}, returns false.
     */
    public boolean releaseIfUnhanded(Consumer<T> release) {
        T resource;
        synchronized (this) {
            if (handed || !present) {
                return false;
            }
            handed = true;
            present = false;
            resource = value;
            value = null;
        }
        release.accept(resource);
        return true;
    }
}
