package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import dev.fleetrelay.core.model.Device;
import java.io.File;
import java.io.IOException;
import java.net.InetAddress;
import java.net.Socket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.time.Instant;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.TimeUnit;
import javax.net.SocketFactory;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.postgresql.PGEnvironment;
import org.postgresql.util.PSQLException;
import org.postgresql.util.PSQLState;

class VerifyFullHostnameIT {

    @TempDir
    Path dir;

    @Test
    void commonNameOnlyIsRefusedByVerifyFullAndTrustedByVerifyCa() {
        Path root = dir.resolve("root.crt");
        try (TlsPostgres pg = TlsPostgres.start(false, root)) {
            assertHostnameRefused(pg.url("localhost", pg.port, "verify-full", "&sslrootcert=" + root.toUri().getRawPath()));
            assertHostnameRefused(pg.jdbcUrl(root) + "&sslmode=verify-full&sslhostnameverifier=unused");
            try (PostgresStore store = connect(pg, "verify-ca", root)) {
                store.ping();
            }
        }
    }

    @Test
    void poolAndLeadershipFollowTheSameNamedService() throws Exception {
        Path root = dir.resolve("root.crt");
        Path service = dir.resolve("pg_service.conf");
        String key = PGEnvironment.ORG_POSTGRESQL_PGSERVICEFILE.getName();
        String previous = System.setProperty(key, service.toString());
        try (TlsPostgres pg = TlsPostgres.start(false, root)) {
            Files.writeString(service, "[fleet]\nsslmode=verify-ca\n");
            PgUrl url = PgUrl.parse(pg.jdbcUrl(root) + "&service=fleet");
            PgBounds bounds = PgBounds.DEFAULT;
            var pool = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url), 10);
            for (String mode : List.of("verify-ca", "verify-full", "verify-ca")) {
                Files.writeString(service, "[fleet]\nsslmode=" + mode + "\n");
                if (mode.equals("verify-full")) {
                    assertThatThrownBy(() -> {
                        try (var connection = pool.getConnection()) {
                            connection.isValid(1);
                        }
                    }).isInstanceOfSatisfying(PSQLException.class, VerifyFullHostnameIT::checkHostnameFailure);
                    assertThatThrownBy(() -> {
                        try (var leader = DispatcherLeadership.tryAcquire(url, bounds).orElseThrow()) {
                            leader.check();
                        }
                    }).rootCause().isInstanceOfSatisfying(PSQLException.class, VerifyFullHostnameIT::checkHostnameFailure);
                } else {
                    try (var connection = pool.getConnection();
                            var leader = DispatcherLeadership.tryAcquire(url, bounds).orElseThrow()) {
                        assertThat(connection.isValid(1)).isTrue();
                        leader.check();
                    }
                }
            }
        } finally {
            if (previous == null) {
                System.clearProperty(key);
            } else {
                System.setProperty(key, previous);
            }
        }
    }

    @Test
    void existingPoolKeepsItsDriverDefaultsAcrossPhysicalLogins() throws Exception {
        // Each data source owns a pgJDBC Driver. A new pool first logs in after the resource changes.
        Path config = Path.of("target/test-classes/org/postgresql/driverconfig.properties");
        byte[] previous = Files.exists(config) ? Files.readAllBytes(config) : null;
        try (TlsPostgres pg = TlsPostgres.start()) {
            String explicit = pg.url(pg.port, "disable", "");
            PgUrl url = PgUrl.parse(explicit.substring(0, explicit.indexOf('?')));
            Files.createDirectories(config.getParent());
            Files.writeString(config, "sslmode=disable\n");
            var pool = new PgPhysicalDataSource(url.jdbcUrl(), PgBounds.DEFAULT.poolProperties(url), 10);
            assertThat(usesTls(pool)).as("first physical login").isFalse();
            Files.writeString(config, "sslmode=require\n");
            var newPool = new PgPhysicalDataSource(url.jdbcUrl(), PgBounds.DEFAULT.poolProperties(url), 10);
            assertThat(usesTls(newPool)).as("new driver").isTrue();
            assertThat(usesTls(pool)).as("second physical login on original driver").isFalse();
        } finally {
            if (previous == null) {
                Files.deleteIfExists(config);
            } else {
                Files.write(config, previous);
            }
        }
    }

    @Test
    void cachedVerifyFullAndFactoryPrecedenceOnBothRoutes() throws Exception {
        // Isolate the registered DriverManager driver as well as its classpath resource.
        Path root = dir.resolve("root.crt");
        Path config = dir.resolve("org/postgresql/driverconfig.properties");
        Files.createDirectories(config.getParent());
        try (TlsPostgres pg = TlsPostgres.start(false, root)) {
            runIsolated(CachedLoginCheck.class, pg.jdbcUrl(root), config);
        }
    }

    @Test
    void classpathHostsAndUrlPortsConnectOnBothRoutes() throws Exception {
        Path config = dir.resolve("org/postgresql/driverconfig.properties");
        Files.createDirectories(config.getParent());
        Files.writeString(config, "PGHOST=localhost,127.0.0.1\n");
        try (TlsPostgres pg = TlsPostgres.start()) {
            String jdbc = pg.jdbcUrl(dir.resolve("root.crt")).replace("//localhost:" + pg.port + "/", "")
                    + "&port=" + pg.port + "," + pg.port + "&sslmode=disable";
            runIsolated(LayeredEndpointsCheck.class, jdbc, config);
        }
    }

    private void runIsolated(Class<?> check, String jdbc, Path config) throws Exception {
        Path log = dir.resolve(check.getSimpleName() + ".log");
        Process child = new ProcessBuilder(Path.of(System.getProperty("java.home"), "bin", "java").toString(),
                "-cp", dir + File.pathSeparator + System.getProperty("java.class.path"),
                check.getName(), jdbc, config.toString(), dir.toString())
                .redirectErrorStream(true).redirectOutput(log.toFile()).start();
        try {
            assertThat(child.waitFor(60, TimeUnit.SECONDS)).as("%s finished", check.getSimpleName()).isTrue();
            assertThat(child.exitValue()).as(Files.readString(log)).isZero();
        } finally {
            child.destroyForcibly();
            child.waitFor();
        }
    }

    public static class LayeredEndpointsCheck {
        public static void main(String[] args) throws Exception {
            PgUrl url = PgUrl.parse(args[0]);
            PgBounds bounds = PgBounds.DEFAULT;
            var pool = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url), 10);
            try (var connection = pool.getConnection()) {
                assertThat(connection.isValid(1)).isTrue();
            }
            try (var leader = DispatcherLeadership.tryAcquire(url, bounds).orElseThrow()) {
                leader.check();
            }
        }
    }

    public static class CachedLoginCheck {
        public static void main(String[] args) throws Exception {
            Path config = Path.of(args[1]);
            Path service = Path.of(args[2], "pg_service.conf");
            Files.writeString(service, "[fleet]\nApplicationName=cached_tls\n");
            System.setProperty(PGEnvironment.ORG_POSTGRESQL_PGSERVICEFILE.getName(), service.toString());
            String probeUrl = args[0] + "&socketFactory=" + LoginProbe.class.getName()
                    + "&ApplicationName=from-url&sslhostnameverifier=original";
            PgUrl implicit = PgUrl.parse(probeUrl);
            var probePool = new PgPhysicalDataSource(implicit.jdbcUrl(), PgBounds.DEFAULT.poolProperties(implicit), 10);
            try (var connection = probePool.getConnection()) {
                assertApplicationName(connection, "from-url");
                assertThat(LoginProbe.seen.getProperty("sslmode")).as("raw mode at physical dial").isNull();
                assertThat(LoginProbe.seen.getProperty("sslhostnameverifier")).isEqualTo("original");
            }
            Files.writeString(config, "sslmode=verify-full\nsocketFactory=" + PropertiesSocketFactory.class.getName()
                    + "\nsocketFactoryArg=first\n");
            PgUrl url = PgUrl.parse(args[0] + "&service=fleet");
            PgBounds bounds = PgBounds.DEFAULT;
            var pool = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url), 10);
            // Prime the registered driver outside FleetRelay. An existing driver can predate our first leadership login.
            try (var c = java.sql.DriverManager.getConnection(args[0] + "&sslmode=verify-ca")) {
                assertThat(c.isValid(1)).isTrue();
            }
            refusePool(pool);
            assertThat(PropertiesSocketFactory.lastArg).isEqualTo("first");

            Files.writeString(config, "sslmode=verify-ca\nsocketFactory=" + ArgSocketFactory.class.getName()
                    + "\nsocketFactoryArg=second\n");
            PropertiesSocketFactory.CONSTRUCTED.set(0);
            assertThatThrownBy(() -> {
                try (var leader = DispatcherLeadership.tryAcquire(url, bounds).orElseThrow()) {
                    leader.check();
                }
            }).rootCause().isInstanceOfSatisfying(PSQLException.class, VerifyFullHostnameIT::checkHostnameFailure);
            assertThat(PropertiesSocketFactory.CONSTRUCTED.get()).as("dedicated driver cached factory").isPositive();
            assertThat(PropertiesSocketFactory.lastArg).isEqualTo("first");
            refusePool(pool);
            // The pool selects its delegate per login. Its arguments still come from that driver's cache.
            assertThat(ArgSocketFactory.CONSTRUCTED.get()).as("pooled delegate from current resource").isPositive();
            assertThat(ArgSocketFactory.lastArg).isEqualTo("first");
            var newPool = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url), 10);
            assertThat(usesTls(newPool)).isTrue();
            assertThat(ArgSocketFactory.lastArg).isEqualTo("second");
            // Explicit URL options outrank the registered driver's cached factory, argument and mode.
            PgUrl override = PgUrl.parse(args[0] + "&service=fleet&sslmode=verify-ca&socketFactory="
                    + ArgSocketFactory.class.getName() + "&socketFactoryArg=url");
            try (var leader = DispatcherLeadership.tryAcquire(override, bounds).orElseThrow()) {
                leader.check();
            }
            assertThat(ArgSocketFactory.lastArg).isEqualTo("url");
            PgUrl live = PgUrl.parse(probeUrl + "&sslmode=verify-ca");
            try (var connection = PgLogin.connectDedicated(live.jdbcUrl(), bounds.leaderProperties(live))) {
                assertApplicationName(connection, "from-factory");
                assertThat(LoginProbe.seen.getProperty("sslhostnameverifier")).isEqualTo("original");
            }
        }

        private static void assertApplicationName(Connection connection, String expected) throws Exception {
            try (var st = connection.createStatement(); var rows = st.executeQuery("SHOW application_name")) {
                assertThat(rows.next()).isTrue();
                assertThat(rows.getString(1)).isEqualTo(expected);
            }
        }

        private static void refusePool(PgPhysicalDataSource pool) {
            assertThatThrownBy(() -> {
                try (var connection = pool.getConnection()) {
                    connection.isValid(1);
                }
            }).isInstanceOfSatisfying(PSQLException.class, VerifyFullHostnameIT::checkHostnameFailure);
        }
    }

    /** Record what the driver handed the delegate and make its properties' ownership visible in the startup packet. */
    public static class LoginProbe extends SocketFactory {
        static volatile Properties seen;
        private final SocketFactory sockets = SocketFactory.getDefault();

        public LoginProbe(Properties info) {
            seen = (Properties) info.clone();
            info.setProperty("ApplicationName", "from-factory");
        }

        @Override
        public Socket createSocket() throws IOException {
            return sockets.createSocket();
        }

        @Override
        public Socket createSocket(String host, int port) throws IOException {
            return sockets.createSocket(host, port);
        }

        @Override
        public Socket createSocket(String host, int port, InetAddress local, int localPort) throws IOException {
            return sockets.createSocket(host, port, local, localPort);
        }

        @Override
        public Socket createSocket(InetAddress host, int port) throws IOException {
            return sockets.createSocket(host, port);
        }

        @Override
        public Socket createSocket(InetAddress host, int port, InetAddress local, int localPort) throws IOException {
            return sockets.createSocket(host, port, local, localPort);
        }
    }

    private static boolean usesTls(PgPhysicalDataSource pool) throws Exception {
        try (var connection = pool.getConnection(); var statement = connection.createStatement();
                var rows = statement.executeQuery("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")) {
            assertThat(rows.next()).isTrue();
            return rows.getBoolean(1);
        }
    }

    @Test
    void matchingDnsSanSupportsAStoreRoundTrip() {
        Path root = dir.resolve("root.crt");
        try (TlsPostgres pg = TlsPostgres.start(true, root); PostgresStore store = connect(pg, "verify-full", root)) {
            var device = new Device("tls-device", "TLS device", "sim", List.of("PAUSE_TASK"), null, null);
            store.registerSession(device, "tls-gateway", Instant.now());
            assertThat(store.listDevices()).extracting(Device::id).containsExactly(device.id());
        }
    }

    private static void assertHostnameRefused(String url) {
        assertThatThrownBy(() -> {
            try (PostgresStore store = PostgresStore.open(url)) {
                store.ping();
            }
        }).rootCause().isInstanceOfSatisfying(PSQLException.class, VerifyFullHostnameIT::checkHostnameFailure);
    }

    private static void checkHostnameFailure(PSQLException error) {
        assertThat(error.getSQLState()).isEqualTo(PSQLState.CONNECTION_FAILURE.getState());
        assertThat(error.getMessage()).contains("localhost", GoHostnameVerifier.class.getName());
    }

    private static PostgresStore connect(TlsPostgres pg, String mode, Path root) {
        return PostgresStore.open(pg.url("localhost", pg.port, mode, "&sslrootcert=" + root.toUri().getRawPath()));
    }
}
