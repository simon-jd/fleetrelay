package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.TreeMap;
import org.junit.jupiter.api.Test;

/**
 * Each row is one input from {@code pgurlgen.go.txt} and the result {@code pgxpool.ParseConfig} produced for it.
 * The Java side reads both from the golden, so the table cannot drift.
 *
 * <p>An accepted row is compared twice: {@link PgUrl.Built#canonical} against Go's fields, and the driver's view of
 * the output against Go's fields. The driver's view is what {@code org.postgresql.Driver.parseURL} reads from the
 * JDBC URL and the properties (host, port, database, user, password, sslmode with the trust anchor it verifies
 * against, connectTimeout, ApplicationName, targetServerType, currentSchema), and the {@code options} property split
 * back the way the server splits it.
 */
class PgUrlDifferentialTest {

    /** Paths the Go helper writes while it runs; Java reads them through {@link PgUrl.Sources#withFiles}. */
    static final String ROOT_CA = "/tmp/fleetrelay-p3-2-root.crt";
    static final String NOT_CERT = "/tmp/fleetrelay-p3-2-notcert.crt";
    static final String CLIENT_CERT = "/tmp/fleetrelay-p3-2-client.crt";
    static final String CLIENT_KEY = "/tmp/fleetrelay-p3-2-client.key";

    private static final String SPACE = " \t\n\r\u000B\f";

    @Test
    void everyRowMatchesPgxOrARecordedRejection() throws Exception {
        List<Row> rows = rows();
        assertThat(rows.size()).isGreaterThanOrEqualTo(200);
        for (String prefix : new String[] {"url-", "kv-", "env-", "pool-", "pgx-", "closed-", "bad-"}) {
            assertThat(rows).as(prefix).anyMatch(row -> row.id.startsWith(prefix));
        }
        Map<String, byte[]> files = files();
        int compared = 0;
        int verifyFullRows = 0;
        for (Row row : rows) {
            assertThat(row.dsn + row.env).as(row.id + " must not use the injected OS user").doesNotContain("dbuser");
            PgUrl.Sources sources = new PgUrl.Sources(row.env, row.hostDirs, "dbuser", null, null, null, null)
                    .withFiles(files);
            if (row.java.equals("same") && row.body.startsWith("reject\n")) {
                PgUrl.ParseFailure failure = org.assertj.core.api.Assertions.catchThrowableOfType(
                        () -> PgUrl.build(row.dsn, sources), PgUrl.ParseFailure.class);
                assertThat(failure).as(row.id).isNotNull();
                assertThat(failure.errorClass()).as(row.id).isEqualTo(field(row.body, "class"));
            } else if (row.java.equals("same")) {
                PgUrl.Built built = PgUrl.build(row.dsn, sources);
                assertThat(built.canonical).as(row.id).isEqualTo(row.body);
                assertThat(driverView(built.url)).as(row.id + " driver view").isEqualTo(goView(row.body));
                boolean verifyFull = field(row.body, "sslmode").equals("verify-full");
                Properties driver = PgUrlAndSqlTest.driverAtLogin(built.url);
                assertThat(driver.getProperty("sslhostnameverifier")).as(row.id)
                        .isEqualTo(verifyFull ? GoHostnameVerifier.class.getName() : null);
                if (verifyFull) {
                    verifyFullRows++;
                }
                checkPool(row, built);
                compared++;
            } else if (row.java.startsWith("reject:")) {
                String setting = row.java.substring("reject:".length());
                assertThatThrownBy(() -> PgUrl.build(row.dsn, sources)).as(row.id)
                        .isInstanceOf(PgUrl.ParseFailure.class)
                        .hasMessageContaining(setting);
            } else if (row.java.equals("extension")) {
                assertThat(row.body).as(row.id + ": Go rejects the extension").startsWith("reject\n");
                assertThat(PgUrl.build(row.dsn, sources).url.jdbcUrl()).as(row.id).isEqualTo(row.dsn);
            } else {
                throw new AssertionError(row.id);
            }
        }
        assertThat(verifyFullRows).isPositive();
        assertThat(compared).isGreaterThanOrEqualTo(100);
    }

