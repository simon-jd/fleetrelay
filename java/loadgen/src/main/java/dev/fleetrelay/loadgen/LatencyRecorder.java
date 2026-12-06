package dev.fleetrelay.loadgen;

import java.time.Duration;
import java.time.Instant;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.atomic.LongAdder;
import org.HdrHistogram.Histogram;
import org.HdrHistogram.Recorder;

/**
 * Latencies in microseconds, HdrHistogram with 3 significant digits and a 60s maximum. The recorded value is the
 * gap from the intended send time to the observation. {@link #recordAgainstActualSend} is the negative control: when
 * set, the same methods measure from the actual send time instead, which drops a stall that happened before the send.
 */
final class LatencyRecorder {

    static final long MAX_MICROS = 60_000_000L;
    static final int SIGNIFICANT_DIGITS = 3;

    /**
     * Package-private negative control. Production leaves this false, so both latencies use the intended send time.
     * A test sets it to show that the stall assertion then fails.
     */
    boolean recordAgainstActualSend;

    private final Instant t0;
    private final Duration warmup;
    private final Recorder receiptWarmup = recorder();
    private final Recorder receiptSteady = recorder();
    private final Recorder ackWarmup = recorder();
    private final Recorder ackSteady = recorder();
    private final Recorder lagWarmup = recorder();
    private final Recorder lagSteady = recorder();
    private final Recorder receiptInterval = recorder();
    private final Recorder lagInterval = recorder();
    private final ConcurrentMap<Long, Histogram> receiptBySecond = new ConcurrentHashMap<>();
    private final ConcurrentMap<Long, Histogram> ackBySecond = new ConcurrentHashMap<>();
    private final ConcurrentMap<Long, Histogram> lagBySecond = new ConcurrentHashMap<>();
    private final WindowCounts warmupCounts = new WindowCounts();
    private final WindowCounts steadyCounts = new WindowCounts();
    private final LongAdder receiptIds = new LongAdder();
    private final LongAdder ackIds = new LongAdder();

    /**
     * Counts of one window. A command's submission, timeout, receipt-less failure and status error belong to the
     * window of its intended send time; an error with no command (a gRPC stream status) to the window it happened in.
     */
    static final class WindowCounts {
        final LongAdder submitted = new LongAdder();
        final LongAdder timeouts = new LongAdder();
        final LongAdder receiptLess = new LongAdder();
        final ConcurrentMap<String, LongAdder> errors = new ConcurrentHashMap<>();

        long submitted() {
            return submitted.sum();
        }

        long timeouts() {
            return timeouts.sum();
        }

        long receiptLessFailures() {
            return receiptLess.sum();
        }

        Map<String, Long> errors() {
            Map<String, Long> out = new TreeMap<>();
            errors.forEach((k, v) -> {
                long n = v.sum();
                if (n > 0) {
                    out.put(k, n);
                }
            });
            return out;
        }
    }

    LatencyRecorder(Instant t0, Duration warmup) {
        this.t0 = t0;
        this.warmup = warmup;
    }

    /**
     * Sender lag is the send time minus intended. The open-loop run passes the time its submit task started on the
     * executor ({@link PacedSender.Sent}), so a queue in front of a saturated executor is lag. A send less than 1 ms
     * early is recorded as 1 µs. More than 1 ms early is {@code early_send} and is not a latency.
     */
    void recordLag(Instant intended, Instant sentAt) {
        final long raw;
        try {
            raw = Duration.between(intended, sentAt).toNanos() / 1_000L;
        } catch (ArithmeticException e) {
            noteError("above_histogram_max", intended);
            return;
        }
        if (raw < -1_000L) {
            noteError("early_send", intended);
            return;
        }
        long us = Math.max(0L, raw);
        if (us > MAX_MICROS) {
            noteError("above_histogram_max", intended);
            return;
        }
        record(bucket(lagBySecond, intended), warmup(intended) ? lagWarmup : lagSteady, lagInterval, us);
    }

    /** False when the observation is not a latency (negative, or above the histogram maximum). */
    boolean recordReceipt(String id, Instant intended, Instant actualSend, Instant received) {
        long us = micros(base(intended, actualSend), received, intended);
        if (us == Long.MIN_VALUE) {
            noteReceiptLessFailure(intended);
            return false;
        }
        record(bucket(receiptBySecond, intended), warmup(intended) ? receiptWarmup : receiptSteady, receiptInterval, us);
        receiptIds.increment();
        return true;
    }

    void recordAck(String id, Instant intended, Instant actualSend, Instant acked) {
        long us = micros(base(intended, actualSend), acked, intended);
        if (us == Long.MIN_VALUE) {
            return;
        }
        record(bucket(ackBySecond, intended), warmup(intended) ? ackWarmup : ackSteady, null, us);
        ackIds.increment();
    }

    /** An accepted submission (a command id came back), in the window of its intended send time. */
    void noteSubmitted(Instant intended) {
        counts(intended).submitted.increment();
    }

