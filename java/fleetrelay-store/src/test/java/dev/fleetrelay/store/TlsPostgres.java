package dev.fleetrelay.store;

import static org.junit.jupiter.api.Assertions.fail;

import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.KeyStore;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Properties;
import java.util.UUID;
import java.util.concurrent.TimeUnit;
import java.util.stream.Stream;
import org.junit.jupiter.api.Assumptions;
import org.testcontainers.DockerClientFactory;
import org.testcontainers.containers.Container;
import org.testcontainers.images.builder.Transferable;
import org.testcontainers.postgresql.PostgreSQLContainer;

/**
 * A PostgreSQL container with TLS on, for the store's TLS cases. The server certificate is a self-signed EC
 * certificate made at run time with the test JDK's {@code keytool} and handed to the container from memory as PEM
 * (certificate and PKCS#8 key); nothing is written to the repository and the keystore file is deleted at once. The
 * key's PEM label is assembled at run time, so this source holds no key-shaped line. Migrations are applied to the
 * {@code public} schema. Docker is required: without it the cases skip, and fail under
 * {@code FLEETRELAY_REQUIRE_INTEGRATION=1}.
 */
final class TlsPostgres implements AutoCloseable {

    private final PostgreSQLContainer container;
    final int port;

    private TlsPostgres(PostgreSQLContainer container) {
        this.container = container;
        this.port = container.getMappedPort(5432);
    }

    static TlsPostgres start() {
        return start(false, null);
    }

    static TlsPostgres start(boolean dnsSan, Path rootCert) {
        boolean require = "1".equals(System.getenv("FLEETRELAY_REQUIRE_INTEGRATION"));
        boolean docker;
        try {
            docker = DockerClientFactory.instance().isDockerAvailable();
        } catch (RuntimeException e) {
            docker = false;
        }
        if (!docker) {
            if (require) {
                fail("Docker is required for the TLS PostgreSQL cases");
            }
            Assumptions.abort("TLS PostgreSQL cases require Docker");
        }
        String name = "frj-p33-tlspg-" + UUID.randomUUID().toString().substring(0, 8);
        PostgreSQLContainer c = new PostgreSQLContainer(PostgresFixture.POSTGRES_IMAGE)
                .withCreateContainerCmdModifier(cmd -> cmd.withName(name));
        try {
            c.start();
            TlsPostgres pg = new TlsPostgres(c);
            pg.enableTls(dnsSan, rootCert);
            pg.migrate();
            return pg;
        } catch (Exception | Error e) {
            c.stop();
            if (e instanceof RuntimeException r) {
                throw r;
            }
            if (e instanceof Error err) {
                throw err;
            }
            throw new IllegalStateException(e);
        }
    }

    /** {@code postgres://} URL to the server through {@code port} ({@link #port} for a direct connection). */
    String url(int via, String sslmode, String extra) {
        return url("127.0.0.1", via, sslmode, extra);
    }

    String url(String host, int via, String sslmode, String extra) {
        return "postgres://" + container.getUsername() + ":" + container.getPassword() + "@" + host + ":" + via + "/"
                + container.getDatabaseName() + "?sslmode=" + sslmode + extra;
    }

    String jdbcUrl(Path root) {
        return "jdbc:postgresql://localhost:" + port + "/" + container.getDatabaseName()
                + "?user=" + container.getUsername() + "&password=" + container.getPassword()
                + "&sslrootcert=" + root.toUri().getRawPath();
    }

    /** A direct connection with TLS off (set-up and checks only). */
    Connection direct() throws SQLException {
        Properties p = new Properties();
        p.setProperty("user", container.getUsername());
        p.setProperty("password", container.getPassword());
        p.setProperty("sslmode", "disable");
        return DriverManager.getConnection("jdbc:postgresql://127.0.0.1:" + port + "/" + container.getDatabaseName(),
                p);
    }

    long count(String sql, String arg) throws SQLException {
        try (Connection c = direct(); var st = c.prepareStatement(sql)) {
            st.setString(1, arg);
            try (ResultSet rs = st.executeQuery()) {
                rs.next();
                return rs.getLong(1);
            }
        }
    }

