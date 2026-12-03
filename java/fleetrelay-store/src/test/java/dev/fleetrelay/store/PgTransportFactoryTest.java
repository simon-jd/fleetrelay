package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import org.junit.jupiter.api.Test;

/**
 * The store's socket factory and connect bookkeeping, without a database: pgjdbc's {@code (Properties)} constructor
 * finds the connect's holder by the private token property; a holder keeps the latest socket until sealed and ignores
 * later ones (cancel requests); tokens are unique across the JVM; {@link PgPhysicalDataSource} leaves no token behind
 * when connects fail. Two stores connecting at once against a real server: {@code StoreHalfOpenIT}.
 */
class PgTransportFactoryTest {

    private static Properties withToken(String token) {
        Properties p = new Properties();
        p.setProperty(PgTransportFactory.TOKEN_PROPERTY, token);
        return p;
    }

    @Test
    void propertiesConstructorFindsTheHolderByToken() throws Exception {
        PgTransportFactory.Holder holder = new PgTransportFactory.Holder();
        String token = PgTransportFactory.register(holder);
        try {
            Socket s = new PgTransportFactory(withToken(token)).createSocket();
            assertThat(holder.seal()).isSameAs(s);
        } finally {
            PgTransportFactory.unregister(token);
        }
    }

    @Test
    void unsealedHolderKeepsTheLatestAndASealedOneIgnoresLaterSockets() throws Exception {
        PgTransportFactory.Holder holder = new PgTransportFactory.Holder();
        String token = PgTransportFactory.register(holder);
        try (ServerSocket server = new ServerSocket(0, 8, InetAddress.getLoopbackAddress())) {
            PgTransportFactory f = new PgTransportFactory(withToken(token));
            Socket first = f.createSocket();
            Socket second = f.createSocket(InetAddress.getLoopbackAddress(), server.getLocalPort());
            assertThat(holder.seal()).isSameAs(second).isNotSameAs(first);
            Socket cancel = f.createSocket("127.0.0.1", server.getLocalPort());
            assertThat(holder.seal()).isSameAs(second);
            assertThat(holder.offered()).isEqualTo(3);
            first.close();
            second.close();
            cancel.close();
        } finally {
            PgTransportFactory.unregister(token);
        }
    }

    @Test
    void unknownOrMissingTokenTracksNothing() throws Exception {
        int before = PgTransportFactory.registered();
        try (Socket a = new PgTransportFactory(withToken("fleetrelay-pg-unknown")).createSocket();
                Socket b = new PgTransportFactory(new Properties()).createSocket();
                Socket c = new PgTransportFactory(null).createSocket()) {
            assertThat(a).isNotNull();
            assertThat(b).isNotNull();
            assertThat(c).isNotNull();
        }
        assertThat(PgTransportFactory.registered()).isEqualTo(before);
    }

    /** One JVM-wide counter, so two stores connecting at once never share a token or a holder. */
    @Test
    void tokensAreUniqueAcrossConcurrentRegistrations() throws Exception {
        int threads = 8;
        int each = 2000;
        Set<String> tokens = ConcurrentHashMap.newKeySet();
        List<Throwable> failures = new ArrayList<>();
        CountDownLatch go = new CountDownLatch(1);
        List<Thread> workers = new ArrayList<>();
        for (int t = 0; t < threads; t++) {
            workers.add(Thread.ofPlatform().start(() -> {
                try {
                    go.await();
                    for (int i = 0; i < each; i++) {
                        PgTransportFactory.Holder mine = new PgTransportFactory.Holder();
                        String token = PgTransportFactory.register(mine);
                        tokens.add(token);
                        Socket s = new PgTransportFactory(withToken(token)).createSocket();
                        if (mine.seal() != s) {
                            throw new AssertionError("socket offered to another connect's holder: " + token);
                        }
                        PgTransportFactory.unregister(token);
                    }
                } catch (Throwable e) {
                    synchronized (failures) {
                        failures.add(e);
                    }
                }
            }));
        }
        go.countDown();
        for (Thread w : workers) {
            w.join(30_000);
        }
        assertThat(failures).isEmpty();
        assertThat(tokens).hasSize(threads * each);
    }

    @Test
    void failedConnectsLeaveNoTokenBehind() throws Exception {
        int before = PgTransportFactory.registered();
        PgBounds bounds = PgBounds.DEFAULT.withLogin(Duration.ofSeconds(1));
        try (SilentListener silent = new SilentListener()) {
            PgUrl url = PgUrl.build(silent.url(), PgUrl.Sources.test(Map.of(), List.of())).url;
            PgPhysicalDataSource ds = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url), 1);
            List<Thread> attempts = new ArrayList<>();
            List<Throwable> results = new java.util.concurrent.CopyOnWriteArrayList<>();
            for (int i = 0; i < 24; i++) {
                attempts.add(Thread.ofVirtual().start(() -> {
                    try {
                        ds.getConnection().close();
                    } catch (Exception e) {
                        results.add(e);
                    }
                }));
            }
            for (Thread t : attempts) {
                t.join(10_000);
            }
            assertThat(results).hasSize(24);
            assertThat(ds.tracked()).isZero();
            StoreLoginBoundTest.assertNothingLeft(silent, 20);
        }
        int refusedPort;
        try (ServerSocket s = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            refusedPort = s.getLocalPort();
        }
        PgUrl refused = PgUrl.build("postgres://fleetrelay:x@127.0.0.1:" + refusedPort + "/fleetrelay?sslmode=disable",
                PgUrl.Sources.test(Map.of(), List.of())).url;
        PgPhysicalDataSource ds = new PgPhysicalDataSource(refused.jdbcUrl(), bounds.poolProperties(refused), 1);
        for (int i = 0; i < 8; i++) {
            assertThatThrownBy(ds::getConnection).hasStackTraceContaining("Connection");
        }
        assertThat(PgTransportFactory.registered()).isEqualTo(before);
    }
}
