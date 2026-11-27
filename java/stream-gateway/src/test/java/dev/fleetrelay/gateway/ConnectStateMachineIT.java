package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.gateway.connect.ConnectHooks;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.gateway.support.DeviceStream;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisOps;
import dev.fleetrelay.relay.Registry;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.grpc.Status;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/** G1. In-process is not required: the Spring Netty server runs the real {@code ConnectService}. */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = ConnectStateMachineIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(120)
class ConnectStateMachineIT {

    @Autowired Registry registry;
    @Autowired GatewayEnvironment environment;

    private RedisOps redis;
    private ManagedChannel channel;

    public static class Init extends GatewayLab {
        public Init() {
            super("ConnectStateMachineIT");
        }
    }

    @BeforeEach
    void open() {
        ConnectHooks.reset();
        GatewayRedis.rejectNextPresenceSet = false;
        GatewayLab.awaitReady();
        redis = RedisOps.open(GatewayLab.current.redis.address);
        channel = DeviceStream.netty(GatewayLab.current.grpcPort);
    }

    @AfterEach
    void close() {
        if (channel != null) {
            channel.shutdownNow();
        }
        if (redis != null) {
            redis.close();
        }
        GatewayLab.current.stub.reset();
        ConnectHooks.reset();
    }

    @Test
    void happyHelloWritesPresence() throws Exception {
        String device = "dev-happy";
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        Relay.ServerHello hello = stream.awaitHello(5);
        String raw = redis.get(RedisKeys.presence(device));
        assertTrue(raw.contains("\"session_id\":\"" + hello.getSessionId() + "\""));
        assertTrue(raw.contains("\"generation\":" + hello.getSessionGeneration()));
        assertTrue(raw.contains("\"gateway_instance\":\"" + environment.instance() + "\""));
        long ttl = redis.pttl(RedisKeys.presence(device));
        assertTrue(ttl > 15_000 && ttl <= 20_000, "ttl " + ttl);
        stream.cancel();
        stream.awaitStatus(5);
    }

