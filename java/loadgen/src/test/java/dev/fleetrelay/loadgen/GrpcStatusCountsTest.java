package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import io.grpc.Status;
import java.net.ConnectException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * A gRPC status before the measured window is a setup figure: it is kept (also when the run fails before t0, as
 * when sessions never come ONLINE) and is not a measured error. Inside the window it is an error by kind. Each phase
 * also keeps the status as the client saw it.
 */
class GrpcStatusCountsTest {

    private static final Status REFUSED = Status.UNAVAILABLE.withDescription("io exception")
            .withCause(new ConnectException("Connection refused"));

    @Test
    void statusesBeforeTheWindowAreSetupFiguresAndAreNotMeasuredErrors() {
        GrpcStatusCounts grpc = new GrpcStatusCounts();
        grpc.status(REFUSED, Instant.now());
        grpc.status(REFUSED, Instant.now());
        assertThat(grpc.setupErrors()).containsExactly(java.util.Map.entry("grpc_UNAVAILABLE", 2L));
        assertThat(grpc.setupDetails())
                .containsExactly(java.util.Map.entry("UNAVAILABLE: io exception (ConnectException: Connection refused)", 2L));
        assertThat(grpc.measuredDetails()).isEmpty();

        Instant t0 = Instant.now();
        LatencyRecorder recorder = new LatencyRecorder(t0, Duration.ofSeconds(60));
        CommandTracker tracker = new CommandTracker(recorder, 10_000);
        assertThat(grpc.measuredOpen()).isFalse();
        grpc.openMeasured(tracker, recorder);
        assertThat(grpc.measuredOpen()).isTrue();
        grpc.status(Status.CANCELLED, t0.plusSeconds(1));
        assertThat(recorder.errors()).containsExactly(java.util.Map.entry("grpc_CANCELLED", 1L));
        assertThat(grpc.setupErrors()).containsExactly(java.util.Map.entry("grpc_UNAVAILABLE", 2L));
        assertThat(grpc.measuredDetails()).containsExactly(java.util.Map.entry("CANCELLED", 1L));
    }

    /** Idle and REST count through the recorder; the window opens once and a second call does not move it. */
    @Test
    void aWindowWithoutATrackerCountsThroughTheRecorderAndOpensOnce() {
        GrpcStatusCounts grpc = new GrpcStatusCounts();
        Instant start = Instant.now();
        LatencyRecorder recorder = new LatencyRecorder(start, Duration.ofSeconds(60));
        grpc.openMeasured(null, recorder);
        grpc.openMeasured(new CommandTracker(new LatencyRecorder(start, Duration.ofSeconds(60)), 10_000), null);
        grpc.status(REFUSED, start.plusSeconds(1));
        assertThat(recorder.errors()).containsExactly(java.util.Map.entry("grpc_UNAVAILABLE", 1L));
        assertThat(grpc.setupErrors()).isEmpty();
        assertThat(grpc.measuredDetails()).hasSize(1);
    }

    @Test
    void detailsAreBoundedAndStillAddUp() {
        GrpcStatusCounts grpc = new GrpcStatusCounts();
        for (int i = 0; i < GrpcStatusCounts.MAX_DETAILS + 8; i++) {
            grpc.status(Status.UNAVAILABLE.withDescription("d" + i + "\nline"), Instant.now());
        }
        assertThat(grpc.setupDetails()).hasSize(GrpcStatusCounts.MAX_DETAILS + 1);
        assertThat(grpc.setupDetails().get(GrpcStatusCounts.OTHER_DETAIL)).isEqualTo(8L);
        assertThat(grpc.setupDetails().values().stream().mapToLong(Long::longValue).sum())
                .isEqualTo(GrpcStatusCounts.MAX_DETAILS + 8L);
        assertThat(grpc.setupDetails().keySet()).noneMatch(key -> key.contains("\n"));
        assertThat(grpc.setupErrors().get("grpc_UNAVAILABLE")).isEqualTo(GrpcStatusCounts.MAX_DETAILS + 8L);
    }

    /** A run that fails before t0 has no recorder; the summary still carries the setup statuses. */
    @Test
    void summaryOfARunThatFailedBeforeT0KeepsTheSetupStatuses() throws Exception {
        Path dir = Path.of("target", "loadgen-unit", "setup-grpc");
        Files.createDirectories(dir);
        Config config = Config.parse(new String[] {
                "--gateways", "10.0.0.1:9090",
                "--control-api", "http://10.0.0.2:8080",
                "--database-url", "postgres://loadgen:loadgen@10.0.0.3:5432/loadgen",
                "--devices", "2",
                "--rate", "1",
                "--count", "3",
                "--output", dir.toString(),
                "--run", "setupgrpc"
        });
        SummaryJson summary = new SummaryJson(config,
                StartChecks.evaluate(config.devices, new StartChecks.Limits(100_000, 32768, 60999)));
        GrpcStatusCounts grpc = new GrpcStatusCounts();
        grpc.status(REFUSED, Instant.now());
        summary.failure("devices did not become ONLINE");
        summary.grpc(grpc.setupErrors(), grpc.setupDetails(), grpc.measuredDetails());
        summary.capture(null, null, 0, 3, null, null, 0, 0, false);
        summary.exitCode(1);
        summary.write(dir.resolve("summary.json"));
        JsonNode root = JsonMapper.builder().build().readTree(Files.readString(dir.resolve("summary.json")));
        assertThat(root.get("setup").get("grpc_errors").get("grpc_UNAVAILABLE").asLong()).isEqualTo(1);
        assertThat(root.get("grpc_status_details").get("setup").size()).isEqualTo(1);
        assertThat(root.get("counts").get("errors").size()).isZero();
        assertThat(root.get("counts").get("reconnects").asLong()).isEqualTo(3);
    }
}
