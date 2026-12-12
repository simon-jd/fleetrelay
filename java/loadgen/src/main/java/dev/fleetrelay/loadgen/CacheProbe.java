package dev.fleetrelay.loadgen;

import io.grpc.Status;
import java.io.IOException;
import java.lang.management.ManagementFactory;
import java.net.http.HttpClient;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.BooleanSupplier;
import org.HdrHistogram.Histogram;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ArrayNode;
import tools.jackson.databind.node.ObjectNode;

/**
 * Open-loop reads of finished commands, to compare control-api with its terminal-command cache off and on.
 *
 * <p>A run creates its own commands and waits until every one is SUCCEEDED. Then read {@code i} is due at
 * {@code t0 + i/rate} and asks {@code GET /v1/commands/{id}} for command {@code i mod ids}; its latency counts from
 * that intended time. With {@code --observers} the same windows also carry console sockets that request commands at
 * a fixed rate, so the gateways poll control-api for their status. Without them no command is created while the
 * reads run.
 *
 * <p>PostgreSQL's cumulative counters are read four times, each time {@link #SETTLE_SECONDS} after the last request:
 * the first two bracket an idle stretch (what the services do on their own), the others follow the warm-up and the
 * steady window.
 */
public final class CacheProbe {

    /** PostgreSQL 17 lets an idle connection hold its last counters back for 10 s (PGSTAT_IDLE_INTERVAL). */
    static final int SETTLE_SECONDS = 12;
    /** Commands created per second before the windows, and never more than one per device and second: a device's next
     * command waits for the one before it and for the dispatcher's scan. */
    static final double CREATE_RATE = 50;

    static final String HELP = """
            dev.fleetrelay.loadgen.CacheProbe

            Open-loop reads of finished commands. Every address is a parameter and nothing listens.

              --gateways host:port[,host:port...]   gateway gRPC addresses (required)
              --control-api URL                     control-api base URL (required)
              --database-url URL                    PostgreSQL URL (required)
              --operator-token TOKEN                bearer token (required)
              --devices N                           device sessions (required)
              --ids K                               finished commands to read (required)
              --rate R                              reads per second (required)
              --warmup SECONDS                      reads every command at least once (required)
              --steady SECONDS                      measured window (required)
              --run ID                              run id, [A-Za-z0-9_-]+ (required)
              --output DIR                          summary, counters and histogram logs (required)
              --gc-log PATH                         the file of this JVM's -Xlog:gc* option
              --timeout-ms MS                       request timeout (default 10000)
              --adapter-delay-ms MS                 device delay before its acknowledgement (default 25)
              --observers N                         console sockets, at most one per device (default 0)
              --observer-rate R                     command requests per second and socket
              --consoles host:port[,host:port...]   gateway HTTP addresses of the sockets
            """;

    private static final JsonMapper MAPPER = JsonMapper.builder().build();

