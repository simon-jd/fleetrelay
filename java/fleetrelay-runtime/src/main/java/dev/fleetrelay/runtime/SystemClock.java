package dev.fleetrelay.runtime;

import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.concurrent.TimeUnit;

/** One daemon thread named {@code fleetrelay-clock}. Canceled tasks leave the delay queue. */
final class SystemClock implements GoClock {

    static final SystemClock INSTANCE = new SystemClock();

    private final ScheduledThreadPoolExecutor executor;

    private SystemClock() {
        executor = new ScheduledThreadPoolExecutor(1, runnable -> {
            Thread thread = new Thread(runnable, "fleetrelay-clock");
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
