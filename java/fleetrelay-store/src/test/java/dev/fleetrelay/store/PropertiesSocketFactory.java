package dev.fleetrelay.store;

import java.io.IOException;
import java.net.InetAddress;
import java.net.Socket;
import java.util.Properties;
import java.util.concurrent.atomic.AtomicInteger;
import javax.net.SocketFactory;

/** A counting factory whose {@code (Properties)} constructor is the one pgjdbc prefers. */
public final class PropertiesSocketFactory extends SocketFactory {

    public static final AtomicInteger CONSTRUCTED = new AtomicInteger();
    public static volatile String lastArg;

    private final SocketFactory delegate = SocketFactory.getDefault();

    public PropertiesSocketFactory(Properties info) {
        CONSTRUCTED.incrementAndGet();
        lastArg = info == null ? null : info.getProperty("socketFactoryArg");
    }

    @Override
    public Socket createSocket() throws IOException {
        return delegate.createSocket();
    }

    @Override
    public Socket createSocket(String host, int port) throws IOException {
        return delegate.createSocket(host, port);
    }

    @Override
    public Socket createSocket(String host, int port, InetAddress local, int localPort) throws IOException {
        return delegate.createSocket(host, port, local, localPort);
    }

    @Override
    public Socket createSocket(InetAddress host, int port) throws IOException {
        return delegate.createSocket(host, port);
    }

    @Override
    public Socket createSocket(InetAddress host, int port, InetAddress local, int localPort) throws IOException {
        return delegate.createSocket(host, port, local, localPort);
    }
}
