package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.TimeZone;
import org.HdrHistogram.EncodableHistogram;
import org.HdrHistogram.Histogram;
import org.HdrHistogram.HistogramLogReader;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * Intended-second logs and {@code summary.json} are produced from one recorder. The committed fixture under
 * {@code check/testdata/synthetic} is that same output; {@code -Dloadgen.writeFixture=true} rewrites it.
 */
class SyntheticScheduleTest {

    private static final Instant T0 = Instant.parse("2026-01-01T00:00:00Z");
    private static final long WARMUP_SECONDS = 2;

    @Test
    void logsMatchTheSummaryAcrossTheWarmupCut() throws Exception {
        Path dir = Path.of("target", "loadgen-unit", "intended-window");
        build(dir);
        JsonNode summary = JsonMapper.builder().build().readTree(Files.readString(dir.resolve("summary.json")));
        assertThat(summary.get("parameters").get("warmup_seconds").asLong()).isEqualTo(WARMUP_SECONDS);
        assertSeries(dir.resolve("receipt.hlog"), summary.get("windows").get("warmup").get("receipt"),
                summary.get("windows").get("steady").get("receipt"));
        assertSeries(dir.resolve("ack.hlog"), summary.get("windows").get("warmup").get("ack"),
                summary.get("windows").get("steady").get("ack"));
        assertSeries(dir.resolve("lag.hlog"), summary.get("sender_lag").get("warmup"),
                summary.get("sender_lag").get("steady"));
        assertThat(summary.get("counts").get("submitted").asLong()).isEqualTo(6);
        assertThat(summary.get("counts").get("received").asLong()).isEqualTo(5);
        assertThat(summary.get("counts").get("acknowledgements").asLong()).isEqualTo(5);
        assertThat(summary.get("counts").get("timeouts").asLong()).isEqualTo(1);
        assertThat(summary.get("counts").get("receipt_less_failures").asLong()).isZero();
        assertThat(summary.get("counts").get("errors").get("http_500").asLong()).isEqualTo(1);
    }

    /** Warm-up sender lag of the committed fixtures: inside the 5 ms limit, and above it in {@code lagwarm}. */
    static final long WITHIN_WARMUP_LAG_US = 4_000;
    static final long BEYOND_WARMUP_LAG_US = 6_000;

    @Test
    void committedFixtureMatchesTheRegeneratedBytes() throws Exception {
        assertFixture("synthetic", WITHIN_WARMUP_LAG_US);
    }

    /** Same run with one warm-up sender lag of 6 ms: the checker's warm-up lag limit is tested on it. */
    @Test
    void committedWarmupLagFixtureMatchesTheRegeneratedBytes() throws Exception {
        assertFixture("lagwarm", BEYOND_WARMUP_LAG_US);
    }

    private static void assertFixture(String name, long warmupLagUs) throws Exception {
        boolean write = Boolean.getBoolean("loadgen.writeFixture");
        Path generated = write
                ? Path.of("check", "testdata", name)
                : Path.of("target", "loadgen-fixture", name);
        build(generated, warmupLagUs);
        if (write) {
            return;
        }
        Path committed = Path.of("check", "testdata", name);
        assertThat(Files.isDirectory(committed)).isTrue();
        try (var files = Files.list(generated)) {
            List<Path> names = files.filter(Files::isRegularFile).sorted().toList();
            assertThat(names).isNotEmpty();
            for (Path file : names) {
                Path expected = committed.resolve(file.getFileName().toString());
                assertThat(Files.readAllBytes(file)).as(file.getFileName().toString())
                        .isEqualTo(Files.readAllBytes(expected));
            }
        }
    }

    private static void assertSeries(Path log, JsonNode warmup, JsonNode steady) throws Exception {
        List<ReadInterval> intervals = read(log);
        assertThat(intervals).extracting(interval -> interval.second).containsExactly(0L, 1L, 2L, 3L);
        assertThat(intervals.get(2).histogram.getTotalCount()).isZero();
        assertWindow(merge(intervals, 0, WARMUP_SECONDS), warmup);
        assertWindow(merge(intervals, WARMUP_SECONDS, Long.MAX_VALUE), steady);
    }

    private static void assertWindow(Histogram histogram, JsonNode node) {
        assertThat(histogram.getTotalCount()).isEqualTo(node.get("count").asLong());
        if (histogram.getTotalCount() == 0) {
            assertThat(node.get("p50").isNull()).isTrue();
            assertThat(node.get("p90").isNull()).isTrue();
            assertThat(node.get("p99").isNull()).isTrue();
            assertThat(node.get("p99.9").isNull()).isTrue();
            assertThat(node.get("max").isNull()).isTrue();
            return;
        }
        assertThat(histogram.getValueAtPercentile(50)).isEqualTo(node.get("p50").asLong());
        assertThat(histogram.getValueAtPercentile(90)).isEqualTo(node.get("p90").asLong());
        assertThat(histogram.getValueAtPercentile(99)).isEqualTo(node.get("p99").asLong());
        assertThat(histogram.getValueAtPercentile(99.9)).isEqualTo(node.get("p99.9").asLong());
        assertThat(histogram.getMaxValue()).isEqualTo(node.get("max").asLong());
    }

