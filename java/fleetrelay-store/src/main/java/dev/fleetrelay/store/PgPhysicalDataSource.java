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
                    creators.remove(Thread.currentThread());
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
        synchronized (this) {
            if (closing) {
                throw new SQLException("pool closing", "08003");
            }
            if (Boolean.TRUE.equals(worker.get())) {
                creators.add(Thread.currentThread());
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
