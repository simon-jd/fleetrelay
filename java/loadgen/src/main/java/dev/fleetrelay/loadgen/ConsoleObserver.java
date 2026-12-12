package dev.fleetrelay.loadgen;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.WebSocket;
import java.time.Instant;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.TimeUnit;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

/**
 * One operator console on a gateway's {@code /ws}. It authenticates and sends {@code command.request} frames. After
 * each accepted command the gateway polls control-api for that command's status until it is terminal, which is the
 * load this class exists to produce.
 */
final class ConsoleObserver implements WebSocket.Listener, AutoCloseable {

    interface Events {
        /** One {@code command.status} frame. */
        void status(String key, String status, Instant at);

        void error(String kind);
    }

    private static final JsonMapper MAPPER = JsonMapper.builder().build();
    private static final long TIMEOUT_SECONDS = 30;

    private final String deviceId;
    private final Events events;
    private final StringBuilder partial = new StringBuilder();
    private final CompletableFuture<Void> authenticated = new CompletableFuture<>();
    private WebSocket socket;
    private volatile boolean closing;

    ConsoleObserver(String deviceId, Events events) {
        this.deviceId = deviceId;
        this.events = events;
    }

    void open(HttpClient client, String address, String token) throws Exception {
        // The gateway accepts an Origin with its own host, as a console served from the same address has.
        socket = client.newWebSocketBuilder().header("Origin", "http://" + address)
                .buildAsync(URI.create("ws://" + address + "/ws"), this).get(TIMEOUT_SECONDS, TimeUnit.SECONDS);
        ObjectNode payload = MAPPER.createObjectNode();
        payload.put("token", token);
        send("authenticate", payload);
        authenticated.get(TIMEOUT_SECONDS, TimeUnit.SECONDS);
    }

    /** The same command body as {@link ControlClient#submit}. */
    void request(String key, String leaseId) {
        ObjectNode payload = MAPPER.createObjectNode();
        payload.put("lease_id", leaseId);
        payload.put("idempotency_key", key);
        payload.put("command_type", "PAUSE_TASK");
        payload.put("delivery_policy", "REQUIRE_ONLINE");
        payload.put("expires_at", Instant.now().plusSeconds(120).toString());
        payload.putObject("payload").put("fixture", "docker-lab");
        try {
            send("command.request", payload);
        } catch (RuntimeException e) {
            events.error("console_send");
        }
    }

    /** A WebSocket allows one outstanding send, so senders take turns. */
    private synchronized void send(String type, ObjectNode payload) {
        ObjectNode frame = MAPPER.createObjectNode();
        frame.put("schema_version", 1);
        frame.put("message_id", UUID.randomUUID().toString());
        frame.put("sent_at", Instant.now().toString());
        frame.put("type", type);
        frame.put("device_id", deviceId);
        frame.set("payload", payload);
        socket.sendText(frame.toString(), true).orTimeout(TIMEOUT_SECONDS, TimeUnit.SECONDS).join();
    }

    @Override
    public CompletionStage<?> onText(WebSocket ws, CharSequence data, boolean last) {
        partial.append(data);
        if (last) {
            Instant at = Instant.now();
            String text = partial.toString();
            partial.setLength(0);
            try {
                frame(MAPPER.readTree(text), at);
            } catch (RuntimeException e) {
                events.error("bad_frame");
            }
        }
        ws.request(1);
        return null;
    }

    private void frame(JsonNode frame, Instant at) {
        JsonNode payload = frame.path("payload");
        switch (frame.path("type").asString("")) {
            case "authenticated" -> authenticated.complete(null);
            case "command.status" ->
                    events.status(payload.path("idempotency_key").asString(""), payload.path("status").asString(""), at);
            case "error" -> {
                events.error("console_error");
                authenticated.completeExceptionally(new IllegalStateException("console refused"));
            }
            default -> { }
        }
    }

    @Override
    public void onError(WebSocket ws, Throwable failure) {
        if (!closing) {
            events.error("console_socket");
        }
    }

    @Override
    public CompletionStage<?> onClose(WebSocket ws, int code, String reason) {
        if (!closing) {
            events.error("close_" + code);
        }
        return null;
    }

    @Override
    public void close() {
        closing = true;
        if (socket != null) {
            try {
                socket.sendClose(WebSocket.NORMAL_CLOSURE, "").orTimeout(2, TimeUnit.SECONDS).join();
            } catch (RuntimeException e) {
                // The run is over; a socket that cannot close politely is aborted below.
            }
            socket.abort();
        }
    }
}
