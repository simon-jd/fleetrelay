package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.HdrHistogram.Histogram;
import org.junit.jupiter.api.Test;

/**
 * The submit path a run uses ({@link OpenLoopDriver}), driven with a fake submit instead of the REST client. Ten
 * commands at 50/s go to one executor slot and the first submission stalls 400 ms, so commands 1 to 9 (intended at
 * 20 to 180 ms) wait in the executor's queue and are sent at about 400 ms. The fake device receives each command and
 * the fake service acknowledges it as soon as its submission returns.
 *
 * <p>Tracking a command against its actual send time instead of its intended time, or reading the sender lag on the
 * sender thread when the command is paced instead of when its task starts, hides that queue: these assertions then
 * fail (package doc, negative controls).
 */
class OpenLoopWiringTest {

    private static final long STALL_MS = 400;

    private record Run(LatencyRecorder recorder, OpenLoopDriver driver) {}

    private static Run run() throws Exception {
        Instant t0 = Instant.now().plusMillis(100);
        LatencyRecorder recorder = new LatencyRecorder(t0, Duration.ZERO);
        CommandTracker tracker = new CommandTracker(recorder, 10_000);
        AtomicInteger calls = new AtomicInteger();
        Map<String, Instant> acked = new ConcurrentHashMap<>();
        OpenLoopDriver driver = new OpenLoopDriver(new OpenLoopSchedule(t0, 50), Clock.systemUTC(), Thread::sleep, 2,
                device -> {
                    int n = calls.getAndIncrement();
                    if (n == 0) {
                        try {
                            Thread.sleep(STALL_MS);
                        } catch (InterruptedException e) {
                            Thread.currentThread().interrupt();
                        }
                    }
                    String id = "c" + n;
                    Instant now = Instant.now();
                    tracker.onDeviceCommand(id, now);
                    acked.put(id, now);
                    return new ControlClient.Submitted(true, 201, id);
                }, recorder, tracker);
        ThreadPoolExecutor pool = new ThreadPoolExecutor(1, 1, 0, TimeUnit.MILLISECONDS, new LinkedBlockingQueue<>());
        try {
            driver.run(10, pool);
        } finally {
            pool.shutdown();
            assertThat(pool.awaitTermination(10, TimeUnit.SECONDS)).isTrue();
        }
        acked.forEach((id, at) -> tracker.terminal(id, "SUCCEEDED", at));
        assertThat(driver.submitted()).isEqualTo(10);
        assertThat(driver.outstanding()).isZero();
        return new Run(recorder, driver);
    }

    private static Histogram all(LatencyRecorder recorder, Map<Long, Histogram> buckets) {
        return recorder.mergeBuckets(buckets, 0, Long.MAX_VALUE);
    }

    @Test
    void commandsQueuedBehindAStallAreLateFromTheirIntendedTime() throws Exception {
        LatencyRecorder recorder = run().recorder();
        Histogram receipt = all(recorder, recorder.receiptBuckets());
        Histogram ack = all(recorder, recorder.ackBuckets());
        assertThat(receipt.getTotalCount()).isEqualTo(10);
        assertThat(ack.getTotalCount()).isEqualTo(10);
        // Commands 1..9 are received about 380..220 ms after their intended time. From the actual send time they
        // would be about 0 ms, and the median would be the service time.
        assertThat(receipt.getValueAtPercentile(50)).isGreaterThanOrEqualTo(150_000L);
        assertThat(ack.getValueAtPercentile(50)).isGreaterThanOrEqualTo(150_000L);
        assertThat(recorder.warmupCounts().submitted() + recorder.steadyCounts().submitted()).isEqualTo(10);
    }

    @Test
    void aQueueInFrontOfTheExecutorIsSenderLag() throws Exception {
        LatencyRecorder recorder = run().recorder();
        Histogram lag = all(recorder, recorder.lagBuckets());
        assertThat(lag.getTotalCount()).isEqualTo(10);
        // Paced on time by the sender thread, started about 380..220 ms late by the executor.
        assertThat(lag.getValueAtPercentile(50)).isGreaterThanOrEqualTo(150_000L);
        assertThat(lag.getMaxValue()).isGreaterThanOrEqualTo(300_000L);
    }
}
