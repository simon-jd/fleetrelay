package dev.fleetrelay.gateway.support;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.ServerSocket;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

/** Raw HTTP/1.1 control-api stub on {@code 127.0.0.1:0}. One request per connection. */
public final class HttpStub implements AutoCloseable {

    public volatile int sessionStatus = 201;
    public volatile String sessionReason = "Created";
    public volatile String sessionErrorBody = "nope\n";
    public volatile String fixedSessionId;
    public volatile Long fixedGeneration;
    public volatile int dispatchedStatus = 200;
    public volatile String dispatchedReason = "OK";
    public volatile String dispatchedBody = "";
    public volatile int ackStatus = 200;
    public volatile String ackReason = "OK";
    public volatile String ackBody = "";
    public volatile long ackDelayMs;
    public volatile boolean ackWatchEof;
    public volatile long ackEofNanos = -1;
    /** When a watched {@code POST /ack} reached the stub, before its delay starts. */
    public volatile long ackReceivedNanos = -1;
    public volatile int commandStatusCode = 200;
    public volatile String commandBodyOverride;
    public volatile String commandStatus = "PENDING_TRANSPORT";
    public volatile int readyzStatus = 200;
    public volatile String readyzBody = "null {}";

    private final AtomicLong sessions = new AtomicLong();
    private final List<Hit> hits = new ArrayList<>();
    private final List<ConsoleHit> consoleHits = new ArrayList<>();
    /** Console routes (P2-7). Consulted first; null falls through to the device-path routes. */
    public volatile java.util.function.Function<ConsoleRequest, ConsoleResponse> console;
    /** Held console responses whose client closed the connection first. */
    public final java.util.concurrent.atomic.AtomicInteger consoleHeldEof = new java.util.concurrent.atomic.AtomicInteger();
    private ServerSocket listen;
    private Thread accept;
    private volatile boolean closed;

    public int port() {
        return listen.getLocalPort();
    }

    public void start() throws IOException {
        listen = new ServerSocket(0, 50, java.net.InetAddress.getByName("127.0.0.1"));
        accept = Thread.ofVirtual().name("http-stub").start(this::loop);
    }

    public void reset() {
        sessionStatus = 201;
        sessionReason = "Created";
        sessionErrorBody = "nope\n";
        fixedSessionId = null;
        fixedGeneration = null;
        dispatchedStatus = 200;
        dispatchedReason = "OK";
        dispatchedBody = "";
        ackStatus = 200;
        ackReason = "OK";
        ackBody = "";
        ackDelayMs = 0;
        ackWatchEof = false;
        ackEofNanos = -1;
        ackReceivedNanos = -1;
        commandStatusCode = 200;
        commandBodyOverride = null;
        commandStatus = "PENDING_TRANSPORT";
        readyzStatus = 200;
        readyzBody = "null {}";
        console = null;
        synchronized (hits) {
            hits.clear();
            consoleHits.clear();
        }
    }

    /** Requests seen by {@link #console}, with their headers (lower-case names). */
    public List<ConsoleHit> consoleHits() {
        synchronized (hits) {
            return List.copyOf(consoleHits);
        }
    }

    public List<Hit> hits() {
        synchronized (hits) {
            return List.copyOf(hits);
        }
    }

    public long dispatchedCount(String commandId) {
        String suffix = "/v1/commands/" + commandId + "/dispatched";
        synchronized (hits) {
            return hits.stream().filter(hit -> hit.status / 100 == 2 && suffix.equals(hit.path)).count();
        }
    }

    private void loop() {
        while (!closed) {
            Socket socket;
            try {
                socket = listen.accept();
            } catch (IOException closedSocket) {
                return;
            }
            Thread.ofVirtual().start(() -> serve(socket));
        }
    }

