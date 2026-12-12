package dev.fleetrelay.it;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import dev.fleetrelay.testsupport.PostgresFixture;
import dev.fleetrelay.testsupport.RedisFixture;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import tools.jackson.databind.json.JsonMapper;

/** Observe a retry-scan timeout before releasing the device ACK on the same gateway stream. */
class LateAckAfterAckTimeoutIT {
    private static final JsonMapper JSON = JsonMapper.builder().build();
    private static final String ENABLE = "-Dfleetrelay.control-api.terminal-cache=true";
    private static final Duration WAIT = Duration.ofSeconds(45);

    String mode() {
        return "virtual";
    }

    @ParameterizedTest
    @ValueSource(booleans = {true, false})
    void firstReadAfterGatewayAckMatchesCommittedRow(boolean cache) throws Exception {
        Path dir = Files.createDirectories(Path.of("target", "late-ack", mode(), cache ? "enabled" : "default"))
                .toAbsolutePath();
        Path root = RealServicesDeliverCommandToSimulatorIT.repoRoot();
        Path peer = buildDevice(root, dir);
        try (PostgresFixture db = PostgresFixture.open(); RedisFixture redis = RedisFixture.open();
                HttpClient http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build()) {
            URI direct = URI.create(db.dsn);
            var upstream = new InetSocketAddress(direct.getHost() == null ? "localhost" : direct.getHost(),
                    direct.getPort() < 0 ? 5432 : direct.getPort());
            try (FreezingTcpProxy proxy = FreezingTcpProxy.open(upstream); Children children = new Children()) {
                Set<Integer> used = new HashSet<>(Set.of(8080, 8081, 8082, 8083, 9090, 3001));
                String api = address(used);
                String gateway = address(used);
                String grpc = address(used);
                String metrics = address(used);
                String gatewayId = "gw-" + UUID.randomUUID();
                String base = "http://" + api;
                Map<String, String> common = Map.of("DATABASE_URL", db.dsn, "REDIS_ADDR", redis.address,
                        "DEV_OPERATOR_TOKEN", "dev-operator-token", "INTERNAL_SHARED_TOKEN", "dev-internal-only");
                var apiEnv = new HashMap<>(common);
                String user = direct.getRawUserInfo() == null ? "" : direct.getRawUserInfo() + "@";
                apiEnv.put("DATABASE_URL", direct.getScheme() + "://" + user + "127.0.0.1:"
                        + proxy.listenAddress().getPort() + direct.getRawPath() + "?" + direct.getRawQuery());
                apiEnv.put("HTTP_ADDR", api);
                var flags = new ArrayList<>(List.of("-Dfleetrelay.store.call-bound-ms=3000",
                        "-Dfleetrelay.control-api.terminal-cache-max-size=8"));
                if (cache) {
                    flags.add(ENABLE);
                }
                Process apiChild = service(children, root, dir, "control-api", apiEnv, flags);
                ready(children, http, api);
                var gwEnv = new HashMap<>(common);
                gwEnv.putAll(Map.of("HTTP_ADDR", gateway, "GRPC_ADDR", grpc, "GATEWAY_ID", gatewayId,
                        "CONTROL_API_URL", base));
                service(children, root, dir, "stream-gateway", gwEnv, List.of());
                ready(children, http, gateway);
                var dispatchEnv = new HashMap<>(common);
                dispatchEnv.putAll(Map.of("METRICS_ADDR", metrics, "MAX_DELIVERY_ATTEMPTS", "1"));
                service(children, root, dir, "dispatcher", dispatchEnv, List.of());
                ready(children, http, metrics);

                String device = "late-" + UUID.randomUUID();
                String key = UUID.randomUUID().toString();
                String detail = "released-" + UUID.randomUUID();
                Path events = dir.resolve("device.events");
                Process gate = children.start(new ProcessBuilder(peer.toString(), grpc, device, key, detail)
                        .redirectOutput(events.toFile()).redirectError(dir.resolve("device.log").toFile()));
                children.await("device hello", () -> hasEvent(events, "READY "));
                children.await("online device", () -> deviceState(base, device, "ONLINE"));
                String id = create(base, device, key, false);
                children.await("held delivery", () -> hasEvent(events, "HELD " + id + " "));
                String tuple = db.jdbc.sql("""
                        SELECT c.lease_epoch || ' ' || c.device_sequence || ' ' || a.target_session_generation
                        FROM commands c JOIN command_attempts a USING (command_id)
                        WHERE c.command_id=?::uuid AND a.target_gateway_id=?
                        """).param(id).param(gatewayId).query(String.class).single();
                assertThat(Files.readAllLines(events)).containsExactly("READY " + tuple.split(" ")[2],
                        "HELD " + id + " " + tuple);

                children.await("committed timeout", () -> status(db, id).equals("ACK_TIMEOUT"));
                assertThat(db.jdbc.sql("""
                        SELECT count(*) FROM outbox WHERE aggregate_id=? AND kind='command.status'
                        AND payload->>'status'='DISPATCHED'
                        """).param(id).query(Long.class).single()).isEqualTo(1L);
                assertThat(db.jdbc.sql("""
                        SELECT count(*) FROM outbox WHERE aggregate_id=? AND kind='command.delivery'
                        AND published_at IS NOT NULL
                        """).param(id).query(Long.class).single()).isEqualTo(1L);
                String path = base + "/v1/commands/" + id;
                var timeout = get(http, path);
                assertThat(timeout.statusCode()).isEqualTo(200);
                assertThat(GoWire.decode(timeout.body(), GoWire.COMMAND).string("status")).isEqualTo("ACK_TIMEOUT");
                Files.write(dir.resolve("timeout.json"), timeout.body());
                control(gate, "RELEASE", id);
                children.await("committed gateway ACK", () -> db.jdbc.sql("""
                        SELECT status='SUCCEEDED' AND result_detail=? FROM commands WHERE command_id=?::uuid
                        """).param(detail).param(id).query(Boolean.class).single());
                var first = get(http, path);
                assertThat(first.statusCode()).isEqualTo(200);
                assertThat(GoWire.decode(first.body(), GoWire.COMMAND).string("status")).isEqualTo("SUCCEEDED");
                String body = new String(first.body(), StandardCharsets.UTF_8);
                // Normalize only timestamptz formatting. The rest of the JSON object must match every DB column.
                assertThat(db.jdbc.sql("""
                        WITH r(v) AS (VALUES (CAST(? AS jsonb)))
                        SELECT (r.v - ARRAY['created_at','updated_at','expires_at'])
                                = (to_jsonb(c) - ARRAY['created_at','updated_at','expires_at'])
                          AND (r.v->>'created_at')::timestamptz=c.created_at
                          AND (r.v->>'updated_at')::timestamptz=c.updated_at
                          AND (r.v->>'expires_at')::timestamptz=c.expires_at
                        FROM commands c, r WHERE c.command_id=?::uuid
                        """).param(body).param(id).query(Boolean.class).single()).isTrue();
                Files.write(dir.resolve("first-after-ack.json"), first.body());
                assertThat(db.jdbc.sql("SELECT count(*) FROM command_attempts WHERE command_id=?::uuid")
                        .param(id).query(Long.class).single()).isEqualTo(1L);
                control(gate, "FINISH", id);
                assertThat(gate.waitFor(5, TimeUnit.SECONDS)).as("device finished").isTrue();
                assertThat(gate.exitValue()).as("device exit").isZero();
                children.finished(gate);
                assertThat(Files.readAllLines(events)).containsExactly("READY " + tuple.split(" ")[2],
                        "HELD " + id + " " + tuple, "SENT " + id);

                // This separate device has a fresh lease and has never advertised Redis presence.
                String coldDevice = "offline-" + UUID.randomUUID();
                registerOffline(http, base, gatewayId, coldDevice);
                String cold = create(base, coldDevice, UUID.randomUUID().toString(), true);
                assertThat(cold).isNotEqualTo(id);
                children.await("unread command expired", () -> status(db, cold).equals("EXPIRED"));
                assertThat(get(http, base + "/readyz").statusCode()).isEqualTo(200);
                proxy.close();
                assertThat(RedisFixture.ping(redis.address)).isEqualTo("PONG");
                assertThat(status(db, id)).isEqualTo("SUCCEEDED");
                assertThat(status(db, cold)).isEqualTo("EXPIRED");
                assertThat(get(http, base + "/readyz").statusCode()).isEqualTo(503);
                assertStoreError(get(http, base + "/v1/commands/" + cold));
                var warm = get(http, path);
                if (cache) {
                    assertThat(warm.statusCode()).isEqualTo(200);
                    assertThat(warm.body()).isEqualTo(first.body());
                } else {
                    assertStoreError(warm);
                }
                assertThat(apiChild.isAlive()).isTrue();
                children.checkAlive();
            }
        }
    }