    /** pgconn {@code defaultHost}: first existing candidate, then {@code localhost}. */
    @Test
    void defaultHostFollowsThePgconnCandidateOrder() {
        assertThat(PgUrl.defaultHost(List.of("/var/run/postgresql", "/private/tmp", "/tmp")))
                .isEqualTo("/var/run/postgresql");
        assertThat(PgUrl.defaultHost(List.of("/private/tmp", "/tmp"))).isEqualTo("/private/tmp");
        assertThat(PgUrl.defaultHost(List.of("/tmp"))).isEqualTo("/tmp");
        assertThat(PgUrl.defaultHost(List.of())).isEqualTo("localhost");

        PgUrl.Built open = PgUrl.build("postgres:///fleetdb", PgUrl.Sources.test(Map.of(), List.of()));
        assertThat(open.canonical).contains("host=localhost\n");
        assertThat(open.url.jdbcUrl()).isEqualTo("jdbc:postgresql://localhost:5432/fleetdb");
        assertThatThrownBy(() -> PgUrl.build("postgres:///fleetdb", PgUrl.Sources.test(Map.of(), List.of("/tmp"))))
                .isInstanceOf(PgUrl.ParseFailure.class)
                .hasMessage("host");
        assertThatThrownBy(() -> PgUrl.build("postgres:///fleetdb",
                PgUrl.Sources.test(Map.of(), List.of("/var/run/postgresql", "/tmp"))))
                .isInstanceOf(PgUrl.ParseFailure.class)
                .hasMessage("host");
    }

    /**
     * An explicit passfile, and a present default passfile with no password, both name {@code passfile}. The home
     * TLS files follow pgconn's defaults: a default {@code root.crt} is read while parsing (even for
     * {@code disable}), and a default client pair fails closed outside {@code disable}.
     */
    @Test
    void passfileAndHomeTlsDefaultsAreInjectable() throws Exception {
        String passfile = "/tmp/fleetrelay-p3-2-pgpass";
        PgUrl.Sources present = new PgUrl.Sources(Map.of(), List.of(), "dbuser", passfile, null, null, null);
        assertThatThrownBy(() -> PgUrl.build("postgres://db.example/fleet", present))
                .isInstanceOf(PgUrl.ParseFailure.class)
                .hasMessage("passfile")
                .hasMessageNotContaining(passfile);
        PgUrl.Built withPassword = PgUrl.build("postgres://db.example/fleet?password=pgurl_pw", present);
        assertThat(withPassword.url.properties().getProperty("password")).isEqualTo("pgurl_pw");

        String cert = "/tmp/fleetrelay-p3-2-home.crt";
        String key = "/tmp/fleetrelay-p3-2-home.key";
        String root = "/tmp/fleetrelay-p3-2-home-root.crt";
        byte[] ca = files().get(ROOT_CA);
        PgUrl.Sources all = new PgUrl.Sources(Map.of(), List.of(), "dbuser", null, cert, key, root)
                .withFiles(Map.of(root, ca));
        Properties disabled = PgUrl.build("postgres://db.example/fleet?sslmode=disable", all).url.properties();
        assertThat(disabled.getProperty("sslrootcert")).isEqualTo(root);
        assertThat(disabled.getProperty("sslcert")).isNull();
        assertThat(disabled.getProperty("sslkey")).isNull();
        assertThatThrownBy(() -> PgUrl.build("postgres://db.example/fleet", all))
                .isInstanceOf(PgUrl.ParseFailure.class)
                .hasMessageContaining("sslcert")
                .hasMessageNotContaining(cert);
        Properties explicitDisabled = PgUrl.build("postgres://db.example/fleet?sslmode=disable&sslcert=explicit.crt",
                all).url.properties();
        assertThat(explicitDisabled.getProperty("sslcert")).isNull();

        PgUrl.Sources rootOnly = new PgUrl.Sources(Map.of(), List.of(), "dbuser", null, null, null, root)
                .withFiles(Map.of(root, ca));
        Properties prefer = PgUrl.build("postgres://db.example/fleet", rootOnly).url.properties();
        assertThat(prefer.getProperty("sslrootcert")).isEqualTo(root);
        assertThat(prefer.getProperty("sslmode")).isNull();
        Properties require = PgUrl.build("postgres://db.example/fleet?sslmode=require", rootOnly).url.properties();
        assertThat(require.getProperty("sslmode")).isEqualTo("verify-ca");

        PgUrl.Sources unreadable = new PgUrl.Sources(Map.of(), List.of(), "dbuser", null, null, null, root);
        assertThatThrownBy(() -> PgUrl.build("postgres://db.example/fleet?sslmode=disable", unreadable))
                .isInstanceOf(PgUrl.ParseFailure.class)
                .hasMessageContaining("sslrootcert")
                .hasMessageNotContaining(root);
    }

