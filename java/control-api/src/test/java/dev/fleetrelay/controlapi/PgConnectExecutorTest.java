package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.sql.SQLException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.Test;
import org.postgresql.Driver;
import org.postgresql.util.PSQLException;

/**
 * AM17 c: a timed-out pgjdbc login releases its thread and its socket. A local listener accepts connections and never
 * answers (a held-silent PostgreSQL). The connectExecutor comes from the shipped driverconfig.properties; only
 * loginTimeout is lowered here.
 */
class PgConnectExecutorTest {

    static final String PLATFORM_CONNECT_THREAD = "PostgreSQL JDBC driver connection thread";

    @Test
    void shippedDriverDefaults() throws IOException {
        Properties shipped = new Properties();
        try (InputStream in = PgConnectExecutorTest.class.getClassLoader()
                .getResourceAsStream("org/postgresql/driverconfig.properties")) {
            assertThat(in).isNotNull();
            shipped.load(in);
        }
        assertThat(shipped.getProperty("loginTimeout")).isEqualTo("10");
        assertThat(shipped.getProperty("connectExecutor")).isEqualTo(PgConnectExecutor.class.getName());
    }

    @Test
    void timedOutLoginsLeaveNoThreadOrSocket() throws Exception {
        List<AtomicBoolean> clientEof = new CopyOnWriteArrayList<>();
        try (ServerSocket silent = new ServerSocket(0, 64, InetAddress.getLoopbackAddress())) {
            Thread.ofVirtual().start(() -> {
                while (!silent.isClosed()) {
                    try {
                        Socket s = silent.accept();
                        AtomicBoolean eof = new AtomicBoolean();
                        clientEof.add(eof);
                        Thread.ofVirtual().start(() -> {
                            try (s; InputStream in = s.getInputStream()) {
                                byte[] buf = new byte[1024];
                                while (in.read(buf) >= 0) {
                                    // the startup message arrives and is never answered
                                }
                            } catch (IOException e) {
                                // reset counts as the client going away
                            }
                            eof.set(true);
                        });
                    } catch (IOException e) {
                        return;
                    }
                }
            });
            Properties props = new Properties();
            props.setProperty("user", "fleetrelay");
            props.setProperty("password", "x");
            props.setProperty("sslmode", "disable");
            props.setProperty("loginTimeout", "1");
            String url = "jdbc:postgresql://127.0.0.1:" + silent.getLocalPort() + "/fleetrelay";
            Driver driver = new Driver();
            List<Throwable> results = new CopyOnWriteArrayList<>();
            List<Long> millis = new CopyOnWriteArrayList<>();
            List<Thread> attempts = new ArrayList<>();
            for (int i = 0; i < 24; i++) {
                attempts.add(Thread.ofVirtual().start(() -> {
                    long t0 = System.nanoTime();
                    try {
                        driver.connect(url, props).close();
                        results.add(new AssertionError("connected to a silent listener"));
                    } catch (SQLException e) {
                        results.add(e);
                    }
                    millis.add(Duration.ofNanos(System.nanoTime() - t0).toMillis());
                }));
            }
            for (Thread t : attempts) {
                t.join(10_000);
            }
            assertThat(results).hasSize(24).allSatisfy(e -> assertThat(e).isInstanceOf(PSQLException.class)
                    .hasMessageContaining("Connection attempt timed out"));
            assertThat(millis).allSatisfy(ms -> assertThat(ms).isLessThan(3000L));
            long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            while (System.nanoTime() < deadline && !(released(clientEof) && PgConnectExecutor.RUNNING.get() == 0)) {
                Thread.sleep(50);
            }
            assertThat(clientEof).as("accepted sockets").hasSizeGreaterThanOrEqualTo(20);
            assertThat(clientEof).as("every accepted socket saw the client close").allMatch(AtomicBoolean::get);
            assertThat(platformConnectThreads()).as("platform connect threads").isEmpty();
            assertThat(PgConnectExecutor.RUNNING.get()).as("running attempts").isZero();
        }
    }

    private static boolean released(List<AtomicBoolean> eofs) {
        return !eofs.isEmpty() && eofs.stream().allMatch(AtomicBoolean::get) && platformConnectThreads().isEmpty();
    }

    private static List<String> platformConnectThreads() {
        List<String> names = new ArrayList<>();
        for (Thread t : Thread.getAllStackTraces().keySet()) {
            if (t.isAlive() && t.getName().equals(PLATFORM_CONNECT_THREAD)) {
                names.add(t.getName());
            }
        }
        return names;
    }
}
