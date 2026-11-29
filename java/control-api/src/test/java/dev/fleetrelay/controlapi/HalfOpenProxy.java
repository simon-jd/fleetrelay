package dev.fleetrelay.controlapi;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.List;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CopyOnWriteArrayList;

/**
 * A TCP proxy that can make the path half-open (AM16): {@link #blackhole()} stops forwarding on every existing
 * connection (bytes are read and dropped, the sockets stay open, as when the peer acked and then vanished) and holds
 * new connections silent; {@link #heal()} forwards new connections again while the black-holed ones stay dead (no
 * RST, no keepalive).
 */
final class HalfOpenProxy implements AutoCloseable {

    private final ServerSocket server = new ServerSocket(0, 128, InetAddress.getLoopbackAddress());
    private final InetSocketAddress upstream;
    private final Set<Integer> dead = ConcurrentHashMap.newKeySet();
    private final List<Socket> sockets = new CopyOnWriteArrayList<>();
    private volatile int generation;
    private volatile boolean hole;

    HalfOpenProxy(InetSocketAddress upstream) throws IOException {
        this.upstream = upstream;
        Thread.ofVirtual().name("half-open-proxy").start(this::accept);
    }

    int port() {
        return server.getLocalPort();
    }

    private void accept() {
        while (!server.isClosed()) {
            try {
                Socket client = server.accept();
                sockets.add(client);
                if (hole) {
                    continue; // held silent: never forwarded
                }
                Socket up = new Socket(upstream.getAddress(), upstream.getPort());
                sockets.add(up);
                int g = generation;
                pump(client, up, g);
                pump(up, client, g);
            } catch (IOException e) {
                return;
            }
        }
    }

    private void pump(Socket from, Socket to, int g) {
        Thread.ofVirtual().start(() -> {
            byte[] buf = new byte[65536];
            try {
                InputStream in = from.getInputStream();
                OutputStream out = to.getOutputStream();
                for (int n; (n = in.read(buf)) >= 0; ) {
                    if (!dead.contains(g)) {
                        out.write(buf, 0, n);
                    }
                }
            } catch (IOException ignored) {
                // closed
            }
            if (!dead.contains(g)) {
                close(from);
                close(to);
            }
        });
    }

    void blackhole() {
        dead.add(generation);
        hole = true;
    }

    void heal() {
        generation++;
        hole = false;
    }

    private static void close(Socket s) {
        try {
            s.close();
        } catch (IOException ignored) {
            // closing
        }
    }

    @Override
    public void close() throws IOException {
        server.close();
        for (Socket s : sockets) {
            close(s);
        }
    }
}
