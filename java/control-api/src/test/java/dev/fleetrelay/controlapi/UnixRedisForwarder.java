package dev.fleetrelay.controlapi;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.StandardProtocolFamily;
import java.net.UnixDomainSocketAddress;
import java.nio.ByteBuffer;
import java.nio.channels.ServerSocketChannel;
import java.nio.channels.SocketChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * A unix-domain socket at a short path under /tmp that forwards every connection to a TCP Redis and records the
 * client's commands (AM14 c). The socket file is removed on close, and at JVM exit if close never ran.
 */
final class UnixRedisForwarder implements AutoCloseable {

    final Path path;
    final AtomicInteger accepted = new AtomicInteger();
    private final InetSocketAddress upstream;
    private final ServerSocketChannel server;
    private final List<ByteArrayOutputStream> sent = new CopyOnWriteArrayList<>();
    private final List<AutoCloseable> open = new CopyOnWriteArrayList<>();

    /** A fresh path that does not exist yet; short enough for sun_path (108 bytes). */
    static Path freshPath() {
        Path p = Path.of("/tmp", "frj-p23-" + Long.toHexString(System.nanoTime()) + ".sock");
        p.toFile().deleteOnExit();
        return p;
    }

    UnixRedisForwarder(Path path, InetSocketAddress upstream) throws IOException {
        this.path = path;
        this.upstream = upstream;
        path.toFile().deleteOnExit();
        Files.deleteIfExists(path);
        this.server = ServerSocketChannel.open(StandardProtocolFamily.UNIX);
        server.bind(UnixDomainSocketAddress.of(path));
        Thread.ofVirtual().name("unix-forwarder").start(this::acceptLoop);
    }

    private void acceptLoop() {
        while (server.isOpen()) {
            try {
                SocketChannel client = server.accept();
                accepted.incrementAndGet();
                Socket up = new Socket(upstream.getAddress(), upstream.getPort());
                open.add(client);
                open.add(up);
                ByteArrayOutputStream log = new ByteArrayOutputStream();
                sent.add(log);
                Thread.ofVirtual().start(() -> {
                    ByteBuffer buf = ByteBuffer.allocate(8192);
                    try {
                        while (client.read(buf) >= 0) {
                            buf.flip();
                            byte[] b = new byte[buf.remaining()];
                            buf.get(b);
                            synchronized (log) {
                                log.write(b);
                            }
                            up.getOutputStream().write(b);
                            buf.clear();
                        }
                    } catch (IOException ignored) {
                        // the other side closed
                    } finally {
                        quietly(up);
                    }
                });
                Thread.ofVirtual().start(() -> {
                    byte[] b = new byte[8192];
                    try {
                        InputStream in = up.getInputStream();
                        for (int n; (n = in.read(b)) >= 0; ) {
                            ByteBuffer out = ByteBuffer.wrap(b, 0, n);
                            while (out.hasRemaining()) {
                                client.write(out);
                            }
                        }
                    } catch (IOException ignored) {
                        // the other side closed
                    } finally {
                        quietly(client);
                    }
                });
            } catch (IOException e) {
                return;
            }
        }
    }

    /** Command names (upper case) the clients sent, connection by connection in accept order. */
    List<String> commands() {
        return parse(false);
    }

    /** Whole commands, arguments joined with spaces. */
    List<String> commandLines() {
        return parse(true);
    }

    private List<String> parse(boolean whole) {
        List<String> names = new ArrayList<>();
        for (ByteArrayOutputStream log : sent) {
            byte[] data;
            synchronized (log) {
                data = log.toByteArray();
            }
            int[] pos = {0};
            while (pos[0] < data.length && data[pos[0]] == '*') {
                pos[0]++;
                int n = Integer.parseInt(line(data, pos));
                StringBuilder cmd = new StringBuilder();
                for (int i = 0; i < n; i++) {
                    pos[0]++; // '$'
                    int len = Integer.parseInt(line(data, pos));
                    String arg = new String(data, pos[0], len, StandardCharsets.UTF_8);
                    pos[0] += len + 2;
                    if (i == 0) {
                        cmd.append(arg.toUpperCase(Locale.ROOT));
                    } else if (whole) {
                        cmd.append(' ').append(arg);
                    }
                }
                names.add(cmd.toString());
            }
        }
        return names;
    }

    private static String line(byte[] data, int[] pos) {
        int start = pos[0];
        while (data[pos[0]] != '\r') {
            pos[0]++;
        }
        String s = new String(data, start, pos[0] - start, StandardCharsets.US_ASCII);
        pos[0] += 2;
        return s;
    }

    private static void quietly(AutoCloseable c) {
        try {
            c.close();
        } catch (Exception ignored) {
            // closing
        }
    }

    @Override
    public void close() throws IOException {
        quietly(server);
        for (AutoCloseable c : open) {
            quietly(c);
        }
        Files.deleteIfExists(path);
    }
}
