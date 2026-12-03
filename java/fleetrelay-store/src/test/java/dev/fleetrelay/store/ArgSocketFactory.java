package dev.fleetrelay.store;

import java.io.IOException;
import java.net.InetAddress;
import java.net.Socket;
import java.util.concurrent.atomic.AtomicInteger;
import javax.net.SocketFactory;

/** A counting factory with only a {@code (String)} constructor, so {@code socketFactoryArg} selects it. */
public final class ArgSocketFactory extends SocketFactory {

    public static final AtomicInteger CONSTRUCTED = new AtomicInteger();
    public static volatile String lastArg;

    private final SocketFactory delegate = SocketFactory.getDefault();

    public ArgSocketFactory(String arg) {
        CONSTRUCTED.incrementAndGet();
        lastArg = arg;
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
