package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.memory.MemoryStore;
import java.nio.charset.StandardCharsets;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/** Exact Content-Type per route, no charset added, and the /metrics body byte for byte (inventory §10.1). */
class HeadersTest {

    private static ControlApiApplication.Running app;

    @BeforeAll
    static void start() {
        app = RawHttp.start(new MemoryStore(), null);
    }

    @AfterAll
    static void stop() {
        app.close();
    }

    @Test
    void contentTypes() throws Exception {
        int port = app.port();
        assertThat(RawHttp.get(port, "/healthz").header("Content-Type")).isEqualTo("application/json");
        assertThat(RawHttp.get(port, "/readyz").header("Content-Type")).isEqualTo("application/json");
        assertThat(RawHttp.get(port, "/v1/devices").header("Content-Type")).isEqualTo("application/json");
        assertThat(RawHttp.get(port, "/v1/devices", "Authorization: Bearer dev-viewer-token").header("Content-Type"))
                .isEqualTo("application/json");
        assertThat(RawHttp.get(port, "/nope").header("Content-Type")).isEqualTo("text/plain; charset=utf-8");
        assertThat(RawHttp.get(port, "//healthz").header("Content-Type")).isEqualTo("text/html; charset=utf-8");
    }

    @Test
    void metricsBodyIsGoldenBytes() throws Exception {
        RawHttp.Response r = RawHttp.get(app.port(), "/metrics");
        assertThat(r.header("Content-Type")).isEqualTo("text/plain; version=0.0.4");
        byte[] golden = java.nio.file.Files.readAllBytes(java.nio.file.Path.of(
                "../scripts/goldens/metrics-control-api.txt"));
        assertThat(r.body()).isEqualTo(golden);
        assertThat(new String(r.body(), StandardCharsets.US_ASCII)).doesNotContain("hop");
    }

    @Test
    void healthBodies() throws Exception {
        assertThat(RawHttp.get(app.port(), "/healthz").text()).isEqualTo("{\"status\":\"ok\"}\n");
        assertThat(RawHttp.get(app.port(), "/readyz").text()).isEqualTo("{\"status\":\"ok\"}\n");
    }
}
