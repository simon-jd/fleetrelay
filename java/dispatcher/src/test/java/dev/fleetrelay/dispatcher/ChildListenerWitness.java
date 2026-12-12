package dev.fleetrelay.dispatcher;

import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.SQLException;
import java.util.Properties;
import org.postgresql.Driver;
import org.postgresql.PGConnection;
import org.postgresql.PGNotification;

/** Tags only the dump child's listening backend and records who sent the empty notification it received. */
final class ChildListenerWitness extends Driver {

    static final String APPLICATION = "dispatcher-listen-test";
    static final String CHANNEL = "fleetrelay_command_created";

    static String receipt(int senderPid) {
        return APPLICATION + "-from-" + senderPid;
    }

    static void install() throws SQLException {
        Driver.deregister();
        DriverManager.registerDriver(new ChildListenerWitness());
    }

    @Override
    public Connection connect(String url, Properties properties) throws SQLException {
        Connection connection = super.connect(url, properties);
        Thread worker = Thread.currentThread();
        if (connection == null || !worker.getName().equals("dispatcher-listen")) {
            return connection;
        }
        try {
            connection.setClientInfo("ApplicationName", APPLICATION);
            PGConnection pg = connection.unwrap(PGConnection.class);
            return (Connection) Proxy.newProxyInstance(getClass().getClassLoader(),
                    new Class<?>[]{Connection.class, PGConnection.class}, (proxy, method, args) -> {
                        if (method.getName().equals("unwrap") && args[0] == PGConnection.class) {
                            return proxy;
                        }
                        try {
                            Object result = method.invoke(method.getDeclaringClass() == PGConnection.class
                                    ? pg : connection, args);
                            if (result instanceof PGNotification[] events && Thread.currentThread() == worker) {
                                for (PGNotification event : events) {
                                    if (CHANNEL.equals(event.getName()) && "".equals(event.getParameter())) {
                                        connection.setClientInfo("ApplicationName", receipt(event.getPID()));
                                    }
                                }
                            }
                            return result;
                        } catch (InvocationTargetException e) {
                            throw e.getCause();
                        }
                    });
        } catch (SQLException | RuntimeException | Error failure) {
            connection.close();
            throw failure;
        }
    }
}
