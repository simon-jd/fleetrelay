package dev.fleetrelay.it;

import static org.assertj.core.api.Assertions.fail;

import dev.fleetrelay.it.GoWire.DecodeException;
import dev.fleetrelay.it.GoWire.Decoded;
import dev.fleetrelay.it.GoWire.RequestException;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneId;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.BooleanSupplier;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;

/**
 * Port of {@code tests/integration/runtime_test.go} {@code TestRealServicesDeliverCommandToSimulator}.
 *
 * <p>One invocation starts the four Java services from their boot jars ({@code java/<service>/target/<service>.jar});
 * the other starts the four Go services built with the race detector, as {@code scripts/test-integration.sh} builds
 * them ({@link GoRaceBinaries}: {@code go build -race -o build/go-race-bin/ ./cmd/...}; {@code FLEETRELAY_GO_BIN_DIR}
 * overrides the directory). Both run the same steps and assertions, so the Go run checks this test against the Go
 * reference. Each invocation gets its own PostgreSQL schema
 * with the real migrations ({@link PostgresFixture}, the port of {@code testutil.Postgres}), a shared Redis
 * ({@link RedisFixture}, {@code FLEETRELAY_TEST_REDIS_ADDR} when set), fresh loopback ports, a fresh gateway id and
 * a fresh device id.
 *
 * <p>Steps and assertions, in Go's order:
 * <ol>
 *   <li>control-api, then stream-gateway, then dispatcher, each with the Go test's environment, each followed by
 *       {@code eventually} {@code GET /readyz} below 300; then device-sim with {@code ADAPTER_DELAY_MS=25} and
 *       {@code DROP_FIRST_ACK=false}.</li>
 *   <li>{@code eventually} the device is {@code ONLINE} in {@code GET /v1/devices}.</li>
 *   <li>{@code POST /v1/leases/acquire}; {@code POST /v1/commands} ({@code PAUSE_TASK}, {@code REQUIRE_ONLINE},
 *       {@code expires_at} now + 20 s in the local zone, as {@code json.Marshal(time.Time)} writes it); the command
 *       id is not empty.</li>
 *   <li>The same body again returns the same command id.</li>
 *   <li>{@code eventually} {@code GET /v1/commands/{id}} has status {@code SUCCEEDED}.</li>
 *   <li>{@code eventually} no {@code command.delivery} outbox row of the command is unpublished; then exactly one
 *       attempt, one delivery intent, zero unpublished.</li>
 *   <li>{@code eventually} the dispatcher's {@code GET /metrics} is 200 and contains
 *       {@code fleetrelay_outbox_pending 0} followed by a newline.</li>
 * </ol>
 * Every response body is decoded the way Go's {@code json.Decoder} decodes it into the test's structs, so a body Go
 * would reject fails here too ({@link GoWire#decode}). {@code eventually} polls every 50 ms for 20 s. On the way out
 * each process gets SIGTERM and, after 6 s, SIGKILL, in reverse start order. Every process is stopped and its log read
 * even when an earlier one fails; a log containing the bytes {@code WARNING: DATA RACE} fails the test, as Go's
 * {@code t.Errorf} does, also on top of an earlier failure; every log is printed when the test failed. The race check
 * is live for {@code [go]} (race-detector binaries; {@code go version -m} is recorded per binary) and inert for
 * {@code [java]}: the JVM has no race detector (recorded in contract-inventory §16, {@code it-no-jvm-race-detector}).
 * The exit codes are recorded, not asserted, as in Go. A per-invocation summary is written to
 * {@code target/it-evidence/}.
 */
class RealServicesDeliverCommandToSimulatorIT {

    private static final String[] SERVICES = {"control-api", "dispatcher", "stream-gateway", "device-sim"};
    private static final Duration EVENTUALLY = Duration.ofSeconds(20);
    private static final Duration POLL = Duration.ofMillis(50);
    private static final Duration SIGKILL_AFTER = Duration.ofSeconds(6);
    private static final Set<Integer> RESERVED_PORTS = Set.of(8080, 8081, 8082, 8083, 9090, 3001);

    enum ServiceSet {
        JAVA, GO;

        @Override
        public String toString() {
            return name().toLowerCase();
        }
    }

    @ParameterizedTest(name = "[{0}]")
    @EnumSource(ServiceSet.class)
    void realServicesDeliverCommandToSimulator(ServiceSet set) throws Exception {
        Path binDir = binDir(set);
        Run run = new Run(set, binDir);
        try (RedisFixture redis = RedisFixture.open(); PostgresFixture db = PostgresFixture.open()) {
            Throwable failure = null;
            try {
                run.steps(db, redis.address);
            } catch (Throwable t) {
                run.failed = true;
                failure = t;
                throw t;
            } finally {
                try {
                    run.cleanup();
                } catch (Throwable cleanup) {
                    if (failure == null) {
                        throw cleanup;
                    }
                    failure.addSuppressed(cleanup);
                }
            }
        }
    }

