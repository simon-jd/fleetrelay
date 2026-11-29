package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.memory.MemoryStore;
import java.nio.charset.StandardCharsets;
import org.apache.catalina.connector.Connector;
import org.apache.coyote.http11.AbstractHttp11Protocol;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.springframework.boot.tomcat.TomcatWebServer;
import org.springframework.boot.web.server.context.WebServerApplicationContext;
import org.springframework.web.multipart.MultipartResolver;

/** AM7 and AM11: the effective connector values and the real-client behaviours they exist for. */
class ContainerDefaultsTest {

    static final String[] REAL_CLIENT = {"Connection: keep-alive", "Accept: */*", "Accept-Encoding: gzip, deflate",
        "User-Agent: python-requests/2.32.3"};
    static final String INT = "X-FleetRelay-Internal-Token: dev-internal-only";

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
    void connectorValues() {
        TomcatWebServer server = (TomcatWebServer) ((WebServerApplicationContext) app.context()).getWebServer();
        Connector connector = server.getTomcat().getConnector();
        AbstractHttp11Protocol<?> protocol = (AbstractHttp11Protocol<?>) connector.getProtocolHandler();
        assertThat(protocol.getUseKeepAliveResponseHeader()).isFalse();
        assertThat(protocol.getMaxKeepAliveRequests()).isEqualTo(-1);
        assertThat(protocol.getMaxHttpRequestHeaderSize()).isEqualTo(65536);
        assertThat(protocol.getConnectionTimeout()).isEqualTo(-1);
        assertThat(protocol.getKeepAliveTimeout()).isEqualTo(-1);
        assertThat(protocol.getMaxConnections()).isEqualTo(-1);
        assertThat(protocol.getContinueResponseTiming()).isEqualTo("onRead");
        assertThat(protocol.getMaxSwallowSize()).isEqualTo(2 * 1024 * 1024);
        assertThat(connector.getAllowTrace()).isTrue();
        assertThat(protocol.getMaxHeaderCount()).isEqualTo(-1);
        assertThat(protocol.getRelaxedPathChars()).isEqualTo("\"<>[\\]^`{|}");
        assertThat(protocol.getRelaxedQueryChars()).isEqualTo("\"<>[\\]^`{|}");
        // AM14 b (D-27): Tomcat's default trailer limit; Go's chunk-line limit as far as Tomcat can follow it (D-10);
        // %FF reaches the mux
        assertThat(protocol.getMaxTrailerSize()).isEqualTo(8192);
        assertThat(protocol.getMaxExtensionSize()).isEqualTo(4092);
        assertThat(connector.getURIEncoding()).isEqualTo("ISO-8859-1");
        assertThat(connector.getEncodedSolidusHandling()).isEqualTo("passthrough");
        assertThat(connector.getEncodedReverseSolidusHandling()).isEqualTo("passthrough");
        assertThat(connector.getAllowBackslash()).isTrue();
        assertThat(app.context().getBeanNamesForType(MultipartResolver.class)).isEmpty();
        assertThat(app.context().containsBean("basicErrorController")).isFalse();
        assertThat(app.context().containsBean("jsonMapper")).isTrue();
    }

    @Test
    void realClientHeadersGetNoKeepAliveFields() throws Exception {
        int port = app.port();
        RawHttp.Response[] responses = {
            RawHttp.get(port, "/healthz", REAL_CLIENT),
            RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions",
                    "{\"device\":{\"device_id\":\"dkr1\"},\"gateway_id\":\"g\"}", concat(REAL_CLIENT, INT))),
            RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions", "{}", REAL_CLIENT)),
            RawHttp.get(port, "/nope", REAL_CLIENT),
            RawHttp.exchange(port, RawHttp.request("PUT", "/v1/devices", (byte[]) null, REAL_CLIENT)),
        };
        int[] expected = {200, 201, 403, 404, 405};
        for (int i = 0; i < responses.length; i++) {
            assertThat(responses[i].status()).isEqualTo(expected[i]);
            assertThat(responses[i].header("Keep-Alive")).isNull();
            assertThat(responses[i].header("Connection")).isNull();
        }
    }

    @Test
    void oneHundredAndOneRequestsOnOneConnection() throws Exception {
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            for (int i = 0; i < 101; i++) {
                conn.send(RawHttp.request("GET", "/healthz", (byte[]) null, REAL_CLIENT));
                RawHttp.Response r = conn.read("GET");
                assertThat(r.status()).as("request %d", i + 1).isEqualTo(200);
                assertThat(r.header("Connection")).as("request %d", i + 1).isNull();
            }
            assertThat(conn.closedWithinOneSecond()).isFalse();
        }
    }

    @Test
    void sixteenKibHeaderIsServed() throws Exception {
        assertThat(RawHttp.get(app.port(), "/healthz", "X-Pad: " + "a".repeat(16384)).status()).isEqualTo(200);
    }

    @Test
    void formAndMultipartContentTypesStillDecodeJson() throws Exception {
        String[] types = {"multipart/form-data", "multipart/form-data; boundary=x", "application/x-www-form-urlencoded"};
        for (int i = 0; i < types.length; i++) {
            RawHttp.Response r = RawHttp.exchange(app.port(), RawHttp.request("POST", "/v1/sessions",
                    ("{\"device\":{\"device_id\":\"dmp" + i + "\"},\"gateway_id\":\"g\"}").getBytes(StandardCharsets.UTF_8),
                    INT, "Content-Type: " + types[i]));
            assertThat(r.status()).as(types[i]).isEqualTo(201);
        }
    }

    @Test
    void manyHeaderFieldsAreServed() throws Exception {
        String[] headers = new String[150];
        for (int i = 0; i < headers.length; i++) {
            headers[i] = "X-H" + i + ": v";
        }
        assertThat(RawHttp.get(app.port(), "/healthz", headers).status()).isEqualTo(200);
    }

    /** R0-6: characters Go accepts raw in a request target reach the mux. */
    @Test
    void relaxedTargetCharactersAreRouted() throws Exception {
        String view = "Authorization: Bearer dev-viewer-token";
        for (String target : new String[] {"/healthz?a={b}", "/v1/devices?ids[]=1", "/v1/devices?x=|",
            "/healthz?a=\"b\"", "/healthz?a=<b>", "/healthz?a=^`", "/healthz?a=\\b"}) {
            assertThat(RawHttp.get(app.port(), target, view).status()).as(target).isEqualTo(200);
        }
        for (String target : new String[] {"/nope|x", "/nope\\x", "/nope\"x", "/nope^x", "/nope{x}"}) {
            RawHttp.Response r = RawHttp.get(app.port(), target, view);
            assertThat(r.status()).as(target).isEqualTo(404);
            assertThat(r.text()).isEqualTo("404 page not found\n");
        }
        for (String target : new String[] {"/v1/commands/a%2Fb", "/v1/commands/a%5Cb", "/v1/commands/{abc}"}) {
            RawHttp.Response r = RawHttp.get(app.port(), target, view);
            assertThat(r.status()).as(target).isEqualTo(404);
            assertThat(r.text()).as(target).isEqualTo("{\"error\":\"not found\"}\n");
        }
    }

    static String[] concat(String[] a, String b) {
        String[] out = java.util.Arrays.copyOf(a, a.length + 1);
        out[a.length] = b;
        return out;
    }
}
