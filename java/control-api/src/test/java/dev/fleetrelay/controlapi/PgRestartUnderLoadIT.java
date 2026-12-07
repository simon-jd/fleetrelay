package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.fail;

import dev.fleetrelay.testsupport.GoBinaries;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.net.http.HttpTimeoutException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.stream.Stream;
import org.apache.commons.compress.archivers.tar.TarArchiveEntry;
import org.apache.commons.compress.archivers.tar.TarArchiveOutputStream;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.Container;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.Network;
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.utility.DockerImageName;

/**
 * Lab scenario {@code postgres_sigkill_committed_command_recovery} ({@code scripts/verify-docker-lab.py}): SIGKILL
 * PostgreSQL, restart it, and once {@code SELECT 1} succeeds, {@code GET /v1/commands/<id>} with a 3 s client timeout
 * must answer 200 {@code PENDING_TRANSPORT}. Go dials the name again and answers. The JDK keeps a failed lookup for
 * 10 s unless {@link dev.fleetrelay.runtime.GoDns#noNegativeCache()} ran before the first lookup, so the same GET
 * stalls past that limit.
 *
 * <p>Timings go to {@code target/it-evidence/P3-20-PgRestartUnderLoadIT.tsv} with the UTC time of each measurement;
 * each run first drops the rows of the same implementation's earlier run.
 * Background {@code GET /readyz} and {@code GET /metrics} are counted there and not asserted.
 */
class PgRestartUnderLoadIT {

    static final Path TSV = Path.of("target", "it-evidence", "P3-20-PgRestartUnderLoadIT.tsv");
    static final String RUNTIME_IMAGE = "eclipse-temurin:25-jre";
    static final String REDIS_IMAGE = "redis:8.2-alpine";
    static final String OPERATOR = "lab-operator-only";
    static final String INTERNAL = "lab-internal-only";
    static final Duration CLIENT_LIMIT = Duration.ofSeconds(3);
    static final Duration PROBE_TIMEOUT = Duration.ofSeconds(2);
    static final Duration PROBE_PERIOD = Duration.ofSeconds(2);

    @BeforeAll
    static void dockerRequired() {
        boolean require = "1".equals(System.getenv("FLEETRELAY_REQUIRE_INTEGRATION"));
        boolean docker;
        try {
            docker = DockerClientFactory.instance().isDockerAvailable();
        } catch (RuntimeException e) {
            docker = false;
        }
        if (docker) {
            return;
        }
        if (require) {
            fail("Docker is required for PgRestartUnderLoadIT");
        }
        Assumptions.abort("PgRestartUnderLoadIT requires Docker");
    }

    @Test
    void javaAnswersWithinThreeSecondsAfterPostgresRestart() throws Exception {
        run("java");
    }

    @Test
    void goAnswersWithinThreeSecondsAfterPostgresRestart() throws Exception {
        run("go");
    }

    private static void run(String impl) throws Exception {
        forget(impl);
        Path binary = artifact(impl);
        String suffix = UUID.randomUUID().toString().substring(0, 8);
        StringBuilder logs = new StringBuilder();
        try (Network network = network(suffix);
                GenericContainer<?> postgres = started(postgres(network, suffix));
                GenericContainer<?> redis = started(redis(network, suffix))) {
            migrate(postgres);
            try (AppContainer service = started(service(network, impl, suffix, binary, logs))) {
                String base = "http://" + service.getHost() + ":" + service.getMappedPort(8080);
                // start() returned only after readyz was 200, which is after the pool's startup connect.
                long readyNanos = System.nanoTime();
                AtomicBoolean stop = new AtomicBoolean();
                Counts readyzCounts = new Counts();
                Counts metricsCounts = new Counts();
                List<Thread> workers = new ArrayList<>();
                workers.add(startLoad(stop, base, "/readyz", impl, "readyz", readyzCounts));
                workers.add(startLoad(stop, base, "/metrics", impl, "metrics", metricsCounts));
                try {
                    String commandId = createCommand(base);
                    long setupNanos = System.nanoTime();
                    waitForPositiveCache(readyNanos, setupNanos);
                    workers.add(killRestartAndRead(postgres, base, impl));
                    assertCommand(base, impl, commandId, logs);
                } finally {
                    stop.set(true);
                    for (Thread worker : workers) {
                        worker.interrupt();
                    }
                    for (Thread worker : workers) {
                        worker.join(Duration.ofSeconds(5));
                    }
                    record(Instant.now().toString(), impl, "readyz_totals", readyzCounts.text(), "", "");
                    record(Instant.now().toString(), impl, "metrics_totals", metricsCounts.text(), "", "");
                    writeLog(impl, logs);
                }
            }
        }
    }

