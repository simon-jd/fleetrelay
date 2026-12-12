package dev.fleetrelay.loadgen;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.List;

/** Uses only APIs present before per-command recording. The same source is compiled against both implementations. */
public final class LegacyOutputReplay {
    private LegacyOutputReplay() {}

    private static Instant instant(String micros) {
        return Instant.EPOCH.plus(Long.parseLong(micros), ChronoUnit.MICROS);
    }

    public static void main(String[] args) throws Exception {
        Path out = Path.of(args[2]);
        Files.createDirectories(out);
        var rows = Files.readAllLines(Path.of(args[0]));
        if (rows.size() < 2) {
            throw new IllegalArgumentException("empty recorded trace");
        }
        Instant start = instant(rows.get(1).split("\t")[1]);
        Config c = Config.parse(new String[]{"--gateways", "gateway-a:9090", "--control-api", "http://control",
                "--database-url", "jdbc:postgresql://postgres/fleetrelay", "--rate", "4", "--devices", "4",
                "--count", Integer.toString(rows.size()-1), "--output", "outputs", "--run", "replay", "--warmup", "5"});
        var recorder = new LatencyRecorder(start, Duration.ofSeconds(5));
        var tracker = new CommandTracker(recorder, c.timeoutMs);
        try (var receipt = new HistogramLogs.Log(out.resolve("receipt.obs.hlog"), start.toEpochMilli());
             var lag = new HistogramLogs.Log(out.resolve("lag.obs.hlog"), start.toEpochMilli())) {
            long bucket = 0;
            for (String line : rows.subList(1, rows.size())) {
                String[] r = line.split("\t", -1);
                Instant intended = instant(r[1]), sent = instant(r[2]);
                long second = Duration.between(start, intended).toSeconds();
                while (bucket < second) {
                    receipt.interval(bucket, bucket+1, recorder.snapshotReceiptInterval());
                    lag.interval(bucket, bucket+1, recorder.snapshotLagInterval());
                    bucket++;
                }
                tracker.track(r[0], intended, sent, false);
                recorder.recordLag(intended, sent);
                recorder.noteSubmitted(intended);
                if (!r[3].isEmpty()) {
                    tracker.onDeviceCommand(r[0], instant(r[3]));
                }
                if (!r[4].isEmpty()) {
                    tracker.terminal(r[0], r[5], instant(r[4]));
                }
            }
            receipt.interval(bucket, bucket+1, recorder.snapshotReceiptInterval());
            lag.interval(bucket, bucket+1, recorder.snapshotLagInterval());
            tracker.sweep(start.plusSeconds(bucket + 1000));
        }
        tracker.noteUnresolved();
        tracker.freeze();
        HistogramLogs.writeIntended(out, start.toEpochMilli(), recorder);
        List<CpuSampler.Sample> samples = new ArrayList<>();
        Files.readAllLines(Path.of(args[1])).stream().skip(1).forEach(line -> {
            String[] values = line.split(",");
            samples.add(new CpuSampler.Sample(Long.parseLong(values[0]), Long.parseLong(values[1])));
        });
        CpuSampler.writeCsv(out.resolve("cpu.csv"), samples);
        var report = new CpuSampler.Report(samples, 8, "20-27", null, null,
                CpuSampler.window(samples, 8, null), CpuSampler.window(samples, 8, null));
        var summary = new SummaryJson(c, StartChecks.evaluate(4, new StartChecks.Limits(100_000, 32768, 60999)));
        summary.capture(recorder, tracker, rows.size()-1, 0, report, null, 0, 0, true);
        summary.exitCode(0);
        summary.write(out.resolve("summary.json"));
    }
}
