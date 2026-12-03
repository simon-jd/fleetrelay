package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.runtime.CanceledException;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.testsupport.PostgresFixture;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;

/** Pool shutdown owner, publication race, and startup handoff. */
@Timeout(180)
class StoreShutdownTest {

    @Test
    void twoCloseWaitersKeepTheirInterruptAndShareOneDisposal() throws Exception {
        CountDownLatch entered = new CountDownLatch(1);
        CountDownLatch release = new CountDownLatch(1);
        AtomicInteger calls = new AtomicInteger();
        AtomicInteger returns = new AtomicInteger();
        HikariDataSource ds = new HikariDataSource() {
            @Override
            public void close() {
                if (Thread.currentThread().isInterrupted()) {
                    throw new AssertionError("interrupted closer");
                }
                calls.incrementAndGet();
                entered.countDown();
                try {
                    if (!release.await(5, TimeUnit.SECONDS)) {
                        throw new AssertionError("release timeout");
                    }
                } catch (InterruptedException e) {
                    throw new AssertionError(e);
                }
                super.close();
            }
        };
        PostgresStore.PoolShutdown owner = new PostgresStore.PoolShutdown(null, ds);
        CountDownLatch atClose = new CountDownLatch(2);
        Runnable wait = () -> {
            Thread.currentThread().interrupt();
            atClose.countDown();
            owner.close();
            if (!Thread.currentThread().isInterrupted()) {
                throw new AssertionError("lost caller interrupt");
            }
            returns.incrementAndGet();
        };
        Thread first = Thread.ofVirtual().start(wait);
        assertThat(entered.await(5, TimeUnit.SECONDS)).isTrue();
        Thread second = Thread.ofPlatform().start(wait);
        assertThat(atClose.await(5, TimeUnit.SECONDS)).isTrue();
        for (int i = 0; i < 8; i++) {
            first.interrupt();
            second.interrupt();
            Thread.sleep(20);
            assertThat(first.isAlive()).as("first waiter returned early").isTrue();
            assertThat(second.isAlive()).as("second waiter returned early").isTrue();
        }
        release.countDown();
        assertThat(first.join(Duration.ofSeconds(3))).isTrue();
        assertThat(second.join(Duration.ofSeconds(3))).isTrue();
        assertThat(returns.get()).isEqualTo(2);
        assertThat(calls.get()).isEqualTo(1);
        assertThat(Thread.interrupted()).isFalse();
        owner.close();
        assertThat(calls.get()).isEqualTo(1);
    }

    @Test
    void closingOnePoolLeavesTheSiblingLogin() throws Exception {
        try (SilentListener firstPeer = new SilentListener(); SilentListener secondPeer = new SilentListener()) {
            PgBounds bounds = PgBounds.DEFAULT.withLogin(Duration.ofSeconds(30));
            Owned first = owned(firstPeer, bounds);
            Owned second = owned(secondPeer, bounds);
            try {
                awaitAccepted(firstPeer, 1);
                awaitAccepted(secondPeer, 1);
                long t0 = System.nanoTime();
                first.owner.close();
                assertThat(Duration.ofNanos(System.nanoTime() - t0)).isLessThan(Duration.ofMillis(1500));
                awaitClosed(firstPeer);
                Thread.sleep(200);
                assertThat(secondPeer.allClientsClosed()).isFalse();
                assertThat(PgConnectExecutor.RUNNING.get()).isPositive();
                second.owner.close();
                awaitClosed(secondPeer);
                awaitQuiet();
            } finally {
                first.owner.close();
                second.owner.close();
            }
        }
    }

