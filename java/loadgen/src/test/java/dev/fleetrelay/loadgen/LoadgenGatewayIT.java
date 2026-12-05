package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.fail;

import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.GoBinaries;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.EnumSource;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * Real control-api, dispatcher and stream-gateway. The gateway is the Java boot jar in one invocation and the Go
 * binary in the other. Commands submitted at intended times are received, acknowledged SUCCEEDED, and recorded once.
 */
class LoadgenGatewayIT {

    private static final Duration EVENTUALLY = Duration.ofSeconds(30);
    private static final Duration POLL = Duration.ofMillis(50);
    private static final Set<Integer> RESERVED = Set.of(8080, 8081, 8082, 8083, 9090, 3001);
    private static final JsonMapper MAPPER = JsonMapper.builder().build();

    enum GatewayKind {
        JAVA, GO
    }

    @ParameterizedTest(name = "[{0}]")
    @EnumSource(GatewayKind.class)
    @Timeout(value = 5, unit = TimeUnit.MINUTES)
    void submittedCommandsAreRecordedOnce(GatewayKind kind) throws Exception {
        String runId = "it" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        Path output = Path.of("target", "loadgen-it", kind.name().toLowerCase(), runId);
        Files.createDirectories(output);
        Deque<ManagedProcess> processes = new ArrayDeque<>();
        try (RedisFixture redis = RedisFixture.open(); PostgresFixture db = PostgresFixture.open()) {
            Set<Integer> used = new HashSet<>(RESERVED);
            String api = address(used);
            String gatewayHttp = address(used);
            String grpc = address(used);
            String metrics = address(used);
            String gatewayId = "lgw-" + runId;
            Map<String, String> common = new LinkedHashMap<>();
            common.put("DATABASE_URL", db.dsn);
            common.put("REDIS_ADDR", redis.address);
            common.put("INTERNAL_SHARED_TOKEN", "dev-internal-only");
            common.put("DEV_OPERATOR_TOKEN", "dev-operator-token");

            processes.push(startJava("control-api", env(common, "HTTP_ADDR", api)));
            awaitReady("control-api", "http://" + api + "/readyz", processes);

            Map<String, String> gatewayEnv = env(common, "HTTP_ADDR", gatewayHttp);
            gatewayEnv.put("GRPC_ADDR", grpc);
            gatewayEnv.put("GATEWAY_ID", gatewayId);
            gatewayEnv.put("CONTROL_API_URL", "http://" + api);
            if (kind == GatewayKind.JAVA) {
                processes.push(startJava("stream-gateway", gatewayEnv));
            } else {
                processes.push(ManagedProcess.start(GoBinaries.resolve().resolve("stream-gateway"), gatewayEnv));
            }
            awaitReady("stream-gateway", "http://" + gatewayHttp + "/readyz", processes);

            processes.push(startJava("dispatcher", env(common, "METRICS_ADDR", metrics)));
            awaitReady("dispatcher", "http://" + metrics + "/readyz", processes);

            Config config = Config.parse(new String[] {
                    "--gateways", grpc,
                    "--control-api", "http://" + api,
                    "--database-url", db.dsn,
                    "--operator-token", "dev-operator-token",
                    "--devices", "2",
                    "--rate", "20",
                    "--count", "4",
                    "--warmup", "60",
                    "--timeout-ms", "15000",
                    "--adapter-delay-ms", "25",
                    "--run", runId,
                    "--output", output.toString(),
                    "--gc-log", "target/gc.log"
            });
            int code = Loadgen.execute(config, StartChecks.readOperatingSystem());
            JsonNode summary = MAPPER.readTree(Files.readString(output.resolve("summary.json")));
            if (code != 0 || summary.get("void").asBoolean()) {
                fail("exit " + code + " summary " + summary);
            }
            assertThat(summary.get("counts").get("submitted").asLong()).isEqualTo(4);
            assertThat(summary.get("counts").get("timeouts").asLong()).isZero();
            assertThat(summary.get("counts").get("errors").size()).isZero();
            assertThat(summary.get("counts").get("received").asLong()).isEqualTo(4);
            assertThat(summary.get("counts").get("acknowledgements").asLong()).isEqualTo(4);
            long receipt = count(summary, "warmup", "receipt") + count(summary, "steady", "receipt");
            long ack = count(summary, "warmup", "ack") + count(summary, "steady", "ack");
            assertThat(receipt).isEqualTo(4);
            assertThat(ack).isEqualTo(4);
            assertThat(summary.get("windows").get("warmup").get("receipt").get("count").asLong()).isEqualTo(4);
            assertThat(summary.get("windows").get("steady").get("receipt").get("count").asLong()).isZero();
            List<String> ids = strings(summary.get("receipt_ids"));
            assertThat(ids).hasSize(4).doesNotHaveDuplicates();
            assertThat(strings(summary.get("ack_ids"))).containsExactlyInAnyOrderElementsOf(ids);
            assertThat(summary.toString()).doesNotContain("dev-operator-token").doesNotContain(db.dsn);
            for (String id : ids) {
                String status = db.jdbc.sql("SELECT status FROM commands WHERE command_id = ?::uuid")
                        .param(id).query(String.class).single();
                assertThat(status).isEqualTo("SUCCEEDED");
            }
            // The schedule starts only after the setup's outbox rows are published.
            assertThat(summary.get("setup").get("outbox_pending_at_start").asLong()).isZero();
            assertThat(summary.get("setup").has("outbox_drain_ms")).isTrue();
            assertThat(summary.get("clock_checks")).hasSize(2);
            for (JsonNode check : summary.get("clock_checks")) {
                assertThat(check.get("ok").asBoolean()).as(check.toString()).isTrue();
            }
        } finally {
            while (!processes.isEmpty()) {
                ManagedProcess process = processes.pop();
                try {
                    process.stop(Duration.ofSeconds(6));
                } catch (RuntimeException e) {
                    process.close();
                }
            }
        }
    }

