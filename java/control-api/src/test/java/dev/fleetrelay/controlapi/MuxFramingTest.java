package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.memory.MemoryStore;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/** HEAD answered by the mux keeps Go's Content-Length (GoMuxFilter on Tomcat drops it; ControlFilter restores it). */
class MuxFramingTest {

    private static ControlApiApplication.Running app;

    @BeforeAll
    static void start() {
        app = RawHttp.start(new MemoryStore(), null);
    }

    @AfterAll
    static void stop() {
        app.close();
    }

    private static RawHttp.Response head(String path) throws Exception {
        return RawHttp.exchange(app.port(), RawHttp.request("HEAD", path, (byte[]) null));
    }

    @Test
    void headNotFoundKeepsGoLength() throws Exception {
        RawHttp.Response r = head("/nope");
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 404 ");
        assertThat(r.header("Content-Length")).isEqualTo("19");
        assertThat(r.header("Content-Type")).isEqualTo("text/plain; charset=utf-8");
        assertThat(r.header("X-Content-Type-Options")).isEqualTo("nosniff");
    }

    @Test
    void headMethodNotAllowedKeepsGoLength() throws Exception {
        RawHttp.Response r = head("/v1/sessions");
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 405 ");
        assertThat(r.header("Allow")).isEqualTo("POST");
        assertThat(r.header("Content-Length")).isEqualTo("19");
    }

    @Test
    void headRedirectHasNoLength() throws Exception {
        RawHttp.Response r = head("//healthz");
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 307 ");
        assertThat(r.header("Location")).isEqualTo("/healthz");
        assertThat(r.header("Content-Length")).isNull();
        assertThat(r.header("Transfer-Encoding")).isNull();
    }

    @Test
    void getNotFoundBody() throws Exception {
        RawHttp.Response r = RawHttp.get(app.port(), "/nope");
        assertThat(r.text()).isEqualTo("404 page not found\n");
        assertThat(r.header("Content-Length")).isEqualTo("19");
    }
}
