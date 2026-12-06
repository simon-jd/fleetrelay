package dev.fleetrelay.loadgen;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.Executor;
import java.util.function.Consumer;

/**
 * Walks {@link OpenLoopSchedule} on the calling thread. Each command is handed to {@code executor} and the call
 * returns without waiting for that work, so an earlier submission cannot stall the schedule. A command whose
 * intended time is still in the future is not sent in the same burst as an overdue one.
 *
 * <p>The send time is read on the executor thread when the command's task starts, immediately before the
 * submission. A queue in front of a saturated executor therefore shows as sender lag (send time minus intended
 * time), not only a late sender thread.
 */
final class PacedSender {

    @FunctionalInterface
    interface Sleeper {
        void sleep(Duration duration) throws InterruptedException;
    }

    @FunctionalInterface
    interface Dispatch {
        void submit(long index, Instant intended, Instant sentAt);
    }

    record Submission(long index, Instant intended, Instant pacedAt) {}

    /** {@code sentAt} is read on the executor thread when the command's task starts. */
    record Sent(long index, Instant intended, Instant sentAt) {}

    private final OpenLoopSchedule schedule;
    private final Clock clock;
    private final Sleeper sleeper;
    private final Consumer<Submission> onPaced;
    private final Consumer<Sent> onSent;
    private final List<Submission> submissions = new ArrayList<>();

    /**
     * Package-private negative control. Production leaves this false, so a late command keeps its intended time
     * {@code t0 + i/rate}. A test sets it to restart a late command's clock at the time it is paced (the schedule a
     * closed-loop sender has), which hides the lag; the schedule test then fails.
     */
    boolean retargetLateCommands;

    PacedSender(OpenLoopSchedule schedule, Clock clock, Sleeper sleeper) {
        this(schedule, clock, sleeper, submission -> { }, sent -> { });
    }

    /**
     * {@code onPaced} runs on the sender thread, before the command is handed to the executor. {@code onSent} runs
     * on the executor thread when the task starts, before {@code dispatch}, with the same send time.
     */
    PacedSender(OpenLoopSchedule schedule, Clock clock, Sleeper sleeper, Consumer<Submission> onPaced,
            Consumer<Sent> onSent) {
        this.schedule = schedule;
        this.clock = clock;
        this.sleeper = sleeper;
        this.onPaced = onPaced;
        this.onSent = onSent;
    }

    List<Submission> submissions() {
        return List.copyOf(submissions);
    }

    void run(long count, Executor executor, Dispatch dispatch) throws InterruptedException {
        for (long i = 0; i < count; i++) {
            Instant scheduled = schedule.intended(i);
            while (clock.instant().isBefore(scheduled)) {
                Duration remain = Duration.between(clock.instant(), scheduled);
                if (remain.isZero() || remain.isNegative()) {
                    break;
                }
                sleeper.sleep(remain);
            }
            Instant pacedAt = clock.instant();
            Instant intended = retargetLateCommands && pacedAt.isAfter(scheduled) ? pacedAt : scheduled;
            Submission submission = new Submission(i, intended, pacedAt);
            submissions.add(submission);
            onPaced.accept(submission);
            long index = i;
            executor.execute(() -> {
                Instant sentAt = clock.instant();
                onSent.accept(new Sent(index, intended, sentAt));
                dispatch.submit(index, intended, sentAt);
            });
        }
    }
}
