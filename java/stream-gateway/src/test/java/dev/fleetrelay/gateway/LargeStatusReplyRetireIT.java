package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisOps;
import io.lettuce.core.models.stream.PendingMessage;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Map;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import org.junit.jupiter.api.Timeout;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/**
 * A pending delivery whose command-status reply is longer than 1 MiB is retired when that command is terminal, and
 * kept when it is not. The stub serves one body for every command GET, so the two rows run one after the other.
 */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = LargeStatusReplyRetireIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class LargeStatusReplyRetireIT {

    private static final int ONE_MIB = 1 << 20;

    @Autowired GatewayEnvironment environment;

    private RedisOps redis;

    public static class Init extends GatewayLab {
        public Init() {
            super("LargeStatusReplyRetireIT");
        }
    }

    @BeforeEach
    void open() {
        GatewayLab.current.stub.reset();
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
    @Order(1)
    void terminalLargeReplyIsRetired() {
        String commandId = "cmd-large-terminal";
        installLargeReply(commandId, CommandStatus.SUCCEEDED);
        String id = xadd("vacuum-absent", 1, commandId);
        GatewayLab.waitUntil(Duration.ofSeconds(12), () -> commandGets(commandId) >= 1, "status read");
        GatewayLab.waitUntil(Duration.ofSeconds(12), () -> !pending(id) && !inStream(id), "retired");
    }

    @Test
    @Order(2)
    void nonTerminalLargeReplyStaysPending() {
        String commandId = "cmd-large-open";
        installLargeReply(commandId, CommandStatus.DISPATCHED);
        String id = xadd("vacuum-absent", 1, commandId);
        GatewayLab.waitUntil(Duration.ofSeconds(15), () -> delivered(id) >= 2, "reclaimed");
        assertTrue(commandGets(commandId) >= 1, "status read");
        assertTrue(pending(id));
        assertTrue(inStream(id));
    }

    private void installLargeReply(String commandId, CommandStatus status) {
        String payload = "\"" + "<".repeat(175_000) + "\"";
        Command command = new Command(commandId, "idem-" + commandId, "operator-1", "vacuum-absent", 7, "lease-1", 3,
                "PAUSE_TASK", payload, DeliveryPolicy.REQUIRE_ONLINE, GoTime.ZERO, status, "", GoTime.ZERO,
                GoTime.ZERO);
        String served = GoJson.write(command);
        assertTrue(served.getBytes(StandardCharsets.UTF_8).length > ONE_MIB, "reply bytes");
        GatewayLab.current.stub.commandBodyOverride = served;
    }

    private long commandGets(String commandId) {
        String path = "/v1/commands/" + commandId;
        return GatewayLab.current.stub.hits().stream()
                .filter(hit -> "GET".equals(hit.method()) && path.equals(hit.path()))
                .count();
    }

    private String xadd(String device, long generation, String commandId) {
        String command = HttpStub.commandJson(commandId, "ACCEPTED")
                .replace("\"device_id\":\"vacuum-absent\"", "\"device_id\":\"" + device + "\"");
        return redis.xadd(stream(), Map.of(
                "delivery_id", "d-" + commandId,
                "attempt", "1",
                "command_id", commandId,
                "command", command,
                "generation", Long.toString(generation)));
    }

    private String stream() {
        return RedisKeys.gatewayCommands(environment.gatewayId());
    }

    private boolean pending(String id) {
        return row(id) != null;
    }

    private boolean inStream(String id) {
        return redis.xrange(stream()).stream().anyMatch(message -> id.equals(message.getId()));
    }

    private long delivered(String id) {
        PendingMessage row = row(id);
        return row == null ? 0 : row.getRedeliveryCount();
    }

    private PendingMessage row(String id) {
        for (PendingMessage message : redis.pending(stream(), RedisKeys.DELIVERY_GROUP)) {
            if (id.equals(message.getId())) {
                return message;
            }
        }
        return null;
    }
}
