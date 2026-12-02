package dev.fleetrelay.gateway.support;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * HTTP proxy on {@code 127.0.0.1:0}. After {@link #arm}, a matching method and path suffix is not forwarded. The
 * client socket stays open until the caller closes it. {@code POST /v1/sessions} is never frozen.
 */
public final class FreezingTcpProxy implements AutoCloseable {

    private final String upstreamHost;
    private final int upstreamPort;
    private final List<Socket> held = new ArrayList<>();
    private volatile String method;
    private volatile String suffix;
    private volatile boolean sawClientEof;
    private ServerSocket listen;
    private volatile boolean closed;

    public FreezingTcpProxy(String upstreamHost, int upstreamPort) {
        this.upstreamHost = upstreamHost;
        this.upstreamPort = upstreamPort;
    }

    public int port() {
        return listen.getLocalPort();
    }

    public void start() throws IOException {
        listen = new ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"));
        Thread.ofVirtual().name("http-freeze").start(this::loop);
    }

    public void arm(String method, String pathSuffix) {
        this.method = method;
        this.suffix = pathSuffix;
        sawClientEof = false;
    }

    /** Later requests are forwarded. A request already held stays held. */
    public void disarm() {
        this.method = null;
        this.suffix = null;
    }

    public boolean sawClientEof() {
        return sawClientEof;
    }

    /** Sockets this proxy is holding, including ones the client has already closed. */
    public int heldCount() {
        synchronized (held) {
            return held.size();
        }
    }

    /** Held sockets that are still open. A client disconnect closes the socket and drops this count. */
    public int openHeld() {
        synchronized (held) {
            int open = 0;
            for (Socket socket : held) {
                if (!socket.isClosed()) {
                    open++;
                }
            }
            return open;
        }
    }

    private void loop() {
        while (!closed) {
            Socket socket;
            try {
                socket = listen.accept();
            } catch (IOException end) {
                return;
            }
            Thread.ofVirtual().start(() -> serve(socket));
        }
    }

    private void serve(Socket client) {
        try (client) {
            client.setSoTimeout(8000);
            byte[] request = readHttp(client.getInputStream());
            if (request == null) {
                return;
            }
            if (frozen(request)) {
                synchronized (held) {
                    held.add(client);
                }
                client.setSoTimeout(100);
                byte[] one = new byte[1];
                while (!closed) {
                    try {
                        int n = client.getInputStream().read(one);
                        if (n < 0) {
                            sawClientEof = true;
                            return;
                        }
                    } catch (SocketTimeoutException ignored) {
                        // Still holding the request.
                    }
                }
                return;
            }
            forward(client, request);
        } catch (IOException ignored) {
            // Pass-through connections never set sawClientEof. Only a held request reports it.
        }
    }

    /**
     * Two-way pass-through. The upstream output is not half-closed after the request: the client's EOF or reset is
     * forwarded by closing the upstream socket, so the stub sees the gateway drop an in-flight request.
     */
    private void forward(Socket client, byte[] request) throws IOException {
        try (Socket upstream = new Socket()) {
            upstream.connect(new java.net.InetSocketAddress(upstreamHost, upstreamPort), 2000);
            OutputStream up = upstream.getOutputStream();
            up.write(request);
            up.flush();
            client.setSoTimeout(0);
            Thread pump = Thread.ofVirtual().name("http-freeze-up").start(() -> {
                try {
                    client.getInputStream().transferTo(up);
                } catch (IOException ignored) {
                    // Client reset or socket closed below.
                }
                try {
                    upstream.close();
                } catch (IOException ignored) {
                    // Already closed.
                }
            });
            try {
                upstream.getInputStream().transferTo(client.getOutputStream());
                client.getOutputStream().flush();
            } finally {
                client.close();
                pump.interrupt();
            }
        }
    }

    private boolean frozen(byte[] request) {
        String armedMethod = method;
        String armedSuffix = suffix;
        if (armedMethod == null || armedSuffix == null) {
            return false;
        }
        String head = new String(request, StandardCharsets.ISO_8859_1);
        int end = head.indexOf("\r\n");
        if (end < 0) {
            return false;
        }
        String[] parts = head.substring(0, end).split(" ");
        if (parts.length < 2 || !armedMethod.equals(parts[0])) {
            return false;
        }
        String path = parts[1];
        if (path.startsWith("/v1/sessions")) {
            return false;
        }
        return path.endsWith(armedSuffix) || path.contains(armedSuffix + "?");
    }

    private static byte[] readHttp(InputStream in) throws IOException {
        ByteArrayOutputStream raw = new ByteArrayOutputStream();
        while (raw.size() < 1_000_000) {
            int b = in.read();
            if (b < 0) {
                return raw.size() == 0 ? null : raw.toByteArray();
            }
            raw.write(b);
            byte[] all = raw.toByteArray();
            int header = indexOf(all);
            if (header < 0) {
                continue;
            }
            int length = 0;
            String headers = new String(all, 0, header, StandardCharsets.ISO_8859_1);
            for (String line : headers.split("\r\n")) {
                if (line.toLowerCase().startsWith("content-length:")) {
                    length = Integer.parseInt(line.substring(line.indexOf(':') + 1).trim());
                }
            }
            int have = all.length - (header + 4);
            while (have < length) {
                byte[] more = in.readNBytes(length - have);
                if (more.length == 0) {
                    break;
                }
                raw.write(more);
                have += more.length;
            }
            return raw.toByteArray();
        }
        return raw.toByteArray();
    }

    private static int indexOf(byte[] data) {
        byte[] needle = "\r\n\r\n".getBytes(StandardCharsets.US_ASCII);
        outer:
        for (int i = 0; i + needle.length <= data.length; i++) {
            for (int j = 0; j < needle.length; j++) {
                if (data[i + j] != needle[j]) {
                    continue outer;
                }
            }
            return i;
        }
        return -1;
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
        synchronized (held) {
            for (Socket socket : held) {
                try {
                    socket.close();
                } catch (IOException ignored) {
                    // Already closed.
                }
            }
        }
    }
}