    /**
     * pgconn verifies {@code verify-ca} and {@code verify-full} against Go's system pool when there is no
     * {@code sslrootcert}; the driver would read its own home {@code root.crt}. The driver's default client pair
     * ({@code postgresql.crt} with {@code postgresql.pk8}) is presented by the driver and never by pgconn. Both fail
     * closed and name the setting, after every check pgx makes itself.
     */
    @Test
    void trustAnchorsAndTheDriverDefaultPairFailClosed() throws Exception {
        PgUrl.Sources none = PgUrl.Sources.test(Map.of(), List.of());
        for (String dsn : new String[] {"postgres://db.example/fleet?sslmode=verify-ca",
                "postgres://db.example/fleet?sslmode=verify-full",
                "postgres://db.example/fleet?sslnegotiation=direct&sslmode=verify-full",
                "host=db.example dbname=fleet sslmode=verify-ca"}) {
            PgUrl.ParseFailure failure = org.assertj.core.api.Assertions.catchThrowableOfType(
                    () -> PgUrl.build(dsn, none), PgUrl.ParseFailure.class);
            assertThat(failure).as(dsn).isNotNull();
            assertThat(failure.errorClass()).as(dsn).isEqualTo("sslrootcert");
            assertThat(failure).as(dsn).hasMessageContaining("sslrootcert");
        }
        PgUrl.ParseFailure fromEnv = org.assertj.core.api.Assertions.catchThrowableOfType(
                () -> PgUrl.build("postgres://db.example/fleet",
                        PgUrl.Sources.test(Map.of("PGSSLMODE", "verify-full"), List.of())),
                PgUrl.ParseFailure.class);
        assertThat(fromEnv).isNotNull();
        assertThat(fromEnv.errorClass()).isEqualTo("sslrootcert");

        // The home root.crt is pgconn's default sslrootcert: Go verifies with that file and the driver receives it.
        String root = "/tmp/fleetrelay-p3-2-home-root.crt";
        PgUrl.Sources rootOnly = new PgUrl.Sources(Map.of(), List.of(), "dbuser", null, null, null, root)
                .withFiles(Map.of(root, files().get(ROOT_CA)));
        PgUrl.Built verified = PgUrl.build("postgres://db.example/fleet?sslmode=verify-full", rootOnly);
        assertThat(verified.url.properties().getProperty("sslrootcert")).isEqualTo(root);
        assertThat(verified.canonical).contains("sslmode=verify-full\ntls_roots=file\n");
        assertThat(PgUrl.build("postgres://db.example/fleet?sslmode=require", none).canonical)
                .contains("sslmode=require\ntls_roots=none\n");

        PgUrl.Sources driverPair = none.withDriverClientPair();
        for (String dsn : new String[] {"postgres://db.example/fleet", "postgres://db.example/fleet?sslmode=require",
                "postgres://db.example/fleet?sslmode=allow"}) {
            PgUrl.ParseFailure failure = org.assertj.core.api.Assertions.catchThrowableOfType(
                    () -> PgUrl.build(dsn, driverPair), PgUrl.ParseFailure.class);
            assertThat(failure).as(dsn).isNotNull();
            assertThat(failure.errorClass()).as(dsn).isEqualTo("tls");
            assertThat(failure).as(dsn).hasMessageContaining("sslcert").hasMessageNotContaining("/");
        }
        assertThat(PgUrl.build("postgres://db.example/fleet?sslmode=disable", driverPair).url.properties()
                .getProperty("sslcert")).isNull();
        assertThat(driverPair.withFiles(Map.of()).driverClientPair).isTrue();
        java.nio.file.Path dir = java.nio.file.Files.createTempDirectory("pgurl-home");
        try {
            assertThat(PgUrl.Sources.driverDefaultPair(dir)).isFalse();
            java.nio.file.Files.writeString(dir.resolve("postgresql.crt"), "");
            assertThat(PgUrl.Sources.driverDefaultPair(dir)).isFalse();
            java.nio.file.Files.writeString(dir.resolve("postgresql.key"), "");
            assertThat(PgUrl.Sources.driverDefaultPair(dir)).isFalse();
            java.nio.file.Files.writeString(dir.resolve("postgresql.pk8"), "");
            assertThat(PgUrl.Sources.driverDefaultPair(dir)).isTrue();
            java.nio.file.Files.delete(dir.resolve("postgresql.crt"));
            assertThat(PgUrl.Sources.driverDefaultPair(dir)).isFalse();
        } finally {
            for (String name : new String[] {"postgresql.crt", "postgresql.key", "postgresql.pk8"}) {
                java.nio.file.Files.deleteIfExists(dir.resolve(name));
            }
            java.nio.file.Files.delete(dir);
        }

        // An input pgx rejects keeps pgx's class.
        for (String dsn : new String[] {"postgres://db.example/fleet?sslmode=verify-full&target_session_attrs=bad",
                "postgres://db.example/fleet?passfile=/x&target_session_attrs=bad"}) {
            PgUrl.ParseFailure failure = org.assertj.core.api.Assertions.catchThrowableOfType(
                    () -> PgUrl.build(dsn, none), PgUrl.ParseFailure.class);
            assertThat(failure).as(dsn).isNotNull();
            assertThat(failure.errorClass()).as(dsn).isEqualTo("target-session-attrs");
        }
        // pgx accepts these TLS settings and then rejects the pool size, so the pool check's class wins over the
        // settings Java fails closed on.
        String poolClass = org.assertj.core.api.Assertions.catchThrowableOfType(
                () -> PgUrl.build("postgres://db.example/fleet?pool_max_conns=0", none), PgUrl.ParseFailure.class)
                .errorClass();
        for (String dsn : new String[] {"postgres://db.example/fleet?sslsni=0&pool_max_conns=0",
                "postgres://db.example/fleet?sslmode=verify-full&pool_max_conns=0"}) {
            PgUrl.ParseFailure failure = org.assertj.core.api.Assertions.catchThrowableOfType(
                    () -> PgUrl.build(dsn, none), PgUrl.ParseFailure.class);
            assertThat(failure).as(dsn).isNotNull();
            assertThat(failure.errorClass()).as(dsn).isEqualTo(poolClass).isNotIn("sslsni", "sslrootcert");
        }
    }

