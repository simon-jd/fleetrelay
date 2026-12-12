package dev.fleetrelay.controlapi;

import static dev.fleetrelay.core.model.CommandStatus.CANCELLED;
import static dev.fleetrelay.core.model.CommandStatus.EXPIRED;
import static dev.fleetrelay.core.model.CommandStatus.FAILED;
import static dev.fleetrelay.core.model.CommandStatus.PENDING_TRANSPORT;
import static dev.fleetrelay.core.model.CommandStatus.REJECTED;
import static dev.fleetrelay.core.model.CommandStatus.SUCCEEDED;
import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertThrows;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.DispatchReceipt;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.store.StoreThreads;
import dev.fleetrelay.store.ThreadModel;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

class TerminalRowImmutabilityTest {
    private static final Instant START = Instant.parse("2020-04-05T12:34:56.123456Z");
    private static final List<CommandStatus> TERMINAL = List.of(REJECTED, SUCCEEDED, FAILED, EXPIRED, CANCELLED);

    ThreadModel expectedMode() {
        return ThreadModel.VIRTUAL;
    }

    @BeforeEach
    void checkThreadMode() {
        assertThat(StoreThreads.mode()).isEqualTo(expectedMode());
    }

    private record Seed(Command command, DeviceSession session, CreateCommandRequest request) {
        String id() {
            return command.id();
        }

        Ack ack(CommandStatus status, String detail) {
            return new Ack(id(), session.deviceId(), session.gatewayId(), session.generation(), command.leaseEpoch(),
                    command.deviceSequence(), status, detail);
        }

        DispatchReceipt receipt() {
            return new DispatchReceipt(id(), session.deviceId(), session.gatewayId(), session.generation());
        }

        void attempt(PostgresStore store, Instant time) {
            store.createAttempt(id(), session.gatewayId(), session.generation(), time, time.plusSeconds(8));
        }
    }

    private static Seed create(PostgresStore store, String device, Instant time) {
        var session = store.registerSession(new Device(device, device, "sim", List.of("PAUSE_TASK"), null, null),
                "gw-a", time);
        var lease = store.acquireLease(device, "operator", Duration.ofHours(1), time);
        var request = new CreateCommandRequest("operator", Role.OPERATOR, device, lease.id(), "key-" + device,
                "PAUSE_TASK", "{\"source\":\"" + device + "\"}", DeliveryPolicy.REQUIRE_ONLINE, time.plusSeconds(60));
        var created = store.createCommand(request, time);
        assertThat(created.duplicate()).isFalse();
        assertThat(created.command().status()).isEqualTo(PENDING_TRANSPORT);
        return new Seed(created.command(), session, request);
    }

    // Use a separate connection and keep the JDBC values, including full-precision timestamps and jsonb.
    private static Map<String, Object> snapshot(PostgresFixture pg, String id) {
        var row = pg.jdbc.sql("""
                SELECT command_id, idempotency_key, operator_id, device_id, device_sequence,
                       lease_id, lease_epoch, command_type, payload, delivery_policy, expires_at,
                       status, result_detail, created_at, updated_at
                FROM commands WHERE command_id=?::uuid
                """).param(id).query().singleRow();
        assertThat(row).hasSize(15);
        return row;
    }

    private static void unchanged(PostgresFixture pg, Seed seed, Map<String, Object> before, String operation) {
        assertThat(snapshot(pg, seed.id())).as("%s after %s", before.get("status"), operation).isEqualTo(before);
    }

    private static long attempts(PostgresFixture pg, Seed seed) {
        return pg.jdbc.sql("SELECT count(*) FROM command_attempts WHERE command_id=?::uuid")
                .param(seed.id()).query(Long.class).single();
    }

    private static void needs(ErrorKind kind, Runnable operation) {
        assertThat(assertThrows(ControlException.class, operation::run).kind()).isEqualTo(kind);
    }