    /** One invocation's state: the processes in start order, the evidence lines, and whether it failed. */
    private static final class Run {
        final ServiceSet set;
        final Path binDir;
        final Set<Integer> ports = new HashSet<>(RESERVED_PORTS);
        final Deque<Launched> launched = new ArrayDeque<>();
        final Map<String, String> evidence = new LinkedHashMap<>();
        boolean failed;

        Run(ServiceSet set, Path binDir) {
            this.set = set;
            this.binDir = binDir;
        }

        void steps(PostgresFixture db, String redisAddr) throws Exception {
            String dsn = db.dsn;
            String apiAddr = address(ports, FreePort::ephemeral);
            String base = "http://" + apiAddr;
            Map<String, String> common = Map.of(
                    "DATABASE_URL", dsn,
                    "REDIS_ADDR", redisAddr,
                    "INTERNAL_SHARED_TOKEN", "dev-internal-only",
                    "DEV_OPERATOR_TOKEN", "dev-operator-token");

            launch("control-api", with(common, "HTTP_ADDR", apiAddr));
            eventually("control API readiness", () -> ok(base, "/readyz"));

            String gatewayId = "smoke-" + UUID.randomUUID();
            String gatewayHttp = address(ports, FreePort::ephemeral);
            String grpcAddr = address(ports, FreePort::ephemeral);
            Map<String, String> gatewayEnv = with(common, "HTTP_ADDR", gatewayHttp);
            gatewayEnv.put("GRPC_ADDR", grpcAddr);
            gatewayEnv.put("GATEWAY_ID", gatewayId);
            gatewayEnv.put("CONTROL_API_URL", base);
            launch("stream-gateway", gatewayEnv);
            eventually("Gateway readiness", () -> ok("http://" + gatewayHttp, "/readyz"));

            String metricsAddr = address(ports, FreePort::ephemeral);
            launch("dispatcher", with(common, "METRICS_ADDR", metricsAddr));
            eventually("Dispatcher readiness", () -> ok("http://" + metricsAddr, "/readyz"));

            String deviceId = "smoke-" + UUID.randomUUID();
            Map<String, String> simEnv = new LinkedHashMap<>();
            simEnv.put("GATEWAY_GRPC_ADDR", grpcAddr);
            simEnv.put("DEVICE_ID", deviceId);
            simEnv.put("ADAPTER_DELAY_MS", "25");
            simEnv.put("DROP_FIRST_ACK", "false");
            launch("device-sim", simEnv);

            eventually("online simulator", () -> {
                Decoded d = decoded(base, "/v1/devices", null, GoWire.DEVICES);
                if (d == null) {
                    return false;
                }
                for (Decoded device : d.list("devices")) {
                    if (device.string("device_id").equals(deviceId) && device.string("state").equals("ONLINE")) {
                        return true;
                    }
                }
                return false;
            });

            Decoded lease = decodeOrFail(base, "/v1/leases/acquire", GoWire.acquireBody(deviceId), GoWire.LEASE);

            Instant now = Instant.now();
            String expiresAt = GoWire.goTimeJson(now.plusSeconds(20), ZoneId.systemDefault());
            String payload = GoWire.commandBody(deviceId, lease.string("lease_id"), UUID.randomUUID().toString(), expiresAt);
            Decoded accepted = decodeOrFail(base, "/v1/commands", payload, GoWire.COMMAND);
            String commandId = accepted.string("command_id");
            if (commandId.isEmpty()) {
                fail("missing command ID");
            }
            Decoded duplicate = decodeOrFail(base, "/v1/commands", payload, GoWire.COMMAND);
            if (!duplicate.string("command_id").equals(commandId)) {
                fail("duplicate submission created a different command");
            }

            String[] status = {""};
            eventually("SUCCEEDED via real gRPC simulator", () -> {
                Decoded result = decoded(base, "/v1/commands/" + commandId, null, GoWire.COMMAND);
                if (result == null) {
                    return false;
                }
                status[0] = result.string("status");
                return status[0].equals("SUCCEEDED");
            });

            eventually("delivery publication confirmation", () -> {
                try {
                    Long unpublished = db.jdbc.sql("SELECT count(*) FROM outbox WHERE aggregate_id=? AND "
                            + "kind='command.delivery' AND published_at IS NULL")
                            .param(commandId).query(Long.class).single();
                    return unpublished != null && unpublished == 0L;
                } catch (RuntimeException e) {
                    return false;
                }
            });
            // Go binds one parameter, typed uuid by its first use ($1::uuid), so $1::text is the canonical uuid text.
            long[] counts = db.jdbc.sql("WITH p(id) AS (SELECT CAST(? AS uuid))"
                    + " SELECT (SELECT count(*) FROM command_attempts WHERE command_id=(SELECT id FROM p)),"
                    + " (SELECT count(*) FROM outbox WHERE aggregate_id=(SELECT id FROM p)::text"
                    + " AND kind='command.delivery'),"
                    + " (SELECT count(*) FROM outbox WHERE aggregate_id=(SELECT id FROM p)::text"
                    + " AND kind='command.delivery' AND published_at IS NULL)")
                    .param(commandId)
                    .query((rs, n) -> new long[] {rs.getLong(1), rs.getLong(2), rs.getLong(3)}).single();
            long attempts = counts[0];
            long intents = counts[1];
            long unpublished = counts[2];
            if (attempts != 1 || intents != 1 || unpublished != 0) {
                fail("attempts=%d intents=%d unpublished=%d".formatted(attempts, intents, unpublished));
            }

            eventually("real Dispatcher HTTP metrics report drained outbox", () -> {
                try {
                    GoWire.Reply response = GoWire.get("http://" + metricsAddr + "/metrics");
                    return response.statusCode() == 200
                            && GoWire.utf8(response.body()).contains("fleetrelay_outbox_pending 0\n");
                } catch (RequestException e) {
                    return false;
                }
            });

            String line = "REST -> PostgreSQL intent -> Redis Stream -> Gateway -> gRPC simulator -> ACK: %s; duplicate"
                    + " same command; attempts=%d intents=%d";
            System.out.println("[" + set + "] " + line.formatted(status[0], attempts, intents));
            evidence.put("result", line.formatted(status[0], attempts, intents));
            evidence.put("command_id", commandId);
            evidence.put("expires_at_sent", expiresAt);
            evidence.put("gateway_id", gatewayId);
            evidence.put("device_id", deviceId);
        }

