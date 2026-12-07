package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.support.DeviceStream;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisOps;
import dev.fleetrelay.gateway.support.ThreadModelOpts;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.RedisFixture;
import io.grpc.ManagedChannel;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/**
 * Process exits of the repackaged jar. Only {@link #sigtermWithOpenStreamsExitsZero} opens Connect streams. The child
 * gets {@code -Dfleetrelay.threads} only when the test JVM has it.
 */
@Timeout(120)
class GatewayProcessExitIT {

    private static RedisFixture redis;
    private static RedisOps ops;
    private static Path launcher;
    private static Path bogusLauncher;

    @BeforeAll
    static void startRedis() throws Exception {
        redis = RedisFixture.open();
        ops = RedisOps.open(redis.address);
        Path javaBin = Path.of(System.getProperty("java.home"), "bin", "java");
        Path jar = Path.of("target", "stream-gateway.jar").toAbsolutePath();
        launcher = Path.of("target", "gateway-launch.sh").toAbsolutePath();
        Files.writeString(launcher, "#!/bin/sh\nexec '" + javaBin + "' " + ThreadModelOpts.shellWord() + "-jar '"
                + jar + "'\n");
        Files.setPosixFilePermissions(launcher, Set.of(
                PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE, PosixFilePermission.OWNER_EXECUTE));
        bogusLauncher = Path.of("target", "gateway-launch-bogus-threads.sh").toAbsolutePath();
        Files.writeString(bogusLauncher, "#!/bin/sh\nexec '" + javaBin + "' -Dfleetrelay.threads=bogus -jar '" + jar
                + "'\n");
        Files.setPosixFilePermissions(bogusLauncher, Set.of(
                PosixFilePermission.OWNER_READ, PosixFilePermission.OWNER_WRITE, PosixFilePermission.OWNER_EXECUTE));
    }

    @AfterAll
    static void stopRedis() {
        if (ops != null) {
            ops.close();
        }
    }

    @Test
    void sigtermRemovesTheAliveKey() throws Exception {
        String id = id();
        try (ManagedProcess process = start(id, FreePort.ephemeral(), FreePort.ephemeral(), redis.address)) {
            GatewayLab.waitUntil(Duration.ofSeconds(15), () -> ops.get(RedisKeys.gatewayAlive(id)) != null, "claimed");
            int code = process.stop(Duration.ofSeconds(10));
            assertEquals(0, code);
            assertNotEquals(143, code);
            GatewayLab.waitUntil(Duration.ofSeconds(3), () -> ops.get(RedisKeys.gatewayAlive(id)) == null, "key gone");
        }
    }

    @Test
    void sigintRemovesTheAliveKey() throws Exception {
        String id = id();
        try (ManagedProcess process = start(id, FreePort.ephemeral(), FreePort.ephemeral(), redis.address)) {
            GatewayLab.waitUntil(Duration.ofSeconds(15), () -> ops.get(RedisKeys.gatewayAlive(id)) != null, "claimed");
            Process killer = new ProcessBuilder("kill", "-INT", "--", "-" + process.pid()).start();
            killer.waitFor();
            GatewayLab.waitUntil(Duration.ofSeconds(10), () -> !process.alive(), "exit");
            process.close();
            assertEquals(0, process.exitCode());
            assertTrue(ops.get(RedisKeys.gatewayAlive(id)) == null);
        }
    }

    @Test
    void overwrittenAliveValueSurvives() throws Exception {
        String id = id();
        try (ManagedProcess process = start(id, FreePort.ephemeral(), FreePort.ephemeral(), redis.address)) {
            GatewayLab.waitUntil(Duration.ofSeconds(15), () -> ops.get(RedisKeys.gatewayAlive(id)) != null, "claimed");
            ops.setEx(RedisKeys.gatewayAlive(id), "other-owner", 30);
            GatewayLab.waitUntil(Duration.ofSeconds(10), () -> !process.alive(), "ownership exit");
            process.close();
            assertEquals(0, process.exitCode());
            assertEquals("other-owner", ops.get(RedisKeys.gatewayAlive(id)));
        }
    }

