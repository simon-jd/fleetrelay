package dev.fleetrelay.store;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.SQLException;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import javax.sql.DataSource;
import org.postgresql.PGConnection;
import org.springframework.jdbc.datasource.DelegatingDataSource;

/** Pauses the creator after its transaction callback and before the actual JDBC commit. */
public final class CreateCommitGate extends DelegatingDataSource {
    public enum Outcome { COMMIT, ROLLBACK, LOST_REPLY }

    private final CountDownLatch atCommit = new CountDownLatch(1);
    private final CountDownLatch release = new CountDownLatch(1);
    private final Outcome outcome;
    private volatile int creatorPid;
    private volatile int notifyPid;
    private volatile long commitEntry;
    private volatile long commitReturn;

    public CreateCommitGate(DataSource pool, Outcome outcome) {
        super(pool);
        this.outcome = outcome;
    }

    public PostgresStore openStore() {
        return new PostgresStore(this);
    }

    @Override
    public Connection getConnection() throws SQLException {
        Connection delegate = super.getConnection();
        return (Connection) Proxy.newProxyInstance(Connection.class.getClassLoader(), new Class<?>[] {Connection.class},
                (proxy, method, args) -> invoke(delegate, method, args));
    }

    private Object invoke(Connection delegate, Method method, Object[] args) throws Throwable {
        if (method.getName().equals("prepareStatement") && args[0] instanceof String sql
                && sql.contains("pg_notify(")) {
            notifyPid = delegate.unwrap(PGConnection.class).getBackendPID();
        }
        if (method.getName().equals("commit")) {
            creatorPid = delegate.unwrap(PGConnection.class).getBackendPID();
            atCommit.countDown();
            try {
                if (!release.await(15, TimeUnit.SECONDS)) {
                    throw new SQLException("test did not release create transaction");
                }
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
                throw new SQLException("interrupted before create commit", e);
            }
            if (outcome == Outcome.ROLLBACK) {
                delegate.rollback();
                throw new SQLException("injected rollback before commit");
            }
            commitEntry = System.nanoTime();
            delegate.commit();
            commitReturn = System.nanoTime();
            if (outcome == Outcome.LOST_REPLY) {
                throw new SQLException("injected loss of commit reply");
            }
            return null;
        }
        try {
            return method.invoke(delegate, args);
        } catch (InvocationTargetException failure) {
            throw failure.getCause();
        }
    }

    public void awaitCommit() throws InterruptedException {
        if (!atCommit.await(10, TimeUnit.SECONDS)) {
            throw new AssertionError("creator did not enter commit");
        }
    }

    public void release() {
        release.countDown();
    }

    public int creatorPid() {
        return creatorPid;
    }

    public int notifyPid() {
        return notifyPid;
    }

    public long commitEntry() {
        return commitEntry;
    }

    public long commitReturn() {
        return commitReturn;
    }
}
