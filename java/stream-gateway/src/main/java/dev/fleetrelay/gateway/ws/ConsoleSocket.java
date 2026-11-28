package dev.fleetrelay.gateway.ws;

import dev.fleetrelay.gateway.GatewayEnvironment;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletRequestWrapper;
import jakarta.servlet.http.HttpServletResponse;
import jakarta.servlet.http.HttpServletResponseWrapper;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Enumeration;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import org.springframework.http.server.ServletServerHttpRequest;
import org.springframework.http.server.ServletServerHttpResponse;
import org.springframework.web.socket.server.standard.StandardWebSocketUpgradeStrategy;

/**
 * {@code GET /ws}: Go's {@code websocket.Accept} decisions ({@link WsOrigin}), then the upgrade through Spring's
 * {@link StandardWebSocketUpgradeStrategy} called directly (not {@code DefaultHandshakeHandler}, whose header checks
 * reject requests Go accepts). The request seen by Tomcat hides any extension or subprotocol offer, so nothing is
 * negotiated (Go's default is no compression); the response rewrites Tomcat's {@code Connection: upgrade} to Go's
 * {@code Upgrade}.
 */
public final class ConsoleSocket implements dev.fleetrelay.gateway.ws.OperatorWebSocket {

    private final ConsoleHandler handler;
    private final StandardWebSocketUpgradeStrategy strategy = new StandardWebSocketUpgradeStrategy();

    public ConsoleSocket(ConsoleHandler handler) {
        this.handler = handler;
    }

    /** The upgrade strategy this socket uses (H0). */
    StandardWebSocketUpgradeStrategy strategy() {
        return strategy;
    }

    @Override
    public void serve(HttpServletRequest request, HttpServletResponse response) throws Exception {
        String origins = GatewayEnvironment.config().str("WS_ORIGINS", WsOrigin.DEFAULT_ORIGINS);
        WsOrigin.Decision decision = WsOrigin.decide(request, origins);
        if (!decision.upgrade()) {
            reject(request, response, decision);
            return;
        }
        Map<String, Object> attributes = new HashMap<>();
        HttpServletRequest seen = ConsoleHooks.unwrappedUpgrade ? request : new OfferHidingRequest(request);
        String rawKey = WsOrigin.container(request).getHeader("Sec-WebSocket-Key");
        ServletServerHttpRequest upgradeRequest = new ServletServerHttpRequest(seen);
        ServletServerHttpResponse upgradeResponse = new ServletServerHttpResponse(
                new ConnectionValueResponse(response, goAccept(rawKey)));
        try {
            strategy.upgrade(upgradeRequest, upgradeResponse, null, List.of(), null, handler, attributes);
        } finally {
            upgradeResponse.close();
        }
    }

    /**
     * Go's {@code http.Error} with the headers {@code verifyClientRequest} set, and an explicit Content-Length (as
     * net/http computes one; through GoMuxFilter the body would otherwise go out chunked, and HEAD would carry no
     * length). HEAD writes no body.
     */
    static void reject(HttpServletRequest request, HttpServletResponse response, WsOrigin.Decision decision)
            throws IOException {
        for (Map.Entry<String, String> header : decision.headers().entrySet()) {
            response.setHeader(header.getKey(), header.getValue());
        }
        byte[] body = (decision.message() + "\n").getBytes(StandardCharsets.UTF_8);
        response.setHeader("Content-Length", null);
        response.setContentType("text/plain; charset=utf-8");
        response.setHeader("X-Content-Type-Options", "nosniff");
        response.setStatus(decision.status());
        response.setContentLength(body.length);
        if (!"HEAD".equals(WsOrigin.container(request).getMethod())) {
            response.getOutputStream().write(body);
        }
    }

    /**
     * Go's {@code secWebSocketAccept(r.Header.Get("Sec-WebSocket-Key"))}: computed over the header value as received
     * (Go validates the TrimSpace'd key but hashes the raw value).
     */
    static String goAccept(String rawKey) {
        try {
            java.security.MessageDigest sha1 = java.security.MessageDigest.getInstance("SHA-1");
            sha1.update(rawKey.getBytes(StandardCharsets.ISO_8859_1));
            sha1.update("258EAFA5-E914-47DA-95CA-C5AB0DC85B11".getBytes(StandardCharsets.US_ASCII));
            return java.util.Base64.getEncoder().encodeToString(sha1.digest());
        } catch (java.security.NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    /**
     * Hides {@code Sec-WebSocket-Extensions} and {@code Sec-WebSocket-Protocol} from Tomcat's negotiation, and shows
     * Tomcat the key as Go validated it ({@code strings.TrimSpace}), so Tomcat's own key check agrees with Go's.
     */
    static final class OfferHidingRequest extends HttpServletRequestWrapper {

        OfferHidingRequest(HttpServletRequest request) {
            super(request);
        }

        private static boolean hidden(String name) {
            if (name == null) {
                return false;
            }
            String lower = name.toLowerCase(Locale.ROOT);
            return lower.equals("sec-websocket-extensions") || lower.equals("sec-websocket-protocol");
        }

        @Override
        public String getHeader(String name) {
            if (hidden(name)) {
                return null;
            }
            String value = super.getHeader(name);
            return value != null && "sec-websocket-key".equalsIgnoreCase(name) ? WsOrigin.trimSpace(value) : value;
        }

        @Override
        public Enumeration<String> getHeaders(String name) {
            if (hidden(name)) {
                return Collections.emptyEnumeration();
            }
            if ("sec-websocket-key".equalsIgnoreCase(name)) {
                List<String> keys = new ArrayList<>();
                for (String value : Collections.list(super.getHeaders(name))) {
                    keys.add(WsOrigin.trimSpace(value));
                }
                return Collections.enumeration(keys);
            }
            return super.getHeaders(name);
        }

        @Override
        public Enumeration<String> getHeaderNames() {
            List<String> names = new ArrayList<>();
            for (String name : Collections.list(super.getHeaderNames())) {
                if (!hidden(name)) {
                    names.add(name);
                }
            }
            return Collections.enumeration(names);
        }
    }

    /**
     * Rewrites {@code Connection: upgrade} (Tomcat) to {@code Connection: Upgrade} (Go), and writes Go's
     * {@code Sec-WebSocket-Accept} (identical to Tomcat's unless the key carried Unicode white space).
     */
    static final class ConnectionValueResponse extends HttpServletResponseWrapper {

        private final String accept;

        ConnectionValueResponse(HttpServletResponse response, String accept) {
            super(response);
            this.accept = accept;
        }

        private String value(String name, String value) {
            if (name != null && name.equalsIgnoreCase("Connection") && "upgrade".equals(value)) {
                return "Upgrade";
            }
            if (name != null && name.equalsIgnoreCase("Sec-WebSocket-Accept") && accept != null) {
                return accept;
            }
            return value;
        }

        @Override
        public void setHeader(String name, String value) {
            super.setHeader(name, value(name, value));
        }

        @Override
        public void addHeader(String name, String value) {
            super.addHeader(name, value(name, value));
        }
    }
}