    @Test
    void occupiedGrpcAddressExits2() throws Exception {
        try (ServerSocket held = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            String id = id();
            try (ManagedProcess process = start(id, FreePort.ephemeral(), held.getLocalPort(), redis.address)) {
                GatewayLab.waitUntil(Duration.ofSeconds(20), () -> !process.alive(), "grpc bind");
                process.close();
                assertEquals(2, process.exitCode(), Files.readString(process.logFile()));
            }
        }
    }

    @Test
    void heldAliveKeyExits1() throws Exception {
        String id = id();
        ops.setEx(RedisKeys.gatewayAlive(id), "held", 30);
        try (ManagedProcess process = start(id, FreePort.ephemeral(), FreePort.ephemeral(), redis.address)) {
            GatewayLab.waitUntil(Duration.ofSeconds(15), () -> !process.alive(), "claim held");
            process.close();
            assertEquals(1, process.exitCode(), Files.readString(process.logFile()));
            assertTrue(Files.readString(process.logFile()).contains("register gateway liveness"));
            assertTrue(Files.readString(process.logFile()).contains("already active"));
            assertEquals("held", ops.get(RedisKeys.gatewayAlive(id)));
        }
    }

    @Test
    void unreachableRedisExits1() throws Exception {
        String id = id();
        try (ManagedProcess process = start(id, FreePort.ephemeral(), FreePort.ephemeral(), "127.0.0.1:1")) {
            GatewayLab.waitUntil(Duration.ofSeconds(15), () -> !process.alive(), "redis down");
            process.close();
            assertEquals(1, process.exitCode(), Files.readString(process.logFile()));
            assertTrue(Files.readString(process.logFile()).contains("register gateway liveness"));
        }
    }

