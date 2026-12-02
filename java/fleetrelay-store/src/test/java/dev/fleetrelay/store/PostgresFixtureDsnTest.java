package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.testsupport.PostgresFixture;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

/** The fixture DSN is one {@link PgUrl} (and therefore {@link PostgresStore#open}) accepts. */
class PostgresFixtureDsnTest {

    @Test
    void searchPathDsnIsAcceptedByPgUrl() {
        String dsn = PostgresFixture.withSearchPath(
                "postgres://fleet:p%40ss@db.example:6543/fleetrelay?sslmode=disable", "test_1");
        PgUrl u = PgUrl.build(dsn, PgUrl.Sources.test(Map.of(), List.of())).url;
        assertThat(u.jdbcUrl()).isEqualTo("jdbc:postgresql://db.example:6543/fleetrelay");
        assertThat(u.properties().getProperty("user")).isEqualTo("fleet");
        assertThat(u.properties().getProperty("password")).isEqualTo("p@ss");
        assertThat(u.properties().getProperty("sslmode")).isEqualTo("disable");
        assertThat(u.properties().getProperty("currentSchema")).isEqualTo("test_1");
        assertThat(u.properties().getProperty("stringtype")).isEqualTo("unspecified");
    }
}
