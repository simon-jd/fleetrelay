package dev.fleetrelay.dispatcher;

import dev.fleetrelay.runtime.GoClock;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/** Production clock for {@link dev.fleetrelay.runtime.GoTicker}. The runtime system clock is not visible here. */
final class DispatcherClock implements GoClock {

    static final DispatcherClock INSTANCE = new DispatcherClock();

    private final ScheduledThreadPoolExecutor executor;

    private DispatcherClock() {
        executor = new ScheduledThreadPoolExecutor(1, runnable -> {
            Thread thread = new Thread(runnable, "fleetrelay-dispatcher-clock");
            thread.setDaemon(true);
            return thread;
        });
        executor.setRemoveOnCancelPolicy(true);
    }

    @Override
    public long nanoTime() {
        return System.nanoTime();
    }

    @Override
    public ClockTask schedule(long deadlineNanos, Runnable callback) {
        long delay = deadlineNanos - nanoTime();
        if (delay < 0) {
            delay = 0;
        }
        ScheduledFuture<?> future = executor.schedule(callback, delay, TimeUnit.NANOSECONDS);
        return () -> future.cancel(false);
    }
}
