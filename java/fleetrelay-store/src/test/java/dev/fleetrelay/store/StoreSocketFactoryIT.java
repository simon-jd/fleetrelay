package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.testsupport.PostgresFixture;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.Properties;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.postgresql.Driver;

/**
 * The tracker delegates to the same factory the driver would have built, from the URL, from properties and from the
 * classpath, and the SQL result matches a direct connection.
 */
@Timeout(180)
class StoreSocketFactoryIT {

    private static final Path FIRST = Path.of("target/test-classes/org/postgresql/driverconfig.properties");
    private static final Path SECOND = Path.of("target/classes/org/postgresql/driverconfig.properties");

    @AfterEach
    void deleteDriverConfig() throws Exception {
        Files.deleteIfExists(FIRST);
        Files.deleteIfExists(SECOND);
    }

    @Test
    void standardFactorySelectsTheSameSqlAsTheDriver() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            PgUrl url = PgUrl.parse(pg.dsn);
            assertThat(one(direct(url, new Properties()))).isEqualTo(1);
            assertThat(one(store(url, new Properties()))).isEqualTo(1);
        }
    }

    @Test
    void urlFactoryAndArgumentMatchTheDriver() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            String extra = "socketFactory=" + PropertiesSocketFactory.class.getName() + "&socketFactoryArg=from-url";
            compare(pg, extra, new Properties(), "from-url", PropertiesSocketFactory.CONSTRUCTED,
                    () -> PropertiesSocketFactory.lastArg);
        }
    }

    @Test
    void propertyFactoryAndArgumentMatchTheDriver() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            Properties extra = new Properties();
            extra.setProperty("socketFactory", PropertiesSocketFactory.class.getName());
            extra.setProperty("socketFactoryArg", "from-props");
            compare(pg, null, extra, "from-props", PropertiesSocketFactory.CONSTRUCTED,
                    () -> PropertiesSocketFactory.lastArg);
        }
    }

    @Test
    void stringConstructorReceivesTheUrlArgument() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            String extra = "socketFactory=" + ArgSocketFactory.class.getName() + "&socketFactoryArg=from-url";
            compare(pg, extra, new Properties(), "from-url", ArgSocketFactory.CONSTRUCTED,
                    () -> ArgSocketFactory.lastArg);
        }
    }

    @Test
    void emptyArgumentIsPreserved() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            String extra = "socketFactory=" + ArgSocketFactory.class.getName() + "&socketFactoryArg=";
            compare(pg, extra, new Properties(), "", ArgSocketFactory.CONSTRUCTED, () -> ArgSocketFactory.lastArg);
        }
    }

    @Test
    void firstClasspathFactoryWinsUntilTheUrlOverridesIt() throws Exception {
        Files.createDirectories(FIRST.getParent());
        Files.createDirectories(SECOND.getParent());
        Files.writeString(FIRST, "socketFactory=" + PropertiesSocketFactory.class.getName() + "\n");
        Files.writeString(SECOND, "socketFactory=" + ArgSocketFactory.class.getName() + "\n");
        try (PostgresFixture pg = PostgresFixture.open()) {
            PropertiesSocketFactory.CONSTRUCTED.set(0);
            ArgSocketFactory.CONSTRUCTED.set(0);
            PgUrl url = PgUrl.parse(pg.dsn);
            assertThat(one(direct(url, new Properties()))).isEqualTo(1);
            assertThat(one(store(url, new Properties()))).isEqualTo(1);
            assertThat(PropertiesSocketFactory.CONSTRUCTED.get()).isEqualTo(2);
            assertThat(ArgSocketFactory.CONSTRUCTED.get()).isZero();
            PropertiesSocketFactory.CONSTRUCTED.set(0);
            String override = "socketFactory=" + ArgSocketFactory.class.getName() + "&socketFactoryArg=over";
            PgUrl replaced = withQuery(url, override);
            assertThat(one(direct(replaced, new Properties()))).isEqualTo(1);
            assertThat(one(store(replaced, new Properties()))).isEqualTo(1);
            assertThat(ArgSocketFactory.CONSTRUCTED.get()).isEqualTo(2);
            assertThat(ArgSocketFactory.lastArg).isEqualTo("over");
            assertThat(PropertiesSocketFactory.CONSTRUCTED.get()).isZero();
        }
    }

    private static void compare(PostgresFixture pg, String query, Properties extra, String arg,
            java.util.concurrent.atomic.AtomicInteger constructed, java.util.function.Supplier<String> last)
            throws Exception {
        constructed.set(0);
        PgUrl url = withQuery(PgUrl.parse(pg.dsn), query);
        assertThat(one(direct(url, extra))).isEqualTo(1);
        assertThat(constructed.get()).isEqualTo(1);
        assertThat(last.get()).isEqualTo(arg);
        assertThat(one(store(url, extra))).isEqualTo(1);
        assertThat(constructed.get()).isEqualTo(2);
        assertThat(last.get()).isEqualTo(arg);
    }

    private static PgUrl withQuery(PgUrl url, String query) {
        if (query == null || query.isEmpty()) {
            return url;
        }
        String jdbc = url.jdbcUrl();
        jdbc = jdbc + (jdbc.contains("?") ? "&" : "?") + query;
        Properties props = url.properties();
        return new PgUrl(jdbc, props, url.maxPoolSize(), url.minPoolSize(), url.maxLifetimeMs(), url.idleTimeoutMs());
    }

    private static Connection direct(PgUrl url, Properties extra) throws SQLException {
        Properties props = url.properties();
        props.putAll(extra);
        if (props.getProperty("sslmode") == null) {
            props.setProperty("sslmode", "disable");
        }
        return new Driver().connect(url.jdbcUrl(), props);
    }

    private static Connection store(PgUrl url, Properties extra) throws SQLException {
        PgBounds bounds = PgBounds.DEFAULT.withLogin(java.time.Duration.ofSeconds(10));
        Properties props = bounds.poolProperties(url);
        props.putAll(extra);
        if (props.getProperty("sslmode") == null) {
            props.setProperty("sslmode", "disable");
        }
        int seconds = (int) PgBounds.ceilSeconds(bounds.effectiveLogin(url.properties()));
        return new PgPhysicalDataSource(url.jdbcUrl(), props, seconds).getConnection();
    }

    private static int one(Connection connection) throws SQLException {
        try (connection; Statement st = connection.createStatement(); ResultSet rs = st.executeQuery("SELECT 1")) {
            assertThat(rs.next()).isTrue();
            return rs.getInt(1);
        }
    }
}