    @Test
    void occupiedHttpAddressExits1() throws Exception {
        try (ServerSocket held = new ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))) {
            String id = id();
            try (ManagedProcess process = start(id, held.getLocalPort(), FreePort.ephemeral(), redis.address)) {
                GatewayLab.waitUntil(Duration.ofSeconds(20), () -> !process.alive(), "http bind");
                process.close();
                assertEquals(1, process.exitCode(), Files.readString(process.logFile()));
            }
        }
    }

    /** An unknown thread model refuses to start: exit 1 before any listener binds or any Redis call. */
    @Test
    void unknownThreadModelRefusesToStart() throws Exception {
        String id = id();
        int http = FreePort.ephemeral();
        int grpc = FreePort.ephemeral();
        try (ManagedProcess process = start(bogusLauncher, id, http, grpc, redis.address, "http://127.0.0.1:1")) {
            GatewayLab.waitUntil(Duration.ofSeconds(20), () -> !process.alive(), "refused");
            process.close();
            String log = Files.readString(process.logFile());
            assertEquals(1, process.exitCode(), log);
            assertTrue(log.contains("fleetrelay.threads must be virtual or platform, got \"bogus\""), log);
        }
        assertTrue(ops.get(RedisKeys.gatewayAlive(id)) == null);
        for (int port : new int[] {http, grpc}) {
            try (ServerSocket free = new ServerSocket(port, 1, InetAddress.getByName("127.0.0.1"))) {
                assertEquals(port, free.getLocalPort());
            }
        }
    }

    /**
     * SIGTERM with 3 open Connect streams. The alive key goes first; the gRPC stop is graceful without a bound (as Go's
     * GracefulStop), so the process stays up while the streams are open and each open stream still gets its 5 s
     * heartbeat during the stop; once the devices close their streams the process exits 0 within the existing 10 s
     * bound and the 3 presence keys are removed. The platform subclass also requires that the child printed no
     * uncaught exception and no {@code RejectedExecutionException} after the signal.
     */
    @Test
    void sigtermWithOpenStreamsExitsZero() throws Exception {
        String id = id();
        int http = FreePort.ephemeral();
        int grpc = FreePort.ephemeral();
        List<DeviceStream> streams = new ArrayList<>();
        List<String> devices = new ArrayList<>();
        try (HttpStub control = new HttpStub()) {
            control.start();
            try (ManagedProcess process = start(launcher, id, http, grpc, redis.address,
                    "http://127.0.0.1:" + control.port())) {
                GatewayLab.waitUntil(Duration.ofSeconds(15), () -> ops.get(RedisKeys.gatewayAlive(id)) != null,
                        "claimed");
                // The alive key is claimed before the gRPC server listens; /readyz answers once it serves.
                process.awaitHttp200(java.net.URI.create("http://127.0.0.1:" + http + "/readyz"),
                        Duration.ofSeconds(20));
                ManagedChannel channel = DeviceStream.netty(grpc);
                try {
                    for (int i = 0; i < 3; i++) {
                        String device = id + "-dev" + i;
                        DeviceStream stream = DeviceStream.open(channel);
                        stream.hello(device);
                        stream.awaitHello(10);
                        streams.add(stream);
                        devices.add(device);
                    }
                    for (String device : devices) {
                        GatewayLab.waitUntil(Duration.ofSeconds(5),
                                () -> ops.get(RedisKeys.presence(device)) != null, "presence " + device);
                    }
                    long signalledAt = Files.size(process.logFile());
                    java.util.concurrent.CompletableFuture<Integer> exit = java.util.concurrent.CompletableFuture
                            .supplyAsync(() -> process.stop(Duration.ofSeconds(40)));
                    GatewayLab.waitUntil(Duration.ofSeconds(10), () -> ops.get(RedisKeys.gatewayAlive(id)) == null,
                            "alive key gone");
                    for (DeviceStream stream : streams) {
                        while (stream.poll() != null) {
                            // Drop frames sent before the signal.
                        }
                    }
                    for (DeviceStream stream : streams) {
                        fleetrelay.v1.Relay.ConnectResponse frame = stream.awaitFrame(8);
                        assertTrue(frame != null && frame.hasHeartbeat(),
                                "heartbeat during the graceful stop: " + frame + " " + stream.error());
                    }
                    assertTrue(process.alive(), "graceful stop waits for the open streams");
                    long closedAt = System.nanoTime();
                    for (DeviceStream stream : streams) {
                        stream.cancel();
                    }
                    int code = exit.get(15, TimeUnit.SECONDS);
                    long exitMillis = TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - closedAt);
                    String log = Files.readString(process.logFile());
                    assertEquals(0, code, log);
                    assertTrue(exitMillis <= 10_000, "exit " + exitMillis + " ms after the streams closed");
                    for (String device : devices) {
                        GatewayLab.waitUntil(Duration.ofSeconds(3),
                                () -> ops.get(RedisKeys.presence(device)) == null, "presence gone " + device);
                    }
                    afterSigterm(log.substring((int) Math.min(signalledAt, log.length())));
                } finally {
                    for (DeviceStream stream : streams) {
                        stream.cancel();
                    }
                    channel.shutdownNow();
                    channel.awaitTermination(5, TimeUnit.SECONDS);
                }
            }
        }
    }

    /** Output the child wrote between SIGTERM and exit. The platform subclass checks it. */
    void afterSigterm(String output) {
    }

    private static ManagedProcess start(String gatewayId, int http, int grpc, String redisAddr) throws Exception {
        return start(launcher, gatewayId, http, grpc, redisAddr, "http://127.0.0.1:1");
    }

    private static ManagedProcess start(Path binary, String gatewayId, int http, int grpc, String redisAddr,
            String controlUrl) throws Exception {
        Map<String, String> env = new HashMap<>();
        env.put("GATEWAY_ID", gatewayId);
        env.put("REDIS_ADDR", redisAddr);
        env.put("HTTP_ADDR", "127.0.0.1:" + http);
        env.put("GRPC_ADDR", "127.0.0.1:" + grpc);
        env.put("CONTROL_API_URL", controlUrl);
        env.put("INTERNAL_SHARED_TOKEN", "dev-internal-only");
        env.put("DEV_OPERATOR_TOKEN", "dev-operator-token");
        env.put("DEV_VIEWER_TOKEN", "dev-viewer-token");
        return ManagedProcess.start(binary, env);
    }

    private static String id() {
        return "gwx" + UUID.randomUUID().toString().replace("-", "").substring(0, 10);
    }
}
