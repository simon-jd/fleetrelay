package dev.fleetrelay.gateway;

import dev.fleetrelay.gateway.connect.ControlClient;
import dev.fleetrelay.gateway.redis.GatewayRedis;
import dev.fleetrelay.runtime.CloseWatch;
import dev.fleetrelay.runtime.Ctx;
import dev.fleetrelay.runtime.GoHttp;
import jakarta.servlet.http.HttpServlet;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

/** {@code /healthz}, {@code /readyz}, and {@code /metrics}. Success responses do not set a content type. */
public class GatewayProbeServlet extends HttpServlet {

    private final GatewayRedis redis;
    private final ControlClient control;
    private final GatewayServing serving;

    public GatewayProbeServlet(GatewayRedis redis, ControlClient control, GatewayServing serving) {
        this.redis = redis;
        this.control = control;
        this.serving = serving;
    }

    @Override
    protected void doGet(HttpServletRequest request, HttpServletResponse response) throws IOException {
        String path = request.getRequestURI();
        if (path.endsWith("/healthz")) {
            response.getOutputStream().write("{\"status\":\"ok\"}".getBytes(StandardCharsets.UTF_8));
            return;
        }
        if (path.endsWith("/metrics")) {
            response.getOutputStream().write("fleetrelay_up 1\n".getBytes(StandardCharsets.UTF_8));
            return;
        }
        if (path.endsWith("/readyz")) {
            // main.go:482-493 runs Ping and GET /readyz on the request context, so a client that leaves ends both.
            readyz(request, response);
            return;
        }
        GoHttp.error(response, "404 page not found", 404);
    }

    private void readyz(HttpServletRequest request, HttpServletResponse response) throws IOException {
        Ctx ctx = Ctx.background().withCancel();
        CloseWatch watch = CloseWatch.start(request, ctx);
        try {
            if (!serving.ready() || !redis.ping(ctx)) {
                GoHttp.error(response, "unavailable", 503);
                return;
            }
            try {
                control.getReady(ctx);
            } catch (RuntimeException failure) {
                GoHttp.error(response, "unavailable", 503);
                return;
            }
            response.getOutputStream().write("{\"status\":\"ok\"}".getBytes(StandardCharsets.UTF_8));
        } finally {
            watch.stop();
            ctx.cancel();
        }
    }
}
