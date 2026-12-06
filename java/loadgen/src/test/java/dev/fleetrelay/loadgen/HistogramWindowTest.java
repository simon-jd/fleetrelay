package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import org.HdrHistogram.Histogram;
import org.junit.jupiter.api.Test;

/** Interval-log round trip, the warm-up cut on intended time, and the 1 ms clock bracket. */
class HistogramWindowTest {

    @Test
    void intervalLogRoundTrips() throws Exception {
        Histogram histogram = new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS);
        histogram.recordValue(1_500);
        histogram.recordValue(2_500);
        Path dir = Path.of("target", "loadgen-unit");
        Files.createDirectories(dir);
        Path path = dir.resolve("interval-roundtrip.hlog");
        HistogramLogs.write(path, 1_700_000_000_000L, List.of(
                new HistogramLogs.Interval(0, 1, histogram),
                new HistogramLogs.Interval(1, 2, new Histogram(LatencyRecorder.MAX_MICROS, 3))));
        List<Histogram> read = HistogramLogs.read(path);
        assertThat(read).hasSize(2);
        assertThat(read.get(0).getTotalCount()).isEqualTo(2);
        assertThat(read.get(0).getMaxValue()).isGreaterThanOrEqualTo(2_500);
        assertThat(read.get(1).getTotalCount()).isZero();
    }

    @Test
    void warmupCutFollowsIntendedTime() {
        Instant t0 = Instant.parse("2026-01-01T00:00:00Z");
        LatencyRecorder recorder = new LatencyRecorder(t0, Duration.ofSeconds(60));
        record(recorder, "early", t0.plusSeconds(1));
        record(recorder, "boundary-inside", t0.plusSeconds(60).minusMillis(1));
        record(recorder, "boundary", t0.plusSeconds(60));
        assertThat(recorder.snapshotReceiptWarmup().getTotalCount()).isEqualTo(2);
        assertThat(recorder.snapshotReceiptSteady().getTotalCount()).isEqualTo(1);
        assertThat(recorder.snapshotAckWarmup().getTotalCount()).isEqualTo(2);
        assertThat(recorder.snapshotAckSteady().getTotalCount()).isEqualTo(1);
    }

    @Test
    void clockBracketAllowsOneMillisecond() {
        Instant start = Instant.parse("2026-01-01T00:00:00Z");
        Instant end = start.plusMillis(20);
        assertThat(ClockChecks.within(start, end, start)).isTrue();
        assertThat(ClockChecks.within(start, end, end)).isTrue();
        assertThat(ClockChecks.within(start, end, start.minusMillis(1))).isTrue();
        assertThat(ClockChecks.within(start, end, end.plusMillis(1))).isTrue();
        assertThat(ClockChecks.within(start, end, start.minusMillis(1).minusNanos(1))).isFalse();
        assertThat(ClockChecks.within(start, end, end.plusMillis(1).plusNanos(1))).isFalse();
        assertThat(ClockChecks.failed(List.of())).isFalse();
        ClockChecks.Check missing = ClockChecks.of("start", start, end, null, null);
        assertThat(missing.ok()).isFalse();
        assertThat(ClockChecks.failed(List.of(missing))).isTrue();
        ClockChecks.Check inside = ClockChecks.of("end", start, end, start.plusMillis(5), "outside");
        assertThat(inside.ok()).isTrue();
        assertThat(inside.detail()).isNull();
    }

    private static void record(LatencyRecorder recorder, String id, Instant intended) {
        Instant observed = intended.plusMillis(4);
        recorder.recordReceipt(id, intended, intended, observed);
        recorder.recordAck(id, intended, intended, observed);
    }
}
