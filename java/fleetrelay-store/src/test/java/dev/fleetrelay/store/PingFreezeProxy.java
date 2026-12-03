package dev.fleetrelay.store;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Accepts PostgreSQL clients. The first is forwarded until a {@code SELECT 1} chunk, which is dropped. Later clients
 * are read through their startup packet and then held until they close. {@code holdExtra} never records EOF for
 * those later clients, so a parent waiting for every accepted frontend to close times out.
 */
final class PingFreezeProxy implements AutoCloseable {

    final List<Row> rows = new CopyOnWriteArrayList<>();
    private final ServerSocket listen;
    private final String upstreamHost;
    private final int upstreamPort;
    private final boolean holdExtra;
    private final AtomicBoolean ping = new AtomicBoolean();
    private final AtomicBoolean fill = new AtomicBoolean();
    private final List<Socket> sockets = new CopyOnWriteArrayList<>();

    static final class Row {
        volatile boolean startup;
        volatile boolean eof;
    }

    private PingFreezeProxy(String host, int port, boolean holdExtra) throws IOException {
        this.upstreamHost = host;
        this.upstreamPort = port;
        this.holdExtra = holdExtra;
        this.listen = new ServerSocket();
        listen.bind(new InetSocketAddress("127.0.0.1", 0));
        Thread.ofVirtual().name("ping-freeze").start(this::acceptLoop);
    }

    static PingFreezeProxy open(String dsn, boolean holdExtra) throws IOException {
        java.net.URI uri = java.net.URI.create(dsn);
        return new PingFreezeProxy(uri.getHost(), uri.getPort(), holdExtra);
    }

    int port() {
        return listen.getLocalPort();
    }

    boolean pingAndFill() {
        return ping.get() && fill.get();
    }

    boolean allEof() {
        return !rows.isEmpty() && rows.stream().allMatch(row -> row.startup && row.eof);
    }

    private void acceptLoop() {
        while (!listen.isClosed()) {
            Socket client;
            try {
                client = listen.accept();
            } catch (IOException e) {
                return;
            }
            sockets.add(client);
            int index = rows.size();
            Row row = new Row();
            rows.add(row);
            Thread.ofVirtual().start(() -> handle(client, row, index));
        }
    }

    private void handle(Socket client, Row row, int index) {
        try (client) {
            InputStream in = client.getInputStream();
            byte[] header = readExactly(in, 8);
            int length = ((header[0] & 0xff) << 24) | ((header[1] & 0xff) << 16) | ((header[2] & 0xff) << 8)
                    | (header[3] & 0xff);
            if (length == 16 && header[4] == 0x04 && header[5] == (byte) 0xd2 && header[6] == 0x16
                    && header[7] == 0x2e) {
                readExactly(in, 8);
                drain(in);
                row.startup = true;
                row.eof = true;
                return;
            }
            byte[] rest = readExactly(in, length - 8);
            row.startup = true;
            byte[] startup = Arrays.copyOf(header, header.length + rest.length);
            System.arraycopy(rest, 0, startup, header.length, rest.length);
            if (index > 0) {
                fill.set(true);
                if (holdExtra) {
                    try {
                        drain(in);
                    } catch (IOException ignored) {
                        // closed by the proxy or the client; leave eof unset so the parent times out
                    }
                    return;
                }
                drain(in);
                row.eof = true;
                return;
            }
            try (Socket upstream = new Socket()) {
                upstream.connect(new InetSocketAddress(upstreamHost, upstreamPort), 5000);
                sockets.add(upstream);
                OutputStream toServer = upstream.getOutputStream();
                toServer.write(startup);
                toServer.flush();
                Thread.ofVirtual().start(() -> copy(upstream, client));
                String pending = "";
                byte[] buf = new byte[8192];
                int n;
                while ((n = in.read(buf)) >= 0) {
                    if (n == 0) {
                        continue;
                    }
                    String window = pending + new String(buf, 0, n, StandardCharsets.ISO_8859_1);
                    if (window.contains("SELECT 1")) {
                        ping.set(true);
                        pending = "";
                        continue;
                    }
                    pending = window.substring(Math.max(0, window.length() - 16));
                    toServer.write(buf, 0, n);
                    toServer.flush();
                }
            }
            row.eof = true;
        } catch (IOException e) {
            if (!holdExtra || index == 0) {
                row.eof = true;
            }
        }
    }

    private static void copy(Socket from, Socket to) {
        byte[] buf = new byte[8192];
        try (InputStream in = from.getInputStream(); OutputStream out = to.getOutputStream()) {
            int n;
            while ((n = in.read(buf)) >= 0) {
                if (n > 0) {
                    out.write(buf, 0, n);
                    out.flush();
                }
            }
        } catch (IOException ignored) {
            // the other side closes this
        }
    }

    private static void drain(InputStream in) throws IOException {
        byte[] buf = new byte[1024];
        while (in.read(buf) >= 0) {
            // until the client closes
        }
    }

    private static byte[] readExactly(InputStream in, int n) throws IOException {
        byte[] buf = new byte[n];
        int off = 0;
        while (off < n) {
            int r = in.read(buf, off, n - off);
            if (r < 0) {
                throw new IOException("eof");
            }
            off += r;
        }
        return buf;
    }

    @Override
    public void close() throws IOException {
        listen.close();
        for (Socket socket : sockets) {
            try {
                socket.close();
            } catch (IOException ignored) {
                // already closed
            }
        }
    }
}
