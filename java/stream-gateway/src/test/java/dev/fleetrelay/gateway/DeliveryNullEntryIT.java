package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.gateway.support.DeviceStream;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisOps;
import fleetrelay.v1.Relay;
import io.grpc.ManagedChannel;
import io.lettuce.core.models.stream.PendingMessage;
import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * A Redis entry whose command field is JSON {@code null} is a zero command: routing fails, the terminal-status lookup
 * runs for its empty id, the entry stays pending unless that lookup is terminal, and the rest of the batch is still
 * delivered (cmd/stream-gateway/main.go:263-293).
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = DeliveryNullEntryIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
class DeliveryNullEntryIT {

    @Autowired GatewayEnvironment environment;

    private RedisOps redis;

    public static class Init extends GatewayLab {
        public Init() {
            super("DeliveryNullEntryIT");
        }
    }

    @BeforeEach
    void open() {
        GatewayLab.current.stub.reset();
        GatewayLab.current.stub.commandStatus = "PENDING_TRANSPORT";
        GatewayLab.awaitReady();
        redis = RedisOps.open(GatewayLab.current.redis.address);
    }

    @AfterEach
    void close() {
        if (redis != null) {
            redis.close();
        }
    }

    @Test
    void jsonNullReadIsANullReference() {
        assertNull(GoJson.read("null", Command.class));
        assertNull(GoJson.read(" \n\tnull ", Command.class));
    }

    @Test
    void nullEntryStaysPendingAndTheBatchContinues() throws Exception {
        String device = "dev-null-entry";
        ManagedChannel channel = DeviceStream.netty(GatewayLab.current.grpcPort);
        DeviceStream stream = DeviceStream.open(channel);
        try {
            stream.hello(device);
            long generation = stream.awaitHello(5).getSessionGeneration();
            List<String> ids = redis.xaddAll(streamName(), List.of(
                    entry(generation, "null", "d-null", ""),
                    entry(generation, commandJson(device, "cmd-a"), "d-a", "cmd-a"),
                    entry(generation, commandJson(device, "cmd-b"), "d-b", "cmd-b")));
            String nullId = ids.get(0);
            String first = ids.get(1);
            String second = ids.get(2);
            Set<String> seen = new HashSet<>();
            GatewayLab.waitUntil(Duration.ofSeconds(8), () -> {
                drain(stream, seen);
                return seen.contains("cmd-a") && seen.contains("cmd-b") && !pending(first) && !pending(second);
            }, "valid entries delivered");
            assertTrue(pending(nullId), "null command stays pending");
            GatewayLab.waitUntil(Duration.ofSeconds(8), () -> delivered(nullId) >= 2, "null reclaimed");
            assertTrue(pending(nullId));
            // The failed route ran Go's terminal-status lookup for the zero command's empty id (main.go:282-291).
            assertTrue(statusLookups() >= 1, "GET /v1/commands/ for the zero command");
            String later = redis.xadd(streamName(), entry(generation, commandJson(device, "cmd-c"), "d-c", "cmd-c"));
            GatewayLab.waitUntil(Duration.ofSeconds(8), () -> {
                drain(stream, seen);
                return seen.contains("cmd-c") && !pending(later);
            }, "still consuming");
            assertTrue(pending(nullId));
            assertFalse(pending(first));
            assertFalse(pending(second));
        } finally {
            stream.cancel();
            channel.shutdownNow();
        }
    }

    /** Go acks the zero command's entry when the status lookup answers a terminal status, as for any command. */
    @Test
    void nullEntryIsRetiredWhenTheStatusLookupIsTerminal() throws Exception {
        GatewayLab.current.stub.commandStatus = "SUCCEEDED";
        String device = "dev-null-retire";
        ManagedChannel channel = DeviceStream.netty(GatewayLab.current.grpcPort);
        DeviceStream stream = DeviceStream.open(channel);
        try {
            stream.hello(device);
            long generation = stream.awaitHello(5).getSessionGeneration();
            List<String> ids = redis.xaddAll(streamName(), List.of(
                    entry(generation, "null", "d-null-r", ""),
                    entry(generation, commandJson(device, "cmd-r"), "d-r", "cmd-r")));
            String nullId = ids.get(0);
            String valid = ids.get(1);
            Set<String> seen = new HashSet<>();
            GatewayLab.waitUntil(Duration.ofSeconds(8), () -> {
                drain(stream, seen);
                return seen.contains("cmd-r") && !pending(valid) && !pending(nullId);
            }, "valid entry delivered and null entry retired");
            assertTrue(statusLookups() >= 1, "GET /v1/commands/ for the zero command");
        } finally {
            stream.cancel();
            channel.shutdownNow();
        }
    }

    private static long statusLookups() {
        return GatewayLab.current.stub.hits().stream()
                .filter(hit -> "GET".equals(hit.method()) && "/v1/commands/".equals(hit.path()))
                .count();
    }

    private static void drain(DeviceStream stream, Set<String> seen) {
        Relay.ConnectResponse frame;
        while ((frame = stream.poll()) != null) {
            if (frame.hasCommand()) {
                seen.add(frame.getCommand().getCommandId());
            }
        }
    }

    private Map<String, String> entry(long generation, String command, String deliveryId, String commandId) {
        return Map.of(
                "delivery_id", deliveryId,
                "attempt", "1",
                "command_id", commandId,
                "command", command,
                "generation", Long.toString(generation));
    }

    private static String commandJson(String device, String commandId) {
        return HttpStub.commandJson(commandId, "ACCEPTED")
                .replace("\"device_id\":\"vacuum-absent\"", "\"device_id\":\"" + device + "\"");
    }

    private String streamName() {
        return RedisKeys.gatewayCommands(environment.gatewayId());
    }

    private boolean pending(String id) {
        return row(id) != null;
    }

    private long delivered(String id) {
        PendingMessage message = row(id);
        return message == null ? 0 : message.getRedeliveryCount();
    }

    private PendingMessage row(String id) {
        for (PendingMessage message : redis.pending(streamName(), RedisKeys.DELIVERY_GROUP)) {
            if (id.equals(message.getId())) {
                return message;
            }
        }
        return null;
    }
}
