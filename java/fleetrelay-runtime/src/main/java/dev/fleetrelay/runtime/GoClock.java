package dev.fleetrelay.runtime;

/**
 * Time source for deadlines and tickers. {@link SystemClock} is the production clock.
 * Tests pass a {@link ManualClock}.
 */
public interface GoClock {

    long nanoTime();

    /** Arms a one-shot callback at an absolute nano reading from {@link #nanoTime()}. */
    ClockTask schedule(long deadlineNanos, Runnable callback);

    interface ClockTask {
        void cancel();
    }
}
