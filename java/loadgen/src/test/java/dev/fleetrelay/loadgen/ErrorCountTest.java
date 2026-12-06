package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import io.grpc.Status;
import java.time.Duration;
import java.time.Instant;
import org.junit.jupiter.api.Test;

/** Timeouts and non-success outcomes are counted and are not latency samples. */
class ErrorCountTest {

    @Test
    void timeoutIsCountedAndALateObservationIsNotRecorded() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, 10_000);
        Instant intended = Instant.now().minusSeconds(30);
        tracker.track("late", intended, intended, false);
        tracker.sweep(Instant.now());
        tracker.onDeviceCommand("late", Instant.now());
        tracker.terminal("late", "SUCCEEDED", Instant.now());
        assertThat(recorder.timeouts()).isEqualTo(1);
        assertThat(recorder.receiptCount()).isZero();
        assertThat(recorder.ackCount()).isZero();
        assertThat(recorder.snapshotReceiptWarmup().getTotalCount()).isZero();
        assertThat(recorder.snapshotAckWarmup().getTotalCount()).isZero();
    }

    @Test
    void httpGrpcAndNonSucceededAreCountedNotRecorded() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, 10_000);
        Instant now = Instant.now();
        tracker.noteHttp(500, now);
        tracker.noteHttpIo(now);
        tracker.noteGrpc(Status.Code.UNAVAILABLE, now);
        tracker.noteBadBody(now);
        tracker.track("failed", now, now, false);
        tracker.onDeviceCommand("failed", now.plusMillis(5));
        tracker.terminal("failed", "FAILED", now.plusMillis(20));
        tracker.terminal("failed", "FAILED", now.plusMillis(30));
        tracker.track("open", now, now, false);
        tracker.onDeviceCommand("open", now.plusMillis(1));
        tracker.noteUnresolved();
        assertThat(recorder.errors())
                .containsEntry("http_500", 1L)
                .containsEntry("http_io", 1L)
                .containsEntry("grpc_UNAVAILABLE", 1L)
                .containsEntry("http_bad_body", 1L)
                .containsEntry("status_FAILED", 1L)
                .containsEntry("status_UNRESOLVED", 1L);
        assertThat(recorder.ackCount()).isZero();
        assertThat(recorder.snapshotAckWarmup().getTotalCount()).isZero();
        assertThat(recorder.timeouts()).isZero();
        assertThat(recorder.receiptCount()).isEqualTo(2);
    }

    @Test
    void succeededAckIsRecordedOnce() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, 10_000);
        Instant now = Instant.now();
        tracker.track("ok", now, now, false);
        tracker.onDeviceCommand("ok", now.plusMillis(2));
        tracker.terminal("ok", "SUCCEEDED", now.plusMillis(30));
        tracker.terminal("ok", "SUCCEEDED", now.plusMillis(40));
        assertThat(recorder.ackCount()).isEqualTo(1);
        assertThat(recorder.receiptCount()).isEqualTo(1);
        assertThat(tracker.ackIds()).containsExactly("ok");
        assertThat(recorder.snapshotAckWarmup().getTotalCount()).isEqualTo(1);
    }

    @Test
    void probeIsExcluded() {
        LatencyRecorder recorder = recorder();
        CommandTracker tracker = new CommandTracker(recorder, 10_000);
        Instant now = Instant.now();
        tracker.track("probe", now, now, true);
        tracker.onDeviceCommand("probe", now.plusMillis(1));
        tracker.terminal("probe", "SUCCEEDED", now.plusMillis(5));
        tracker.sweep(now.plusSeconds(30));
        assertThat(recorder.receiptCount()).isZero();
        assertThat(recorder.ackCount()).isZero();
        assertThat(recorder.timeouts()).isZero();
    }

    private static LatencyRecorder recorder() {
        return new LatencyRecorder(Instant.now().minusSeconds(1), Duration.ofSeconds(60));
    }
}
