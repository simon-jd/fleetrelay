package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/** Intended times stay on t0 + i/rate. A late sender does not skip, retarget, or send a future command early. */
class ScheduleTest {

    private static final Instant T0 = Instant.parse("2026-01-01T00:00:00Z");

    @Test
    void intendedTimesAreT0PlusIndexOverRate() {
        OpenLoopSchedule schedule = new OpenLoopSchedule(T0, 10);
        for (int i = 0; i < 20; i++) {
            assertThat(schedule.intended(i)).isEqualTo(T0.plusMillis(i * 100L));
        }
        assertThat(OpenLoopSchedule.deviceIndex(0, 3)).isEqualTo(0);
        assertThat(OpenLoopSchedule.deviceIndex(1, 3)).isEqualTo(1);
        assertThat(OpenLoopSchedule.deviceIndex(2, 3)).isEqualTo(2);
        assertThat(OpenLoopSchedule.deviceIndex(3, 3)).isEqualTo(0);
    }

    @Test
    void honestSleeperSendsOnTheIntendedTime() throws Exception {
        MutableClock clock = new MutableClock(T0);
        PacedSender sender = new PacedSender(new OpenLoopSchedule(T0, 10), clock, clock::advance);
        sender.run(5, Runnable::run, (index, intended, pacedAt) -> { });
        List<PacedSender.Submission> submissions = sender.submissions();
        assertThat(submissions).hasSize(5);
        for (int i = 0; i < 5; i++) {
            PacedSender.Submission submission = submissions.get(i);
            assertThat(submission.index()).isEqualTo(i);
            assertThat(submission.intended()).isEqualTo(T0.plusMillis(i * 100L));
            assertThat(submission.pacedAt()).isEqualTo(submission.intended());
        }
    }

    /** 20 commands at 10/s; the sender's first sleep overshoots to 1 000 ms, so commands 1 to 9 are paced late. */
    private static List<PacedSender.Submission> stalled(boolean retarget) throws Exception {
        MutableClock clock = new MutableClock(T0);
        boolean[] firstSleep = {true};
        PacedSender sender = new PacedSender(new OpenLoopSchedule(T0, 10), clock, delay -> {
            if (firstSleep[0]) {
                firstSleep[0] = false;
                clock.advance(Duration.ofMillis(1_000));
                return;
            }
            clock.advance(delay);
        });
        sender.retargetLateCommands = retarget;
        sender.run(20, Runnable::run, (index, intended, pacedAt) -> { });
        return sender.submissions();
    }

    /**
     * Negative control: a sender that restarts a late command's clock when it is paced reports no lag for the
     * commands paced late, and the intended-time assertion of the stall test fails.
     */
    @Test
    void retargetingLateCommandsHidesTheStall() throws Exception {
        List<PacedSender.Submission> submissions = stalled(true);
        PacedSender.Submission stalled = submissions.get(1);
        assertThat(stalled.intended()).isNotEqualTo(T0.plusMillis(100));
        assertThat(Duration.between(stalled.intended(), stalled.pacedAt())).isZero();
    }

    @Test
    void stallDoesNotSkipOrBurstFutureCommands() throws Exception {
        List<PacedSender.Submission> submissions = stalled(false);
        assertThat(submissions).hasSize(20);
        Set<Long> indices = new HashSet<>();
        for (PacedSender.Submission submission : submissions) {
            assertThat(indices.add(submission.index())).isTrue();
            assertThat(submission.intended()).isEqualTo(T0.plusMillis(submission.index() * 100L));
        }
        assertThat(indices).hasSize(20);
        PacedSender.Submission stalled = submissions.get(1);
        assertThat(Duration.between(stalled.intended(), stalled.pacedAt())).isEqualTo(Duration.ofMillis(900));
        PacedSender.Submission after = submissions.get(11);
        assertThat(after.intended()).isEqualTo(T0.plusMillis(1_100));
        assertThat(after.pacedAt()).isEqualTo(T0.plusMillis(1_100));
    }

    @Test
    void senderReturnsWhileSubmissionsAreStillQueued() throws Exception {
        int count = 30;
        MutableClock clock = new MutableClock(T0.plusSeconds(10));
        PacedSender sender = new PacedSender(new OpenLoopSchedule(T0, 10), clock, delay -> {
            throw new AssertionError("overdue commands must not sleep");
        });
        ThreadPoolExecutor pool = new ThreadPoolExecutor(1, 1, 0, TimeUnit.MILLISECONDS, new LinkedBlockingQueue<>());
        CountDownLatch release = new CountDownLatch(1);
        Thread thread = Thread.ofPlatform().start(() -> {
            try {
                sender.run(count, pool, (index, intended, pacedAt) -> {
                    try {
                        release.await();
                    } catch (InterruptedException e) {
                        Thread.currentThread().interrupt();
                    }
                });
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        });
        try {
            thread.join(2_000);
            assertThat(thread.isAlive()).isFalse();
            boolean queued = false;
            for (int i = 0; i < 50 && !queued; i++) {
                queued = pool.getQueue().size() + pool.getActiveCount() == count;
                if (!queued) {
                    Thread.sleep(10);
                }
            }
            assertThat(pool.getQueue().size() + pool.getActiveCount()).isEqualTo(count);
        } finally {
            release.countDown();
            pool.shutdownNow();
            pool.awaitTermination(2, TimeUnit.SECONDS);
            thread.join(1_000);
        }
    }

    static final class MutableClock extends Clock {
        private Instant now;

        MutableClock(Instant now) {
            this.now = now;
        }

        void advance(Duration duration) {
            now = now.plus(duration);
        }

        @Override
        public ZoneId getZone() {
            return ZoneOffset.UTC;
        }

        @Override
        public Clock withZone(ZoneId zone) {
            return this;
        }

        @Override
        public Instant instant() {
            return now;
        }
    }
}
