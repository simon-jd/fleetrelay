package dev.fleetrelay.store;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.Optional;
import java.util.Properties;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import org.postgresql.PGConnection;

/**
 * Dispatcher leadership ({@code TryDispatcherLeadership} in {@code postgres/store.go}): a session advisory lock on
 * {@code hashtext('fleetrelay-dispatcher-v1')} held for the process lifetime on a dedicated
 * {@link DriverManager} connection outside the Hikari pool.
 *
 * <p>{@link #check()} runs on the caller, never on the leadership thread. Any exception from {@link #check()} means
 * leadership is lost: stop and exit 0 (Go {@code main.go} treats a failed check as exit 0, and an acquire failure as
 * exit 1). A failed check is not an {@link OperationCancelledException}. The only success path moves the phase from
 * {@code CHECKING} back to {@code OPEN}. {@link #check()} never releases the lock.
 *
 * <p>The read bound is {@link PgBounds#leaderRead} (2 s): {@code socketTimeout} on the leader connection plus
 * {@code setNetworkTimeout}. On TLS a read it ends takes up to twice that, because pgjdbc's close after the
 * timeout goes through the JDK's TLS close, which reads once more under the same timeout; the dispatcher's 2 s
 * check context
 * interrupts its virtual thread first, which closes the socket. The login is bounded like a pooled connection's
 * ({@link PgBounds#login}, {@link PgConnectExecutor}). Statements on this connection do not call
 * {@code setQueryTimeout}: PgJDBC's query timeout opens a second connection to send {@code CancelRequest}, and a peer
 * that accepts and does not answer stalls that cancel for the driver's default 10 s, past the check and close bounds.
 */
public final class DispatcherLeadership implements AutoCloseable {

    static final String TRY_LOCK = "SELECT pg_try_advisory_lock(hashtext('fleetrelay-dispatcher-v1'))";
    static final String UNLOCK = "SELECT pg_advisory_unlock(hashtext('fleetrelay-dispatcher-v1'))";
    static final String HELD = """
            SELECT EXISTS(
            \t\t\tSELECT 1 FROM pg_locks
            \t\t\tWHERE locktype='advisory' AND pid=pg_backend_pid() AND granted
            \t\t)""";

    /** Go's error text when the lock is no longer held. */
    public static final String LOST = "dispatcher advisory leadership lost";

    enum Phase {
        OPEN, CHECKING, LOST, CLOSED
    }

    /** Runs after the dedicated connection is open and before the lock query. Tests use it to fail unchecked. */
    static volatile Runnable afterConnected;

    private final Connection conn;
    private final ExecutorService executor;
    private final AtomicReference<Phase> phase = new AtomicReference<>(Phase.OPEN);
    private final AtomicInteger queries = new AtomicInteger();
    private volatile CountDownLatch heldEntered;
    private volatile CountDownLatch heldRelease;

    private DispatcherLeadership(Connection conn, ExecutorService executor) {
        this.conn = conn;
        this.executor = executor;
    }

    /**
     * Empty if another session holds the lock (Go: {@code acquired == false, err == nil}). Bounds from
     * {@link PgBounds#fromSystemProperties()}.
     */
    public static Optional<DispatcherLeadership> tryAcquire(PgUrl url) {
        return tryAcquire(url, PgBounds.fromSystemProperties());
    }

    /** {@link #tryAcquire(PgUrl)} with explicit bounds: {@link PgBounds#leaderRead} and the login bound. */
    public static Optional<DispatcherLeadership> tryAcquire(PgUrl url, PgBounds bounds) {
        OperationCancelledException.check();
        ExecutorService executor = Executors.newSingleThreadExecutor(r -> {
            Thread t = new Thread(r, "fleetrelay-leadership");
            t.setDaemon(true);
            return t;
        });
        Properties props = bounds.leaderProperties(url);
        Connection conn = null;
        try {
            Properties effective = PgLogin.effective(url.jdbcUrl(), props);
            String connectUrl = PgLogin.url(url.jdbcUrl(), props, effective);
            conn = DriverManager.getConnection(connectUrl, props);
            if (afterConnected != null) {
                afterConnected.run();
            }
            if (bounds.leaderRead().isPositive()) {
                conn.setNetworkTimeout(executor, (int) bounds.leaderRead().toMillis());
            }
            try (Statement st = conn.createStatement(); ResultSet rs = st.executeQuery(TRY_LOCK)) {
                rs.next();
                if (!rs.getBoolean(1)) {
                    closeQuietly(conn);
                    executor.shutdown();
                    return Optional.empty();
                }
                return Optional.of(new DispatcherLeadership(conn, executor));
            }
        } catch (RuntimeException | Error failure) {
            if (conn != null) {
                abortQuietly(conn, executor);
            }
            executor.shutdown();
            throw failure;
        } catch (SQLException e) {
            if (conn != null) {
                abortQuietly(conn, executor);
            }
            executor.shutdown();
            throw new StoreException(e.getMessage(), e);
        }
    }

