package dev.fleetrelay.loadgen;

import io.grpc.Status;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.ThreadPoolExecutor;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicLong;
import org.HdrHistogram.Histogram;

/**
 * Open-loop load generator. Addresses, the output directory and the GC log path are parameters. This process does
 * not listen.
 *
 * <p>Device sessions follow {@code cmd/device-sim/main.go}. Command {@code i} is due at {@code t0 + i/rate}
 * ({@link OpenLoopSchedule}). Both latencies are recorded from that intended time. The acknowledgement timestamp
 * is {@code commands.updated_at} of the SUCCEEDED row ({@code ControlService.java:143}).
 */
public final class Loadgen {

    static final String HELP = """
            dev.fleetrelay.loadgen.Loadgen

            Open-loop load generator. This process does not listen. Every address is a parameter.

            java --enable-native-access=ALL-UNNAMED -jar loadgen.jar [flags]
            java --enable-native-access=ALL-UNNAMED -cp "loadgen.jar:dependency/*" dev.fleetrelay.loadgen.Loadgen [flags]

            With a GC log (the JVM option and --gc-log name the same file):

            java --enable-native-access=ALL-UNNAMED -Xlog:gc*:file=gc.log -jar loadgen.jar --gc-log gc.log [flags]
            java --enable-native-access=ALL-UNNAMED -Xlog:gc:file=gc.log -cp "loadgen.jar:dependency/*" dev.fleetrelay.loadgen.Loadgen --gc-log gc.log [flags]

            The jar manifest lists dependency/ on the classpath. Build it with the module package, which copies
            runtime jars into dependency/ next to the jar.

            Flags
              --gateways host:port[,host:port...]   gateway gRPC addresses (required)
              --control-api URL                     control-api base URL (required except --idle)
              --database-url URL                    PostgreSQL URL (required except --idle)
              --operator-token TOKEN                bearer token (default dev-operator-token)
              --devices N                           device sessions (required)
              --rate R                              commands per second (open-loop)
              --duration SECONDS                    idle, rest, or open-loop length
              --count N                             open-loop commands (wins over rate*duration)
              --warmup SECONDS                      warm-up window, a whole number of seconds (default 60)
              --timeout-ms MS                       receipt timeout (default 10000)
              --adapter-delay-ms MS                 simulator delay (default 25)
              --run ID                              run id, [A-Za-z0-9_-]+ (default random)
              --output DIR                          summary and histogram logs (required)
              --per-command-out FILE                write accepted open-loop submissions as gzip CSV
              --gc-log PATH                         requires -Xlog:gc*:file=PATH or -Xlog:gc:file=PATH
              --submit-threads N                    fixed HTTP pool size (default 0: one virtual thread per command)
              --connect-rate N                      sessions dialled per second at start (default 250, 0 = all at once)
              --idle                                heartbeats only, for --duration
              --rest-throughput                     closed-loop submit rate, for --duration
              --clients K                           rest clients (default 1)
              --rest-read                           GET each command after submit
              --conn-csv-required                   summary flag: a missing conn.csv fails the check
              --help

            Exit 0 when the run finishes (timeouts stay in the summary). Exit 1 on usage, a refused start
            check, or a fatal error. Exit 2 when a clock check voids the run.
            """;

    private Loadgen() {}

    public static void main(String[] args) {
        int code = 1;
        try {
            code = execute(Config.parse(args), StartChecks.readOperatingSystem());
        } catch (Config.HelpRequested e) {
            System.out.print(HELP);
            code = 0;
        } catch (IllegalArgumentException e) {
            System.err.println(e.getMessage());
            System.out.print(HELP);
            code = 1;
        } catch (RuntimeException e) {
            System.err.println(e.getClass().getSimpleName() + ": " + e.getMessage());
            code = 1;
        }
        System.exit(code);
    }

    static String help() {
        return HELP;
    }