    /** The boot jar, or the Go control-api binary. The jar must already have been built by {@code package}. */
    private static Path artifact(String impl) {
        if ("java".equals(impl)) {
            Path jar = Path.of("target", "control-api.jar").toAbsolutePath();
            assertThat(jar).exists();
            return jar;
        }
        Path binary = GoBinaries.resolve().resolve("control-api");
        assertThat(binary).exists();
        assertThat(Files.isExecutable(binary)).as(binary.getFileName().toString()).isTrue();
        return binary;
    }

    private static Network network(String suffix) {
        return Network.builder()
                .createNetworkCmdModifier(cmd -> cmd.withName("frj-p320-net-" + suffix))
                .build();
    }

    private static GenericContainer<?> postgres(Network network, String suffix) {
        return new GenericContainer<>(DockerImageName.parse(PostgresFixture.POSTGRES_IMAGE))
                .withNetwork(network)
                .withNetworkAliases("postgres")
                .withEnv("POSTGRES_USER", "fleetrelay")
                .withEnv("POSTGRES_PASSWORD", "lab-only")
                .withEnv("POSTGRES_DB", "fleetrelay")
                .withExposedPorts(5432)
                .waitingFor(Wait.forLogMessage(".*database system is ready to accept connections.*", 2)
                        .withStartupTimeout(Duration.ofSeconds(60)))
                .withCreateContainerCmdModifier(cmd -> cmd.withName("frj-p320-pg-" + suffix));
    }

    private static GenericContainer<?> redis(Network network, String suffix) {
        return new GenericContainer<>(DockerImageName.parse(REDIS_IMAGE))
                .withNetwork(network)
                .withNetworkAliases("redis")
                .withExposedPorts(6379)
                .waitingFor(Wait.forLogMessage(".*Ready to accept connections.*", 1)
                        .withStartupTimeout(Duration.ofSeconds(30)))
                .withCreateContainerCmdModifier(cmd -> cmd.withName("frj-p320-redis-" + suffix));
    }

    private static AppContainer service(Network network, String impl, String suffix, Path binary, StringBuilder logs) {
        boolean java = "java".equals(impl);
        AppContainer container = new AppContainer(binary, java ? "app.jar" : "control-api", java ? 0644 : 0755);
        container.withNetwork(network)
                .withEnv("DATABASE_URL",
                        "postgres://fleetrelay:lab-only@postgres:5432/fleetrelay?sslmode=disable")
                .withEnv("REDIS_ADDR", "redis:6379")
                .withEnv("HTTP_ADDR", ":8080")
                .withEnv("INTERNAL_SHARED_TOKEN", INTERNAL)
                .withEnv("DEV_OPERATOR_TOKEN", OPERATOR)
                .withExposedPorts(8080)
                .withLogConsumer(frame -> {
                    String line = frame.getUtf8String();
                    if (line != null) {
                        synchronized (logs) {
                            logs.append(line);
                        }
                    }
                })
                .waitingFor(Wait.forHttp("/readyz").forPort(8080).forStatusCode(200))
                .withStartupTimeout(Duration.ofSeconds(90))
                .withCreateContainerCmdModifier(cmd -> {
                    cmd.withName("frj-p320-api-" + impl + "-" + suffix);
                    if (java) {
                        List<String> entrypoint = new java.util.ArrayList<>(List.of("java"));
                        entrypoint.addAll(TestThreads.childJvmArgs());
                        entrypoint.addAll(List.of("-jar", "/app/app.jar"));
                        cmd.withEntrypoint(entrypoint.toArray(String[]::new));
                    } else {
                        cmd.withEntrypoint("/app/control-api");
                    }
                    // Drop the image's default command so it is not appended to the entrypoint.
                    cmd.withCmd(List.of());
                });
        return container;
    }