    private static Histogram merge(List<ReadInterval> intervals, long from, long to) {
        Histogram merged = new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS);
        for (ReadInterval interval : intervals) {
            if (interval.second >= from && interval.second < to) {
                merged.add(interval.histogram);
            }
        }
        return merged;
    }

    /**
     * {@link HistogramLogReader} adds the log's start time when the interval stamps are relative, so the bucket is
     * the absolute start minus that start time.
     */
    private static List<ReadInterval> read(Path path) throws Exception {
        List<ReadInterval> out = new ArrayList<>();
        try (InputStream in = Files.newInputStream(path)) {
            HistogramLogReader reader = new HistogramLogReader(in);
            EncodableHistogram next;
            while ((next = reader.nextIntervalHistogram()) != null) {
                Histogram histogram = (Histogram) next;
                long second = Math.round(histogram.getStartTimeStamp() / 1000.0 - reader.getStartTimeSec());
                out.add(new ReadInterval(second, histogram));
            }
        }
        return out;
    }

    private record ReadInterval(long second, Histogram histogram) {}

    static void build(Path dir) throws Exception {
        build(dir, WITHIN_WARMUP_LAG_US);
    }

    static void build(Path dir, long warmupLagUs) throws Exception {
        TimeZone previous = TimeZone.getDefault();
        TimeZone.setDefault(TimeZone.getTimeZone("UTC"));
        try {
            Files.createDirectories(dir);
            LatencyRecorder recorder = new LatencyRecorder(T0, Duration.ofSeconds(WARMUP_SECONDS));
            record(recorder, warmupLagUs);
            HistogramLogs.writeIntended(dir, T0.toEpochMilli(), recorder);
            writeCpu(dir);
            Files.writeString(dir.resolve("gc.log"), """
                    [0.050s][info][gc] GC(0) Pause Young (Normal) (G1 Evacuation Pause) 12.345ms
                    [0.060s][info][gc] GC(0) Concurrent Mark Cycle
                    """);
            Config config = Config.parse(new String[] {
                    "--gateways", "127.0.0.1:9",
                    "--control-api", "http://127.0.0.1:9",
                    "--database-url", "postgres://loadgen:loadgen@127.0.0.1:9/loadgen",
                    "--operator-token", "dev-operator-token",
                    "--devices", "2",
                    "--rate", "1",
                    "--count", "6",
                    "--duration", "4",
                    "--warmup", "2",
                    "--timeout-ms", "10000",
                    "--output", dir.toString(),
                    "--run", "synthetic",
                    "--gc-log", "gc.log"
            });
            StartChecks.Decision decision = StartChecks.evaluate(config.devices,
                    new StartChecks.Limits(100_000, 32768, 60999));
            SummaryJson summary = new SummaryJson(config, decision);
            summary.clocks(List.of(
                    ClockChecks.of("start",
                            Instant.parse("2026-01-01T00:00:01Z"),
                            Instant.parse("2026-01-01T00:00:01.004Z"),
                            Instant.parse("2026-01-01T00:00:01.001Z"),
                            null),
                    ClockChecks.of("end",
                            Instant.parse("2026-01-01T00:00:05Z"),
                            Instant.parse("2026-01-01T00:00:05.003Z"),
                            Instant.parse("2026-01-01T00:00:05.002Z"),
                            null)));
            List<CpuSampler.Sample> samples = cpuSamples();
            long steadyFrom = 4_000_000_000L;
            CpuSampler.Report cpu = new CpuSampler.Report(samples, 4, "Cpus_allowed_list:\t0-3", steadyFrom, null,
                    CpuSampler.window(samples, 4, null), CpuSampler.window(samples, 4, steadyFrom));
            summary.grpc(java.util.Map.of(), java.util.Map.of(), java.util.Map.of());
            summary.measuredWindow(true);
            summary.capture(recorder, null, 6, 0, cpu, null, 0, 0, true);
            summary.exitCode(0);
            summary.write(dir.resolve("summary.json"));
        } finally {
            TimeZone.setDefault(previous);
        }
    }

    private static void record(LatencyRecorder recorder, long warmupLagUs) {
        sample(recorder, 100, 1_000, 2_000);
        sample(recorder, 200, 1_500, 2_500);
        sample(recorder, 1_100, 1_800, 2_800);
        sample(recorder, 1_500, 2_200, 3_200);
        sample(recorder, 3_100, 1_300, 2_300);
        lag(recorder, 100, warmupLagUs);
        lag(recorder, 3_100, 200);
        lag(recorder, 3_200, 400);
        Instant timedOut = T0.plusMillis(3_300);
        recorder.noteSubmitted(timedOut);
        recorder.noteTimeout(timedOut);
        recorder.noteError("http_500", T0.plusMillis(500));
    }

    private static void sample(LatencyRecorder recorder, long offsetMs, long receiptUs, long ackUs) {
        Instant intended = T0.plusMillis(offsetMs);
        String id = "c" + offsetMs;
        recorder.noteSubmitted(intended);
        recorder.recordReceipt(id, intended, intended, intended.plusNanos(receiptUs * 1_000L));
        recorder.recordAck(id, intended, intended, intended.plusNanos(ackUs * 1_000L));
    }

    private static void lag(LatencyRecorder recorder, long offsetMs, long lagUs) {
        Instant intended = T0.plusMillis(offsetMs);
        recorder.recordLag(intended, intended.plusNanos(lagUs * 1_000L));
    }

    private static void writeCpu(Path dir) throws Exception {
        CpuSampler.writeCsv(dir.resolve("cpu.csv"), cpuSamples());
    }

    /** Six 1 s intervals at 20% of 4 processors. The steady window starts at 4 s, so three intervals are steady. */
    private static List<CpuSampler.Sample> cpuSamples() {
        List<CpuSampler.Sample> samples = new ArrayList<>();
        long cpu = 0;
        for (int i = 0; i < 7; i++) {
            samples.add(new CpuSampler.Sample(1_000_000_000L + i * 1_000_000_000L, cpu));
            cpu += 800_000_000L;
        }
        return samples;
    }
}
