package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.time.Instant;
import org.HdrHistogram.Histogram;
import org.junit.jupiter.api.Test;

/**
 * A stall that holds the actual send inflates latencies of commands whose intended time fell during the stall.
 * Recording those same observations against the actual send time keeps every sample at the service time, so the
 * inflation assertion fails.
 */
class CoordinatedOmissionTest {

    @Test
    void stallInflatesLatenciesMeasuredFromTheIntendedSend() {
        LatencyRecorder recorder = new LatencyRecorder(Instant.EPOCH, Duration.ofSeconds(60));
        assertThat(recorder.recordAgainstActualSend).isFalse();
        recordStall(recorder);
        assertThat(inflated(recorder.snapshotReceiptWarmup())).isTrue();
        assertThat(inflated(recorder.snapshotAckWarmup())).isTrue();
    }

    @Test
    void recordingAgainstTheActualSendDropsTheStall() {
        LatencyRecorder recorder = new LatencyRecorder(Instant.EPOCH, Duration.ofSeconds(60));
        recorder.recordAgainstActualSend = true;
        recordStall(recorder);
        assertThat(inflated(recorder.snapshotReceiptWarmup())).isFalse();
        assertThat(inflated(recorder.snapshotAckWarmup())).isFalse();
        assertThat(recorder.snapshotReceiptSteady().getTotalCount()).isZero();
    }

    /**
     * Intended at 0, 100, 200, 300, 400 ms. The middle three waits hold the actual send until 400 ms. Service time
     * is 10 ms. From the intended time the latencies are about 10, 310, 210, 110, 10 ms.
     */
    private static void recordStall(LatencyRecorder recorder) {
        long[] intendedMs = {0, 100, 200, 300, 400};
        long[] actualMs = {0, 400, 400, 400, 400};
        for (int i = 0; i < intendedMs.length; i++) {
            Instant intended = Instant.EPOCH.plusMillis(intendedMs[i]);
            Instant actual = Instant.EPOCH.plusMillis(actualMs[i]);
            Instant observed = actual.plusMillis(10);
            String id = "c" + i;
            recorder.recordReceipt(id, intended, actual, observed);
            recorder.recordAck(id, intended, actual, observed);
        }
    }

    /** p50 above 50 ms and max above 200 ms: the stall is visible. All-10 ms samples fail this. */
    private static boolean inflated(Histogram histogram) {
        return histogram.getTotalCount() == 5
                && histogram.getValueAtPercentile(50) > 50_000
                && histogram.getMaxValue() > 200_000;
    }
}
