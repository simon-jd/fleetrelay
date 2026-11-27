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
        synchronized (hits) {
            hits.clear();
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
            if (path.endsWith("/ack") && (ackDelayMs > 0 || ackWatchEof)) {
                ackReceivedNanos = System.nanoTime();
                watchAck(socket, in);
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

    public record Hit(String method, String path, String body, long nano, int status) {}

    private record Response(int status, String reason, String body) {}
}