    private static void finish(PostgresFixture pg, PostgresStore store, Seed seed, CommandStatus status, Instant time) {
        switch (status) {
            case SUCCEEDED, FAILED -> {
                var early = store.acknowledge(seed.ack(status, "device-" + status), time);
                assertThat(early.duplicate()).isFalse();
                assertThat(early.command().status()).isEqualTo(status);
            }
            case EXPIRED, CANCELLED ->
                    assertThat(store.transitionCommand(seed.id(), status, "terminal-" + status, time).duplicate())
                            .isFalse();
            case REJECTED -> assertThat(pg.jdbc.sql("""
                    UPDATE commands SET status='REJECTED', result_detail='fixture rejection', updated_at=?
                    WHERE command_id=?::uuid AND status='PENDING_TRANSPORT'
                    """).param(java.sql.Timestamp.from(time)).param(seed.id()).update()).isOne();
            default -> throw new AssertionError(status);
        }
    }

    @Test
    void terminalRowsResistControlAndDispatcherWrites() {
        try (var pg = PostgresFixture.open(); var api = PostgresStore.open(pg.dsn);
                var dispatcher = PostgresStore.open(pg.dsn)) {
            for (CommandStatus status : TERMINAL) {
                Instant start = START.plusSeconds(status.ordinal() * 100L);
                Seed seed = create(api, "row-" + status, start);
                seed.attempt(dispatcher, start);
                finish(pg, api, seed, status, start.plusSeconds(1));
                Map<String, Object> before = snapshot(pg, seed.id());
                assertThat(before.get("status")).isEqualTo(status.name());
                Instant later = start.plusSeconds(2);
                for (CommandStatus result : List.of(SUCCEEDED, FAILED)) {
                    Ack ack = seed.ack(result, "different detail");
                    if (result == status) {
                        assertThat(api.acknowledge(ack, later).duplicate()).isTrue();
                    } else {
                        ErrorKind kind = status == SUCCEEDED || status == FAILED
                                ? ErrorKind.ACK_CONFLICT : ErrorKind.INVALID_STATE;
                        needs(kind, () -> api.acknowledge(ack, later));
                    }
                    unchanged(pg, seed, before, "ack " + result);
                }
                if (status == SUCCEEDED || status == FAILED) {
                    assertThat(dispatcher.markDispatched(seed.receipt(), later).duplicate()).isTrue();
                } else {
                    needs(ErrorKind.INVALID_STATE, () -> dispatcher.markDispatched(seed.receipt(), later));
                }
                unchanged(pg, seed, before, "mark dispatched");
                for (CommandStatus target : CommandStatus.values()) {
                    if (target == status) {
                        assertThat(api.transitionCommand(seed.id(), target, "duplicate detail", later).duplicate())
                                .isTrue();
                    } else {
                        needs(ErrorKind.INVALID_STATE, () -> api.transitionCommand(seed.id(), target, "new", later));
                    }
                    unchanged(pg, seed, before, "transition to " + target);
                }

                var duplicate = api.createCommand(seed.request(), later);
                assertThat(duplicate.duplicate()).isTrue();
                assertThat(duplicate.command().id()).isEqualTo(seed.id());
                unchanged(pg, seed, before, "idempotent create");
                needs(ErrorKind.INVALID_STATE, () -> seed.attempt(dispatcher, later));
                assertThat(attempts(pg, seed)).isOne();
                unchanged(pg, seed, before, "create attempt");
                assertThat(dispatcher.prepareOutboxCommand(seed.id(), later).handled()).isTrue();
                unchanged(pg, seed, before, "prepare with attempt");

                var delivery = dispatcher.claimOutbox(200).stream()
                        .filter(item -> item.aggregateId().equals(seed.id()) && item.kind().equals("command.delivery"))
                        .findFirst().orElseThrow();
                unchanged(pg, seed, before, "claim");
                assertThat(dispatcher.deferOutbox(delivery, Duration.ofMillis(1))).isTrue();
                unchanged(pg, seed, before, "defer publication");
                dispatcher.markOutboxPublished(delivery.id(), later);
                unchanged(pg, seed, before, "confirm publication");
                for (Instant scan : List.of(later, start.plusSeconds(20), start.plusSeconds(61))) {
                    assertThat(dispatcher.resolveAttemptDeadline(seed.id(), 1, scan).changed()).isFalse();
                    unchanged(pg, seed, before, "deadline " + scan);
                }
            }
        }
    }

