package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.json.GoTime;
import java.lang.reflect.Modifier;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.Properties;
import javax.sql.DataSource;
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
        assertThat(u.maxPoolSize()).isEqualTo(Math.max(4, PgUrl.cpuCount()));
        PgUrl j = PgUrl.parse("jdbc:postgresql://h:1/d?user=x");
        assertThat(j.jdbcUrl()).isEqualTo("jdbc:postgresql://h:1/d?user=x");
        assertThat(j.properties().getProperty("stringtype")).isEqualTo("unspecified");
        assertThatThrownBy(() -> PgUrl.parse("mysql://h/d")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h/d?pool_max_conns=0"))
                .isInstanceOf(IllegalArgumentException.class)
                .hasMessageContaining("too small");
        assertThat(PostgresStore.class.getConstructors()).isEmpty();
        boolean dataSourceCtor = false;
        for (var ctor : PostgresStore.class.getDeclaredConstructors()) {
            if (ctor.getParameterCount() == 1 && ctor.getParameterTypes()[0] == DataSource.class) {
                dataSourceCtor = true;
                assertThat(Modifier.isPublic(ctor.getModifiers())).isFalse();
            }
        }
        assertThat(dataSourceCtor).isTrue();
    }

    @Test
    void hostListsPortsAndQueryOverridesMatchPgx() {
        assertThat(PgUrl.parse("postgres://h1,h2:5433/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h1:5433,h2:5433/db");
        assertThat(PgUrl.parse("postgres://h1:5432,h2:5433/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h1:5432,h2:5433/db");
        assertThat(PgUrl.parse("postgres://h1:1,h2,h3:3/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h1:1,h2:3,h3:1/db");
        assertThat(PgUrl.parse("postgres://h1,/db").jdbcUrl()).isEqualTo("jdbc:postgresql://h1:5432/db");
        assertThat(PgUrl.parse("postgres://pg_primary/fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://pg_primary:5432/fleet");
        assertThat(PgUrl.parse("postgres://[::1]/fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://[::1]:5432/fleet");
        assertThat(PgUrl.parse("postgres://fleet:p@ss@db.example/fleetrelay").properties().getProperty("password"))
                .isEqualTo("p@ss");
        assertThat(PgUrl.parse("postgres://h/ignored?database=fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h:5432/fleet");
        assertThat(PgUrl.parse("postgres://h/ignored?dbname=fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h:5432/fleet");
        assertThat(PgUrl.parse("postgres://h/x?dbname=a&database=b").jdbcUrl()).endsWith("/b");
        assertThat(PgUrl.parse("postgres://h/x?database=b&dbname=a").jdbcUrl()).endsWith("/a");
        assertThat(PgUrl.parse("postgres://h1/db?host=h1:5433,h2").jdbcUrl())
                .isEqualTo("jdbc:postgresql://[h1:5433]:5432,h2:5432/db");
        assertThat(PgUrl.parse("postgres://h1/db?host=h1,h2:5433").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h1:5432,[h2:5433]:5432/db");
        assertThat(PgUrl.parse("postgres://h1,h2/db?port=5433").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h1:5433,h2:5433/db");
        assertThat(PgUrl.parse("postgres://h1:5433/db?host=a,b").jdbcUrl())
                .isEqualTo("jdbc:postgresql://a:5433,b:5433/db");
        PgUrl overridden = PgUrl.parse("postgres://old:oldpw@h/db?user=new&password=new%2Bpw");
        assertThat(overridden.properties().getProperty("user")).isEqualTo("new");
        assertThat(overridden.properties().getProperty("password")).isEqualTo("new+pw");
        assertThat(PgUrl.parse("postgres://localhost:/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://localhost:5432/db");
        assertThat(PgUrl.parse("postgres://[::1]:/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://[::1]:5432/db");
        assertThat(PgUrl.parse("postgres://h1:1,h2:/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h1:1,h2:1/db");
        assertThat(PgUrl.parse("postgres://h1:,h2:/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h1:5432,h2:5432/db");
        assertThatThrownBy(() -> PgUrl.parse("postgres://localhost:5432:/db"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h1:1:/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://localhost:5432:99/db"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://[::1],[::2]/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://[::1]:5432,[::2]:5433/db"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h1:5433,h2/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h:0/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h:65536/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h/db?port=0")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h/db?port=65536")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> PgUrl.parse("postgres://h:notaport/db")).isInstanceOf(IllegalArgumentException.class);
        assertThat(PgUrl.countCpus("0-31")).isEqualTo(32);
        assertThat(PgUrl.countCpus("0,2-3")).isEqualTo(3);
        assertThat(PgUrl.countCpus("0-31,nope")).isEqualTo(Runtime.getRuntime().availableProcessors());
    }

    @Test
    void driverPropertiesAreNotStartupParameters() {
        PgUrl u = PgUrl.parse("postgres://h/db?sslmode=require&sslkey=k&sslcert=c&sslrootcert=r&sslpassword=p"
                + "&sslnegotiation=direct&channel_binding=require&min_read_buffer_size=8192"
                + "&options=-c%20foo%3Dbar&statement_timeout=5000"
                + "&target_session_attrs=read-write");
        Properties p = u.properties();
        assertThat(p.getProperty("sslmode")).isEqualTo("require");
        assertThat(p.getProperty("sslkey")).isEqualTo("k");
        assertThat(p.getProperty("sslcert")).isEqualTo("c");
        assertThat(p.getProperty("sslrootcert")).isEqualTo("r");
        assertThat(p.getProperty("sslpassword")).isEqualTo("p");
        assertThat(p.getProperty("sslNegotiation")).isEqualTo("direct");
        assertThat(p.getProperty("targetServerType")).isEqualTo("primary");
        assertThat(p.getProperty("options")).isEqualTo("-c channel_binding=require -c min_read_buffer_size=8192"
                + " -c foo=bar -c statement_timeout=5000");
        assertThat(p.getProperty("options")).doesNotContain("sslmode", "sslkey", "sslcert", "sslrootcert",
                "sslpassword", "sslnegotiation", "sslNegotiation");
        assertThat(PgUrl.parse("postgres://h/db?target_session_attrs=any").properties().getProperty("targetServerType"))
                .isEqualTo("any");
        assertThat(PgUrl.parse("postgres://h/db?target_session_attrs=primary").properties()
                .getProperty("targetServerType")).isEqualTo("primary");
        assertThat(PgUrl.parse("postgres://h/db?target_session_attrs=read-only").properties()
                .getProperty("targetServerType")).isEqualTo("secondary");
        assertThat(PgUrl.parse("postgres://h/db?target_session_attrs=standby").properties()
                .getProperty("targetServerType")).isEqualTo("secondary");
        assertThat(PgUrl.parse("postgres://h/db?target_session_attrs=prefer-standby").properties()
                .getProperty("targetServerType")).isEqualTo("preferSecondary");
        for (String key : new String[] {"krbsrvname", "krbspn", "sslsni", "passfile", "service", "servicefile",
                "statement_cache_capacity", "description_cache_capacity", "default_query_exec_mode"}) {
            assertThatThrownBy(() -> PgUrl.parse("postgres://h/db?" + key + "=x"))
                    .as(key)
                    .isInstanceOf(IllegalArgumentException.class);
        }
        assertThatThrownBy(() -> PgUrl.parse("postgres://h/db?target_session_attrs=nope"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThat(PgUrl.parse("postgres://h/db?my_param=a b").properties().getProperty("options"))
                .isEqualTo("-c my_param=a\\ b");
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
