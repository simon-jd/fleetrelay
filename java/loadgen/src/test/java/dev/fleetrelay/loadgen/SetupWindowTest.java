package dev.fleetrelay.loadgen;

import static org.assertj.core.api.Assertions.assertThat;

import com.sun.net.httpserver.HttpServer;
import fleetrelay.v1.DeviceRelayServiceGrpc;
import fleetrelay.v1.Relay;
import io.grpc.Server;
import io.grpc.Status;
import io.grpc.netty.NettyServerBuilder;
import io.grpc.stub.StreamObserver;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;

/**
 * The split between setup and measured gRPC statuses, driven through {@link Loadgen#execute} with a scripted
 * gateway and a scripted control-api. An open-loop run that fails before t0 keeps every status as a setup figure
 * ({@code setup.grpc_errors}, {@code grpc_status_details.setup}) and none as a measured error; an idle run counts the
 * dial ramp as setup and opens its measured window once every session is connected, not when the first one is.
 */
class SetupWindowTest {

    private static final JsonMapper MAPPER = JsonMapper.builder().build();
    private static final StartChecks.Limits LIMITS = new StartChecks.Limits(100_000, 32768, 60999);

    private final List<AutoCloseable> closing = new ArrayList<>();

    @AfterEach
    void close() throws Exception {
        for (int i = closing.size() - 1; i >= 0; i--) {
            closing.get(i).close();
        }
    }

    /**
     * Every hello is refused with UNAVAILABLE, as a gateway does when session registration fails. control-api reports
     * the devices ONLINE once each has dialled twice (so its first status was delivered), and the database is closed,
     * so the run ends in setup.
     */
    @Test
    @Timeout(value = 60, unit = TimeUnit.SECONDS)
    void aRunThatFailsBeforeT0KeepsItsStatusesAsSetupFigures() throws Exception {
        Gateway gateway = gateway(Gateway.Mode.REFUSE);
        Config config = config("setupfail", gateway, false);
        startControl(config, gateway, 2);

        int code = Loadgen.execute(config, LIMITS, List.of());

        JsonNode summary = summary(config);
        assertThat(code).isEqualTo(1);
        assertThat(summary.get("failure").asString()).contains("cannot open database");
        assertThat(summary.get("measured_window").asBoolean()).isFalse();
        long setup = sum(summary.get("setup").get("grpc_errors"));
        assertThat(setup).isGreaterThanOrEqualTo(config.devices);
        assertThat(summary.get("setup").get("grpc_errors").propertyNames()).allMatch(k -> k.startsWith("grpc_"));
        assertThat(sum(summary.get("grpc_status_details").get("setup"))).isEqualTo(setup);
        assertThat(summary.get("grpc_status_details").get("setup").propertyNames())
                .anyMatch(k -> k.contains("session registration failed"));
        assertThat(summary.get("grpc_status_details").get("measured").size()).isZero();
        assertThat(summary.get("counts").get("errors").size()).isZero();
    }

    /** The gateway refuses every hello: no session connects, so the whole idle run is the dial ramp. */
    @Test
    @Timeout(value = 60, unit = TimeUnit.SECONDS)
    void anIdleRunCountsTheDialRampAsSetup() throws Exception {
        Gateway gateway = gateway(Gateway.Mode.REFUSE);
        Config config = config("idleramp", gateway, true);

        int code = Loadgen.execute(config, LIMITS, List.of());

        JsonNode summary = summary(config);
        assertThat(code).isZero();
        assertThat(summary.get("measured_window").asBoolean()).isFalse();
        assertThat(sum(summary.get("setup").get("grpc_errors"))).isGreaterThanOrEqualTo(config.devices);
        assertThat(summary.get("counts").get("errors").size()).isZero();
        assertThat(summary.get("windows").get("warmup").get("counts").get("errors").size()).isZero();
        assertThat(summary.get("grpc_status_details").get("measured").size()).isZero();
    }

