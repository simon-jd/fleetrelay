package dev.fleetrelay.store;

import static org.junit.jupiter.api.Assertions.fail;

import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.Role;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.List;
import java.util.Properties;
import java.util.UUID;
import java.util.stream.Stream;
import org.junit.jupiter.api.Assumptions;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.postgresql.PostgreSQLContainer;

/**
 * Port of {@code internal/testutil/postgres.go}: one shared PostgreSQL 17.6 container, an isolated
 * {@code test_xxxxxxxx} schema per test with the real {@code migrations/*.up.sql} applied (minus the pgcrypto
 * extension), a store opened from a {@code postgres://} URL carrying {@code search_path}, and a separate "pool" for
 * direct SQL. Skips without Docker unless {@code FLEETRELAY_REQUIRE_INTEGRATION=1}.
 */
final class PostgresTestSupport implements AutoCloseable {

    private static PostgreSQLContainer container;

    final PostgresStore store;
    final JdbcClient pool;
    final String dsn;
    final String schema;
    private final DriverManagerDataSource poolSource;
    private final DriverManagerDataSource admin;

    private PostgresTestSupport(PostgresStore store, DriverManagerDataSource poolSource, String dsn, String schema,
            DriverManagerDataSource admin) {
        this.store = store;
        this.poolSource = poolSource;
        this.pool = JdbcClient.create(poolSource);
        this.dsn = dsn;
        this.schema = schema;
        this.admin = admin;
    }

    static synchronized PostgreSQLContainer container() {
        if (container == null) {
            boolean docker;
            try {
                docker = DockerClientFactory.instance().isDockerAvailable();
            } catch (RuntimeException e) {
                docker = false;
            }
            if (!docker) {
                if ("1".equals(System.getenv("FLEETRELAY_REQUIRE_INTEGRATION"))) {
                    fail("Docker is required for PostgreSQL integration tests");
                }
                Assumptions.abort("integration test requires Docker");
            }
            PostgreSQLContainer c = new PostgreSQLContainer("postgres:17.6-alpine");
            c.start();
            Runtime.getRuntime().addShutdownHook(new Thread(c::stop));
            container = c;
        }
        return container;
    }

    static Path migrationsDir() {
        String dir = System.getProperty("fleetrelay.migrations.dir");
        Path p = dir != null ? Path.of(dir) : Path.of("../../migrations");
        return p.toAbsolutePath().normalize();
    }

    static PostgresTestSupport create() {
        PostgreSQLContainer c = container();
        DriverManagerDataSource admin = dataSource(c.getJdbcUrl(), c, null);
        String schema = "test_" + UUID.randomUUID().toString().substring(0, 8);
        JdbcClient.create(admin).sql("CREATE SCHEMA \"" + schema + "\"").update();
        String dsn = "postgres://" + c.getUsername() + ":" + c.getPassword() + "@" + c.getHost() + ":"
                + c.getMappedPort(5432) + "/" + c.getDatabaseName() + "?sslmode=disable&search_path=" + schema;
        DriverManagerDataSource poolSource = dataSource(c.getJdbcUrl(), c, schema);
        List<Path> files;
        try (Stream<Path> s = Files.list(migrationsDir())) {
            files = s.filter(p -> p.getFileName().toString().endsWith(".up.sql")).sorted().toList();
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
        if (files.isEmpty()) {
            fail("no migrations found in " + migrationsDir());
        }
        for (Path f : files) {
            // PostgreSQL 17 provides gen_random_uuid in core; avoid a database-global extension.
            String ddl = read(f).replaceFirst("CREATE EXTENSION IF NOT EXISTS pgcrypto;", "");
            execScript(poolSource, ddl);
        }
        PostgresStore store = PostgresStore.open(dsn);
        return new PostgresTestSupport(store, poolSource, dsn, schema, admin);
    }

    private static DriverManagerDataSource dataSource(String jdbcUrl, PostgreSQLContainer c, String schema) {
        DriverManagerDataSource ds = new DriverManagerDataSource(jdbcUrl, c.getUsername(), c.getPassword());
        Properties props = new Properties();
        props.setProperty("stringtype", "unspecified");
        if (schema != null) {
            props.setProperty("currentSchema", schema);
        }
        ds.setConnectionProperties(props);
        return ds;
    }

    static String read(Path f) {
        try {
            return Files.readString(f);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    /** {@code pool.Exec} of a multi-statement script (simple query protocol). */
    void exec(String sql) {
        execScript(poolSource, sql);
    }

    private static void execScript(DriverManagerDataSource ds, String sql) {
        try (Connection conn = ds.getConnection(); Statement st = conn.createStatement()) {
            st.execute(sql);
        } catch (SQLException e) {
            throw new IllegalStateException(e.getMessage(), e);
        }
    }

    /** {@code testutil.Command}: a registered device, an hour lease for alice and one PAUSE_TASK command. */
    static Fixture command(PostgresStore db, Instant now) {
        DeviceSession sess = db.registerSession(
                new Device(UUID.randomUUID().toString(), "", "sim", List.of("PAUSE_TASK"), null, null), "gw-a", now);
        Lease l = db.acquireLease(sess.deviceId(), "alice", Duration.ofHours(1), now);
        Command c = db.createCommand(new CreateCommandRequest("alice", Role.OPERATOR, sess.deviceId(), l.id(),
                UUID.randomUUID().toString(), "PAUSE_TASK", "{}", DeliveryPolicy.REQUIRE_ONLINE,
                now.plus(Duration.ofMinutes(1))), now).command();
        return new Fixture(c, sess);
    }

    record Fixture(Command command, DeviceSession session) {}

    @Override
    public void close() {
        store.close();
        JdbcClient.create(admin).sql("DROP SCHEMA \"" + schema + "\" CASCADE").update();
    }
}
