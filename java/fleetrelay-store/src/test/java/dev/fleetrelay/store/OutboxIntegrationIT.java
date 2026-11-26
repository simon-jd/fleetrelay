package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.ControlException;
import dev.fleetrelay.core.ErrorKind;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.OutboxItem;
import java.time.Duration;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.temporal.ChronoUnit;
import java.util.List;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/** Port of {@code internal/control/postgres/outbox_integration_test.go}, test for test. */
class OutboxIntegrationIT {

    private PostgresTestSupport pg;

    @AfterEach
    void cleanup() {
        if (pg != null) {
            pg.close();
        }
    }

    private Instant nextPublishAt(String id) {
        return pg.pool.sql("SELECT next_publish_at FROM outbox WHERE outbox_id=?").param(id)
                .query(OffsetDateTime.class).single().toInstant();
    }

    @Test
    void testOutboxRetrySurvivesReopenAndRejectsStaleFailure() {
        pg = PostgresTestSupport.create();
        PostgresStore db = pg.store;
        Instant now = Instant.now();
        PostgresTestSupport.Fixture f = PostgresTestSupport.command(db, now);
        Command c = f.command();
        long gen = f.session().generation();
        db.createAttempt(c.id(), "gw-a", gen, now, now.plusSeconds(3));
        OutboxItem item = DeliveryIntegrationIT.delivery(db, c.id());
        assertThat(db.deferOutbox(item, Duration.ofSeconds(30))).as("defer").isTrue();
        Instant due = nextPublishAt(item.id());
        int failures = pg.pool.sql("SELECT publication_failures FROM outbox WHERE outbox_id=?").param(item.id())
                .query(Integer.class).single();
        assertThat(failures).as("retry not persisted").isEqualTo(1);
        assertThat(due).as("retry not persisted").isAfter(now.plusSeconds(29));
        db.close();
        try (PostgresStore reopened = PostgresStore.open(pg.dsn)) {
            assertThat(reopened.deferOutbox(item, Duration.ofSeconds(1))).as("stale failure rescheduled").isFalse();
            assertThat(nextPublishAt(item.id())).as("stale batch changed persisted retry deadline").isEqualTo(due);
            for (OutboxItem row : reopened.claimOutbox(100)) {
                assertThat(row.id()).as("retry polled before due").isNotEqualTo(item.id());
            }
            // Transport backoff must preserve the device retry budget even after the unconfirmed ACK deadline.
            assertThatThrownBy(() -> reopened.createAttempt(c.id(), "gw-a", gen, now.plusSeconds(5), now.plusSeconds(8)))
                    .as("extra device attempt")
                    .satisfies(e -> assertThat(ControlException.is(e, ErrorKind.CONFLICT)).isTrue());
            // Make this one row eligible without sleeping or changing command time.
            pg.pool.sql("UPDATE outbox SET next_publish_at=now()-interval '1 second' WHERE outbox_id=?")
                    .param(item.id()).update();
            OutboxItem retry = DeliveryIntegrationIT.delivery(reopened, c.id());
            assertThat(retry.id()).isEqualTo(item.id());
            assertThat(retry.payload()).isEqualTo(item.payload());
            assertThat(retry.publicationFailures()).isEqualTo(1);
            reopened.markOutboxPublished(item.id(), now.plusSeconds(10));
            assertThat(reopened.deferOutbox(retry, Duration.ofSeconds(1))).as("handled row revived").isFalse();
            long attempts = pg.pool.sql("SELECT count(*) FROM command_attempts WHERE command_id=?").param(c.id())
                    .query(Long.class).single();
            Instant deadline = pg.pool.sql("SELECT max(attempt_deadline) FROM command_attempts WHERE command_id=?")
                    .param(c.id()).query(OffsetDateTime.class).single().toInstant();
            assertThat(attempts).as("ACK budget").isEqualTo(1);
            assertThat(deadline).as("ACK deadline").isEqualTo(now.plusSeconds(13).truncatedTo(ChronoUnit.MICROS));
        }
    }

    @Test
    void testOutboxRetryMigrationPreservesExistingRows() {
        pg = PostgresTestSupport.create();
        apply("000002_outbox_retry.down.sql");
        pg.exec("INSERT INTO outbox(aggregate_id,kind,payload,business_key,created_at,published_at)\n"
                + "VALUES('old-pending','lease.changed','{}','old-pending','2026-01-01',NULL),\n"
                + "('old-handled','lease.changed','{}','old-handled','2026-01-02','2026-01-03')");
        apply("000002_outbox_retry.up.sql");
        List<Long> got = pg.pool.sql("SELECT count(*), count(*) FILTER (WHERE next_publish_at=created_at AND "
                        + "publication_failures=0),count(*) FILTER (WHERE published_at IS NOT NULL) FROM outbox")
                .query((rs, n) -> List.of(rs.getLong(1), rs.getLong(2), rs.getLong(3))).single();
        assertThat(got).as("migration lost state").containsExactly(2L, 2L, 1L);
        apply("000002_outbox_retry.down.sql");
        List<Long> after = pg.pool.sql("SELECT count(*),count(*) FILTER (WHERE published_at IS NOT NULL) FROM outbox")
                .query((rs, n) -> List.of(rs.getLong(1), rs.getLong(2))).single();
        assertThat(after).as("down migration lost outbox rows/markers").containsExactly(2L, 1L);
        apply("000002_outbox_retry.up.sql");
    }

    private void apply(String name) {
        pg.exec(PostgresTestSupport.read(PostgresTestSupport.migrationsDir().resolve(name)));
    }

    @Test
    void testOutboxDeferralCancellationAndBounds() {
        pg = PostgresTestSupport.create();
        PostgresStore db = pg.store;
        pg.exec("INSERT INTO outbox(aggregate_id,kind,payload,business_key) VALUES('test','lease.changed','{}','test')");
        List<OutboxItem> rows = db.claimOutbox(1);
        assertThat(rows).as("fixture").hasSize(1);
        for (Duration delay : List.of(Duration.ZERO, Duration.ofSeconds(-1), Duration.ofSeconds(31))) {
            assertThatThrownBy(() -> db.deferOutbox(rows.get(0), delay))
                    .as("unbounded delay accepted: %s", delay)
                    .satisfies(e -> assertThat(ControlException.is(e, ErrorKind.INVALID)).isTrue());
        }
        // A cancelled Go context is an interrupted thread in the Java port.
        Thread.currentThread().interrupt();
        try {
            assertThatThrownBy(() -> db.deferOutbox(rows.get(0), Duration.ofSeconds(1)))
                    .as("cancelled deferral mutated state")
                    .isInstanceOf(OperationCancelledException.class);
        } finally {
            Thread.interrupted();
        }
        OutboxStats stats = db.outboxStats();
        assertThat(stats.pending()).as("invalid delay mutated state").isEqualTo(1);
        assertThat(stats.retryWaiting()).as("invalid delay mutated state").isEqualTo(0);
    }
}