    /** {@code AppendCertsFromPEM}: a CERTIFICATE block without headers that parses; anything else is no CA. */
    @Test
    void caFileNeedsAParsablePemCertificate() throws Exception {
        byte[] ca = files().get(ROOT_CA);
        String pem = new String(ca, StandardCharsets.US_ASCII);
        assertThat(PgUrl.hasPemCertificate(ca)).isTrue();
        assertThat(PgUrl.hasPemCertificate(("junk\n" + pem + "trailer\n").getBytes(StandardCharsets.US_ASCII))).isTrue();
        assertThat(PgUrl.hasPemCertificate("not a certificate\n".getBytes(StandardCharsets.US_ASCII))).isFalse();
        assertThat(PgUrl.hasPemCertificate(pem.replace("CERTIFICATE", "PRIVATE KEY").getBytes(StandardCharsets.US_ASCII)))
                .isFalse();
        String headers = pem.replace("-----BEGIN CERTIFICATE-----\n", "-----BEGIN CERTIFICATE-----\nProc-Type: 4\n\n");
        assertThat(PgUrl.hasPemCertificate(headers.getBytes(StandardCharsets.US_ASCII))).isFalse();
        String broken = pem.replaceFirst("\n[A-Za-z0-9+/]{8}", "\n!!!!!!!!");
        assertThat(PgUrl.hasPemCertificate(broken.getBytes(StandardCharsets.US_ASCII))).isFalse();
    }

