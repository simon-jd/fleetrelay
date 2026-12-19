package dev.fleetrelay.store;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import com.zaxxer.hikari.HikariDataSource;
import dev.fleetrelay.core.model.CreateCommandRequest;
import dev.fleetrelay.core.model.DeliveryPolicy;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.core.model.Lease;
import dev.fleetrelay.core.model.Role;
import dev.fleetrelay.testsupport.FreezingTcpProxy;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URI;
import java.net.URLDecoder;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.sql.Connection;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.Callable;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.RepeatedTest;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.postgresql.jdbc.PgConnection;
import org.springframework.transaction.TransactionSystemException;

/**
 * I1 (FU-4): a half-open PostgreSQL path ends a pooled store call within the call bound, reads and writes, plain and
 * TLS, the broken connection leaves the pool, and the pool serves again once the path heals; no thread or socket is
 * left. The bound is 3 s here ({@link #BOUND}); a call must fail within {@link #EPSILON} after it. Store calls run on
 * platform threads, so nothing here relies on interrupting a virtual thread.
 *
 * <p>Three negative controls run in every build: without any bound a frozen read stays blocked; without the
 * watchdog a frozen write stays blocked (the read floor cannot end a write); with abort alone a frozen TLS write
 * stays blocked (closing the plain socket under TLS is what ends it). Each passes only when the shared assertion of
 * its positive case throws, then cuts the proxy to release the call. Timings go to
 * {@code target/it-evidence/P3-3-StoreHalfOpenIT.tsv}, one row per measurement with its UTC time.
 */
class StoreHalfOpenIT {

    static final Duration BOUND = Duration.ofSeconds(3);
    static final Duration EPSILON = Duration.ofMillis(1500);
    /** Larger than the loopback socket buffers can take, so the write blocks (design probe: up to about 36 MiB). */
    static final int WRITE_BYTES = 64 << 20;
    static final String INSERT_COMMAND = "INSERT INTO commands";
    static final Path TSV = Path.of("target", "it-evidence", "P3-3-StoreHalfOpenIT.tsv");

    private static TlsPostgres tls;

    private final List<AutoCloseable> cleanup = new ArrayList<>();

    @AfterEach
    void close() {
        for (int i = cleanup.size() - 1; i >= 0; i--) {
            try {
                cleanup.get(i).close();
            } catch (Exception ignored) {
                // best effort
            }
        }
        cleanup.clear();
    }

    @AfterAll
    static void stopTls() {
        if (tls != null) {
            tls.close();
            tls = null;
        }
    }

    private static synchronized TlsPostgres tls() {
        if (tls == null) {
            tls = TlsPostgres.start();
        }
        return tls;
    }

    private <T extends AutoCloseable> T keep(T c) {
        cleanup.add(c);
        return c;
    }

    private static PgBounds bounds(Duration call, Duration read) {
        return PgBounds.DEFAULT.withCall(call).withRead(read).withLogin(BOUND);
    }

    // ------------------------------------------------------------------ plain connections

