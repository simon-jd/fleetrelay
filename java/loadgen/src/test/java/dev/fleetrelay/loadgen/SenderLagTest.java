package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayDeque;
import java.util.Deque;
import org.HdrHistogram.Histogram;
import org.junit.jupiter.api.Test;

/**
 * Sender lag is read when the submit task starts on the executor. A saturated executor queues commands that the
 * sender thread paced on time, and that queue has to show as lag, or the self-saturation check cannot see it.
 */
class SenderLagTest {

    private static final Instant T0 = Instant.parse("2026-01-01T00:00:00Z");

    /** Five commands at 10/s, one executor slot, each submission takes 300 ms. */
    private static Histogram lag(boolean atPacedTime) throws Exception {
        ScheduleTest.MutableClock clock = new ScheduleTest.MutableClock(T0);
        LatencyRecorder recorder = new LatencyRecorder(T0, Duration.ZERO);
        Deque<Runnable> queue = new ArrayDeque<>();
        PacedSender sender = new PacedSender(new OpenLoopSchedule(T0, 10), clock, clock::advance,
                paced -> {
                    if (atPacedTime) {
                        recorder.recordLag(paced.intended(), paced.pacedAt());
                    }
                },
                sent -> {
                    if (!atPacedTime) {
                        recorder.recordLag(sent.intended(), sent.sentAt());
                    }
                });
        sender.run(5, queue::add, (index, intended, sentAt) -> clock.advance(Duration.ofMillis(300)));
        for (PacedSender.Submission submission : sender.submissions()) {
            assertThat(submission.pacedAt()).isEqualTo(submission.intended());
        }
        while (!queue.isEmpty()) {
            queue.poll().run();
        }
        return recorder.mergeBuckets(recorder.lagBuckets(), 0, Long.MAX_VALUE);
    }

    @Test
    void aQueuedSubmissionIsSenderLag() throws Exception {
        Histogram lag = lag(false);
        assertThat(lag.getTotalCount()).isEqualTo(5);
        // The tasks start at 400, 700, 1000, 1300 and 1600 ms; the intended times are 0, 100, 200, 300 and 400 ms.
        assertThat(lag.getMinValue()).isBetween(399_000L, 400_000L);
        assertThat(lag.getMaxValue()).isBetween(1_200_000L, 1_202_000L);
        assertThat(lag.getValueAtPercentile(99.9)).isGreaterThanOrEqualTo(5_000L);
    }

    /** Negative control: lag read on the sender thread hides the queue (every command is paced on time). */
    @Test
    void lagReadAtThePacedTimeHidesTheQueue() throws Exception {
        Histogram lag = lag(true);
        assertThat(lag.getTotalCount()).isEqualTo(5);
        assertThat(lag.getMaxValue()).isLessThan(5_000L);
    }
}
