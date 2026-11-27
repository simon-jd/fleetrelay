package dev.fleetrelay.runtime;

import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

/** Stub bodies shared by the golden test and the Tomcat filter controller. */
final class RouteBodies {

    static final String CONTROL_OK = "{\"status\":\"ok\"}\n";
    static final String FORBIDDEN = "{\"error\":\"forbidden\"}\n";
    static final String GATEWAY_OK = "{\"status\":\"ok\"}";
    static final String GATEWAY_METRICS = "fleetrelay_up 1\n";
    static final String CONTROL_METRICS =
            "# HELP fleetrelay_up Process readiness.\n# TYPE fleetrelay_up gauge\nfleetrelay_up 1\n";
    static final String DISPATCHER_METRICS = "# HELP fleetrelay_up Dispatcher metrics endpoint is responding.\n"
            + "# TYPE fleetrelay_up gauge\n"
            + "fleetrelay_up 1\n"
            + "# HELP fleetrelay_outbox_pending Committed outbox rows not yet handled, including delayed retries.\n"
            + "# TYPE fleetrelay_outbox_pending gauge\n"
            + "fleetrelay_outbox_pending 0\n"
            + "# HELP fleetrelay_outbox_retry_waiting Unhandled outbox rows waiting for their next publication time.\n"
            + "# TYPE fleetrelay_outbox_retry_waiting gauge\n"
            + "fleetrelay_outbox_retry_waiting 0\n"
            + "# HELP outbox_oldest_unpublished_seconds Age of the oldest unhandled outbox row, including delayed retries.\n"
            + "# TYPE outbox_oldest_unpublished_seconds gauge\n"
            + "outbox_oldest_unpublished_seconds 0.000000\n";

    enum Service {
        CONTROL,
        GATEWAY,
        DISPATCHER
    }

    private RouteBodies() {}

    static void write(Service service, String pattern, HttpServletResponse response) throws IOException {
        switch (service) {
            case CONTROL -> writeControl(pattern, response);
            case GATEWAY -> writeGateway(pattern, response);
            case DISPATCHER -> writeDispatcher(pattern, response);
        }
    }

    private static void writeControl(String pattern, HttpServletResponse response) throws IOException {
        switch (pattern) {
            case "GET /healthz", "GET /readyz" -> json(response, 200, CONTROL_OK);
            case "GET /metrics" -> text(response, "text/plain; version=0.0.4", CONTROL_METRICS);
            case "GET /v1/devices",
                    "POST /v1/sessions",
                    "POST /v1/leases/acquire",
                    "POST /v1/commands",
                    "GET /v1/commands/{id}",
                    "POST /v1/commands/{id}/dispatched",
                    "POST /v1/commands/{id}/ack" -> json(response, 403, FORBIDDEN);
            default -> throw new IllegalArgumentException(pattern);
        }
    }

    private static void writeGateway(String pattern, HttpServletResponse response) throws IOException {
        switch (pattern) {
            case "GET /healthz", "GET /readyz" -> bytes(response, 200, null, GATEWAY_OK);
            case "GET /metrics" -> bytes(response, 200, null, GATEWAY_METRICS);
            case "GET /ws" -> bytes(response, 426, null, "upgrade\n");
            default -> throw new IllegalArgumentException(pattern);
        }
    }

    private static void writeDispatcher(String pattern, HttpServletResponse response) throws IOException {
        switch (pattern) {
            case "GET /healthz", "GET /readyz" -> bytes(response, 200, null, GATEWAY_OK);
            case "GET /metrics" -> bytes(response, 200, "text/plain; version=0.0.4; charset=utf-8", DISPATCHER_METRICS);
            default -> throw new IllegalArgumentException(pattern);
        }
    }

    private static void json(HttpServletResponse response, int status, String body) throws IOException {
        bytes(response, status, "application/json", body);
    }

    private static void text(HttpServletResponse response, String contentType, String body) throws IOException {
        bytes(response, 200, contentType, body);
    }

    private static void bytes(HttpServletResponse response, int status, String contentType, String body)
            throws IOException {
        if (contentType != null) {
            response.setContentType(contentType);
        }
        response.setStatus(status);
        response.getOutputStream().write(body.getBytes(StandardCharsets.UTF_8));
    }
}
