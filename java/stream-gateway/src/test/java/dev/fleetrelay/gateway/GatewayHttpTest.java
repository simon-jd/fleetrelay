package dev.fleetrelay.gateway;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

import dev.fleetrelay.gateway.support.GatewayLab;
import dev.fleetrelay.gateway.support.TcpProxy;
import dev.fleetrelay.runtime.GoHttp;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URI;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.test.annotation.DirtiesContext;
import org.springframework.test.context.ContextConfiguration;

/** G7. Probes stay on the Go bodies and content types. Redis failure is a stopped proxy, not a dead claim. */
@SpringBootTest(classes = GatewayApplication.class, webEnvironment = SpringBootTest.WebEnvironment.DEFINED_PORT)
@ContextConfiguration(initializers = GatewayHttpTest.Init.class)
@DirtiesContext(classMode = DirtiesContext.ClassMode.AFTER_CLASS)
@Timeout(60)
class GatewayHttpTest {

    public static class Init extends GatewayLab {
        public Init() {
            super("GatewayHttpTest");
        }

        @Override
        protected void customize(Handle handle) throws IOException {
            int colon = handle.redis.address.lastIndexOf(':');
            handle.tcpProxy = new TcpProxy(handle.redis.address.substring(0, colon),
                    Integer.parseInt(handle.redis.address.substring(colon + 1)));
            handle.tcpProxy.start();
        }
    }

    @BeforeEach
    void ready() {
        GatewayLab.current.stub.reset();
        GatewayLab.current.stub.readyzStatus = 200;
        GatewayLab.current.stub.readyzBody = "null {}";
        GatewayLab.awaitReady();
    }

    @Test
    void probesMatchTheContract() throws Exception {
        HttpResult health = get("/healthz");
        assertEquals(200, health.status);
        assertEquals("{\"status\":\"ok\"}", health.body);
        assertEquals("text/plain; charset=utf-8", health.type);
        String metricsGolden = Files.readString(Path.of("..", "scripts", "goldens", "metrics-stream-gateway.txt"));
        HttpResult metrics = get("/metrics");
        assertEquals(200, metrics.status);
        assertEquals(metricsGolden, metrics.body);
        assertEquals(GoHttp.detectContentType(metrics.body.getBytes(StandardCharsets.UTF_8)), metrics.type);
        assertTrue(metrics.body.lines().noneMatch(line -> line.startsWith("#")));
        HttpResult ready = get("/readyz");
        assertEquals(200, ready.status);
        assertEquals("{\"status\":\"ok\"}", ready.body);
        assertEquals("text/plain; charset=utf-8", ready.type);

        GatewayLab.current.stub.readyzStatus = 500;
        GatewayLab.current.stub.readyzBody = "down\n";
        HttpResult controlDown = get("/readyz");
        assertEquals(503, controlDown.status);
        assertEquals("unavailable\n", controlDown.body);
        assertTrue(controlDown.type.startsWith("text/plain"));
        assertEquals("nosniff", controlDown.nosniff);

        GatewayLab.current.stub.readyzStatus = 200;
        GatewayLab.current.stub.readyzBody = "null {}";
        GatewayLab.current.tcpProxy.close();
        HttpResult redisDown = get("/readyz");
        assertEquals(503, redisDown.status);
        assertEquals("unavailable\n", redisDown.body);

        HttpResult missing = get("/missing");
        assertEquals(404, missing.status);
        assertEquals("404 page not found\n", missing.body);
        HttpResult method = exchange("/healthz", "POST");
        assertEquals(405, method.status);
        assertEquals("Method Not Allowed\n", method.body);
        assertTrue(method.allow.contains("GET"));
        HttpResult head = exchange("/healthz", "HEAD");
        assertEquals(200, head.status);
    }

    private HttpResult get(String path) throws IOException {
        return exchange(path, "GET");
    }

    private HttpResult exchange(String path, String method) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) URI.create("http://127.0.0.1:" + GatewayLab.current.httpPort + path)
                .toURL().openConnection();
        connection.setRequestMethod(method);
        connection.setConnectTimeout(1000);
        connection.setReadTimeout(2000);
        int status = connection.getResponseCode();
        InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
        byte[] body = stream == null ? new byte[0] : stream.readAllBytes();
        return new HttpResult(status, new String(body, StandardCharsets.UTF_8), connection.getContentType(),
                connection.getHeaderField("X-Content-Type-Options"), connection.getHeaderField("Allow"));
    }

    private record HttpResult(int status, String body, String type, String nosniff, String allow) {}
}