    /**
     * Runs one invocation and writes {@code summary.json} under the output directory. A refused start check returns
     * before any gateway is dialed.
     */
    static int execute(Config config, StartChecks.Limits limits) {
        return execute(config, limits, ManagementFactory.getRuntimeMXBean().getInputArguments());
    }

    /** {@code jvmArguments} is the list {@code -Xlog} is read from. Tests inject it. */
    static int execute(Config config, StartChecks.Limits limits, List<String> jvmArguments) {
        try {
            java.nio.file.Files.createDirectories(config.output);
        } catch (IOException e) {
            throw new IllegalStateException("cannot create output directory", e);
        }
        StartChecks.Decision decision = StartChecks.evaluate(config.devices, limits);
        String gcRefusal = GcLogCheck.refusal(config.gcLog, jvmArguments);
        Attempt attempt = new Attempt(config, decision);
        int code = 1;
        try {
            if (!decision.ok()) {
                attempt.summary.failure(decision.reason());
            }
            if (gcRefusal != null) {
                attempt.summary.failure(gcRefusal);
            }
            if (!decision.ok() || gcRefusal != null) {
                code = 1;
            } else if (config.idle) {
                code = attempt.runIdle();
            } else if (config.restThroughput) {
                code = attempt.runRest();
            } else {
                code = attempt.runOpenLoop();
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            attempt.summary.failure("interrupted");
            code = 1;
        } catch (RuntimeException | IOException e) {
            attempt.summary.failure(safe(config, e.getMessage()));
            code = 1;
        } finally {
            try {
                attempt.seal();
            } catch (RuntimeException | IOException e) {
                // Kept apart from an earlier failure, which failure() would otherwise keep in its place.
                String message = safe(config, e.getClass().getSimpleName() + ": " + e.getMessage());
                attempt.summary.sealFailure(message);
                attempt.summary.failure(message);
                System.err.println("seal failed: " + message);
                if (code == 0 || code == 2) {
                    code = 1;
                }
            }
            attempt.summary.exitCode(code);
            try {
                attempt.summary.write(config.output.resolve("summary.json"));
            } catch (IOException e) {
                System.err.println("cannot write summary");
            }
            if (attempt.store != null) {
                try {
                    attempt.store.close();
                } catch (RuntimeException e) {
                    System.err.println("cannot close database");
                }
                attempt.store = null;
            }
        }
        System.out.println("summary " + config.output.resolve("summary.json") + " exit " + code);
        return code;
    }

    private static String safe(Config config, String message) {
        if (message == null) {
            return null;
        }
        String out = message;
        if (config.databaseUrl != null && !config.databaseUrl.isBlank()) {
            out = out.replace(config.databaseUrl, "[database]");
        }
        if (config.operatorToken != null && !config.operatorToken.isBlank()) {
            out = out.replace(config.operatorToken, "[token]");
        }
        return out;
    }

    /**
     * How long the run waits for every session to be ONLINE in {@code GET /v1/devices}: 30 s plus 20 ms per session
     * (130 s at 5 000). Each poll lists every device with one presence read per device, so above 100 sessions a poll
     * is sent every 2 s with a 60 s request limit instead of every 50 ms.
     */
    static Duration onlineWait(int devices) {
        return Duration.ofSeconds(30).plusMillis(20L * Math.max(0, devices));
    }

    /**
     * How long the run waits for the outbox to drain after the leases are taken: 30 s plus 25 ms per session (155 s
     * at 5 000). Session registration and lease acquisition write outbox rows, and the dispatcher publishes them in
     * order at a fixed rate (inventory §7), so a command submitted before they are published waits behind them.
     */
    static Duration outboxWait(int devices) {
        return Duration.ofSeconds(30).plusMillis(25L * Math.max(0, devices));
    }

    /** Tries per lease request in the setup. */
    static final int LEASE_ATTEMPTS = 3;

    interface SetupCall<T> {
        T call();
    }

    interface Pause {
        void pause() throws InterruptedException;
    }

    /**
     * Runs a setup request up to {@code attempts} times while it fails transiently (I/O or 5xx), pausing between
     * tries and counting each retry. A 4xx, or the last transient failure, is thrown. Setup only: nothing measured
     * goes through this.
     */
    static <T> T retrySetup(SetupCall<T> call, int attempts, Pause pause, AtomicInteger retries)
            throws InterruptedException {
        for (int attempt = 1; ; attempt++) {
            try {
                return call.call();
            } catch (ControlClient.RequestFailed e) {
                if (attempt >= attempts || !e.transientFailure()) {
                    throw e;
                }
                retries.incrementAndGet();
                pause.pause();
            }
        }
    }

    /**
     * How far ahead of the moment it is chosen t0 lies. The interval logs, the recorder and the interval pump are set
     * up in this lead, so command 0 (due at t0) is not late by their set-up time.
     */
    static final long T0_LEAD_NANOS = 200_000_000L;

    /** Start offset of session {@code index} at {@code rate} sessions per second. */
    static long connectOffsetNanos(int index, int rate) {
        return rate <= 0 ? 0 : Math.round(index * 1_000_000_000.0 / rate);
    }

    private static final class Attempt {
        final Config config;
        final SummaryJson summary;
        final CpuSampler cpu = new CpuSampler();
        final List<DeviceSession> sessions = new ArrayList<>();
        final AtomicInteger reconnects = new AtomicInteger();
        volatile OpenLoopDriver driver;
        volatile LatencyRecorder recorder;
        volatile CommandTracker tracker;
        CommandStore store;
        ControlClient control;
        ExecutorService pool;
        IntervalPump pump;
        HistogramLogs.Log receiptLog;
        HistogramLogs.Log lagLog;
        Instant openLoopT0;
        long openLoopMono;
        String[] leases = new String[0];
        final List<ClockChecks.Check> clocks = new ArrayList<>();
        /** Setup (open loop: before t0; REST: before the clients start) and measured gRPC statuses. */
        final GrpcStatusCounts grpc = new GrpcStatusCounts();
        /** Idle only: the measured window opens when every session has had its first server hello. */
        volatile boolean openOnConnected;
        Histogram restLatency;
        String lastProbeId;
        long restSuccesses;
        double restElapsedSeconds;
        Instant restOrigin;
        final ConcurrentMap<Long, Histogram> restBySecond = new ConcurrentHashMap<>();
        final ConcurrentMap<String, Long> hellos = new ConcurrentHashMap<>();
        boolean intervalLogs;
        boolean sealed;

        Attempt(Config config, StartChecks.Decision decision) {
            this.config = config;
            this.summary = new SummaryJson(config, decision);
            cpu.start();
        }

        int runIdle() throws InterruptedException {
            recorder = new LatencyRecorder(Instant.now(), Duration.ofMillis(Math.round(config.durationSeconds * 1_000.0)));
            // The dial ramp is setup: a status before every session is connected is not a measured error.
            openOnConnected = true;
            startSessions(false);
            Thread.sleep(Math.round(config.durationSeconds * 1_000.0));
            return 0;
        }

        int runRest() throws InterruptedException {
            control = new ControlClient(config.controlApi, config.operatorToken, Duration.ofMillis(config.timeoutMs));
            startSessions(false);
            if (!awaitOnline()) {
                summary.failure("devices did not become ONLINE");
                return 1;
            }
            store = CommandStore.open(config.databaseUrl);
            takeLeases();
            if (!awaitOutboxDrained()) {
                summary.failure("outbox did not drain");
                return 1;
            }
            Instant start = Instant.now();
            // Created here so a gRPC status while sessions connect is a setup figure, not a measured error.
            recorder = new LatencyRecorder(start, Duration.ofSeconds(Math.round(config.warmupSeconds)));
            grpc.openMeasured(null, recorder);
            restOrigin = start;
            Instant deadline = start.plusNanos(Math.round(config.durationSeconds * 1_000_000_000d));
            List<Thread> threads = new ArrayList<>();
            AtomicLong successes = new AtomicLong();
            for (int client = 0; client < config.clients; client++) {
                int index = client;
                threads.add(Thread.ofVirtual().name("loadgen-rest-" + client).start(() ->
                        restClient(index, start, deadline, successes)));
            }
            for (Thread thread : threads) {
                thread.join();
            }
            restSuccesses = successes.get();
            restElapsedSeconds = Duration.between(start, Instant.now()).toNanos() / 1_000_000_000d;
            return 0;
        }

        int runOpenLoop() throws InterruptedException, IOException {
            control = new ControlClient(config.controlApi, config.operatorToken, Duration.ofMillis(config.timeoutMs));
            startSessions(true);
            if (!awaitOnline()) {
                summary.failure("devices did not become ONLINE");
                return 1;
            }
            store = CommandStore.open(config.databaseUrl);
            takeLeases();
            if (!awaitOutboxDrained()) {
                summary.failure("outbox did not drain");
                return 1;
            }
            clocks.add(probe("start"));
            String startProbe = lastProbeId;
            Instant startProbeAt = clocks.get(0).submitStart();
            int threads = config.submitThreads();
            pool = threads > 0
                    ? new ThreadPoolExecutor(threads, threads, 0, TimeUnit.MILLISECONDS, new LinkedBlockingQueue<>())
                    : Executors.newThreadPerTaskExecutor(Thread.ofVirtual().name("loadgen-submit-", 0).factory());
            warm(pool);
            // t0 lies T0_LEAD_NANOS ahead: what is set up below is done before command 0 is due. gRPC statuses
            // before t0 stay setup figures (setup.grpc_errors) and are not measured errors.
            openLoopMono = System.nanoTime() + T0_LEAD_NANOS;
            Instant t0 = Instant.now().plusNanos(T0_LEAD_NANOS);
            openLoopT0 = t0;
            LatencyRecorder runRecorder = new LatencyRecorder(t0, Duration.ofSeconds((long) config.warmupSeconds));
            CommandTracker runTracker = new CommandTracker(runRecorder, config.timeoutMs,
                    config.perCommandOut == null ? null : new PerCommandRecords());
            recorder = runRecorder;
            tracker = runTracker;
            grpc.openMeasured(runTracker, runRecorder);
            if (startProbe != null) {
                tracker.track(startProbe, startProbeAt, startProbeAt, true);
            }
            receiptLog = new HistogramLogs.Log(config.output.resolve("receipt.obs.hlog"), t0.toEpochMilli());
            lagLog = new HistogramLogs.Log(config.output.resolve("lag.obs.hlog"), t0.toEpochMilli());
            intervalLogs = true;
            pump = new IntervalPump(t0, recorder, tracker, receiptLog, lagLog);
            driver = new OpenLoopDriver(new OpenLoopSchedule(t0, config.rate), Clock.systemUTC(), Thread::sleep,
                    config.devices, device -> control.submit(config.deviceId(device), leases[device]),
                    runRecorder, runTracker);
            driver.run(config.count, pool);
            awaitOutstanding();
            awaitTerminals();
            clocks.add(probe("end"));
            summary.clocks(clocks);
            if (ClockChecks.failed(clocks)) {
                summary.voided("clock check");
                return 2;
            }
            return 0;
        }

        private void restClient(int index, Instant origin, Instant deadline, AtomicLong successes) {
            int device = Math.floorMod(index, config.devices);
            while (Instant.now().isBefore(deadline)) {
                restCycle(control, config.restRead, config.deviceId(device), leases[device], origin, recorder,
                        successes, restBySecond);
            }
        }

        /** Starts and joins a few tasks so the executor's first thread start is not in command 0's lag. */
        private static void warm(ExecutorService executor) throws InterruptedException {
            java.util.concurrent.CountDownLatch done = new java.util.concurrent.CountDownLatch(64);
            for (int i = 0; i < 64; i++) {
                executor.execute(() -> {
                    Instant.now();
                    done.countDown();
                });
            }
            if (!done.await(10, TimeUnit.SECONDS)) {
                throw new IllegalStateException("submit executor did not start");
            }
        }

        private ClockChecks.Check probe(String phase) {
            Instant start = Instant.now();
            ControlClient.Submitted result = control.submit(config.deviceId(0), leases[0]);
            Instant end = Instant.now();
            if (!result.ok() || result.commandId() == null) {
                lastProbeId = null;
                String detail = result.status() < 0 ? "submit failed" : "submit HTTP " + result.status();
                return ClockChecks.of(phase, start, end, null, detail);
            }
            lastProbeId = result.commandId();
            if (tracker != null) {
                tracker.track(result.commandId(), start, start, true);
            }
            CommandStore.Row row = store.readOne(result.commandId());
            if (row == null || row.createdAt() == null) {
                return ClockChecks.of(phase, start, end, null, "created_at missing");
            }
            return ClockChecks.of(phase, start, end, row.createdAt(), "created_at outside the 1 ms bracket");
        }

        private void awaitOutstanding() throws InterruptedException {
            Instant deadline = Instant.now().plusMillis(config.timeoutMs + 2_000);
            while (driver.outstanding() > 0 && Instant.now().isBefore(deadline)) {
                Thread.sleep(20);
            }
        }

        private void awaitTerminals() throws InterruptedException {
            Instant deadline = Instant.now().plus(CommandTracker.grace(config.timeoutMs));
            while (Instant.now().isBefore(deadline)) {
                tracker.sweep(Instant.now());
                applyRows();
                if (tracker.pendingReceipts() == 0 && tracker.pendingAcks() == 0) {
                    return;
                }
                Thread.sleep(50);
            }
        }

        private void applyRows() {
            if (store == null || tracker == null) {
                return;
            }
            for (CommandStore.Row row : store.read(tracker.pollIds())) {
                if (row.status() != null && CommandTracker.terminalStatus(row.status())) {
                    tracker.terminal(row.id(), row.status(), row.updatedAt());
                }
            }
        }

        private boolean awaitOnline() throws InterruptedException {
            Set<String> ids = new LinkedHashSet<>();
            for (int i = 0; i < config.devices; i++) {
                ids.add(config.deviceId(i));
            }
            Instant started = Instant.now();
            Instant deadline = started.plus(onlineWait(config.devices));
            boolean large = config.devices > 100;
            long pollMs = large ? 2_000 : 50;
            Duration listTimeout = large ? Duration.ofSeconds(60) : Duration.ofMillis(config.timeoutMs);
            boolean online = false;
            while (Instant.now().isBefore(deadline)) {
                if (control.allOnline(ids, listTimeout)) {
                    online = true;
                    break;
                }
                Thread.sleep(pollMs);
            }
            online = online || control.allOnline(ids, listTimeout);
            summary.setup("online_wait_ms", Duration.between(started, Instant.now()).toMillis());
            return online;
        }

        /** True when no outbox row is pending. Records the backlog found and the time taken in the summary. */
        private boolean awaitOutboxDrained() throws InterruptedException {
            Instant started = Instant.now();
            Instant deadline = started.plus(outboxWait(config.devices));
            long pending = store.outboxPending();
            summary.setup("outbox_pending_after_leases", pending);
            while (pending > 0 && Instant.now().isBefore(deadline)) {
                Thread.sleep(200);
                pending = store.outboxPending();
            }
            summary.setup("outbox_drain_ms", Duration.between(started, Instant.now()).toMillis());
            summary.setup("outbox_pending_at_start", pending);
            return pending == 0;
        }

        private void takeLeases() throws InterruptedException {
            leases = new String[config.devices];
            AtomicInteger retries = new AtomicInteger();
            for (int i = 0; i < config.devices; i++) {
                String deviceId = config.deviceId(i);
                String leaseId = retrySetup(() -> control.acquireLease(deviceId), LEASE_ATTEMPTS,
                        () -> Thread.sleep(500), retries);
                store.extendLease(leaseId);
                leases[i] = leaseId;
            }
            summary.setup("lease_retries", retries.get());
        }

        private void startSessions(boolean trackCommands) {
            DeviceSession.Events events = new DeviceSession.Events() {
                @Override
                public PerCommandRecords perCommandRecords() {
                    return trackCommands && tracker != null ? tracker.records : null;
                }

                @Override
                public void commandReceived(String commandId, Instant received) {
                    if (trackCommands && tracker != null) {
                        tracker.onDeviceCommand(commandId, received);
                    }
                }

                @Override
                public void grpcStatus(Status status) {
                    // Before the measured window opens the status is a setup figure, which seal() writes on every
                    // exit path.
                    grpc.status(status, Instant.now());
                }

                @Override
                public void serverHello(String deviceId, long monotonicNs) {
                    if (hellos.putIfAbsent(deviceId, monotonicNs) == null && openOnConnected
                            && hellos.size() >= config.devices) {
                        grpc.openMeasured(null, recorder);
                    }
                }
            };
            // Dial at --connect-rate: session i starts at i / rate seconds, so a gateway is not handed every new
            // HTTP/2 connection in the same instant (outside the measured window).
            long origin = System.nanoTime();
            for (int i = 0; i < config.devices; i++) {
                if (config.connectRate > 0) {
                    long due = origin + connectOffsetNanos(i, config.connectRate);
                    long wait = due - System.nanoTime();
                    if (wait > 0) {
                        java.util.concurrent.locks.LockSupport.parkNanos(wait);
                    }
                }
                DeviceSession session = new DeviceSession(config.deviceId(i), config.gateways, i,
                        config.adapterDelayMs, events, reconnects);
                sessions.add(session);
                session.start();
            }
        }

        void seal() throws IOException {
            if (sealed) {
                return;
            }
            sealed = true;
            // conn.csv rows from here on see sessions closing; the checker's window ends at this mark.
            Long closing = sessions.isEmpty() ? null : System.nanoTime();
            for (DeviceSession session : sessions) {
                session.close();
            }
            sessions.clear();
            if (pool != null) {
                pool.shutdown();
                try {
                    if (!pool.awaitTermination(2, TimeUnit.SECONDS)) {
                        pool.shutdownNow();
                    }
                } catch (InterruptedException e) {
                    pool.shutdownNow();
                    Thread.currentThread().interrupt();
                }
                pool = null;
                if (driver != null) {
                    driver.noteUnfinished();
                }
            }
            if (tracker != null && store != null) {
                tracker.sweep(Instant.now());
                applyRows();
                tracker.noteUnresolved();
                tracker.freeze();
            }
            if (pump != null) {
                pump.close();
                pump = null;
            }
            quiet(receiptLog);
            quiet(lagLog);
            receiptLog = null;
            lagLog = null;
            if (recorder != null && intervalLogs && openLoopT0 != null) {
                HistogramLogs.writeIntended(config.output, openLoopT0.toEpochMilli(), recorder);
            }
            cpu.close();
            // Open-loop: steady from t0 + warm-up. Idle and REST: from the last session's first server hello, so
            // the burst of dialling every session is not a load level. Both end when the sessions start closing.
            Long steadyFrom = openLoopT0 == null ? connectedNanos()
                    : Long.valueOf(openLoopMono + (long) config.warmupSeconds * 1_000_000_000L);
            CpuSampler.Report cpuReport = cpu.report(steadyFrom, closing);
            cpu.writeCsv(config.output.resolve("cpu.csv"));
            if (config.restThroughput && restOrigin != null) {
                finishRestLog();
            }
            summary.sessionsConnected(connectedNanos());
            summary.sessionsClosing(closing);
            summary.clocks(clocks);
            summary.grpc(grpc.setupErrors(), grpc.setupDetails(), grpc.measuredDetails());
            summary.measuredWindow(grpc.measuredOpen());
            summary.capture(recorder, tracker, driver == null ? 0 : driver.submitted(), reconnects.get(), cpuReport,
                    restLatency, restSuccesses, restElapsedSeconds, intervalLogs);
            if (tracker != null && tracker.records != null) {
                tracker.records.write(config.perCommandOut, tracker);
            }
        }

        private Long connectedNanos() {
            if (hellos.size() < config.devices) {
                return null;
            }
            long max = Long.MIN_VALUE;
            for (long seen : hellos.values()) {
                if (seen > max) {
                    max = seen;
                }
            }
            return max;
        }

        private void finishRestLog() throws IOException {
            List<HistogramLogs.Interval> intervals = restIntervals(restBySecond, restElapsedSeconds);
            HistogramLogs.write(config.output.resolve("rest.hlog"), restOrigin.toEpochMilli(), intervals);
            Histogram merged = new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS);
            double end = 0;
            for (HistogramLogs.Interval interval : intervals) {
                merged.add(interval.histogram());
                if (interval.endSec() > end) {
                    end = interval.endSec();
                }
            }
            restLatency = merged;
            restSuccesses = merged.getTotalCount();
            restElapsedSeconds = end;
        }
    }

