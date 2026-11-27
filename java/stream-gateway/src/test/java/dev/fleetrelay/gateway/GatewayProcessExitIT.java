package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.RedisOps;
import dev.fleetrelay.testsupport.FreePort;
import dev.fleetrelay.testsupport.ManagedProcess;
import dev.fleetrelay.testsupport.RedisFixture;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.attribute.PosixFilePermission;
import java.time.Duration;
import java.util.HashMap;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** Process exits of the repackaged jar. No Connect stream is opened. */
@Timeout(120)
class GatewayProcessExitIT {

    private static RedisFixture redis;
    private static RedisOps ops;
    private static Path launcher;

    @BeforeAll
    static void startRedis() throws Exception {
        redis = RedisFixture.open();
        ops = RedisOps.open(redis.address);
        Path javaBin = Path.of(System.getProperty("java.home"), "bin", "java");
        Path jar = Path.of("target", "stream-gateway.jar").toAbsolutePath();
        launcher = Path.of("target", "gateway-launch.sh").toAbsolutePath();
        Files.writeString(launcher, "#!/bin/sh\nexec '" + javaBin + "' -jar '" + jar + "'\n");
        Files.setPosixFilePermissions(launcher, Set.of(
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

    private static ManagedProcess start(String gatewayId, int http, int grpc, String redisAddr) throws Exception {
        Map<String, String> env = new HashMap<>();
        env.put("GATEWAY_ID", gatewayId);
        env.put("REDIS_ADDR", redisAddr);
        env.put("HTTP_ADDR", "127.0.0.1:" + http);
        env.put("GRPC_ADDR", "127.0.0.1:" + grpc);
        env.put("CONTROL_API_URL", "http://127.0.0.1:1");
        env.put("INTERNAL_SHARED_TOKEN", "dev-internal-only");
        env.put("DEV_OPERATOR_TOKEN", "dev-operator-token");
        env.put("DEV_VIEWER_TOKEN", "dev-viewer-token");
        return ManagedProcess.start(launcher, env);
    }

    private static String id() {
        return "gwx" + UUID.randomUUID().toString().replace("-", "").substring(0, 10);
    }
}