    private static long count(JsonNode summary, String window, String series) {
        return summary.get("windows").get(window).get(series).get("count").asLong();
    }

    private static List<String> strings(JsonNode array) {
        List<String> out = new ArrayList<>();
        for (JsonNode node : array) {
            out.add(node.asString());
        }
        return out;
    }

    private static ManagedProcess startJava(String service, Map<String, String> env) throws IOException {
        Path root = repoRoot();
        Path jar = root.resolve("java").resolve(service).resolve("target").resolve(service + ".jar");
        if (!Files.isRegularFile(jar)) {
            fail("boot jar not found: " + jar);
        }
        Path dir = Path.of("target", "loadgen-it", "bin");
        Files.createDirectories(dir);
        Path launcher = dir.resolve(service + "-" + UUID.randomUUID());
        String java = Path.of(System.getProperty("java.home"), "bin", "java").toString();
        Files.writeString(launcher, "#!/bin/sh\nset -eu\nexec \"" + java
                + "\" --enable-native-access=ALL-UNNAMED -jar \"" + jar + "\"\n");
        Files.setPosixFilePermissions(launcher, PosixFilePermissions.fromString("rwxr-xr-x"));
        return ManagedProcess.start(launcher, env);
    }

    private static Path repoRoot() {
        Path cursor = Path.of("").toAbsolutePath().normalize();
        while (cursor != null) {
            if (Files.isRegularFile(cursor.resolve("go.mod"))
                    && Files.isRegularFile(cursor.resolve("java/pom.xml"))) {
                return cursor;
            }
            cursor = cursor.getParent();
        }
        throw new IllegalStateException("repository root not found");
    }

    private static Map<String, String> env(Map<String, String> common, String key, String value) {
        Map<String, String> env = new LinkedHashMap<>(common);
        env.put(key, value);
        return env;
    }

    private static String address(Set<Integer> used) throws IOException {
        for (int i = 0; i < 64; i++) {
            int port = FreePort.ephemeral();
            if (used.add(port)) {
                return "127.0.0.1:" + port;
            }
        }
        throw new IOException("no free port");
    }

    private static void awaitReady(String name, String url, Deque<ManagedProcess> processes) throws Exception {
        Instant deadline = Instant.now().plus(EVENTUALLY);
        HttpClient client = HttpClient.newHttpClient();
        while (Instant.now().isBefore(deadline)) {
            for (ManagedProcess process : processes) {
                if (!process.alive()) {
                    fail(name + " exited; log " + process.logFile());
                }
            }
            try {
                HttpResponse<Void> response = client.send(HttpRequest.newBuilder(URI.create(url))
                        .timeout(Duration.ofSeconds(2)).GET().build(), HttpResponse.BodyHandlers.discarding());
                if (response.statusCode() > 0 && response.statusCode() < 300) {
                    return;
                }
            } catch (IOException | InterruptedException e) {
                if (e instanceof InterruptedException) {
                    Thread.currentThread().interrupt();
                    throw e;
                }
            }
            Thread.sleep(POLL.toMillis());
        }
        fail("timed out waiting for " + name + " " + url);
    }
}
