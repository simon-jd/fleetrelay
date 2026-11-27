package dev.fleetrelay.runtime;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;
import java.util.concurrent.locks.LockSupport;

/**
 * Go {@code time.Ticker}. One slot, fixed period, no {@code Reset}.
 * {@link #stop} clears a pending tick and cancels the armed fire.
 */
public final class GoTicker {

    private final GoClock clock;
    private final long periodNanos;
    private final AtomicReference<Flags> flags = new AtomicReference<>(new Flags(false, false));
    private final AtomicReference<GoClock.ClockTask> armed = new AtomicReference<>();
    private volatile long when;
    private final List<Thread> waiters = new ArrayList<>();

    private GoTicker(GoClock clock, long periodNanos) {
        this.clock = clock;
        this.periodNanos = periodNanos;
        long first = clock.nanoTime() + periodNanos;
        arm(first);
    }

    public static GoTicker start(GoClock clock, Duration period) {
        if (period.isZero() || period.isNegative()) {
            throw new IllegalArgumentException("non-positive interval for NewTicker");
        }
        return new GoTicker(clock, period.toNanos());
    }

    public boolean poll() {
        Flags current = flags.get();
        return current.pending && !current.stopped;
    }

    public boolean take() {
        while (true) {
            Flags current = flags.get();
            if (!current.pending || current.stopped) {
                return false;
            }
            if (flags.compareAndSet(current, new Flags(false, false))) {
                return true;
            }
        }
    }

    public void stop() {
        while (true) {
            Flags current = flags.get();
            if (current.stopped && !current.pending) {
                break;
            }
            if (flags.compareAndSet(current, new Flags(false, true))) {
                break;
            }
        }
        GoClock.ClockTask task = armed.getAndSet(null);
        if (task != null) {
            task.cancel();
        }
        wake();
    }

    long nextWhen() {
        return when;
    }

    int waiterCount() {
        synchronized (waiters) {
            return waiters.size();
        }
    }

    void addWaiter(Thread thread) {
        synchronized (waiters) {
            waiters.add(thread);
        }
    }

    void removeWaiter(Thread thread) {
        synchronized (waiters) {
            waiters.remove(thread);
        }
    }

    private void arm(long deadline) {
        when = deadline;
        GoClock.ClockTask task = clock.schedule(deadline, () -> onFire(deadline));
        GoClock.ClockTask previous = armed.getAndSet(task);
        if (previous != null) {
            previous.cancel();
        }
        if (flags.get().stopped) {
            task.cancel();
            armed.compareAndSet(task, null);
        }
    }

    private void onFire(long scheduled) {
        Flags current = flags.get();
        if (current.stopped) {
            return;
        }
        long now = clock.nanoTime();
        long delay = now - scheduled;
        if (delay < 0) {
            delay = 0;
        }
        long steps = delay / periodNanos;
        long next = scheduled + periodNanos * (1 + steps);
        while (true) {
            current = flags.get();
            if (current.stopped) {
                return;
            }
            if (flags.compareAndSet(current, new Flags(true, false))) {
                break;
            }
        }
        arm(next);
        wake();
    }

    private void wake() {
        List<Thread> copy;
        synchronized (waiters) {
            copy = new ArrayList<>(waiters);
        }
        for (Thread thread : copy) {
            LockSupport.unpark(thread);
        }
    }

    private static final class Flags {
        private final boolean pending;
        private final boolean stopped;

        private Flags(boolean pending, boolean stopped) {
            this.pending = pending;
            this.stopped = stopped;
        }
    }
}
