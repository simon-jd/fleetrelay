package dev.fleetrelay.dispatcher;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/**
 * Raw HTTP/1.1 exchange. The bytes on the wire, including a leading {@code 100}, chunk framing and a close, stay
 * visible. {@code Date} is not part of the comparison.
 */
final class HttpDefaultsProbe {

    static final int READ_MS = 10_000;
    static final int CLOSE_MS = 800;
    static final int UNREAD_LIMIT = 256 * 1024;

    enum Mode {
        /** Write the request, read one reply, then see whether the server closed. */
        STANDARD,
        /** Read while the request is still being written, so a large body cannot fill the window. */
        OVERLAP,
        /** After the reply, send {@code GET /healthz} on the same socket. */
        PIPELINE,
        /** 101 {@code GET /healthz} replies, then one more to see that the socket stayed open. */
        KEEP101,
        /** 32 {@code GET /healthz} at once. */
        BURST,
        /** Hold the header block open for two seconds, then finish it. */
        STALL,
        /** Write the request, shut down the output side (FIN), read one reply, then see whether the server closed. */
        HALF_CLOSE
    }

    record Case(String name, byte[] request, Mode mode) {}

    /** One measured reply. {@code follow} is the next status, the burst success count, or -1. */
    record Reply(byte[] raw, int status, boolean saw100, boolean closed, int follow, Map<String, String> headers,
            byte[] body, String failure) {

        static Reply failed(String message) {
            return new Reply(message.getBytes(StandardCharsets.ISO_8859_1), -1, false, true, -1, Map.of(),
                    new byte[0], message);
        }
    }

    private HttpDefaultsProbe() {}

    /**
     * Longer than Tomcat's 60 s connection and keep-alive timeouts (the phase-2 connector) plus its 1 s poller tick.
     * Go's {@code http.Server} without timeouts serves all three idle sockets after this wait.
     */
    static final long IDLE_MS = 62_000;

    /** Names of the replies {@link #finishIdle} returns. */
    static final List<String> IDLE_NAMES = List.of("idle-fresh-62s", "idle-keepalive-62s", "stall-62s");

    /**
     * Three sockets left idle for {@link #IDLE_MS}: one that has sent nothing, one after a keep-alive
     * {@code GET /healthz}, and one that has sent a request head without its final CRLF.
     */
    record Idle(Socket fresh, Socket kept, Socket stalled, byte[] stalledRest, long openedNanos) {}

    static Idle openIdle(int port) throws IOException {
        Socket fresh = open(port);
        Socket kept = open(port);
        Socket stalled = open(port);
        kept.getOutputStream().write(request("GET /healthz HTTP/1.1", "Host: localhost"));
        kept.getOutputStream().flush();
        Parsed first = readReply(kept, false);
        if (first.status != 200) {
            throw new IOException("idle keep-alive setup got " + first.status);
        }
        byte[] whole = request("GET /healthz HTTP/1.1", "Host: localhost", "Connection: close");
        int cut = whole.length - 2;
        stalled.getOutputStream().write(whole, 0, cut);
        stalled.getOutputStream().flush();
        byte[] rest = java.util.Arrays.copyOfRange(whole, cut, whole.length);
        return new Idle(fresh, kept, stalled, rest, System.nanoTime());
    }

    /** Waits until {@link #IDLE_MS} after {@link #openIdle}, then uses each socket. A server close is status -1. */
    static Map<String, Reply> finishIdle(Idle idle) throws InterruptedException {
        long left = IDLE_MS - (System.nanoTime() - idle.openedNanos) / 1_000_000L;
        if (left > 0) {
            Thread.sleep(left);
        }
        byte[] next = request("GET /healthz HTTP/1.1", "Host: localhost", "Connection: close");
        Map<String, Reply> out = new LinkedHashMap<>();
        out.put(IDLE_NAMES.get(0), useIdle(idle.fresh, next));
        out.put(IDLE_NAMES.get(1), useIdle(idle.kept, next));
        out.put(IDLE_NAMES.get(2), useIdle(idle.stalled, idle.stalledRest));
        return out;
    }

    private static Reply useIdle(Socket socket, byte[] bytes) {
        try (socket) {
            try {
                socket.getOutputStream().write(bytes);
                socket.getOutputStream().flush();
            } catch (IOException e) {
                return serverClosed();
            }
            Parsed parsed = readReply(socket, false);
            if (parsed.status < 0 && parsed.raw.length == 0) {
                return serverClosed();
            }
            return parsed.toReply(probeClosed(socket), -1);
        } catch (IOException e) {
            return serverClosed();
        }
    }

