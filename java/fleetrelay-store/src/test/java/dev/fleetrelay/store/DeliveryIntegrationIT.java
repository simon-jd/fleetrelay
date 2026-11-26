package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.assertj.core.api.Assertions.fail;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.json.GoTime;
import dev.fleetrelay.core.model.Ack;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CommandAttempt;
import dev.fleetrelay.core.model.CommandStatus;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.Delivery;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.OutboxItem;
import dev.fleetrelay.core.model.RetryCandidate;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

/** Port of {@code internal/control/postgres/delivery_integration_test.go}, test for test. */
class DeliveryIntegrationIT {

    private PostgresTestSupport pg;

    @AfterEach
    void cleanup() {
        if (pg != null) {
            pg.close();
        }
    }

    /** Go helper {@code delivery}: the recoverable command.delivery intent for {@code id} among due outbox rows. */
    static OutboxItem delivery(PostgresStore db, String id) {
        for (OutboxItem item : db.claimOutbox(100)) {
            if ("command.delivery".equals(item.kind()) && id.equals(item.aggregateId())) {
                return item;
            }
        }
        return fail("no recoverable delivery intent");
    }

    private record Counts(long attempts, long intents, long pendingCreated) {}

    private Counts counts() {
        return pg.pool.sql("SELECT (SELECT count(*) FROM command_attempts),\n"
                        + "(SELECT count(*) FROM outbox WHERE kind='command.delivery'),\n"
                        + "(SELECT count(*) FROM outbox WHERE kind='command.created' AND published_at IS NULL)")
                .query((rs, n) -> new Counts(rs.getLong(1), rs.getLong(2), rs.getLong(3))).single();
    }

    @Test
    void testAttemptAndDeliveryCommitTogether() {
        pg = PostgresTestSupport.create();
        PostgresStore db = pg.store;
        Instant now = Instant.now();
        PostgresTestSupport.Fixture f = PostgresTestSupport.command(db, now);
        Command c = f.command();
        // Fail at the delivery insert, after the attempt insert: both must roll back.
        pg.exec("CREATE FUNCTION reject_delivery() RETURNS trigger LANGUAGE plpgsql AS $$\n"
                + "BEGIN IF NEW.kind='command.delivery' THEN RAISE EXCEPTION 'injected delivery insert failure'; "
                + "END IF; RETURN NEW; END $$;\n"
                + "CREATE TRIGGER reject_delivery BEFORE INSERT ON outbox FOR EACH ROW EXECUTE FUNCTION reject_delivery()");
        assertThatThrownBy(() -> db.createAttempt(c.id(), "gw-a", f.session().generation(), now, now.plusSeconds(3)))
                .as("attempt committed without its delivery intent")
                .hasMessageContaining("injected delivery insert failure");
        assertThat(counts()).as("rollback").isEqualTo(new Counts(0, 0, 1));
        pg.exec("DROP TRIGGER reject_delivery ON outbox");
        db.createAttempt(c.id(), "gw-a", f.session().generation(), now, now.plusSeconds(3));
        OutboxItem item = delivery(db, c.id());
        Delivery d = GoJson.read(item.payload(), Delivery.class);
        assertThat(d.command().id()).isEqualTo(c.id());
        assertThat(d.attempt().attempt()).isEqualTo(1);
        assertThat(d.attempt().targetSessionGeneration()).isEqualTo(f.session().generation());
    }

    @Test
    void testUnpublishedAttemptSurvivesReopenWithoutBudgetConsumption() {
        pg = PostgresTestSupport.create();
        PostgresStore db = pg.store;
        Instant now = Instant.now();
        PostgresTestSupport.Fixture f = PostgresTestSupport.command(db, now);
        Command c = f.command();
        long gen = f.session().generation();
        db.createAttempt(c.id(), "gw-a", gen, now, now.plusSeconds(3));
        OutboxItem item = delivery(db, c.id());
        db.close();
        try (PostgresStore reopened = PostgresStore.open(pg.dsn)) {
            OutboxItem got = delivery(reopened, c.id());
            assertThat(got.id()).as("reopen changed delivery identity").isEqualTo(item.id());
            assertThat(got.payload()).as("reopen changed envelope").isEqualTo(item.payload());
            for (int i = 0; i < 5; i++) {
                Instant later = now.plusSeconds(10 + i);
                assertThatThrownBy(() -> reopened.createAttempt(c.id(), "gw-a", gen, later, later.plusSeconds(3)))
                        .as("unpublished attempt allowed another attempt")
                        .satisfies(e -> assertThat(ControlException.is(e, ErrorKind.CONFLICT)).isTrue());
                assertThat(reopened.listRetryCandidates(later, 64)).as("unpublished attempt entered retry scan")
                        .isEmpty();
            }
            var prepared = reopened.prepareOutboxCommand(c.id(), now.plusSeconds(15));
            assertThat(prepared.handled()).as("replayed command.created was not consumed").isTrue();
            Instant confirmed = now.plusSeconds(20);
            reopened.markOutboxPublished(item.id(), confirmed);
            assertThatThrownBy(() -> reopened.markOutboxPublished(item.id(), confirmed.plusSeconds(1)))
                    .as("duplicate confirmation changed deadline")
                    .satisfies(e -> assertThat(ControlException.is(e, ErrorKind.NOT_FOUND)).isTrue());
            assertThat(reopened.listRetryCandidates(confirmed.plusSeconds(2), 64)).as("ACK window").hasSize(0);
            assertThat(reopened.listRetryCandidates(confirmed.plusSeconds(3), 64)).as("ACK window").hasSize(1);
            reopened.createAttempt(c.id(), "gw-a", gen, confirmed.plusSeconds(3), confirmed.plusSeconds(6));
            // Attempt 2 was created at a synthetic future instant; inspect the persisted intent directly.
            String nextId = pg.pool.sql("SELECT outbox_id FROM outbox WHERE aggregate_id=? AND kind='command.delivery' "
                    + "AND published_at IS NULL").param(c.id()).query(String.class).single();
            assertThat(nextId).as("new device attempt reused old delivery ID").isNotEqualTo(item.id());
        }
    }