    /**
     * Every session gets its server hello, then the gateway ends each stream with UNAVAILABLE after 300 ms: the window
     * opened when the last session connected, so those statuses are measured errors and none is a setup figure.
     */
    @Test
    @Timeout(value = 60, unit = TimeUnit.SECONDS)
    void anIdleRunOpensItsWindowWhenEverySessionIsConnected() throws Exception {
        Gateway gateway = gateway(Gateway.Mode.HELLO_THEN_FAIL);
        Config config = config("idleopen", gateway, true);

        int code = Loadgen.execute(config, LIMITS, List.of());

        JsonNode summary = summary(config);
        assertThat(code).isZero();
        assertThat(summary.get("measured_window").asBoolean()).isTrue();
        assertThat(summary.has("sessions_connected_ns")).isTrue();
        assertThat(summary.get("setup").get("grpc_errors").size()).isZero();
        assertThat(summary.get("counts").get("errors").get("grpc_UNAVAILABLE").asLong())
                .isGreaterThanOrEqualTo(config.devices);
        assertThat(sum(summary.get("grpc_status_details").get("measured")))
                .isEqualTo(sum(summary.get("counts").get("errors")));
    }

    /**
     * The first session connects at once and stays; the second is refused twice (at about 0 s and, after the 1 s
     * backoff, about 1 s, well after the first session's hello) and connects on its third dial at about 3 s. Both
     * refusals happen while the fleet is still connecting, so they are setup figures and none is a measured error.
     */
    @Test
    @Timeout(value = 60, unit = TimeUnit.SECONDS)
    void anIdleRunKeepsRefusalsBeforeTheLastSessionConnectsAsSetup() throws Exception {
        Gateway gateway = gateway(Gateway.Mode.SECOND_LATE);
        Config config = config("idlelate", gateway, true, "4.5");

        int code = Loadgen.execute(config, LIMITS, List.of());

        JsonNode summary = summary(config);
        assertThat(code).isZero();
        assertThat(gateway.dials(config.deviceId(1))).isEqualTo(3);
        assertThat(summary.get("measured_window").asBoolean()).isTrue();
        assertThat(sum(summary.get("setup").get("grpc_errors"))).isEqualTo(2);
        assertThat(summary.get("setup").get("grpc_errors").propertyNames()).containsExactly("grpc_UNAVAILABLE");
        assertThat(summary.get("grpc_status_details").get("setup").propertyNames())
                .anyMatch(k -> k.contains("session registration failed"));
        assertThat(summary.get("counts").get("errors").size()).isZero();
        assertThat(summary.get("grpc_status_details").get("measured").size()).isZero();
    }

