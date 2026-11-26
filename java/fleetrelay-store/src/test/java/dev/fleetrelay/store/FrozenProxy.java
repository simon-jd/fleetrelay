package dev.fleetrelay.store;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * In-process TCP proxy on {@code 127.0.0.1:0}. The first accepted socket is the primary and is not counted. After
 * {@link #freeze()} further accepts are counted and not forwarded, and the listener stays open. A frozen pump stops
 * copying, so the client waits on its own socket timeout instead of receiving a reset.
 */
final class FrozenProxy implements AutoCloseable {

    private final String upstreamHost;
    private final int upstreamPort;
    private final ServerSocket listen;
    private final AtomicBoolean frozen = new AtomicBoolean();
    private final AtomicBoolean open = new AtomicBoolean(true);
    private final AtomicInteger extraAccepts = new AtomicInteger();
    private final List<Socket> sockets = new ArrayList<>();
    private final Thread acceptor;

    FrozenProxy(String upstreamHost, int upstreamPort) throws IOException {
        this.upstreamHost = upstreamHost;
        this.upstreamPort = upstreamPort;
        this.listen = new ServerSocket();
        listen.bind(new InetSocketAddress("127.0.0.1", 0));
        this.acceptor = new Thread(this::acceptLoop, "frj-wp4-frozen-proxy");
        this.acceptor.setDaemon(true);
        this.acceptor.start();
    }

    static FrozenProxy inFrontOf(String dsn) throws IOException {
        HostPort upstream = authority(dsn);
        return new FrozenProxy(upstream.host(), upstream.port());
    }

    int extraAccepts() {
        return extraAccepts.get();
    }

    void freeze() {
        frozen.set(true);
    }

    /** Rewrites the authority host:port and keeps userinfo, path and query. */
    String retarget(String dsn) {
        int query = dsn.indexOf('?');
        String before = query < 0 ? dsn : dsn.substring(0, query);
        String suffix = query < 0 ? "" : dsn.substring(query);
        int scheme = before.indexOf("://");
        int at = before.lastIndexOf('@');
        String prefix = at < 0 ? before.substring(0, scheme + 3) : before.substring(0, at + 1);
        String rest = at < 0 ? before.substring(scheme + 3) : before.substring(at + 1);
        int slash = rest.indexOf('/');
        String path = slash < 0 ? "" : rest.substring(slash);
        return prefix + "127.0.0.1:" + listen.getLocalPort() + path + suffix;
    }

    @Override
    public void close() {
        open.set(false);
        try {
            listen.close();
        } catch (IOException ignored) {
            // the acceptor exits on a closed listener
        }
        List<Socket> copy;
        synchronized (sockets) {
            copy = List.copyOf(sockets);
        }
        for (Socket socket : copy) {
            try {
                socket.close();
            } catch (IOException ignored) {
                // already closed
            }
        }
    }

    private void acceptLoop() {
        boolean primary = true;
        while (open.get()) {
            Socket client;
            try {
                client = listen.accept();
            } catch (IOException e) {
                return;
            }
            synchronized (sockets) {
                sockets.add(client);
            }
            if (primary) {
                primary = false;
                if (!frozen.get()) {
                    pump(client);
                }
                continue;
            }
            if (frozen.get()) {
                extraAccepts.incrementAndGet();
                continue;
            }
            pump(client);
        }
    }

    private void pump(Socket client) {
        Thread worker = new Thread(() -> {
            try {
                Socket upstream = new Socket();
                upstream.connect(new InetSocketAddress(upstreamHost, upstreamPort), 2000);
                synchronized (sockets) {
                    sockets.add(upstream);
                }
                Thread a = new Thread(() -> copyUntilFrozen(client, upstream), "frj-wp4-c2u");
                Thread b = new Thread(() -> copyUntilFrozen(upstream, client), "frj-wp4-u2c");
                a.setDaemon(true);
                b.setDaemon(true);
                a.start();
                b.start();
            } catch (IOException ignored) {
                // the client times out on its own
            }
        }, "frj-wp4-pump");
        worker.setDaemon(true);
        worker.start();
    }

    private void copyUntilFrozen(Socket in, Socket out) {
        byte[] buf = new byte[8192];
        try {
            in.setSoTimeout(200);
            InputStream input = in.getInputStream();
            OutputStream output = out.getOutputStream();
            while (!frozen.get() && open.get()) {
                int n;
                try {
                    n = input.read(buf);
                } catch (SocketTimeoutException e) {
                    continue;
                }
                if (n < 0 || frozen.get()) {
                    return;
                }
                output.write(buf, 0, n);
                output.flush();
            }
        } catch (IOException ignored) {
            // peer closed or the proxy was torn down
        }
    }

    private static HostPort authority(String dsn) {
        int query = dsn.indexOf('?');
        String before = query < 0 ? dsn : dsn.substring(0, query);
        int scheme = before.indexOf("://");
        String rest = before.substring(scheme + 3);
        int at = rest.lastIndexOf('@');
        String hostPort = at < 0 ? rest : rest.substring(at + 1);
        int slash = hostPort.indexOf('/');
        if (slash >= 0) {
            hostPort = hostPort.substring(0, slash);
        }
        int colon = hostPort.lastIndexOf(':');
        if (colon < 0) {
            return new HostPort(hostPort, 5432);
        }
        return new HostPort(hostPort.substring(0, colon), Integer.parseInt(hostPort.substring(colon + 1)));
    }

    private record HostPort(String host, int port) {}
}