    record Options(List<String> gateways, String controlApi, String databaseUrl, String token, int devices, int ids,
            double rate, int warmup, int steady, String run, Path output, Path gcLog, long timeoutMs,
            int adapterDelayMs, int observers, double observerRate, List<String> consoles) {

        private static final Set<String> FLAGS = Set.of("--gateways", "--control-api", "--database-url",
                "--operator-token", "--devices", "--ids", "--rate", "--warmup", "--steady", "--run", "--output",
                "--gc-log", "--timeout-ms", "--adapter-delay-ms", "--observers", "--observer-rate", "--consoles");

        static Options parse(String[] args) {
            Map<String, String> given = new HashMap<>();
            for (int i = 0; i < args.length; i += 2) {
                if (!FLAGS.contains(args[i]) || i + 1 == args.length || given.put(args[i], args[i + 1]) != null) {
                    throw new IllegalArgumentException("unknown, repeated or incomplete flag " + args[i]);
                }
            }
            for (String flag : List.of("--gateways", "--control-api", "--database-url", "--operator-token", "--devices",
                    "--ids", "--rate", "--warmup", "--steady", "--run", "--output")) {
                if (given.getOrDefault(flag, "").isBlank()) {
                    throw new IllegalArgumentException("missing " + flag);
                }
            }
            String gcLog = given.get("--gc-log");
            Options options = new Options(List.of(given.get("--gateways").split(",")),
                    given.get("--control-api").replaceAll("/+$", ""), given.get("--database-url"),
                    given.get("--operator-token"), positive(given, "--devices", null), positive(given, "--ids", null),
                    rate(given, "--rate"), positive(given, "--warmup", null), positive(given, "--steady", null),
                    given.get("--run"), Path.of(given.get("--output")), gcLog == null ? null : Path.of(gcLog),
                    positive(given, "--timeout-ms", "10000"), positive(given, "--adapter-delay-ms", "25"),
                    given.containsKey("--observers") ? positive(given, "--observers", null) : 0,
                    given.containsKey("--observers") ? rate(given, "--observer-rate") : 0,
                    given.containsKey("--consoles") ? List.of(given.get("--consoles").split(",")) : List.of());
            if (!options.run().matches("[A-Za-z0-9_-]+")) {
                throw new IllegalArgumentException("--run must match [A-Za-z0-9_-]+");
            }
            if (options.reads(options.warmup()) < options.ids()) {
                throw new IllegalArgumentException("the warm-up must read every command once: --rate * --warmup is below --ids");
            }
            if (options.observers() > options.devices()) {
                throw new IllegalArgumentException("--observers must not exceed --devices");
            }
            if (options.observers() > 0 && options.consoles().isEmpty()) {
                throw new IllegalArgumentException("--observers needs --consoles");
            }
            return options;
        }

        long reads(int seconds) {
            return Math.round(rate * seconds);
        }

        long requests(int seconds) {
            return Math.round(observers * observerRate * seconds);
        }

        private static int positive(Map<String, String> given, String flag, String absent) {
            int value = Integer.parseInt(given.getOrDefault(flag, absent));
            if (value < 1) {
                throw new IllegalArgumentException(flag + " must be at least 1");
            }
            return value;
        }

        private static double rate(Map<String, String> given, String flag) {
            double value = Double.parseDouble(given.getOrDefault(flag, "0"));
            if (!(value > 0) || Double.isInfinite(value)) {
                throw new IllegalArgumentException(flag + " must be above 0");
            }
            return value;
        }
    }

    /** Microseconds by second of read time: the warm-up's seconds first, the steady window's right after them. */
    static final class Series {
        private final Map<Long, Histogram> seconds = new TreeMap<>();

        /** False when the duration is negative (a clock step) or above the histogram's 60 s. */
        synchronized boolean record(long second, Instant from, Instant to) {
            long micros = Duration.between(from, to).toNanos() / 1_000;
            if (micros < 0 || micros > LatencyRecorder.MAX_MICROS) {
                return false;
            }
            seconds.computeIfAbsent(second,
                    s -> new Histogram(LatencyRecorder.MAX_MICROS, LatencyRecorder.SIGNIFICANT_DIGITS)).recordValue(micros);
            return true;
        }

        synchronized Map<Long, Histogram> seconds() {
            return new TreeMap<>(seconds);
        }
    }

    /** What happened to the requests due in one window. */
    static final class Window {
        final String name;
        final Series reads = new Series();
        final Series lag = new Series();
        final Series terminal = new Series();
        private final long offset;
        private final Map<String, Long> readErrors = new TreeMap<>();
        private final Map<String, Long> finished = new TreeMap<>();
        private final Map<String, Long> observerErrors = new TreeMap<>();
        private long attempted;
        private long succeeded;
        private long requested;
        private long accepted;
        private Instant from;
        private Instant until;

        /** {@code offset} is the window's first second in the histogram logs. */
        Window(String name, long offset) {
            this.name = name;
            this.offset = offset;
        }

        void start(Instant t0) {
            from = t0;
        }

        private long second(Instant intended) {
            return offset + Duration.between(from, intended).toSeconds();
        }

        synchronized void read(Instant intended, Instant sent, Instant answered, ControlClient.Read read) {
            attempted++;
            if (!lag.record(second(intended), intended, sent)) {
                readErrors.merge("read_clock", 1L, Long::sum);
            } else if (!read.ok()) {
                readErrors.merge(Loadgen.restErrorKind(true, read.status()), 1L, Long::sum);
            } else if (!"SUCCEEDED".equals(read.commandStatus())) {
                readErrors.merge("read_status_" + read.commandStatus(), 1L, Long::sum);
            } else if (!reads.record(second(intended), intended, answered)) {
                readErrors.merge("read_above_60s", 1L, Long::sum);
            } else {
                succeeded++;
            }
        }

        synchronized void requested(Instant intended, Instant sent) {
            requested++;
            lag.record(second(intended), intended, sent);
        }

        synchronized void accepted() {
            accepted++;
        }

        synchronized void finished(Instant intended, String status, Instant at) {
            finished.merge(status, 1L, Long::sum);
            terminal.record(second(intended), intended, at);
        }

