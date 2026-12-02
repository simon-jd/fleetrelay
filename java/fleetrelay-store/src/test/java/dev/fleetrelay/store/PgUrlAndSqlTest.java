package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.json.GoTime;
import java.lang.reflect.Modifier;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import javax.sql.DataSource;
import org.junit.jupiter.api.Test;

/**
 * Java-only unit tests for the URL conversion and the Go-SQL placeholder translation (no Go counterpart). The URL
 * tests inject an empty environment, no home files and the user {@code dbuser}, so the build machine's {@code PG*}
 * variables and files do not change them.
 */
class PgUrlAndSqlTest {

    private static final PgUrl.Sources NO_MACHINE = PgUrl.Sources.test(Map.of(), List.of());

    private static PgUrl parse(String url) {
        return PgUrl.build(url, NO_MACHINE).url;
    }

    @Test
    void postgresUrlBecomesJdbcUrlWithDriverProperties() {
        PgUrl u = parse("postgres://fleet:p%40ss@db.example:6543/fleetrelay?sslmode=disable"
                + "&search_path=test_1&application_name=dispatcher&pool_max_conns=7&statement_timeout=5000");
        assertThat(u.jdbcUrl()).isEqualTo("jdbc:postgresql://db.example:6543/fleetrelay");
        Properties p = u.properties();
        assertThat(p.getProperty("user")).isEqualTo("fleet");
        assertThat(p.getProperty("password")).isEqualTo("p@ss");
        assertThat(p.getProperty("sslmode")).isEqualTo("disable");
        assertThat(p.getProperty("currentSchema")).isEqualTo("test_1");
        assertThat(p.getProperty("ApplicationName")).isEqualTo("dispatcher");
        assertThat(p.getProperty("stringtype")).isEqualTo("unspecified");
        assertThat(p.getProperty("sslrootcert")).isNull();
        assertThat(p.getProperty("connectTimeout")).isNull();
        assertThat(p.getProperty("options")).isEqualTo("-c statement_timeout=5000");
        assertThat(u.maxPoolSize()).isEqualTo(7);
        assertThat(u.minPoolSize()).isZero();
    }

