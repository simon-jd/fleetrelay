package dev.fleetrelay.loadgen;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Map;
import org.HdrHistogram.Histogram;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ArrayNode;
import tools.jackson.databind.node.ObjectNode;

/** {@code summary.json}. The operator token and the database URL are never written. */
final class SummaryJson {

    private static final JsonMapper MAPPER = JsonMapper.builder().build();

    private final ObjectNode root = MAPPER.createObjectNode();
    private final ObjectNode counts = MAPPER.createObjectNode();
    private final ObjectNode windows = MAPPER.createObjectNode();
    private final long warmupSeconds;

    SummaryJson(Config config, StartChecks.Decision decision) {
        this.warmupSeconds = (long) config.warmupSeconds;
        root.put("mode", config.idle ? "idle" : config.restThroughput ? "rest-throughput" : "open-loop");
        root.put("run_id", config.runId);
        root.put("void", false);
        root.putNull("void_reason");
        root.putNull("failure");

        ObjectNode parameters = root.putObject("parameters");
        parameters.put("devices", config.devices);
        parameters.put("rate", config.rate);
        parameters.put("count", config.count);
        parameters.put("duration_seconds", config.durationSeconds);
        parameters.put("warmup_seconds", warmupSeconds);
        parameters.put("timeout_ms", config.timeoutMs);
        parameters.put("adapter_delay_ms", config.adapterDelayMs);
        ArrayNode gateways = parameters.putArray("gateways");
        config.gateways.forEach(gateways::add);
        parameters.put("control_api", config.controlApi);
        if (config.gcLog == null) {
            parameters.putNull("gc_log");
        } else {
            parameters.put("gc_log", config.gcLog.toString());
        }
        parameters.put("clients", config.clients);
        parameters.put("submit_threads", config.submitThreads());
        parameters.put("connect_rate", config.connectRate);
        if (config.connCsvRequired) {
            parameters.put("conn_csv_required", true);
        }

        ObjectNode checks = root.putObject("start_checks");
        checks.put("ok", decision.ok());
        if (decision.reason() == null) {
            checks.putNull("reason");
        } else {
            checks.put("reason", decision.reason());
        }
        checks.put("open_file_limit", decision.openFileSoft());
        checks.put("required_open_files", decision.requiredFiles());
        checks.put("ephemeral_low", decision.ephemeralLow());
        checks.put("ephemeral_high", decision.ephemeralHigh());
        checks.put("ephemeral_width", decision.ephemeralWidth());
        checks.put("sessions", decision.sessions());

        root.putArray("clock_checks");
        counts.put("submitted", 0);
        counts.put("received", 0);
        counts.put("acknowledgements", 0);
        counts.put("timeouts", 0);
        counts.put("receipt_less_failures", 0);
        counts.put("reconnects", 0);
        counts.putObject("errors");
        root.set("counts", counts);
        root.putArray("receipt_ids");
        root.putArray("ack_ids");
        ObjectNode warmup = windows.putObject("warmup");
        warmup.set("receipt", percentiles(null));
        warmup.set("ack", percentiles(null));
        warmup.set("counts", windowCounts(null));
        ObjectNode steady = windows.putObject("steady");
        steady.set("receipt", percentiles(null));
        steady.set("ack", percentiles(null));
        steady.set("counts", windowCounts(null));
        root.set("windows", windows);
        ObjectNode lag = root.putObject("sender_lag");
        lag.set("warmup", percentiles(null));
        lag.set("steady", percentiles(null));
        root.set("process_cpu", cpuNode(null));
        root.putNull("interval_logs");
        root.putNull("rest");
    }

    /** A failure while sealing the run (closing sessions, writing logs), recorded even after an earlier failure. */
    void sealFailure(String message) {
        root.put("seal_failure", message);
    }

    void failure(String message) {
        if (message == null || message.isBlank()) {
            return;
        }
        JsonNode existing = root.get("failure");
        if (existing == null || existing.isNull()) {
            root.put("failure", message);
        }
    }

    void clocks(List<ClockChecks.Check> checks) {
        ArrayNode array = root.putArray("clock_checks");
        for (ClockChecks.Check check : checks) {
            ObjectNode node = array.addObject();
            node.put("phase", check.phase());
            node.put("submit_start", check.submitStart().toString());
            node.put("submit_end", check.submitEnd().toString());
            if (check.createdAt() == null) {
                node.putNull("created_at");
            } else {
                node.put("created_at", check.createdAt().toString());
            }
            node.put("created_minus_start_ns", check.createdMinusStartNanos());
            node.put("end_minus_created_ns", check.endMinusCreatedNanos());
            node.put("ok", check.ok());
            if (check.detail() == null) {
                node.putNull("detail");
            } else {
                node.put("detail", check.detail());
            }
        }
    }

