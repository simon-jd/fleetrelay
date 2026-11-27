package dev.fleetrelay.dispatcher;

import dev.fleetrelay.store.PgUrl;
import dev.fleetrelay.store.PostgresStore;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.ResultSet;
import java.sql.ResultSetMetaData;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import org.springframework.jdbc.core.simple.JdbcClient;

/**
 * A database of its own, so an advisory lock taken here is not the lock on the shared fixture database. Migrations are
 * the repository {@code *.up.sql} files with the pgcrypto line removed.
 */
final class PrivateDb implements AutoCloseable {

    static final String[] TABLES = {
        "devices", "device_sessions", "control_leases", "device_counters", "commands", "command_attempts",
        "event_cursor", "domain_events", "audit_records", "outbox"
    };

    private static final String[] DELETE_ORDER = {
        "outbox", "audit_records", "domain_events", "command_attempts", "commands", "control_leases",
        "device_sessions", "device_counters", "devices", "event_cursor"
    };

    static final Set<String> IGNORED_COLUMNS = Set.of(
            "published_at", "next_publish_at", "created_at", "attempt_deadline", "routed_at", "updated_at",
            "occurred_at", "projected_at");

    final String name;
    final String dsn;
    final PostgresStore store;
    final JdbcClient jdbc;
    private final PgUrl admin;

    private PrivateDb(String name, String dsn, PostgresStore store, PgUrl admin) {
        this.name = name;
        this.dsn = dsn;
        this.store = store;
        this.jdbc = JdbcClient.create(store.dataSource());
        this.admin = admin;
    }

    static PrivateDb open() {
        PostgresFixture fixture = PostgresFixture.open();
        try {
            return create(fixture.dsn);
        } finally {
            fixture.close();
        }
    }

    private static PrivateDb create(String fixtureDsn) {
        String name = "frj_p24_" + UUID.randomUUID().toString().replace("-", "").substring(0, 12);
        PgUrl admin = PgUrl.parse(fixtureDsn);
        try (Connection conn = DriverManager.getConnection(admin.jdbcUrl(), admin.properties());
                Statement st = conn.createStatement()) {
            conn.setAutoCommit(true);
            st.execute("CREATE DATABASE " + name);
        } catch (SQLException e) {
            throw new IllegalStateException("CREATE DATABASE " + name, e);
        }
        String dsn = databaseDsn(fixtureDsn, name);
        applyMigrations(dsn);
        try {
            return new PrivateDb(name, dsn, PostgresStore.open(dsn), admin);
        } catch (RuntimeException e) {
            dropQuietly(admin, name);
            throw e;
        }
    }

    /** Copies every dispatcher table from {@code src} into this database. */
    void copyFrom(PrivateDb src) {
        try (Connection in = src.store.dataSource().getConnection();
                Connection out = store.dataSource().getConnection()) {
            out.setAutoCommit(false);
            boolean replica = true;
            try (Statement st = out.createStatement()) {
                try {
                    st.execute("SET session_replication_role = replica");
                } catch (SQLException e) {
                    replica = false;
                }
                if (replica) {
                    st.execute("TRUNCATE TABLE " + String.join(", ", TABLES) + " RESTART IDENTITY CASCADE");
                } else {
                    for (String table : DELETE_ORDER) {
                        st.execute("DELETE FROM " + table);
                    }
                }
            }
            for (String table : replica ? TABLES : reversed(DELETE_ORDER)) {
                copyTable(in, out, table);
            }
            if (replica) {
                try (Statement st = out.createStatement()) {
                    st.execute("SET session_replication_role = DEFAULT");
                }
            }
            out.commit();
        } catch (SQLException e) {
            throw new IllegalStateException("copy into " + name, e);
        }
    }

    /** Non-timestamp columns, ordered, so two runs can be compared after publication. */
    String snapshot() {
        StringBuilder sb = new StringBuilder();
        for (String table : TABLES) {
            List<String> cols = new ArrayList<>();
            for (String[] column : columns(table)) {
                if (!IGNORED_COLUMNS.contains(column[0]) && !isTimestamp(column[1])) {
                    cols.add(column[0]);
                }
            }
            sb.append(table).append('\n');
            if (cols.isEmpty()) {
                continue;
            }
            String sql = "SELECT " + String.join(",", cols) + " FROM " + table + " ORDER BY 1";
            jdbc.sql(sql).query((rs, n) -> {
                for (int i = 1; i <= cols.size(); i++) {
                    if (i > 1) {
                        sb.append('|');
                    }
                    sb.append(rs.getString(i));
                }
                sb.append('\n');
                return null;
            }).list();
        }
        return sb.toString();
    }