    @Test
    void closeDuringPublicationAbortsTheUnpublishedConnection() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            PgUrl url = PgUrl.parse(pg.dsn);
            PgBounds bounds = PgBounds.DEFAULT.withLogin(Duration.ofSeconds(5));
            PgPhysicalDataSource physical = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url), 5);
            CountDownLatch inHook = new CountDownLatch(1);
            CountDownLatch release = new CountDownLatch(1);
            PgPhysicalDataSource.beforePublish = () -> {
                inHook.countDown();
                try {
                    if (!release.await(5, TimeUnit.SECONDS)) {
                        throw new AssertionError("release");
                    }
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException(e);
                }
            };
            AtomicReference<Throwable> failure = new AtomicReference<>();
            Thread opener = Thread.ofVirtual().start(() -> {
                try {
                    physical.getConnection().close();
                } catch (Throwable e) {
                    failure.set(e);
                }
            });
            try {
                assertThat(inHook.await(15, TimeUnit.SECONDS)).isTrue();
                int before = backends(pg.dsn);
                physical.stopLogins();
                release.countDown();
                assertThat(opener.join(Duration.ofSeconds(10))).isTrue();
                assertThat(failure.get()).isInstanceOf(SQLException.class);
                assertThat(((SQLException) failure.get()).getSQLState()).isEqualTo("08003");
                assertThat(physical.tracked()).isZero();
                assertThat(PgTransportFactory.registered()).isZero();
                long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
                while (System.nanoTime() < deadline && backends(pg.dsn) > before) {
                    Thread.sleep(50);
                }
                assertThat(backends(pg.dsn)).isLessThanOrEqualTo(before);
            } finally {
                PgPhysicalDataSource.beforePublish = null;
            }
        }
    }

    @Test
    void failedOpenLeavesNoWorkers() throws Exception {
        int refused;
        try (ServerSocket closed = new ServerSocket(0, 1, InetAddress.getLoopbackAddress())) {
            refused = closed.getLocalPort();
        }
        int before = WorkerCount.named("fleetrelay-pg-worker");
        String url = "postgres://fleetrelay:x@127.0.0.1:" + refused + "/fleetrelay?sslmode=disable";
        assertThatThrownBy(() -> PostgresStore.open(url, PgBounds.DEFAULT.withLogin(Duration.ofSeconds(1))))
                .isInstanceOf(RuntimeException.class);
        awaitQuiet();
        assertThat(WorkerCount.named("fleetrelay-pg-worker")).isEqualTo(before);
        assertThat(PgConnectExecutor.RUNNING.get()).isZero();
    }

    @Test
    void openFailureKeepsTheTriggerAndTheCleanupFailure() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            PostgresStore.beforePing = () -> {
                throw new Error("open");
            };
            PostgresStore.PoolShutdown.onRelease = () -> {
                throw new IllegalStateException("cleanup");
            };
            try {
                Throwable thrown = null;
                try {
                    PostgresStore.open(pg.dsn);
                } catch (Throwable failure) {
                    thrown = failure;
                }
                assertThat(thrown).isInstanceOf(Error.class).hasMessage("open");
                assertThat(thrown.getSuppressed()).anySatisfy(suppressed -> assertThat(suppressed)
                        .isInstanceOf(IllegalStateException.class).hasMessage("cleanup"));
                awaitQuiet();
            } finally {
                PostgresStore.beforePing = null;
                PostgresStore.PoolShutdown.onRelease = null;
            }
        }
    }

    @Test
    void callerInterruptedDuringJoinReleasesTheSlotOnce() throws Exception {
        handoffWhileBlocked(true);
    }

    @Test
    void completedWorkerStillReleasesWhenTheCallerWasInterrupted() throws Exception {
        handoffWhileBlocked(false);
    }

    @Test
    void exceptionAfterPublishReleasesOnce() throws Exception {
        try (ServerSocket server = listen()) {
            AtomicBoolean eof = new AtomicBoolean();
            acceptOne(server, eof);
            StartupHandoff<Socket> slot = new StartupHandoff<>();
            Ctx ctx = Ctx.background().withCancel();
            assertThatThrownBy(() -> ctx.call(() -> {
                slot.publish(new Socket("127.0.0.1", server.getLocalPort()));
                throw new IllegalStateException("after login");
            })).isInstanceOf(IllegalStateException.class).hasMessage("after login");
            assertThat(slot.releaseIfUnhanded(StoreShutdownTest::closeSocket)).isTrue();
            assertThat(slot.releaseIfUnhanded(StoreShutdownTest::closeSocket)).isFalse();
            awaitEof(eof);
            ctx.cancel();
        }
    }

    @Test
    void successfulHandoffClosesOnce() throws Exception {
        try (ServerSocket server = listen()) {
            AtomicBoolean eof = new AtomicBoolean();
            acceptOne(server, eof);
            StartupHandoff<Socket> slot = new StartupHandoff<>();
            Ctx ctx = Ctx.background().withCancel();
            ctx.call(() -> {
                Socket socket = new Socket("127.0.0.1", server.getLocalPort());
                slot.publish(socket);
                return socket;
            });
            Socket owned = slot.handOff();
            assertThat(slot.releaseIfUnhanded(StoreShutdownTest::closeSocket)).isFalse();
            owned.close();
            awaitEof(eof);
            ctx.cancel();
        }
    }

    @Test
    void alreadyInterruptedCallerDoesNotRunTheStage() throws Exception {
        Ctx ctx = Ctx.background().withCancel();
        AtomicBoolean ran = new AtomicBoolean();
        StartupHandoff<String> slot = new StartupHandoff<>();
        Thread.currentThread().interrupt();
        try {
            assertThatThrownBy(() -> ctx.call(() -> {
                ran.set(true);
                slot.publish("x");
                return "x";
            })).isInstanceOf(CanceledException.class);
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
        } finally {
            Thread.interrupted();
        }
        assertThat(ran).isFalse();
        assertThat(slot.releaseIfUnhanded(ignored -> {
            throw new AssertionError("empty slot");
        })).isFalse();
        ctx.cancel();
    }

    @Test
    void discardDropsAGrantedLockWithoutUnlock() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open(); UnlockProxy proxy = UnlockProxy.inFrontOf(pg.dsn)) {
            PgUrl via = PgUrl.parse(proxy.retarget(pg.dsn));
            DispatcherLeadership leader = DispatcherLeadership.tryAcquire(via, PgBounds.DEFAULT).orElseThrow();
            assertThat(proxy.unlocks()).isZero();
            leader.discard();
            leader.discard();
            assertThat(proxy.unlocks()).isZero();
            Thread.sleep(200);
            DispatcherLeadership again = DispatcherLeadership.tryAcquire(PgUrl.parse(pg.dsn), PgBounds.DEFAULT)
                    .orElseThrow();
            again.close();
        }
    }

    @Test
    void tryAcquireFailureAbortsOnAnUncheckedExit() throws Exception {
        try (PostgresFixture pg = PostgresFixture.open()) {
            DispatcherLeadership.afterConnected = () -> {
                throw new Error("after login");
            };
            try {
                assertThatThrownBy(() -> DispatcherLeadership.tryAcquire(PgUrl.parse(pg.dsn), PgBounds.DEFAULT))
                        .isInstanceOf(Error.class).hasMessage("after login");
                long deadline = System.nanoTime() + Duration.ofSeconds(3).toNanos();
                while (System.nanoTime() < deadline && leadershipThreads() > 0) {
                    Thread.sleep(20);
                }
                assertThat(leadershipThreads()).isZero();
            } finally {
                DispatcherLeadership.afterConnected = null;
            }
        }
    }

    private static void handoffWhileBlocked(boolean keepWorkerBlocked) throws Exception {
        try (ServerSocket server = listen()) {
            AtomicBoolean eof = new AtomicBoolean();
            acceptOne(server, eof);
            CountDownLatch published = new CountDownLatch(1);
            CountDownLatch releaseWorker = new CountDownLatch(1);
            StartupHandoff<Socket> slot = new StartupHandoff<>();
            Ctx ctx = Ctx.background().withCancel();
            AtomicReference<Throwable> failure = new AtomicReference<>();
            Thread caller = Thread.ofPlatform().start(() -> {
                try {
                    ctx.call(() -> {
                        slot.publish(new Socket("127.0.0.1", server.getLocalPort()));
                        published.countDown();
                        releaseWorker.await();
                        return slot;
                    });
                    failure.set(new AssertionError("call returned a value"));
                } catch (Throwable e) {
                    failure.set(e);
                }
            });
            assertThat(published.await(5, TimeUnit.SECONDS)).isTrue();
            caller.interrupt();
            if (!keepWorkerBlocked) {
                releaseWorker.countDown();
            }
            assertThat(caller.join(Duration.ofSeconds(5))).isTrue();
            assertThat(failure.get()).isInstanceOf(CanceledException.class);
            assertThat(slot.releaseIfUnhanded(StoreShutdownTest::closeSocket)).isTrue();
            assertThat(slot.releaseIfUnhanded(StoreShutdownTest::closeSocket)).isFalse();
            awaitEof(eof);
            releaseWorker.countDown();
            assertThat(WorkerCount.named("ctx-call")).isZero();
            ctx.cancel();
        }
    }

    private static Owned owned(SilentListener peer, PgBounds bounds) {
        PgUrl url = PgUrl.parse(peer.url());
        int seconds = (int) PgBounds.ceilSeconds(bounds.effectiveLogin(url.properties()));
        PgPhysicalDataSource physical = new PgPhysicalDataSource(url.jdbcUrl(), bounds.poolProperties(url), seconds);
        HikariConfig cfg = new HikariConfig();
        cfg.setPoolName("fleetrelay-pg-sibling");
        cfg.setDataSource(physical);
        cfg.setThreadFactory(physical::poolThread);
        cfg.setMinimumIdle(1);
        cfg.setMaximumPoolSize(1);
        cfg.setInitializationFailTimeout(-1);
        PostgresStore.PoolShutdown owner = new PostgresStore.PoolShutdown(physical, null);
        HikariDataSource ds = new HikariDataSource(cfg);
        owner.pool = ds;
        return new Owned(owner);
    }

    private static void awaitAccepted(SilentListener peer, int count) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(10).toNanos();
        while (System.nanoTime() < deadline && peer.acceptedCount() < count) {
            Thread.sleep(20);
        }
        assertThat(peer.acceptedCount()).isGreaterThanOrEqualTo(count);
    }

    private static void awaitClosed(SilentListener peer) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < deadline && !peer.allClientsClosed()) {
            Thread.sleep(20);
        }
        assertThat(peer.allClientsClosed()).isTrue();
    }

    private static void awaitQuiet() throws Exception {
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < deadline && (PgConnectExecutor.RUNNING.get() > 0
                || PgTransportFactory.registered() > 0)) {
            Thread.sleep(20);
        }
        assertThat(PgConnectExecutor.RUNNING.get()).isZero();
        assertThat(PgTransportFactory.registered()).isZero();
    }

    private static int backends(String dsn) throws SQLException {
        PgUrl url = PgUrl.parse(dsn);
        try (Connection c = DriverManager.getConnection(url.jdbcUrl(), url.properties());
                Statement st = c.createStatement();
                ResultSet rs = st.executeQuery(
                        "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database()")) {
            rs.next();
            return rs.getInt(1);
        }
    }

    private static int leadershipThreads() {
        int count = 0;
        for (Thread thread : Thread.getAllStackTraces().keySet()) {
            if (thread.isAlive() && "fleetrelay-leadership".equals(thread.getName())) {
                count++;
            }
        }
        return count;
    }

    private static ServerSocket listen() throws IOException {
        return new ServerSocket(0, 1, InetAddress.getLoopbackAddress());
    }

    private static void acceptOne(ServerSocket server, AtomicBoolean eof) {
        Thread.ofVirtual().start(() -> {
            try {
                Socket socket = server.accept();
                try (socket; InputStream in = socket.getInputStream()) {
                    while (in.read() >= 0) {
                        // until the client closes
                    }
                }
            } catch (IOException ignored) {
                // reset counts as close
            }
            eof.set(true);
        });
    }

    private static void awaitEof(AtomicBoolean eof) throws InterruptedException {
        long deadline = System.nanoTime() + Duration.ofSeconds(5).toNanos();
        while (System.nanoTime() < deadline && !eof.get()) {
            Thread.sleep(20);
        }
        assertThat(eof).isTrue();
    }

    private static void closeSocket(Socket socket) {
        try {
            socket.close();
        } catch (IOException ignored) {
            // already closed
        }
    }

    private record Owned(PostgresStore.PoolShutdown owner) {}

    /** Forwards bytes and counts {@code pg_advisory_unlock}. */
    private static final class UnlockProxy implements AutoCloseable {
        private final ServerSocket listen;
        private final String host;
        private final int port;
        private final AtomicInteger unlocks = new AtomicInteger();

        private UnlockProxy(String host, int port) throws IOException {
            this.host = host;
            this.port = port;
            this.listen = new ServerSocket();
            listen.bind(new InetSocketAddress("127.0.0.1", 0));
            Thread.ofVirtual().name("unlock-proxy").start(this::acceptLoop);
        }

        static UnlockProxy inFrontOf(String dsn) throws IOException {
            URI uri = URI.create(dsn);
            return new UnlockProxy(uri.getHost(), uri.getPort());
        }

        int unlocks() {
            return unlocks.get();
        }

        String retarget(String dsn) {
            return StoreHalfOpenIT.retarget(dsn, listen.getLocalPort());
        }

        private void acceptLoop() {
            while (!listen.isClosed()) {
                try {
                    Socket client = listen.accept();
                    Thread.ofVirtual().start(() -> pump(client));
                } catch (IOException e) {
                    return;
                }
            }
        }

        private void pump(Socket client) {
            try (client; Socket upstream = new Socket(host, port)) {
                Thread.ofVirtual().start(() -> copy(client, upstream, true));
                copy(upstream, client, false);
            } catch (IOException ignored) {
                // either side closed
            }
        }

        private void copy(Socket from, Socket to, boolean countUnlock) {
            byte[] buf = new byte[4096];
            byte[] tail = new byte[0];
            try (InputStream in = from.getInputStream(); OutputStream out = to.getOutputStream()) {
                int n;
                while ((n = in.read(buf)) >= 0) {
                    if (n == 0) {
                        continue;
                    }
                    if (countUnlock) {
                        byte[] joined = new byte[tail.length + n];
                        System.arraycopy(tail, 0, joined, 0, tail.length);
                        System.arraycopy(buf, 0, joined, tail.length, n);
                        String text = new String(joined, java.nio.charset.StandardCharsets.ISO_8859_1);
                        int fromIndex = 0;
                        while (true) {
                            int at = text.indexOf("pg_advisory_unlock", fromIndex);
                            if (at < 0) {
                                break;
                            }
                            unlocks.incrementAndGet();
                            fromIndex = at + 1;
                        }
                        int keep = Math.min(joined.length, 32);
                        tail = new byte[keep];
                        System.arraycopy(joined, joined.length - keep, tail, 0, keep);
                    }
                    out.write(buf, 0, n);
                    out.flush();
                }
            } catch (IOException ignored) {
                // closed
            }
        }

        @Override
        public void close() throws IOException {
            listen.close();
        }
    }
}