    void capture(LatencyRecorder recorder, CommandTracker tracker, long submitted, int reconnects,
                 CpuSampler.Report cpu, Histogram restLatency, long restSuccesses, double restElapsedSeconds,
                 boolean intervalLogs) {
        if (recorder != null) {
            counts.put("received", recorder.receiptCount());
            counts.put("acknowledgements", recorder.ackCount());
            counts.put("timeouts", recorder.timeouts());
            counts.put("receipt_less_failures", recorder.receiptLessFailures());
            ObjectNode errors = counts.putObject("errors");
            for (Map.Entry<String, Long> entry : recorder.errors().entrySet()) {
                errors.put(entry.getKey(), entry.getValue());
            }
            // Same per-intended-second histograms as the interval logs. k < W is warm-up, k >= W is steady.
            long w = warmupSeconds;
            ObjectNode warmup = windows.putObject("warmup");
            warmup.set("receipt", percentiles(recorder.mergeBuckets(recorder.receiptBuckets(), 0, w)));
            warmup.set("ack", percentiles(recorder.mergeBuckets(recorder.ackBuckets(), 0, w)));
            warmup.set("counts", windowCounts(recorder.warmupCounts()));
            ObjectNode steady = windows.putObject("steady");
            steady.set("receipt", percentiles(recorder.mergeBuckets(recorder.receiptBuckets(), w, Long.MAX_VALUE)));
            steady.set("ack", percentiles(recorder.mergeBuckets(recorder.ackBuckets(), w, Long.MAX_VALUE)));
            steady.set("counts", windowCounts(recorder.steadyCounts()));
            ObjectNode lag = root.putObject("sender_lag");
            lag.set("warmup", percentiles(recorder.mergeBuckets(recorder.lagBuckets(), 0, w)));
            lag.set("steady", percentiles(recorder.mergeBuckets(recorder.lagBuckets(), w, Long.MAX_VALUE)));
        }
        counts.put("submitted", submitted);
        counts.put("reconnects", reconnects);
        if (tracker != null) {
            ArrayNode receipts = root.putArray("receipt_ids");
            tracker.receiptIds().forEach(receipts::add);
            ArrayNode acks = root.putArray("ack_ids");
            tracker.ackIds().forEach(acks::add);
        }
        root.set("process_cpu", cpuNode(cpu));
        if (intervalLogs) {
            ObjectNode logs = root.putObject("interval_logs");
            logs.put("receipt", "receipt.hlog");
            logs.put("ack", "ack.hlog");
            logs.put("lag", "lag.hlog");
            logs.put("receipt_obs", "receipt.obs.hlog");
            logs.put("lag_obs", "lag.obs.hlog");
            logs.put("cpu", "cpu.csv");
            logs.put("note", "receipt.hlog, ack.hlog and lag.hlog are 1s intervals of intended send time "
                    + "(interval k is [t0+k s, t0+k+1 s), start timestamp t0). "
                    + "Warm-up is the merge of buckets k < warmup_seconds and steady is the merge of buckets "
                    + "k >= warmup_seconds. receipt.obs.hlog and lag.obs.hlog, when written, are observation-time "
                    + "intervals and are informational.");
        }
        if (restLatency != null) {
            ObjectNode rest = root.putObject("rest");
            rest.put("successes", restSuccesses);
            rest.put("elapsed_seconds", restElapsedSeconds);
            rest.put("requests_per_second", restElapsedSeconds > 0 ? restSuccesses / restElapsedSeconds : 0);
            rest.set("latency", percentiles(restLatency));
            rest.put("log", "rest.hlog");
        }
    }

    /**
     * gRPC statuses outside and inside the measured window. {@code setup.grpc_errors} counts by kind the statuses
     * before the measured window (they are not in {@code counts.errors}); {@code grpc_status_details} lists both
     * phases by code, description and cause as the client saw them.
     */
    void grpc(Map<String, Long> setupErrors, Map<String, Long> setupDetails, Map<String, Long> measuredDetails) {
        ObjectNode setup = root.has("setup") ? (ObjectNode) root.get("setup") : root.putObject("setup");
        ObjectNode errors = setup.putObject("grpc_errors");
        setupErrors.forEach(errors::put);
        ObjectNode details = root.putObject("grpc_status_details");
        ObjectNode before = details.putObject("setup");
        setupDetails.forEach(before::put);
        ObjectNode measured = details.putObject("measured");
        measuredDetails.forEach(measured::put);
    }