    private void enableTls(boolean dnsSan, Path rootCert) throws Exception {
        byte[][] pem = selfSigned(dnsSan);
        if (rootCert != null) {
            Files.write(rootCert, pem[0]);
        }
        container.copyFileToContainer(Transferable.of(pem[0], 0644), "/var/lib/postgresql/server.crt");
        container.copyFileToContainer(Transferable.of(pem[1], 0600), "/var/lib/postgresql/server.key");
        Container.ExecResult r = container.execInContainerWithUser("root", "sh", "-c",
                "chown postgres:postgres /var/lib/postgresql/server.crt /var/lib/postgresql/server.key"
                        + " && chmod 600 /var/lib/postgresql/server.key");
        if (r.getExitCode() != 0) {
            throw new IllegalStateException("chown/chmod failed: " + r.getStderr());
        }
        try (Connection c = direct(); Statement st = c.createStatement()) {
            st.execute("ALTER SYSTEM SET ssl_cert_file = '/var/lib/postgresql/server.crt'");
            st.execute("ALTER SYSTEM SET ssl_key_file = '/var/lib/postgresql/server.key'");
            st.execute("ALTER SYSTEM SET ssl = on");
            st.execute("SELECT pg_reload_conf()");
        }
        long until = System.nanoTime() + TimeUnit.SECONDS.toNanos(20);
        while (true) {
            try (Connection c = direct(); Statement st = c.createStatement();
                    ResultSet rs = st.executeQuery("SHOW ssl")) {
                rs.next();
                if ("on".equals(rs.getString(1))) {
                    return;
                }
            }
            if (System.nanoTime() > until) {
                throw new IllegalStateException("ssl did not turn on");
            }
            Thread.sleep(100);
        }
    }

    private void migrate() throws IOException, SQLException {
        Path dir = PostgresFixture.migrationsDir();
        List<Path> ups;
        try (Stream<Path> files = Files.list(dir)) {
            ups = files.filter(f -> f.getFileName().toString().endsWith(".up.sql")).sorted().toList();
        }
        try (Connection c = direct(); Statement st = c.createStatement()) {
            for (Path up : ups) {
                st.execute(Files.readString(up));
            }
        }
    }

    /** {certificate PEM, PKCS#8 key PEM} of a fresh self-signed EC certificate, CN=localhost, valid 2 days. */
    private static byte[][] selfSigned(boolean dnsSan) throws Exception {
        Path dir = Files.createTempDirectory("frj-p33-tls");
        Path store = dir.resolve("server.p12");
        String pass = UUID.randomUUID().toString();
        try {
            List<String> args = new ArrayList<>(List.of(Path.of(System.getProperty("java.home"), "bin", "keytool").toString(),
                    "-genkeypair", "-alias", "pg", "-keyalg", "EC", "-groupname", "secp256r1", "-dname",
                    "CN=localhost", "-validity", "2", "-storetype", "PKCS12", "-keystore", store.toString(),
                    "-storepass", pass, "-keypass", pass));
            if (dnsSan) {
                args.addAll(List.of("-ext", "SAN=dns:localhost"));
            }
            Process p = new ProcessBuilder(args).redirectErrorStream(true).start();
            String out = new String(p.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
            if (!p.waitFor(60, TimeUnit.SECONDS) || p.exitValue() != 0) {
                throw new IllegalStateException("keytool failed: " + out);
            }
            KeyStore ks = KeyStore.getInstance("PKCS12");
            try (InputStream in = Files.newInputStream(store)) {
                ks.load(in, pass.toCharArray());
            }
            byte[] cert = ks.getCertificate("pg").getEncoded();
            byte[] key = ks.getKey("pg", pass.toCharArray()).getEncoded();
            return new byte[][] {pem("CERTIFICATE", cert), pem("PRIVATE" + " KEY", key)};
        } finally {
            Files.deleteIfExists(store);
            Files.deleteIfExists(dir);
        }
    }

    private static byte[] pem(String label, byte[] der) {
        String body = Base64.getMimeEncoder(64, "\n".getBytes(StandardCharsets.US_ASCII)).encodeToString(der);
        return ("-----BEGIN " + label + "-----\n" + body + "\n-----END " + label + "-----\n")
                .getBytes(StandardCharsets.US_ASCII);
    }

    @Override
    public void close() {
        container.stop();
    }
}