        synchronized void observerError(String kind) {
            observerErrors.merge(kind, 1L, Long::sum);
        }

        synchronized ObjectNode json() {
            ObjectNode node = MAPPER.createObjectNode();
            node.put("from", String.valueOf(from));
            node.put("until", String.valueOf(until));
            ObjectNode read = node.putObject("reads");
            read.put("attempted", attempted);
            read.put("succeeded", succeeded);
            readErrors.forEach(read.putObject("errors")::put);
            ObjectNode observed = node.putObject("observers");
            observed.put("requested", requested);
            observed.put("accepted", accepted);
            finished.forEach(observed.putObject("finished")::put);
            observerErrors.forEach(observed.putObject("errors")::put);
            return node;
        }
    }

    /** Console requests waiting for their terminal frame, by idempotency key. */
    static final class Requests {
        private record Request(Window window, Instant intended, AtomicInteger frames) {}

        private final ConcurrentMap<String, Request> open = new ConcurrentHashMap<>();

        void due(String key, Window window, Instant intended, Instant sent) {
            open.put(key, new Request(window, intended, new AtomicInteger()));
            window.requested(intended, sent);
        }

        void status(String key, String status, Instant at) {
            Request request = open.get(key);
            if (request == null) {
                return;
            }
            if (request.frames().getAndIncrement() == 0) {
                request.window().accepted();
            }
            if (CommandTracker.terminalStatus(status) && open.remove(key) != null) {
                request.window().finished(request.intended(), status, at);
            }
        }

        int open() {
            return open.size();
        }

        /** Requests that never got a terminal frame. */
        void abandon() {
            open.values().forEach(request -> request.window().observerError("unfinished"));
            open.clear();
        }
    }

    private CacheProbe() {}

    public static void main(String[] args) {
        int code = 1;
        try {
            if (args.length == 1 && args[0].equals("--help")) {
                System.out.print(HELP);
                code = 0;
            } else {
                code = execute(Options.parse(args), StartChecks.readOperatingSystem(),
                        ManagementFactory.getRuntimeMXBean().getInputArguments());
            }
        } catch (IllegalArgumentException e) {
            System.err.println(e.getMessage());
            System.out.print(HELP);
        } catch (RuntimeException | IOException e) {
            System.err.println(e.getClass().getSimpleName() + ": " + e.getMessage());
        }
        System.exit(code);
    }

    /** Runs the probe and writes {@code summary.json} on every path. Returns the exit code. */
    static int execute(Options options, StartChecks.Limits limits, List<String> jvmArguments) throws IOException {
        Files.createDirectories(options.output());
        StartChecks.Decision decision = StartChecks.evaluate((long) options.devices() + options.observers(), limits);
        String refusal = decision.ok() ? GcLogCheck.refusal(options.gcLog(), jvmArguments) : decision.reason();
        try (Run run = new Run(options, decision)) {
            if (refusal == null) {
                try {
                    run.measure();
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    refusal = "interrupted";
                } catch (Exception e) {
                    refusal = String.valueOf(e.getMessage()).replace(options.databaseUrl(), "[database]")
                            .replace(options.token(), "[token]");
                }
            }
            run.write(refusal);
        }
        return refusal == null ? 0 : 1;
    }

    private static final class Run implements AutoCloseable {
        private final Options options;
        private final StartChecks.Decision decision;
        private final ControlClient control;
        private final CpuSampler cpu = new CpuSampler();
        private final List<DeviceSession> sessions = new ArrayList<>();
        private final List<ConsoleObserver> consoles = new ArrayList<>();
        private final AtomicInteger reconnects = new AtomicInteger();
        private final Requests requests = new Requests();
        private final Window warmup = new Window("warmup", 0);
        private final Window steady;
        private final ArrayNode counters = MAPPER.createArrayNode();
        private final List<String> leases = new ArrayList<>();
        private volatile Window current = warmup;
        private CommandStore store;
        private List<String> ids = List.of();
        private Long steadyFromNs;
        private Long steadyUntilNs;

        Run(Options options, StartChecks.Decision decision) {
            this.options = options;
            this.decision = decision;
            this.steady = new Window("steady", options.warmup());
            this.control = new ControlClient(options.controlApi(), options.token(), Duration.ofMillis(options.timeoutMs()));
            cpu.start();
        }