    /** The server had closed the idle socket: no reply bytes. */
    private static Reply serverClosed() {
        return new Reply(new byte[0], -1, false, true, -1, Map.of(), new byte[0], null);
    }

    static Map<String, Reply> run(int port, List<Case> cases) {
        Map<String, Reply> out = new LinkedHashMap<>();
        for (Case one : cases) {
            try {
                out.put(one.name, runOne(port, one));
            } catch (Exception e) {
                out.put(one.name, Reply.failed(one.name + " " + e.getClass().getSimpleName() + ": " + e.getMessage()));
            }
        }
        return out;
    }

    static void save(Path dir, Map<String, Reply> replies) throws IOException {
        if (dir == null) {
            return;
        }
        Files.createDirectories(dir);
        for (Map.Entry<String, Reply> entry : replies.entrySet()) {
            Reply reply = entry.getValue();
            if (reply.failure != null) {
                continue;
            }
            Files.write(dir.resolve(entry.getKey() + ".http"), reply.raw);
            Files.writeString(dir.resolve(entry.getKey() + ".meta"),
                    "status=" + reply.status + "\nsaw100=" + reply.saw100 + "\nclosed=" + reply.closed
                            + "\nfollow=" + reply.follow + "\n");
        }
    }

    static String signature(Reply reply) {
        if (reply.failure != null) {
            return reply.failure;
        }
        return "status=" + reply.status
                + " saw100=" + reply.saw100
                + " closed=" + reply.closed
                + " follow=" + reply.follow
                + " cl=" + header(reply, "content-length")
                + " te=" + header(reply, "transfer-encoding")
                + " conn=" + header(reply, "connection")
                + " ka=" + header(reply, "keep-alive")
                + " ct=" + header(reply, "content-type")
                + " allow=" + header(reply, "allow")
                + " loc=" + header(reply, "location")
                + " nosniff=" + header(reply, "x-content-type-options")
                + " body=" + reply.body.length + ":" + preview(reply.body);
    }

    /** Headers that the measured items are about, plus the body. {@code Date} is not compared. */
    static boolean same(Reply left, Reply right) {
        if (left.failure != null || right.failure != null) {
            return false;
        }
        if (left.status != right.status || left.saw100 != right.saw100 || left.closed != right.closed
                || left.follow != right.follow) {
            return false;
        }
        for (String name : List.of("content-length", "transfer-encoding", "connection", "keep-alive", "content-type",
                "allow", "location", "x-content-type-options")) {
            if (!java.util.Objects.equals(header(left, name), header(right, name))) {
                return false;
            }
        }
        return java.util.Arrays.equals(left.body, right.body);
    }

    /**
     * The reply bytes as received, with the {@code Date} header line (and its line end) removed so that a pin does not
     * move every second. Only the head before the first empty line is searched; the body is not touched.
     */
    static byte[] normalize(byte[] raw) {
        ByteArrayOutputStream out = new ByteArrayOutputStream(raw.length);
        int i = 0;
        boolean inHead = true;
        while (i < raw.length) {
            int end = i;
            while (end < raw.length && raw[end] != '\n') {
                end++;
            }
            int next = Math.min(end + 1, raw.length);
            if (!inHead) {
                out.write(raw, i, raw.length - i);
                break;
            }
            int contentEnd = end > i && raw[end - 1] == '\r' ? end - 1 : end;
            if (contentEnd == i) {
                inHead = false;
            }
            boolean date = contentEnd - i >= 5 && new String(raw, i, 5, StandardCharsets.ISO_8859_1)
                    .equalsIgnoreCase("Date:");
            if (!date) {
                out.write(raw, i, next - i);
            }
            i = next;
        }
        return out.toByteArray();
    }

    static byte[] ascii(String text) {
        return text.getBytes(StandardCharsets.US_ASCII);
    }

    static byte[] request(String start, String... headerLines) {
        StringBuilder text = new StringBuilder(start).append("\r\n");
        for (String line : headerLines) {
            text.append(line).append("\r\n");
        }
        text.append("\r\n");
        return ascii(text.toString());
    }

    static byte[] withBody(byte[] head, byte[] body) {
        byte[] out = new byte[head.length + body.length];
        System.arraycopy(head, 0, out, 0, head.length);
        System.arraycopy(body, 0, out, head.length, body.length);
        return out;
    }

