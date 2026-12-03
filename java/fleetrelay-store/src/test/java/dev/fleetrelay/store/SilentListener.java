package dev.fleetrelay.store;

import java.io.IOException;
import java.io.InputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * A held-silent PostgreSQL: accepts connections, reads the startup message and never answers. Records, per accepted
 * socket, whether the client closed it. {@link #close()} closes the listener and every accepted socket, which ends
 * a client still blocked in its read.
 */
final class SilentListener implements AutoCloseable {

    private final ServerSocket server;
    private final List<Socket> accepted = new CopyOnWriteArrayList<>();
    private final List<AtomicBoolean> clientClosed = new CopyOnWriteArrayList<>();

    SilentListener() throws IOException {
        server = new ServerSocket(0, 64, InetAddress.getLoopbackAddress());
        Thread.ofVirtual().name("silent-listener").start(this::acceptLoop);
    }

    int port() {
        return server.getLocalPort();
    }

    /** {@code jdbc:} URL of the listener. */
    String jdbcUrl() {
        return "jdbc:postgresql://127.0.0.1:" + port() + "/fleetrelay";
    }

    /** {@code postgres://} URL of the listener, TLS off. */
    String url() {
        return "postgres://fleetrelay:x@127.0.0.1:" + port() + "/fleetrelay?sslmode=disable";
    }

    int acceptedCount() {
        return clientClosed.size();
    }

    boolean allClientsClosed() {
        return clientClosed.stream().allMatch(AtomicBoolean::get);
    }

    private void acceptLoop() {
        while (!server.isClosed()) {
            Socket s;
            try {
                s = server.accept();
            } catch (IOException e) {
                return;
            }
            AtomicBoolean closed = new AtomicBoolean();
            accepted.add(s);
            clientClosed.add(closed);
            Thread.ofVirtual().name("silent-peer").start(() -> {
                try (s; InputStream in = s.getInputStream()) {
                    byte[] buf = new byte[1024];
                    while (in.read(buf) >= 0) {
                        // the startup message arrives and is never answered
                    }
                } catch (IOException e) {
                    // reset counts as the client going away
                }
                closed.set(true);
            });
        }
    }

    @Override
    public void close() throws IOException {
        server.close();
        for (Socket s : accepted) {
            try {
                s.close();
            } catch (IOException ignored) {
                // already closed
            }
        }
    }
}
