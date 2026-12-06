package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.time.Duration;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.postgresql.Driver;

/**
 * One login policy for both {@link PgPhysicalDataSource} overloads and {@link DispatcherLeadership#tryAcquire}:
 * the driver-only URL carries the capped {@code loginTimeout} and, when the virtual executor is on,
 * {@link PgConnectExecutor}. A direct {@link Driver#connect} with the same long URL is the unclamped control.
 */
@Timeout(240)
class StoreLoginOptionsTest {

    private static final Path FIRST = Path.of("target/test-classes/org/postgresql/driverconfig.properties");
    private static final Path SECOND = Path.of("target/classes/org/postgresql/driverconfig.properties");

    @AfterEach
    void deleteDriverConfig() throws IOException {
        Files.deleteIfExists(FIRST);
        Files.deleteIfExists(SECOND);
    }

    @Test
    void defaultsSeedTheSystemUserUnderTheUrl() throws Exception {
        String name = System.getProperty("user.name");
        Properties caller = new Properties();
        Properties seeded = PgLogin.effective("jdbc:postgresql://127.0.0.1:1/fleetrelay", caller);
        assertThat(seeded.getProperty("user")).isEqualTo(name);
        Properties fromUrl = PgLogin.effective("jdbc:postgresql://127.0.0.1:1/fleetrelay?user=from-url", caller);
        assertThat(fromUrl.getProperty("user")).isEqualTo("from-url");
    }

    @Test
    void shortUrlTimeoutIsHonoredOnBothRoutes() throws Exception {
        assertBoth("sslmode=disable&loginTimeout=0.2", login(2), 50, 800, false);
    }

    @Test
    void longUrlTimeoutIsCappedOnBothRoutesAndOverloads() throws Exception {
        assertBoth("sslmode=disable&loginTimeout=30", login(1), 400, 2500, true);
    }

    @Test
    void zeroUrlTimeoutCannotDisableTheCeiling() throws Exception {
        assertBoth("sslmode=disable&loginTimeout=0", login(1), 400, 2500, false);
    }

    @Test
    void duplicateUrlTimeoutKeepsTheLastShorterValue() throws Exception {
        assertBoth("sslmode=disable&loginTimeout=5&loginTimeout=0.25", login(2), 50, 900, false);
    }

    @Test
    void absentUrlTimeoutUsesTheStoreCeiling() throws Exception {
        assertBoth("sslmode=disable", login(1), 400, 2500, false);
    }

    @Test
    void connectTimeoutCapsTheStoreCeiling() throws Exception {
        try (Peer peer = new Peer()) {
            String postgres = "postgres://fleetrelay:x@127.0.0.1:" + peer.port()
                    + "/fleetrelay?sslmode=disable&connect_timeout=1";
            PgUrl url = PgUrl.parse(postgres);
            dialPool(url, PgBounds.DEFAULT, false);
            assertWindow(peer, 400, 2500);
        }
    }

    @Test
    void shorterClasspathDefaultIsHonored() throws Exception {
        write(FIRST, "loginTimeout=0.35\n");
        assertBoth("sslmode=disable", login(5), 100, 900, false);
    }

    @Test
    void firstClasspathResourceWinsAndTheUrlOverridesIt() throws Exception {
        write(FIRST, "loginTimeout=0.35\n");
        write(SECOND, "loginTimeout=8\n");
        assertBoth("sslmode=disable", login(10), 100, 900, false);
        assertBoth("sslmode=disable&loginTimeout=0.15", login(10), 40, 700, false);
    }

    @Test
    void productionCeilingCapsALongerUrl() throws Exception {
        // connectTimeout=0 turns off the driver's 10 s default, so the 10 s result is the store ceiling.
        // The dedicated connection's production read bound is 2 s and would end a silent read first, so this
        // case raises only that bound. The login ceiling under test stays the 10 s default.
        String query = "sslmode=disable&loginTimeout=30&connectTimeout=0";
        PgBounds leader = PgBounds.DEFAULT.withLeaderRead(Duration.ofSeconds(35));
        for (boolean dedicated : new boolean[] {false, true}) {
            try (Peer peer = new Peer()) {
                PgUrl url = PgUrl.parse(peer.jdbc(query));
                Throwable failure = dial(url, dedicated ? leader : PgBounds.DEFAULT, false, dedicated);
                assertTimeout(failure);
                assertWindow(peer, 8_000, 14_000);
            }
        }
    }

    @Test
    void conflictingExecutorCannotReplaceTheVirtualOne() throws Exception {
        String query = "sslmode=disable&loginTimeout=30&connectExecutor=" + ConflictingConnectExecutor.class.getName();
        assertBoth(query, login(1), 400, 2500, true);
        assertThat(StoreLoginBoundTest.platformConnectThreads()).isEmpty();
        assertThat(PgConnectExecutor.RUNNING.get()).isZero();
    }