    private void serve(Socket socket) {
        try (socket) {
            socket.setSoTimeout(5000);
            InputStream in = socket.getInputStream();
            byte[] raw = readHttp(in);
            if (raw == null) {
                return;
            }
            String head = new String(raw, StandardCharsets.ISO_8859_1);
            int split = head.indexOf("\r\n\r\n");
            String headers = split < 0 ? head : head.substring(0, split);
            String body = split < 0 ? "" : head.substring(split + 4);
            String line = headers.split("\r\n", 2)[0];
            String[] parts = line.split(" ");
            String method = parts.length > 0 ? parts[0] : "";
            String path = parts.length > 1 ? parts[1] : "";
            int q = path.indexOf('?');
            if (q >= 0) {
                path = path.substring(0, q);
            }
            CallbackObserver observer = callbacks;
            if (observer != null && path.startsWith("/v1/commands/") && path.endsWith("/ack")) {
                serveCallbacks(socket, raw, observer);
                return;
            }
            if (path.endsWith("/ack") && (ackDelayMs > 0 || ackWatchEof)) {
                ackReceivedNanos = System.nanoTime();
                watchAck(socket, in);
            }
            java.util.function.Function<ConsoleRequest, ConsoleResponse> hook = console;
            if (hook != null) {
                java.util.Map<String, String> headerMap = new java.util.LinkedHashMap<>();
                for (String headerLine : headers.split("\r\n")) {
                    int colon = headerLine.indexOf(':');
                    if (colon > 0) {
                        headerMap.put(headerLine.substring(0, colon).trim().toLowerCase(java.util.Locale.ROOT),
                                headerLine.substring(colon + 1).trim());
                    }
                }
                byte[] bodyBytes = body.getBytes(StandardCharsets.ISO_8859_1);
                ConsoleRequest request = new ConsoleRequest(method, path, bodyBytes, headerMap);
                ConsoleResponse answer = hook.apply(request);
                if (answer != null) {
                    synchronized (hits) {
                        consoleHits.add(new ConsoleHit(request, System.nanoTime(), answer.status()));
                    }
                    if (answer.delayMs() > 0 && !holdOrEof(socket, in, answer.delayMs())) {
                        consoleHeldEof.incrementAndGet();
                        return;
                    }
                    if (answer.drop()) {
                        return;
                    }
                    OutputStream out = socket.getOutputStream();
                    byte[] payload = answer.body().getBytes(
                            answer.latin1() ? StandardCharsets.ISO_8859_1 : StandardCharsets.UTF_8);
                    String text = "HTTP/1.1 " + answer.status() + " " + answer.reason() + "\r\n"
                            + "Content-Length: " + (payload.length + answer.extraLength()) + "\r\n"
                            + "Connection: close\r\n\r\n";
                    out.write(text.getBytes(StandardCharsets.US_ASCII));
                    out.write(payload);
                    out.flush();
                    if (answer.holdAfterMs() > 0) {
                        try {
                            Thread.sleep(answer.holdAfterMs());
                        } catch (InterruptedException interrupted) {
                            Thread.currentThread().interrupt();
                        }
                    }
                    return;
                }
            }
            Response response = route(method, path, body);
            synchronized (hits) {
                hits.add(new Hit(method, path, body, System.nanoTime(), response.status));
            }
            OutputStream out = socket.getOutputStream();
            byte[] payload = response.body.getBytes(StandardCharsets.UTF_8);
            String text = "HTTP/1.1 " + response.status + " " + response.reason + "\r\n"
                    + "Content-Length: " + payload.length + "\r\n"
                    + "Connection: close\r\n\r\n";
            out.write(text.getBytes(StandardCharsets.US_ASCII));
            out.write(payload);
            out.flush();
        } catch (IOException ignored) {
            // The client disconnects on cancel.
        }
    }

    @FunctionalInterface
    public interface CallbackObserver {
        void received(String path, Socket peer) throws IOException;
    }

    /** Optional persistent callback endpoint used by the child gateway's thread inventory. */
    public volatile CallbackObserver callbacks;

    private void serveCallbacks(Socket peer, byte[] raw, CallbackObserver observer) throws IOException {
        while (raw != null) {
            String wire = new String(raw, StandardCharsets.ISO_8859_1);
            int head = wire.indexOf("\r\n\r\n");
            if (head < 0 || contentLength(wire.substring(0, head)) <= 0
                    || raw.length - head - 4 != contentLength(wire.substring(0, head))) {
                throw new IOException("incomplete callback");
            }
            String[] line = wire.substring(0, wire.indexOf("\r\n")).split(" ");
            if (line.length != 3 || !line[0].equals("POST") || !line[1].endsWith("/ack")) {
                throw new IOException("unexpected callback request");
            }
            observer.received(line[1], peer);
            peer.getOutputStream().write("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
                    .getBytes(StandardCharsets.US_ASCII));
            peer.getOutputStream().flush();
            raw = readHttp(peer.getInputStream());
        }
    }

    private void watchAck(Socket socket, InputStream in) throws IOException {
        long deadline = System.nanoTime() + Math.max(ackDelayMs, 1) * 1_000_000L;
        socket.setSoTimeout(100);
        byte[] one = new byte[1];
        while (System.nanoTime() < deadline) {
            try {
                int n = in.read(one);
                if (n < 0) {
                    ackEofNanos = System.nanoTime();
                    return;
                }
            } catch (SocketTimeoutException ignored) {
                // Keep waiting until the delay or the client closes.
            }
        }
    }

