package dev.fleetrelay.loadgen;

import io.grpc.Status;
import java.time.Instant;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.atomic.LongAdder;

/**
 * Every gRPC status that ends a session attempt is counted once. Until {@link #openMeasured} is called it is a setup
 * figure ({@code setup.grpc_errors}), never dropped and never a measured error; from then on it is an error by kind
 * in the run's tracker or recorder. Both phases also keep the status as the client saw it (code, description and
 * cause) in {@code grpc_status_details}, so a summary says why a dial failed.
 *
 * <p>The run opens the measured window once, at the point its mode defines: an open-loop run at t0, a REST run when
 * its clients start, an idle run when every session has had its first server hello. Whether the window was opened
 * is written as {@code measured_window}.
 */
final class GrpcStatusCounts {

    /** Distinct details kept per phase; the rest are added under {@link #OTHER_DETAIL}. */
    static final int MAX_DETAILS = 32;
    static final String OTHER_DETAIL = "other";

    private final ConcurrentMap<String, LongAdder> setupErrors = new ConcurrentHashMap<>();
    private final ConcurrentMap<String, LongAdder> setupDetails = new ConcurrentHashMap<>();
    private final ConcurrentMap<String, LongAdder> measuredDetails = new ConcurrentHashMap<>();

    private volatile CommandTracker measuredTracker;
    private volatile LatencyRecorder measuredRecorder;
    private volatile boolean measured;

    /**
     * Opens the measured window: from now on a status is counted through {@code tracker} when it is not null (open
     * loop), otherwise through {@code recorder} (idle, REST). Called once per run; a later call is ignored.
     */
    synchronized void openMeasured(CommandTracker tracker, LatencyRecorder recorder) {
        if (measured) {
            return;
        }
        if (tracker == null && recorder == null) {
            throw new IllegalArgumentException("a measured window needs a tracker or a recorder");
        }
        measuredTracker = tracker;
        measuredRecorder = recorder;
        measured = true;
    }

    /** True once {@link #openMeasured} was called. */
    boolean measuredOpen() {
        return measured;
    }

    void status(Status status, Instant at) {
        String detail = detail(status);
        CommandTracker tracker;
        LatencyRecorder recorder;
        boolean open;
        synchronized (this) {
            open = measured;
            tracker = measuredTracker;
            recorder = measuredRecorder;
        }
        if (open && tracker != null) {
            tracker.noteGrpc(status.getCode(), at);
            count(measuredDetails, detail);
        } else if (open) {
            recorder.noteError("grpc_" + status.getCode().name(), at);
            count(measuredDetails, detail);
        } else {
            setupErrors.computeIfAbsent("grpc_" + status.getCode().name(), k -> new LongAdder()).increment();
            count(setupDetails, detail);
        }
    }

    Map<String, Long> setupErrors() {
        return sums(setupErrors);
    }

    Map<String, Long> setupDetails() {
        return sums(setupDetails);
    }

    Map<String, Long> measuredDetails() {
        return sums(measuredDetails);
    }

    /**
     * One line for a status: code, description and the cause's class and message, control characters replaced, at
     * most 240 characters.
     */
    static String detail(Status status) {
        StringBuilder out = new StringBuilder(status.getCode().name());
        if (status.getDescription() != null && !status.getDescription().isBlank()) {
            out.append(": ").append(status.getDescription());
        }
        Throwable cause = status.getCause();
        if (cause != null) {
            out.append(" (").append(cause.getClass().getSimpleName());
            if (cause.getMessage() != null) {
                out.append(": ").append(cause.getMessage());
            }
            out.append(')');
        }
        String line = out.toString().replaceAll("\\p{Cntrl}", " ");
        return line.length() > 240 ? line.substring(0, 240) : line;
    }

    private static void count(ConcurrentMap<String, LongAdder> details, String detail) {
        String key = detail;
        synchronized (details) {
            if (!details.containsKey(key) && details.size() >= MAX_DETAILS) {
                key = OTHER_DETAIL;
            }
            details.computeIfAbsent(key, k -> new LongAdder()).increment();
        }
    }

    private static Map<String, Long> sums(ConcurrentMap<String, LongAdder> counts) {
        Map<String, Long> out = new TreeMap<>();
        counts.forEach((k, v) -> out.put(k, v.sum()));
        return out;
    }
}
