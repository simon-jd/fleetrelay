package dev.fleetrelay.gateway.support;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.ArrayList;
import java.util.List;

/** Forwards TCP to an upstream address. {@link #close} stops the listener and every forwarded socket. */
public final class TcpProxy implements AutoCloseable {

    private final String upstreamHost;
    private final int upstreamPort;
    private final List<Socket> sockets = new ArrayList<>();
    private ServerSocket listen;
    private volatile boolean closed;

    public TcpProxy(String upstreamHost, int upstreamPort) {
        this.upstreamHost = upstreamHost;
        this.upstreamPort = upstreamPort;
    }

    public int port() {
        return listen.getLocalPort();
    }

    public void start() throws IOException {
        listen = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));
        Thread.ofVirtual().name("tcp-proxy").start(this::loop);
    }

    private void loop() {
        while (!closed) {
            Socket client;
            try {
                client = listen.accept();
            } catch (IOException end) {
                return;
            }
            Thread.ofVirtual().start(() -> bridge(client));
        }
    }

    private void bridge(Socket client) {
        track(client);
        try (client) {
            Socket upstream = new Socket();
            track(upstream);
            upstream.connect(new InetSocketAddress(upstreamHost, upstreamPort), 2000);
            Thread.ofVirtual().start(() -> copy(client, upstream));
            copy(upstream, client);
        } catch (IOException ignored) {
            // Close unblocks both directions.
        }
    }

    private void track(Socket socket) {
        synchronized (sockets) {
            sockets.add(socket);
        }
    }

    private static void copy(Socket from, Socket to) {
        try {
            InputStream in = from.getInputStream();
            OutputStream out = to.getOutputStream();
            in.transferTo(out);
            to.shutdownOutput();
        } catch (IOException ignored) {
            try {
                to.close();
            } catch (IOException closed) {
                // The other side is already gone.
            }
        }
    }

    @Override
    public void close() {
        closed = true;
        if (listen != null) {
            try {
                listen.close();
            } catch (IOException ignored) {
                // Already closed.
            }
        }
        synchronized (sockets) {
            for (Socket socket : sockets) {
                try {
                    socket.close();
                } catch (IOException ignored) {
                    // Already closed.
                }
            }
        }
    }
}