    /** A {@code GET /healthz} whose whole header block is {@code total} bytes. */
    static byte[] sizedHead(int total) {
        String prefix = "GET /healthz HTTP/1.1\r\nHost: localhost\r\nX-Pad: ";
        String suffix = "\r\n\r\n";
        int pad = total - prefix.length() - suffix.length();
        if (pad < 1) {
            throw new IllegalArgumentException("head " + total);
        }
        byte[] out = new byte[total];
        byte[] pre = ascii(prefix);
        byte[] suf = ascii(suffix);
        System.arraycopy(pre, 0, out, 0, pre.length);
        for (int i = 0; i < pad; i++) {
            out[pre.length + i] = 'a';
        }
        System.arraycopy(suf, 0, out, pre.length + pad, suf.length);
        return out;
    }

    /**
     * {@code start} with a chunked body of one 1-byte chunk whose chunk-size line is {@code lineLength} bytes without
     * its CRLF: {@code 1;e=} and a token value.
     */
    static byte[] chunkExtension(String start, int lineLength) {
        byte[] head = request(start, "Host: localhost", "Transfer-Encoding: chunked");
        String line = "1;e=" + "v".repeat(lineLength - 4);
        return withBody(head, ascii(line + "\r\nx\r\n0\r\n\r\n"));
    }

    /**
     * {@code start} with a chunked body that is only the first {@code lineLength} bytes of a chunk-size line
     * ({@code 1;e=} and a token value), without a line end. With 4096 bytes Go's 4096-byte reader is full without a
     * line end and the chunked reader fails having read every byte sent, so Go's close is not a reset.
     */
    static byte[] openChunkLine(String start, int lineLength) {
        byte[] head = request(start, "Host: localhost", "Transfer-Encoding: chunked");
        return withBody(head, ascii("1;e=" + "v".repeat(lineLength - 4)));
    }

    /** Host plus 100 extra fields: 101 header fields. */
    static byte[] headers101() {
        StringBuilder text = new StringBuilder("GET /healthz HTTP/1.1\r\nHost: localhost\r\n");
        for (int i = 0; i < 100; i++) {
            text.append("X-").append(i).append(": v\r\n");
        }
        text.append("\r\n");
        return ascii(text.toString());
    }

    static byte[] filled(int size, byte value) {
        byte[] body = new byte[size];
        java.util.Arrays.fill(body, value);
        return body;
    }

    private static Reply runOne(int port, Case one) throws Exception {
        return switch (one.mode) {
            case STANDARD -> exchange(port, one.request, false, true, false);
            case OVERLAP -> exchange(port, one.request, true, true, false);
            case PIPELINE -> exchange(port, one.request, true, false, true);
            case STALL -> stall(port, one.request);
            case HALF_CLOSE -> halfClose(port, one.request);
            case KEEP101 -> keep101(port, one.request);
            case BURST -> burst(port, one.request);
        };
    }

    private static Reply stall(int port, byte[] request) throws Exception {
        if (request.length < 4) {
            throw new IllegalArgumentException("stall request");
        }
        try (Socket socket = open(port)) {
            OutputStream out = socket.getOutputStream();
            int cut = request.length - 2;
            out.write(request, 0, cut);
            out.flush();
            Thread.sleep(2000);
            out.write(request, cut, request.length - cut);
            out.flush();
            Parsed parsed = readReply(socket, false);
            boolean closed = probeClosed(socket);
            return parsed.toReply(closed, -1);
        }
    }

    private static Reply halfClose(int port, byte[] request) throws Exception {
        try (Socket socket = open(port)) {
            socket.getOutputStream().write(request);
            socket.getOutputStream().flush();
            socket.shutdownOutput();
            Parsed parsed = readReply(socket, isHead(request));
            return parsed.toReply(probeClosed(socket), -1);
        }
    }

    private static Reply exchange(int port, byte[] request, boolean overlap, boolean probeClose, boolean pipeline)
            throws Exception {
        try (Socket socket = open(port)) {
            Parsed parsed;
            if (overlap) {
                parsed = writeWhileReading(socket, request);
            } else {
                socket.getOutputStream().write(request);
                socket.getOutputStream().flush();
                parsed = readReply(socket, isHead(request));
            }
            if (pipeline) {
                byte[] next = request("GET /healthz HTTP/1.1", "Host: localhost", "Connection: close");
                socket.getOutputStream().write(next);
                socket.getOutputStream().flush();
                Parsed follow = readReply(socket, false);
                return parsed.toReply(follow.status != 200, follow.status);
            }
            boolean closed = probeClose && probeClosed(socket);
            return parsed.toReply(closed, -1);
        }
    }