    private Gateway gateway(Gateway.Mode mode) throws IOException {
        Gateway gateway = new Gateway(mode);
        Server server = NettyServerBuilder.forAddress(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0))
                .addService(gateway)
                .build()
                .start();
        gateway.port = server.getPort();
        closing.add(() -> {
            server.shutdownNow();
            server.awaitTermination(5, TimeUnit.SECONDS);
        });
        closing.add(gateway.timer::shutdownNow);
        return gateway;
    }

    private Config config(String name, Gateway gateway, boolean idle) throws IOException {
        return config(name, gateway, idle, "2.5");
    }

    private Config config(String name, Gateway gateway, boolean idle, String duration) throws IOException {
        Path dir = Path.of("target", "loadgen-unit", "setup-window", name);
        Files.createDirectories(dir);
        Files.deleteIfExists(dir.resolve("summary.json"));
        List<String> args = new ArrayList<>(List.of(
                "--gateways", "127.0.0.1:" + gateway.port,
                "--control-api", "http://127.0.0.1:" + controlPort,
                "--database-url", "postgres://loadgen:loadgen@127.0.0.1:" + closedPort() + "/loadgen",
                "--devices", "2",
                "--output", dir.toString(),
                "--run", name));
        if (idle) {
            args.addAll(List.of("--idle", "--duration", duration));
        } else {
            args.addAll(List.of("--rate", "1", "--count", "2", "--timeout-ms", "2000"));
        }
        return Config.parse(args.toArray(String[]::new));
    }

    private int controlPort = closedPortQuietly();

    /** {@code GET /v1/devices}: every device ONLINE once each has dialled {@code dials} times, none before. */
    private void startControl(Config config, Gateway gateway, int dials) throws IOException {
        HttpServer http = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        http.createContext("/v1/devices", exchange -> {
            boolean online = true;
            for (int i = 0; i < config.devices; i++) {
                if (gateway.dials(config.deviceId(i)) < dials) {
                    online = false;
                }
            }
            StringBuilder body = new StringBuilder("{\"devices\":[");
            for (int i = 0; online && i < config.devices; i++) {
                body.append(i == 0 ? "" : ",").append("{\"device_id\":\"").append(config.deviceId(i))
                        .append("\",\"state\":\"ONLINE\"}");
            }
            body.append("]}");
            byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
            exchange.getResponseHeaders().add("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, bytes.length);
            try (OutputStream out = exchange.getResponseBody()) {
                out.write(bytes);
            }
        });
        http.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        http.start();
        closing.add(() -> http.stop(0));
        // The config was parsed with a placeholder port; point it at this server.
        config.controlApi = "http://127.0.0.1:" + http.getAddress().getPort();
    }

    private static JsonNode summary(Config config) throws IOException {
        return MAPPER.readTree(Files.readString(config.output.resolve("summary.json")));
    }

    private static long sum(JsonNode counts) {
        long total = 0;
        for (JsonNode value : counts) {
            total += value.asLong();
        }
        return total;
    }

    private static int closedPort() throws IOException {
        try (ServerSocket socket = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            return socket.getLocalPort();
        }
    }

    private static int closedPortQuietly() {
        try {
            return closedPort();
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    private static final class Gateway extends DeviceRelayServiceGrpc.DeviceRelayServiceImplBase {
        enum Mode {
            REFUSE, HELLO_THEN_FAIL, SECOND_LATE
        }

        final Mode mode;
        final ScheduledExecutorService timer = Executors.newSingleThreadScheduledExecutor();
        private final Map<String, AtomicInteger> dials = new ConcurrentHashMap<>();
        volatile int port;

        Gateway(Mode mode) {
            this.mode = mode;
        }

        int dials(String deviceId) {
            AtomicInteger n = dials.get(deviceId);
            return n == null ? 0 : n.get();
        }

        @Override
        public StreamObserver<Relay.ConnectRequest> connect(StreamObserver<Relay.ConnectResponse> responses) {
            return new StreamObserver<>() {
                @Override
                public void onNext(Relay.ConnectRequest request) {
                    if (!request.hasHello()) {
                        return;
                    }
                    String deviceId = request.getHello().getDeviceId();
                    Status refused = Status.UNAVAILABLE.withDescription("session registration failed");
                    boolean late = mode == Mode.SECOND_LATE && !deviceId.endsWith("-0") && dials(deviceId) < 2;
                    if (mode == Mode.REFUSE || late) {
                        // Counted after the status is sent, so a count of n means n statuses are on their way.
                        responses.onError(refused.asRuntimeException());
                        dials.computeIfAbsent(deviceId, id -> new AtomicInteger()).incrementAndGet();
                        return;
                    }
                    dials.computeIfAbsent(deviceId, id -> new AtomicInteger()).incrementAndGet();
                    responses.onNext(Relay.ConnectResponse.newBuilder()
                            .setHello(Relay.ServerHello.newBuilder().setSessionId("s").setSessionGeneration(1)
                                    .setHeartbeatIntervalSeconds(5))
                            .build());
                    if (mode == Mode.SECOND_LATE) {
                        return;
                    }
                    timer.schedule(() -> {
                        try {
                            responses.onError(Status.UNAVAILABLE.withDescription("gateway draining")
                                    .asRuntimeException());
                        } catch (RuntimeException ignored) {
                            // The client already closed this stream.
                        }
                    }, 300, TimeUnit.MILLISECONDS);
                }

                @Override
                public void onError(Throwable t) {
                }

                @Override
                public void onCompleted() {
                    try {
                        responses.onCompleted();
                    } catch (RuntimeException ignored) {
                        // Already closed by the scripted error.
                    }
                }
            };
        }
    }
}
