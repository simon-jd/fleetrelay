package dev.fleetrelay.store;

import com.zaxxer.hikari.HikariDataSource;
import com.zaxxer.hikari.pool.ProxyConnection;
import java.sql.Connection;
import java.sql.SQLException;
import javax.sql.DataSource;
import org.postgresql.jdbc.PgConnection;
import org.springframework.jdbc.datasource.JdbcTransactionObjectSupport;
import org.springframework.jdbc.support.JdbcTransactionManager;
import org.springframework.transaction.support.DefaultTransactionStatus;

/**
 * {@link JdbcTransactionManager} that, when rollback itself fails, closes the physical PostgreSQL connection on the
 * caller thread. Hikari's {@code evictConnection} only marks the pool entry and closes asynchronously, and
 * {@code setAutoCommit(true)} on a connection whose transaction is still open sends {@code COMMIT}.
 * {@link PgConnection#close()} sends {@code Terminate} ({@code 'X'}), not {@code COMMIT} or {@code ROLLBACK}.
 * The pool entry is evicted only when the held connection is itself a {@link ProxyConnection}. Hikari's
 * {@code unwrap} tests the delegate and never returns the proxy, so {@code unwrap(ProxyConnection.class)} throws.
 */
final class StoreTransactionManager extends JdbcTransactionManager {

    private final HikariDataSource hikari;

    StoreTransactionManager(DataSource dataSource, HikariDataSource hikari) {
        super(dataSource);
        this.hikari = hikari;
        setRollbackOnCommitFailure(true);
    }

    @Override
    protected void doRollback(DefaultTransactionStatus status) {
        try {
            super.doRollback(status);
        } catch (RuntimeException rollbackFailed) {
            try {
                Connection held = ((JdbcTransactionObjectSupport) status.getTransaction())
                        .getConnectionHolder()
                        .getConnection();
                held.unwrap(PgConnection.class).close();
                if (hikari != null && held instanceof ProxyConnection proxy) {
                    hikari.evictConnection(proxy);
                }
            } catch (SQLException | RuntimeException closeFailed) {
                rollbackFailed.addSuppressed(closeFailed);
            }
            throw rollbackFailed;
        }
    }
}
