package dev.fleetrelay.loadgen;

import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.zip.GZIPOutputStream;

/** Optional per-submission readout. Device callbacks can precede the REST response on another thread. */
final class PerCommandRecords {
    private record Submission(String id, Instant intended, Instant sent, Instant answered, boolean warmup, boolean duplicate) {}
    private final List<Submission> submissions = new ArrayList<>();
    private final Map<String, Instant> receipts = new HashMap<>();
    private final Map<String, Instant> acks = new HashMap<>();

    synchronized void accepted(String id, Instant intended, Instant sent, Instant answered, boolean warmup, boolean duplicate) {
        submissions.add(new Submission(id, intended, sent, answered, warmup, duplicate));
    }

    synchronized void receipt(String id, Instant time) {
        receipts.putIfAbsent(id, time);
    }

    synchronized void ack(String id, Instant time) {
        acks.putIfAbsent(id, time);
    }

    synchronized void write(Path path, CommandTracker tracker) throws IOException {
        submissions.sort(Comparator.comparing(Submission::intended).thenComparing(Submission::id));
        try (var out = new BufferedWriter(new OutputStreamWriter(
                new GZIPOutputStream(Files.newOutputStream(path)), StandardCharsets.UTF_8))) {
            out.write("command_id,intended_us,sent_us,answered_us,receipt_us,ack_sent_us,window,duplicate,outcome\n");
            for (Submission s : submissions) {
                // A duplicate response counts as a separate accepted submission. It owns no device callback.
                String id = "\"" + s.id.replace("\"", "\"\"") + "\"";
                out.write(String.join(",", id, micros(s.intended), micros(s.sent), micros(s.answered),
                        micros(s.duplicate ? null : receipts.get(s.id)), micros(s.duplicate ? null : acks.get(s.id)),
                        s.warmup ? "warmup" : "steady", Boolean.toString(s.duplicate),
                        s.duplicate ? "receipt_less_failure" : tracker.outcome(s.id)));
                out.write('\n');
            }
        }
    }

    private static String micros(Instant time) {
        return time == null ? "" : Long.toString(time.getEpochSecond() * 1_000_000L + time.getNano() / 1_000);
    }
}
