package dev.fleetrelay.testsupport;

import static org.junit.jupiter.api.Assertions.fail;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.List;
import java.util.UUID;
import java.util.stream.Stream;
import javax.sql.DataSource;
import org.junit.jupiter.api.Assumptions;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.postgresql.PostgreSQLContainer;

/**
 * Port of {@code internal/testutil/postgres.go} without a store dependency: one shared PostgreSQL 17.6 container
 * (or {@code FLEETRELAY_TEST_DATABASE_URL} when that variable is set), an isolated {@code test_xxxxxxxx} schema per
 * call, and the real {@code migrations/*.up.sql} applied with the single pgcrypto-extension line removed.
 *
 * <p>The schema is dropped on every failure path after it has been created, including a migration error and a
 * caller that fails while opening its own pool. {@link #close()} drops the schema even when an earlier close step
 * (the caller's) already threw, and a second close is a no-op. The drop uses a 5 second statement timeout, matching
 * Go's cleanup context.
 *
 * <p>Without Docker and without {@code FLEETRELAY_TEST_DATABASE_URL} the call skips, unless
 * {@code FLEETRELAY_REQUIRE_INTEGRATION=1}, in which case it fails.
 */
public final class PostgresFixture implements AutoCloseable {

    /** The image tag the Go compose and integration tests use. */
    public static final String POSTGRES_IMAGE = "postgres:17.6-alpine";

    public static final String SKIP_MESSAGE = "integration test requires Docker or FLEETRELAY_TEST_DATABASE_URL";

    public static final String FAIL_MESSAGE = "Docker or FLEETRELAY_TEST_DATABASE_URL is required";

    private static final int DROP_TIMEOUT_SECONDS = 5;

    private static PostgreSQLContainer container;

    /** {@code postgres://} URL with {@code search_path} set to {@link #schema}. Passed to {@code PostgresStore.open}. */
    public final String dsn;

    public final String schema;

    /** Direct SQL on the isolated schema (Go's test pool). */
    public final JdbcClient jdbc;

    private final DriverManagerDataSource admin;
    private final DriverManagerDataSource poolSource;
    private boolean closed;

    private PostgresFixture(String dsn, String schema, DriverManagerDataSource poolSource,
            DriverManagerDataSource admin) {
        this.dsn = dsn;
        this.schema = schema;
        this.poolSource = poolSource;
        this.jdbc = JdbcClient.create(poolSource);
        this.admin = admin;
    }

    public static PostgresFixture open() {
        return open(migrationsDir());
    }

    /**
     * Same as {@link #open()} but reads {@code *.up.sql} from {@code migrations}. Tests use this to inject a failing
     * migration without changing the process-wide directory.
     */
    public static PostgresFixture open(Path migrations) {
        PgEndpoint endpoint = resolveEndpoint();
        String schema = "test_" + UUID.randomUUID().toString().substring(0, 8);
        DriverManagerDataSource admin = endpoint.adminDataSource();
        execScript(admin, "CREATE SCHEMA " + quoteIdent(schema), 0);
        PostgresFixture fixture = new PostgresFixture(endpoint.dsn(schema), schema, endpoint.poolDataSource(schema),
                admin);
        try {
            fixture.applyUpMigrations(migrations);
            return fixture;
        } catch (Throwable failure) {
            try {
                fixture.close();
            } catch (Throwable cleanup) {
                failure.addSuppressed(cleanup);
            }
            if (failure instanceof RuntimeException runtime) {
                throw runtime;
            }
            if (failure instanceof Error error) {
                throw error;
            }
            throw new IllegalStateException(failure);
        }
    }

    /**
     * {@code fleetrelay.migrations.dir} when set (Failsafe passes the parent property). Otherwise the nearest
     * ancestor directory of the working directory that contains {@code migrations/000001_initial.up.sql}.
     */
    public static Path migrationsDir() {
        return resolveMigrationsDir(System.getProperty("fleetrelay.migrations.dir"), Path.of("").toAbsolutePath());
    }

    static Path resolveMigrationsDir(String property, Path start) {
        if (property != null && !property.isBlank()) {
            return Path.of(property).toAbsolutePath().normalize();
        }
        Path cursor = start.toAbsolutePath().normalize();
        while (cursor != null) {
            Path candidate = cursor.resolve("migrations");
            if (Files.isRegularFile(candidate.resolve("000001_initial.up.sql"))) {
                return candidate;
            }
            cursor = cursor.getParent();
        }
        throw new IllegalStateException("migrations directory not found from " + start);
    }

