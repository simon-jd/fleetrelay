package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import org.HdrHistogram.Histogram;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * REST throughput writes a 1 s histogram log. The summary latency and the request rate are that log:
 * merged counts and percentiles, and successes divided by the last interval end.
 */
class RestIntervalLogTest {

    @Test
    void intervalLogRoundTripsToTheSummaryFigures() throws Exception {
        Histogram first = histogram();
        first.recordValue(1_500);
        first.recordValue(2_500);
        Histogram second = histogram();
        second.recordValue(3_500);
        Map<Long, Histogram> buckets = new HashMap<>();
        buckets.put(0L, first);
        buckets.put(1L, second);

        List<HistogramLogs.Interval> intervals = Loadgen.restIntervals(buckets, 2.5);
        assertThat(intervals).hasSize(3);
        assertThat(intervals.get(2).startSec()).isEqualTo(2.0);
        assertThat(intervals.get(2).endSec()).isEqualTo(2.5);

        Path dir = Path.of("target", "loadgen-unit", "rest");
        Files.createDirectories(dir);
        Path log = dir.resolve("rest.hlog");
        HistogramLogs.write(log, 1_700_000_000_000L, intervals);

        List<Histogram> read = HistogramLogs.read(log);
        assertThat(read).hasSize(3);
        Histogram merged = histogram();
        read.forEach(merged::add);
        Histogram recorded = histogram();
        recorded.add(first);
        recorded.add(second);
        assertThat(merged.getTotalCount()).isEqualTo(3);
        assertThat(merged.getValueAtPercentile(50)).isEqualTo(recorded.getValueAtPercentile(50));
        assertThat(merged.getMaxValue()).isEqualTo(recorded.getMaxValue());

        String text = Files.readString(log);
        assertThat(text).contains("2.000,0.500,");
        double elapsed = 2.5;
        double requestsPerSecond = merged.getTotalCount() / elapsed;
        assertThat(requestsPerSecond).isEqualTo(1.2);
    }

    @Test
    void summaryOmitsTheConnectedTimeUntilTheLastSessionHellos() throws Exception {
        Path dir = Path.of("target", "loadgen-unit", "connected");
        Files.createDirectories(dir);
        Config config = Config.parse(new String[] {
                "--gateways", "10.0.0.1:9090",
                "--devices", "2",
                "--duration", "1",
                "--idle",
                "--output", dir.toString(),
                "--run", "idleconn"
        });
        StartChecks.Decision decision = StartChecks.evaluate(config.devices, new StartChecks.Limits(100_000, 32768, 60999));
        SummaryJson absent = new SummaryJson(config, decision);
        absent.capture(null, null, 0, 0, null, null, 0, 0, false);
        absent.exitCode(0);
        absent.write(dir.resolve("absent.json"));
        JsonNode without = JsonMapper.builder().build().readTree(Files.readString(dir.resolve("absent.json")));
        assertThat(without.has("sessions_connected_ns")).isFalse();
        assertThat(without.get("parameters").has("conn_csv_required")).isFalse();

        Config flagged = Config.parse(new String[] {
                "--gateways", "10.0.0.1:9090",
                "--devices", "2",
                "--duration", "1",
                "--idle",
                "--conn-csv-required",
                "--output", dir.toString(),
                "--run", "idleflag"
        });
        SummaryJson present = new SummaryJson(flagged, decision);
        present.sessionsConnected(1234L);
        present.capture(null, null, 0, 0, null, null, 0, 0, false);
        present.exitCode(0);
        present.write(dir.resolve("present.json"));
        JsonNode with = JsonMapper.builder().build().readTree(Files.readString(dir.resolve("present.json")));
        assertThat(with.get("sessions_connected_ns").asLong()).isEqualTo(1234L);
        assertThat(with.get("parameters").get("conn_csv_required").asBoolean()).isTrue();
    }

    private static Histogram histogram() {
        return new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS);
    }
}