    @Test
    void frozenReadFailsWithinTheCallBoundAndThePoolRecovers() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        FreezingTcpProxy proxy = keep(FreezingTcpProxy.open(authority(pg.dsn)));
        int proxyPort = proxy.listenAddress().getPort();
        PostgresStore store = keep(PostgresStore.open(retarget(pg.dsn, proxyPort) + "&pool_max_conns=2",
                bounds(BOUND, BOUND)));
        HikariDataSource hikari = (HikariDataSource) store.dataSource();
        store.ping();
        proxy.freeze();
        Running first = Running.start("frozen-read", store::listDevices);
        long firstMs = assertFailsWithinTheCallBound(first, BOUND, true);
        record("frozenReadFailsWithinTheCallBoundAndThePoolRecovers", "first_call_ms", firstMs, BOUND.plus(EPSILON));
        Thread.sleep(1000);
        Running second = Running.start("frozen-borrow", store::listDevices);
        long secondMs = assertFailsWithin(second, BOUND.plus(EPSILON));
        record("frozenReadFailsWithinTheCallBoundAndThePoolRecovers", "second_call_ms", secondMs, BOUND.plus(EPSILON));
        // While Hikari may still be opening one replacement through the frozen path, its socket is
        // ESTABLISHED but not yet counted; once the login bound has passed, sockets match the pool exactly.
        long settle = System.nanoTime() + BOUND.plusSeconds(2).toNanos();
        int established;
        int total;
        do {
            established = established(proxyPort);
            total = hikari.getHikariPoolMXBean().getTotalConnections();
            assertThat(established).as("ESTABLISHED sockets to the proxy, pool total %d", total)
                    .isLessThanOrEqualTo(total + 1);
            Thread.sleep(100);
        } while (System.nanoTime() < settle);
        established = established(proxyPort);
        total = hikari.getHikariPoolMXBean().getTotalConnections();
        assertThat(established).as("ESTABLISHED sockets to the proxy after the login bound").isEqualTo(total);
        assertThat(threadsInAPgjdbcRead()).as("platform threads blocked in a pgjdbc read").isEmpty();
        proxy.thaw();
        long t0 = System.nanoTime();
        awaitSuccess(store::ping, BOUND.plusSeconds(5));
        store.listDevices();
        record("frozenReadFailsWithinTheCallBoundAndThePoolRecovers", "recovered_ms", millisSince(t0),
                BOUND.plusSeconds(5));
    }

    @Test
    void frozenWriteFailsWithinTheCallBound() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        URI u = URI.create(pg.dsn);
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open(u.getHost(), u.getPort()));
        PostgresStore store = keep(PostgresStore.open(retarget(pg.dsn, proxy.port()) + "&pool_max_conns=2",
                bounds(BOUND, BOUND)));
        CommandSetUp setUp = CommandSetUp.on(store);
        proxy.freezeOnPattern(INSERT_COMMAND);
        Running call = Running.start("frozen-write", () -> setUp.createLarge(store));
        assertInASocketWriteAt(call, Duration.ofMillis(2500));
        long ms = assertFailsWithinTheCallBound(call, BOUND, true);
        record("frozenWriteFailsWithinTheCallBound", "call_ms", ms, BOUND.plus(EPSILON));
        assertThat(pg.pool.sql("SELECT count(*) FROM commands WHERE device_id = ?").param(setUp.deviceId)
                .query(Long.class).single()).as("commands rows").isZero();
        proxy.cut();
        long t0 = System.nanoTime();
        awaitSuccess(store::ping, BOUND.plusSeconds(5));
        record("frozenWriteFailsWithinTheCallBound", "recovered_ms", millisSince(t0), BOUND.plusSeconds(5));
    }

    @Test
    void frozenReadFailsWithinTheReadFloor() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        FreezingTcpProxy proxy = keep(FreezingTcpProxy.open(authority(pg.dsn)));
        PostgresStore store = keep(PostgresStore.open(retarget(pg.dsn, proxy.listenAddress().getPort()),
                bounds(Duration.ZERO, BOUND)));
        assertThat(store.deadline()).as("watchdog off").isNull();
        store.ping();
        proxy.freeze();
        Running call = Running.start("frozen-read-floor", store::listDevices);
        long ms = assertFailsWithinTheCallBound(call, BOUND, true);
        record("frozenReadFailsWithinTheReadFloor", "call_ms", ms, BOUND.plus(EPSILON));
    }

    @Test
    void callBoundCoversTheBorrowWait() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        PostgresStore store = keep(PostgresStore.open(pg.dsn + "&pool_max_conns=1", bounds(BOUND, BOUND)));
        CommandSetUp setUp = CommandSetUp.on(store);
        // The only pooled connection waits on a device lock a direct session holds: only the watchdog ends it.
        try (Connection holder = java.sql.DriverManager.getConnection(jdbc(pg.dsn), user(pg.dsn), password(pg.dsn));
                Statement st = holder.createStatement()) {
            st.execute("SELECT pg_advisory_lock(hashtext('" + setUp.deviceId + "'))");
            Running blocked = Running.start("lock-wait", () -> store.acquireLease(setUp.deviceId, "bob",
                    Duration.ofMinutes(1), Instant.now()));
            Thread.sleep(500);
            Running waiting = Running.start("borrow-wait", store::listDevices);
            long waitMs = assertFailsWithin(waiting, BOUND.plus(EPSILON));
            long blockedMs = assertFailsWithinTheCallBound(blocked, BOUND, false);
            record("callBoundCoversTheBorrowWait", "borrow_wait_ms", waitMs, BOUND.plus(EPSILON));
            record("callBoundCoversTheBorrowWait", "lock_wait_ms", blockedMs, BOUND.plus(EPSILON));
            st.execute("SELECT pg_advisory_unlock_all()");
        }
        awaitSuccess(store::ping, BOUND.plusSeconds(5));
    }

    @Test
    void defaultBoundsEndAFrozenCallAt35Seconds() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        FreezingTcpProxy proxy = keep(FreezingTcpProxy.open(authority(pg.dsn)));
        PostgresStore store = keep(PostgresStore.open(retarget(pg.dsn, proxy.listenAddress().getPort()),
                PgBounds.DEFAULT));
        store.ping();
        proxy.freeze();
        Running call = Running.start("frozen-default", store::listDevices);
        long ms = assertFailsWithinTheCallBound(call, PgBounds.DEFAULT.call(), Duration.ofSeconds(2), true);
        record("defaultBoundsEndAFrozenCallAt35Seconds", "call_ms", ms, 37_000);
    }

    /** Two stores connecting at once each keep their own sockets. */
    @Test
    void twoStoresConnectingAtOnceTrackTheirOwnSockets() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        PostgresStore a = keep(PostgresStore.open(pg.dsn + "&pool_max_conns=4", bounds(BOUND, BOUND)));
        PostgresStore b = keep(PostgresStore.open(pg.dsn + "&pool_max_conns=4", bounds(BOUND, BOUND)));
        List<Connection> conns = new ArrayList<>();
        List<PostgresStore> owners = new ArrayList<>();
        CountDownLatch go = new CountDownLatch(1);
        List<Thread> borrowers = new ArrayList<>();
        List<Throwable> failures = new ArrayList<>();
        for (PostgresStore s : List.of(a, b)) {
            for (int i = 0; i < 4; i++) {
                borrowers.add(Thread.ofPlatform().start(() -> {
                    try {
                        go.await();
                        Connection c = s.dataSource().getConnection();
                        synchronized (conns) {
                            conns.add(c);
                            owners.add(s);
                        }
                    } catch (Throwable e) {
                        synchronized (failures) {
                            failures.add(e);
                        }
                    }
                }));
            }
        }
        go.countDown();
        for (Thread t : borrowers) {
            t.join(30_000);
        }
        assertThat(failures).isEmpty();
        assertThat(conns).hasSize(8);
        Set<Socket> sockets = new HashSet<>();
        for (int i = 0; i < conns.size(); i++) {
            PostgresStore owner = owners.get(i);
            PostgresStore other = owner == a ? b : a;
            Socket s = owner.transportOf(conns.get(i));
            assertThat(s).as("recorded socket of connection %d", i).isNotNull();
            assertThat(s).as("recorded socket is pgjdbc's live socket (%d)", i).isSameAs(liveSocket(conns.get(i)));
            assertThat(other.transportOf(conns.get(i))).as("the other store has no socket for connection %d", i)
                    .isNull();
            sockets.add(s);
        }
        assertThat(sockets).as("distinct sockets").hasSize(8);
        // Closing one connection's socket breaks that connection only.
        owners.get(0).transportOf(conns.get(0)).close();
        assertThatThrownBy(() -> selectOne(conns.get(0))).isInstanceOf(SQLException.class);
        for (int i = 1; i < conns.size(); i++) {
            assertThat(selectOne(conns.get(i))).as("connection %d", i).isEqualTo(1);
        }
        for (Connection c : conns) {
            c.close();
        }
    }

    // A cold pool occasionally left one borrower waiting at three live sockets with a limit of four.
    // Each repetition has its own test instance, database schema and pair of new pools.
    @RepeatedTest(24)
    void coldPoolHandoffsCannotStrandTheLastBorrower() throws Exception {
        twoStoresConnectingAtOnceTrackTheirOwnSockets();
    }

    @Test
    void aFullPoolReusesItsSingleSocketAcrossWaitingBorrowers() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        PostgresStore store = keep(PostgresStore.open(pg.dsn + "&pool_max_conns=1", bounds(BOUND, BOUND)));
        HikariDataSource ds = (HikariDataSource) store.dataSource();
        var pool = ds.getHikariPoolMXBean();
        List<Future<Socket>> waiting = new ArrayList<>();
        try (var workers = Executors.newFixedThreadPool(4)) {
            Socket original;
            try (Connection holder = ds.getConnection()) {
                original = liveSocket(holder);
                for (int i = 0; i < 4; i++) {
                    waiting.add(workers.submit(() -> {
                        try (Connection borrowed = ds.getConnection()) {
                            assertThat(selectOne(borrowed)).isEqualTo(1);
                            return liveSocket(borrowed);
                        }
                    }));
                }
                long until = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(ds.getConnectionTimeout()) / 2;
                while (pool.getThreadsAwaitingConnection() < 4 && System.nanoTime() < until) {
                    Thread.sleep(1);
                }
                assertThat(pool.getThreadsAwaitingConnection()).isEqualTo(4);
                assertThat(pool.getTotalConnections()).isEqualTo(1);
            }
            for (var result : waiting) {
                assertThat(result.get(3, TimeUnit.SECONDS)).isSameAs(original);
            }
            assertThat(pool.getTotalConnections()).isEqualTo(1);
            assertThat(pool.getThreadsAwaitingConnection()).isZero();
        }
    }

    // ------------------------------------------------------------------ TLS

    @ParameterizedTest
    @ValueSource(strings = {"require", "prefer"})
    void frozenTlsWriteFailsWithinTheCallBound(String sslmode) throws Exception {
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        PostgresStore store = keep(PostgresStore.open(pg.url(proxy.port(), sslmode, "&pool_max_conns=1"),
                bounds(BOUND, BOUND)));
        assertEveryPooledConnectionIsTlsThroughTheProxy(store, proxy);
        CommandSetUp setUp = CommandSetUp.on(store);
        store.ping();
        proxy.freezeAfterBytes(1 << 20);
        Running call = Running.start("frozen-tls-write", () -> setUp.createLarge(store));
        assertInASocketWriteAt(call, Duration.ofMillis(2500));
        long ms = assertFailsWithinTheCallBound(call, BOUND, true);
        record("frozenTlsWriteFailsWithinTheCallBound[" + sslmode + "]", "call_ms", ms, BOUND.plus(EPSILON));
        assertThat(pg.count("SELECT count(*) FROM commands WHERE device_id = ?", setUp.deviceId)).isZero();
        proxy.cut();
        awaitSuccess(store::ping, BOUND.plusSeconds(5));
    }

    @Test
    void frozenTlsReadFailsWithinTheCallBound() throws Exception {
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        PostgresStore store = keep(PostgresStore.open(pg.url(proxy.port(), "require", "&pool_max_conns=1"),
                bounds(BOUND, Duration.ZERO)));
        assertEveryPooledConnectionIsTlsThroughTheProxy(store, proxy);
        store.ping();
        proxy.freezeAll();
        Running call = Running.start("frozen-tls-read", store::listDevices);
        long ms = assertFailsWithinTheCallBound(call, BOUND, true);
        record("frozenTlsReadFailsWithinTheCallBound", "call_ms", ms, BOUND.plus(EPSILON));
    }

    /**
     * End-to-end check of the TLS borrow path (call 3 s: validation 750 ms, connectionTimeout 1500 ms). It does not
     * provoke the worst case (a validation that starts just before connectionTimeout), which the budget arithmetic
     * pinned by {@code StoreLoginBoundTest.poolBudgets} covers.
     */
    @Test
    void borrowValidationOnAFrozenTlsPathStaysInsideTheCallBound() throws Exception {
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        PostgresStore store = keep(PostgresStore.open(pg.url(proxy.port(), "require", "&pool_max_conns=1"),
                bounds(BOUND, BOUND)));
        assertEveryPooledConnectionIsTlsThroughTheProxy(store, proxy);
        store.ping();
        Thread.sleep(800);
        proxy.freezeAll();
        Running call = Running.start("frozen-tls-borrow", store::listDevices);
        long ms = assertFailsWithin(call, BOUND.plus(EPSILON));
        record("borrowValidationOnAFrozenTlsPathStaysInsideTheCallBound", "call_ms", ms, BOUND.plus(EPSILON));
    }

    @Test
    void closingTheStoreEndsABlockedTlsWrite() throws Exception {
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        PostgresStore store = PostgresStore.open(pg.url(proxy.port(), "require", "&pool_max_conns=1"),
                bounds(Duration.ofSeconds(30), Duration.ofSeconds(30)));
        CommandSetUp setUp = CommandSetUp.on(store);
        store.ping();
        proxy.freezeAfterBytes(1 << 20);
        Running call = Running.start("tls-write-at-close", () -> setUp.createLarge(store));
        assertInASocketWriteAt(call, Duration.ofMillis(2500));
        long t0 = System.nanoTime();
        Running closing = Running.start("store-close", () -> {
            store.close();
            return null;
        });
        assertThat(call.await(EPSILON)).as("the call ended within %s of close()", EPSILON).isTrue();
        assertThat(call.error()).isNotNull();
        assertThat(closing.await(Duration.ofSeconds(3))).as("close() returned within 3 s").isTrue();
        record("closingTheStoreEndsABlockedTlsWrite", "close_to_failure_ms", call.endedMillisAfter(t0), 1500);
    }

    @Test
    void cancelRequestsDoNotMoveTheTransport() throws Exception {
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        PostgresStore store = keep(PostgresStore.open(pg.url(proxy.port(), "require", "&pool_max_conns=1"),
                bounds(BOUND, BOUND)));
        try (Connection c = store.dataSource().getConnection()) {
            Socket before = store.transportOf(c);
            assertThat(before).isNotNull();
            int portsBefore = proxy.clientPorts().size();
            c.unwrap(PgConnection.class).cancelQuery();
            long until = System.nanoTime() + Duration.ofSeconds(5).toNanos();
            while (proxy.clientPorts().size() == portsBefore && System.nanoTime() < until) {
                Thread.sleep(20);
            }
            assertThat(proxy.clientPorts()).as("the cancel request opened its own socket").hasSize(portsBefore + 1);
            assertThat(store.transportOf(c)).isSameAs(before);
            assertThat(selectOne(c)).isEqualTo(1);
        }
    }

    @Test
    void bareSocketFactoryArgTlsWriteFailsWithinTheCallBound() throws Exception {
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        PostgresStore store = keep(PostgresStore.open(jdbcWithSocketFactoryArg(pg, proxy.port()),
                bounds(BOUND, BOUND)));
        assertEveryPooledConnectionIsTlsThroughTheProxy(store, proxy);
        CommandSetUp setUp = CommandSetUp.on(store);
        store.ping();
        proxy.freezeAfterBytes(1 << 20);
        Running call = Running.start("bare-arg-tls-write", () -> setUp.createLarge(store));
        assertInASocketWriteAt(call, Duration.ofMillis(2500));
        long ms = assertFailsWithinTheCallBound(call, BOUND, true);
        record("bareSocketFactoryArgTlsWriteFailsWithinTheCallBound", "call_ms", ms, BOUND.plus(EPSILON));
    }

    /**
     * If the tracker's token were carried in {@code socketFactoryArg} (the v3 mechanism), a bare
     * {@code socketFactoryArg} URL would lose the token, the tracker would record no socket, and
     * {@link #bareSocketFactoryArgTlsWriteFailsWithinTheCallBound} could not open its store.
     */
    @Test
    void withTheTokenOnSocketFactoryArgTheOpenFailsClosed() throws Exception {
        String saved = PgTransportFactory.tokenKey;
        PgTransportFactory.tokenKey = "socketFactoryArg";
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        try {
            assertThatThrownBy(() -> {
                PostgresStore store = PostgresStore.open(jdbcWithSocketFactoryArg(pg, proxy.port()),
                        bounds(BOUND, BOUND));
                try {
                    assertThat(store.transportOf(store.dataSource().getConnection()))
                            .as("tracked socket")
                            .isNotNull();
                } finally {
                    store.close();
                }
            }).isInstanceOfAny(AssertionError.class, RuntimeException.class)
                    .hasMessageContaining("missing PostgreSQL transport");
        } finally {
            PgTransportFactory.tokenKey = saved;
            proxy.cut();
        }
    }

    // ------------------------------------------------------------------ negative controls (every build)

    @Test
    void withoutBoundsAFrozenReadStaysBlocked() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        FreezingTcpProxy proxy = keep(FreezingTcpProxy.open(authority(pg.dsn)));
        PostgresStore store = keep(PostgresStore.open(retarget(pg.dsn, proxy.listenAddress().getPort()),
                PgBounds.NONE));
        store.ping();
        proxy.freeze();
        Running call = Running.start("unbounded-read", store::listDevices);
        assertThatThrownBy(() -> assertFailsWithinTheCallBound(call, BOUND, true)).isInstanceOf(AssertionError.class);
        assertThat(call.awaitUntil(call.startNanos + BOUND.multipliedBy(2).toNanos()))
                .as("still blocked at 3 s + 3 s").isFalse();
        proxy.cut();
        assertThat(call.await(Duration.ofSeconds(10))).isTrue();
    }

    @Test
    void withoutTheWatchdogAFrozenWriteStaysBlocked() throws Exception {
        PostgresTestSupport pg = keep(PostgresTestSupport.create());
        URI u = URI.create(pg.dsn);
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open(u.getHost(), u.getPort()));
        PostgresStore store = keep(PostgresStore.open(retarget(pg.dsn, proxy.port()) + "&pool_max_conns=2",
                bounds(Duration.ZERO, BOUND)));
        CommandSetUp setUp = CommandSetUp.on(store);
        proxy.freezeOnPattern(INSERT_COMMAND);
        Running call = Running.start("unwatched-write", () -> setUp.createLarge(store));
        assertThatThrownBy(() -> assertFailsWithinTheCallBound(call, BOUND, true)).isInstanceOf(AssertionError.class);
        assertThat(call.awaitUntil(call.startNanos + BOUND.multipliedBy(2).toNanos()))
                .as("still blocked at 3 s + 3 s").isFalse();
        assertThat(inASocketWrite(call.thread)).as("blocked in a socket write").isTrue();
        proxy.cut();
        assertThat(call.await(Duration.ofSeconds(10))).isTrue();
    }

    @Test
    void withAbortAloneAFrozenTlsWriteStaysBlocked() throws Exception {
        TlsPostgres pg = tls();
        PatternFreezeProxy proxy = keep(PatternFreezeProxy.open("127.0.0.1", pg.port));
        PostgresStore store = keep(PostgresStore.open(pg.url(proxy.port(), "require", "&pool_max_conns=1"),
                bounds(BOUND, BOUND), StoreDeadline.Mode.ABORT_ONLY));
        assertEveryPooledConnectionIsTlsThroughTheProxy(store, proxy);
        CommandSetUp setUp = CommandSetUp.on(store);
        store.ping();
        proxy.freezeAfterBytes(1 << 20);
        Running call = Running.start("abort-only-tls-write", () -> setUp.createLarge(store));
        assertThatThrownBy(() -> assertFailsWithinTheCallBound(call, BOUND, true)).isInstanceOf(AssertionError.class);
        assertThat(call.awaitUntil(call.startNanos + BOUND.multipliedBy(2).toNanos()))
                .as("still blocked at 3 s + 3 s").isFalse();
        assertThat(inASocketWrite(call.thread)).as("blocked in a socket write").isTrue();
        proxy.cut();
        assertThat(call.await(Duration.ofSeconds(10))).isTrue();
    }

    // ------------------------------------------------------------------ helpers

    /** A device with a lease, ready for a command whose payload is one {@link #WRITE_BYTES} JSON string. */
    record CommandSetUp(String deviceId, String leaseId) {
        static CommandSetUp on(PostgresStore store) {
            Instant now = Instant.now();
            DeviceSession sess = store.registerSession(new Device(UUID.randomUUID().toString(), "", "sim",
                    List.of("PAUSE_TASK"), null, null), "gw-a", now);
            Lease l = store.acquireLease(sess.deviceId(), "alice", Duration.ofHours(1), now);
            return new CommandSetUp(sess.deviceId(), l.id());
        }

        Object createLarge(PostgresStore store) {
            String payload = "\"" + "a".repeat(WRITE_BYTES) + "\"";
            Instant now = Instant.now();
            return store.createCommand(new CreateCommandRequest("alice", Role.OPERATOR, deviceId, leaseId,
                    UUID.randomUUID().toString(), "PAUSE_TASK", payload, DeliveryPolicy.REQUIRE_ONLINE,
                    now.plus(Duration.ofMinutes(1))), now);
        }
    }

    /** A store call on its own platform thread. */
    static final class Running {
        final Thread thread;
        final long startNanos;
        private final AtomicReference<Throwable> error = new AtomicReference<>();
        private volatile long endNanos;

        private Running(String name, Callable<?> body) {
            CountDownLatch started = new CountDownLatch(1);
            long[] start = new long[1];
            this.thread = Thread.ofPlatform().daemon().name(name).unstarted(() -> {
                start[0] = System.nanoTime();
                started.countDown();
                try {
                    body.call();
                } catch (Throwable e) {
                    error.set(e);
                } finally {
                    endNanos = System.nanoTime();
                }
            });
            thread.start();
            try {
                started.await();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            this.startNanos = start[0];
        }

        static Running start(String name, Callable<?> body) {
            return new Running(name, body);
        }

        boolean await(Duration d) throws InterruptedException {
            return thread.join(d);
        }

        boolean awaitUntil(long nanos) throws InterruptedException {
            long left = nanos - System.nanoTime();
            return left <= 0 ? !thread.isAlive() : thread.join(Duration.ofNanos(left));
        }

        Throwable error() {
            return error.get();
        }

        long millis() {
            return Duration.ofNanos(endNanos - startNanos).toMillis();
        }

        long endedMillisAfter(long t0) {
            return Duration.ofNanos(endNanos - t0).toMillis();
        }
    }

    static long assertFailsWithinTheCallBound(Running call, Duration bound, boolean connectionFailure)
            throws InterruptedException {
        return assertFailsWithinTheCallBound(call, bound, EPSILON, connectionFailure);
    }

    /** The shared assertion: the call failed no earlier than {@code bound} and within {@code bound + slack}. */
    static long assertFailsWithinTheCallBound(Running call, Duration bound, Duration slack, boolean connectionFailure)
            throws InterruptedException {
        boolean ended = call.awaitUntil(call.startNanos + bound.plus(slack).toNanos());
        assertThat(ended).as("call ended within %s + %s", bound, slack).isTrue();
        assertThat(call.error()).as("call failed").isNotNull();
        long ms = call.millis();
        assertThat(ms).as("call duration").isBetween(bound.toMillis(), bound.plus(slack).toMillis());
        if (connectionFailure) {
            assertThat(sqlStates(call.error())).as("SQLState chain of %s", chain(call.error())).contains("08006");
        }
        return ms;
    }

    static long assertFailsWithin(Running call, Duration limit) throws InterruptedException {
        boolean ended = call.awaitUntil(call.startNanos + limit.toNanos());
        assertThat(ended).as("call ended within %s", limit).isTrue();
        assertThat(call.error()).as("call failed").isNotNull();
        return call.millis();
    }

    static String chain(Throwable e) {
        StringBuilder b = new StringBuilder();
        for (Throwable c = e; c != null; c = c.getCause()) {
            b.append(c.getClass().getName()).append(": ").append(c.getMessage());
            for (Throwable s : c.getSuppressed()) {
                b.append(" [suppressed ").append(s.getClass().getName()).append(": ").append(s.getMessage())
                        .append(s.getCause() == null ? "" : " <- " + s.getCause()).append(']');
            }
            if (c instanceof TransactionSystemException tse && tse.getApplicationException() != null) {
                b.append(" [application ").append(chain(tse.getApplicationException())).append(']');
            }
            b.append(" <- ");
        }
        return b.toString();
    }

    /**
     * SQLStates on the cause chain. In a transaction the statement's failure is the application exception of the
     * rollback's {@link TransactionSystemException} (the rollback then fails on the evicted connection), so that
     * chain is followed too.
     */
    static List<String> sqlStates(Throwable e) {
        List<String> states = new ArrayList<>();
        for (Throwable c = e; c != null; c = c.getCause()) {
            if (c instanceof SQLException s && s.getSQLState() != null) {
                states.add(s.getSQLState());
            }
            if (c instanceof TransactionSystemException tse && tse.getApplicationException() != null) {
                states.addAll(sqlStates(tse.getApplicationException()));
            }
        }
        return states;
    }

    /** Samples the call's stack at {@code at} after its start; a socket write frame must be on it. */
    static void assertInASocketWriteAt(Running call, Duration at) throws InterruptedException {
        long wait = call.startNanos + at.toNanos() - System.nanoTime();
        if (wait > 0) {
            Thread.sleep(Duration.ofNanos(wait));
        }
        assertThat(call.thread.isAlive()).as("call still running at %s", at).isTrue();
        assertThat(inASocketWrite(call.thread)).as("call in a socket write at %s: %s", at,
                List.of(call.thread.getStackTrace())).isTrue();
    }

    static boolean inASocketWrite(Thread t) {
        for (StackTraceElement f : t.getStackTrace()) {
            String c = f.getClassName();
            String m = f.getMethodName();
            if ((c.equals("sun.nio.ch.NioSocketImpl") && m.toLowerCase().contains("write"))
                    || (c.equals("java.net.Socket$SocketOutputStream") && m.equals("write"))) {
                return true;
            }
        }
        return false;
    }

    static List<String> threadsInAPgjdbcRead() {
        List<String> found = new ArrayList<>();
        Thread.getAllStackTraces().forEach((t, frames) -> {
            boolean pg = false;
            boolean read = false;
            for (StackTraceElement f : frames) {
                pg |= f.getClassName().startsWith("org.postgresql.core.");
                read |= f.getClassName().equals("sun.nio.ch.NioSocketImpl") && f.getMethodName().contains("read");
            }
            if (pg && read) {
                found.add(t.getName());
            }
        });
        return found;
    }

    private void assertEveryPooledConnectionIsTlsThroughTheProxy(PostgresStore store, PatternFreezeProxy proxy)
            throws SQLException {
        try (Connection c = store.dataSource().getConnection(); Statement st = c.createStatement();
                ResultSet rs = st.executeQuery("SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()")) {
            assertThat(rs.next()).isTrue();
            assertThat(rs.getBoolean(1)).as("pooled connection is TLS").isTrue();
            Socket transport = store.transportOf(c);
            assertThat(transport).as("recorded plain socket").isNotNull();
            assertThat(proxy.clientPorts()).as("recorded socket is the live one").contains(transport.getLocalPort());
        }
    }

    static void awaitSuccess(Runnable call, Duration within) throws InterruptedException {
        long until = System.nanoTime() + within.toNanos();
        RuntimeException last = null;
        while (System.nanoTime() < until) {
            try {
                call.run();
                return;
            } catch (RuntimeException e) {
                last = e;
                Thread.sleep(100);
            }
        }
        throw new AssertionError("no success within " + within, last);
    }

    static int selectOne(Connection c) throws SQLException {
        try (Statement st = c.createStatement(); ResultSet rs = st.executeQuery("SELECT 1")) {
            rs.next();
            return rs.getInt(1);
        }
    }

    /** pgjdbc's socket of a plain connection (the one its stream reads and writes). */
    private static Socket liveSocket(Connection c) throws SQLException {
        try {
            Object exec = c.unwrap(PgConnection.class).getQueryExecutor();
            var field = org.postgresql.core.QueryExecutorBase.class.getDeclaredField("pgStream");
            field.setAccessible(true);
            return ((org.postgresql.core.PGStream) field.get(exec)).getSocket();
        } catch (ReflectiveOperationException e) {
            throw new SQLException(e);
        }
    }

    /** Client sockets in the ESTABLISHED state whose remote port is {@code port} (this JVM is the only client). */
    static int established(int port) throws IOException {
        int n = 0;
        for (String file : List.of("/proc/net/tcp", "/proc/net/tcp6")) {
            Path p = Path.of(file);
            if (!Files.exists(p)) {
                continue;
            }
            List<String> lines = Files.readAllLines(p);
            for (String line : lines.subList(1, lines.size())) {
                String[] f = line.trim().split("\\s+");
                String remote = f[2];
                int remotePort = Integer.parseInt(remote.substring(remote.indexOf(':') + 1), 16);
                if (remotePort == port && f[3].equals("01")) {
                    n++;
                }
            }
        }
        return n;
    }

    static InetSocketAddress authority(String dsn) {
        URI u = URI.create(dsn);
        return new InetSocketAddress(u.getHost(), u.getPort());
    }

    /**
     * JDBC URL so {@code socketFactoryArg} stays a driver property. On a {@code postgres://} URL {@link PgUrl}
     * would send that key to the server as a runtime parameter.
     */
    private static String jdbcWithSocketFactoryArg(TlsPostgres pg, int port) {
        URI u = URI.create(pg.url(port, "require", ""));
        String ui = u.getUserInfo();
        int colon = ui.indexOf(':');
        String user = URLEncoder.encode(URLDecoder.decode(ui.substring(0, colon), StandardCharsets.UTF_8),
                StandardCharsets.UTF_8);
        String pass = URLEncoder.encode(URLDecoder.decode(ui.substring(colon + 1), StandardCharsets.UTF_8),
                StandardCharsets.UTF_8);
        return "jdbc:postgresql://" + u.getHost() + ":" + u.getPort() + u.getPath()
                + "?user=" + user + "&password=" + pass + "&sslmode=require&socketFactoryArg=bare-arg";
    }

    /** The DSN with host:port replaced by the local proxy; userinfo, path and query kept. */
    static String retarget(String dsn, int port) {
        URI u = URI.create(dsn);
        return dsn.replaceFirst("@" + java.util.regex.Pattern.quote(u.getHost() + ":" + u.getPort()),
                "@127.0.0.1:" + port);
    }

    private static String jdbc(String dsn) {
        URI u = URI.create(dsn);
        return "jdbc:postgresql://" + u.getHost() + ":" + u.getPort() + u.getPath() + "?sslmode=disable";
    }

    private static String user(String dsn) {
        String ui = URI.create(dsn).getUserInfo();
        return ui.substring(0, ui.indexOf(':'));
    }

    private static String password(String dsn) {
        String ui = URI.create(dsn).getUserInfo();
        return ui.substring(ui.indexOf(':') + 1);
    }

    static long millisSince(long t0) {
        return Duration.ofNanos(System.nanoTime() - t0).toMillis();
    }

    private static void record(String test, String quantity, long value, Duration bound) {
        record(test, quantity, value, bound.toMillis());
    }

    /** One TSV row per measurement, with the UTC time it was taken. */
    static synchronized void record(String test, String quantity, long value, long bound) {
        try {
            Files.createDirectories(TSV.getParent());
            if (!Files.exists(TSV)) {
                Files.writeString(TSV, "utc\tclass\ttest\tquantity\tvalue_ms\tbound_ms\n", StandardCharsets.UTF_8);
            }
            Files.writeString(TSV, Instant.now() + "\tStoreHalfOpenIT\t" + test + "\t" + quantity + "\t" + value
                    + "\t" + bound + "\n", StandardCharsets.UTF_8, StandardOpenOption.APPEND);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
    }
}