    /** Values escaped for {@code options} come back unchanged through the server's split. */
    @Test
    void optionValuesSurviveTheServerSplit() {
        for (String value : new String[] {"a b", "a\\b", "a\tb", "a\\ b", "\\", " lead", "trail ", "a\u000Bb\fc\rd\ne"}) {
            String option = "-c k=" + PgUrl.escapeOptionValue(value);
            assertThat(serverSplit(option)).as(value).containsExactly("-c", "k=" + value);
        }
    }

    private static void checkPool(Row row, PgUrl.Built built) {
        if (field(built.canonical, "pool_max_conns").equals("default")) {
            assertThat(built.url.maxPoolSize()).as(row.id).isEqualTo(Math.max(4, PgUrl.cpuCount()));
        } else {
            assertThat(built.url.maxPoolSize()).as(row.id)
                    .isEqualTo(Integer.parseInt(field(built.canonical, "pool_max_conns")));
        }
        assertThat(built.url.minPoolSize()).as(row.id)
                .isEqualTo(Integer.parseInt(field(built.canonical, "pool_min_conns")));
        long life = Long.parseLong(field(built.canonical, "pool_max_conn_lifetime_ns"));
        long idle = Long.parseLong(field(built.canonical, "pool_max_conn_idle_time_ns"));
        if (life >= 30_000_000_000L) {
            assertThat(built.url.maxLifetimeMs()).as(row.id).isEqualTo(life / 1_000_000L);
        } else {
            assertThat(built.url.maxLifetimeMs()).as(row.id).isZero();
        }
        if (idle >= 10_000_000_000L) {
            assertThat(built.url.idleTimeoutMs()).as(row.id).isEqualTo(idle / 1_000_000L);
        } else {
            assertThat(built.url.idleTimeoutMs()).as(row.id).isZero();
        }
    }