    public static String read(Path file) {
        try {
            return Files.readString(file);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }

    /** {@code postgres://} URL with {@code search_path} set, in the form {@code PgUrl} parses. */
    public static String withSearchPath(String dsn, String schema) {
        return PgEndpoint.withSearchPath(dsn, schema);
    }

    /** {@code pool.Exec} of a multi-statement script (simple query protocol). */
    public void exec(String sql) {
        execScript(poolSource, sql, 0);
    }

    /** Whether {@link #schema} is still present. Admin connection, so this works after {@link #close()}. */
    public boolean schemaExists() {
        Long n = JdbcClient.create(admin)
                .sql("SELECT count(*) FROM information_schema.schemata WHERE schema_name=?")
                .param(schema).query(Long.class).single();
        return n != null && n == 1L;
    }

    long countOwnTestSchemas() {
        return JdbcClient.create(admin)
                .sql("SELECT count(*) FROM information_schema.schemata WHERE schema_name ~ '^test_[0-9a-f]{8}$'")
                .query(Long.class).single();
    }

    static String stripPgcrypto(String sql) {
        // One occurrence, as in the Go helper. PostgreSQL 17 provides gen_random_uuid in core.
        return sql.replaceFirst("CREATE EXTENSION IF NOT EXISTS pgcrypto;", "");
    }

    static List<Path> upMigrations(Path dir) throws IOException {
        try (Stream<Path> listed = Files.list(dir)) {
            return listed.filter(p -> p.getFileName().toString().endsWith(".up.sql")).sorted().toList();
        }
    }

    static String quoteIdent(String ident) {
        return "\"" + ident.replace("\"", "\"\"") + "\"";
    }

    private void applyUpMigrations(Path dir) {
        List<Path> files;
        try {
            files = upMigrations(dir);
        } catch (IOException e) {
            throw new IllegalStateException("cannot read migrations in " + dir, e);
        }
        if (files.isEmpty()) {
            fail("no migrations found in " + dir);
        }
        for (Path file : files) {
            exec(stripPgcrypto(read(file)));
        }
    }

    @Override
    public void close() {
        synchronized (this) {
            if (closed) {
                return;
            }
            execScript(admin, "DROP SCHEMA " + quoteIdent(schema) + " CASCADE", DROP_TIMEOUT_SECONDS);
            closed = true;
        }
    }

    private static PgEndpoint resolveEndpoint() {
        String url = System.getenv("FLEETRELAY_TEST_DATABASE_URL");
        boolean require = "1".equals(System.getenv("FLEETRELAY_REQUIRE_INTEGRATION"));
        boolean blankUrl = url == null || url.isBlank();
        FixtureDecision decision = FixtureDecision.decide(url, blankUrl && dockerAvailable(), require);
        return switch (decision.action) {
            case EXTERNAL -> PgEndpoint.parse(decision.databaseUrl);
            case CONTAINER -> PgEndpoint.fromContainer(container());
            case FAIL -> {
                fail(decision.message);
                throw new IllegalStateException(decision.message);
            }
            case SKIP -> {
                Assumptions.abort(decision.message);
                throw new IllegalStateException(decision.message);
            }
        };
    }

    private static synchronized PostgreSQLContainer container() {
        if (container == null) {
            PostgreSQLContainer created = new PostgreSQLContainer(POSTGRES_IMAGE);
            String name = "frj-wp2-pg-" + UUID.randomUUID().toString().substring(0, 8);
            created = created.withCreateContainerCmdModifier(cmd -> cmd.withName(name));
            created.start();
            PostgreSQLContainer started = created;
            Runtime.getRuntime().addShutdownHook(new Thread(started::stop));
            container = started;
        }
        return container;
    }

    private static boolean dockerAvailable() {
        try {
            return DockerClientFactory.instance().isDockerAvailable();
        } catch (RuntimeException e) {
            return false;
        }
    }

    private static void execScript(DataSource ds, String sql, int queryTimeoutSeconds) {
        try (Connection conn = ds.getConnection(); Statement st = conn.createStatement()) {
            if (queryTimeoutSeconds > 0) {
                st.setQueryTimeout(queryTimeoutSeconds);
            }
            st.execute(sql);
        } catch (SQLException e) {
            throw new IllegalStateException(e.getMessage(), e);
        }
    }
}
