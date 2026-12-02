package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.connect.ConnectHooks;
import dev.fleetrelay.gateway.support.DeviceStream;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisOps;
import dev.fleetrelay.gateway.support.ThreadFrames;
import dev.fleetrelay.relay.Registry;
import io.grpc.ManagedChannel;
import java.time.Duration;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/** G5. Cleanup of generation 1 must not remove generation 2. */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = PresenceGenerationIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(60)
class PresenceGenerationIT {

    /** The gateway session's cleanup: hook, registry remove, then the generation-matched presence delete. */
    private static final String CLEANUP = "dev.fleetrelay.gateway.connect.ConnectService$Session.cleanup(";

    @Autowired Registry registry;
    @Autowired GatewayEnvironment environment;

    private RedisOps redis;

    public static class Init extends GatewayLab {
        public Init() {
            super("PresenceGenerationIT");
        }
    }

    @BeforeEach
    void open() {
        ConnectHooks.reset();
        GatewayLab.current.stub.reset();
        GatewayLab.awaitReady();
        redis = RedisOps.open(GatewayLab.current.redis.address);
    }

    @AfterEach
    void close() {
        ConnectHooks.reset();
        if (redis != null) {
            redis.close();
        }
    }

    @Test
    void olderCleanupDoesNotRemoveTheNewerSession() throws Exception {
        String device = "dev-gen";
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        ConnectHooks.beforeExitCleanup = () -> {
            entered.countDown();
            try {
                release.await();
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        };
        ManagedChannel firstChannel = DeviceStream.netty(GatewayLab.current.grpcPort);
        ManagedChannel secondChannel = DeviceStream.netty(GatewayLab.current.grpcPort);
        try {
            DeviceStream first = DeviceStream.open(firstChannel);
            first.hello(device);
            first.awaitHello(5);
            first.cancel();
            assertTrue(entered.await(5, TimeUnit.SECONDS));
            assertEquals(1L, registry.lookup(device).generation());
            DeviceStream second = DeviceStream.open(secondChannel);
            second.hello(device);
            long generation = second.awaitHello(5).getSessionGeneration();
            assertEquals(2L, generation);
            String owned = redis.get(RedisKeys.presence(device));
            assertTrue(owned.contains("\"generation\":2"));
            // first.awaitStatus is not a barrier: the client's call ends when the client cancels, while the
            // gateway's generation-1 session is still parked in the cleanup hook, before deleteIfMatch. Read
            // presence only after that session has left cleanup (the P2-6 awaitStatus race).
            assertTrue(ThreadFrames.count(CLEANUP) >= 1, "generation-1 cleanup visible in the thread dump");
            release.countDown();
            GatewayLab.waitUntil(Duration.ofSeconds(5), () -> ThreadFrames.count(CLEANUP) == 0,
                    "generation-1 cleanup finished");
            assertNotNull(first.awaitStatus(5));
            String after = redis.get(RedisKeys.presence(device));
            assertEquals(owned, after);
            long ttl = redis.pttl(RedisKeys.presence(device));
            assertTrue(ttl > 15_000 && ttl <= 20_000, "ttl " + ttl);
            assertEquals(2L, registry.lookup(device).generation());
            String id = redis.xadd(RedisKeys.gatewayCommands(environment.gatewayId()), Map.of(
                    "delivery_id", "d-gen",
                    "attempt", "1",
                    "command_id", "cmd-gen",
                    "command", HttpStub.commandJson("cmd-gen", "ACCEPTED")
                            .replace("\"device_id\":\"vacuum-absent\"", "\"device_id\":\"" + device + "\""),
                    "generation", "2"));
            GatewayLab.waitUntil(Duration.ofSeconds(8), () -> GatewayLab.current.stub.dispatchedCount("cmd-gen") > 0
                    && redis.pending(RedisKeys.gatewayCommands(environment.gatewayId()), RedisKeys.DELIVERY_GROUP)
                    .stream().noneMatch(row -> id.equals(row.getId())), "delivered to B");
            second.cancel();
            second.awaitStatus(5);
        } finally {
            release.countDown();
            firstChannel.shutdownNow();
            secondChannel.shutdownNow();
        }
    }
}
