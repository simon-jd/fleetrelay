package dev.fleetrelay.dispatcher;

import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Startup proxy for {@link DispatcherStartupSignalIT}. Forwarded sockets stay open until the client closes or this
 * proxy closes. {@link Mode#FROZEN_LOCK} stops writing a client once it has sent {@code pg_try_advisory_lock}.
 * {@link Mode#HELD_REPLY} forwards that query and then withholds the server's DataRow, leaving the session up.
 * Those two modes keep forwarding until the lock query has been seen, so a pool filler that connects before the
 * dedicated leadership attempt does not hide that attempt. Later startups stay silent.
 */
final class StartupSignalProxy implements AutoCloseable {

    enum Mode {
        SILENT, LOGIN_FILL, FROZEN_LOCK, HELD_REPLY
    }

    static final class Row {
        volatile boolean startup;
        volatile boolean eof;
    }

    final List<Row> rows = new CopyOnWriteArrayList<>();
    private final Mode mode;
    private final ServerSocket listen;
    private final String upstreamHost;
    private final int upstreamPort;
    private final List<Socket> sockets = new CopyOnWriteArrayList<>();
    private volatile boolean lockSeen;

    private StartupSignalProxy(Mode mode, String host, int port) throws IOException {
        this.mode = mode;
        this.upstreamHost = host;
        this.upstreamPort = port;
        this.listen = new ServerSocket();
        listen.bind(new InetSocketAddress("127.0.0.1", 0));
        Thread.ofVirtual().name("startup-signal-proxy").start(this::acceptLoop);
    }

    static StartupSignalProxy open(Mode mode, String dsn) throws IOException {
        URI uri = URI.create(dsn);
        return new StartupSignalProxy(mode, uri.getHost(), uri.getPort());
    }

    int port() {
        return listen.getLocalPort();
    }

    boolean ready() {
        long startups = rows.stream().filter(row -> row.startup).count();
        boolean held = false;
        for (int i = 0; i < rows.size(); i++) {
            Row row = rows.get(i);
            if (row.startup && !row.eof && (mode == Mode.SILENT || i > 0)) {
                held = true;
            }
        }
        return switch (mode) {
            case SILENT -> startups >= 1 && held;
            case LOGIN_FILL -> startups >= 3 && held;
            case FROZEN_LOCK, HELD_REPLY -> lockSeen && startups >= 3 && held;
        };
    }

    boolean allEof() {
        return !rows.isEmpty() && rows.stream().allMatch(row -> row.eof);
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
        Socket upstream = null;
        try {
            InputStream in = client.getInputStream();
            byte[] startup = readStartup(in, row);
            if (startup == null) {
                return;
            }
            boolean forward = switch (mode) {
                case SILENT -> false;
                case LOGIN_FILL -> index == 0;
                // The first two match the probe. A later login is still forwarded until the lock query is seen,
                // then further startups are held silent.
                case FROZEN_LOCK, HELD_REPLY -> index < 2 || !lockSeen;
            };
            if (!forward) {
                drain(in);
                row.eof = true;
                return;
            }
            upstream = new Socket();
            sockets.add(upstream);
            upstream.connect(new InetSocketAddress(upstreamHost, upstreamPort), 5000);
            OutputStream toServer = upstream.getOutputStream();
            toServer.write(startup);
            toServer.flush();
            AtomicBoolean querySeen = new AtomicBoolean();
            Socket server = upstream;
            Thread serverToClient = Thread.ofVirtual().start(() -> copyServer(server, client, querySeen));
            copyClient(in, toServer, querySeen);
            row.eof = true;
            closeQuietly(upstream);
            upstream = null;
            serverToClient.join(2_000L);
        } catch (IOException e) {
            row.eof = true;
        } catch (InterruptedException e) {
            row.eof = true;
            Thread.currentThread().interrupt();
        } finally {
            closeQuietly(upstream);
            closeQuietly(client);
        }
    }

    private void copyClient(InputStream in, OutputStream toServer, AtomicBoolean querySeen) throws IOException {
        byte[] buf = new byte[8192];
        byte[] tail = new byte[0];
        boolean frozen = false;
        int n;
        while ((n = in.read(buf)) >= 0) {
            if (n == 0) {
                continue;
            }
            byte[] joined = new byte[tail.length + n];
            System.arraycopy(tail, 0, joined, 0, tail.length);
            System.arraycopy(buf, 0, joined, tail.length, n);
            String text = new String(joined, StandardCharsets.ISO_8859_1);
            if (text.contains("pg_try_advisory_lock")) {
                querySeen.set(true);
                if (mode == Mode.FROZEN_LOCK) {
                    lockSeen = true;
                    frozen = true;
                }
            }
            if (!frozen) {
                toServer.write(buf, 0, n);
                toServer.flush();
            }
            int keep = Math.min(joined.length, 64);
            tail = Arrays.copyOfRange(joined, joined.length - keep, joined.length);
        }
    }

    private void copyServer(Socket upstream, Socket client, AtomicBoolean querySeen) {
        try {
            InputStream in = upstream.getInputStream();
            OutputStream out = client.getOutputStream();
            byte[] buf = new byte[8192];
            if (mode != Mode.HELD_REPLY) {
                int n;
                while ((n = in.read(buf)) >= 0) {
                    if (n > 0) {
                        out.write(buf, 0, n);
                        out.flush();
                    }
                }
                return;
            }
            while (true) {
                int type = in.read();
                if (type < 0) {
                    return;
                }
                byte[] lenBuf = readExactly(in, 4);
                int length = ((lenBuf[0] & 0xff) << 24) | ((lenBuf[1] & 0xff) << 16)
                        | ((lenBuf[2] & 0xff) << 8) | (lenBuf[3] & 0xff);
                if (length < 4 || length > 16_777_216) {
                    return;
                }
                byte[] body = readExactly(in, length - 4);
                if (querySeen.get() && type == 'D') {
                    lockSeen = true;
                    return;
                }
                out.write(type);
                out.write(lenBuf);
                out.write(body);
                out.flush();
            }
        } catch (IOException ignored) {
            // the client or the proxy closed this direction
        }
    }

    /** Startup packet, or null when this was a cancel request (the row is then already closed). */
    private static byte[] readStartup(InputStream in, Row row) throws IOException {
        byte[] header = readExactly(in, 8);
        int length = ((header[0] & 0xff) << 24) | ((header[1] & 0xff) << 16) | ((header[2] & 0xff) << 8)
                | (header[3] & 0xff);
        if (length == 16 && header[4] == 0x04 && header[5] == (byte) 0xd2 && header[6] == 0x16
                && header[7] == 0x2e) {
            readExactly(in, 8);
            drain(in);
            row.startup = true;
            row.eof = true;
            return null;
        }
        if (length < 8 || length > 100_000) {
            throw new IOException("bad startup length " + length);
        }
        byte[] rest = readExactly(in, length - 8);
        row.startup = true;
        byte[] startup = Arrays.copyOf(header, header.length + rest.length);
        System.arraycopy(rest, 0, startup, header.length, rest.length);
        return startup;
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

    private static void closeQuietly(Socket socket) {
        if (socket == null) {
            return;
        }
        try {
            socket.close();
        } catch (IOException ignored) {
            // already closed
        }
    }

    @Override
    public void close() throws IOException {
        listen.close();
        for (Socket socket : sockets) {
            closeQuietly(socket);
        }
    }
}
