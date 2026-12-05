package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Random;
import java.util.TimeZone;
import java.util.TreeSet;
import org.HdrHistogram.Histogram;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * A second committed fixture, {@code check/testdata/wide}. The schedule is fixed and seeded. Receipt, ack and
 * sender lag each have at least 2 000 samples over 6 intended seconds, warm-up W = 2. Receipt and ack cover 1 µs,
 * every power of two up to {@link LatencyRecorder#MAX_MICROS}, the value just below and just above each magnitude
 * bucket boundary from 2^11 through 2^25, the maximum, and a heavy tail whose steady p99 and p99.9 sit in different
 * high buckets. Clock instants have 9 fractional digits. {@code -Dloadgen.writeFixture=true} rewrites the fixture;
 * otherwise the test regenerates it and requires the bytes to match.
 */
class WideFixtureTest {

    private static final Instant T0 = Instant.parse("2026-01-01T00:00:00Z");
    private static final int WARMUP_SECONDS = 2;
    private static final int SECONDS = 6;
    private static final int STEADY_SAMPLES = 2_000;
    private static final int WARMUP_SAMPLES = 400;
    private static final long TAIL_A_MICROS = 8_000_000L;
    private static final int TAIL_A_COUNT = 100;
    private static final int TAIL_MAX_COUNT = 10;

    @Test
    void committedWideFixtureMatchesTheRegeneratedBytes() throws Exception {
        boolean write = Boolean.getBoolean("loadgen.writeFixture");
        Path generated = write
                ? Path.of("check", "testdata", "wide")
                : Path.of("target", "loadgen-fixture", "wide");
        build(generated);
        if (write) {
            return;
        }
        Path committed = Path.of("check", "testdata", "wide");
        assertThat(Files.isDirectory(committed)).isTrue();
        List<String> names;
        try (var files = Files.list(generated)) {
            names = files.filter(Files::isRegularFile).map(path -> path.getFileName().toString()).sorted().toList();
        }
        List<String> committedNames;
        try (var files = Files.list(committed)) {
            committedNames = files.filter(Files::isRegularFile)
                    .map(path -> path.getFileName().toString()).sorted().toList();
        }
        assertThat(names).containsExactlyInAnyOrderElementsOf(committedNames);
        assertThat(names).isNotEmpty();
        for (String name : names) {
            assertThat(Files.readAllBytes(generated.resolve(name))).as(name)
                    .isEqualTo(Files.readAllBytes(committed.resolve(name)));
        }
    }

    private static void build(Path dir) throws Exception {
        TimeZone previous = TimeZone.getDefault();
        TimeZone.setDefault(TimeZone.getTimeZone("UTC"));
        try {
            Files.createDirectories(dir);
            LatencyRecorder recorder = new LatencyRecorder(T0, Duration.ofSeconds(WARMUP_SECONDS));
            record(recorder);
            assertSchedule(recorder);
            HistogramLogs.writeIntended(dir, T0.toEpochMilli(), recorder);
            assertThat(Files.readAllBytes(dir.resolve("receipt.hlog")))
                    .isNotEqualTo(Files.readAllBytes(dir.resolve("ack.hlog")));
            CpuSampler.writeCsv(dir.resolve("cpu.csv"), cpuSamples());
            Files.writeString(dir.resolve("gc.log"), """
                    [0.050s][info][gc] GC(0) Pause Young (Normal) (G1 Evacuation Pause) 12.345ms
                    [1.250s][info][gc] GC(1) Pause Young (Normal) (G1 Evacuation Pause) 3.500ms
                    [1.260s][info][gc] GC(1) Concurrent Mark Cycle
                    """);
            Config config = Config.parse(new String[] {
                    "--gateways", "127.0.0.1:9",
                    "--control-api", "http://127.0.0.1:9",
                    "--database-url", "postgres://loadgen:loadgen@127.0.0.1:9/loadgen",
                    "--operator-token", "dev-operator-token",
                    "--devices", "2",
                    "--rate", "400",
                    "--count", "2400",
                    "--duration", "6",
                    "--warmup", "2",
                    "--timeout-ms", "10000",
                    "--output", dir.toString(),
                    "--run", "wide",
                    "--gc-log", "gc.log"
            });
            StartChecks.Decision decision = StartChecks.evaluate(config.devices,
                    new StartChecks.Limits(100_000, 32768, 60999));
            SummaryJson summary = new SummaryJson(config, decision);
            summary.clocks(List.of(
                    ClockChecks.of("start",
                            Instant.parse("2026-01-01T00:00:01.123456789Z"),
                            Instant.parse("2026-01-01T00:00:01.125678901Z"),
                            Instant.parse("2026-01-01T00:00:01.124567893Z"),
                            null),
                    ClockChecks.of("end",
                            Instant.parse("2026-01-01T00:00:08.900000001Z"),
                            Instant.parse("2026-01-01T00:00:08.900000901Z"),
                            Instant.parse("2026-01-01T00:00:08.900000401Z"),
                            null)));
            List<CpuSampler.Sample> samples = cpuSamples();
            long steadyFrom = 4_000_000_000L;
            CpuSampler.Report cpu = new CpuSampler.Report(samples, 4, "Cpus_allowed_list:\t0-3", steadyFrom, null,
                    CpuSampler.window(samples, 4, null), CpuSampler.window(samples, 4, steadyFrom));
            long received = recorder.receiptCount();
            summary.grpc(java.util.Map.of(), java.util.Map.of(), java.util.Map.of());
            summary.measuredWindow(true);
            summary.capture(recorder, null, received, 0, cpu, null, 0, 0, true);
            summary.exitCode(0);
            summary.write(dir.resolve("summary.json"));
            assertSummary(dir.resolve("summary.json"), received);
        } finally {
            TimeZone.setDefault(previous);
        }
    }

    /**
     * Steady window, 2 000 samples. 100 copies of 8 000 000 µs and 10 copies of the maximum sit above a bulk that
     * stays under 8 000 000 µs, so p99 (count 1 980) is the 8 s bucket and p99.9 (count 1 998) is the maximum's
     * bucket. Coverage values at or above 8 000 000 µs are part of that top and stay above the 8 s equivalent range.
     */
    private static List<Long> steadyMicros() {
        List<Long> low = new ArrayList<>();
        List<Long> highOther = new ArrayList<>();
        for (long value : coverageMicros()) {
            if (value >= TAIL_A_MICROS && value != LatencyRecorder.MAX_MICROS) {
                highOther.add(value);
            } else if (value < TAIL_A_MICROS) {
                low.add(value);
            }
        }
        int fillers = STEADY_SAMPLES - low.size() - TAIL_A_COUNT - highOther.size() - TAIL_MAX_COUNT;
        if (fillers < 0) {
            throw new IllegalStateException("coverage does not fit in the steady window: " + fillers);
        }
        List<Long> values = new ArrayList<>(STEADY_SAMPLES);
        values.addAll(low);
        Random random = new Random(20260101L);
        for (int i = 0; i < fillers; i++) {
            values.add(1L + random.nextInt(1_000_000));
        }
        for (int i = 0; i < TAIL_A_COUNT; i++) {
            values.add(TAIL_A_MICROS);
        }
        values.addAll(highOther);
        for (int i = 0; i < TAIL_MAX_COUNT; i++) {
            values.add(LatencyRecorder.MAX_MICROS);
        }
        if (values.size() != STEADY_SAMPLES) {
            throw new IllegalStateException("steady size " + values.size());
        }
        return values;
    }

    private static List<Long> warmupMicros() {
        List<Long> values = new ArrayList<>(WARMUP_SAMPLES);
        values.add(1L);
        Random random = new Random(20260102L);
        while (values.size() < WARMUP_SAMPLES) {
            values.add(1L + random.nextInt(100_000));
        }
        return values;
    }

    /** Inside the 5 ms sender-lag limit; the receipt and acknowledgement series cover the histogram range. */
    private static List<Long> lagWarmupMicros() {
        List<Long> values = new ArrayList<>(WARMUP_SAMPLES);
        Random random = new Random(7L);
        while (values.size() < WARMUP_SAMPLES) {
            values.add(1L + random.nextInt(3_000));
        }
        return values;
    }

    private static List<Long> lagSteadyMicros() {
        List<Long> values = new ArrayList<>(STEADY_SAMPLES);
        Random random = new Random(11L);
        for (int i = 0; i < STEADY_SAMPLES; i++) {
            values.add(1L + random.nextInt(3_000));
        }
        return values;
    }

    private static List<Long> coverageMicros() {
        TreeSet<Long> values = new TreeSet<>();
        values.add(1L);
        for (long value = 1; value <= LatencyRecorder.MAX_MICROS; value *= 2) {
            values.add(value);
        }
        for (int exp = 11; exp <= 25; exp++) {
            long boundary = 1L << exp;
            values.add(boundary - 1);
            values.add(boundary);
            if (boundary + 1 <= LatencyRecorder.MAX_MICROS) {
                values.add(boundary + 1);
            }
        }
        values.add(LatencyRecorder.MAX_MICROS);
        return List.copyOf(values);
    }

    private static Map<Integer, List<Long>> spread(List<Long> values, int firstSecond, int seconds, boolean reverse) {
        Map<Integer, List<Long>> out = new LinkedHashMap<>();
        for (int second = 0; second < seconds; second++) {
            out.put(firstSecond + second, new ArrayList<>());
        }
        for (int i = 0; i < values.size(); i++) {
            int slot = i % seconds;
            if (reverse) {
                slot = seconds - 1 - slot;
            }
            out.get(firstSecond + slot).add(values.get(i));
        }
        return out;
    }

    private static void record(LatencyRecorder recorder) {
        Map<Integer, List<Long>> receipt = new LinkedHashMap<>();
        receipt.putAll(spread(warmupMicros(), 0, WARMUP_SECONDS, false));
        receipt.putAll(spread(steadyMicros(), WARMUP_SECONDS, SECONDS - WARMUP_SECONDS, false));
        Map<Integer, List<Long>> ack = new LinkedHashMap<>();
        ack.putAll(spread(warmupMicros(), 0, WARMUP_SECONDS, true));
        ack.putAll(spread(steadyMicros(), WARMUP_SECONDS, SECONDS - WARMUP_SECONDS, true));
        Map<Integer, List<Long>> lag = new LinkedHashMap<>();
        lag.putAll(spread(lagWarmupMicros(), 0, WARMUP_SECONDS, false));
        lag.putAll(spread(lagSteadyMicros(), WARMUP_SECONDS, SECONDS - WARMUP_SECONDS, false));
        int n = 0;
        for (int second = 0; second < SECONDS; second++) {
            List<Long> receipts = receipt.get(second);
            List<Long> acks = ack.get(second);
            assertThat(acks).hasSameSizeAs(receipts);
            for (int i = 0; i < receipts.size(); i++) {
                Instant intended = T0.plusSeconds(second).plusMillis(i);
                String id = "w" + n;
                n++;
                recorder.noteSubmitted(intended);
                recorder.recordReceipt(id, intended, intended, intended.plusNanos(receipts.get(i) * 1_000L));
                recorder.recordAck(id, intended, intended, intended.plusNanos(acks.get(i) * 1_000L));
            }
            List<Long> lags = lag.get(second);
            for (int i = 0; i < lags.size(); i++) {
                Instant intended = T0.plusSeconds(second).plusMillis(i);
                recorder.recordLag(intended, intended.plusNanos(lags.get(i) * 1_000L));
            }
        }
    }

    private static void assertSchedule(LatencyRecorder recorder) {
        assertThat(recorder.receiptCount()).isGreaterThanOrEqualTo(2_000);
        assertThat(recorder.ackCount()).isEqualTo(recorder.receiptCount());
        for (long second = 0; second < SECONDS; second++) {
            assertThat(recorder.receiptBuckets().get(second).getTotalCount()).as("receipt second %s", second)
                    .isPositive();
            assertThat(recorder.ackBuckets().get(second).getTotalCount()).as("ack second %s", second).isPositive();
            assertThat(recorder.lagBuckets().get(second).getTotalCount()).as("lag second %s", second).isPositive();
        }
        Histogram receiptSteady = recorder.mergeBuckets(recorder.receiptBuckets(), WARMUP_SECONDS, Long.MAX_VALUE);
        Histogram ackSteady = recorder.mergeBuckets(recorder.ackBuckets(), WARMUP_SECONDS, Long.MAX_VALUE);
        assertThat(receiptSteady.getTotalCount()).isEqualTo(STEADY_SAMPLES);
        assertTail(receiptSteady);
        assertTail(ackSteady);
        assertThat(recorder.mergeBuckets(recorder.receiptBuckets(), 0, WARMUP_SECONDS).getTotalCount())
                .isEqualTo(WARMUP_SAMPLES);
        for (long value = 1; value <= LatencyRecorder.MAX_MICROS; value *= 2) {
            assertThat(receiptSteady.getCountAtValue(value)).as("receipt power of two %s", value).isPositive();
            assertThat(ackSteady.getCountAtValue(value)).as("ack power of two %s", value).isPositive();
        }
        for (int exp = 11; exp <= 25; exp++) {
            long boundary = 1L << exp;
            assertThat(receiptSteady.getCountAtValue(boundary - 1)).as("below %s", boundary).isPositive();
            assertThat(receiptSteady.getCountAtValue(Math.min(boundary + 1, LatencyRecorder.MAX_MICROS)))
                    .as("above %s", boundary).isPositive();
        }
        assertThat(receiptSteady.getCountAtValue(LatencyRecorder.MAX_MICROS)).isGreaterThanOrEqualTo(TAIL_MAX_COUNT);
        Histogram lagAll = recorder.mergeBuckets(recorder.lagBuckets(), 0, Long.MAX_VALUE);
        assertThat(lagAll.getTotalCount()).isGreaterThanOrEqualTo(2_000);
        // The receipt and acknowledgement series cover the histogram range; the sender lag stays inside the 5 ms
        // limit in both windows (the checker's limit holds in the warm-up window too).
        Histogram lagWarmup = recorder.mergeBuckets(recorder.lagBuckets(), 0, WARMUP_SECONDS);
        Histogram lagSteady = recorder.mergeBuckets(recorder.lagBuckets(), WARMUP_SECONDS, Long.MAX_VALUE);
        assertThat(lagWarmup.getValueAtPercentile(99.9)).isLessThan(5_000);
        assertThat(lagSteady.getValueAtPercentile(99.9)).isLessThan(5_000);
    }

    private static void assertTail(Histogram steady) {
        long p99 = steady.getValueAtPercentile(99);
        long p999 = steady.getValueAtPercentile(99.9);
        assertThat(p99).isGreaterThan(1_000_000L);
        assertThat(p999).isGreaterThan(p99);
        assertThat(magnitudeBucket(p99)).isGreaterThanOrEqualTo(10);
        assertThat(magnitudeBucket(p999)).isGreaterThanOrEqualTo(10);
        assertThat(magnitudeBucket(p99)).isNotEqualTo(magnitudeBucket(p999));
    }

    /** Magnitude bucket for a 3-significant-digit histogram whose unit magnitude is 0. */
    private static int magnitudeBucket(long value) {
        int subBucketCountMagnitude = 11;
        int leadingZeroCountBase = 64 - subBucketCountMagnitude;
        long subBucketMask = (1L << subBucketCountMagnitude) - 1L;
        return leadingZeroCountBase - Long.numberOfLeadingZeros(value | subBucketMask);
    }

    private static void assertSummary(Path summaryPath, long received) throws Exception {
        JsonNode summary = JsonMapper.builder().build().readTree(Files.readString(summaryPath));
        assertThat(summary.get("parameters").get("warmup_seconds").asInt()).isEqualTo(WARMUP_SECONDS);
        assertThat(summary.get("counts").get("submitted").asLong()).isEqualTo(received);
        assertThat(summary.get("counts").get("received").asLong()).isEqualTo(received);
        assertThat(summary.get("counts").get("timeouts").asLong()).isZero();
        assertThat(summary.get("counts").get("receipt_less_failures").asLong()).isZero();
        assertThat(summary.get("void").asBoolean()).isFalse();
        assertThat(summary.get("clock_checks")).hasSize(2);
        for (JsonNode check : summary.get("clock_checks")) {
            assertThat(check.get("ok").asBoolean()).isTrue();
            for (String field : List.of("submit_start", "submit_end", "created_at")) {
                assertThat(check.get(field).asString()).matches(".*\\.\\d{9}Z");
            }
        }
        assertThat(summary.get("sender_lag").get("steady").get("p99.9").asLong()).isLessThan(5_000);
    }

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
