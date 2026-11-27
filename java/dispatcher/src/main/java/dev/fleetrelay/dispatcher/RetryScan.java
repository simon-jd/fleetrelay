package dev.fleetrelay.dispatcher;

import dev.fleetrelay.contract.RedisKeys;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.RetryCandidate;
import dev.fleetrelay.runtime.Ctx;
import java.time.Instant;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/** {@code retryDeadlines}. Every store and Redis call goes through {@link Ctx#call}. */
public final class RetryScan {

    private static final Logger LOG = LoggerFactory.getLogger(RetryScan.class);

    private RetryScan() {}

    public static void scan(Ctx ctx, DispatchStore db, RedisOps redis, int maxAttempts) {
        List<RetryCandidate> items;
        try {
            items = ctx.call(() -> db.listRetryCandidates(Instant.now(), Outbox.BATCH));
        } catch (Exception e) {
            LOG.warn("list retry candidates", e);
            return;
        }
        for (RetryCandidate item : items) {
            String id = item.command().id();
            DeadlineResolution resolved;
            try {
                resolved = ctx.call(() -> db.resolveAttemptDeadline(id, maxAttempts, Instant.now()));
            } catch (Exception e) {
                LOG.warn("resolve attempt deadline", e);
                continue;
            }
            if (resolved.changed() || Integer.compareUnsigned(item.attemptCount(), maxAttempts) >= 0) {
                continue;
            }
            String raw;
            try {
                raw = ctx.call(() -> redis.get(RedisKeys.presence(item.command().deviceId())));
                if (raw == null) {
                    throw new IllegalStateException(RedisOps.NIL);
                }
            } catch (Exception e) {
                LOG.warn("retry presence unavailable", e);
                continue;
            }
            GatewayPresence presence;
            try {
                presence = GatewayPresence.parse(raw);
            } catch (RuntimeException e) {
                LOG.warn("retry presence invalid", e);
                continue;
            }
            try {
                ctx.call(() -> {
                    Outbox.requireGatewayAlive(redis, presence.gatewayId(), presence.gatewayInstance());
                    return null;
                });
            } catch (Exception e) {
                LOG.debug("retry gateway not live");
                continue;
            }
            Instant now = Instant.now();
            try {
                ctx.call(() -> db.createAttempt(id, presence.gatewayId(), presence.generation(), now,
                        now.plus(Outbox.ATTEMPT_WINDOW)));
            } catch (Exception e) {
                LOG.warn("create retry attempt", e);
            }
        }
    }
}