    private static <T extends GenericContainer<?>> T started(T container) {
        try {
            container.start();
            return container;
        } catch (RuntimeException | Error e) {
            try {
                container.stop();
            } catch (RuntimeException | Error suppressed) {
                e.addSuppressed(suppressed);
            }
            throw e;
        }
    }

    /** Every {@code migrations/*.up.sql}, in name order, through JDBC on the published port. */
    private static void migrate(GenericContainer<?> postgres) throws IOException, SQLException {
        Path dir = PostgresFixture.migrationsDir();
        List<Path> files;
        try (Stream<Path> listed = Files.list(dir)) {
            files = listed.filter(path -> path.getFileName().toString().endsWith(".up.sql"))
                    .sorted(Comparator.comparing(path -> path.getFileName().toString()))
                    .toList();
        }
        assertThat(files).as("migrations in " + dir.getFileName()).isNotEmpty();
        String url = "jdbc:postgresql://" + postgres.getHost() + ":" + postgres.getMappedPort(5432)
                + "/fleetrelay?sslmode=disable";
        try (Connection connection = DriverManager.getConnection(url, "fleetrelay", "lab-only");
                Statement statement = connection.createStatement()) {
            statement.setQueryTimeout(60);
            for (Path file : files) {
                try {
                    statement.execute(Files.readString(file));
                } catch (SQLException e) {
                    throw new SQLException(file.getFileName() + ": " + e.getMessage(), e);
                }
            }
        }
    }

    private static Thread startLoad(AtomicBoolean stop, String base, String path, String impl, String event,
            Counts counts) {
        Thread worker = Thread.ofVirtual().name("p320-" + event).unstarted(
                () -> load(stop, base, path, impl, event, counts));
        worker.start();
        return worker;
    }

    /** Compose healthcheck and Prometheus scrape: one request every 2 s for the whole scenario. */
    private static void load(AtomicBoolean stop, String base, String path, String impl, String event, Counts counts) {
        while (!stop.get() && !Thread.currentThread().isInterrupted()) {
            long started = System.nanoTime();
            probe(base, path, PROBE_TIMEOUT, impl, event, counts);
            if (stop.get() || Thread.currentThread().isInterrupted()) {
                return;
            }
            long rest = PROBE_PERIOD.toMillis() - Duration.ofNanos(System.nanoTime() - started).toMillis();
            if (rest > 0) {
                try {
                    Thread.sleep(rest);
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    return;
                }
            }
        }
    }

    private static void probe(String base, String path, Duration timeout, String impl, String event, Counts counts) {
        String utc = Instant.now().toString();
        long started = System.nanoTime();
        String outcome = "other";
        String status = "";
        try {
            Reply reply = exchange(base, "GET", path, null, timeout);
            status = Integer.toString(reply.status);
            outcome = status;
            if (counts != null) {
                if (reply.status == 200) {
                    counts.ok.incrementAndGet();
                } else {
                    counts.other.incrementAndGet();
                }
            }
        } catch (HttpTimeoutException e) {
            outcome = "timeout";
            if (counts != null) {
                counts.timeout.incrementAndGet();
            }
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return;
        } catch (Exception e) {
            outcome = "other";
            if (counts != null) {
                counts.other.incrementAndGet();
            }
        }
        long latency = Duration.ofNanos(System.nanoTime() - started).toMillis();
        try {
            record(utc, impl, event, outcome, Long.toString(latency), status);
        } catch (IOException e) {
            throw new UncheckedIOException(e);
        }
    }

