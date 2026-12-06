package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.json.GoTime;
import java.io.File;
import java.io.IOException;
import java.lang.reflect.Modifier;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.SQLException;
import java.time.Instant;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.TimeUnit;
import javax.sql.DataSource;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.postgresql.Driver;
import org.postgresql.PGEnvironment;
import org.postgresql.jdbc.SslMode;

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

    /** The resolved driver settings at a physical pool login, including classpath defaults on the second parse. */
    static Properties driverAtLogin(PgUrl url) throws SQLException {
        Properties call = PgBounds.DEFAULT.poolProperties(url);
        Properties resolved = PgLogin.effective(url.jdbcUrl(), call);
        Properties seen = PgLogin.effective(PgLogin.url(url.jdbcUrl(), call, resolved), call);
        new PgTransportFactory(seen);
        return seen;
    }

    @Test
    void onlyVerifyFullInstallsTheHostnameVerifier() throws Exception {
        byte[] ca = ("-----BEGIN CERTIFICATE-----\n" + CA_BODY + "-----END CERTIFICATE-----\n")
                .getBytes(java.nio.charset.StandardCharsets.US_ASCII);
        var files = Map.of("/ca.pem", ca);
        for (String mode : List.of("disable", "allow", "prefer", "require", "verify-ca", "verify-full")) {
            PgUrl url = PgUrl.build("postgres://db/fleet?sslrootcert=/ca.pem&sslhostnameverifier=custom&sslmode=" + mode,
                    NO_MACHINE.withFiles(files)).url;
            assertThat(driverAtLogin(url).getProperty("sslhostnameverifier")).as(mode)
                    .isEqualTo(mode.equals("verify-full") ? GoHostnameVerifier.class.getName() : null);
        }
        PgUrl url = PgUrl.build("host=db dbname=fleet sslrootcert=/ca.pem",
                PgUrl.Sources.test(Map.of("PGSSLMODE", "verify-full"), List.of()).withFiles(files)).url;
        assertThat(driverAtLogin(url).getProperty("sslhostnameverifier")).isEqualTo(GoHostnameVerifier.class.getName());
    }

    @Test
    void ordinaryDsnLeavesTheDriversDefaultModeImplicit() throws Exception {
        var seen = driverAtLogin(parse("postgres://localhost/fleet"));
        assertThat(SslMode.of(seen)).isEqualTo(SslMode.PREFER);
        assertThat(seen.getProperty("sslmode")).as("raw driver property").isNull();
    }

    @Test
    void jdbcUsesTheVerifierForTheDriversEffectiveVerifyFullMode() throws Exception {
        String base = "jdbc:postgresql://localhost/fleet?";
        for (String options : List.of("sslmode=verify-full", "ssl", "ssl=true", "sslmode=VERIFY-FULL",
                "sslmode=require&sslmode=verify-full&sslhostnameverifier=custom")) {
            PgUrl url = parse(base + options);
            Properties seen = driverAtLogin(url);
            assertThat(seen.getProperty("sslhostnameverifier")).as(options).isEqualTo(GoHostnameVerifier.class.getName());
        }
        for (String mode : List.of("disable", "allow", "prefer", "require", "verify-ca")) {
            String jdbc = base + "ssl=true&sslhostnameverifier=custom&sslmode=" + mode;
            PgUrl url = parse(jdbc);
            assertThat(url.jdbcUrl()).isEqualTo(jdbc);
            assertThat(driverAtLogin(url).getProperty("sslhostnameverifier"))
                    .as(mode).isEqualTo("custom");
        }
    }

    @Test
    void namedServiceUsesOneTlsPolicyPerLogin(@TempDir Path dir) throws Exception {
        Path file = dir.resolve("pg_service.conf");
        String key = PGEnvironment.ORG_POSTGRESQL_PGSERVICEFILE.getName();
        String old = System.setProperty(key, file.toString());
        try {
            for (String initial : List.of("verify-ca", "verify-full")) {
                writeService(file, initial);
                PgUrl url = parse("jdbc:postgresql:///?service=fleet&user=fromUrl");
                for (Properties call : List.of(PgBounds.DEFAULT.poolProperties(url), PgBounds.DEFAULT.leaderProperties(url))) {
                    for (String current : List.of("verify-ca", "verify-full", "verify-ca")) {
                        writeService(file, current);
                        Properties login = (Properties) call.clone();
                        Properties effective = PgLogin.effective(url.jdbcUrl(), login);
                        assertThat(SslMode.of(effective).value).isEqualTo(current);
                        String connectUrl = PgLogin.url(url.jdbcUrl(), login, effective);
                        // The administrator replaces the service after option resolution and before Driver.connect.
                        writeService(file, current.equals("verify-ca") ? "verify-full" : "verify-ca");
                        Properties seen = Driver.parseURL(connectUrl, login);
                        new PgTransportFactory(seen);
                        assertThat(SslMode.of(seen)).as("mode selected at physical login")
                                .isEqualTo(SslMode.of(effective));
                        assertThat(seen.getProperty("sslhostnameverifier")).as(current)
                                .isEqualTo(current.equals("verify-full") ? GoHostnameVerifier.class.getName() : "custom");
                        assertThat(seen.getProperty("PGHOST")).isEqualTo("db-" + current);
                        assertThat(seen.getProperty("PGPORT")).isEqualTo("5437");
                        assertThat(seen.getProperty("PGDBNAME")).isEqualTo("fleet");
                        assertThat(seen.getProperty("user")).isEqualTo("fromUrl");
                        assertThat(seen.getProperty("loginTimeout")).isEqualTo("0.5");
                        assertThat(seen.getProperty("connectExecutor")).isEqualTo(PgConnectExecutor.class.getName());
                    }
                }
            }
        } finally {
            if (old == null) {
                System.clearProperty(key);
            } else {
                System.setProperty(key, old);
            }
        }
    }

    private static void writeService(Path file, String mode) throws IOException {
        String verifier = mode.equals("verify-ca") ? "custom" : "other";
        Files.writeString(file, "[fleet]\nsslmode=" + mode + "\nsslhostnameverifier=" + verifier
                + "\nhost=db-" + mode + "\nport=5437\ndbname=fleet\nuser=fromService\nloginTimeout=0.5\n");
    }

    @Test
    void ordinaryDsnHonorsClasspathSslMode(@TempDir Path dir) throws Exception {
        Path config = dir.resolve("org/postgresql/driverconfig.properties");
        Files.createDirectories(config.getParent());
        Files.writeString(config, "sslmode=verify-full\nsslhostnameverifier=custom\n");
        Path log = dir.resolve("check.log");
        String classpath = dir + File.pathSeparator + System.getProperty("java.class.path");
        Process child = new ProcessBuilder(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-cp", classpath, ClasspathModeCheck.class.getName())
                .redirectErrorStream(true).redirectOutput(log.toFile()).start();
        try {
            assertThat(child.waitFor(30, TimeUnit.SECONDS)).as("driver defaults check finished").isTrue();
            assertThat(child.exitValue()).as(Files.readString(log)).isZero();
        } finally {
            child.destroyForcibly();
            child.waitFor();
        }
    }

    /** Runs with the temporary driver configuration visible only in this JVM. */
    public static class ClasspathModeCheck {
        public static void main(String[] args) throws Exception {
            String dsn = "postgres://localhost/fleet";
            PgUrl inherited = parse(dsn);
            Properties effective = driverAtLogin(inherited);
            assertThat(SslMode.of(effective)).isEqualTo(SslMode.VERIFY_FULL);
            assertThat(effective.getProperty("sslhostnameverifier")).isEqualTo(GoHostnameVerifier.class.getName());
            for (String mode : List.of("disable", "allow", "prefer", "require")) {
                PgUrl explicit = parse(dsn + "?sslmode=" + mode);
                effective = driverAtLogin(explicit);
                assertThat(effective.getProperty("sslmode")).isEqualTo(mode);
                assertThat(effective.getProperty("sslhostnameverifier")).isEqualTo("custom");
            }
        }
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

    /**
     * Escapes that decode to bytes that are not UTF-8: a lone continuation byte, a lead byte with nothing after it, a
     * lead byte followed by ASCII, an overlong encoding of {@code '/'}, a byte that never occurs in UTF-8, a truncated
     * three-byte sequence and an encoded surrogate. Every first hex digit is 8 or more, so the host rules allow each.
     */
    private static final String[] NOT_UTF8 = {"%80", "%c3", "%c3x", "%c0%af", "%ff", "%e2%82", "%ed%a0%80"};

    /** One URL per component that {@code PgUrl} percent-decodes outside the fragment; {@code %s} is the escape. */
    private static final String[] DECODED_COMPONENTS = {
        "postgres://u%s@h/db", // user
        "postgres://u:p%s@h/db", // password
        "postgres://h%s/db", // host
        "postgres://h%s:5433/db", // host with a port
        "postgres://[::1%s]/db", // host inside an IP literal
        "postgres://h/db%s", // database path
        "postgres://h/db?k%s=v", // query key
        "postgres://h/db?application_name=%s", // query value
        "postgres://h/db?application_name=ok&dbname=x%s", // query value after a valid pair
        "postgresql://u:p@h/db%s?sslmode=disable", // the other scheme
    };

    private static void assertFailsAsNotUtf8(String url) {
        assertThatThrownBy(() -> parse(url)).as(url).isInstanceOfSatisfying(PgUrl.ParseFailure.class, f -> {
            assertThat(f.errorClass()).as(url).isEqualTo("url");
            assertThat(f.getMessage()).as(url).isEqualTo("escape is not UTF-8");
        });
    }

    /** What parsing {@code url} gives: the failure's class and message, or the settings a decoded value can reach. */
    private static String outcome(String url) {
        try {
            PgUrl u = parse(url);
            Properties p = u.properties();
            return "parsed " + u.jdbcUrl() + " user=" + p.getProperty("user") + " password=" + p.getProperty("password")
                    + " ApplicationName=" + p.getProperty("ApplicationName") + " options=" + p.getProperty("options");
        } catch (PgUrl.ParseFailure f) {
            return "ParseFailure class=" + f.errorClass() + " message=" + f.getMessage();
        } catch (RuntimeException ex) {
            return ex.getClass().getName() + " message=" + ex.getMessage();
        }
    }

    /** P3-2-D20: an escape that decodes to bytes that are not UTF-8 fails closed, except in the dropped fragment. */
    @Test
    void escapesThatAreNotUtf8FailClosedOutsideTheFragment() {
        // Every component and escape is tried, and every one that does not fail closed is reported together.
        List<String> notFailedClosed = new java.util.ArrayList<>();
        int tried = 0;
        for (String component : DECODED_COMPONENTS) {
            for (String escape : NOT_UTF8) {
                String url = component.formatted(escape);
                String got = outcome(url);
                tried++;
                if (!got.equals("ParseFailure class=url message=escape is not UTF-8")) {
                    notFailedClosed.add(url + " -> " + got);
                }
            }
        }
        assertThat(tried).isEqualTo(DECODED_COMPONENTS.length * NOT_UTF8.length).isEqualTo(70);
        assertThat(notFailedClosed).isEmpty();
        assertFailsAsNotUtf8("postgres://u%ff@h/db");

        // Controls: the same components with a valid two-byte escape (U+00E9) decode, and the value reaches the setting.
        String e = "%c3%a9";
        assertThat(parse("postgres://u%s@h/db".formatted(e)).properties().getProperty("user")).isEqualTo("ué");
        assertThat(parse("postgres://u:p%s@h/db".formatted(e)).properties().getProperty("password"))
                .isEqualTo("pé");
        PgUrl host = parse("postgres://h%s:5433/db".formatted(e));
        assertThat(host.jdbcUrl()).isEqualTo("jdbc:postgresql://hé:5433/db");
        assertThat(org.postgresql.Driver.parseURL(host.jdbcUrl(), new Properties()).getProperty("PGHOST"))
                .isEqualTo("hé");
        PgUrl path = parse("postgres://h/db%s".formatted(e));
        assertThat(path.jdbcUrl()).isEqualTo("jdbc:postgresql://h:5432/db%C3%A9");
        assertThat(org.postgresql.Driver.parseURL(path.jdbcUrl(), new Properties()).getProperty("PGDBNAME"))
                .isEqualTo("dbé");
        assertThat(parse("postgres://h/db?my_param%s=v".formatted(e)).properties().getProperty("options"))
                .isEqualTo("-c my_paramé=v");
        assertThat(parse("postgres://h/db?application_name=%s".formatted(e)).properties()
                .getProperty("ApplicationName")).isEqualTo("é");
        assertThat(parse("postgres://h/x?dbname=db%s".formatted(e)).jdbcUrl())
                .isEqualTo("jdbc:postgresql://h:5432/db%C3%A9");
        // A valid three-byte and four-byte escape decode too (U+20AC, U+1F600).
        assertThat(parse("postgres://h/db?application_name=%e2%82%ac%f0%9f%98%80").properties()
                .getProperty("ApplicationName")).isEqualTo("€😀");

        // Controls: a query pair with an ordinary bad escape is dropped as url.Query drops it, so the later pair for
        // the same key wins (the first value wins otherwise); a bad escape after a non-UTF-8 one also drops the pair,
        // because Go's unescape fails on it too. A pair whose escapes are well-formed but not UTF-8 still fails.
        for (String dropped : new String[] {"application_name=%zz", "application_name=%z", "application_name=%",
                "%zz=x", "application_name=%ff%zz", "%ff%zz=x"}) {
            String url = "postgres://h/db?" + dropped + "&application_name=ok";
            assertThat(parse(url).properties().getProperty("ApplicationName")).as(url).isEqualTo("ok");
        }
        assertThat(parse("postgres://h/db?application_name=%zz").properties().getProperty("ApplicationName"))
                .isEmpty();
        assertFailsAsNotUtf8("postgres://h/db?application_name=%zz&application_name=%ff");
        assertFailsAsNotUtf8("postgres://h/db?application_name=ok&application_name=%ff");
        assertFailsAsNotUtf8("postgres://h/db?%zz=x&k%ff=v");

        // Controls: outside the query an ordinary bad escape is still the plain URL error, not this one.
        for (String bad : new String[] {"postgres://u%zz@h/db", "postgres://h/db%zz", "postgres://h%zz/db"}) {
            assertThatThrownBy(() -> parse(bad)).as(bad).isInstanceOfSatisfying(PgUrl.ParseFailure.class, f -> {
                assertThat(f.errorClass()).as(bad).isEqualTo("url");
                assertThat(f.getMessage()).as(bad).startsWith("invalid URL escape");
            });
        }

        // The fragment is dropped (pgconn never reads it), so bytes there that are not UTF-8 do not fail.
        for (String escape : NOT_UTF8) {
            String url = "postgres://u:p@h/db?application_name=a#f" + escape;
            PgUrl u = parse(url);
            assertThat(u.jdbcUrl()).as(url).isEqualTo("jdbc:postgresql://h:5432/db");
            assertThat(u.properties().getProperty("user")).as(url).isEqualTo("u");
            assertThat(u.properties().getProperty("password")).as(url).isEqualTo("p");
            assertThat(u.properties().getProperty("ApplicationName")).as(url).isEqualTo("a");
        }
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
