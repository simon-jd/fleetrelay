package dev.fleetrelay.gateway.connect;

import com.fasterxml.jackson.annotation.JsonProperty;
import com.fasterxml.jackson.annotation.JsonPropertyOrder;
import dev.fleetrelay.core.json.GoJson;
import dev.fleetrelay.core.model.Command;
import dev.fleetrelay.core.model.Device;
import dev.fleetrelay.core.model.DeviceSession;
import dev.fleetrelay.runtime.CanceledException;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.DeadlineExceededException;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import tools.jackson.core.JsonParser;
import tools.jackson.core.JsonToken;
import tools.jackson.databind.JsonNode;

/**
 * control-api calls. Non-2xx text is {@code control-api <status>: <body>}. A cancelled or expired {@link Ctx} is
 * reported as Go's {@code *url.Error}. The context listener disconnects the in-flight connection.
 */
public final class ControlClient implements AutoCloseable {

    private final CallbackPool callbacks;

    private final String base;
    private final String internalToken;
    private final String operatorToken;
    private final List<HttpURLConnection> inflight = new ArrayList<>();

    public ControlClient(String base, String internalToken, String operatorToken) {
        this(base, internalToken, operatorToken,
                Boolean.getBoolean("fleetrelay.gateway.callback-keepalive") ? new CallbackPool() : null);
    }

    ControlClient(String base, String internalToken, String operatorToken, CallbackPool callbacks) {
        this.callbacks = callbacks;
        this.base = base;
        this.internalToken = internalToken;
        this.operatorToken = operatorToken;
    }

    @Override
    public void close() {
        if (callbacks != null) {
            callbacks.close();
        }
    }

    public DeviceSession openSession(Ctx ctx, Device device, String gatewayId) {
        return post(ctx, "/v1/sessions", new SessionBody(device, gatewayId), DeviceSession.class, false);
    }

    public void markDispatched(Ctx ctx, String commandId, String deviceId, String gatewayId, long generation) {
        post(ctx, "/v1/commands/" + commandId + "/dispatched",
                new DispatchedBody(deviceId, gatewayId, generation), null, true);
    }

    public void ack(Ctx ctx, String commandId, AckBody body) {
        post(ctx, "/v1/commands/" + commandId + "/ack", body, null, true);
    }

    /**
     * {@code g.get} of the command for retirement ({@code main.go:284-285}). A 2xx body is the first JSON value, read
     * with no size cap, the same way {@code g.do} uses {@code json.Decoder} ({@code main.go:231-232}).
     */
    public Command getCommand(Ctx ctx, String commandId) {
        return get(ctx, "/v1/commands/" + commandId, Command.class, "Bearer " + operatorToken, false, true);
    }

    /**
     * Console {@code g.post}: the exact body bytes (the {@code withDevice} output), the internal token, and the actor
     * headers (main.go:429-431). Unbounded, like {@code http.DefaultClient}.
     */
    public <T> T postRaw(Ctx ctx, String path, byte[] body, String actorId, String actorRole, Class<T> type) {
        Map<String, String> headers = new LinkedHashMap<>();
        headers.put("X-FleetRelay-Actor-ID", actorId);
        headers.put("X-FleetRelay-Actor-Role", actorRole);
        return post(ctx, path, body, type, false, headers, true);
    }

    /** Console {@code g.get} with {@code Authorization: Bearer <token>} (main.go:406-407, 326-327). Unbounded. */
    public <T> T getAs(Ctx ctx, String path, String bearerToken, Class<T> type) {
        return get(ctx, path, type, "Bearer " + bearerToken, false, true);
    }

    /**
     * One JSON value. A {@code null} token is success and returns null. Trailing bytes are ignored. Anything else
     * that is not an object throws.
     */
    public Map<String, Object> getReady(Ctx ctx) {
        return get(ctx, "/readyz", null, null, false);
    }

    private <T> T post(Ctx ctx, String path, Object body, Class<T> type, boolean bounded) {
        return post(ctx, path, GoJson.write(body).getBytes(StandardCharsets.UTF_8), type, bounded, Map.of(), false);
    }

    private <T> T post(Ctx ctx, String path, byte[] bytes, Class<T> type, boolean bounded,
            Map<String, String> headers, boolean goDecoder) {
        String url = base + path;
        if (bounded && callbacks != null) {
            Ctx deadline = ctx.withTimeout(java.time.Duration.ofSeconds(3));
            try {
                callbacks.post(deadline, url, internalToken, bytes);
                return null;
            } catch (RuntimeException failure) {
                throw describe(deadline, "Post", url, failure);
            } finally {
                deadline.cancel();
            }
        }
        try {
            return ctx.call(() -> exchange(ctx, "POST", url, bytes, type, null, bounded, headers, goDecoder));
        } catch (ControlCallException failure) {
            throw failure;
        } catch (DeadlineExceededException failure) {
            throw new ControlCallException("Post \"" + url + "\": context deadline exceeded");
        } catch (CanceledException failure) {
            throw new ControlCallException("Post \"" + url + "\": context canceled");
        } catch (RuntimeException failure) {
            throw describe(ctx, "Post", url, failure);
        }
    }

