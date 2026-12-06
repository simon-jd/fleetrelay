package dev.fleetrelay.loadgen;

import java.io.IOException;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.Instant;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

/**
 * control-api REST. The command body matches {@code scripts/verify-docker-lab.py:114-116}
 * ({@code PAUSE_TASK}, {@code REQUIRE_ONLINE}, payload {@code fixture=docker-lab}).
 */
final class ControlClient {

    record Submitted(boolean ok, int status, String commandId) {}

    private final HttpClient http;
    private final String base;
    private final String token;
    private final Duration timeout;
    private final JsonMapper mapper = JsonMapper.builder().build();

    ControlClient(String base, String token, Duration timeout) {
        this.base = base;
        this.token = token;
        this.timeout = timeout;
        this.http = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build();
    }

    Submitted submit(String deviceId, String leaseId) {
        ObjectNode body = mapper.createObjectNode();
        body.put("device_id", deviceId);
        body.put("lease_id", leaseId);
        body.put("idempotency_key", UUID.randomUUID().toString());
        body.put("command_type", "PAUSE_TASK");
        body.put("delivery_policy", "REQUIRE_ONLINE");
        body.put("expires_at", Instant.now().plusSeconds(120).toString());
        body.putObject("payload").put("fixture", "docker-lab");
        HttpResult result = post("/v1/commands", body.toString());
        if (!result.ok()) {
            return new Submitted(false, result.status(), null);
        }
        String id = text(result.body(), "command_id");
        if (id == null || id.isEmpty()) {
            return new Submitted(false, result.status(), null);
        }
        return new Submitted(true, result.status(), id);
    }

    String acquireLease(String deviceId) {
        ObjectNode body = mapper.createObjectNode();
        body.put("device_id", deviceId);
        HttpResult result = post("/v1/leases/acquire", body.toString());
        if (!result.ok()) {
            throw new RequestFailed("lease acquire failed: HTTP " + result.status(), result.status());
        }
        String id = text(result.body(), "lease_id");
        if (id == null || id.isEmpty()) {
            throw new IllegalStateException("lease acquire returned no lease_id");
        }
        return id;
    }

    /** GET {@code /v1/commands/{id}}. Returns the status text, or null when the response is not 200. */
    String commandStatus(String commandId) {
        HttpResult result = get("/v1/commands/" + commandId);
        if (!result.ok()) {
            return null;
        }
        return text(result.body(), "status");
    }

    /**
     * Outcome of {@code GET /v1/commands/{id}}. {@code ok} only for a 2xx whose body carries a non-empty
     * {@code status}; {@code status} is the HTTP status, or -1 for an I/O failure; {@code commandStatus} is the
     * status text when {@code ok}.
     */
    record Read(boolean ok, int status, String commandStatus) {}

    /** GET {@code /v1/commands/{id}}, reporting the HTTP status (REST throughput's read-back). Never throws. */
    Read readCommand(String commandId) {
        HttpResult result = get("/v1/commands/" + commandId);
        if (!result.ok()) {
            return new Read(false, result.status(), null);
        }
        String value;
        try {
            value = text(result.body(), "status");
        } catch (RuntimeException e) {
            value = null;
        }
        if (value == null) {
            return new Read(false, result.status(), null);
        }
        return new Read(true, result.status(), value);
    }

    /** A setup request that did not succeed. {@code status} is the HTTP status, or -1 for an I/O failure. */
    static final class RequestFailed extends IllegalStateException {
        final int status;

        RequestFailed(String message, int status) {
            super(message);
            this.status = status;
        }

        /** An I/O failure or a 5xx is worth one more try; a 4xx is the service's answer. */
        boolean transientFailure() {
            return status < 0 || status >= 500;
        }
    }

    boolean allOnline(Set<String> deviceIds) {
        return allOnline(deviceIds, timeout);
    }

    /** {@code GET /v1/devices} lists every device with a presence read each, so a large fleet gets a longer limit. */
    boolean allOnline(Set<String> deviceIds, Duration listTimeout) {
        HttpResult result = get("/v1/devices", listTimeout);
        if (!result.ok() || result.body() == null) {
            return false;
        }
        JsonNode root = mapper.readTree(result.body());
        JsonNode devices = root.get("devices");
        if (devices == null || !devices.isArray()) {
            return false;
        }
        Set<String> online = new HashSet<>();
        for (JsonNode device : devices) {
            if ("ONLINE".equals(text(device, "state"))) {
                String id = text(device, "device_id");
                if (id != null) {
                    online.add(id);
                }
            }
        }
        return online.containsAll(deviceIds);
    }

    private HttpResult post(String path, String json) {
        HttpRequest request = HttpRequest.newBuilder(URI.create(base + path))
                .timeout(timeout)
                .header("Authorization", "Bearer " + token)
                .header("Content-Type", "application/json")
                .POST(HttpRequest.BodyPublishers.ofString(json))
                .build();
        return send(request);
    }

    private HttpResult get(String path) {
        return get(path, timeout);
    }

    private HttpResult get(String path, Duration requestTimeout) {
        HttpRequest request = HttpRequest.newBuilder(URI.create(base + path))
                .timeout(requestTimeout)
                .header("Authorization", "Bearer " + token)
                .GET()
                .build();
        return send(request);
    }

    private HttpResult send(HttpRequest request) {
        try {
            HttpResponse<String> response = http.send(request, HttpResponse.BodyHandlers.ofString());
            boolean ok = response.statusCode() >= 200 && response.statusCode() < 300;
            return new HttpResult(ok, response.statusCode(), response.body());
        } catch (IOException e) {
            return new HttpResult(false, -1, null);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
            return new HttpResult(false, -1, null);
        }
    }

    private String text(String json, String field) {
        if (json == null || json.isBlank()) {
            return null;
        }
        return text(mapper.readTree(json), field);
    }

    private static String text(JsonNode node, String field) {
        if (node == null) {
            return null;
        }
        JsonNode value = node.get(field);
        if (value == null || value.isNull()) {
            return null;
        }
        String text = value.asString();
        return text == null || text.isEmpty() ? null : text;
    }

    private record HttpResult(boolean ok, int status, String body) {}
}