    void noteTimeout(Instant intended) {
        counts(intended).timeouts.increment();
    }

    /** An accepted submission that is neither a receipt latency nor a timeout. See {@link CommandTracker}. */
    void noteReceiptLessFailure(Instant intended) {
        counts(intended).receiptLess.increment();
    }

    /**
     * An error by kind. {@code at} is the command's intended send time, or for an error with no command the time it
     * happened; it chooses the window.
     */
    void noteError(String kind, Instant at) {
        counts(at).errors.computeIfAbsent(kind, k -> new LongAdder()).increment();
    }

    WindowCounts warmupCounts() {
        return warmupCounts;
    }

    WindowCounts steadyCounts() {
        return steadyCounts;
    }

    long timeouts() {
        return warmupCounts.timeouts() + steadyCounts.timeouts();
    }

    long receiptLessFailures() {
        return warmupCounts.receiptLessFailures() + steadyCounts.receiptLessFailures();
    }

    long receiptCount() {
        return receiptIds.sum();
    }

    long ackCount() {
        return ackIds.sum();
    }

    /** Both windows added together. */
    Map<String, Long> errors() {
        Map<String, Long> out = new TreeMap<>(warmupCounts.errors());
        steadyCounts.errors().forEach((k, v) -> out.merge(k, v, Long::sum));
        return out;
    }

    /** One-shot snapshot. A second call returns the counts recorded after this one. */
    Histogram snapshotReceiptWarmup() {
        return receiptWarmup.getIntervalHistogram();
    }

    Histogram snapshotReceiptSteady() {
        return receiptSteady.getIntervalHistogram();
    }

    Histogram snapshotAckWarmup() {
        return ackWarmup.getIntervalHistogram();
    }

    Histogram snapshotAckSteady() {
        return ackSteady.getIntervalHistogram();
    }

    Histogram snapshotLagWarmup() {
        return lagWarmup.getIntervalHistogram();
    }

    Histogram snapshotLagSteady() {
        return lagSteady.getIntervalHistogram();
    }

    Histogram snapshotReceiptInterval() {
        return receiptInterval.getIntervalHistogram();
    }

    Histogram snapshotLagInterval() {
        return lagInterval.getIntervalHistogram();
    }

    Map<Long, Histogram> receiptBuckets() {
        return receiptBySecond;
    }

    Map<Long, Histogram> ackBuckets() {
        return ackBySecond;
    }

    Map<Long, Histogram> lagBuckets() {
        return lagBySecond;
    }

    /**
     * Merge of the per-intended-second buckets whose index is in {@code [fromInclusive, toExclusive)}. Warm-up is
     * {@code [0, W)} and steady is {@code [W, ∞)}. The same buckets are written to the interval logs.
     */
    Histogram mergeBuckets(Map<Long, Histogram> buckets, long fromInclusive, long toExclusive) {
        Histogram merged = new Histogram(MAX_MICROS, SIGNIFICANT_DIGITS);
        for (Map.Entry<Long, Histogram> entry : buckets.entrySet()) {
            long second = entry.getKey();
            if (second >= fromInclusive && second < toExclusive) {
                merged.add(entry.getValue());
            }
        }
        return merged;
    }

    /** Whole seconds of the warm-up window. Bucket {@code k} is warm-up when {@code k <} this value. */
    long warmupSeconds() {
        return warmup.toSeconds();
    }

    private Instant base(Instant intended, Instant actualSend) {
        return recordAgainstActualSend ? actualSend : intended;
    }

    private boolean warmup(Instant intended) {
        return intended.isBefore(t0.plus(warmup));
    }

    private WindowCounts counts(Instant at) {
        return warmup(at) ? warmupCounts : steadyCounts;
    }

    private Histogram bucket(ConcurrentMap<Long, Histogram> buckets, Instant intended) {
        long second = Duration.between(t0, intended).toSeconds();
        if (second < 0) {
            second = 0;
        }
        return buckets.computeIfAbsent(second, s -> new Histogram(MAX_MICROS, SIGNIFICANT_DIGITS));
    }

    private void record(Histogram bucket, Recorder window, Recorder interval, long us) {
        long value = Math.max(1, us);
        synchronized (bucket) {
            bucket.recordValue(value);
        }
        window.recordValue(value);
        if (interval != null) {
            interval.recordValue(value);
        }
    }

    private long micros(Instant start, Instant end, Instant intended) {
        final long us;
        try {
            us = Duration.between(start, end).toNanos() / 1_000L;
        } catch (ArithmeticException e) {
            noteError("above_histogram_max", intended);
            return Long.MIN_VALUE;
        }
        if (us < 0) {
            noteError("negative_latency", intended);
            return Long.MIN_VALUE;
        }
        if (us > MAX_MICROS) {
            noteError("above_histogram_max", intended);
            return Long.MIN_VALUE;
        }
        return us;
    }

    private static Recorder recorder() {
        return new Recorder(MAX_MICROS, SIGNIFICANT_DIGITS);
    }
}
