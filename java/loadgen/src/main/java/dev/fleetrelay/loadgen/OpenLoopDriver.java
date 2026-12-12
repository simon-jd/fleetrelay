package dev.fleetrelay.loadgen;

import java.time.Clock;
import java.time.Instant;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.Executor;
import java.util.concurrent.atomic.AtomicLong;

/**
 * The open-loop submit path exactly as a run uses it: {@link PacedSender} walks the schedule, the sender lag is read
 * on the executor thread when a command's task starts, the command is submitted, and the returned command id is
 * tracked against the intended send time (not the actual send time). {@link Loadgen} runs this class with the REST
 * client; tests run it with a fake submit, so a change to this wiring is seen by a test.
 */
final class OpenLoopDriver {

    /** One REST submission for device {@code device} (the run's {@code ControlClient.submit}). */
    @FunctionalInterface
    interface Submit {
        ControlClient.Submitted submit(int device);
    }

    private final OpenLoopSchedule schedule;
    private final Clock clock;
    private final PacedSender.Sleeper sleeper;
    private final int devices;
    private final Submit submit;
    private final LatencyRecorder recorder;
    private final CommandTracker tracker;
    private final AtomicLong submitted = new AtomicLong();
    /** Intended send time of every command paced and not yet returned from its submission. */
    private final ConcurrentMap<Long, Instant> outstanding = new ConcurrentHashMap<>();

    OpenLoopDriver(OpenLoopSchedule schedule, Clock clock, PacedSender.Sleeper sleeper, int devices, Submit submit,
                   LatencyRecorder recorder, CommandTracker tracker) {
        this.schedule = schedule;
        this.clock = clock;
        this.sleeper = sleeper;
        this.devices = devices;
        this.submit = submit;
        this.recorder = recorder;
        this.tracker = tracker;
    }

    /** Paces {@code count} commands onto {@code executor} and returns without waiting for the submissions. */
    void run(long count, Executor executor) throws InterruptedException {
        // A command is outstanding from the moment it is paced, so a task still queued when the sender returns is
        // waited for. The lag is read when the task starts on the executor, so a queue in front of it is lag.
        PacedSender sender = new PacedSender(schedule, clock, sleeper,
                submission -> outstanding.put(submission.index(), submission.intended()),
                sent -> recorder.recordLag(sent.intended(), sent.sentAt()));
        sender.run(count, executor, this::dispatch);
    }

    private void dispatch(long index, Instant intended, Instant sentAt) {
        try {
            int device = OpenLoopSchedule.deviceIndex(index, devices);
            ControlClient.Submitted result = submit.submit(device);
            if (!result.ok() || result.commandId() == null) {
                noteHttp(tracker, result, intended);
                return;
            }
            tracker.track(result.commandId(), intended, sentAt, false, tracker.records == null ? null : clock.instant());
            recorder.noteSubmitted(intended);
            submitted.incrementAndGet();
        } finally {
            outstanding.remove(index);
        }
    }

    /** A failed submission is an error by kind, in the window of the command's intended send time. */
    static void noteHttp(CommandTracker tracker, ControlClient.Submitted result, Instant intended) {
        if (result.status() < 0) {
            tracker.noteHttpIo(intended);
        } else if (result.status() >= 200 && result.status() < 300) {
            tracker.noteBadBody(intended);
        } else {
            tracker.noteHttp(result.status(), intended);
        }
    }

    long submitted() {
        return submitted.get();
    }

    int outstanding() {
        return outstanding.size();
    }

    /**
     * Called once the executor has been shut down: a submission still queued or running never returned a command
     * id, so it is an error by kind ({@code submit_unfinished}), not a submission.
     */
    void noteUnfinished() {
        for (Instant intended : outstanding.values()) {
            recorder.noteError("submit_unfinished", intended);
        }
        outstanding.clear();
    }
}
