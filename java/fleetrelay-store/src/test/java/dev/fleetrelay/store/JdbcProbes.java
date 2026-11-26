package dev.fleetrelay.store;

import java.lang.reflect.InvocationHandler;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.PreparedStatement;
import java.sql.SQLException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicInteger;
import javax.sql.DataSource;

/** Records JDBC transaction boundaries or fails commit/rollback. {@code unwrap} reaches the real driver connection. */
final class JdbcProbes {

    enum Fail {
        NONE, COMMIT_NULL_STATE, COMMIT_40001, COMMIT_AND_ROLLBACK
    }

    static final class Log {
        final List<Event> events = Collections.synchronizedList(new ArrayList<>());

        void clear() {
            events.clear();
        }
    }

    sealed interface Event permits Begin, Isolation, Sql, Commit, Rollback {
        int connection();
    }

    record Begin(int connection) implements Event {}

    record Isolation(int connection, int level) implements Event {}

    record Sql(int connection, String sql, List<Object> params) implements Event {}

    record Commit(int connection) implements Event {}

    record Rollback(int connection) implements Event {}

    private JdbcProbes() {}

    static DataSource tracing(DataSource delegate, Log log) {
        return wrap(delegate, log, Fail.NONE);
    }

    static DataSource failing(DataSource delegate, Fail fail) {
        return wrap(delegate, null, fail);
    }

    private static DataSource wrap(DataSource delegate, Log log, Fail fail) {
        AtomicInteger nextConnection = new AtomicInteger();
        InvocationHandler handler = (proxy, method, args) -> {
            if ("getConnection".equals(method.getName())) {
                Connection conn = (Connection) call(delegate, method, args);
                return wrapConnection(conn, log, fail, nextConnection.incrementAndGet());
            }
            if ("unwrap".equals(method.getName())) {
                return unwrap(proxy, delegate, args);
            }
            if ("isWrapperFor".equals(method.getName())) {
                return isWrapper(proxy, delegate, args);
            }
            return call(delegate, method, args);
        };
        return (DataSource) Proxy.newProxyInstance(JdbcProbes.class.getClassLoader(),
                new Class<?>[] {DataSource.class}, handler);
    }

    private static Connection wrapConnection(Connection delegate, Log log, Fail fail, int connection) {
        Connection[] proxy = new Connection[1];
        InvocationHandler handler = (p, method, args) -> {
            String name = method.getName();
            if ("setAutoCommit".equals(name) && args != null && Boolean.FALSE.equals(args[0]) && log != null) {
                log.events.add(new Begin(connection));
            }
            if ("setTransactionIsolation".equals(name) && log != null && args != null) {
                log.events.add(new Isolation(connection, (Integer) args[0]));
            }
            if ("commit".equals(name)) {
                if (log != null) {
                    log.events.add(new Commit(connection));
                }
                switch (fail) {
                    case COMMIT_NULL_STATE, COMMIT_AND_ROLLBACK -> throw new SQLException("commit failed");
                    case COMMIT_40001 -> throw new SQLException("commit failed", "40001");
                    default -> {
                    }
                }
            }
            if ("rollback".equals(name)) {
                if (log != null) {
                    log.events.add(new Rollback(connection));
                }
                if (fail == Fail.COMMIT_AND_ROLLBACK) {
                    throw new SQLException("rollback failed");
                }
            }
            if ("prepareStatement".equals(name) && args != null && args.length > 0 && args[0] instanceof String sql) {
                PreparedStatement ps = (PreparedStatement) call(delegate, method, args);
                return wrapStatement(ps, sql, log, connection);
            }
            if ("unwrap".equals(name)) {
                return unwrap(proxy[0], delegate, args);
            }
            if ("isWrapperFor".equals(name)) {
                return isWrapper(proxy[0], delegate, args);
            }
            return call(delegate, method, args);
        };
        proxy[0] = (Connection) Proxy.newProxyInstance(JdbcProbes.class.getClassLoader(),
                new Class<?>[] {Connection.class}, handler);
        return proxy[0];
    }

    private static PreparedStatement wrapStatement(PreparedStatement delegate, String sql, Log log, int connection) {
        List<Object> params = new ArrayList<>();
        PreparedStatement[] proxy = new PreparedStatement[1];
        InvocationHandler handler = (p, method, args) -> {
            String name = method.getName();
            if (name.startsWith("set") && args != null && args.length >= 2 && args[0] instanceof Integer index) {
                while (params.size() < index) {
                    params.add(null);
                }
                params.set(index - 1, args[1]);
            }
            if ("clearParameters".equals(name)) {
                params.clear();
            }
            if (log != null && (name.equals("execute") || name.equals("executeQuery") || name.equals("executeUpdate")
                    || name.equals("executeLargeUpdate"))) {
                log.events.add(new Sql(connection, sql, List.copyOf(params)));
            }
            if ("unwrap".equals(name)) {
                return unwrap(proxy[0], delegate, args);
            }
            if ("isWrapperFor".equals(name)) {
                return isWrapper(proxy[0], delegate, args);
            }
            return call(delegate, method, args);
        };
        proxy[0] = (PreparedStatement) Proxy.newProxyInstance(JdbcProbes.class.getClassLoader(),
                new Class<?>[] {PreparedStatement.class}, handler);
        return proxy[0];
    }

    private static Object unwrap(Object proxy, Object delegate, Object[] args) throws Throwable {
        Class<?> type = (Class<?>) args[0];
        if (type.isInstance(proxy)) {
            return type.cast(proxy);
        }
        Method unwrap = delegate.getClass().getMethod("unwrap", Class.class);
        return call(delegate, unwrap, args);
    }

    private static boolean isWrapper(Object proxy, Object delegate, Object[] args) throws Throwable {
        Class<?> type = (Class<?>) args[0];
        if (type.isInstance(proxy)) {
            return true;
        }
        Method isWrapperFor = delegate.getClass().getMethod("isWrapperFor", Class.class);
        return (Boolean) call(delegate, isWrapperFor, args);
    }

    private static Object call(Object target, Method method, Object[] args) throws Throwable {
        try {
            return method.invoke(target, args);
        } catch (InvocationTargetException e) {
            Throwable cause = e.getCause();
            if (cause instanceof RuntimeException runtime) {
                throw runtime;
            }
            if (cause instanceof Error error) {
                throw error;
            }
            if (cause instanceof SQLException sql) {
                throw sql;
            }
            throw cause == null ? e : cause;
        }
    }
}
