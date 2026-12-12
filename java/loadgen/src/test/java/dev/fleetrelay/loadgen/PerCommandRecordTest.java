package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.zip.GZIPInputStream;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

class PerCommandRecordTest {
    @TempDir Path out;

    @Test
    void receiptsAndAcksBeforeTheResponseAreJoinedOnce() throws Exception {
        var clock = Instant.EPOCH;
        var records = new PerCommandRecords();
        var recorder = new LatencyRecorder(clock, Duration.ofSeconds(1));
        var tracker = new CommandTracker(recorder, 1000, records);
        tracker.onDeviceCommand("ok", clock.plusMillis(3));
        records.ack("ok", clock.plusMillis(4));
        tracker.track("ok", clock, clock.plusMillis(1), false, clock.plusMillis(7));
        tracker.track("ok", clock.plusSeconds(1), clock.plusSeconds(1), false, clock.plusSeconds(1));
        tracker.track("lost", clock.plusSeconds(2), clock.plusSeconds(2), false, clock.plusSeconds(2));
        tracker.track("probe", clock, clock, true);
        tracker.sweep(clock.plusSeconds(3));
        tracker.freeze();
        Path path = out.resolve("commands.csv.gz");
        records.write(path, tracker);
        try (var reader = new BufferedReader(new InputStreamReader(
                new GZIPInputStream(Files.newInputStream(path)), StandardCharsets.UTF_8))) {
            assertThat(reader.lines().toList()).containsExactly(
                    "command_id,intended_us,sent_us,answered_us,receipt_us,ack_sent_us,window,duplicate,outcome",
                    "\"ok\",0,1000,7000,3000,4000,warmup,false,received",
                    "\"ok\",1000000,1000000,1000000,,,steady,true,receipt_less_failure",
                    "\"lost\",2000000,2000000,2000000,,,steady,false,timeout");
        }
    }

    @Test
    void anAbortedRunKeepsItsFileWithAnUnresolvedOutcome() throws Exception {
        var records = new PerCommandRecords();
        var tracker = new CommandTracker(new LatencyRecorder(Instant.EPOCH, Duration.ZERO), 1000, records);
        tracker.track("open", Instant.EPOCH, Instant.EPOCH, false, Instant.EPOCH);
        tracker.freeze();
        Path path = out.resolve("aborted.csv.gz");
        records.write(path, tracker);
        try (var reader = new BufferedReader(new InputStreamReader(
                new GZIPInputStream(Files.newInputStream(path)), StandardCharsets.UTF_8))) {
            assertThat(reader.lines().skip(1)).containsExactly("\"open\",0,0,0,,,steady,false,unresolved");
        }
    }

    @Test
    void theOptionIsOffByDefaultAndNeedsCommandSubmissions() {
        String[] open = {"--gateways", "gateway-a:9090", "--control-api", "http://control", "--database-url",
                "jdbc:postgresql://postgres/fleetrelay", "--rate", "1", "--devices", "1", "--count", "1",
                "--output", "outputs"};
        assertThat(Config.parse(open).perCommandOut).isNull();
        assertThat(Config.parse(with(open, "--per-command-out", "x.csv.gz")).perCommandOut).isEqualTo(Path.of("x.csv.gz"));
        assertThatThrownBy(() -> Config.parse(with(open, "--per-command-out", "x.csv.gz", "--idle")))
                .hasMessageContaining("--per-command-out requires open-loop");
    }

    private static String[] with(String[] base, String... more) {
        return java.util.stream.Stream.concat(java.util.Arrays.stream(base), java.util.Arrays.stream(more))
                .toArray(String[]::new);
    }

    @Test
    void traceReplayPreservesHistogramBytes() throws Exception {
        Path on = Files.createDirectory(out.resolve("on"));
        Path off = Files.createDirectory(out.resolve("off"));
        replay(on, new PerCommandRecords());
        replay(off, null);
        for (String name : new String[] {"ack.hlog", "receipt.hlog", "lag.hlog", "summary.json"}) {
            assertThat(Files.readAllBytes(on.resolve(name))).as(name).isEqualTo(Files.readAllBytes(off.resolve(name)));
        }
        assertThat(off.resolve("per-command.csv.gz")).doesNotExist();
    }

    @Test
    void defaultWritersMatchTheRecordedBaselineBytes() throws Exception {
        Path root = Path.of("").toAbsolutePath();
        while (root != null && !Files.isDirectory(root.resolve("docs/evidence"))) {
            root = root.getParent();
        }
        assertThat(root).isNotNull();
        Path evidence;
        try (var dirs = Files.list(root.resolve("docs/evidence"))) {
            evidence = dirs.filter(d -> d.getFileName().toString().endsWith("-phase6-hop-instrument"))
                    .sorted().reduce((a, b) -> b).orElseThrow();
        }
        Path reference = evidence.resolve("legacy-replay");
        var meta = tools.jackson.databind.json.JsonMapper.builder().build()
                .readTree(Files.readString(reference.resolve("reference.json")));
        String attempt = meta.path("attempt").asString();
        Path raw = evidence.resolve("selftest/open-on").resolve(attempt).resolve("loadgen/cpu.csv");
        Path rerun = out.resolve("recorded");
        // HistogramLogWriter includes a date in the start-time comment.
        String classpath = System.getProperty("surefire.test.class.path", System.getProperty("java.class.path"));
        Process replay = new ProcessBuilder(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-Duser.timezone=UTC", "-Duser.language=en", "-cp", classpath, LegacyOutputReplay.class.getName(),
                reference.resolve("recorded.tsv").toString(), raw.toString(), rerun.toString())
                .inheritIO().start();
        assertThat(replay.waitFor()).isZero();
        try (var files = Files.list(rerun)) {
            for (Path file : files.toList()) {
                assertThat(Files.readAllBytes(file)).as(file.getFileName().toString())
                        .isEqualTo(Files.readAllBytes(reference.resolve(file.getFileName())));
            }
        }
    }

    private static void replay(Path dir, PerCommandRecords records) throws Exception {
        Instant start = Instant.parse("2026-01-01T00:00:00Z");
        Config config = Config.parse(new String[]{"--gateways", "gateway-a:9090", "--control-api", "http://control",
                "--database-url", "jdbc:postgresql://postgres/fleetrelay", "--rate", "1", "--devices", "1",
                "--count", "1", "--output", "outputs", "--run", "replay", "--warmup", "0"});
        var recorder = new LatencyRecorder(start, Duration.ZERO);
        var tracker = new CommandTracker(recorder, 1000, records);
        tracker.track("one", start, start, false, start.plusMillis(3));
        tracker.onDeviceCommand("one", start.plusMillis(8));
        tracker.terminal("one", "SUCCEEDED", start.plusMillis(19));
        recorder.recordLag(start, start);
        recorder.noteSubmitted(start);
        var summary = new SummaryJson(config,
                StartChecks.evaluate(1, new StartChecks.Limits(100_000, 32768, 60999)));
        summary.capture(recorder, tracker, 1, 0, null, null, 0, 0, true);
        summary.write(dir.resolve("summary.json"));
        HistogramLogs.writeIntended(dir, start.toEpochMilli(), recorder);
        if (records != null) {
            records.write(dir.resolve("per-command.csv.gz"), tracker);
        }
    }
}