        private void eventually(String what, BooleanSupplier check) {
            RealServicesDeliverCommandToSimulatorIT.eventually(what, () -> {
                checkProcesses();
                boolean ready = check.getAsBoolean();
                checkProcesses();
                return ready;
            });
        }

        private void checkProcesses() {
            for (Launched child : launched) {
                if (!child.process.alive()) {
                    throw new AssertionError(child.name + " exited while waiting for services; see "
                            + child.process.logFile());
                }
            }
        }

        void launch(String name, Map<String, String> env) throws IOException {
            Path binary = binDir.resolve(name);
            if (set == ServiceSet.GO) {
                GoRaceBinaries.requireRace(binary);
                evidence.put("race." + name, "true");
            }
            ManagedProcess process = ManagedProcess.start(binary, env);
            launched.push(new Launched(name, process));
            evidence.put("binary." + name, binary.toString());
        }

        /**
         * Go's t.Cleanup order: last started first. Each process is stopped and its log read in its own try, so one
         * failure never leaves a later process running. Problems are thrown even when a step already failed; the
         * caller attaches them to that failure as suppressed exceptions.
         */
        void cleanup() {
            List<String> problems = new ArrayList<>();
            List<String> logs = new ArrayList<>();
            while (!launched.isEmpty()) {
                Launched l = launched.pop();
                try {
                    evidence.put("exit." + l.name, Integer.toString(l.process.stop(SIGKILL_AFTER)));
                } catch (RuntimeException e) {
                    problems.add(l.name + " did not stop: " + e);
                    evidence.put("exit." + l.name, "not stopped");
                }
                try {
                    byte[] log = Files.readAllBytes(l.process.logFile());
                    if (raceReported(log)) {
                        problems.add("race detector reported a race in " + l.name);
                    }
                    // Decoding with replacement never throws, whatever bytes the service wrote.
                    logs.add(l.name + " log (" + l.process.logFile() + "):\n" + new String(log, StandardCharsets.UTF_8));
                } catch (IOException | RuntimeException e) {
                    problems.add("cannot read the " + l.name + " log: " + e);
                }
            }
            if (failed || !problems.isEmpty()) {
                for (String log : logs) {
                    System.out.println("[" + set + "] " + log);
                }
            }
            evidence.put("passed", Boolean.toString(!failed && problems.isEmpty()));
            try {
                writeEvidence();
            } catch (IOException e) {
                problems.add("cannot write evidence: " + e);
            }
            if (!problems.isEmpty()) {
                throw new AssertionError(String.join("; ", problems));
            }
        }

        void writeEvidence() throws IOException {
            Path dir = Path.of("target", "it-evidence");
            Files.createDirectories(dir);
            StringBuilder sb = new StringBuilder();
            sb.append("set\t").append(set).append('\n');
            evidence.forEach((k, v) -> sb.append(k).append('\t').append(v).append('\n'));
            Files.writeString(dir.resolve("RealServicesDeliverCommandToSimulatorIT-" + set + ".tsv"), sb.toString());
        }
    }