    private static String address(Set<Integer> used) throws IOException {
        return RealServicesDeliverCommandToSimulatorIT.address(used, FreePort::ephemeral);
    }

    private static Path buildDevice(Path root, Path dir) throws IOException {
        Path source = dir.resolve("held-ack.go");
        try (var in = LateAckAfterAckTimeoutIT.class.getResourceAsStream("/go-fixtures/held-ack.go.txt")) {
            if (in == null) {
                throw new IOException("missing held-ack.go.txt");
            }
            Files.copy(in, source, java.nio.file.StandardCopyOption.REPLACE_EXISTING);
        }
        Path binary = dir.resolve("held-ack");
        GoRaceBinaries.run(List.of("go", "build", "-o", binary.toString(), source.toString()),
                root, dir.resolve("device-build.log"), Duration.ofMinutes(3));
        return binary;
    }

    private Process service(Children children, Path root, Path dir, String name, Map<String, String> env,
            List<String> flags) throws IOException {
        var args = new ArrayList<>(List.of(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-Dfleetrelay.threads=" + mode()));
        args.addAll(flags);
        args.add("-jar");
        args.add(root.resolve("java").resolve(name).resolve("target").resolve(name + ".jar").toString());
        var builder = new ProcessBuilder(args).redirectErrorStream(true)
                .redirectOutput(dir.resolve(name + ".log").toFile());
        builder.environment().keySet().removeAll(Set.of("JAVA_TOOL_OPTIONS", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS"));
        builder.environment().putAll(env);
        Process process = children.start(builder);
        String[] actual = process.info().arguments().orElseThrow();
        assertThat(List.of(actual)).containsExactlyElementsOf(args.subList(1, args.size()));
        Files.writeString(dir.resolve(name + ".args"), process.pid() + "\n" + String.join("\n", actual) + "\n");
        return process;
    }

    private static void ready(Children children, HttpClient http, String address) throws Exception {
        children.await("ready " + address, () -> {
            try {
                return get(http, "http://" + address + "/readyz").statusCode() == 200;
            } catch (IOException starting) {
                return false;
            }
        });
    }

    private static boolean deviceState(String base, String device, String state) throws Exception {
        byte[] bytes = GoWire.request(base, "/v1/devices", null, GoWire.Read.JSON);
        return GoWire.decode(bytes, GoWire.DEVICES).list("devices").stream()
                .anyMatch(d -> d.string("device_id").equals(device) && d.string("state").equals(state));
    }

    private static void registerOffline(HttpClient http, String base, String gatewayId, String device) throws Exception {
        String json = JSON.writeValueAsString(Map.of("gateway_id", gatewayId,
                "device", Map.of("device_id", device, "capabilities", List.of("PAUSE_TASK"))));
        var request = HttpRequest.newBuilder(URI.create(base + "/v1/sessions")).timeout(Duration.ofSeconds(10))
                .header("X-FleetRelay-Internal-Token", "dev-internal-only").header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(json)).build();
        assertThat(http.send(request, HttpResponse.BodyHandlers.discarding()).statusCode()).isEqualTo(201);
        assertThat(deviceState(base, device, "OFFLINE")).isTrue();
    }

    private static String create(String base, String device, String key, boolean offline) throws Exception {
        byte[] lease = GoWire.request(base, "/v1/leases/acquire", GoWire.acquireBody(device), GoWire.Read.JSON);
        String leaseId = GoWire.decode(lease, GoWire.LEASE).string("lease_id");
        String expiry = GoWire.goTimeJson(Instant.now().plusSeconds(offline ? 3 : 120), ZoneOffset.UTC);
        String body = GoWire.commandBody(device, leaseId, key, expiry);
        if (offline) {
            var queued = (tools.jackson.databind.node.ObjectNode) JSON.readTree(body);
            queued.put("delivery_policy", "QUEUE_UNTIL");
            body = JSON.writeValueAsString(queued);
        }
        byte[] result = GoWire.request(base, "/v1/commands", body, GoWire.Read.JSON);
        String id = GoWire.decode(result, GoWire.COMMAND).string("command_id");
        UUID.fromString(id);
        return id;
    }

    private static void control(Process gate, String verb, String id) throws IOException {
        var pipe = gate.getOutputStream();
        pipe.write((verb + " " + id + "\n").getBytes(StandardCharsets.US_ASCII));
        pipe.flush();
    }

    private static boolean hasEvent(Path file, String prefix) throws IOException {
        String data = Files.readString(file);
        int last = data.lastIndexOf('\n');
        return last >= 0 && data.substring(0, last).lines().anyMatch(line -> line.startsWith(prefix));
    }

    private static String status(PostgresFixture db, String id) {
        return db.jdbc.sql("SELECT status FROM commands WHERE command_id=?::uuid")
                .param(id).query(String.class).single();
    }

    private static HttpResponse<byte[]> get(HttpClient http, String url) throws IOException, InterruptedException {
        var request = HttpRequest.newBuilder(URI.create(url)).timeout(Duration.ofSeconds(10))
                .header("Authorization", "Bearer dev-operator-token").GET().build();
        return http.send(request, HttpResponse.BodyHandlers.ofByteArray());
    }

    private static void assertStoreError(HttpResponse<byte[]> response) {
        assertThat(response.statusCode()).isEqualTo(500);
        assertThat(new String(response.body(), StandardCharsets.UTF_8)).isEqualTo("{\"error\":\"internal error\"}\n");
    }

    private interface Check {
        boolean ready() throws Exception;
    }

    private static final class Children implements AutoCloseable {
        private final List<Process> live = new ArrayList<>();

        Process start(ProcessBuilder builder) throws IOException {
            Process child = builder.start();
            live.add(child);
            return child;
        }

        void finished(Process child) throws IOException {
            child.getOutputStream().close();
            live.remove(child);
        }

        void checkAlive() {
            for (Process child : live) {
                assertThat(child.isAlive()).as("child PID %d", child.pid()).isTrue();
            }
        }

        void await(String description, Check condition) throws Exception {
            long deadline = System.nanoTime() + WAIT.toNanos();
            while (System.nanoTime() < deadline) {
                checkAlive();
                if (condition.ready()) {
                    return;
                }
                Thread.sleep(50);
            }
            throw new AssertionError("timed out waiting for " + description);
        }

        @Override
        public void close() throws Exception {
            // Continue stopping the remaining children after a failure or interrupt.
            IOException failure = null;
            boolean interrupted = Thread.interrupted();
            for (Process child : live.reversed()) {
                try {
                    child.destroy();
                    if (!child.waitFor(6, TimeUnit.SECONDS)) {
                        child.destroyForcibly();
                        if (!child.waitFor(5, TimeUnit.SECONDS)) {
                            throw new IOException("child PID " + child.pid() + " did not exit");
                        }
                    }
                } catch (InterruptedException e) {
                    interrupted = true;
                    child.destroyForcibly();
                    try {
                        child.onExit().orTimeout(5, TimeUnit.SECONDS).join();
                    } catch (java.util.concurrent.CompletionException timeout) {
                        IOException error = new IOException("child PID " + child.pid() + " did not exit", timeout);
                        if (failure == null) {
                            failure = error;
                        } else {
                            failure.addSuppressed(error);
                        }
                    }
                } catch (IOException e) {
                    if (failure == null) {
                        failure = e;
                    } else {
                        failure.addSuppressed(e);
                    }
                }
            }
            if (interrupted) {
                Thread.currentThread().interrupt();
                if (failure == null) {
                    throw new InterruptedException("child cleanup interrupted");
                }
            }
            if (failure != null) {
                throw failure;
            }
        }
    }
}