    /** Seconds quantized the way the histogram log prints them ({@code %.3f}). */
    static double quantizeSeconds(double seconds) {
        return Double.parseDouble(String.format(Locale.US, "%.3f", seconds));
    }

    /**
     * One REST throughput cycle: submit a command and, with {@code --rest-read}, read it back. The cycle is a success
     * only when the submit and the read both succeed; then its latency (submit start to the end of the read) goes into
     * the 1 s bucket of its start. A failed submit or read is an error by kind ({@link #restErrorKind}) in the window
     * of the cycle's start, is not a success and has no latency sample.
     */
    static void restCycle(ControlClient control, boolean read, String deviceId, String leaseId, Instant origin,
            LatencyRecorder recorder, AtomicLong successes, ConcurrentMap<Long, Histogram> bySecond) {
        Instant started = Instant.now();
        ControlClient.Submitted result = control.submit(deviceId, leaseId);
        if (!result.ok()) {
            noteRestError(recorder, restErrorKind(false, result.status()), started);
            return;
        }
        if (read) {
            ControlClient.Read back = control.readCommand(result.commandId());
            if (!back.ok()) {
                noteRestError(recorder, restErrorKind(true, back.status()), started);
                return;
            }
        }
        long micros = Duration.between(started, Instant.now()).toNanos() / 1_000L;
        if (micros > LatencyRecorder.MAX_MICROS) {
            noteRestError(recorder, "above_histogram_max", started);
            return;
        }
        successes.incrementAndGet();
        long second = Math.max(0, Duration.between(origin, started).getSeconds());
        long sample = Math.max(1L, micros);
        bySecond.compute(second, (key, existing) -> {
            Histogram histogram = existing;
            if (histogram == null) {
                histogram = new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS);
            }
            histogram.recordValue(sample);
            return histogram;
        });
    }

    /**
     * Error kind of a failed REST throughput request. Submit ({@code POST /v1/commands}): {@code http_io} (I/O
     * failure), {@code http_bad_body} (2xx without a command id), {@code http_<status>}. Read-back ({@code GET
     * /v1/commands/{id}}): {@code read_http_io}, {@code read_bad_body} (2xx without a status), {@code
     * read_http_<status>}.
     */
    static String restErrorKind(boolean read, int status) {
        String prefix = read ? "read_" : "";
        if (status < 0) {
            return prefix + "http_io";
        }
        if (status >= 200 && status < 300) {
            return read ? "read_bad_body" : "http_bad_body";
        }
        return prefix + "http_" + status;
    }

    private static void noteRestError(LatencyRecorder recorder, String kind, Instant started) {
        if (recorder != null) {
            recorder.noteError(kind, started);
        }
    }

    /**
     * One interval per second of a REST run, from 0 through the last second that overlaps the elapsed time.
     * The last interval ends at the quantized elapsed time so a reader can recompute requests per second.
     */
    static List<HistogramLogs.Interval> restIntervals(Map<Long, Histogram> buckets, double elapsedSeconds) {
        double elapsed = quantizeSeconds(elapsedSeconds);
        if (!(elapsed > 0)) {
            elapsed = 0.001;
        }
        long last = (long) Math.floor(elapsed - 1e-9);
        if (last < 0) {
            last = 0;
        }
        List<HistogramLogs.Interval> out = new ArrayList<>();
        for (long k = 0; k <= last; k++) {
            Histogram histogram = buckets.get(k);
            if (histogram == null) {
                histogram = new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS);
            }
            double end = k == last ? elapsed : k + 1.0;
            if (end <= k) {
                end = k + 1.0;
            }
            out.add(new HistogramLogs.Interval(k, end, histogram));
        }
        return out;
    }

    /** One-second observation-time logs, and a timeout sweep on the same cadence while the sender is running. */
    private static final class IntervalPump implements AutoCloseable {
        private final Instant origin;
        private final LatencyRecorder recorder;
        private final RunSweep sweep;
        private final HistogramLogs.Log receiptLog;
        private final HistogramLogs.Log lagLog;
        private final java.util.concurrent.atomic.AtomicBoolean stop = new java.util.concurrent.atomic.AtomicBoolean();
        private final Thread thread;
        private double cursor;

        IntervalPump(Instant origin, LatencyRecorder recorder, CommandTracker tracker,
                     HistogramLogs.Log receiptLog, HistogramLogs.Log lagLog) {
            this.origin = origin;
            this.recorder = recorder;
            this.sweep = new RunSweep(tracker);
            this.receiptLog = receiptLog;
            this.lagLog = lagLog;
            this.thread = Thread.ofVirtual().name("loadgen-intervals").start(this::loop);
        }

        private void loop() {
            try {
                while (!stop.get()) {
                    double next = cursor + 1.0;
                    if (!sleepUntil(origin.plusNanos(Math.round(next * 1_000_000_000d)))) {
                        break;
                    }
                    if (stop.get()) {
                        break;
                    }
                    sweep.tick(Instant.now());
                    write(cursor, next);
                    cursor = next;
                }
            } catch (IOException e) {
                throw new IllegalStateException("interval log failed", e);
            } finally {
                sweep.tick(Instant.now());
                double end = Duration.between(origin, Instant.now()).toNanos() / 1_000_000_000d;
                if (end > cursor) {
                    try {
                        write(cursor, end);
                    } catch (IOException ignored) {
                        // The summary still carries the window histograms.
                    }
                }
            }
        }

        private void write(double startSec, double endSec) throws IOException {
            if (!(endSec > startSec)) {
                return;
            }
            receiptLog.interval(startSec, endSec, recorder.snapshotReceiptInterval());
            lagLog.interval(startSec, endSec, recorder.snapshotLagInterval());
        }

        private boolean sleepUntil(Instant until) {
            while (Instant.now().isBefore(until)) {
                long wait = Duration.between(Instant.now(), until).toMillis();
                if (wait <= 0) {
                    return true;
                }
                try {
                    Thread.sleep(Math.min(wait, 200));
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return false;
                }
                if (stop.get()) {
                    return false;
                }
            }
            return true;
        }

        @Override
        public void close() {
            stop.set(true);
            thread.interrupt();
            try {
                thread.join(5_000);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private static void quiet(AutoCloseable closeable) {
        if (closeable == null) {
            return;
        }
        try {
            closeable.close();
        } catch (Exception ignored) {
            // A log close failure does not hide the run result.
        }
    }
}