    @Test
    void defaultsAndJdbcPassThrough() {
        PgUrl u = parse("postgresql://localhost/fleet");
        assertThat(u.jdbcUrl()).isEqualTo("jdbc:postgresql://localhost:5432/fleet");
        assertThat(u.properties().getProperty("user")).isEqualTo("dbuser");
        assertThat(u.properties().getProperty("ApplicationName")).isEmpty();
        assertThat(u.maxPoolSize()).isEqualTo(Math.max(4, PgUrl.cpuCount()));
        PgUrl j = parse("jdbc:postgresql://h:1/d?user=x");
        assertThat(j.jdbcUrl()).isEqualTo("jdbc:postgresql://h:1/d?user=x");
        assertThat(j.properties().getProperty("stringtype")).isEqualTo("unspecified");
        assertThatThrownBy(() -> parse("mysql://h/d")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h/d?pool_max_conns=0"))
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
    void hostRulesMatchPgxAndHostListsFailClosed() {
        // pgconn stops at the first host that refuses the password or the database; the driver tries the next one.
        for (String several : new String[] {"postgres://h1,h2:5433/db", "postgres://h1:5432,h2:5433/db",
                "postgres://h1:1,h2,h3:3/db", "postgres://h1/db?host=h1:5433,h2", "postgres://h1/db?host=h1,h2:5433",
                "postgres://h1,h2/db?port=5433", "postgres://h1:5433/db?host=a,b", "postgres://h1:1,h2:/db",
                "postgres://h1:,h2:/db", "host=h1,h2 dbname=db"}) {
            assertThatThrownBy(() -> parse(several)).as(several)
                    .isInstanceOf(PgUrl.ParseFailure.class)
                    .hasMessageContaining("host")
                    .hasMessageContaining("several hosts");
        }
        // Every port of a host list is still parsed first, as pgconn parses each before it fails elsewhere.
        assertThatThrownBy(() -> parse("postgres://h1,h2/db?port=1,0")).hasMessageContaining("invalid port");
        assertThat(parse("postgres://h1,/db").jdbcUrl()).isEqualTo("jdbc:postgresql://h1:5432/db");
        assertThat(parse("postgres://pg_primary/fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://pg_primary:5432/fleet");
        assertThat(parse("postgres://[::1]/fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://[::1]:5432/fleet");
        assertThat(parse("postgres://fleet:p@ss@db.example/fleetrelay").properties().getProperty("password"))
                .isEqualTo("p@ss");
        assertThat(parse("postgres://h/ignored?database=fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h:5432/fleet");
        assertThat(parse("postgres://h/ignored?dbname=fleet").jdbcUrl())
                .isEqualTo("jdbc:postgresql://h:5432/fleet");
        assertThat(parse("postgres://h/x?dbname=a&database=b").jdbcUrl()).endsWith("/b");
        assertThat(parse("postgres://h/x?database=b&dbname=a").jdbcUrl()).endsWith("/a");
        assertThat(parse("postgres://h1:5433/db?host=a").jdbcUrl()).isEqualTo("jdbc:postgresql://a:5433/db");
        // The database is URL-encoded, because the driver URL-decodes it ('+' would become a space).
        assertThat(parse("postgres://h/a+b").jdbcUrl()).isEqualTo("jdbc:postgresql://h:5432/a%2Bb");
        assertThat(parse("postgres://h/fle%3Fet").jdbcUrl()).isEqualTo("jdbc:postgresql://h:5432/fle%3Fet");
        // A host the JDBC URL cannot carry fails closed instead of dialling the part before the '/'.
        assertThatThrownBy(() -> parse("host=a/b dbname=db")).hasMessageContaining("host");
        PgUrl overridden = parse("postgres://old:oldpw@h/db?user=new&password=new%2Bpw");
        assertThat(overridden.properties().getProperty("user")).isEqualTo("new");
        assertThat(overridden.properties().getProperty("password")).isEqualTo("new+pw");
        assertThat(parse("postgres://localhost:/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://localhost:5432/db");
        assertThat(parse("postgres://[::1]:/db").jdbcUrl())
                .isEqualTo("jdbc:postgresql://[::1]:5432/db");
        assertThatThrownBy(() -> parse("postgres://localhost:5432:/db"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h1:1:/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://localhost:5432:99/db"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://[::1],[::2]/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://[::1]:5432,[::2]:5433/db"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h1:5433,h2/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h:0/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h:65536/db")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h/db?port=0")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h/db?port=65536")).isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> parse("postgres://h:notaport/db")).isInstanceOf(IllegalArgumentException.class);
        assertThat(PgUrl.countCpus("0-31")).isEqualTo(32);
        assertThat(PgUrl.countCpus("0,2-3")).isEqualTo(3);
        assertThat(PgUrl.countCpus("0-31,nope")).isEqualTo(Runtime.getRuntime().availableProcessors());
    }

    @Test
    void driverPropertiesAreNotStartupParameters() {
        String query = "sslmode=require&sslnegotiation=direct&channel_binding=require&min_read_buffer_size=8192"
                + "&options=-c%20foo%3Dbar&statement_timeout=5000&target_session_attrs=read-write";
        byte[] ca = ("-----BEGIN CERTIFICATE-----\n" + CA_BODY + "-----END CERTIFICATE-----\n")
                .getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        PgUrl.Sources withCa = NO_MACHINE.withFiles(Map.of("/ca.pem", ca));
        PgUrl u = PgUrl.build("postgres://h/db?" + query + "&sslrootcert=/ca.pem&sslpassword=p", withCa).url;
        Properties p = u.properties();
        // pgconn: require with a root certificate is verify-ca.
        assertThat(p.getProperty("sslmode")).isEqualTo("verify-ca");
        assertThat(p.getProperty("sslrootcert")).isEqualTo("/ca.pem");
        assertThat(p.getProperty("sslkey")).isNull();
        assertThat(p.getProperty("sslcert")).isNull();
        assertThat(p.getProperty("sslpassword")).isNull();
        assertThat(p.getProperty("sslNegotiation")).isEqualTo("direct");
        assertThat(p.getProperty("targetServerType")).isEqualTo("primary");
        // The options value first, so an explicit parameter wins over a -c inside it, as on the server.
        assertThat(p.getProperty("options")).isEqualTo("-c foo=bar -c channel_binding=require"
                + " -c min_read_buffer_size=8192 -c statement_timeout=5000");
        assertThat(p.getProperty("options")).doesNotContain("sslmode", "sslkey", "sslcert", "sslrootcert",
                "sslpassword", "sslnegotiation", "sslNegotiation");
        // pgconn reads sslrootcert while parsing; a path that is not a file stops the parse.
        assertThatThrownBy(() -> parse("postgres://h/db?" + query + "&sslrootcert=r"))
                .isInstanceOf(PgUrl.ParseFailure.class)
                .hasMessageContaining("sslrootcert");
        assertThatThrownBy(() -> parse("postgres://h/db?sslmode=disable&sslrootcert=r"))
                .hasMessageContaining("sslrootcert");
        assertThatThrownBy(() -> parse("postgres://h/db?sslrootcert=system")).hasMessageContaining("sslrootcert");
        // A client certificate fails closed outside disable, before any file is read.
        assertThatThrownBy(() -> PgUrl.build("postgres://h/db?sslmode=require&sslrootcert=/ca.pem&sslkey=k&sslcert=c",
                withCa)).isInstanceOf(PgUrl.ParseFailure.class).hasMessageContaining("sslcert");
        assertThatThrownBy(() -> parse("postgres://h/db?sslkey=k&sslcert=c")).hasMessageContaining("sslcert");
        assertThat(parse("postgres://h/db?sslmode=disable&sslkey=k&sslcert=c").properties().getProperty("sslcert"))
                .isNull();
        assertThat(parse("postgres://h/db?target_session_attrs=any").properties().getProperty("targetServerType"))
                .isEqualTo("any");
        assertThat(parse("postgres://h/db?target_session_attrs=read-only").properties()
                .getProperty("targetServerType")).isEqualTo("secondary");
        // pgx tests pg_is_in_recovery() for these three; the driver tests transaction_read_only.
        for (String tsa : new String[] {"primary", "standby", "prefer-standby"}) {
            assertThatThrownBy(() -> parse("postgres://h/db?target_session_attrs=" + tsa)).as(tsa)
                    .isInstanceOf(PgUrl.ParseFailure.class)
                    .hasMessageContaining("target_session_attrs");
        }
        for (String key : new String[] {"krbsrvname", "krbspn", "sslsni", "passfile", "service", "servicefile",
                "statement_cache_capacity", "description_cache_capacity", "default_query_exec_mode"}) {
            assertThatThrownBy(() -> parse("postgres://h/db?" + key + "=x"))
                    .as(key)
                    .isInstanceOf(IllegalArgumentException.class);
        }
        assertThatThrownBy(() -> parse("postgres://h/db?target_session_attrs=nope"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThat(parse("postgres://h/db?my_param=a b").properties().getProperty("options"))
                .isEqualTo("-c my_param=a\\ b");
        assertThat(parse("postgres://h/db?my_param=a%5Cb").properties().getProperty("options"))
                .isEqualTo("-c my_param=a\\\\b");
        assertThat(parse("postgres://h/db?my_param=a%09b").properties().getProperty("options"))
                .isEqualTo("-c my_param=a\\\tb");
        // The driver sends these itself after options; a name the server would rewrite cannot be sent at all.
        for (String bad : new String[] {"timezone=UTC", "TimeZone=UTC", "client_encoding=UTF8", "DateStyle=ISO",
                "my-param=x", "options=-c%20timezone%3DUTC", "options=--DateStyle%3DISO",
                "options=-c%20application_name%3Dx"}) {
            assertThatThrownBy(() -> parse("postgres://h/db?" + bad)).as(bad).isInstanceOf(PgUrl.ParseFailure.class);
        }
        assertThat(parse("postgres://h/db?application_name=a&options=-c%20application_name%3Db").properties()
                .getProperty("ApplicationName")).isEqualTo("a");
        assertThatThrownBy(() -> parse("postgres://@h/db")).hasMessageContaining("user");
    }

    /** The test certificate's body (no key). */
    private static final String CA_BODY = loadCaBody();

    private static String loadCaBody() {
        try (java.io.InputStream in = PgUrlAndSqlTest.class.getResourceAsStream("/pgurl-test-ca.crt")) {
            String pem = new String(in.readAllBytes(), java.nio.charset.StandardCharsets.US_ASCII);
            return pem.replace("-----BEGIN CERTIFICATE-----\n", "").replace("-----END CERTIFICATE-----\n", "");
        } catch (java.io.IOException e) {
            throw new IllegalStateException(e);
        }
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