    @SuppressWarnings("unchecked")
    private <T> T get(Ctx ctx, String path, Class<T> type, String authorization, boolean bounded) {
        return get(ctx, path, type, authorization, bounded, false);
    }

    private <T> T get(Ctx ctx, String path, Class<T> type, String authorization, boolean bounded,
            boolean goDecoder) {
        String url = base + path;
        try {
            return ctx.call(() -> exchange(ctx, "GET", url, null, type, authorization, bounded, Map.of(), goDecoder));
        } catch (ControlCallException failure) {
            throw failure;
        } catch (DeadlineExceededException failure) {
            throw new ControlCallException("Get \"" + url + "\": context deadline exceeded");
        } catch (CanceledException failure) {
            throw new ControlCallException("Get \"" + url + "\": context canceled");
        } catch (RuntimeException failure) {
            throw describe(ctx, "Get", url, failure);
        }
    }

    @SuppressWarnings("unchecked")
    private <T> T exchange(Ctx ctx, String method, String url, byte[] body, Class<T> type, String authorization,
            boolean bounded, Map<String, String> headers, boolean goDecoder) throws IOException {
        // The disconnect listener lives on this child. Cancelling it in finally drops the listener.
        // A parent cancel cancels the child. Ctx.background() never finishes, so the listener must not sit there.
        Ctx bound = ctx.withCancel();
        try {
            return exchangeBound(bound, ctx, method, url, body, type, authorization, bounded, headers, goDecoder);
        } finally {
            bound.cancel();
        }
    }

    @SuppressWarnings("unchecked")
    private <T> T exchangeBound(Ctx bound, Ctx ctx, String method, String url, byte[] body, Class<T> type,
            String authorization, boolean bounded, Map<String, String> headers, boolean goDecoder)
            throws IOException {
        if (ctx.err() == Ctx.DEADLINE_EXCEEDED) {
            throw new ControlCallException(method.equals("POST")
                    ? "Post \"" + url + "\": context deadline exceeded"
                    : "Get \"" + url + "\": context deadline exceeded");
        }
        if (ctx.err() != null) {
            throw new ControlCallException(method.equals("POST")
                    ? "Post \"" + url + "\": context canceled"
                    : "Get \"" + url + "\": context canceled");
        }
        HttpURLConnection connection = (HttpURLConnection) URI.create(url).toURL().openConnection();
        connection.setRequestMethod(method);
        connection.setInstanceFollowRedirects(false);
        connection.setRequestProperty("Connection", "close");
        if (bounded) {
            connection.setConnectTimeout(3000);
            connection.setReadTimeout(3000);
        }
        if (authorization != null) {
            connection.setRequestProperty("Authorization", authorization);
        }
        if (body != null) {
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setRequestProperty("X-FleetRelay-Internal-Token", internalToken);
            for (Map.Entry<String, String> header : headers.entrySet()) {
                connection.setRequestProperty(header.getKey(), header.getValue());
            }
            connection.setFixedLengthStreamingMode(body.length);
        }
        track(bound, connection);
        try {
            if (body != null) {
                connection.getOutputStream().write(body);
                connection.getOutputStream().flush();
            }
            int code = connection.getResponseCode();
            String reason = connection.getResponseMessage();
            if (reason == null) {
                reason = "";
            }
            if (code / 100 != 2) {
                String text = trimSpace(readLimited(connection.getErrorStream(), 4096));
                throw new ControlCallException("control-api " + code + " " + reason + ": " + text);
            }
            if (type == null && !"ready".equals(url)) {
                if (url.endsWith("/readyz")) {
                    return (T) readReady(readLimited(connection.getInputStream(), 1 << 20));
                }
                return null;
            }
            if (url.endsWith("/readyz")) {
                return (T) readReady(readLimited(connection.getInputStream(), 1 << 20));
            }
            if (type == null) {
                return null;
            }
            if (goDecoder) {
                return decodeFirstValue(connection.getInputStream(), type);
            }
            String text = readLimited(connection.getInputStream(), 1 << 20);
            return GoJson.read(text, type);
        } catch (IOException io) {
            if (ctx.err() == Ctx.DEADLINE_EXCEEDED) {
                throw new ControlCallException((method.equals("POST") ? "Post \"" : "Get \"") + url
                        + "\": context deadline exceeded");
            }
            if (ctx.err() != null) {
                throw new ControlCallException((method.equals("POST") ? "Post \"" : "Get \"") + url
                        + "\": context canceled");
            }
            throw io;
        } finally {
            untrack(connection);
            connection.disconnect();
        }
    }

