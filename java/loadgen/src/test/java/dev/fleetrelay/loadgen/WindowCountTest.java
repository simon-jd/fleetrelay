package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import io.grpc.Status;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * Timeouts, receipt-less failures, accepted submissions and errors by kind are given for the warm-up and the steady
 * window separately. A command's outcome belongs to the window of its intended send time, even when it is observed
 * in the next window (a warm-up command that times out during the steady window is a warm-up timeout); a gRPC
 * stream status, which has no command, belongs to the window it happened in. Attributing by the time of observation
 * instead moves the warm-up timeout and status into the steady window and these assertions fail.
 */
class WindowCountTest {

    private static final Instant T0 = Instant.parse("2026-01-01T00:00:00Z");

    private static LatencyRecorder outcomes() {
        LatencyRecorder recorder = new LatencyRecorder(T0, Duration.ofSeconds(60));
        CommandTracker tracker = new CommandTracker(recorder, 10_000);
        // Warm-up command, never received: times out at 60 s, swept at 65 s.
        Instant lost = T0.plusSeconds(50);
        tracker.track("lost", lost, lost, false);
        recorder.noteSubmitted(lost);
        // Warm-up command received in the steady window and ending FAILED there.
        Instant failed = T0.plusMillis(59_500);
        tracker.track("failed", failed, failed, false);
        recorder.noteSubmitted(failed);
        tracker.onDeviceCommand("failed", T0.plusMillis(60_500));
        tracker.terminal("failed", "FAILED", T0.plusSeconds(61));
        // Warm-up submission refused with HTTP 500, answered in the steady window.
        tracker.noteHttp(500, T0.plusMillis(59_900));
        // Steady command, received.
        Instant ok = T0.plusSeconds(70);
        tracker.track("ok", ok, ok, false);
        recorder.noteSubmitted(ok);
        tracker.onDeviceCommand("ok", ok.plusMillis(100));
        // A stream status in the steady window.
        tracker.noteGrpc(Status.Code.UNAVAILABLE, T0.plusSeconds(61));
        tracker.sweep(T0.plusSeconds(65));
        return recorder;
    }

    @Test
    void outcomesBelongToTheWindowOfTheIntendedSendTime() {
        LatencyRecorder recorder = outcomes();
        LatencyRecorder.WindowCounts warmup = recorder.warmupCounts();
        LatencyRecorder.WindowCounts steady = recorder.steadyCounts();
        assertThat(warmup.submitted()).isEqualTo(2);
        assertThat(warmup.timeouts()).isEqualTo(1);
        assertThat(warmup.errors()).containsOnlyKeys("http_500", "status_FAILED");
        assertThat(steady.submitted()).isEqualTo(1);
        assertThat(steady.timeouts()).isZero();
        assertThat(steady.errors()).containsOnlyKeys("grpc_UNAVAILABLE");
        assertThat(recorder.timeouts()).isEqualTo(1);
        assertThat(recorder.errors()).containsOnlyKeys("http_500", "status_FAILED", "grpc_UNAVAILABLE");
        // Per window: submitted = received + timeouts + receipt-less failures.
        long warmupReceived = recorder.mergeBuckets(recorder.receiptBuckets(), 0, 60).getTotalCount();
        long steadyReceived = recorder.mergeBuckets(recorder.receiptBuckets(), 60, Long.MAX_VALUE).getTotalCount();
        assertThat(warmup.submitted()).isEqualTo(warmupReceived + warmup.timeouts() + warmup.receiptLessFailures());
        assertThat(steady.submitted()).isEqualTo(steadyReceived + steady.timeouts() + steady.receiptLessFailures());
    }

    @Test
    void summaryGivesTheCountsOfEachWindow() throws Exception {
        Path dir = Path.of("target", "loadgen-unit", "window-counts");
        Files.createDirectories(dir);
        Config config = Config.parse(new String[] {
                "--gateways", "10.0.0.1:9090",
                "--control-api", "http://10.0.0.2:8080",
                "--database-url", "postgres://loadgen:loadgen@10.0.0.3:5432/loadgen",
                "--devices", "2",
                "--rate", "1",
                "--count", "3",
                "--warmup", "60",
                "--output", dir.toString(),
                "--run", "windows"
        });
        SummaryJson summary = new SummaryJson(config,
                StartChecks.evaluate(config.devices, new StartChecks.Limits(100_000, 32768, 60999)));
        LatencyRecorder recorder = outcomes();
        summary.capture(recorder, null, 3, 0, null, null, 0, 0, true);
        summary.write(dir.resolve("summary.json"));
        JsonNode root = JsonMapper.builder().build().readTree(Files.readString(dir.resolve("summary.json")));
        JsonNode warmup = root.get("windows").get("warmup").get("counts");
        JsonNode steady = root.get("windows").get("steady").get("counts");
        assertThat(warmup.get("submitted").asLong()).isEqualTo(2);
        assertThat(warmup.get("timeouts").asLong()).isEqualTo(1);
        assertThat(warmup.get("receipt_less_failures").asLong()).isZero();
        assertThat(warmup.get("errors").get("http_500").asLong()).isEqualTo(1);
        assertThat(warmup.get("errors").get("status_FAILED").asLong()).isEqualTo(1);
        assertThat(steady.get("submitted").asLong()).isEqualTo(1);
        assertThat(steady.get("timeouts").asLong()).isZero();
        assertThat(steady.get("errors").get("grpc_UNAVAILABLE").asLong()).isEqualTo(1);
        assertThat(root.get("counts").get("timeouts").asLong()).isEqualTo(1);
        assertThat(root.get("counts").get("errors").size()).isEqualTo(3);
    }
}