    @Test
    void testConcurrentAttemptCreatorsHaveOneDurableIntent() throws Exception {
        pg = PostgresTestSupport.create();
        PostgresStore db = pg.store;
        Instant now = Instant.now();
        PostgresTestSupport.Fixture f = PostgresTestSupport.command(db, now);
        Command c = f.command();
        AtomicInteger wins = new AtomicInteger();
        CountDownLatch start = new CountDownLatch(1);
        try (ExecutorService pool = Executors.newVirtualThreadPerTaskExecutor()) {
            for (int i = 0; i < 16; i++) {
                pool.submit(() -> {
                    start.await();
                    try {
                        db.createAttempt(c.id(), "gw-a", f.session().generation(), now, now.plusSeconds(3));
                        wins.incrementAndGet();
                    } catch (RuntimeException e) {
                        // a loser: CONFLICT or a serialization failure, as in Go
                    }
                    return null;
                });
            }
            start.countDown();
            pool.shutdown();
            assertThat(pool.awaitTermination(60, TimeUnit.SECONDS)).isTrue();
        }
        assertThat(wins.get()).as("wins").isEqualTo(1);
        assertThat(counts()).isEqualTo(new Counts(1, 1, 0));
    }

    @ParameterizedTest(name = "{0}")
    @ValueSource(strings = {"session_replacement", "lease_release", "command_expiry", "terminal_ack"})
    void testDeliveryFencesAndExpiry(String scenario) {
        pg = PostgresTestSupport.create();
        PostgresStore db = pg.store;
        Instant now = Instant.now();
        PostgresTestSupport.Fixture f = PostgresTestSupport.command(db, now);
        Command c = f.command();
        long gen = f.session().generation();
        CommandAttempt a = db.createAttempt(c.id(), "gw-a", gen, now, now.plusSeconds(3));
        Delivery d = new Delivery(c, a);
        assertThat(db.deliveryCurrent(d, now)).as("valid delivery").isTrue();
        switch (scenario) {
            case "session_replacement" -> db.registerSession(new Device(c.deviceId(), "", "sim", null, null, null),
                    "gw-b", now);
            case "lease_release" -> db.releaseLease(c.leaseId(), "alice", now);
            case "command_expiry" -> {
                now = c.expiresAt().toInstant().plusSeconds(1);
                List<RetryCandidate> rows = db.listRetryCandidates(now, 64);
                assertThat(rows).as("unpublished expiry was hidden").hasSize(1);
                var expired = db.resolveAttemptDeadline(c.id(), 3, now);
                assertThat(expired.changed() && expired.command().status() == CommandStatus.EXPIRED)
                        .as("command did not expire").isTrue();
            }
            case "terminal_ack" -> db.acknowledge(new Ack(c.id(), c.deviceId(), "gw-a", gen, c.leaseEpoch(),
                    c.deviceSequence(), CommandStatus.SUCCEEDED, ""), now);
            default -> throw new IllegalArgumentException(scenario);
        }
        assertThat(db.deliveryCurrent(d, now)).as("obsolete delivery accepted").isFalse();
    }

    /** The create response and the outbox keep the request offset; a PostgreSQL re-read is UTC, like pgx. */
    @Test
    void expiresAtEchoesTheRequestOffsetUntilPostgresRereadsIt() {
        pg = PostgresTestSupport.create();
        PostgresStore db = pg.store;
        Instant now = Instant.parse("2026-08-31T20:00:00Z");
        DeviceSession sess = db.registerSession(
                new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        var lease = db.acquireLease(sess.deviceId(), "alice", Duration.ofHours(1), now);
        GoTime.Value exp = GoTime.parse("2030-01-01T12:00:00.5+02:00");
        var created = db.createCommand(new CreateCommandRequest("alice", Role.OPERATOR, sess.deviceId(), lease.id(),
                "off-1", "PAUSE_TASK", "{}", DeliveryPolicy.REQUIRE_ONLINE, now).withExpiresAt(exp), now);
        assertThat(created.duplicate()).isFalse();
        assertThat(GoTime.format(created.command().expiresAt())).isEqualTo("2030-01-01T12:00:00.5+02:00");
        assertThat(GoJson.write(created.command())).contains("\"expires_at\":\"2030-01-01T12:00:00.5+02:00\"");
        String outbox = pg.pool.sql("SELECT payload FROM outbox WHERE aggregate_id=? AND kind='command.created'")
                .param(created.command().id()).query(String.class).single();
        assertThat(outbox).contains("2030-01-01T12:00:00.5+02:00");
        assertThat(GoTime.format(db.getCommand(created.command().id()).expiresAt()))
                .isEqualTo("2030-01-01T10:00:00.5Z");
    }
}