        void measure() throws Exception {
            connectDevices();
            store = CommandStore.open(options.databaseUrl());
            AtomicInteger retries = new AtomicInteger();
            for (int i = 0; i < options.devices(); i++) {
                String device = device(i);
                String lease = Loadgen.retrySetup(() -> control.acquireLease(device), Loadgen.LEASE_ATTEMPTS,
                        () -> Thread.sleep(500), retries);
                store.extendLease(lease);
                leases.add(lease);
            }
            createCommands();
            connectConsoles();
            counters("idle");
            counters("start");
            window(warmup, options.warmup(), 0);
            counters("warmed");
            current = steady;
            steadyFromNs = System.nanoTime();
            window(steady, options.steady(), options.reads(options.warmup()));
            steadyUntilNs = System.nanoTime();
            counters("end");
        }

        private String device(int index) {
            return "perf-" + options.run() + "-" + index;
        }

        private void connectDevices() throws InterruptedException {
            DeviceSession.Events events = new DeviceSession.Events() {
                @Override
                public void commandReceived(String commandId, Instant received) {}

                @Override
                public void grpcStatus(Status status) {}
            };
            Set<String> names = new LinkedHashSet<>();
            long origin = System.nanoTime();
            for (int i = 0; i < options.devices(); i++) {
                long wait = origin + Loadgen.connectOffsetNanos(i, 250) - System.nanoTime();
                if (wait > 0) {
                    Thread.sleep(Duration.ofNanos(wait));
                }
                DeviceSession session = new DeviceSession(device(i), options.gateways(), i, options.adapterDelayMs(),
                        events, reconnects);
                names.add(device(i));
                sessions.add(session);
                session.start();
            }
            // Listing a large fleet reads one presence key per device, so it is asked less often.
            boolean large = options.devices() > 100;
            await("devices did not become ONLINE", Loadgen.onlineWait(options.devices()), large ? 2_000 : 50,
                    () -> control.allOnline(names, Duration.ofSeconds(60)));
        }

        private void createCommands() throws InterruptedException {
            awaitOutbox();
            var created = new ConcurrentLinkedQueue<String>();
            pace(Instant.now(), Math.min(CREATE_RATE, options.devices()), options.ids(), (index, intended, sentAt) -> {
                int device = (int) (index % options.devices());
                ControlClient.Submitted submitted = control.submit(device(device), leases.get(device));
                if (submitted.ok()) {
                    created.add(submitted.commandId());
                }
            });
            ids = List.copyOf(created);
            if (ids.size() != options.ids()) {
                throw new IllegalStateException("created " + ids.size() + " of " + options.ids() + " commands");
            }
            await("the created commands did not all succeed", Duration.ofMinutes(2), 500, () -> {
                long done = store.read(ids).stream().filter(row -> "SUCCEEDED".equals(row.status())).count();
                return done == ids.size();
            });
            awaitOutbox();
        }

        private void awaitOutbox() throws InterruptedException {
            await("outbox did not drain", Loadgen.outboxWait(options.devices()), 200, () -> store.outboxPending() == 0);
        }

        private void connectConsoles() throws Exception {
            if (options.observers() == 0) {
                return;
            }
            HttpClient client = HttpClient.newHttpClient();
            ConsoleObserver.Events events = new ConsoleObserver.Events() {
                @Override
                public void status(String key, String status, Instant at) {
                    requests.status(key, status, at);
                }

                @Override
                public void error(String kind) {
                    current.observerError(kind);
                }
            };
            for (int i = 0; i < options.observers(); i++) {
                ConsoleObserver console = new ConsoleObserver(device(i), events);
                consoles.add(console);
                console.open(client, options.consoles().get(i % options.consoles().size()), options.token());
            }
        }

        /** One window: the reads and, with observers, the console requests, each on its own fixed schedule. */
        private void window(Window window, int seconds, long firstRead) throws Exception {
            Instant t0 = Instant.now().plusNanos(Loadgen.T0_LEAD_NANOS);
            window.start(t0);
            long due = options.requests(seconds);
            try (ExecutorService side = Executors.newSingleThreadExecutor()) {
                Future<?> observing = due == 0 ? null : side.submit(() -> {
                    pace(t0, options.observers() * options.observerRate(), due, (index, intended, sentAt) -> {
                        int observer = (int) (index % options.observers());
                        String key = UUID.randomUUID().toString();
                        requests.due(key, window, intended, sentAt);
                        consoles.get(observer).request(key, leases.get(observer));
                    });
                    return null;
                });
                pace(t0, options.rate(), options.reads(seconds), (index, intended, sentAt) -> {
                    ControlClient.Read read = control.readCommand(ids.get((int) ((firstRead + index) % ids.size())));
                    window.read(intended, sentAt, Instant.now(), read);
                });
                if (observing != null) {
                    observing.get();
                }
            }
            window.until = t0.plusSeconds(seconds);
            Instant limit = Instant.now().plusMillis(options.timeoutMs());
            while (requests.open() > 0 && Instant.now().isBefore(limit)) {
                Thread.sleep(50);
            }
            requests.abandon();
        }

