package dev.fleetrelay.store;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.ResultSet;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.Optional;

/**
 * Dispatcher leadership ({@code TryDispatcherLeadership} in {@code postgres/store.go}): a session advisory lock on
 * {@code hashtext('fleetrelay-dispatcher-v1')} held for the process lifetime on a dedicated
 * {@link DriverManager} connection outside the Hikari pool.
 *
 * <p>{@link #check()} must be called for the lifetime of the dispatcher (Go: every second). PostgreSQL releases
 * session locks when their connection is lost, so continuing after a failed check could create two active leaders.
 * {@link #close()} is Go's {@code release}: unlock with a 2 s timeout, then close the connection.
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

    private final Connection conn;
    private boolean closed;

    private DispatcherLeadership(Connection conn) {
        this.conn = conn;
    }

    /** Empty if another session holds the lock (Go: {@code acquired == false, err == nil}). */
    public static Optional<DispatcherLeadership> tryAcquire(PgUrl url) {
        OperationCancelledException.check();
        Connection conn;
        try {
            conn = DriverManager.getConnection(url.jdbcUrl(), url.properties());
        } catch (SQLException e) {
            throw new StoreException(e.getMessage(), e);
        }
        try (Statement st = conn.createStatement(); ResultSet rs = st.executeQuery(TRY_LOCK)) {
            rs.next();
            if (!rs.getBoolean(1)) {
                conn.close();
                return Optional.empty();
            }
            return Optional.of(new DispatcherLeadership(conn));
        } catch (SQLException e) {
            closeQuietly(conn);
            throw new StoreException(e.getMessage(), e);
        }
    }

    /** Throws if the lock is no longer held or the connection failed; the caller must then stop dispatching. */
    public synchronized void check() {
        OperationCancelledException.check();
        if (closed) {
            throw new IllegalStateException(LOST);
        }
        boolean held;
        try (Statement st = conn.createStatement(); ResultSet rs = st.executeQuery(HELD)) {
            rs.next();
            held = rs.getBoolean(1);
        } catch (SQLException e) {
            throw new StoreException(e.getMessage(), e);
        }
        if (!held) {
            throw new IllegalStateException(LOST);
        }
    }

    @Override
    public synchronized void close() {
        if (closed) {
            return;
        }
        closed = true;
        try (Statement st = conn.createStatement()) {
            st.setQueryTimeout(2);
            st.execute(UNLOCK);
        } catch (SQLException ignored) {
            // Go ignores the unlock error; closing the session releases the lock anyway.
        }
        closeQuietly(conn);
    }

    private static void closeQuietly(Connection c) {
        try {
            c.close();
        } catch (SQLException ignored) {
            // nothing to do
        }
    }
}
