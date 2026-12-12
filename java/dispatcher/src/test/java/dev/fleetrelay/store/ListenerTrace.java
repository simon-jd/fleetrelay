package dev.fleetrelay.store;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.SQLException;
import java.sql.Statement;
import java.util.concurrent.ExecutorService;
import org.postgresql.PGConnection;

/** Observes the real driver's timeout at heartbeat execution and the completion of local cleanup. */
public final class ListenerTrace {
    private volatile Connection jdbc;
    private volatile ExecutorService timeoutExecutor;
    private volatile int queryTimeoutMillis = -1;
    private volatile int heartbeats;

    public int pid() throws SQLException {
        return jdbc.unwrap(PGConnection.class).getBackendPID();
    }

    public int queryTimeoutMillis() {
        return queryTimeoutMillis;
    }

    public int heartbeats() {
        return heartbeats;
    }

    public boolean released() throws SQLException {
        return jdbc.isClosed() && timeoutExecutor != null && timeoutExecutor.isTerminated();
    }

    public CommandListener open(String dsn) throws SQLException {
        return PgCommandListener.open(PgUrl.parse(dsn), PgBounds.fromSystemProperties(), (url, properties) -> {
            jdbc = PgLogin.connectDedicated(url, properties);
            try {
                return observedConnection();
            } catch (RuntimeException | Error failure) {
                jdbc.close();
                throw failure;
            }
        });
    }

    private Connection observedConnection() {
        return (Connection) Proxy.newProxyInstance(Connection.class.getClassLoader(),
                new Class<?>[]{Connection.class}, (proxy, method, args) -> {
                    if (method.getName().equals("setNetworkTimeout")) {
                        timeoutExecutor = (ExecutorService) args[0];
                    }
                    Object result = invoke(jdbc, method, args);
                    if (!(result instanceof Statement stmt) || !method.getName().equals("createStatement")) {
                        return result;
                    }
                    return Proxy.newProxyInstance(Statement.class.getClassLoader(), new Class<?>[]{Statement.class},
                            (p, m, a) -> {
                                if (m.getName().equals("execute") && a != null && "SELECT 1".equals(a[0])) {
                                    queryTimeoutMillis = jdbc.getNetworkTimeout();
                                    heartbeats++;
                                }
                                return invoke(stmt, m, a);
                            });
                });
    }

    private static Object invoke(Object target, Method method, Object[] args) throws Throwable {
        try {
            return method.invoke(target, args);
        } catch (InvocationTargetException failure) {
            throw failure.getCause();
        }
    }
}