    @Test
    void rejectsMissingHello() throws Exception {
        DeviceStream stream = DeviceStream.open(channel);
        stream.send(DeviceStream.heartbeat(1));
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.INVALID_ARGUMENT, status.getCode());
        assertEquals("first message must be DeviceHello", status.getDescription());
        assertNull(redis.get(RedisKeys.presence("")));
    }

    @Test
    void rejectsEmptyDeviceId() throws Exception {
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello("");
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.INVALID_ARGUMENT, status.getCode());
        assertEquals("first message must be DeviceHello", status.getDescription());
    }

    @Test
    void sessionHttpFailure() throws Exception {
        GatewayLab.current.stub.sessionStatus = 500;
        GatewayLab.current.stub.sessionReason = "Internal Server Error";
        GatewayLab.current.stub.sessionErrorBody = "nope\n";
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello("dev-http");
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.UNAVAILABLE, status.getCode());
        assertEquals("control-api 500 Internal Server Error: nope", status.getDescription());
        assertNull(redis.get(RedisKeys.presence("dev-http")));
    }

    @Test
    void presenceFailure() throws Exception {
        GatewayRedis.rejectNextPresenceSet = true;
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello("dev-presence");
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.UNAVAILABLE, status.getCode());
        assertEquals("redis presence unavailable", status.getDescription());
        assertNull(redis.get(RedisKeys.presence("dev-presence")));
    }

    @Test
    void newerSessionAbortsTheFirst() throws Exception {
        ManagedChannel second = DeviceStream.netty(GatewayLab.current.grpcPort);
        try {
            DeviceStream first = DeviceStream.open(channel);
            first.hello("dev-new");
            first.awaitHello(5);
            DeviceStream later = DeviceStream.open(second);
            later.hello("dev-new");
            later.awaitHello(5);
            Status status = first.awaitStatus(5);
            assertEquals(Status.Code.ABORTED, status.getCode());
            assertEquals("superseded by newer session generation", status.getDescription());
            later.cancel();
            later.awaitStatus(5);
        } finally {
            second.shutdownNow();
        }
    }

    @Test
    void ackDeviceMismatch() throws Exception {
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello("dev-ack");
        Relay.ServerHello hello = stream.awaitHello(5);
        stream.send(DeviceStream.ack("c1", "other", Relay.AckResult.ACK_RESULT_SUCCEEDED, hello.getSessionGeneration()));
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertEquals("ACK device mismatch", status.getDescription());
    }

    @Test
    void ackRejectedIsFailed() throws Exception {
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello("dev-fail");
        Relay.ServerHello hello = stream.awaitHello(5);
        stream.send(DeviceStream.ack("c-rej", "dev-fail", Relay.AckResult.ACK_RESULT_REJECTED, hello.getSessionGeneration()));
        GatewayLab.waitUntil(java.time.Duration.ofSeconds(5), () -> GatewayLab.current.stub.hits().stream()
                .anyMatch(hit -> hit.path().endsWith("/ack") && hit.body().contains("\"result\":\"FAILED\"")),
                "ack body");
        stream.cancel();
        stream.awaitStatus(5);
    }

    @Test
    void ackPersistFailure() throws Exception {
        GatewayLab.current.stub.ackStatus = 409;
        GatewayLab.current.stub.ackBody = "{\"error\":\"stale device session\"}\n";
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello("dev-409");
        Relay.ServerHello hello = stream.awaitHello(5);
        stream.send(DeviceStream.ack("c409", "dev-409", Relay.AckResult.ACK_RESULT_SUCCEEDED, hello.getSessionGeneration()));
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertEquals("persist ACK: control-api 409 Conflict: {\"error\":\"stale device session\"}", status.getDescription());
    }

    @Test
    void heartbeatRefreshResetsTtl() throws Exception {
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello("dev-hb");
        Relay.ServerHello hello = stream.awaitHello(5);
        Thread.sleep(1500);
        long before = redis.pttl(RedisKeys.presence("dev-hb"));
        stream.send(DeviceStream.heartbeat(hello.getSessionGeneration()));
        GatewayLab.waitUntil(java.time.Duration.ofSeconds(3), () -> redis.pttl(RedisKeys.presence("dev-hb")) > before,
                "ttl reset");
        GatewayLab.waitUntil(java.time.Duration.ofSeconds(5),
                () -> redis.pttl(RedisKeys.presence("dev-hb")) <= before, "ttl decayed below the refresh");
        long mismatchBefore = redis.pttl(RedisKeys.presence("dev-hb"));
        stream.send(DeviceStream.heartbeat(hello.getSessionGeneration() + 9));
        Thread.sleep(400);
        long soon = redis.pttl(RedisKeys.presence("dev-hb"));
        assertTrue(soon <= mismatchBefore, "mismatch extended ttl " + mismatchBefore + " -> " + soon);
        Thread.sleep(1000);
        long later = redis.pttl(RedisKeys.presence("dev-hb"));
        assertTrue(later <= mismatchBefore - 700, "mismatch ttl did not keep decaying " + mismatchBefore + " -> " + later);
        stream.cancel();
        stream.awaitStatus(5);
    }

    @Test
    void halfCloseBeforeHello() throws Exception {
        DeviceStream stream = DeviceStream.open(channel);
        stream.halfClose();
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertEquals("EOF", status.getDescription());
    }

    @Test
    void halfCloseAfterHelloRemovesPresence() throws Exception {
        String device = "dev-half";
        DeviceStream stream = DeviceStream.open(channel);
        stream.hello(device);
        stream.awaitHello(5);
        stream.halfClose();
        Status status = stream.awaitStatus(5);
        assertEquals(Status.Code.UNKNOWN, status.getCode());
        assertEquals("EOF", status.getDescription());
        GatewayLab.waitUntil(java.time.Duration.ofSeconds(3), () -> redis.get(RedisKeys.presence(device)) == null
                && registry.lookup(device) == null, "cleanup");
    }
}
