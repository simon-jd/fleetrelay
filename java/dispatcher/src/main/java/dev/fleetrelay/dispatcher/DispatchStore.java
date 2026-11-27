package dev.fleetrelay.dispatcher;

import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.core.model.RetryCandidate;
import dev.fleetrelay.store.OutboxStats;
import dev.fleetrelay.store.PostgresStore;
import java.time.Duration;
import java.time.Instant;
import java.util.List;

/** The store calls the dispatcher makes. {@link PostgresStore} is final, so the adapter delegates. */
public interface DispatchStore {

    void ping();

    List<OutboxItem> claimOutbox(int limit);

    void markOutboxPublished(String id, Instant now);

    boolean deliveryCurrent(Delivery delivery, Instant now);

    PrepareResult prepareOutboxCommand(String id, Instant now);

    CommandAttempt createAttempt(String id, String gateway, long generation, Instant routed, Instant deadline);

    List<RetryCandidate> listRetryCandidates(Instant now, int limit);

    DeadlineResolution resolveAttemptDeadline(String id, int maxAttempts, Instant now);

    boolean deferOutbox(OutboxItem item, Duration delay);

    OutboxStats outboxStats();

    static DispatchStore of(PostgresStore store) {
        return new DispatchStore() {
            @Override
            public void ping() {
                store.ping();
            }

            @Override
            public List<OutboxItem> claimOutbox(int limit) {
                return store.claimOutbox(limit);
            }

            @Override
            public void markOutboxPublished(String id, Instant now) {
                store.markOutboxPublished(id, now);
            }

            @Override
            public boolean deliveryCurrent(Delivery delivery, Instant now) {
                return store.deliveryCurrent(delivery, now);
            }

            @Override
            public PrepareResult prepareOutboxCommand(String id, Instant now) {
                return store.prepareOutboxCommand(id, now);
            }

            @Override
            public CommandAttempt createAttempt(String id, String gateway, long generation, Instant routed,
                    Instant deadline) {
                return store.createAttempt(id, gateway, generation, routed, deadline);
            }

            @Override
            public List<RetryCandidate> listRetryCandidates(Instant now, int limit) {
                return store.listRetryCandidates(now, limit);
            }

            @Override
            public DeadlineResolution resolveAttemptDeadline(String id, int maxAttempts, Instant now) {
                return store.resolveAttemptDeadline(id, maxAttempts, now);
            }

            @Override
            public boolean deferOutbox(OutboxItem item, Duration delay) {
                return store.deferOutbox(item, delay);
            }

            @Override
            public OutboxStats outboxStats() {
                return store.outboxStats();
            }
        };
    }
}
