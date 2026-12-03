package dev.fleetrelay.store;

import java.sql.Connection;
import java.sql.SQLException;
import javax.sql.DataSource;
import org.springframework.jdbc.datasource.DelegatingDataSource;
import org.springframework.jdbc.datasource.SmartDataSource;

/**
 * The pool as the store's {@code JdbcClient} and transaction manager see it: every connection handed out on a guarded
 * thread is attached to the call's {@link StoreDeadline}, and detached in {@link #shouldClose}, which Spring's
 * {@code DataSourceUtils.doCloseConnection} calls right before {@code close()} both when a non-transactional
 * statement releases its connection and in the transaction manager's cleanup. One instance per store, so Spring's
 * transaction binding still keys on one data source.
 */
final class BoundedDataSource extends DelegatingDataSource implements SmartDataSource {

    private final StoreDeadline deadline;

    BoundedDataSource(DataSource pool, StoreDeadline deadline) {
        super(pool);
        this.deadline = deadline;
    }

    @Override
    public Connection getConnection() throws SQLException {
        Connection c = obtainTargetDataSource().getConnection();
        deadline.attach(c);
        return c;
    }

    @Override
    public Connection getConnection(String username, String password) throws SQLException {
        Connection c = obtainTargetDataSource().getConnection(username, password);
        deadline.attach(c);
        return c;
    }

    @Override
    public boolean shouldClose(Connection con) {
        deadline.detach(con);
        return true;
    }
}
