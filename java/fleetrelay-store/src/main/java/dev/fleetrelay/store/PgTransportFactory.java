package dev.fleetrelay.store;

import java.io.IOException;
import java.net.InetAddress;
import java.net.Socket;
import java.sql.SQLException;
import java.util.Properties;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;
import javax.net.SocketFactory;
import org.postgresql.core.SocketFactoryFactory;
import org.postgresql.jdbc.SslMode;

/**
 * Internal to the store; public only because pgjdbc instantiates it by name. The {@code socketFactory} of every
 * pooled connection ({@link PgPhysicalDataSource}): it records the plain TCP socket the delegate factory returns,
 * which stays under the TLS layer on an encrypted connection ({@code MakeSSL} layers the {@code SSLSocket} over it).
 * The store's watchdog closes that socket to end a blocked read or write: pgjdbc's {@code abort} alone closes the
 * {@code SSLSocket}, whose close waits for the TLS output lock a blocked writer holds.
 *
 * <p>pgjdbc creates one instance per connect through the {@code (Properties)} constructor
 * ({@code SocketFactoryFactory.getSocketFactory}). The holder token rides on {@link #TOKEN_PROPERTY}, a private name
 * with a literal {@code '='} so it cannot collide with {@code socketFactoryArg}. {@link #ORIGINAL} carries the
 * factory the user actually selected. Pool delegates receive a copy and dedicated delegates the live properties.
 * The constructor applies verify-full policy to the live driver properties, removes transport keys from the delegate and restores
 * that factory (or removes {@code socketFactory} for the driver default, including when the name is this class), and
 * delegates. Each {@code createSocket} offers the returned socket to the holder: until the connect ends the holder
 * keeps the latest one, and once sealed it ignores later sockets (cancel requests). An unknown token tracks nothing.
 */
public final class PgTransportFactory extends SocketFactory {

    /** Private holder key. The {@code '='} keeps it out of any public JDBC option. */
    static final String TOKEN_PROPERTY = "dev.fleetrelay.store=transport";

    static final String DEDICATED = "dev.fleetrelay.store=dedicated";

    /** Private key for the user's factory class, or absent when the driver default applies. */
    static final String ORIGINAL = "dev.fleetrelay.store=originalFactory";

    /**
     * Which property carries the holder token. Production uses {@link #TOKEN_PROPERTY}. A test may point this at
     * {@code socketFactoryArg} for the collision control, and must restore it.
     */
    static volatile String tokenKey = TOKEN_PROPERTY;

    private static final ConcurrentHashMap<String, Holder> HOLDERS = new ConcurrentHashMap<>();
    /** One counter for the whole JVM, so two stores connecting at once never share a token. */
    private static final AtomicLong TOKENS = new AtomicLong();

    private final Holder holder;
    private final SocketFactory delegate;

    /** pgjdbc's preferred constructor: called once per connect with that connect's properties. */
    public PgTransportFactory(Properties info) throws SQLException {
        String key = tokenKey;
        String token = info == null ? null : info.getProperty(key);
        boolean dedicated = info != null && info.remove(DEDICATED) != null;
        this.holder = dedicated || token == null ? null : HOLDERS.get(token);
        Properties configuration = new Properties();
        if (info != null) {
            selectVerifier(info);
            if (dedicated) {
                // The native dedicated factory receives the same object pgJDBC uses after construction.
                configuration = info;
            } else {
                // The pool has always isolated its delegate from later driver operations.
                configuration.putAll(info);
            }
        }
        String original = configuration.getProperty(ORIGINAL);
        configuration.remove(ORIGINAL);
        configuration.remove(TOKEN_PROPERTY);
        if (original == null || PgTransportFactory.class.getName().equals(original)) {
            configuration.remove("socketFactory");
        } else {
            configuration.setProperty("socketFactory", original);
        }
        delegate = SocketFactoryFactory.getSocketFactory(configuration);
        if (dedicated) {
            // A Properties constructor can adjust the live configuration. Apply the policy MakeSSL will use.
            selectVerifier(info);
        }
    }

    /** Change the properties MakeSSL will read after it establishes the TLS session. */
    private static void selectVerifier(Properties info) throws SQLException {
        if (SslMode.of(info) == SslMode.VERIFY_FULL) {
            info.setProperty("sslhostnameverifier", GoHostnameVerifier.class.getName());
        } else {
            info.remove(PgLogin.PGX_HOST);
        }
    }

    /** Registers {@code holder} under a new token, unique in the JVM. */
    static String register(Holder holder) {
        String token = "fleetrelay-pg-" + TOKENS.incrementAndGet();
        if (HOLDERS.putIfAbsent(token, holder) != null) {
            throw new IllegalStateException("transport token already registered: " + token);
        }
        return token;
    }

    static void unregister(String token) {
        HOLDERS.remove(token);
    }

    /** Registered tokens (test visibility). */
    static int registered() {
        return HOLDERS.size();
    }

    private Socket offer(Socket socket) {
        if (holder != null) {
            holder.offer(socket);
        }
        return socket;
    }

    @Override
    public Socket createSocket() throws IOException {
        return offer(delegate.createSocket());
    }

    @Override
    public Socket createSocket(String host, int port) throws IOException {
        return offer(delegate.createSocket(host, port));
    }

    @Override
    public Socket createSocket(String host, int port, InetAddress localHost, int localPort) throws IOException {
        return offer(delegate.createSocket(host, port, localHost, localPort));
    }

    @Override
    public Socket createSocket(InetAddress host, int port) throws IOException {
        return offer(delegate.createSocket(host, port));
    }

    @Override
    public Socket createSocket(InetAddress address, int port, InetAddress localAddress, int localPort)
            throws IOException {
        return offer(delegate.createSocket(address, port, localAddress, localPort));
    }

    /** The sockets one connect opened: the latest until sealed. */
    static final class Holder {
        private Socket latest;
        private boolean sealed;
        private int offered;

        synchronized void offer(Socket socket) {
            offered++;
            if (!sealed) {
                latest = socket;
            }
        }

        /** Stops tracking and returns the connection's socket (null if none was made). */
        synchronized Socket seal() {
            sealed = true;
            return latest;
        }

        synchronized int offered() {
            return offered;
        }
    }
}
