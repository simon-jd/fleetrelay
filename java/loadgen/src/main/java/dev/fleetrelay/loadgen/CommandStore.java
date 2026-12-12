package dev.fleetrelay.loadgen;

import dev.fleetrelay.store.PgUrl;
import java.sql.Array;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Instant;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.UUID;

/**
 * Post-run read of {@code commands.created_at} and {@code commands.updated_at}. Both columns are the timestamps
 * control-api stored from its own clock ({@code ControlService.java:95} on create, {@code ControlService.java:143}
 * on acknowledge). The read converts the stored {@code timestamptz} with {@code EXTRACT(EPOCH)*1000000} as
 * microseconds. It does not use PostgreSQL {@code now()} as a latency clock.
 *
 * <p>Lease extension is the frozen statement in {@code scripts/verify-docker-lab.py:110}. That statement's
 * {@code now()} only moves the lease deadline; it is not a measurement.
 */
final class CommandStore implements AutoCloseable {

    /** {@code scripts/verify-docker-lab.py:110}, with the lease id bound after {@code UUID} validation. */
    static final String EXTEND_LEASE_SQL =
            "UPDATE control_leases SET expires_at=now()+interval '1 hour' WHERE lease_id='%s'";

    record Row(String id, String status, Instant createdAt, Instant updatedAt) {}

    private final Connection connection;

    private CommandStore(Connection connection) {
        this.connection = connection;
    }

    static CommandStore open(String databaseUrl) {
        try {
            PgUrl pg = PgUrl.parse(databaseUrl);
            Connection connection = DriverManager.getConnection(pg.jdbcUrl(), pg.properties());
            connection.setAutoCommit(true);
            try (Statement statement = connection.createStatement()) {
                statement.execute("SET statement_timeout = '10s'");
            }
            return new CommandStore(connection);
        } catch (SQLException e) {
            throw new IllegalStateException("cannot open database", e);
        }
    }

    void extendLease(String leaseId) {
        UUID uuid = UUID.fromString(leaseId);
        String sql = EXTEND_LEASE_SQL.formatted(uuid);
        try (Statement statement = connection.createStatement()) {
            int updated = statement.executeUpdate(sql);
            if (updated != 1) {
                throw new IllegalStateException("lease extension updated " + updated + " rows");
            }
        } catch (SQLException e) {
            throw new IllegalStateException("lease extension failed", e);
        }
    }

    /** Outbox rows not yet published. A setup read only: the run waits for 0 before {@code t0}. */
    static final String OUTBOX_PENDING_SQL = "SELECT count(*) FROM outbox WHERE published_at IS NULL";

    long outboxPending() {
        try (Statement statement = connection.createStatement();
                ResultSet rows = statement.executeQuery(OUTBOX_PENDING_SQL)) {
            rows.next();
            return rows.getLong(1);
        } catch (SQLException e) {
            throw new IllegalStateException("outbox read failed", e);
        }
    }

    /**
     * PostgreSQL's cumulative counters for this schema as one JSON object: transactions and tuples of the database,
     * scans and row changes per table, scans per index.
     */
    static final String COUNTERS_SQL = """
            SELECT json_build_object(
                'database', (SELECT row_to_json(d) FROM (SELECT xact_commit, xact_rollback, tup_returned, tup_fetched,
                    blks_hit, blks_read FROM pg_stat_database WHERE datname = current_database()) d),
                'tables', (SELECT json_object_agg(relname, json_build_object('seq_scan', seq_scan, 'idx_scan', idx_scan,
                    'n_tup_ins', n_tup_ins, 'n_tup_upd', n_tup_upd))
                    FROM pg_stat_user_tables WHERE schemaname = current_schema()),
                'indexes', (SELECT json_object_agg(indexrelname, idx_scan)
                    FROM pg_stat_user_indexes WHERE schemaname = current_schema()))::text""";

    String databaseCounters() {
        try (Statement statement = connection.createStatement();
                ResultSet rows = statement.executeQuery(COUNTERS_SQL)) {
            rows.next();
            return rows.getString(1);
        } catch (SQLException e) {
            throw new IllegalStateException("counter read failed", e);
        }
    }

    Row readOne(String commandId) {
        List<Row> rows = read(List.of(commandId));
        return rows.isEmpty() ? null : rows.get(0);
    }

    List<Row> read(Collection<String> commandIds) {
        if (commandIds.isEmpty()) {
            return List.of();
        }
        UUID[] uuids = new UUID[commandIds.size()];
        int n = 0;
        for (String id : commandIds) {
            uuids[n++] = UUID.fromString(id);
        }
        String sql = "SELECT command_id::text, status,"
                + " (EXTRACT(EPOCH FROM created_at) * 1000000)::bigint,"
                + " (EXTRACT(EPOCH FROM updated_at) * 1000000)::bigint"
                + " FROM commands WHERE command_id = ANY (?)";
        try (PreparedStatement statement = connection.prepareStatement(sql)) {
            Array array = connection.createArrayOf("uuid", uuids);
            statement.setArray(1, array);
            try (ResultSet rs = statement.executeQuery()) {
                List<Row> rows = new ArrayList<>();
                while (rs.next()) {
                    rows.add(new Row(rs.getString(1), rs.getString(2), instant(rs, 3), instant(rs, 4)));
                }
                return rows;
            } finally {
                array.free();
            }
        } catch (SQLException e) {
            throw new IllegalStateException("command read failed", e);
        }
    }

    private static Instant instant(ResultSet rs, int column) throws SQLException {
        long micros = rs.getLong(column);
        if (rs.wasNull()) {
            return null;
        }
        return Instant.EPOCH.plus(micros, ChronoUnit.MICROS);
    }

    @Override
    public void close() {
        try {
            connection.close();
        } catch (SQLException e) {
            throw new IllegalStateException("cannot close database", e);
        }
    }
}
