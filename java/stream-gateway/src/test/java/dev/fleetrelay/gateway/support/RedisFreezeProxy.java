package dev.fleetrelay.gateway.support;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Forwards Redis connections. The first connection that sends {@code MULTI} is frozen after {@code +OK} is returned,
 * so the following command waits until the client times out. Later connections are not frozen.
 */
public final class RedisFreezeProxy implements AutoCloseable {

    private final String upstreamHost;
    private final int upstreamPort;
    private final List<Long> multiNanos = new ArrayList<>();
    private final List<Socket> sockets = new ArrayList<>();
    private ServerSocket listen;
    private volatile boolean closed;
    private volatile boolean armed;
    private volatile boolean frozenOnce;

    public RedisFreezeProxy(String address) {
        int colon = address.lastIndexOf(':');
        this.upstreamHost = address.substring(0, colon);
        this.upstreamPort = Integer.parseInt(address.substring(colon + 1));
    }

    public int port() {
        return listen.getLocalPort();
    }

    public List<Long> multiNanos() {
        synchronized (multiNanos) {
            return List.copyOf(multiNanos);
        }
    }

    public void arm() {
        armed = true;
        synchronized (multiNanos) {
            multiNanos.clear();
        }
    }

    /** Later connections are not frozen. A connection already frozen stays frozen. */
    public void disarm() {
        armed = false;
    }

    public void start() throws IOException {
        listen = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));
        Thread.ofVirtual().name("redis-freeze").start(this::loop);
    }

    private void loop() {
        while (!closed) {
            Socket client;
            try {
                client = listen.accept();
            } catch (IOException end) {
                return;
            }
            Thread.ofVirtual().start(() -> serve(client));
        }
    }

    private void serve(Socket client) {
        track(client);
        try (client) {
            Socket upstream = new Socket();
            track(upstream);
            upstream.connect(new InetSocketAddress(upstreamHost, upstreamPort), 2000);
            RespReader fromClient = new RespReader(client.getInputStream());
            RespReader fromServer = new RespReader(upstream.getInputStream());
            OutputStream toServer = upstream.getOutputStream();
            OutputStream toClient = client.getOutputStream();
            while (!closed) {
                byte[] command = fromClient.next();
                if (command == null) {
                    return;
                }
                boolean freeze = armed && isMulti(command) && !frozenOnce;
                toServer.write(command);
                toServer.flush();
                byte[] reply = fromServer.next();
                if (reply == null) {
                    return;
                }
                toClient.write(reply);
                toClient.flush();
                if (freeze) {
                    frozenOnce = true;
                    synchronized (multiNanos) {
                        multiNanos.add(System.nanoTime());
                    }
                    while (!closed) {
                        try {
                            Thread.sleep(200);
                        } catch (InterruptedException interrupted) {
                            Thread.currentThread().interrupt();
                            return;
                        }
                    }
                    return;
                }
                if (isMulti(command)) {
                    synchronized (multiNanos) {
                        multiNanos.add(System.nanoTime());
                    }
                }
            }
        } catch (IOException ignored) {
            // The gateway closes the timed-out connection.
        }
    }

    private static boolean isMulti(byte[] command) {
        String text = new String(command, StandardCharsets.US_ASCII);
        return text.contains("$5\r\nMULTI\r\n") || text.startsWith("MULTI\r\n") || text.startsWith("multi\r\n");
    }

    private void track(Socket socket) {
        synchronized (sockets) {
            sockets.add(socket);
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

    /** Incremental RESP reader. Extra bytes stay buffered for the next value. */
    static final class RespReader {
        private final InputStream in;
        private byte[] buf = new byte[1024];
        private int start;
        private int end;

        RespReader(InputStream in) {
            this.in = in;
        }

        byte[] next() throws IOException {
            while (true) {
                int valueEnd = respEnd(buf, start, end);
                if (valueEnd >= 0) {
                    byte[] out = Arrays.copyOfRange(buf, start, valueEnd);
                    start = valueEnd;
                    if (start == end) {
                        start = 0;
                        end = 0;
                    }
                    return out;
                }
                if (start > 0) {
                    System.arraycopy(buf, start, buf, 0, end - start);
                    end -= start;
                    start = 0;
                }
                if (end == buf.length) {
                    buf = Arrays.copyOf(buf, buf.length * 2);
                }
                int n = in.read(buf, end, buf.length - end);
                if (n < 0) {
                    return null;
                }
                end += n;
            }
        }

        private static int respEnd(byte[] data, int off, int len) {
            if (off >= len) {
                return -1;
            }
            int line = crlf(data, off, len);
            if (line < 0) {
                return -1;
            }
            byte type = data[off];
            // RESP2 and RESP3 line types. Lettuce 6 sends HELLO and Redis 7 answers with a RESP3 map.
            if (type == '+' || type == '-' || type == ':' || type == '_' || type == ',' || type == '#' || type == '(') {
                return line + 2;
            }
            if (type == '$' || type == '=' || type == '!') {
                int n = parseInt(data, off + 1, line);
                if (n < 0) {
                    return line + 2;
                }
                int valueEnd = line + 2 + n + 2;
                return valueEnd <= len ? valueEnd : -1;
            }
            if (type == '*' || type == '~' || type == '>') {
                int n = parseInt(data, off + 1, line);
                if (n < 0) {
                    return line + 2 <= len ? line + 2 : -1;
                }
                return children(data, line + 2, len, n);
            }
            if (type == '%') {
                int n = parseInt(data, off + 1, line);
                if (n < 0) {
                    return line + 2 <= len ? line + 2 : -1;
                }
                return children(data, line + 2, len, Math.multiplyExact(n, 2));
            }
            if (type == '|') {
                int n = parseInt(data, off + 1, line);
                int after = line + 2;
                if (n > 0) {
                    after = children(data, after, len, Math.multiplyExact(n, 2));
                    if (after < 0) {
                        return -1;
                    }
                } else if (n < 0) {
                    if (after > len) {
                        return -1;
                    }
                } else if (after > len) {
                    return -1;
                }
                return respEnd(data, after, len);
            }
            return -1;
        }

        private static int children(byte[] data, int pos, int len, int count) {
            for (int i = 0; i < count; i++) {
                int child = respEnd(data, pos, len);
                if (child < 0) {
                    return -1;
                }
                pos = child;
            }
            return pos;
        }

        private static int crlf(byte[] data, int off, int len) {
            for (int i = off; i + 1 < len; i++) {
                if (data[i] == '\r' && data[i + 1] == '\n') {
                    return i;
                }
            }
            return -1;
        }

        private static int parseInt(byte[] data, int off, int line) {
            return Integer.parseInt(new String(data, off, line - off, StandardCharsets.US_ASCII));
        }
    }

    static byte[] concat(byte[]... parts) {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        for (byte[] part : parts) {
            out.writeBytes(part);
        }
        return out.toByteArray();
    }
}