    /**
     * Whether the run reached its measured window (open loop: t0; REST: the clients started; idle: every session
     * connected). A run that ended before it has no measurement the instrument checks could apply to.
     */
    void measuredWindow(boolean reached) {
        root.put("measured_window", reached);
    }

    /** Monotonic time at which the last session first received its server hello. Omitted when unknown. */
    void sessionsConnected(Long monotonicNs) {
        if (monotonicNs != null) {
            root.put("sessions_connected_ns", monotonicNs);
        }
    }

    /** Monotonic time ({@link System#nanoTime()}) just before the sessions are closed; absent when none ran. */
    void sessionsClosing(Long monotonicNs) {
        if (monotonicNs != null) {
            root.put("sessions_closing_ns", monotonicNs);
        }
    }

    /** Setup figures outside the measured window (ONLINE wait, outbox backlog and drain). */
    void setup(String key, long value) {
        ObjectNode setup = root.has("setup") ? (ObjectNode) root.get("setup") : root.putObject("setup");
        setup.put(key, value);
    }

    void exitCode(int code) {
        root.put("exit_code", code);
    }

    void voided(String reason) {
        root.put("void", true);
        root.put("void_reason", reason);
    }

    void write(Path path) throws IOException {
        Files.writeString(path, MAPPER.writerWithDefaultPrettyPrinter().writeValueAsString(root));
    }

    /**
     * Counts of one window: accepted submissions, timeouts, receipt-less failures and errors by kind, each in the
     * window of the command's intended send time (a gRPC status: when it happened).
     */
    private static ObjectNode windowCounts(LatencyRecorder.WindowCounts counts) {
        ObjectNode node = MAPPER.createObjectNode();
        node.put("submitted", counts == null ? 0 : counts.submitted());
        node.put("timeouts", counts == null ? 0 : counts.timeouts());
        node.put("receipt_less_failures", counts == null ? 0 : counts.receiptLessFailures());
        ObjectNode errors = node.putObject("errors");
        if (counts != null) {
            counts.errors().forEach(errors::put);
        }
        return node;
    }

    private static ObjectNode cpuNode(CpuSampler.Report cpu) {
        ObjectNode node = MAPPER.createObjectNode();
        int processors = cpu == null ? Runtime.getRuntime().availableProcessors() : cpu.availableProcessors();
        node.put("available_processors", processors);
        if (cpu == null || cpu.cpusAllowedList() == null) {
            node.putNull("cpus_allowed_list");
        } else {
            node.put("cpus_allowed_list", cpu.cpusAllowedList());
        }
        if (cpu == null || cpu.steadyFromNs() == null) {
            node.putNull("steady_from_ns");
        } else {
            node.put("steady_from_ns", cpu.steadyFromNs());
        }
        if (cpu != null && cpu.steadyUntilNs() != null) {
            node.put("steady_until_ns", cpu.steadyUntilNs());
        }
        node.set("whole_run", cpuWindow(cpu == null ? null : cpu.wholeRun()));
        node.set("steady", cpuWindow(cpu == null ? null : cpu.steady()));
        return node;
    }

    private static ObjectNode cpuWindow(CpuSampler.Window window) {
        ObjectNode node = MAPPER.createObjectNode();
        int intervals = window == null ? 0 : window.intervals();
        node.put("intervals", intervals);
        if (window == null || window.mean() == null) {
            node.putNull("mean");
        } else {
            node.put("mean", window.mean());
        }
        if (window == null || window.max() == null) {
            node.putNull("max");
        } else {
            node.put("max", window.max());
        }
        return node;
    }

    private static ObjectNode percentiles(Histogram histogram) {
        ObjectNode node = MAPPER.createObjectNode();
        long count = histogram == null ? 0 : histogram.getTotalCount();
        node.put("count", count);
        node.put("unit", "us");
        if (count == 0) {
            node.putNull("p50");
            node.putNull("p90");
            node.putNull("p99");
            node.putNull("p99.9");
            node.putNull("max");
            return node;
        }
        node.put("p50", histogram.getValueAtPercentile(50));
        node.put("p90", histogram.getValueAtPercentile(90));
        node.put("p99", histogram.getValueAtPercentile(99));
        node.put("p99.9", histogram.getValueAtPercentile(99.9));
        node.put("max", histogram.getMaxValue());
        return node;
    }
}