    /** The fields a server sees, from the driver's own parse of the output. */
    private static String driverView(PgUrl url) throws Exception {
        Properties seen = org.postgresql.Driver.parseURL(url.jdbcUrl(), url.properties());
        assertThat(seen).as(url.jdbcUrl()).isNotNull();
        List<String> hosts = new ArrayList<>();
        for (String h : seen.getProperty("PGHOST").split(",", -1)) {
            hosts.add(h.startsWith("[") && h.endsWith("]") ? h.substring(1, h.length() - 1) : h);
        }
        String user = seen.getProperty("user", "");
        String password = seen.getProperty("password", "");
        String target = switch (seen.getProperty("targetServerType", "any")) {
            case "any" -> "any";
            case "primary" -> "read-write";
            case "secondary" -> "read-only";
            default -> "unmapped " + seen.getProperty("targetServerType");
        };
        StringBuilder b = new StringBuilder();
        line(b, "host", String.join(",", hosts));
        line(b, "port", seen.getProperty("PGPORT"));
        String database = seen.getProperty("PGDBNAME", "");
        line(b, "database", database.equals("dbuser") ? "os-user" : database);
        line(b, "user", user.equals("dbuser") ? "os-user" : user);
        line(b, "password_set", password.isEmpty() ? "false" : "true");
        line(b, "password_sha256", password.isEmpty() ? "" : PgUrl.sha256(password));
        String mode = seen.getProperty("sslmode", "prefer");
        line(b, "sslmode", mode);
        // The driver verifies only in the verify modes. Without sslrootcert it reads root.crt from the account's
        // .postgresql directory, which is neither Go's file nor Go's system pool.
        boolean verifies = mode.equals("verify-ca") || mode.equals("verify-full");
        line(b, "tls_roots", !verifies ? "none" : seen.getProperty("sslrootcert") != null ? "file" : "driver-home-root");
        // Unset connectTimeout is the driver's own default; pgx dials without one (package doc, residual risks).
        line(b, "connect_timeout_s", seen.getProperty("connectTimeout", "0"));
        line(b, "application_name", seen.getProperty("ApplicationName", "<driver default>"));
        line(b, "target_session_attrs", target);
        Effective effective = new Effective();
        effective.apply(seen.getProperty("options", ""));
        String schema = seen.getProperty("currentSchema");
        if (schema != null) {
            effective.settings.put("search_path", schema);
        }
        effective.render(b);
        return b.toString();
    }

    /** Go's fields, with the runtime parameters as the server applies them: options first, explicit ones after. */
    private static String goView(String body) {
        StringBuilder b = new StringBuilder();
        for (String key : new String[] {"host", "port", "database", "user", "password_set", "password_sha256", "sslmode",
                "tls_roots", "connect_timeout_s", "application_name", "target_session_attrs"}) {
            String value = field(body, key);
            // pgx omits an empty database from the startup message and the server uses the user name; the driver
            // writes the user name itself.
            if (key.equals("database") && value.isEmpty()) {
                value = field(body, "user");
            }
            line(b, key, value);
        }
        Map<String, String> runtime = new LinkedHashMap<>();
        for (String l : body.split("\n", -1)) {
            if (l.startsWith("runtime ")) {
                String kv = l.substring("runtime ".length());
                int eq = kv.indexOf('=');
                runtime.put(kv.substring(0, eq), kv.substring(eq + 1));
            }
        }
        Effective effective = new Effective();
        if (runtime.containsKey("options")) {
            effective.apply(runtime.get("options"));
        }
        for (Map.Entry<String, String> e : runtime.entrySet()) {
            if (!e.getKey().equals("options")) {
                effective.settings.put(e.getKey(), e.getValue());
            }
        }
        effective.render(b);
        return b.toString();
    }

    /** Server settings from {@code options}: {@code -c name=value}, {@code -cname=value}, {@code --name=value}. */
    private static final class Effective {
        final TreeMap<String, String> settings = new TreeMap<>();
        final List<String> other = new ArrayList<>();

        void apply(String options) {
            List<String> args = serverSplit(options);
            for (int i = 0; i < args.size(); i++) {
                String arg = args.get(i);
                String setting;
                if (arg.equals("-c") && i + 1 < args.size()) {
                    setting = args.get(++i);
                } else if (arg.startsWith("-c") && arg.length() > 2) {
                    setting = arg.substring(2);
                } else if (arg.startsWith("--") && arg.length() > 2) {
                    setting = arg.substring(2);
                } else {
                    other.add(arg);
                    continue;
                }
                int eq = setting.indexOf('=');
                String name = (eq < 0 ? setting : setting.substring(0, eq)).replace('-', '_');
                settings.put(name, eq < 0 ? "" : setting.substring(eq + 1));
            }
        }