    /**
     * Throws if the lock is no longer held or the connection failed. The caller must then stop dispatching. Overlapping
     * calls also lose leadership, so the in-flight check fails its post-read phase test.
     */
    public void check() {
        Phase now = phase.get();
        if (now == Phase.LOST || now == Phase.CLOSED) {
            throw new IllegalStateException(LOST);
        }
        if (!phase.compareAndSet(Phase.OPEN, Phase.CHECKING)) {
            phase.compareAndSet(Phase.CHECKING, Phase.LOST);
            throw new IllegalStateException(LOST);
        }
        boolean held = false;
        try {
            OperationCancelledException.check();
            try {
                held = queryHeld();
            } catch (SQLException e) {
                throw new StoreException(e.getMessage(), e);
            }
            pauseAfterHeld();
        } catch (RuntimeException | Error e) {
            phase.compareAndSet(Phase.CHECKING, Phase.LOST);
            throw e;
        }
        if (!(held && phase.compareAndSet(Phase.CHECKING, Phase.OPEN))) {
            phase.compareAndSet(Phase.CHECKING, Phase.LOST);
            throw new IllegalStateException(LOST);
        }
    }

    /** Backend pid from {@code BackendKeyData}. From {@code LOST} or {@code CLOSED} this throws and runs no query. */
    int backendPid() {
        Phase now = phase.get();
        if (now == Phase.LOST || now == Phase.CLOSED) {
            throw new IllegalStateException(LOST);
        }
        try {
            return conn.unwrap(PGConnection.class).getBackendPID();
        } catch (SQLException e) {
            throw new StoreException(e.getMessage(), e);
        }
    }

    /**
     * Go's {@code release}. From {@code CHECKING} this only aborts the connection. From {@code OPEN} or {@code LOST} it
     * runs unlock (errors ignored) and then aborts. It never calls {@link Connection#close()} on the caller thread,
     * which would send {@code Terminate} and block on a dead socket, and it does not call {@code setQueryTimeout}.
     */
    @Override
    public void close() {
        Phase prev = phase.getAndSet(Phase.CLOSED);
        if (prev == Phase.CLOSED) {
            return;
        }
        if (prev != Phase.CHECKING) {
            try (Statement st = conn.createStatement()) {
                st.execute(UNLOCK);
            } catch (SQLException ignored) {
                // Go ignores the unlock error; closing the session releases the lock anyway.
            }
        }
        abortQuietly(conn, executor);
        executor.shutdown();
    }

    /**
     * Drops a dedicated connection that startup acquired and then could not hand off. No UNLOCK: that round trip
     * would wait on the same frozen peer the signal is leaving. The running loop still uses {@link #close}.
     */
    public void discard() {
        Phase prev = phase.getAndSet(Phase.CLOSED);
        if (prev == Phase.CLOSED) {
            return;
        }
        abortQuietly(conn, executor);
        executor.shutdown();
    }

    Phase phase() {
        return phase.get();
    }

    /** Increments only when {@link #check()} creates its statement. */
    int queryCount() {
        return queries.get();
    }

    /**
     * Test hook. After a successful held read and before the success transition, counts down {@code entered} and waits
     * on {@code release}. An interrupt restores the flag and fails the check. Null in production.
     */
    void armAfterHeld(CountDownLatch entered, CountDownLatch release) {
        this.heldEntered = entered;
        this.heldRelease = release;
    }

    private boolean queryHeld() throws SQLException {
        queries.incrementAndGet();
        try (Statement st = conn.createStatement(); ResultSet rs = st.executeQuery(HELD)) {
            if (!rs.next()) {
                return false;
            }
            return rs.getBoolean(1);
        }
    }

    private void pauseAfterHeld() {
        CountDownLatch entered = heldEntered;
        CountDownLatch release = heldRelease;
        if (entered == null || release == null) {
            return;
        }
        entered.countDown();
        try {
            release.await();
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            throw new StoreException(LOST, e);
        }
    }

    private static void abortQuietly(Connection conn, ExecutorService executor) {
        try {
            conn.abort(executor);
        } catch (SQLException ignored) {
            // close must return even when the socket is already dead
        }
    }

    private static void closeQuietly(Connection c) {
        try {
            c.close();
        } catch (SQLException ignored) {
            // nothing to do
        }
    }
}