    private static Parsed writeWhileReading(Socket socket, byte[] request) throws Exception {
        java.util.concurrent.atomic.AtomicReference<Parsed> parsed = new java.util.concurrent.atomic.AtomicReference<>();
        java.util.concurrent.atomic.AtomicReference<Exception> error = new java.util.concurrent.atomic.AtomicReference<>();
        Thread reader = Thread.ofVirtual().name("http-read").start(() -> {
            try {
                parsed.set(readReply(socket, isHead(request)));
            } catch (Exception e) {
                error.set(e);
            }
        });
        try {
            socket.getOutputStream().write(request);
            socket.getOutputStream().flush();
        } catch (IOException ignored) {
            // The server can reset once it has rejected the head.
        }
        reader.join(READ_MS + 2000L);
        if (reader.isAlive()) {
            socket.close();
            reader.join(1000);
            throw new IOException("read timed out");
        }
        if (error.get() != null) {
            throw error.get();
        }
        return parsed.get();
    }

    private static Reply keep101(int port, byte[] one) throws Exception {
        try (Socket socket = open(port)) {
            Parsed last = null;
            for (int i = 0; i < 101; i++) {
                socket.getOutputStream().write(one);
                socket.getOutputStream().flush();
                last = readReply(socket, false);
                if (last.status != 200) {
                    return last.toReply(true, i + 1);
                }
            }
            socket.getOutputStream().write(one);
            socket.getOutputStream().flush();
            Parsed extra = readReply(socket, false);
            return last.toReply(extra.status != 200, extra.status);
        }
    }

    private static Reply burst(int port, byte[] one) throws Exception {
        ExecutorService pool = Executors.newVirtualThreadPerTaskExecutor();
        try {
            List<Future<Parsed>> tasks = new ArrayList<>();
            for (int i = 0; i < 32; i++) {
                tasks.add(pool.submit(() -> {
                    try (Socket socket = open(port)) {
                        socket.getOutputStream().write(one);
                        socket.getOutputStream().flush();
                        return readReply(socket, false);
                    }
                }));
            }
            int ok = 0;
            Parsed sample = null;
            int bad = 0;
            for (Future<Parsed> task : tasks) {
                Parsed parsed = task.get();
                if (sample == null) {
                    sample = parsed;
                }
                if (parsed.status == 200) {
                    ok++;
                } else {
                    bad = parsed.status;
                    sample = parsed;
                }
            }
            int status = ok == 32 ? 200 : bad;
            Reply reply = sample.toReply(false, ok);
            return new Reply(reply.raw, status, reply.saw100, reply.closed, reply.follow, reply.headers, reply.body,
                    reply.failure);
        } finally {
            pool.shutdownNow();
        }
    }

    private static Socket open(int port) throws IOException {
        Socket socket = new Socket();
        socket.connect(new InetSocketAddress("127.0.0.1", port), 3000);
        socket.setTcpNoDelay(true);
        socket.setSoTimeout(READ_MS);
        return socket;
    }

    private static boolean probeClosed(Socket socket) throws IOException {
        socket.setSoTimeout(CLOSE_MS);
        try {
            int b = socket.getInputStream().read();
            return b < 0;
        } catch (SocketTimeoutException e) {
            return false;
        } finally {
            socket.setSoTimeout(READ_MS);
        }
    }

    /** HEAD carries Content-Length and no body. Reading the length would consume the next bytes or see EOF. */
    private static boolean isHead(byte[] request) {
        return request.length >= 5 && request[0] == 'H' && request[1] == 'E' && request[2] == 'A'
                && request[3] == 'D' && request[4] == ' ';
    }

    private static Parsed readReply(Socket socket, boolean head) throws IOException {
        Wire wire = new Wire(socket);
        boolean saw100 = false;
        Map<String, String> headers;
        int status;
        for (;;) {
            String line = wire.readLine();
            status = statusCode(line);
            headers = readHeaders(wire);
            if (status != 100) {
                break;
            }
            saw100 = true;
        }
        byte[] body;
        if (head) {
            body = new byte[0];
        } else {
            String encoding = headers.get("transfer-encoding");
            if (encoding != null && encoding.toLowerCase(Locale.ROOT).contains("chunked")) {
                body = readChunks(wire);
            } else if (headers.containsKey("content-length")) {
                int length = Integer.parseInt(headers.get("content-length").trim());
                body = wire.readN(length);
            } else if ("close".equalsIgnoreCase(headers.getOrDefault("connection", ""))) {
                body = wire.readUntilClose(READ_MS);
            } else {
                body = wire.readUntilClose(CLOSE_MS);
            }
        }
        return new Parsed(wire.raw(), status, saw100, headers, body);
    }

