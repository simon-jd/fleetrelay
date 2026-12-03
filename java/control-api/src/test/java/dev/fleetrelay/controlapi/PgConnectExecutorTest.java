package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.store.PgBounds;
import dev.fleetrelay.store.PostgresStore;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

/**
 * AM17 after FU-4: control-api's PostgreSQL logins are bounded by the store ({@code loginTimeout} and the store's
 * virtual-thread {@code dev.fleetrelay.store.PgConnectExecutor}); control-api ships no
 * {@code org/postgresql/driverconfig.properties} and no executor of its own. The executor's own assertions
 * (24 timed-out logins, no thread or socket left) are {@code StoreLoginBoundTest} in the store; the same
 * assertions run through
 * control-api's wiring ({@link ControlApiMain#storeBounds()}) and {@link PostgresStore#open(String, PgBounds)}, with
 * only the login bound lowered.
 */
class PgConnectExecutorTest {

    static final String PLATFORM_CONNECT_THREAD = "PostgreSQL JDBC driver connection thread";

    @AfterEach
    void clear() {
        System.clearProperty(ControlRouter.STORE_BOUND_PROPERTY);
    }

    @Test
    void noDriverDefaultsAreShipped() {
        assertThat(PgConnectExecutorTest.class.getClassLoader().getResource("org/postgresql/driverconfig.properties"))
                .as("driverconfig.properties on control-api's class path").isNull();
    }

    @Test
    void controlApiLoginsUseTheStoreBoundAndExecutor() {
        for (String property : new String[] {null, "3000", "0"}) {
            if (property == null) {
                System.clearProperty(ControlRouter.STORE_BOUND_PROPERTY);
            } else {
                System.setProperty(ControlRouter.STORE_BOUND_PROPERTY, property);
            }
            PgBounds bounds = ControlApiMain.storeBounds();
            assertThat(bounds.login()).as(String.valueOf(property)).isEqualTo(Duration.ofSeconds(10));
            assertThat(bounds.virtualConnect()).as(String.valueOf(property)).isTrue();
            assertThat(bounds.call()).as(String.valueOf(property)).isEqualTo(Duration.ofSeconds(35));
        }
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
            PgBounds bounds = ControlApiMain.storeBounds().withLogin(Duration.ofSeconds(1));
            String url = "postgres://fleetrelay:x@127.0.0.1:" + silent.getLocalPort() + "/fleetrelay?sslmode=disable";
            List<Throwable> results = new CopyOnWriteArrayList<>();
            List<Long> millis = new CopyOnWriteArrayList<>();
            List<Thread> attempts = new ArrayList<>();
            for (int i = 0; i < 24; i++) {
                attempts.add(Thread.ofVirtual().start(() -> {
                    long t0 = System.nanoTime();
                    try {
                        PostgresStore.open(url, bounds).close();
                        results.add(new AssertionError("opened a store on a silent listener"));
                    } catch (RuntimeException e) {
                        results.add(e);
                    }
                    millis.add(Duration.ofNanos(System.nanoTime() - t0).toMillis());
                }));
            }
            for (Thread t : attempts) {
                t.join(10_000);
            }
            assertThat(results).hasSize(24).allSatisfy(e -> assertThat(rootMessage(e))
                    .contains("Connection attempt timed out"));
            assertThat(millis).allSatisfy(ms -> assertThat(ms).isLessThan(3000L));
            long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            while (System.nanoTime() < deadline && !released(clientEof)) {
                Thread.sleep(50);
            }
            assertThat(clientEof).as("accepted sockets").hasSizeGreaterThanOrEqualTo(20);
            assertThat(clientEof).as("every accepted socket saw the client close").allMatch(AtomicBoolean::get);
            assertThat(platformConnectThreads()).as("platform connect threads").isEmpty();
        }
    }

    private static String rootMessage(Throwable e) {
        StringBuilder all = new StringBuilder();
        for (Throwable c = e; c != null; c = c.getCause()) {
            all.append(c.getMessage()).append(" | ");
        }
        return all.toString();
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