    long unpublished() {
        return jdbc.sql("SELECT count(*) FROM outbox WHERE published_at IS NULL").query(Long.class).single();
    }

    @Override
    public void close() {
        try {
            store.close();
        } finally {
            dropQuietly(admin, name);
        }
    }

    private List<String[]> columns(String table) {
        return jdbc.sql("SELECT column_name, data_type FROM information_schema.columns "
                + "WHERE table_schema='public' AND table_name=? ORDER BY ordinal_position")
                .param(table)
                .query((rs, n) -> new String[] {rs.getString(1), rs.getString(2)})
                .list();
    }

    private static boolean isTimestamp(String dataType) {
        return dataType != null && dataType.startsWith("timestamp");
    }

    private static void copyTable(Connection in, Connection out, String table) throws SQLException {
        try (Statement st = in.createStatement(); ResultSet rs = st.executeQuery("SELECT * FROM " + table)) {
            ResultSetMetaData md = rs.getMetaData();
            int n = md.getColumnCount();
            StringBuilder cols = new StringBuilder();
            StringBuilder qs = new StringBuilder();
            for (int i = 1; i <= n; i++) {
                if (i > 1) {
                    cols.append(',');
                    qs.append(',');
                }
                cols.append(md.getColumnName(i));
                qs.append('?');
            }
            try (PreparedStatement ps = out.prepareStatement(
                    "INSERT INTO " + table + " (" + cols + ") VALUES (" + qs + ")")) {
                while (rs.next()) {
                    for (int i = 1; i <= n; i++) {
                        ps.setObject(i, rs.getObject(i));
                    }
                    ps.addBatch();
                }
                ps.executeBatch();
            }
        }
    }

    private static String[] reversed(String[] order) {
        String[] out = order.clone();
        for (int i = 0; i < out.length / 2; i++) {
            String tmp = out[i];
            out[i] = out[out.length - 1 - i];
            out[out.length - 1 - i] = tmp;
        }
        return out;
    }

    private static void applyMigrations(String dsn) {
        PgUrl url = PgUrl.parse(dsn);
        try (Connection conn = DriverManager.getConnection(url.jdbcUrl(), url.properties());
                Statement st = conn.createStatement()) {
            conn.setAutoCommit(true);
            for (Path file : upMigrations(PostgresFixture.migrationsDir())) {
                st.execute(PostgresFixture.read(file).replaceFirst("CREATE EXTENSION IF NOT EXISTS pgcrypto;", ""));
            }
        } catch (Exception e) {
            throw new IllegalStateException("migrate " + dsn, e);
        }
    }

    private static List<Path> upMigrations(Path dir) throws IOException {
        try (var listed = Files.list(dir)) {
            return listed.filter(p -> p.getFileName().toString().endsWith(".up.sql")).sorted().toList();
        }
    }

    private static String databaseDsn(String fixtureDsn, String database) {
        int query = fixtureDsn.indexOf('?');
        String before = query < 0 ? fixtureDsn : fixtureDsn.substring(0, query);
        int slash = before.lastIndexOf('/');
        String ssl = "sslmode=disable";
        if (query >= 0 && fixtureDsn.substring(query).contains("sslmode=")) {
            for (String part : fixtureDsn.substring(query + 1).split("&")) {
                if (part.startsWith("sslmode=")) {
                    ssl = part;
                }
            }
        }
        return before.substring(0, slash + 1) + database + "?" + ssl;
    }

    private static void dropQuietly(PgUrl admin, String name) {
        try (Connection conn = DriverManager.getConnection(admin.jdbcUrl(), admin.properties());
                Statement st = conn.createStatement()) {
            conn.setAutoCommit(true);
            st.execute("DROP DATABASE IF EXISTS " + name + " WITH (FORCE)");
        } catch (SQLException ignored) {
            // The test failure is more useful than a second drop error.
        }
    }
}
