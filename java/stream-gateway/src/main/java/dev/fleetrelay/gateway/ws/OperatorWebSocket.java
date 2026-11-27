package dev.fleetrelay.gateway.ws;

import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;

/**
 * P2-7 fills this in. P2-6 registers no bean, so {@code GET /ws} stays a Go 404.
 */
public interface OperatorWebSocket {

    void serve(HttpServletRequest request, HttpServletResponse response) throws Exception;
}
