package dev.fleetrelay.store;

import java.io.IOException;
import java.io.PrintWriter;
import java.net.Socket;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.SQLFeatureNotSupportedException;
import java.util.HashSet;
import java.util.List;
import java.util.Properties;
import java.util.Set;
import java.util.WeakHashMap;
import java.util.logging.Logger;
import javax.sql.DataSource;
import org.postgresql.Driver;
import org.postgresql.jdbc.PgConnection;

/**
 * Hikari's {@code dataSource} for one pool: opens each physical connection with pgjdbc and the bounded driver
 * properties ({@link PgBounds#poolProperties}), through {@link PgTransportFactory}, and remembers the plain TCP
 * socket of each connection so the watchdog can close it ({@link #transportOf}).
 *
 * <p>Each connect builds a driver-only URL ({@link PgLogin}), registers a holder, and passes the token on
 * {@link PgTransportFactory#tokenKey}. The holder is sealed when the connect returns and the token is removed in
 * {@code finally}. A login that produces no socket fails before the connection is published. An unpublished
 * connection is aborted on every exceptional path and when close wins the publication race. Hikari's
 * {@code setLoginTimeout} is ignored: the {@code loginTimeout} property and the driver-only URL govern.
 *
 * <p>Hikari's connection creators are virtual threads from {@link #poolThread}. The first {@code getConnection} on
 * such a thread registers it, before any driver I/O, for the life of that worker. {@link #stopLogins} rejects new
 * dials and interrupts those workers. The constructor's caller is not a pool worker and is not registered.
 *
 * <p>Hikari's creator sleeps with a backoff after a failed dial (10 ms doubling to 5 s). pgxpool dials for each
 * acquire that finds no idle connection, so once PostgreSQL is back Go answers at once. A creator whose last dial
 * failed is recorded until it dials again; {@link #wakeCreators} interrupts that sleep and the creator task ends
 * (Hikari stops a creator whose thread is interrupted). Each task Hikari queued was for one waiting borrow, so the
 * caller queues one creator in place of each task a wake ended ({@link PostgresStore.WakingPool}); the next one
 * dials at once. A worker inside a dial is never interrupted by a wake, and its next dial starts with the wake's
 * interrupt cleared.
 */
final class PgPhysicalDataSource implements DataSource {

    /** Runs under the connect lock, before publication. Tests use it to lose the race with {@link #stopLogins}. */
    static volatile Runnable beforePublish;

    private final String jdbcUrl;
    private final Properties properties;
    private final int loginSeconds;
    private final Driver driver = new Driver();
    /** Identity keys: {@link PgConnection} does not override {@code equals}. Entries leave with their connection. */
    private final WeakHashMap<PgConnection, Socket> transports = new WeakHashMap<>();
    /** Set only on this pool's Hikari workers, so another pool's threads are not enrolled here. */
    private final ThreadLocal<Boolean> worker = new ThreadLocal<>();
    private final Set<Thread> creators = new HashSet<>();
    /** Workers whose last dial failed and that have not dialled since: in Hikari's backoff sleep, or about to be. */
    private final Set<Thread> backingOff = new HashSet<>();
    /** Workers interrupted by {@link #wakeCreators} that have not dialled since. */
    private final Set<Thread> woken = new HashSet<>();
    /** {@code !backingOff.isEmpty()}, read without the monitor on every borrow. */
    private volatile boolean anyBackingOff;
    private boolean closing;

    PgPhysicalDataSource(String jdbcUrl, Properties properties, int loginSeconds) {
        this.jdbcUrl = jdbcUrl;
        this.properties = new Properties();
        this.properties.putAll(properties);
        this.loginSeconds = loginSeconds;
    }

    /** An unstarted virtual worker of this pool, named {@code fleetrelay-pg-worker}. */
    Thread poolThread(Runnable job) {
        return Thread.ofVirtual().name("fleetrelay-pg-worker").unstarted(() -> {
            worker.set(Boolean.TRUE);
            try {
                job.run();
            } finally {
                synchronized (this) {
                    Thread current = Thread.currentThread();
                    creators.remove(current);
                    backingOff.remove(current);
                    woken.remove(current);
                    anyBackingOff = !backingOff.isEmpty();
                }
                worker.remove();
            }
        });
    }

    /**
     * Rejects further dials and interrupts this pool's creators. The snapshot is taken under the monitor and the
     * interrupts run outside it. {@code fleetrelay.store.skip-creator-interrupt=true} still rejects dials but does
     * not interrupt (the pool-creator control).
     */
    void stopLogins() {
        List<Thread> owned;
        synchronized (this) {
            closing = true;
            owned = List.copyOf(creators);
        }
        if (Boolean.getBoolean("fleetrelay.store.skip-creator-interrupt")) {
            return;
        }
        for (Thread thread : owned) {
            thread.interrupt();
        }
    }

    /** True when some worker of this pool is in (or entering) Hikari's backoff sleep after a failed dial. */
    boolean creatorBackingOff() {
        return anyBackingOff;
    }

