package dev.fleetrelay.controlapi;

import dev.fleetrelay.runtime.GoMux;
import jakarta.servlet.http.HttpServletRequest;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.util.List;

/** The route table of {@code controlhttp.Server.Handler}. The filter and the router are built from the same list. */
final class ControlHttp {

    static final String HEALTHZ = "GET /healthz";
    static final String READYZ = "GET /readyz";
    static final String METRICS = "GET /metrics";
    static final String DEVICES = "GET /v1/devices";
    static final String SESSIONS = "POST /v1/sessions";
    static final String LEASES = "POST /v1/leases/acquire";
    static final String COMMANDS = "POST /v1/commands";
    static final String COMMAND = "GET /v1/commands/{id}";
    static final String DISPATCHED = "POST /v1/commands/{id}/dispatched";
    static final String ACK = "POST /v1/commands/{id}/ack";

    static final List<String> PATTERNS =
            List.of(HEALTHZ, READYZ, METRICS, DEVICES, SESSIONS, LEASES, COMMANDS, COMMAND, DISPATCHED, ACK);

    /** {@code server.go:100-103}, byte for byte (inventory §10.1). */
    static final byte[] METRICS_BODY = ("# HELP fleetrelay_up Process readiness.\n# TYPE fleetrelay_up gauge\n"
            + "fleetrelay_up 1\n").getBytes(StandardCharsets.US_ASCII);

    private ControlHttp() {}

    static GoMux mux() {
        GoMux.Builder builder = GoMux.builder();
        for (String pattern : PATTERNS) {
            builder.handle(pattern);
        }
        return builder.build();
    }

    /** The escaped path GoMux decides on: the raw request URI without the context path. */
    static String escapedPath(HttpServletRequest request) {
        String uri = request.getRequestURI();
        String context = request.getContextPath();
        if (context != null && !context.isEmpty() && uri.startsWith(context)) {
            uri = uri.substring(context.length());
            if (uri.isEmpty()) {
                uri = "/";
            }
        }
        return uri;
    }

    /**
     * {@code r.PathValue("id")}: the third segment of the escaped path, unescaped like Go's {@code pathUnescape}
     * ({@code %XX} only; {@code +} stays). No UUID parsing (F27).
     */
    static String pathId(String escapedPath) {
        String rest = escapedPath.substring("/v1/commands/".length());
        int slash = rest.indexOf('/');
        String segment = slash < 0 ? rest : rest.substring(0, slash);
        return unescape(segment);
    }

    static String unescape(String s) {
        if (s.indexOf('%') < 0) {
            return s;
        }
        ByteArrayOutputStream out = new ByteArrayOutputStream(s.length());
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '%' && i + 2 < s.length() && hex(s.charAt(i + 1)) >= 0 && hex(s.charAt(i + 2)) >= 0) {
                out.write(hex(s.charAt(i + 1)) * 16 + hex(s.charAt(i + 2)));
                i += 2;
            } else {
                byte[] b = String.valueOf(c).getBytes(StandardCharsets.UTF_8);
                out.write(b, 0, b.length);
            }
        }
        return out.toString(StandardCharsets.UTF_8);
    }

    private static int hex(char c) {
        if (c >= '0' && c <= '9') {
            return c - '0';
        }
        if (c >= 'a' && c <= 'f') {
            return c - 'a' + 10;
        }
        if (c >= 'A' && c <= 'F') {
            return c - 'A' + 10;
        }
        return -1;
    }
}