    @Test
    void secondPreparationPastExpiryPreservesTheFirstTerminalDecisionWithoutAnAttempt() {
        try (var pg = PostgresFixture.open(); var api = PostgresStore.open(pg.dsn);
                var dispatcher = PostgresStore.open(pg.dsn)) {
            for (CommandStatus expected : List.of(CANCELLED, EXPIRED)) {
                Seed seed = create(api, "prepare-" + expected, START);
                Instant firstTime = START.plusSeconds(61);
                if (expected == CANCELLED) {
                    api.releaseLease(seed.command().leaseId(), seed.request().operatorId(), START.plusSeconds(1));
                    firstTime = START.plusSeconds(2);
                }
                var first = api.prepareOutboxCommand(seed.id(), firstTime);
                assertThat(first.handled()).isTrue();
                assertThat(first.command().status()).isEqualTo(expected);
                Map<String, Object> before = snapshot(pg, seed.id());
                assertThat(before.get("status")).isEqualTo(expected.name());
                assertThat(attempts(pg, seed)).isZero();

                var repeated = dispatcher.prepareOutboxCommand(seed.id(), START.plusSeconds(120));
                assertThat(repeated.handled()).isTrue();
                assertThat(repeated.command().status()).isEqualTo(expected);
                unchanged(pg, seed, before, "prepare again past command expiry");
                assertThat(attempts(pg, seed)).isZero();
            }
        }
    }

    @Test
    void preparationAndDeadlineSkipTerminalRowsWithNoDeliveryHistory() {
        try (var pg = PostgresFixture.open(); var api = PostgresStore.open(pg.dsn);
                var dispatcher = PostgresStore.open(pg.dsn)) {
            for (CommandStatus status : TERMINAL) {
                Seed seed = create(api, "no-attempt-" + status, START);
                Instant later = START.plusSeconds(1);
                if (status == SUCCEEDED || status == FAILED) {
                    api.transitionCommand(seed.id(), CommandStatus.DISPATCHED, "", later);
                    api.transitionCommand(seed.id(), status, "finished", later.plusSeconds(1));
                } else {
                    finish(pg, api, seed, status, later);
                }
                Map<String, Object> before = snapshot(pg, seed.id());
                assertThat(before.get("status")).isEqualTo(status.name());
                assertThat(attempts(pg, seed)).isZero();
                for (Instant scan : List.of(START.plusSeconds(3), START.plusSeconds(61))) {
                    var prepared = dispatcher.prepareOutboxCommand(seed.id(), scan);
                    assertThat(prepared.handled()).isTrue();
                    assertThat(prepared.command().status()).isEqualTo(status);
                    unchanged(pg, seed, before, "prepare without attempt");
                    assertThat(dispatcher.resolveAttemptDeadline(seed.id(), 1, scan).changed()).isFalse();
                    unchanged(pg, seed, before, "deadline without attempt");
                }
                assertThat(attempts(pg, seed)).isZero();
            }
        }
    }

    @Test
    void expiredPendingCommandRejectsEarlyAcknowledgementWithAValidRoute() {
        try (var pg = PostgresFixture.open(); var store = PostgresStore.open(pg.dsn)) {
            Seed seed = create(store, "expired-early", START);
            seed.attempt(store, START);
            Map<String, Object> before = snapshot(pg, seed.id());
            for (CommandStatus result : List.of(SUCCEEDED, FAILED)) {
                needs(ErrorKind.EXPIRED, () -> store.acknowledge(seed.ack(result, "expired"), START.plusSeconds(61)));
                unchanged(pg, seed, before, "expired early ack " + result);
            }
        }
    }

    @Test
    void snapshotSeesAMicrosecondChangeToUpdatedAtAlone() {
        try (var pg = PostgresFixture.open(); var store = PostgresStore.open(pg.dsn)) {
            Seed seed = create(store, "precision", START);
            finish(pg, store, seed, CANCELLED, START.plusSeconds(1));
            Map<String, Object> before = snapshot(pg, seed.id());
            assertThat(pg.jdbc.sql("UPDATE commands SET updated_at=updated_at+interval '1 microsecond' "
                    + "WHERE command_id=?::uuid").param(seed.id()).update()).isOne();
            Map<String, Object> after = snapshot(pg, seed.id());
            assertThat(after.get("updated_at")).isNotEqualTo(before.get("updated_at"));
            for (String column : before.keySet()) {
                if (!column.equals("updated_at")) {
                    assertThat(after.get(column)).as(column).isEqualTo(before.get(column));
                }
            }
            assertThat(after).isNotEqualTo(before);
        }
    }
}