    private void track(Ctx ctx, HttpURLConnection connection) {
        synchronized (inflight) {
            inflight.add(connection);
        }
        ctx.addListener(() -> connection.disconnect());
    }

    private void untrack(HttpURLConnection connection) {
        synchronized (inflight) {
            inflight.remove(connection);
        }
    }

    private static Map<String, Object> readReady(String body) throws IOException {
        if (body == null || body.isBlank()) {
            throw new IOException("empty readyz body");
        }
        try (JsonParser parser = GoJson.mapper().createParser(body)) {
            JsonToken token = parser.nextToken();
            if (token == JsonToken.VALUE_NULL) {
                return null;
            }
            if (token != JsonToken.START_OBJECT) {
                throw new IOException("readyz JSON is not an object");
            }
            JsonNode node = GoJson.mapper().readTree(parser);
            Map<String, Object> map = new LinkedHashMap<>();
            if (node != null && node.isObject()) {
                node.properties().forEach(entry -> map.put(entry.getKey(), entry.getValue().toString()));
            }
            return map;
        }
    }

    private static ControlCallException describe(Ctx ctx, String op, String url, RuntimeException failure) {
        if (failure instanceof ControlCallException control) {
            return control;
        }
        if (ctx.err() == Ctx.DEADLINE_EXCEEDED || failure instanceof DeadlineExceededException) {
            return new ControlCallException(op + " \"" + url + "\": context deadline exceeded");
        }
        if (ctx.err() != null || failure instanceof CanceledException) {
            return new ControlCallException(op + " \"" + url + "\": context canceled");
        }
        String message = failure.getMessage();
        if (message == null || message.isBlank()) {
            message = failure.toString();
        }
        return new ControlCallException(op + " \"" + url + "\": " + message);
    }

    /**
     * {@code json.NewDecoder(resp.Body).Decode(out)}: the first JSON value of the body, read from the stream up to
     * its last byte and no further, with no size cap. Invalid UTF-8 inside strings becomes U+FFFD and a leading BOM
     * is an error, as in Go. An empty body throws {@link dev.fleetrelay.gateway.ws.GoBody.Failure} with message
     * {@code EOF}, so the frame text is {@code Post "<url>": EOF} (Go: {@code EOF}). A JSON {@code null} returns null
     * (the caller maps it to Go's zero value).
     */
    static <T> T decodeFirstValue(InputStream input, Class<T> type) throws IOException {
        return GoJson.read(dev.fleetrelay.gateway.ws.GoBody.firstValue(input), type);
    }

    private static String readLimited(InputStream input, int max) throws IOException {
        if (input == null) {
            return "";
        }
        byte[] buffer = input.readNBytes(max + 1);
        int n = Math.min(buffer.length, max);
        return new String(buffer, 0, n, StandardCharsets.UTF_8);
    }

    static String trimSpace(String value) {
        int start = 0;
        int end = value.length();
        while (start < end && isGoSpace(value.charAt(start))) {
            start++;
        }
        while (end > start && isGoSpace(value.charAt(end - 1))) {
            end--;
        }
        return value.substring(start, end);
    }

    private static boolean isGoSpace(char c) {
        return c == ' ' || c == '\n' || c == '\r' || c == '\t' || c == '\f' || c == '\u000b' || c == '\u0085'
                || c == '\u00a0';
    }

    public static final class ControlCallException extends RuntimeException {
        public ControlCallException(String message) {
            super(message);
        }
    }

    @JsonPropertyOrder({"device", "gateway_id"})
    public record SessionBody(@JsonProperty("device") Device device, @JsonProperty("gateway_id") String gatewayId) {}

    @JsonPropertyOrder({"device_id", "gateway_id", "session_generation"})
    public record DispatchedBody(
            @JsonProperty("device_id") String deviceId,
            @JsonProperty("gateway_id") String gatewayId,
            @JsonProperty("session_generation") long sessionGeneration) {}

    @JsonPropertyOrder({
        "detail", "device_id", "device_sequence", "gateway_id", "lease_epoch", "result", "session_generation"
    })
    public record AckBody(
            @JsonProperty("detail") String detail,
            @JsonProperty("device_id") String deviceId,
            @JsonProperty("device_sequence") long deviceSequence,
            @JsonProperty("gateway_id") String gatewayId,
            @JsonProperty("lease_epoch") long leaseEpoch,
            @JsonProperty("result") String result,
            @JsonProperty("session_generation") long sessionGeneration) {}
}