    @Test
    void invalidTimeoutUsesTheDriverManagerFallbackUnderTheCeiling() throws Exception {
        int previous = DriverManager.getLoginTimeout();
        DriverManager.setLoginTimeout(1);
        try {
            assertBoth("sslmode=disable&loginTimeout=not-a-number", login(2), 600, 2_000, false);
        } finally {
            DriverManager.setLoginTimeout(previous);
        }
    }

    @Test
    void storeBoundBelowOneDriverMillisecondFailsBeforeDialing() throws Exception {
        PgBounds bounds = PgBounds.DEFAULT.withLogin(Duration.ofNanos(500_000));
        for (boolean leader : new boolean[] {false, true}) {
            try (Peer peer = new Peer()) {
                PgUrl url = PgUrl.parse(peer.jdbc("sslmode=disable"));
                Throwable failure = dial(url, bounds, false, leader);
                assertThat(failure).isNotNull();
                assertThat(messages(failure)).contains("login bound below one driver millisecond");
                Thread.sleep(100);
                assertThat(peer.attempts).as("no startup packet").isEmpty();
                assertThat(Duration.ofNanos(Math.max(0, failureNanos(failure)))).isLessThan(Duration.ofMillis(900));
            }
        }
    }

    /** The long URL without the store's appended ceiling does not end at the cap. */
    @Test
    void withoutTheClampALongUrlDoesNotEndAtTheCap() throws Exception {
        try (Peer peer = new Peer()) {
            String url = peer.jdbc("sslmode=disable&loginTimeout=30");
            Properties props = new Properties();
            props.setProperty("user", "fleetrelay");
            props.setProperty("password", "x");
            props.setProperty("loginTimeout", "1");
            props.setProperty("connectExecutor", PgConnectExecutor.class.getName());
            Driver driver = new Driver();
            AtomicReference<Throwable> failure = new AtomicReference<>();
            Thread attempt = Thread.ofVirtual().start(() -> {
                try {
                    driver.connect(url, props).close();
                } catch (SQLException e) {
                    failure.set(e);
                }
            });
            Thread.sleep(1_500);
            assertThatThrownBy(() -> {
                Attempt sample = peer.attempts.isEmpty() ? null : peer.attempts.get(0);
                if (sample == null || sample.eof < 0) {
                    throw new AssertionError("EOF within the cap");
                }
                long ms = Duration.ofNanos(sample.eof - sample.firstByte).toMillis();
                if (ms > 1_500) {
                    throw new AssertionError("EOF within the cap: " + ms);
                }
            }).isInstanceOf(AssertionError.class);
            peer.closeSockets();
            attempt.join(Duration.ofSeconds(5));
        }
    }

    private static PgBounds login(int seconds) {
        return PgBounds.DEFAULT.withLogin(Duration.ofSeconds(seconds));
    }

    private static void assertBoth(String query, PgBounds bounds, long minMs, long maxMs, boolean userPass)
            throws Exception {
        for (boolean leader : new boolean[] {false, true}) {
            try (Peer peer = new Peer()) {
                PgUrl url = PgUrl.parse(peer.jdbc(query));
                Throwable failure = dial(url, bounds, false, leader);
                assertTimeout(failure);
                assertWindow(peer, minMs, maxMs);
            }
        }
        if (userPass) {
            try (Peer peer = new Peer()) {
                PgUrl url = PgUrl.parse(peer.jdbc(query));
                Throwable failure = dial(url, bounds, true, false);
                assertTimeout(failure);
                assertWindow(peer, minMs, maxMs);
            }
        }
    }

