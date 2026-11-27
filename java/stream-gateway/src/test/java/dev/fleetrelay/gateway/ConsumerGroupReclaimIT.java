package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import ch.qos.logback.classic.Logger;
import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.core.read.ListAppender;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.gateway.connect.ConnectHooks;
import dev.fleetrelay.gateway.delivery.DeliveryLoop;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.gateway.support.DeviceStream;
import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.HttpStub;
import dev.fleetrelay.gateway.support.RedisOps;
import dev.fleetrelay.relay.Registry;
import io.grpc.ManagedChannel;
import io.lettuce.core.models.stream.PendingMessage;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.locks.LockSupport;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.MethodOrderer;
import org.junit.jupiter.api.Order;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.TestMethodOrder;
import org.junit.jupiter.api.Timeout;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/** G3. No device is connected unless a row says so. Retirement follows the UI-terminal set. */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = ConsumerGroupReclaimIT.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(180)
@TestMethodOrder(MethodOrderer.OrderAnnotation.class)
class ConsumerGroupReclaimIT {

    @Autowired Registry registry;
    @Autowired GatewayEnvironment environment;

    private RedisOps redis;
    private ListAppender<ILoggingEvent> logs;

    public static class Init extends GatewayLab {
        public Init() {
            super("ConsumerGroupReclaimIT");
        }
    }

    @BeforeEach
    void open() {
        ConnectHooks.reset();
        GatewayRedis.failNextExec = false;
        GatewayLab.current.stub.reset();
        GatewayLab.current.stub.commandStatus = "PENDING_TRANSPORT";
        GatewayLab.awaitReady();
        redis = RedisOps.open(GatewayLab.current.redis.address);
        logs = new ListAppender<>();
        logs.start();
        ((Logger) LoggerFactory.getLogger(DeliveryLoop.class)).addAppender(logs);
    }

    @AfterEach
    void close() {
        ConnectHooks.reset();
        ((Logger) LoggerFactory.getLogger(DeliveryLoop.class)).detachAppender(logs);
        GatewayRedis.failNextExec = false;
        if (redis != null) {
            redis.close();
        }
    }

    @Test
    @Order(1)
    void absentDeviceStaysPendingUntilUiTerminal() throws Exception {
        GatewayLab.current.stub.commandStatus = "PENDING_TRANSPORT";
        String id = xadd("vacuum-absent", 1, "cmd-absent");
        GatewayLab.waitUntil(Duration.ofSeconds(8), () -> delivered(id) >= 1 && idle(id) >= 3000, "first idle");
        GatewayLab.waitUntil(Duration.ofSeconds(8), () -> delivered(id) >= 2, "reclaim");
        assertTrue(pending(id));
        for (CommandStatus status : List.of(CommandStatus.SUCCEEDED, CommandStatus.FAILED, CommandStatus.EXPIRED,
                CommandStatus.CANCELLED, CommandStatus.ACK_TIMEOUT, CommandStatus.REJECTED)) {
            String message = xadd("vacuum-absent", 1, "cmd-" + status.name());
            GatewayLab.current.stub.commandStatus = status.name();
            GatewayLab.waitUntil(Duration.ofSeconds(10), () -> !pending(message), status.name());
        }
        GatewayLab.current.stub.commandStatus = "DISPATCHED";
        String staying = xadd("vacuum-absent", 1, "cmd-dispatched");
        GatewayLab.waitUntil(Duration.ofSeconds(8), () -> delivered(staying) >= 1, "dispatched seen");
        Thread.sleep(3500);
        assertTrue(pending(staying));
    }

    @Test
    @Order(2)
    void supersededQueueStaysPendingUntilTerminal() throws Exception {
        GatewayLab.current.stub.fixedGeneration = 1L;
        GatewayLab.current.stub.fixedSessionId = "sess-old";
        GatewayLab.current.stub.commandStatus = "PENDING_TRANSPORT";
        AtomicBoolean release = new AtomicBoolean();
        ConnectHooks.beforeSendChoice = () -> {
            while (!release.get()) {
                LockSupport.parkNanos(1_000_000L);
            }
        };
        ManagedChannel channel = DeviceStream.netty(GatewayLab.current.grpcPort);
        ManagedChannel newer = DeviceStream.netty(GatewayLab.current.grpcPort);
        try {
            DeviceStream first = DeviceStream.open(channel);
            first.hello("dev-super");
            first.awaitHello(5);
            String id = xadd("dev-super", 1, "cmd-super");
            GatewayLab.waitUntil(Duration.ofSeconds(5), () -> pending(id), "queued");
            GatewayLab.current.stub.fixedGeneration = 2L;
            GatewayLab.current.stub.fixedSessionId = "sess-new";
            DeviceStream second = DeviceStream.open(newer);
            second.hello("dev-super");
            second.awaitHello(5);
            release.set(true);
            first.awaitStatus(5);
            assertTrue(pending(id));
            GatewayLab.current.stub.commandStatus = "SUCCEEDED";
            GatewayLab.waitUntil(Duration.ofSeconds(12), () -> !pending(id), "retired after claim");
            second.cancel();
            second.awaitStatus(5);
        } finally {
            release.set(true);
            ConnectHooks.beforeSendChoice = null;
            channel.shutdownNow();
            newer.shutdownNow();
        }
    }

    @Test
    @Order(3)
    void ackFailureWarnsAndStaysPending() throws Exception {
        GatewayLab.current.stub.commandStatus = "SUCCEEDED";
        GatewayRedis.failNextExec = true;
        String id = xadd("vacuum-absent", 1, "cmd-ackfail");
        GatewayLab.waitUntil(Duration.ofSeconds(8), () -> logs.list.stream()
                .anyMatch(event -> event.getFormattedMessage().contains("retire terminal pending delivery")), "warn");
        assertTrue(pending(id));
    }

    @Test
    @Order(4)
    void getErrorsDoNotAck() throws Exception {
        assertStays("cmd-500", () -> GatewayLab.current.stub.commandStatusCode = 500);
        GatewayLab.current.stub.commandStatusCode = 200;
        assertStays("cmd-bad", () -> GatewayLab.current.stub.commandBodyOverride = "not-json");
        GatewayLab.current.stub.commandBodyOverride = null;
        GatewayLab.current.stub.close();
        assertStays("cmd-refused", () -> { });
    }

    private void assertStays(String commandId, Runnable arrange) throws Exception {
        arrange.run();
        CopyOnWriteArrayList<String> monitor = new CopyOnWriteArrayList<>();
        AtomicBoolean stop = new AtomicBoolean();
        Thread watcher = RedisOps.monitor(GatewayLab.current.redis.address, monitor::add, stop);
        try {
            String id = xadd("vacuum-absent", 1, commandId);
            GatewayLab.waitUntil(Duration.ofSeconds(12), () -> delivered(id) >= 2, commandId);
            assertTrue(pending(id));
            assertTrue(redis.xrange(stream()).stream().anyMatch(message -> id.equals(message.getId())));
            Thread.sleep(400);
            assertFalse(monitor.stream().anyMatch(line -> line.contains("XACK") && line.contains(id)), monitor.toString());
        } finally {
            stop.set(true);
            watcher.join(1000);
        }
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

    private long delivered(String id) {
        PendingMessage row = row(id);
        return row == null ? 0 : row.getRedeliveryCount();
    }

    private long idle(String id) {
        PendingMessage row = row(id);
        return row == null ? 0 : row.getMsSinceLastDelivery();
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