    /**
     * Ends the backoff sleep of every worker whose last dial failed, so the next creator dials now instead of after
     * the rest of the backoff. Returns how many workers were interrupted: each one's creator task ends, and the
     * caller queues a creator in place of each, so a wake never lowers the number of dials Hikari has queued for
     * waiting borrows. The interrupts run under the monitor, so a worker that starts a dial afterwards finds itself
     * in {@code woken} and clears exactly that interrupt; a worker already inside a dial is not in
     * {@code backingOff} and is never interrupted. Nothing happens (0) once the pool is closing.
     */
    int wakeCreators() {
        if (!anyBackingOff) {
            return 0;
        }
        synchronized (this) {
            if (closing) {
                return 0;
            }
            int woke = 0;
            for (Thread thread : backingOff) {
                woken.add(thread);
                thread.interrupt();
                woke++;
            }
            backingOff.clear();
            anyBackingOff = false;
            return woke;
        }
    }

    @Override
    public Connection getConnection() throws SQLException {
        return connect(properties);
    }

    @Override
    public Connection getConnection(String username, String password) throws SQLException {
        Properties copy = new Properties();
        copy.putAll(properties);
        if (username != null) {
            copy.setProperty("user", username);
        }
        if (password != null) {
            copy.setProperty("password", password);
        }
        return connect(copy);
    }

    private Connection connect(Properties base) throws SQLException {
        boolean pooled = Boolean.TRUE.equals(worker.get());
        synchronized (this) {
            if (closing) {
                throw new SQLException("pool closing", "08003");
            }
            if (pooled) {
                Thread current = Thread.currentThread();
                creators.add(current);
                backingOff.remove(current);
                anyBackingOff = !backingOff.isEmpty();
                if (woken.remove(current)) {
                    // The wake's interrupt (sent under this monitor). A close's interrupt follows closing = true,
                    // which the check above has already refused.
                    Thread.interrupted();
                }
            }
        }
        Properties call = new Properties();
        call.putAll(base);
        Properties effective = PgLogin.effective(jdbcUrl, call);
        String connectUrl = PgLogin.url(jdbcUrl, call, effective);
        String original = effective.getProperty("socketFactory");
        if (original != null && !original.equals(PgTransportFactory.class.getName())) {
            call.setProperty(PgTransportFactory.ORIGINAL, original);
        } else {
            call.remove(PgTransportFactory.ORIGINAL);
        }
        connectUrl = PgLogin.param(connectUrl, "socketFactory", PgTransportFactory.class.getName());
        PgTransportFactory.Holder holder = new PgTransportFactory.Holder();
        String token = PgTransportFactory.register(holder);
        call.setProperty("socketFactory", PgTransportFactory.class.getName());
        call.setProperty(PgTransportFactory.tokenKey, token);
        Connection connection = null;
        Socket socket = null;
        boolean published = false;
        try {
            connection = driver.connect(connectUrl, call);
            if (connection == null) {
                throw new SQLException("not a PostgreSQL JDBC URL");
            }
            socket = holder.seal();
            if (socket == null) {
                throw new SQLException("missing PostgreSQL transport");
            }
            Runnable hook = beforePublish;
            if (hook != null) {
                hook.run();
            }
            PgConnection pg = connection.unwrap(PgConnection.class);
            synchronized (this) {
                if (closing) {
                    throw new SQLException("pool closing", "08003");
                }
                synchronized (transports) {
                    transports.put(pg, socket);
                }
                published = true;
            }
            return connection;
        } catch (Throwable failure) {
            if (!published) {
                dispose(connection, socket);
            }
            if (pooled) {
                synchronized (this) {
                    if (!closing) {
                        backingOff.add(Thread.currentThread());
                        anyBackingOff = true;
                    }
                }
            }
            if (failure instanceof SQLException sql) {
                throw sql;
            }
            if (failure instanceof RuntimeException runtime) {
                throw runtime;
            }
            if (failure instanceof Error error) {
                throw error;
            }
            throw new SQLException(failure);
        } finally {
            holder.seal();
            PgTransportFactory.unregister(token);
        }
    }

    /** Closes the tracked socket and aborts a connection Hikari has not been given. */
    private static void dispose(Connection connection, Socket socket) {
        if (socket != null) {
            try {
                socket.close();
            } catch (IOException ignored) {
                // already closed
            }
        }
        if (connection != null) {
            try {
                connection.abort(Runnable::run);
            } catch (SQLException ignored) {
                // already closed
            }
        }
    }

    /** The plain TCP socket under {@code c} (a pool proxy or the driver connection), or null. Never blocks. */
    Socket transportOf(Connection c) {
        PgConnection pg;
        try {
            pg = c.unwrap(PgConnection.class);
        } catch (SQLException | RuntimeException e) {
            return null;
        }
        synchronized (transports) {
            return transports.get(pg);
        }
    }

    /** Connections with a recorded socket that are still reachable (test visibility). */
    int tracked() {
        synchronized (transports) {
            return transports.size();
        }
    }

    @Override
    public PrintWriter getLogWriter() {
        return null;
    }

    @Override
    public void setLogWriter(PrintWriter out) {
        // no log writer
    }

    @Override
    public void setLoginTimeout(int seconds) {
        // the loginTimeout driver property governs (PgBounds)
    }

    @Override
    public int getLoginTimeout() {
        return loginSeconds;
    }

    @Override
    public Logger getParentLogger() throws SQLFeatureNotSupportedException {
        throw new SQLFeatureNotSupportedException();
    }

    @Override
    public <T> T unwrap(Class<T> iface) throws SQLException {
        if (iface.isInstance(this)) {
            return iface.cast(this);
        }
        throw new SQLException("not a wrapper for " + iface.getName());
    }

    @Override
    public boolean isWrapperFor(Class<?> iface) {
        return iface.isInstance(this);
    }
}