    private static Throwable dial(PgUrl url, PgBounds bounds, boolean userPass, boolean leader) throws Exception {
        AtomicReference<Throwable> failure = new AtomicReference<>();
        long started = System.nanoTime();
        Thread attempt = Thread.ofVirtual().start(() -> {
            try {
                if (leader) {
                    DispatcherLeadership.tryAcquire(url, bounds);
                    failure.set(new AssertionError("acquired leadership from a silent peer"));
                } else {
                    int seconds = (int) PgBounds.ceilSeconds(bounds.effectiveLogin(url.properties()));
                    PgPhysicalDataSource ds = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url),
                            seconds);
                    Connection connection = userPass ? ds.getConnection("fleetrelay", "x") : ds.getConnection();
                    connection.close();
                    failure.set(new AssertionError("connected to a silent peer"));
                }
            } catch (Throwable e) {
                failure.set(e);
            }
        });
        if (!attempt.join(Duration.ofSeconds(20))) {
            attempt.interrupt();
            throw new AssertionError("login still running after 20 s");
        }
        Throwable thrown = failure.get();
        if (thrown instanceof AssertionError error && error.getMessage() != null
                && error.getMessage().startsWith("login still")) {
            throw error;
        }
        if (thrown != null) {
            thrown.addSuppressed(new RuntimeException("elapsedNanos=" + (System.nanoTime() - started)));
        }
        return thrown;
    }

    private static void dialPool(PgUrl url, PgBounds bounds, boolean userPass) throws Exception {
        Throwable failure = dial(url, bounds, userPass, false);
        assertTimeout(failure);
    }

    private static void assertTimeout(Throwable failure) {
        assertThat(failure).isNotNull();
        assertThat(messages(failure)).contains("Connection attempt timed out");
    }

    /**
     * Waits up to 5 s until the peer saw EOF on every socket, no platform connect thread is alive and no attempt is
     * still running on {@link PgConnectExecutor} (its counter drops in the attempt's {@code finally}, after the socket
     * is closed), then asserts each of those and the startup-to-EOF window.
     */
    private static void assertWindow(Peer peer, long minMs, long maxMs) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < deadline && !(peer.allClosed()
                && StoreLoginBoundTest.platformConnectThreads().isEmpty() && PgConnectExecutor.RUNNING.get() == 0)) {
            Thread.sleep(20);
        }
        assertThat(peer.attempts).as("startup packet").isNotEmpty();
        assertThat(peer.allClosed()).as("peer saw EOF").isTrue();
        for (Attempt attempt : peer.attempts) {
            long ms = Duration.ofNanos(attempt.eof - attempt.firstByte).toMillis();
            assertThat(ms).as("startup to EOF").isBetween(minMs, maxMs);
        }
        assertThat(StoreLoginBoundTest.platformConnectThreads()).isEmpty();
        assertThat(PgConnectExecutor.RUNNING.get()).isZero();
    }

    private static String messages(Throwable failure) {
        StringBuilder all = new StringBuilder();
        for (Throwable cursor = failure; cursor != null; cursor = cursor.getCause()) {
            all.append(cursor.getMessage()).append(" | ");
        }
        return all.toString();
    }

    private static long failureNanos(Throwable failure) {
        for (Throwable suppressed : failure.getSuppressed()) {
            String message = suppressed.getMessage();
            if (message != null && message.startsWith("elapsedNanos=")) {
                return Long.parseLong(message.substring("elapsedNanos=".length()));
            }
        }
        return 0;
    }

    private static void write(Path path, String text) throws IOException {
        Files.createDirectories(path.getParent());
        Files.writeString(path, text);
    }

    /** Accepts, records the first byte and EOF, and never answers. */
    private static final class Peer implements AutoCloseable {
        private final ServerSocket server;
        private final List<Socket> sockets = new CopyOnWriteArrayList<>();
        private final List<Attempt> attempts = new CopyOnWriteArrayList<>();

        Peer() throws IOException {
            server = new ServerSocket(0, 8, InetAddress.getLoopbackAddress());
            Thread.ofVirtual().name("login-option-peer").start(this::loop);
        }

        int port() {
            return server.getLocalPort();
        }

        String jdbc(String query) {
            return "jdbc:postgresql://127.0.0.1:" + port() + "/fleetrelay?" + query;
        }

        boolean allClosed() {
            return !attempts.isEmpty() && attempts.stream().allMatch(attempt -> attempt.eof >= 0);
        }

        private void loop() {
            while (!server.isClosed()) {
                Socket socket;
                try {
                    socket = server.accept();
                } catch (IOException e) {
                    return;
                }
                sockets.add(socket);
                Attempt attempt = new Attempt();
                attempts.add(attempt);
                Thread.ofVirtual().start(() -> read(socket, attempt));
            }
        }

        private static void read(Socket socket, Attempt attempt) {
            try (socket; InputStream in = socket.getInputStream()) {
                byte[] buf = new byte[1024];
                int n;
                while ((n = in.read(buf)) >= 0) {
                    if (n > 0 && attempt.firstByte < 0) {
                        attempt.firstByte = System.nanoTime();
                    }
                }
            } catch (IOException e) {
                if (attempt.firstByte < 0) {
                    attempt.firstByte = System.nanoTime();
                }
            }
            attempt.eof = System.nanoTime();
        }

        void closeSockets() {
            for (Socket socket : sockets) {
                try {
                    socket.close();
                } catch (IOException ignored) {
                    // already closed
                }
            }
        }

        @Override
        public void close() throws IOException {
            server.close();
            closeSockets();
        }
    }

    private static final class Attempt {
        volatile long firstByte = -1;
        volatile long eof = -1;
    }
}