    /**
     * The JDK's positive name cache ({@code networkaddress.cache.ttl} unset) keeps a successful lookup for 30 s
     * ({@code InetAddressCachePolicy}'s default). The pool resolves {@code postgres} on connect, which is before
     * readyz first returns 200, and the last REST call below may be the last time a connection was opened. Both
     * anchors must be at least 31 s in the past before the kill. A kill sooner than about 30 s after that lookup
     * still hits the positive entry and does not fail. 31 s is that 30 s cache plus 1 s.
     */
    private static void waitForPositiveCache(long readyNanos, long setupNanos) throws InterruptedException {
        long now = System.nanoTime();
        long readyLeft = Duration.ofSeconds(31).toNanos() - (now - readyNanos);
        long setupLeft = Duration.ofSeconds(31).toNanos() - (now - setupNanos);
        long rest = Math.max(readyLeft, setupLeft);
        if (rest > 0) {
            Thread.sleep(Duration.ofNanos(rest));
        }
    }

    /**
     * SIGKILL, the lab's immediate {@code GET /readyz} (2 s client timeout, in the background), 300 ms down, then
     * start and {@code psql -U fleetrelay -d fleetrelay -Atc 'SELECT 1'} every 100 ms. The lab's container was down
     * about 0.2 s; 300 ms lets the pool's connection adder look the name up while Docker DNS has withdrawn it.
     */
    private static Thread killRestartAndRead(GenericContainer<?> postgres, String base, String impl)
            throws Exception {
        String id = postgres.getContainerId();
        postgres.getDockerClient().killContainerCmd(id).withSignal("KILL").exec();
        Thread afterKill = Thread.ofVirtual().name("p320-readyz-after-kill").start(
                () -> probe(base, "/readyz", PROBE_TIMEOUT, impl, "readyz_after_kill", null));
        Thread.sleep(300);
        postgres.getDockerClient().startContainerCmd(id).exec();
        awaitSelectOne(postgres);
        return afterKill;
    }

    private static void awaitSelectOne(GenericContainer<?> postgres) throws Exception {
        long deadline = System.nanoTime() + Duration.ofSeconds(30).toNanos();
        String stdout = "";
        String stderr = "";
        int exit = -1;
        while (System.nanoTime() < deadline) {
            try {
                Container.ExecResult result = postgres.execInContainer(
                        "psql", "-U", "fleetrelay", "-d", "fleetrelay", "-Atc", "SELECT 1");
                stdout = result.getStdout() == null ? "" : result.getStdout().trim();
                stderr = result.getStderr() == null ? "" : result.getStderr().trim();
                exit = result.getExitCode();
                if (exit == 0 && "1".equals(stdout)) {
                    return;
                }
            } catch (RuntimeException | IOException e) {
                stderr = e.toString();
            }
            Thread.sleep(100);
        }
        throw new AssertionError("PostgreSQL did not accept SELECT 1 after restart (exit " + exit + " stdout '"
                + stdout + "' stderr '" + stderr + "')");
    }

    private static void assertCommand(String base, String impl, String commandId, StringBuilder logs)
            throws Exception {
        String sent = Instant.now().toString();
        long started = System.nanoTime();
        try {
            Reply reply = exchange(base, "GET", "/v1/commands/" + commandId, null, CLIENT_LIMIT,
                    "Authorization", "Bearer " + OPERATOR);
            long latency = Duration.ofNanos(System.nanoTime() - started).toMillis();
            record(sent, impl, "command_get", Integer.toString(reply.status), Long.toString(latency),
                    Integer.toString(reply.status));
            if (latency > CLIENT_LIMIT.toMillis()) {
                throw labTimeout(commandId, logs);
            }
            assertThat(reply.status).as(reply.body).isEqualTo(200);
            assertThat(jsonField(reply.body, "command_id")).isEqualTo(commandId);
            assertThat(jsonField(reply.body, "status")).isEqualTo("PENDING_TRANSPORT");
        } catch (HttpTimeoutException e) {
            long latency = Duration.ofNanos(System.nanoTime() - started).toMillis();
            record(sent, impl, "command_get", "timeout", Long.toString(latency), "");
            throw labTimeout(commandId, logs);
        }
    }

