package dev.fleetrelay.runtime;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

/**
 * Fake clock. {@link #advance} runs due callbacks in time order before it returns.
 * A callback must not call {@link #advance}. Canceled callbacks are dropped.
 */
public final class ManualClock implements GoClock {

    private long now;
    private final List<Task> tasks = new ArrayList<>();

    public ManualClock(long startNanos) {
        this.now = startNanos;
    }

    @Override
    public synchronized long nanoTime() {
        return now;
    }

    @Override
    public synchronized ClockTask schedule(long deadlineNanos, Runnable callback) {
        Task task = new Task(deadlineNanos, callback);
        tasks.add(task);
        return task;
    }

    public void advance(Duration duration) {
        if (duration.isNegative()) {
            throw new IllegalArgumentException("negative advance");
        }
        long target;
        synchronized (this) {
            target = now + duration.toNanos();
        }
        while (true) {
            Task due;
            synchronized (this) {
                due = nextDue(target);
                if (due == null) {
                    now = target;
                    return;
                }
                due.cancelled = true;
                now = due.deadline;
            }
            due.callback.run();
        }
    }

    private Task nextDue(long target) {
        Task best = null;
        for (Task task : tasks) {
            if (task.cancelled || task.deadline - target > 0) {
                continue;
            }
            if (best == null || task.deadline - best.deadline < 0) {
                best = task;
            }
        }
        return best;
    }

    private final class Task implements ClockTask {
        private final long deadline;
        private final Runnable callback;
        private boolean cancelled;

        private Task(long deadline, Runnable callback) {
            this.deadline = deadline;
            this.callback = callback;
        }

        @Override
        public void cancel() {
            synchronized (ManualClock.this) {
                cancelled = true;
            }
        }
    }
}
