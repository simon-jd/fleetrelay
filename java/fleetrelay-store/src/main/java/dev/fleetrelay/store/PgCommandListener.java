package dev.fleetrelay.store;

import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.Properties;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.postgresql.PGConnection;
import org.postgresql.PGNotification;

final class PgCommandListener implements CommandListener {

    private final Connection connection;
    private final PGConnection pg;
    private final ExecutorService executor;
    private final int readMillis;
    private final int pollMillis;

    private PgCommandListener(Connection connection, ExecutorService executor, int readMillis) throws SQLException {
        this.connection = connection;
        this.pg = connection.unwrap(PGConnection.class);
        this.executor = executor;
        this.readMillis = readMillis;
        this.pollMillis = Math.min(200, readMillis - 1);
    }

    @FunctionalInterface
    interface Connector {
        Connection connect(String jdbcUrl, Properties properties) throws SQLException;
    }

    static CommandListener open(PgUrl url, PgBounds bounds) throws SQLException {
        return open(url, bounds, PgLogin::connectDedicated);
    }

    static CommandListener open(PgUrl url, PgBounds bounds, Connector connector) throws SQLException {
        int readMillis = Math.toIntExact(bounds.leaderRead().toMillis());
        if (readMillis < 2) {
            throw new SQLException("LISTEN needs a read bound greater than one millisecond");
        }
        ExecutorService executor = Executors.newThreadPerTaskExecutor(
                Thread.ofVirtual().name("dispatcher-listen-close", 0).factory());
        Connection connection = null;
        try {
            connection = connector.connect(url.jdbcUrl(), bounds.leaderProperties(url));
            connection.setNetworkTimeout(executor, readMillis);
            try (Statement st = connection.createStatement()) {
                st.execute("LISTEN " + PostgresStore.COMMAND_CREATED_CHANNEL);
            }
            return new PgCommandListener(connection, executor, readMillis);
        } catch (SQLException | RuntimeException | Error failure) {
            try {
                release(connection, executor);
            } catch (SQLException cleanup) {
                failure.addSuppressed(cleanup);
            }
            throw failure;
        }
    }

    @Override
    public boolean poll() throws SQLException {
        PGNotification[] events = pg.getNotifications(pollMillis);
        if (events != null) {
            for (PGNotification event : events) {
                if (PostgresStore.COMMAND_CREATED_CHANNEL.equals(event.getName())) {
                    return true;
                }
            }
        }
        return false;
    }

    @Override
    public void heartbeat() throws SQLException {
        connection.setNetworkTimeout(executor, readMillis);
        try (Statement st = connection.createStatement()) {
            st.execute("SELECT 1");
        }
    }

    @Override
    public void close() throws SQLException {
        release(connection, executor);
    }

    private static void release(Connection connection, ExecutorService executor) throws SQLException {
        try {
            if (connection != null) {
                connection.abort(executor);
            }
        } finally {
            executor.close();
        }
    }
}