    private static AssertionError labTimeout(String commandId, StringBuilder logs) {
        String message = "GET /v1/commands/" + commandId + " did not answer within the 3 s lab limit";
        String text;
        synchronized (logs) {
            text = logs.toString();
        }
        if (text.contains("UnknownHostException: postgres")) {
            message += "; service log shows UnknownHostException: postgres";
        }
        return new AssertionError(message);
    }

    /** A device row, then the lab's lease and {@code QUEUE_UNTIL} command. No device has to be online. */
    private static String createCommand(String base) throws Exception {
        String device = "p320-device";
        Reply session = exchange(base, "POST", "/v1/sessions",
                "{\"device\":{\"device_id\":\"" + device + "\",\"display_name\":\"p\",\"adapter_type\":\"sim\","
                        + "\"capabilities\":[\"PAUSE_TASK\"]},\"gateway_id\":\"gw-p320\"}",
                Duration.ofSeconds(10),
                "Content-Type", "application/json",
                "X-FleetRelay-Internal-Token", INTERNAL);
        assertThat(session.status).as(session.body).isEqualTo(201);
        Reply lease = exchange(base, "POST", "/v1/leases/acquire",
                "{\"device_id\":\"" + device + "\"}",
                Duration.ofSeconds(10),
                "Content-Type", "application/json",
                "Authorization", "Bearer " + OPERATOR);
        assertThat(lease.status).as(lease.body).isEqualTo(201);
        String leaseId = jsonField(lease.body, "lease_id");
        assertThat(leaseId).isNotBlank();
        String expires = Instant.now().plus(Duration.ofMinutes(2)).toString();
        String key = UUID.randomUUID().toString();
        Reply created = exchange(base, "POST", "/v1/commands",
                "{\"device_id\":\"" + device + "\",\"lease_id\":\"" + leaseId + "\",\"idempotency_key\":\"" + key
                        + "\",\"command_type\":\"PAUSE_TASK\",\"payload\":{\"fixture\":\"docker-lab\"},"
                        + "\"delivery_policy\":\"QUEUE_UNTIL\",\"expires_at\":\"" + expires + "\"}",
                Duration.ofSeconds(10),
                "Content-Type", "application/json",
                "Authorization", "Bearer " + OPERATOR);
        assertThat(created.status).as(created.body).isEqualTo(201);
        String commandId = jsonField(created.body, "command_id");
        assertThat(commandId).isNotBlank();
        assertThat(jsonField(created.body, "status")).isEqualTo("PENDING_TRANSPORT");
        return commandId;
    }

    private static Reply exchange(String base, String method, String path, String body, Duration timeout,
            String... headers) throws IOException, InterruptedException {
        HttpClient client = HttpClient.newBuilder()
                .version(HttpClient.Version.HTTP_1_1)
                .followRedirects(HttpClient.Redirect.NEVER)
                .connectTimeout(timeout)
                .build();
        HttpRequest.Builder request = HttpRequest.newBuilder(URI.create(base + path)).timeout(timeout);
        for (int i = 0; i < headers.length; i += 2) {
            request.header(headers[i], headers[i + 1]);
        }
        if ("POST".equals(method)) {
            request.POST(HttpRequest.BodyPublishers.ofString(body == null ? "" : body));
        } else {
            request.GET();
        }
        HttpResponse<String> response = client.send(request.build(), HttpResponse.BodyHandlers.ofString());
        return new Reply(response.statusCode(), response.body() == null ? "" : response.body());
    }

