package dev.fleetrelay.dispatcher;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.runtime.Ctx;
import java.time.Duration;
import java.time.Instant;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ThreadLocalRandom;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** {@code processOutboxBatch}, {@code publish} and {@code publicationBackoff}. */
public final class Outbox {

    public static final Duration PUBLICATION_TIMEOUT = Duration.ofSeconds(2);
    public static final int BATCH = 64;
    static final Duration DEFER_TIMEOUT = Duration.ofSeconds(1);
    static final Duration ATTEMPT_WINDOW = Duration.ofSeconds(3);
    static final long FLEET_EVENTS_MAXLEN = 10_000;

    private static final Logger LOG = LoggerFactory.getLogger(Outbox.class);

    private Outbox() {}

    /** Equal jitter in nanoseconds: {@code ceiling/2 + rand.Int64N(ceiling/2 + 1)}, ceiling capped at 30s. */
    public static Duration publicationBackoff(int failures) {
        int shift = Math.min(Math.max(failures, 0), 5);
        long ceiling = Duration.ofSeconds(1).toNanos() << shift;
        long cap = Duration.ofSeconds(30).toNanos();
        if (ceiling > cap) {
            ceiling = cap;
        }
        long half = ceiling / 2;
        return Duration.ofNanos(half + ThreadLocalRandom.current().nextLong(half + 1));
    }

    public static void processOutboxBatch(Ctx ctx, DispatchStore db, RedisOps redis) {
        boolean followup = processOutboxPass(ctx, db, redis);
        if (followup) {
            processOutboxPass(ctx, db, redis);
        }
    }

    static boolean processOutboxPass(Ctx ctx, DispatchStore db, RedisOps redis) {
        boolean followup = false;
        List<OutboxItem> items = ctx.call(() -> db.claimOutbox(BATCH));
        for (OutboxItem item : items) {
            throwIfDone(ctx);
            Ctx itemCtx = ctx.withTimeout(PUBLICATION_TIMEOUT);
            Exception err = null;
            try {
                itemCtx.call(() -> {
                    publish(db, redis, item);
                    try {
                        db.markOutboxPublished(item.id(), Instant.now());
                    } catch (RuntimeException mark) {
                        if (!ControlException.is(mark, ErrorKind.NOT_FOUND)) {
                            throw mark;
                        }
                    }
                    return null;
                });
            } catch (Exception e) {
                err = e;
            } finally {
                itemCtx.cancel();
            }
            if (err == null && "command.created".equals(item.kind())) {
                followup = true;
            }
            if (err != null) {
                LOG.warn("publish or confirm outbox", err);
                Duration delay = publicationBackoff(item.publicationFailures());
                Ctx retryCtx = ctx.withTimeout(DEFER_TIMEOUT);
                boolean changed;
                try {
                    changed = retryCtx.call(() -> db.deferOutbox(item, delay));
                } catch (Exception deferErr) {
                    throw new IllegalStateException("persist outbox retry: " + text(deferErr), deferErr);
                } finally {
                    retryCtx.cancel();
                }
                if (changed) {
                    LOG.info("outbox retry scheduled");
                }
            }
        }
        return followup;
    }

    /** A normal return retires the row, including an obsolete delivery and a handled command. */
    public static void publish(DispatchStore db, RedisOps redis, OutboxItem item) {
        if ("command.delivery".equals(item.kind())) {
            Delivery delivery = GoJson.read(item.payload(), Delivery.class);
            if (delivery == null) {
                delivery = new Delivery(null, null);
            }
            if (!db.deliveryCurrent(delivery, Instant.now())) {
                return;
            }
            String payload = GoJson.write(delivery.command());
            Map<String, String> values = new LinkedHashMap<>();
            values.put("delivery_id", item.id());
            values.put("attempt", Integer.toUnsignedString(delivery.attempt().attempt()));
            values.put("command_id", delivery.command().id());
            values.put("command", payload);
            values.put("generation", Long.toUnsignedString(delivery.attempt().targetSessionGeneration()));
            redis.xadd(RedisKeys.gatewayCommands(delivery.attempt().targetGatewayId()), 0, values);
            return;
        }
        if (!"command.created".equals(item.kind())) {
            Map<String, String> values = new LinkedHashMap<>();
            values.put("event_id", item.id());
            values.put("kind", item.kind());
            values.put("payload", item.payload());
            redis.xadd(RedisKeys.FLEET_EVENTS, FLEET_EVENTS_MAXLEN, values);
            return;
        }
        PrepareResult prepared = db.prepareOutboxCommand(item.aggregateId(), Instant.now());
        if (prepared.handled()) {
            return;
        }
        Command command = prepared.command();
        String raw = redis.get(RedisKeys.presence(command.deviceId()));
        if (raw == null) {
            throw new IllegalStateException(RedisOps.NIL);
        }
        GatewayPresence presence = GatewayPresence.parse(raw);
        requireGatewayAlive(redis, presence.gatewayId(), presence.gatewayInstance());
        Instant now = Instant.now();
        db.createAttempt(command.id(), presence.gatewayId(), presence.generation(), now, now.plus(ATTEMPT_WINDOW));
    }

    static void requireGatewayAlive(RedisOps redis, String gatewayId, String expectedInstance) {
        if (gatewayId.isEmpty() || expectedInstance.isEmpty()) {
            throw ControlException.of(ErrorKind.UNAVAILABLE);
        }
        String instance;
        try {
            instance = redis.get(RedisKeys.gatewayAlive(gatewayId));
        } catch (RuntimeException e) {
            if (isNil(e)) {
                throw ControlException.of(ErrorKind.UNAVAILABLE);
            }
            throw e;
        }
        if (instance == null || !instance.equals(expectedInstance)) {
            throw ControlException.of(ErrorKind.UNAVAILABLE);
        }
    }

    private static boolean isNil(Throwable error) {
        String message = error.getMessage();
        return message != null && message.contains(RedisOps.NIL);
    }

    static void throwIfDone(Ctx ctx) {
        Throwable done = ctx.err();
        if (done == null) {
            return;
        }
        if (done instanceof RuntimeException runtime) {
            throw runtime;
        }
        if (done instanceof Error error) {
            throw error;
        }
        throw new IllegalStateException(done);
    }

    private static String text(Throwable error) {
        String message = error.getMessage();
        return message == null ? error.getClass().getName() : message;
    }
}
