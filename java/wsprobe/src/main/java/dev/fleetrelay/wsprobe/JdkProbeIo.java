package dev.fleetrelay.wsprobe;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.WebSocket;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;

/**
 * JDK {@link HttpClient} WebSocket. {@link #close()} aborts the socket and does not send a close frame,
 * matching {@code Conn.CloseNow}. A close the server already sent is echoed first: {@code coder/websocket}
 * writes that frame before {@code Read} returns. The JDK client refuses some status codes, so those echoes
 * are not written.
 */
final class JdkProbeIo implements ProbeIo, WebSocket.Listener {

    /** Matches {@code coder/websocket}'s close write timeout. The probe thread waits in {@code receiveText}. */
    private static final long CLOSE_ECHO_TIMEOUT_SECONDS = 5;

    /** {@code read limited at %d bytes} with the internal limit {@code defaultReadLimit+1}. */
    static final String TOO_BIG_REASON = "read limited at 32769 bytes";

    /** Messages already accepted. A full queue fails the probe instead of dropping a later close. */
    static final int INBOUND_CAPACITY = 256;

    private final ArrayBlockingQueue<Object> inbound;
    private final StringBuilder text = new StringBuilder();
    private final StringBuilder binary = new StringBuilder();
    private int textBytes;
    private int binaryBytes;
    private volatile ProbeFailure overflow;
    private boolean stopped;
    private HttpClient client;
    private WebSocket ws;

    JdkProbeIo() {
        this(INBOUND_CAPACITY);
    }

    JdkProbeIo(int capacity) {
        inbound = new ArrayBlockingQueue<>(capacity);
    }

    @Override
    public void connect(URI uri, String origin, Duration remaining) throws IOException, InterruptedException, TimeoutException {
        requirePositive(remaining);
        client = HttpClient.newBuilder().connectTimeout(remaining).build();
        try {
            ws = client.newWebSocketBuilder()
                    .connectTimeout(remaining)
                    .header("Origin", origin)
                    .buildAsync(uri, this)
                    .get(remaining.toNanos(), TimeUnit.NANOSECONDS);
        } catch (TimeoutException e) {
            throw e;
        } catch (ExecutionException e) {
            throw io(e);
        }
    }

    @Override
    public void sendText(String text, Duration remaining) throws IOException, InterruptedException, TimeoutException {
        requirePositive(remaining);
        try {
            ws.sendText(text, true).get(remaining.toNanos(), TimeUnit.NANOSECONDS);
        } catch (TimeoutException e) {
            throw e;
        } catch (ExecutionException e) {
            throw io(e);
        }
    }

    @Override
    public String receiveText(Duration remaining) throws IOException, InterruptedException, TimeoutException {
        requirePositive(remaining);
        long deadline = System.nanoTime() + remaining.toNanos();
        while (true) {
            Object item = inbound.poll();
            if (item != null) {
                return unwrap(item);
            }
            ProbeFailure failed = overflow;
            if (failed != null) {
                throw failed;
            }
            long left = deadline - System.nanoTime();
            if (left <= 0) {
                throw new TimeoutException("context deadline exceeded");
            }
            // Recheck a failed offer promptly. poll returns as soon as a message arrives.
            item = inbound.poll(Math.min(left, 50_000_000L), TimeUnit.NANOSECONDS);
            if (item != null) {
                return unwrap(item);
            }
        }
    }

    private static String unwrap(Object item) throws IOException {
        if (item instanceof String message) {
            return message;
        }
        if (item instanceof PeerClose close) {
            throw close;
        }
        if (item instanceof ProbeFailure failure) {
            throw failure;
        }
        if (item instanceof Throwable failure) {
            String message = failure.getMessage();
            throw new IOException(message == null || message.isEmpty() ? failure.toString() : message, failure);
        }
        throw new IOException("unexpected inbound " + item.getClass().getName());
    }

    @Override
    public void close() {
        WebSocket current = ws;
        ws = null;
        if (current != null) {
            try {
                current.abort();
            } catch (RuntimeException ignored) {
                // abort is best-effort; CloseNow also ignores a second close
            }
        }
        HttpClient http = client;
        client = null;
        if (http != null) {
            try {
                http.close();
            } catch (RuntimeException ignored) {
                // a shutdown error must not replace the probe's exit
            }
        }
    }

    @Override
    public void onOpen(WebSocket webSocket) {
        webSocket.request(1);
    }

    @Override
    public CompletionStage<?> onText(WebSocket webSocket, CharSequence data, boolean last) {
        if (stopped) {
            return null;
        }
        int incoming = utf8Length(data);
        if (exceeds(textBytes, incoming)) {
            discardText();
            failTooBig(webSocket);
            return null;
        }
        textBytes += incoming;
        text.append(data);
        if (last) {
            String message = text.toString();
            discardText();
            if (!offerItem(message)) {
                stop(webSocket);
                return null;
            }
        }
        webSocket.request(1);
        return null;
    }

    @Override
    public CompletionStage<?> onBinary(WebSocket webSocket, ByteBuffer data, boolean last) {
        if (stopped) {
            data.position(data.limit());
            return null;
        }
        int incoming = data.remaining();
        if (exceeds(binaryBytes, incoming)) {
            data.position(data.limit());
            discardBinary();
            failTooBig(webSocket);
            return null;
        }
        byte[] chunk = new byte[incoming];
        data.get(chunk);
        binaryBytes += incoming;
        binary.append(new String(chunk, StandardCharsets.UTF_8));
        if (last) {
            String message = binary.toString();
            discardBinary();
            if (!offerItem(message)) {
                stop(webSocket);
                return null;
            }
        }
        webSocket.request(1);
        return null;
    }