    private static String jsonField(String body, String key) {
        String needle = "\"" + key + "\":\"";
        int start = body.indexOf(needle);
        if (start < 0) {
            return "";
        }
        start += needle.length();
        int end = body.indexOf('"', start);
        return end < 0 ? "" : body.substring(start, end);
    }

    private static void writeLog(String impl, StringBuilder logs) throws IOException {
        Path file = Path.of("target", "it-evidence", "P3-20-PgRestartUnderLoadIT-" + impl + ".log");
        Files.createDirectories(file.getParent());
        String text;
        synchronized (logs) {
            text = logs.toString();
        }
        Files.writeString(file, text);
    }

    /** Drops the rows of an earlier run of {@code impl}, so a run without {@code clean} does not mix two runs. */
    static synchronized void forget(String impl) throws IOException {
        if (!Files.exists(TSV)) {
            return;
        }
        List<String> kept = new ArrayList<>();
        for (String line : Files.readAllLines(TSV, StandardCharsets.UTF_8)) {
            String[] cells = line.split("\t", -1);
            if (cells.length < 2 || !cells[1].equals(impl)) {
                kept.add(line);
            }
        }
        Files.write(TSV, kept, StandardCharsets.UTF_8);
    }

    static synchronized void record(String utc, String impl, String event, String outcome, String latency,
            String status) throws IOException {
        Files.createDirectories(TSV.getParent());
        if (!Files.exists(TSV)) {
            Files.writeString(TSV,
                    "utc\timplementation\tevent\toutcome\tlatency_ms\thttp_status\n",
                    StandardCharsets.UTF_8);
        }
        Files.writeString(TSV,
                utc + "\t" + impl + "\t" + event + "\t" + outcome + "\t" + latency + "\t" + status + "\n",
                StandardCharsets.UTF_8, StandardOpenOption.APPEND);
    }

    private record Reply(int status, String body) {}

    private static final class Counts {
        final AtomicInteger ok = new AtomicInteger();
        final AtomicInteger timeout = new AtomicInteger();
        final AtomicInteger other = new AtomicInteger();

        String text() {
            return "ok=" + ok.get() + ",timeout=" + timeout.get() + ",other=" + other.get();
        }
    }

    /**
     * {@code eclipse-temurin:25-jre} has no {@code /app}. The archive extracted at {@code /} creates it and the
     * binary, before the container starts, so the command is {@code java -jar /app/app.jar} or
     * {@code /app/control-api}.
     */
    private static final class AppContainer extends GenericContainer<AppContainer> {
        private final Path hostFile;
        private final String fileName;
        private final int mode;

        private AppContainer(Path hostFile, String fileName, int mode) {
            super(DockerImageName.parse(RUNTIME_IMAGE));
            this.hostFile = hostFile;
            this.fileName = fileName;
            this.mode = mode;
        }

        @Override
        protected void containerIsCreated(String containerId) {
            super.containerIsCreated(containerId);
            try {
                byte[] archive = archive("app/" + fileName, Files.readAllBytes(hostFile), mode);
                getDockerClient().copyArchiveToContainerCmd(containerId)
                        .withRemotePath("/")
                        .withTarInputStream(new ByteArrayInputStream(archive))
                        .exec();
            } catch (IOException e) {
                throw new UncheckedIOException(e);
            }
        }
    }

    private static byte[] archive(String name, byte[] content, int mode) throws IOException {
        ByteArrayOutputStream raw = new ByteArrayOutputStream();
        try (TarArchiveOutputStream tar = new TarArchiveOutputStream(raw)) {
            TarArchiveEntry directory = new TarArchiveEntry("app/");
            directory.setMode(0755);
            directory.setSize(0);
            tar.putArchiveEntry(directory);
            tar.closeArchiveEntry();
            TarArchiveEntry file = new TarArchiveEntry(name);
            file.setMode(mode);
            file.setSize(content.length);
            tar.putArchiveEntry(file);
            tar.write(content);
            tar.closeArchiveEntry();
            tar.finish();
        }
        return raw.toByteArray();
    }
}