        void render(StringBuilder b) {
            for (Map.Entry<String, String> e : settings.entrySet()) {
                b.append("setting ").append(e.getKey()).append('=').append(e.getValue()).append('\n');
            }
            for (String o : other) {
                b.append("option ").append(o).append('\n');
            }
        }
    }

    /** The server's {@code pg_split_opts}, written independently of {@link PgUrl#splitOptions}. */
    private static List<String> serverSplit(String s) {
        List<String> out = new ArrayList<>();
        StringBuilder cur = null;
        boolean escape = false;
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (cur == null) {
                if (SPACE.indexOf(c) >= 0) {
                    continue;
                }
                cur = new StringBuilder();
            }
            if (!escape && SPACE.indexOf(c) >= 0) {
                out.add(cur.toString());
                cur = null;
            } else if (!escape && c == '\\') {
                escape = true;
            } else {
                escape = false;
                cur.append(c);
            }
        }
        if (cur != null) {
            out.add(cur.toString());
        }
        return out;
    }

    private static Map<String, byte[]> files() throws Exception {
        byte[] ca;
        try (InputStream in = PgUrlDifferentialTest.class.getResourceAsStream("/pgurl-test-ca.crt")) {
            assertThat(in).isNotNull();
            ca = in.readAllBytes();
        }
        return Map.of(
                ROOT_CA, ca,
                CLIENT_CERT, ca,
                CLIENT_KEY, "not read: the client pair fails closed first\n".getBytes(StandardCharsets.US_ASCII),
                NOT_CERT, "not a certificate\n".getBytes(StandardCharsets.US_ASCII));
    }

    private static List<Row> rows() throws Exception {
        String text;
        try (InputStream in = PgUrlDifferentialTest.class.getResourceAsStream("/go-fixtures/pgurl.txt")) {
            assertThat(in).isNotNull();
            text = new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
        List<String> lines = List.of(text.split("\n", -1));
        assertThat(lines.get(0)).startsWith("count:");
        int count = Integer.parseInt(lines.get(0).substring("count:".length()));
        List<Row> rows = new ArrayList<>();
        int i = 1;
        while (i < lines.size()) {
            if (lines.get(i).isEmpty()) {
                break;
            }
            assertThat(lines.get(i)).isEqualTo("ROW");
            i++;
            String id = value(lines.get(i++), "id:");
            String dirs = value(lines.get(i++), "host_dirs:");
            String java = value(lines.get(i++), "java:");
            String dsn = value(lines.get(i++), "dsn:");
            Map<String, String> env = new LinkedHashMap<>();
            while (!lines.get(i).equals("GO")) {
                String envLine = value(lines.get(i++), "env:");
                int eq = envLine.indexOf('=');
                env.put(envLine.substring(0, eq), envLine.substring(eq + 1));
            }
            i++;
            StringBuilder body = new StringBuilder();
            while (!lines.get(i).equals("END")) {
                body.append(lines.get(i++)).append('\n');
            }
            i++;
            List<String> hostDirs = dirs.isEmpty() ? List.of() : List.of(dirs);
            rows.add(new Row(id, dsn, java, env, hostDirs, body.toString()));
        }
        assertThat(rows).hasSize(count);
        return rows;
    }

    private static void line(StringBuilder b, String key, String value) {
        b.append(key).append('=').append(value).append('\n');
    }

    private static String value(String line, String prefix) {
        assertThat(line).startsWith(prefix);
        return line.substring(prefix.length());
    }

    private static String field(String body, String key) {
        String prefix = key + "=";
        for (String line : body.split("\n", -1)) {
            if (line.startsWith(prefix)) {
                return line.substring(prefix.length());
            }
        }
        throw new AssertionError(key);
    }

    private record Row(String id, String dsn, String java, Map<String, String> env, List<String> hostDirs, String body) {
    }
}