        /** Walks the schedule and returns when every task has finished. */
        private static void pace(Instant t0, double rate, long count, PacedSender.Dispatch task)
                throws InterruptedException {
            try (ExecutorService pool = Executors.newVirtualThreadPerTaskExecutor()) {
                new PacedSender(new OpenLoopSchedule(t0, rate), Clock.systemUTC(), Thread::sleep).run(count, pool, task);
            }
        }

        private void counters(String mark) throws InterruptedException {
            Thread.sleep(Duration.ofSeconds(SETTLE_SECONDS));
            ObjectNode sample = counters.addObject();
            sample.put("mark", mark);
            sample.put("at", Instant.now().toString());
            sample.set("counters", MAPPER.readTree(store.databaseCounters()));
        }

        private static void await(String failure, Duration limit, long pollMs, BooleanSupplier done)
                throws InterruptedException {
            Instant deadline = Instant.now().plus(limit);
            while (!done.getAsBoolean()) {
                if (Instant.now().isAfter(deadline)) {
                    throw new IllegalStateException(failure);
                }
                Thread.sleep(pollMs);
            }
        }

        void write(String failure) throws IOException {
            cpu.close();
            Path out = options.output();
            cpu.writeCsv(out.resolve("cpu.csv"));
            Files.writeString(out.resolve("pg-counters.json"), MAPPER.writeValueAsString(counters) + "\n");
            boolean measured = steady.from != null;
            if (measured) {
                long start = warmup.from.toEpochMilli();
                log("read.hlog", start, warmup.reads, steady.reads);
                log("lag.hlog", start, warmup.lag, steady.lag);
                if (options.observers() > 0) {
                    log("observer.hlog", start, warmup.terminal, steady.terminal);
                }
            }
            ObjectNode root = MAPPER.createObjectNode();
            root.put("mode", "cache-reads");
            root.put("run_id", options.run());
            root.put("failure", failure);
            root.put("measured_window", measured);
            root.put("reconnects", reconnects.get());
            ObjectNode parameters = root.putObject("parameters");
            parameters.put("devices", options.devices());
            parameters.put("ids", options.ids());
            parameters.put("rate", options.rate());
            parameters.put("warmup_seconds", options.warmup());
            parameters.put("steady_seconds", options.steady());
            parameters.put("settle_seconds", SETTLE_SECONDS);
            parameters.put("timeout_ms", options.timeoutMs());
            parameters.put("adapter_delay_ms", options.adapterDelayMs());
            parameters.put("observers", options.observers());
            parameters.put("observer_rate", options.observerRate());
            ObjectNode checks = root.putObject("start_checks");
            checks.put("ok", decision.ok());
            checks.put("sessions", decision.sessions());
            checks.put("open_file_limit", decision.openFileSoft());
            checks.put("ephemeral_width", decision.ephemeralWidth());
            CpuSampler.Report report = cpu.report(steadyFromNs, steadyUntilNs);
            ObjectNode process = root.putObject("process_cpu");
            process.put("available_processors", report.availableProcessors());
            process.put("cpus_allowed_list", report.cpusAllowedList());
            process.put("steady_from_ns", steadyFromNs);
            process.put("steady_until_ns", steadyUntilNs);
            ObjectNode windows = root.putObject("windows");
            for (Window window : List.of(warmup, steady)) {
                windows.set(window.name, window.json());
            }
            Files.writeString(out.resolve("summary.json"),
                    MAPPER.writerWithDefaultPrettyPrinter().writeValueAsString(root) + "\n");
            System.out.println("summary " + out.resolve("summary.json") + (failure == null ? "" : " failed: " + failure));
        }

        private void log(String file, long startMs, Series first, Series second) throws IOException {
            Map<Long, Histogram> seconds = first.seconds();
            seconds.putAll(second.seconds());
            HistogramLogs.write(options.output().resolve(file), startMs, HistogramLogs.intendedSeconds(seconds));
        }

        @Override
        public void close() {
            try (ExecutorService pool = Executors.newVirtualThreadPerTaskExecutor()) {
                consoles.forEach(console -> pool.execute(console::close));
                sessions.forEach(session -> pool.execute(session::close));
            }
            if (store != null) {
                store.close();
            }
        }
    }
}
