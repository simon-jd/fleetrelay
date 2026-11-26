package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.Store;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeadlineResolution;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.PrepareResult;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.core.model.StateResult;
import java.time.Duration;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

/**
 * Behaviour both stores share. A missing lease is not renewed here: memory reports NOT_FOUND and Postgres reports
 * STALE_LEASE. One thread, no interrupt, no deadline.
 */
abstract class StoreContractTest {

    private Store store;

    abstract Store open();

    abstract void closeStore();

    @BeforeEach
    void openStore() {
        store = open();
    }

    @AfterEach
    void shut() {
        closeStore();
    }

    @Test
    void renewExtendsAndWrongOperatorIsStale() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MICROS);
        Held held = held(now, now.plus(Duration.ofMinutes(1)));
        Lease renewed = store.renewLease(held.lease().id(), "alice", Duration.ofHours(2), now);
        assertThat(renewed.expiresAt().toInstant()).isEqualTo(now.plus(Duration.ofHours(2)));
        assertThatThrownBy(() -> store.renewLease(held.lease().id(), "bob", Duration.ofHours(2), now))
                .isInstanceOfSatisfying(ControlException.class, e -> assertThat(e.is(ErrorKind.STALE_LEASE)).isTrue());
    }

    @Test
    void secondReleaseIsStale() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MICROS);
        Held held = held(now, now.plus(Duration.ofMinutes(1)));
        assertThat(store.releaseLease(held.lease().id(), "alice", now).status()).isEqualTo(Lease.RELEASED);
        assertThatThrownBy(() -> store.releaseLease(held.lease().id(), "alice", now.plusSeconds(1)))
                .isInstanceOfSatisfying(ControlException.class, e -> assertThat(e.is(ErrorKind.STALE_LEASE)).isTrue());
    }

    @Test
    void transitionWritesOnce() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MICROS);
        Held held = held(now, now.plus(Duration.ofMinutes(1)));
        StateResult first = store.transitionCommand(held.command().id(), CommandStatus.CANCELLED, "stop", now);
        assertThat(first.duplicate()).isFalse();
        assertThat(first.command().status()).isEqualTo(CommandStatus.CANCELLED);
        assertThat(first.command().updatedAt().toInstant()).isEqualTo(now);
        Instant later = now.plusSeconds(30);
        StateResult second = store.transitionCommand(held.command().id(), CommandStatus.CANCELLED, "stop", later);
        assertThat(second.duplicate()).isTrue();
        assertThat(second.command().updatedAt().toInstant()).isEqualTo(now);
    }

    @Test
    void prepareFreshIsDeliverableAndExpiredIsHandled() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MICROS);
        Held fresh = held(now, now.plus(Duration.ofHours(1)));
        PrepareResult open = store.prepareOutboxCommand(fresh.command().id(), now);
        assertThat(open.handled()).isFalse();
        Held past = held(now, now.minusSeconds(5));
        PrepareResult expired = store.prepareOutboxCommand(past.command().id(), now);
        assertThat(expired.handled()).isTrue();
        assertThat(expired.command().status()).isEqualTo(CommandStatus.EXPIRED);
    }

    @Test
    void unpublishedDeliveryConflictsAndCreatedDoesNot() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MICROS);
        Held held = held(now, now.plus(Duration.ofHours(1)));
        CommandAttempt first = store.createAttempt(held.command().id(), held.session().gatewayId(),
                held.session().generation(), now, now.plus(Duration.ofMinutes(30)));
        assertThat(first.attempt()).isEqualTo(1);
        assertThatThrownBy(() -> store.createAttempt(held.command().id(), held.session().gatewayId(),
                held.session().generation(), now, now.plus(Duration.ofMinutes(30))))
                .isInstanceOfSatisfying(ControlException.class, e -> assertThat(e.is(ErrorKind.CONFLICT)).isTrue());
        long deliveries = store.claimOutbox(20).stream()
                .filter(item -> "command.delivery".equals(item.kind())
                        && held.command().id().equals(item.aggregateId()))
                .count();
        assertThat(deliveries).isEqualTo(1);
    }

    @Test
    void publishedDeliveryRetriesAfterItsWindowAndExpiresWithTheCommand() {
        Instant now = Instant.now().truncatedTo(ChronoUnit.MICROS);
        Held held = held(now, now.plus(Duration.ofHours(2)));
        store.createAttempt(held.command().id(), held.session().gatewayId(), held.session().generation(), now,
                now.plus(Duration.ofHours(1)));
        OutboxItem delivery = store.claimOutbox(20).stream()
                .filter(item -> "command.delivery".equals(item.kind())
                        && held.command().id().equals(item.aggregateId()))
                .findFirst()
                .orElseThrow();
        store.markOutboxPublished(delivery.id(), now);
        assertThat(store.listRetryCandidates(now.plus(Duration.ofMinutes(30)), 10)).isEmpty();
        assertThat(store.resolveAttemptDeadline(held.command().id(), 3, now.plus(Duration.ofMinutes(30))).changed())
                .isFalse();
        List<dev.fleetrelay.core.model.RetryCandidate> due = store.listRetryCandidates(
                now.plus(Duration.ofMinutes(90)), 10);
        assertThat(due).hasSize(1);
        assertThat(due.getFirst().command().status()).isEqualTo(CommandStatus.PENDING_TRANSPORT);
        DeadlineResolution expired = store.resolveAttemptDeadline(held.command().id(), 3, now.plus(Duration.ofHours(3)));
        assertThat(expired.changed()).isTrue();
        assertThat(expired.command().status()).isEqualTo(CommandStatus.EXPIRED);
    }

    @Test
    void claimOutboxReturnsTheRowOnce() {
        Instant now = Instant.now().minusSeconds(5).truncatedTo(ChronoUnit.MICROS);
        Held held = held(now, now.plus(Duration.ofMinutes(1)));
        OutboxItem created = store.claimOutbox(20).stream()
                .filter(item -> "command.created".equals(item.kind())
                        && held.command().id().equals(item.aggregateId()))
                .findFirst()
                .orElseThrow();
        store.markOutboxPublished(created.id(), now);
        assertThatThrownBy(() -> store.markOutboxPublished(created.id(), now))
                .isInstanceOfSatisfying(ControlException.class, e -> assertThat(e.is(ErrorKind.NOT_FOUND)).isTrue());
        assertThat(store.claimOutbox(20)).extracting(OutboxItem::id).doesNotContain(created.id());
    }

    private Held held(Instant now, Instant expiresAt) {
        DeviceSession session = store.registerSession(
                new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        Lease lease = store.acquireLease(session.deviceId(), "alice", Duration.ofHours(1), now);
        Command command = store.createCommand(new CreateCommandRequest("alice", Role.OPERATOR, session.deviceId(),
                lease.id(), UUID.randomUUID().toString(), "PAUSE_TASK", "{}", DeliveryPolicy.REQUIRE_ONLINE, expiresAt),
                now).command();
        return new Held(session, lease, command);
    }

    private record Held(DeviceSession session, Lease lease, Command command) {}
}
