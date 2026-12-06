package dev.fleetrelay.loadgen;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import org.HdrHistogram.EncodableHistogram;
import org.HdrHistogram.Histogram;
import org.HdrHistogram.HistogramLogReader;
import org.HdrHistogram.HistogramLogWriter;

/** HdrHistogram log format, one interval per call. The unit of every histogram is microseconds. */
final class HistogramLogs {

    record Interval(double startSec, double endSec, Histogram histogram) {}

    private HistogramLogs() {}

    static final class Log implements AutoCloseable {
        private final OutputStream out;
        private final PrintStream print;
        private final HistogramLogWriter log;

        Log(Path path, long startTimeMs) throws IOException {
            this.out = Files.newOutputStream(path);
            this.print = new PrintStream(out, true, StandardCharsets.UTF_8);
            this.log = new HistogramLogWriter(print);
            log.outputLogFormatVersion();
            log.outputStartTime(startTimeMs);
            log.outputLegend();
            log.outputComment("unit: microseconds");
            print.flush();
        }

        void interval(double startSec, double endSec, Histogram histogram) throws IOException {
            log.outputIntervalHistogram(startSec, endSec, histogram);
            print.flush();
        }

        @Override
        public void close() {
            print.flush();
            print.close();
        }
    }

    static void write(Path path, long startTimeMs, List<Interval> intervals) throws IOException {
        try (Log log = new Log(path, startTimeMs)) {
            for (Interval interval : intervals) {
                log.interval(interval.startSec(), interval.endSec(), interval.histogram());
            }
        }
    }

    static List<Histogram> read(Path path) throws IOException {
        List<Histogram> out = new ArrayList<>();
        try (InputStream in = Files.newInputStream(path)) {
            HistogramLogReader reader = new HistogramLogReader(in);
            EncodableHistogram next;
            while ((next = reader.nextIntervalHistogram()) != null) {
                if (next instanceof Histogram histogram) {
                    out.add(histogram);
                }
            }
        }
        return out;
    }

    /** One log line per intended-time second that has samples. {@code startSec} is seconds since {@code t0}. */
    static List<Interval> bySecond(Map<Long, Histogram> buckets) {
        List<Interval> out = new ArrayList<>();
        buckets.entrySet().stream()
                .sorted(Comparator.comparingLong(Map.Entry::getKey))
                .forEach(e -> out.add(new Interval(e.getKey(), e.getKey() + 1.0, e.getValue())));
        return out;
    }

    /**
     * Interval {@code k} covers intended times {@code [t0 + k s, t0 + k + 1 s)}. Seconds with no samples are written
     * as empty histograms so the log has no gaps from 0 through the last second.
     */
    static List<Interval> intendedSeconds(Map<Long, Histogram> buckets) {
        if (buckets.isEmpty()) {
            return List.of();
        }
        long max = 0;
        for (long key : buckets.keySet()) {
            if (key > max) {
                max = key;
            }
        }
        List<Interval> out = new ArrayList<>();
        for (long k = 0; k <= max; k++) {
            Histogram histogram = buckets.get(k);
            if (histogram == null) {
                histogram = new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS);
            }
            out.add(new Interval(k, k + 1.0, histogram));
        }
        return out;
    }

    /** {@code receipt.hlog}, {@code ack.hlog} and {@code lag.hlog}, start timestamp {@code t0}. */
    static void writeIntended(Path directory, long startTimeMs, LatencyRecorder recorder) throws IOException {
        write(directory.resolve("receipt.hlog"), startTimeMs, intendedSeconds(recorder.receiptBuckets()));
        write(directory.resolve("ack.hlog"), startTimeMs, intendedSeconds(recorder.ackBuckets()));
        write(directory.resolve("lag.hlog"), startTimeMs, intendedSeconds(recorder.lagBuckets()));
    }
}