    private Response route(String method, String path, String body) {
        if ("GET".equals(method) && "/readyz".equals(path)) {
            return new Response(readyzStatus, readyzStatus == 200 ? "OK" : "Internal Server Error", readyzBody);
        }
        if ("POST".equals(method) && "/v1/sessions".equals(path)) {
            if (sessionStatus / 100 != 2) {
                return new Response(sessionStatus, sessionReason, sessionErrorBody);
            }
            long n = sessions.incrementAndGet();
            String id = fixedSessionId == null ? "sess-" + n : fixedSessionId;
            long generation = fixedGeneration == null ? n : fixedGeneration;
            String json = "{\"session_id\":\"" + id + "\",\"device_id\":\"d\",\"gateway_id\":\"g\",\"session_generation\":"
                    + generation + ",\"started_at\":\"0001-01-01T00:00:00Z\"}";
            return new Response(sessionStatus, sessionReason, json);
        }
        if ("POST".equals(method) && path.endsWith("/dispatched")) {
            String reason = dispatchedStatus == 409 ? "Conflict" : dispatchedReason;
            String payload = dispatchedStatus / 100 == 2 ? dispatchedBody : dispatchedBody.isEmpty()
                    ? "{\"error\":\"stale device session\"}\n" : dispatchedBody;
            return new Response(dispatchedStatus, reason, payload);
        }
        if ("POST".equals(method) && path.endsWith("/ack")) {
            String reason = ackStatus == 409 ? "Conflict" : ackReason;
            String payload = ackStatus / 100 == 2 ? ackBody : ackBody.isEmpty()
                    ? "{\"error\":\"stale device session\"}\n" : ackBody;
            return new Response(ackStatus, reason, payload);
        }
        if ("GET".equals(method) && path.startsWith("/v1/commands/")) {
            if (commandStatusCode / 100 != 2) {
                return new Response(commandStatusCode, "Internal Server Error", "nope\n");
            }
            if (commandBodyOverride != null) {
                return new Response(commandStatusCode, "OK", commandBodyOverride);
            }
            String id = path.substring("/v1/commands/".length());
            return new Response(200, "OK", commandJson(id, commandStatus));
        }
        return new Response(404, "Not Found", "missing\n");
    }

    public static String commandJson(String id, String status) {
        return "{\"command_id\":\"" + id
                + "\",\"idempotency_key\":\"k\",\"operator_id\":\"op\",\"device_id\":\"vacuum-absent\","
                + "\"device_sequence\":1,\"lease_id\":\"lease\",\"lease_epoch\":1,\"command_type\":\"PAUSE_TASK\","
                + "\"payload\":{},\"delivery_policy\":\"REQUIRE_ONLINE\",\"expires_at\":\"0001-01-01T00:00:00Z\","
                + "\"status\":\"" + status + "\",\"created_at\":\"0001-01-01T00:00:00Z\","
                + "\"updated_at\":\"0001-01-01T00:00:00Z\"}";
    }

    private static byte[] readHttp(InputStream in) throws IOException {
        ByteArrayOutputStream raw = new ByteArrayOutputStream();
        int seen = 0;
        while (seen < 1_000_000) {
            int b = in.read();
            if (b < 0) {
                return raw.size() == 0 ? null : raw.toByteArray();
            }
            raw.write(b);
            seen++;
            byte[] all = raw.toByteArray();
            int header = indexOf(all, "\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
            if (header < 0) {
                continue;
            }
            int length = contentLength(new String(all, 0, header, StandardCharsets.ISO_8859_1));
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

    private static int contentLength(String headers) {
        for (String line : headers.split("\r\n")) {
            if (line.toLowerCase().startsWith("content-length:")) {
                return Integer.parseInt(line.substring(line.indexOf(':') + 1).trim());
            }
        }
        return 0;
    }

    private static int indexOf(byte[] data, byte[] needle) {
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
    }

    /** Waits {@code delayMs}, or less when the client closes; records the EOF time in the request. */
    private static boolean holdOrEof(Socket socket, InputStream in, long delayMs) throws IOException {
        long deadline = System.nanoTime() + delayMs * 1_000_000L;
        socket.setSoTimeout(50);
        byte[] one = new byte[1];
        while (System.nanoTime() < deadline) {
            try {
                if (in.read(one) < 0) {
                    return false;
                }
            } catch (SocketTimeoutException ignored) {
                // keep holding
            } catch (IOException reset) {
                return false;
            }
        }
        return true;
    }

    public record Hit(String method, String path, String body, long nano, int status) {}

    /** A console request. {@code body} is the exact bytes received. */
    public record ConsoleRequest(String method, String path, byte[] body, java.util.Map<String, String> headers) {
        public String bodyText() {
            return new String(body, StandardCharsets.UTF_8);
        }
    }

    /**
     * {@code delayMs} holds the response; {@code drop} closes without answering; {@code latin1} sends each body char
     * as one byte (raw invalid UTF-8); {@code extraLength} over-declares Content-Length and {@code holdAfterMs} keeps
     * the connection open after the body.
     */
    public record ConsoleResponse(int status, String reason, String body, long delayMs, boolean drop, boolean latin1,
            int extraLength, long holdAfterMs) {
        public ConsoleResponse(int status, String reason, String body, long delayMs, boolean drop) {
            this(status, reason, body, delayMs, drop, false, 0, 0);
        }

        public static ConsoleResponse ok(int status, String body) {
            return new ConsoleResponse(status, status == 201 ? "Created" : "OK", body, 0, false);
        }

        public static ConsoleResponse error(int status, String reason, String body) {
            return new ConsoleResponse(status, reason, body, 0, false);
        }
    }

    public record ConsoleHit(ConsoleRequest request, long nano, int status) {}

    private record Response(int status, String reason, String body) {}
}
