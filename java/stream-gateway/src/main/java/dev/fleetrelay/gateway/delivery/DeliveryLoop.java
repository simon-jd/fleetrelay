package dev.fleetrelay.gateway.delivery;

import com.google.protobuf.Struct;
import com.google.protobuf.Timestamp;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.gateway.connect.ControlClient;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.relay.GenerationException;
import dev.fleetrelay.relay.NoConnectionException;
import dev.fleetrelay.relay.Registry;
import dev.fleetrelay.relay.RoutedCommand;
import dev.fleetrelay.relay.SlowConsumerException;
import dev.fleetrelay.runtime.Ctx;
import fleetrelay.v1.Relay;
import io.lettuce.core.StreamMessage;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.stereotype.Component;

/**
 * {@code XREADGROUP} / {@code XAUTOCLAIM} loop. Consumer name is the gateway id. By default the loop claims after every
 * read, as Go does. With {@link ReclaimSchedule#PROPERTY} on, the claims leave this loop for a thread of their own.
 */
@Component
public class DeliveryLoop {

    private static final Logger log = LoggerFactory.getLogger(DeliveryLoop.class);

    private final GatewayEnvironmentView env;
    private final GatewayRedis redis;
    private final Registry registry;
    private final ControlClient control;

    public DeliveryLoop(dev.fleetrelay.gateway.GatewayEnvironment environment, GatewayRedis redis, Registry registry,
            ControlClient control) {
        this.env = new GatewayEnvironmentView(environment.gatewayId(), environment.operatorToken());
        this.redis = redis;
        this.registry = registry;
        this.control = control;
    }

    public void start(Ctx root) {
        Thread.ofVirtual().name("delivery-" + env.gatewayId).start(() -> run(root));
    }

    void run(Ctx root) {
        String stream = RedisKeys.gatewayCommands(env.gatewayId);
        try {
            redis.createGroup(stream);
        } catch (RuntimeException failure) {
            if (!busyGroup(failure)) {
                log.error("create delivery consumer group: {}", failure.toString());
                return;
            }
        }
        ReclaimSchedule schedule = null;
        if (Boolean.getBoolean(ReclaimSchedule.PROPERTY)) {
            schedule = new ReclaimSchedule(registry, () -> scheduledRead(stream), () -> scheduledClaim(stream),
                    (message, offer, afterwards) -> route(root, stream, message, offer, afterwards));
            schedule.start(root, "delivery-reclaim-" + env.gatewayId);
        }
        long backoffMs = 100;
        while (root.err() == null) {
            boolean readFailed = false;
            try {
                if (schedule == null) {
                    routeEach(redis.readGroup(stream, env.gatewayId), message -> route(root, stream, message));
                } else {
                    schedule.read();
                }
                backoffMs = 100;
            } catch (RuntimeException failure) {
                if (root.err() != null) {
                    return;
                }
                if (redis.isTimeout(failure)) {
                    backoffMs = 100;
                } else {
                    log.warn("read delivery group: {}", failure.toString());
                    readFailed = true;
                }
            }
            if (readFailed) {
                if (!pause(root, Duration.ofMillis(backoffMs))) {
                    return;
                }
                backoffMs = Math.min(backoffMs * 2, 1000);
            }
            if (root.err() != null) {
                return;
            }
            if (schedule != null) {
                continue;
            }
            try {
                routeEach(redis.autoClaim(stream, env.gatewayId), message -> route(root, stream, message));
            } catch (RuntimeException ignored) {
                // Claim errors are ignored. The next pass starts again at 0-0.
            }
        }
    }

    /** The reads of {@link ReclaimSchedule}. A test overrides this to hold a reply. */
    List<StreamMessage<String, String>> scheduledRead(String stream) {
        return redis.readGroup(stream, env.gatewayId);
    }

    /** The claims of {@link ReclaimSchedule}. A test overrides this to hold a reply. */
    List<StreamMessage<String, String>> scheduledClaim(String stream) {
        return redis.scheduledClaim(stream, env.gatewayId);
    }

    /**
     * Routes every entry of one {@code XREADGROUP} or {@code XAUTOCLAIM} reply. Go's {@code routeMessage} cannot
     * fail, so one entry never stops the rest (main.go:248-257). Here an entry whose routing throws, including a
     * stack overflow, is logged and left pending (no ack), and the next entry is routed.
     */
    static void routeEach(List<StreamMessage<String, String>> batch, Consumer<StreamMessage<String, String>> route) {
        for (StreamMessage<String, String> message : batch) {
            try {
                route.accept(message);
            } catch (RuntimeException | StackOverflowError failure) {
                log.warn("delivery remains pending {}: {}", message.getId(), failure.toString());
            }
        }
    }

    private void route(Ctx root, String stream, StreamMessage<String, String> message) {
        route(root, stream, message, registry::route, Runnable::run);
    }