    private record Launched(String name, ManagedProcess process) {
    }

    private static final byte[] DATA_RACE = "WARNING: DATA RACE".getBytes(StandardCharsets.US_ASCII);

    /** {@code bytes.Contains(log, []byte("WARNING: DATA RACE"))}: a byte search, valid UTF-8 or not. */
    static boolean raceReported(byte[] log) {
        outer:
        for (int i = 0; i + DATA_RACE.length <= log.length; i++) {
            for (int k = 0; k < DATA_RACE.length; k++) {
                if (log[i + k] != DATA_RACE[k]) {
                    continue outer;
                }
            }
            return true;
        }
        return false;
    }

    // ---- helpers, one per Go helper --------------------------------------------------------------------------

    /** The four binaries of one set. Java: launchers for the boot jars, as java/scripts/java-bin writes them. */
    private static Path binDir(ServiceSet set) throws IOException {
        if (set == ServiceSet.GO) {
            return GoRaceBinaries.resolve();
        }
        Path root = repoRoot();
        Path dir = Path.of("target", "it-bin", "java").toAbsolutePath();
        Files.createDirectories(dir);
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        for (String service : SERVICES) {
            Path jar = root.resolve("java").resolve(service).resolve("target").resolve(service + ".jar");
            if (!Files.isRegularFile(jar)) {
                fail("boot jar not found: " + jar + " (package the service modules first)");
            }
            Path launcher = dir.resolve(service);
            Files.writeString(launcher, "#!/bin/sh\nset -eu\nexec \"" + java + "\" ${FLEETRELAY_JAVA_OPTS-} -jar \""
                    + jar + "\"\n");
            Files.setPosixFilePermissions(launcher, PosixFilePermissions.fromString("rwxr-xr-x"));
        }
        return dir;
    }

    /** The directory with go.mod and tests/integration/compose.yml, from the module directory up. */
    static Path repoRoot() {
        Path cursor = Path.of("").toAbsolutePath().normalize();
        while (cursor != null) {
            if (Files.isRegularFile(cursor.resolve("go.mod"))
                    && Files.isRegularFile(cursor.resolve("tests/integration/compose.yml"))) {
                return cursor;
            }
            cursor = cursor.getParent();
        }
        throw new IllegalStateException("repository root not found");
    }

    @FunctionalInterface
    interface PortCandidate {
        int next() throws IOException;
    }

    /** {@code address(t)}: a free 127.0.0.1 port, never one of the host's reserved ports. */
    static String address(Set<Integer> used, PortCandidate candidates) throws IOException {
        for (int i = 0; i < 64; i++) {
            int port = candidates.next();
            if (used.add(port)) {
                return "127.0.0.1:" + port;
            }
        }
        throw new IOException("no free port outside the reserved and previously selected ports");
    }

    private static Map<String, String> with(Map<String, String> common, String key, String value) {
        Map<String, String> env = new LinkedHashMap<>(common);
        env.put(key, value);
        return env;
    }

    /** {@code request(base, path, nil, nil) == nil}. */
    private static boolean ok(String base, String path) {
        try {
            GoWire.request(base, path, null, GoWire.Read.STATUS);
            return true;
        } catch (RequestException e) {
            return false;
        }
    }

    /** {@code request(base, path, body, &result) == nil}, or {@code null} where Go's call returns an error. */
    private static Decoded decoded(String base, String path, String body, GoWire.Shape shape) {
        try {
            return GoWire.decode(GoWire.request(base, path, body, GoWire.Read.JSON), shape);
        } catch (RequestException | DecodeException e) {
            return null;
        }
    }

    /** {@code if err := request(...); err != nil { t.Fatal(err) }}. */
    private static Decoded decodeOrFail(String base, String path, String body, GoWire.Shape shape) {
        byte[] response;
        try {
            response = GoWire.request(base, path, body, GoWire.Read.JSON);
        } catch (RequestException e) {
            fail(e.getMessage());
            throw new IllegalStateException(e);
        }
        try {
            return GoWire.decode(response, shape);
        } catch (DecodeException e) {
            fail(path + ": " + e.getMessage() + ": " + new String(response, StandardCharsets.UTF_8));
            throw new IllegalStateException(e);
        }
    }

    /** {@code eventually(t, what, fn)}: poll every 50 ms for 20 s, then fail with Go's message. */
    private static void eventually(String what, BooleanSupplier fn) {
        Instant deadline = Instant.now().plus(EVENTUALLY);
        while (Instant.now().isBefore(deadline)) {
            if (fn.getAsBoolean()) {
                return;
            }
            try {
                Thread.sleep(POLL.toMillis());
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw new IllegalStateException("interrupted waiting for " + what, e);
            }
        }
        fail("timed out waiting for " + what);
    }
}
