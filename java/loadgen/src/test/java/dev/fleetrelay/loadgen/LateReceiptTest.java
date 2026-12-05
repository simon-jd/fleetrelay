package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.time.Instant;
import org.junit.jupiter.api.Test;

/**
 * A receipt at or after {@code intended + timeout} is a timeout, including one that arrives before {@code sweep}.
 * {@link CommandTracker#acceptLateReceipt} removes that comparison.
 */
class LateReceiptTest {

    private static final Instant INTENDED = Instant.parse("2026-01-01T00:00:00Z");
    private static final long TIMEOUT_MS = 10_000;

    @Test
    void receiptOneMillisecondAfterTheDeadlineIsATimeout() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, TIMEOUT_MS);
        tracker.track("late", INTENDED, INTENDED, false);
        tracker.onDeviceCommand("late", INTENDED.plusMillis(TIMEOUT_MS + 1));
        tracker.terminal("late", "SUCCEEDED", INTENDED.plusMillis(TIMEOUT_MS + 2));
        assertThat(recorder.timeouts()).isEqualTo(1);
        assertThat(recorder.receiptCount()).isZero();
        assertThat(recorder.ackCount()).isZero();
        assertThat(tracker.receiptIds()).isEmpty();
        assertThat(tracker.ackIds()).isEmpty();
        assertThat(recorder.receiptBuckets()).isEmpty();
        assertThat(recorder.ackBuckets()).isEmpty();
        assertThat(recorder.snapshotReceiptWarmup().getTotalCount()).isZero();
        assertThat(recorder.snapshotReceiptSteady().getTotalCount()).isZero();
        assertThat(recorder.snapshotAckWarmup().getTotalCount()).isZero();
    }

    @Test
    void receiptOneMillisecondBeforeTheDeadlineIsALatency() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, TIMEOUT_MS);
        tracker.track("on-time", INTENDED, INTENDED, false);
        tracker.onDeviceCommand("on-time", INTENDED.plusMillis(TIMEOUT_MS - 1));
        assertThat(recorder.timeouts()).isZero();
        assertThat(recorder.receiptCount()).isEqualTo(1);
        assertThat(tracker.receiptIds()).containsExactly("on-time");
        assertThat(recorder.snapshotReceiptWarmup().getTotalCount()).isEqualTo(1);
        assertThat(recorder.receiptBuckets()).isNotEmpty();
    }

    @Test
    void anUnreceivedCommandIsSweptDuringTheRun() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, TIMEOUT_MS);
        tracker.track("open", INTENDED, INTENDED, false);
        boolean senderFinished = false;
        new RunSweep(tracker).tick(INTENDED.plusMillis(TIMEOUT_MS));
        assertThat(senderFinished).isFalse();
        assertThat(recorder.timeouts()).isEqualTo(1);
        assertThat(recorder.receiptCount()).isZero();
        tracker.onDeviceCommand("open", INTENDED.plusMillis(15_000));
        tracker.terminal("open", "SUCCEEDED", INTENDED.plusMillis(15_001));
        assertThat(recorder.receiptCount()).isZero();
        assertThat(recorder.ackCount()).isZero();
        assertThat(recorder.receiptBuckets()).isEmpty();
    }

    /**
     * Negative control. With the deadline comparison removed, the receipt 1 ms after the deadline is a latency and
     * the assertion in {@link #receiptOneMillisecondAfterTheDeadlineIsATimeout} does not hold.
     */
    @Test
    void withoutTheDeadlineComparisonALateReceiptIsRecorded() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, TIMEOUT_MS);
        tracker.acceptLateReceipt = true;
        tracker.track("late", INTENDED, INTENDED, false);
        tracker.onDeviceCommand("late", INTENDED.plusMillis(TIMEOUT_MS + 1));
        assertThat(recorder.timeouts()).isZero();
        assertThat(recorder.receiptCount()).isEqualTo(1);
        assertThat(recorder.snapshotReceiptWarmup().getTotalCount()).isEqualTo(1);
    }

    private static LatencyRecorder recorder() {
        return new LatencyRecorder(INTENDED, Duration.ofSeconds(60));
    }
}
