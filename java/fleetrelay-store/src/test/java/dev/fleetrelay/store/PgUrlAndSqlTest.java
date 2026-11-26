package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.json.GoTime;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.Properties;
import org.junit.jupiter.api.Test;

/** Java-only unit tests for the URL conversion and the Go-SQL placeholder translation (no Go counterpart). */
class PgUrlAndSqlTest {

    @Test
    void postgresUrlBecomesJdbcUrlWithDriverProperties() {
        PgUrl u = PgUrl.parse("postgres://fleet:p%40ss@db.example:6543/fleetrelay?sslmode=disable"
                + "&search_path=test_1&application_name=dispatcher&pool_max_conns=7&statement_timeout=5000");
        assertThat(u.jdbcUrl()).isEqualTo("jdbc:postgresql://db.example:6543/fleetrelay");
        Properties p = u.properties();
        assertThat(p.getProperty("user")).isEqualTo("fleet");
        assertThat(p.getProperty("password")).isEqualTo("p@ss");
        assertThat(p.getProperty("sslmode")).isEqualTo("disable");
        assertThat(p.getProperty("currentSchema")).isEqualTo("test_1");
        assertThat(p.getProperty("ApplicationName")).isEqualTo("dispatcher");
        assertThat(p.getProperty("stringtype")).isEqualTo("unspecified");
        assertThat(p.getProperty("options")).isEqualTo("-c statement_timeout=5000");
        assertThat(u.maxPoolSize()).isEqualTo(7);
        assertThat(u.minPoolSize()).isZero();
    }

    @Test
    void defaultsAndJdbcPassThrough() {
        PgUrl u = PgUrl.parse("postgresql://localhost/fleet");
        assertThat(u.jdbcUrl()).isEqualTo("jdbc:postgresql://localhost:5432/fleet");
        assertThat(u.maxPoolSize()).isEqualTo(Math.max(4, Runtime.getRuntime().availableProcessors()));
        PgUrl j = PgUrl.parse("jdbc:postgresql://h:1/d?user=x");
        assertThat(j.jdbcUrl()).isEqualTo("jdbc:postgresql://h:1/d?user=x");
        assertThat(j.properties().getProperty("stringtype")).isEqualTo("unspecified");
        assertThatThrownBy(() -> PgUrl.parse("mysql://h/d")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h/d?pool_max_conns=0"))
                .isInstanceOf(IllegalArgumentException.class);
    }

    @Test
    void numberedPlaceholdersExpandAndJsonbQuestionMarkIsEscaped() {
        PgSql s = PgSql.of("SELECT capabilities ? $2 FROM devices WHERE device_id=$1 AND x=$2", "d", "T");
        assertThat(s.jdbc()).isEqualTo("SELECT capabilities ?? ? FROM devices WHERE device_id=? AND x=?");
        assertThat(s.args()).containsExactly("T", "d", "T");
        PgSql cast = PgSql.of("SELECT $1::text, $1::uuid, $13", "a", 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13);
        assertThat(cast.jdbc()).isEqualTo("SELECT ?::text, ?::uuid, ?");
        assertThat(cast.args()).containsExactly("a", "a", 13);
    }

    @Test
    void instantsBindAsUtcTruncatedToMicrosecondsLikePgx() {
        Instant t = Instant.parse("2026-01-02T03:04:05.123456789Z");
        OffsetDateTime micros = OffsetDateTime.of(2026, 1, 2, 3, 4, 5, 123456000, ZoneOffset.UTC);
        assertThat(PgSql.bind(t)).isEqualTo(micros);
        assertThat(PgSql.bind(GoTime.utc(t))).isEqualTo(micros);
        assertThat(PgSql.bind(new GoTime.Value(t, 2 * 3600))).isEqualTo(micros);
    }
}
