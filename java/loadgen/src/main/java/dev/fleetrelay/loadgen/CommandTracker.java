package dev.fleetrelay.loadgen;

import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;

/**
 * One row per accepted submission. A receipt at or after {@code intended + timeout} is a timeout and is not a
 * latency, including a receipt that arrives before {@link #sweep}. An HTTP failure, a non-SUCCEEDED terminal status,
 * or a gRPC status is counted by kind and is not recorded as a latency.
 *
 * <p>Count identity (I3), also checked from the summary by {@code java/loadgen/check/checker.py}:
 * {@code submitted = received + timeouts + receipt_less_failures}. {@code received} is a receipt latency.
 * {@code timeouts} were not received before the deadline. {@code receipt_less_failures} are accepted submissions that
 * are neither: a duplicate command id, or a receipt whose latency is negative or above the 60 s histogram maximum.
 * HTTP errors are not submissions. A gRPC status and a non-SUCCEEDED terminal status are errors by kind; a
 * non-SUCCEEDED status is a received command and is not a second term in the identity.
 */
final class CommandTracker {

    static final class Sample {
        final String id;
        final Instant intended;
        final Instant actualSend;
        final boolean probe;
        volatile Instant received;
        boolean receiptRecorded;
        volatile boolean timedOut;
        volatile boolean ackDone;

        Sample(String id, Instant intended, Instant actualSend, boolean probe) {
            this.id = id;
            this.intended = intended;
            this.actualSend = actualSend;
            this.probe = probe;
        }
    }

    /**
     * Package-private negative control. Production leaves this false, so a receipt at or after
     * {@code intended + timeout} is a timeout. A test sets it so the late-receipt assertion then fails.
     */
    boolean acceptLateReceipt;

    final PerCommandRecords records;
    private final LatencyRecorder recorder;
    private final long timeoutMs;
    private volatile boolean frozen;
    private final ConcurrentMap<String, Sample> byId = new ConcurrentHashMap<>();
    private final ConcurrentMap<String, Instant> early = new ConcurrentHashMap<>();
    private final Object[] stripes = new Object[64];
    private final List<String> receiptIds = new ArrayList<>();
    private final List<String> ackIds = new ArrayList<>();

    CommandTracker(LatencyRecorder recorder, long timeoutMs) {
        this(recorder, timeoutMs, null);
    }

    CommandTracker(LatencyRecorder recorder, long timeoutMs, PerCommandRecords records) {
        this.records = records;
        this.recorder = recorder;
        this.timeoutMs = timeoutMs;
        for (int i = 0; i < stripes.length; i++) {
            stripes[i] = new Object();
        }
    }

    Sample track(String id, Instant intended, Instant actualSend, boolean probe) {
        return track(id, intended, actualSend, probe, null);
    }

    Sample track(String id, Instant intended, Instant actualSend, boolean probe, Instant answered) {
        Sample sample = new Sample(id, intended, actualSend, probe);
        synchronized (stripe(id)) {
            Sample prior = byId.putIfAbsent(id, sample);
            if (records != null && !probe) {
                records.accepted(id, intended, actualSend, answered, recorder.warmup(intended), prior != null);
            }
            if (prior != null) {
                recorder.noteError("duplicate_command", intended);
                if (!probe) {
                    recorder.noteReceiptLessFailure(intended);
                }
                return prior;
            }
            Instant already = early.remove(id);
            if (already != null) {
                markReceived(sample, already);
            }
        }
        return sample;
    }

    void onDeviceCommand(String id, Instant received) {
        if (frozen || id == null || id.isEmpty()) {
            return;
        }
        synchronized (stripe(id)) {
            if (records != null) {
                records.receipt(id, received);
            }
            Sample sample = byId.get(id);
            if (sample == null) {
                early.putIfAbsent(id, received);
                return;
            }
            markReceived(sample, received);
        }
    }

    void sweep(Instant now) {
        if (frozen) {
            return;
        }
        for (Sample sample : byId.values()) {
            if (sample.probe || sample.timedOut || sample.received != null) {
                continue;
            }
            if (now.isBefore(sample.intended.plusMillis(timeoutMs))) {
                continue;
            }
            synchronized (stripe(sample.id)) {
                if (sample.probe || sample.timedOut || sample.received != null) {
                    continue;
                }
                sample.timedOut = true;
                sample.ackDone = true;
                recorder.noteTimeout(sample.intended);
            }
        }
    }