    @Override
    public CompletionStage<?> onClose(WebSocket webSocket, int statusCode, String reason) {
        if (stopped) {
            return null;
        }
        stopped = true;
        String why = reason == null ? "" : reason;
        // The returned stage stays incomplete until the echo has been written and the socket aborted.
        // WebSocketImpl.processClose otherwise sends its own close (same code, empty reason) as soon as
        // onClose returns, and that second frame would not match coder/websocket.
        return echoClose(webSocket, statusCode, why, new PeerClose(closeLine(statusCode, why)));
    }

    @Override
    public void onError(WebSocket webSocket, Throwable error) {
        if (stopped) {
            return;
        }
        if (!offerItem(error)) {
            stop(webSocket);
        }
    }

    /** UTF-8 size of {@code data}. Stops once the read limit is exceeded. */
    static int utf8Length(CharSequence data) {
        int n = 0;
        for (int i = 0; i < data.length(); ) {
            char c = data.charAt(i);
            int add;
            if (c < 0x80) {
                add = 1;
                i++;
            } else if (c < 0x800) {
                add = 2;
                i++;
            } else if (Character.isHighSurrogate(c) && i + 1 < data.length() && Character.isLowSurrogate(data.charAt(i + 1))) {
                add = 4;
                i += 2;
            } else if (Character.isSurrogate(c)) {
                add = 1;
                i++;
            } else {
                add = 3;
                i++;
            }
            if (n > WsProbe.READ_LIMIT - add) {
                return WsProbe.READ_LIMIT + 1;
            }
            n += add;
        }
        return n;
    }

    static boolean exceeds(int used, int incoming) {
        return incoming < 0 || used > WsProbe.READ_LIMIT || incoming > WsProbe.READ_LIMIT - used;
    }

    private void failTooBig(WebSocket webSocket) {
        stopped = true;
        // 1009 is not legal for a JDK client sendClose. The failed future writes nothing; the difference
        // is the too-big row next to ALLOWED_STDERR. A JDK that accepts the code writes the same payload Go does.
        echoClose(webSocket, 1009, TOO_BIG_REASON, new ProbeFailure("websocket: message too big"));
    }

    /**
     * Queue {@code item} only after {@code sendClose} finishes, so {@code WsProbe}'s {@code abort} cannot
     * run first. The listener thread is not blocked. A refused status code completes the future with
     * {@link IllegalArgumentException} and no frame is written.
     */
    private CompletionStage<?> echoClose(WebSocket webSocket, int statusCode, String reason, Object item) {
        CompletableFuture<Void> gate = new CompletableFuture<>();
        CompletableFuture<?> sent;
        try {
            sent = webSocket.sendClose(statusCode, reason);
        } catch (RuntimeException refused) {
            finishEcho(webSocket, item, gate);
            return gate;
        }
        sent.orTimeout(CLOSE_ECHO_TIMEOUT_SECONDS, TimeUnit.SECONDS)
                .whenComplete((ok, err) -> finishEcho(webSocket, item, gate));
        return gate;
    }

    private void finishEcho(WebSocket webSocket, Object item, CompletableFuture<Void> gate) {
        offerItem(item);
        abortSocket(webSocket);
        gate.complete(null);
    }

    private void stop(WebSocket webSocket) {
        stopped = true;
        abortSocket(webSocket);
    }

    private void abortSocket(WebSocket webSocket) {
        try {
            if (webSocket != null) {
                webSocket.abort();
            }
        } catch (RuntimeException ignored) {
            // abort is best-effort
        }
    }

    /** False when the queue is full. The probe then fails and the caller must not request another frame. */
    private boolean offerItem(Object item) {
        if (overflow != null) {
            return false;
        }
        if (inbound.offer(item)) {
            return true;
        }
        overflow = new ProbeFailure("websocket: inbound queue full");
        return false;
    }

    private void discardText() {
        text.setLength(0);
        textBytes = 0;
    }

    private void discardBinary() {
        binary.setLength(0);
        binaryBytes = 0;
    }

    /** Same words as {@code coder/websocket.CloseError.Error}, plus the status name from its stringer. */
    static String closeLine(int statusCode, String reason) {
        return "received close frame: status = " + statusName(statusCode) + " and reason = \"" + (reason == null ? "" : reason) + "\"";
    }

    static String statusName(int code) {
        return switch (code) {
            case 1000 -> "StatusNormalClosure";
            case 1001 -> "StatusGoingAway";
            case 1002 -> "StatusProtocolError";
            case 1003 -> "StatusUnsupportedData";
            case 1005 -> "StatusNoStatusRcvd";
            case 1006 -> "StatusAbnormalClosure";
            case 1007 -> "StatusInvalidFramePayloadData";
            case 1008 -> "StatusPolicyViolation";
            case 1009 -> "StatusMessageTooBig";
            case 1010 -> "StatusMandatoryExtension";
            case 1011 -> "StatusInternalError";
            case 1012 -> "StatusServiceRestart";
            case 1013 -> "StatusTryAgainLater";
            case 1014 -> "StatusBadGateway";
            case 1015 -> "StatusTLSHandshake";
            default -> "StatusCode(" + code + ")";
        };
    }

    private static void requirePositive(Duration remaining) throws TimeoutException {
        if (remaining == null || remaining.isZero() || remaining.isNegative()) {
            throw new TimeoutException("context deadline exceeded");
        }
    }

    private static IOException io(ExecutionException e) {
        Throwable cause = e.getCause() == null ? e : e.getCause();
        if (cause instanceof IOException io) {
            return io;
        }
        String message = cause.getMessage();
        return new IOException(message == null || message.isEmpty() ? cause.toString() : message, cause);
    }
}