    private static Map<String, String> readHeaders(Wire wire) throws IOException {
        Map<String, String> headers = new LinkedHashMap<>();
        for (;;) {
            String line = wire.readLine();
            if (line.isEmpty()) {
                break;
            }
            int colon = line.indexOf(':');
            if (colon < 0) {
                continue;
            }
            String name = line.substring(0, colon).trim().toLowerCase(Locale.ROOT);
            String value = line.substring(colon + 1).trim();
            headers.merge(name, value, (left, right) -> left + ", " + right);
        }
        return headers;
    }

    private static byte[] readChunks(Wire wire) throws IOException {
        ByteArrayOutputStream body = new ByteArrayOutputStream();
        for (;;) {
            String line = wire.readLine();
            int semi = line.indexOf(';');
            String hex = (semi < 0 ? line : line.substring(0, semi)).trim();
            int size = Integer.parseInt(hex, 16);
            if (size == 0) {
                for (;;) {
                    if (wire.readLine().isEmpty()) {
                        break;
                    }
                }
                break;
            }
            body.write(wire.readN(size));
            String crlf = wire.readLine();
            if (!crlf.isEmpty()) {
                throw new IOException("chunk trailer");
            }
        }
        return body.toByteArray();
    }

    private static int statusCode(String line) {
        int first = line.indexOf(' ');
        int second = line.indexOf(' ', first + 1);
        String code = second < 0 ? line.substring(first + 1) : line.substring(first + 1, second);
        try {
            return Integer.parseInt(code.trim());
        } catch (RuntimeException e) {
            return -1;
        }
    }

    private static String header(Reply reply, String name) {
        return reply.headers.get(name);
    }

    private static String preview(byte[] body) {
        int n = Math.min(body.length, 80);
        String text = new String(body, 0, n, StandardCharsets.ISO_8859_1).replace("\r", "\\r").replace("\n", "\\n");
        return body.length > 80 ? text + "..." : text;
    }

    private record Parsed(byte[] raw, int status, boolean saw100, Map<String, String> headers, byte[] body) {
        Reply toReply(boolean closed, int follow) {
            return new Reply(raw, status, saw100, closed, follow, headers, body, null);
        }
    }

    private static final class Wire {
        private final Socket socket;
        private final InputStream in;
        private final ByteArrayOutputStream raw = new ByteArrayOutputStream();

        Wire(Socket socket) throws IOException {
            this.socket = socket;
            this.in = socket.getInputStream();
        }

        byte[] raw() {
            return raw.toByteArray();
        }

        String readLine() throws IOException {
            ByteArrayOutputStream line = new ByteArrayOutputStream();
            for (;;) {
                int b = read();
                if (b < 0) {
                    break;
                }
                if (b == '\n') {
                    break;
                }
                if (b != '\r') {
                    line.write(b);
                }
            }
            return line.toString(StandardCharsets.ISO_8859_1);
        }

        byte[] readN(int n) throws IOException {
            byte[] buf = new byte[n];
            int off = 0;
            while (off < n) {
                int got = in.read(buf, off, n - off);
                if (got < 0) {
                    throw new IOException("eof after " + off + " of " + n);
                }
                raw.write(buf, off, got);
                off += got;
            }
            return buf;
        }

        byte[] readUntilClose(int timeoutMs) throws IOException {
            int old = socket.getSoTimeout();
            socket.setSoTimeout(timeoutMs);
            try {
                ByteArrayOutputStream body = new ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                for (;;) {
                    int got;
                    try {
                        got = in.read(buf);
                    } catch (SocketTimeoutException e) {
                        break;
                    }
                    if (got < 0) {
                        break;
                    }
                    raw.write(buf, 0, got);
                    body.write(buf, 0, got);
                    if (body.size() > 2_000_000) {
                        break;
                    }
                }
                return body.toByteArray();
            } finally {
                socket.setSoTimeout(old);
            }
        }

        private int read() throws IOException {
            int b = in.read();
            if (b >= 0) {
                raw.write(b);
            }
            return b;
        }
    }
}