    /**
     * Hands one entry to {@code offer}. The calls to Redis and control-api that an entry needs when it cannot be
     * delivered go to {@code afterwards}. The default loop runs them in place.
     */
    private void route(Ctx root, String stream, StreamMessage<String, String> message, Offer offer,
            Consumer<Runnable> afterwards) {
        Map<String, String> values = message.getBody();
        String raw = sprint(values == null ? null : values.get("command"));
        Command command;
        try {
            command = GoJson.read(raw, Command.class);
        } catch (RuntimeException malformed) {
            log.error("discard malformed delivery {}", message.getId());
            afterwards.accept(() -> discard(stream, message.getId()));
            return;
        }
        // encoding/json unmarshals JSON null into a struct as the zero value and returns no error
        // (cmd/stream-gateway/main.go:263-265). GoJson.read returns null for that input.
        if (command == null) {
            command = new Command(null, null, null, null, 0, null, 0, null, null, null, null, null, null, null, null);
        }
        long generation = scanUint(sprint(values == null ? null : values.get("generation")));
        Relay.Command proto = Relay.Command.newBuilder()
                .setCommandId(command.id())
                .setIdempotencyKey(command.idempotencyKey())
                .setCommandType(command.type())
                .setPayload(structPayload(command.payload()))
                .setDeviceSequence(command.deviceSequence())
                .setSessionGeneration(generation)
                .setLeaseEpoch(command.leaseEpoch())
                .setExpiresAt(timestamp(command.expiresAt()))
                .build();
        try {
            offer.route(command.deviceId(), generation, new RoutedCommand(proto, message.getId()));
        } catch (NoConnectionException | GenerationException | SlowConsumerException pending) {
            log.debug("delivery remains pending {}", command.deviceId());
            String commandId = command.id();
            afterwards.accept(() -> retireIfTerminal(root, stream, commandId, message.getId()));
        }
    }

    /** {@link Registry#route}, or a check in front of it. */
    @FunctionalInterface
    interface Offer {
        void route(String deviceId, long generation, RoutedCommand command);
    }

    private void discard(String stream, String messageId) {
        try {
            redis.ackDelivery(stream, messageId);
        } catch (RuntimeException ack) {
            log.warn("discard malformed delivery {}", messageId);
        }
    }

    private void retireIfTerminal(Ctx root, String stream, String commandId, String messageId) {
        Command current;
        try {
            current = control.getCommand(root, commandId);
        } catch (RuntimeException ignored) {
            return;
        }
        if (current == null || !terminalForUi(current.status())) {
            return;
        }
        try {
            redis.ackDelivery(stream, messageId);
            log.debug("retired terminal pending delivery {}", commandId);
        } catch (RuntimeException ack) {
            log.warn("retire terminal pending delivery {}", commandId);
        }
    }

    static boolean busyGroup(Throwable failure) {
        for (Throwable current = failure; current != null; current = current.getCause()) {
            String message = current.getMessage();
            if (message != null && message.contains("BUSYGROUP")) {
                return true;
            }
            if (current.getCause() == current) {
                break;
            }
        }
        return false;
    }

    public static boolean terminalForUi(CommandStatus status) {
        return status == CommandStatus.SUCCEEDED
                || status == CommandStatus.FAILED
                || status == CommandStatus.EXPIRED
                || status == CommandStatus.CANCELLED
                || status == CommandStatus.ACK_TIMEOUT
                || status == CommandStatus.REJECTED;
    }

    static String sprint(String value) {
        return value == null ? "<nil>" : value;
    }

    /** {@code fmt.Sscan} of an unsigned integer. Leading spaces are skipped. Trailing junk is allowed. */
    static long scanUint(String text) {
        if (text == null) {
            return 0;
        }
        int i = 0;
        while (i < text.length() && text.charAt(i) == ' ') {
            i++;
        }
        if (i >= text.length() || text.charAt(i) < '0' || text.charAt(i) > '9') {
            return 0;
        }
        long value = 0;
        while (i < text.length()) {
            char c = text.charAt(i);
            if (c < '0' || c > '9') {
                break;
            }
            value = value * 10 + (c - '0');
            i++;
        }
        return value;
    }

    /**
     * {@code json.Unmarshal} into {@code map[string]any} (the error is ignored) then {@code structpb.NewStruct}
     * (that error is ignored). See cmd/stream-gateway/main.go:273-275.
     */
    static Struct structPayload(String json) {
        if (json == null || json.isBlank()) {
            return Struct.getDefaultInstance();
        }
        return GoPayloadStruct.convert(json);
    }

    private static Timestamp timestamp(GoTime.Value value) {
        if (value == null) {
            value = GoTime.ZERO;
        }
        return Timestamp.newBuilder()
                .setSeconds(value.instant().getEpochSecond())
                .setNanos(value.instant().getNano())
                .build();
    }

    static boolean pause(Ctx root, Duration duration) {
        try {
            return !root.awaitDone(duration);
        } catch (InterruptedException interrupted) {
            Thread.interrupted();
            return root.err() == null;
        }
    }

    private record GatewayEnvironmentView(String gatewayId, String operatorToken) {}
}