    void terminal(String id, String status, Instant updatedAt) {
        if (frozen || id == null) {
            return;
        }
        synchronized (stripe(id)) {
            Sample sample = byId.get(id);
            if (sample == null || sample.probe || sample.ackDone) {
                return;
            }
            if (sample.timedOut || sample.received == null) {
                return;
            }
            sample.ackDone = true;
            if ("SUCCEEDED".equals(status) && updatedAt != null) {
                recorder.recordAck(sample.id, sample.intended, sample.actualSend, updatedAt);
                synchronized (ackIds) {
                    ackIds.add(sample.id);
                }
            } else if ("SUCCEEDED".equals(status)) {
                recorder.noteError("status_SUCCEEDED", sample.intended);
            } else {
                recorder.noteError("status_" + status, sample.intended);
            }
        }
    }

    /** An HTTP failure of the submission of the command intended at {@code intended}. */
    void noteHttp(int status, Instant intended) {
        recorder.noteError("http_" + status, intended);
    }

    void noteHttpIo(Instant intended) {
        recorder.noteError("http_io", intended);
    }

    /** A gRPC status that ended a session attempt at {@code at}. */
    void noteGrpc(io.grpc.Status.Code code, Instant at) {
        recorder.noteError("grpc_" + code.name(), at);
    }

    void noteBadBody(Instant intended) {
        recorder.noteError("http_bad_body", intended);
    }

    /** Received, not timed out, and still not terminal when the run stops. */
    void noteUnresolved() {
        if (frozen) {
            return;
        }
        for (Sample sample : byId.values()) {
            synchronized (stripe(sample.id)) {
                if (sample.probe || sample.ackDone || sample.timedOut || sample.received == null) {
                    continue;
                }
                sample.ackDone = true;
                recorder.noteError("status_UNRESOLVED", sample.intended);
            }
        }
    }

    /** Further receipts and terminal updates are ignored. Timeouts already noted stay noted. */
    void freeze() {
        frozen = true;
    }

    List<String> pollIds() {
        List<String> ids = new ArrayList<>();
        for (Sample sample : byId.values()) {
            if (!sample.probe && !sample.ackDone) {
                ids.add(sample.id);
            }
        }
        return ids;
    }

    int pendingReceipts() {
        int n = 0;
        for (Sample sample : byId.values()) {
            if (!sample.probe && !sample.timedOut && sample.received == null) {
                n++;
            }
        }
        return n;
    }

    int pendingAcks() {
        int n = 0;
        for (Sample sample : byId.values()) {
            if (!sample.probe && sample.received != null && !sample.ackDone && !sample.timedOut) {
                n++;
            }
        }
        return n;
    }

    List<String> receiptIds() {
        synchronized (receiptIds) {
            return List.copyOf(receiptIds);
        }
    }

    List<String> ackIds() {
        synchronized (ackIds) {
            return List.copyOf(ackIds);
        }
    }

    private void markReceived(Sample sample, Instant received) {
        if (sample.received != null || sample.timedOut) {
            return;
        }
        if (sample.probe) {
            sample.received = received;
            return;
        }
        // At the deadline as well as after it: sweep uses the same bound, so the two paths cannot disagree.
        if (!acceptLateReceipt && !received.isBefore(sample.intended.plusMillis(timeoutMs))) {
            sample.timedOut = true;
            sample.ackDone = true;
            recorder.noteTimeout(sample.intended);
            return;
        }
        sample.received = received;
        if (recorder.recordReceipt(sample.id, sample.intended, sample.actualSend, received)) {
            sample.receiptRecorded = true;
            synchronized (receiptIds) {
                receiptIds.add(sample.id);
            }
        }
    }

    /** Called after freeze. "unresolved" is left only by a run that stopped early; it breaks the count identity. */
    String outcome(String id) {
        Sample s = byId.get(id);
        if (s.timedOut) {
            return "timeout";
        }
        if (s.received == null) {
            return "unresolved";
        }
        return s.receiptRecorded ? "received" : "receipt_less_failure";
    }

    private Object stripe(String id) {
        return stripes[(id.hashCode() & Integer.MAX_VALUE) % stripes.length];
    }

    static boolean terminalStatus(String status) {
        return switch (status) {
            case "SUCCEEDED", "FAILED", "EXPIRED", "CANCELLED", "ACK_TIMEOUT", "REJECTED" -> true;
            default -> false;
        };
    }

    static Duration grace(long timeoutMs) {
        return Duration.ofMillis(timeoutMs).plusSeconds(2);
    }
}
