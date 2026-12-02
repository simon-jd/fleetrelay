package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.Presence;
import dev.fleetrelay.core.Store;
import java.io.IOException;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Proxy;
import java.nio.charset.Charset;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Clock;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.temporal.ChronoUnit;
import java.util.function.Function;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DuplicateKeyException;

/**
 * The control-api REST contract in both store modes (F15, F40). Mode differences are hooks; mode-only cases live in
 * the subclasses. No assumptions and no disabled tests: require-tests needs zero skips.
 */
abstract class ControlHttpContractTest {

    static final String INT = "X-FleetRelay-Internal-Token: dev-internal-only";
    static final String OP = "Authorization: Bearer dev-operator-token";
    static final String VIEW = "Authorization: Bearer dev-viewer-token";
    static final Path FIXTURES = Path.of("src/test/resources/go-fixtures");

    protected Store store;
    protected ControlApiApplication.Running app;

    /** A fresh store for one test. */
    abstract Store newStore();

    /** Releases what {@link #newStore()} opened. */
    abstract void closeStore();

    /** {@code GET /v1/devices} on an empty store: {@code []} (memory) or {@code null} (PostgreSQL). */
    abstract String emptyDevicesBody();

    /** Which golden the GET payload must equal: {@code memory} or {@code durable}. */
    abstract String getGolden();

    /** {@code expires_at} as a GET renders a request value: memory keeps the offset, PostgreSQL re-renders in UTC. */
    abstract String getExpiresAt(String requested);

    /** PostgreSQL also checks the stored jsonb text; memory has nothing more to check. */
    void checkStoredPayload(String commandId, String name) throws IOException {}

    /**
     * Go's replies to the request script of {@code decodehttpgen.go.txt}: the committed memory-mode golden, or a live
     * run of the generator against PostgreSQL.
     */
    abstract tools.jackson.databind.JsonNode goDecodeHttp() throws Exception;

    @BeforeEach
    void startApp() {
        store = newStore();
        app = RawHttp.start(store, null);
    }

    @AfterEach
    void stopApp() {
        if (app != null) {
            app.close();
        }
        closeStore();
    }

    static String golden(String file) throws IOException {
        return Files.readString(FIXTURES.resolve(file), StandardCharsets.UTF_8);
    }

    static String payloadMember(String body) {
        int i = body.indexOf("\"payload\":");
        if (i < 0) {
            return null;
        }
        i += "\"payload\":".length();
        int depth = 0;
        boolean inString = false;
        boolean escape = false;
        for (int j = i; j < body.length(); j++) {
            char c = body.charAt(j);
            if (inString) {
                if (escape) {
                    escape = false;
                } else if (c == '\\') {
                    escape = true;
                } else if (c == '"') {
                    inString = false;
                }
            } else if (c == '"') {
                inString = true;
            } else if (c == '{' || c == '[') {
                depth++;
            } else if (c == '}' || c == ']') {
                depth--;
                if (depth == 0) {
                    return body.substring(i, j + 1);
                }
            }
        }
        return null;
    }

    static String register(int port, String device) throws IOException {
        RawHttp.Response r = RawHttp.post(port, "/v1/sessions",
                "{\"device\":{\"device_id\":\"" + device + "\",\"capabilities\":[\"PAUSE_TASK\"]},\"gateway_id\":\"gw-a\"}",
                INT);
        assertThat(r.status()).as(r.text()).isEqualTo(201);
        return RawHttp.json("session_generation", r);
    }

    static RawHttp.Response lease(int port, String device) throws IOException {
        return RawHttp.post(port, "/v1/leases/acquire", "{\"device_id\":\"" + device + "\"}", OP);
    }

    static String commandBody(String device, String leaseId, String key, String payload, String expiresAt) {
        return "{\"device_id\":\"" + device + "\",\"lease_id\":\"" + leaseId + "\",\"idempotency_key\":\"" + key
                + "\",\"command_type\":\"PAUSE_TASK\",\"payload\":" + payload + ",\"expires_at\":\"" + expiresAt + "\"}";
    }

    static Store intercept(Store delegate, String method, Function<Object[], Object> replacement) {
        return (Store) Proxy.newProxyInstance(Store.class.getClassLoader(), new Class<?>[] {Store.class},
                (proxy, m, args) -> {
                    if (m.getName().equals(method)) {
                        return replacement.apply(args);
                    }
                    try {
                        return m.invoke(delegate, args);
                    } catch (InvocationTargetException e) {
                        throw e.getCause();
                    }
                });
    }

    @Test
    void createReplayAndDuplicateResultMapping() throws IOException {
        int port = app.port();
        String gen = register(port, "d1");
        String leaseId = RawHttp.json("lease_id", lease(port, "d1"));
        String epoch = RawHttp.json("lease_epoch", lease(port, "d1"));
        String body = commandBody("d1", leaseId, "k1", "{\"speed\":1}", "2030-01-01T12:00:00.5+02:00");
        RawHttp.Response created = RawHttp.post(port, "/v1/commands", body, OP);
        assertThat(created.status()).as(created.text()).isEqualTo(201);
        String id = RawHttp.json("command_id", created);
        assertThat(created.text()).contains("\"expires_at\":\"2030-01-01T12:00:00.5+02:00\"");
        RawHttp.Response replay = RawHttp.post(port, "/v1/commands", body, OP);
        assertThat(replay.status()).isEqualTo(200);
        assertThat(RawHttp.json("command_id", replay)).isEqualTo(id);

        Instant now = Instant.now();
        store.createAttempt(id, "gw-a", Long.parseLong(gen), now, now.plusSeconds(3600));
        String receipt = "{\"device_id\":\"d1\",\"gateway_id\":\"gw-a\",\"session_generation\":" + gen + "}";
        String path = "/v1/commands/" + id;
        RawHttp.Response dispatched = RawHttp.post(port, path + "/dispatched", receipt, INT);
        assertThat(dispatched.status()).as(dispatched.text()).isEqualTo(200);
        assertThat(dispatched.text()).endsWith(",\"duplicate\":false}\n").startsWith("{\"command\":{");
        assertThat(RawHttp.post(port, path + "/dispatched", receipt, INT).text()).endsWith(",\"duplicate\":true}\n");
        String ack = "{\"device_id\":\"d1\",\"gateway_id\":\"gw-a\",\"session_generation\":" + gen + ",\"lease_epoch\":"
                + epoch + ",\"device_sequence\":1,\"result\":\"SUCCEEDED\",\"detail\":\"done <ok>\"}";
        RawHttp.Response acked = RawHttp.post(port, path + "/ack", ack, INT);
        assertThat(acked.status()).as(acked.text()).isEqualTo(200);
        assertThat(acked.text()).endsWith(",\"duplicate\":false}\n").contains("\"result_detail\":\"done \\u003cok\\u003e\"");
        assertThat(RawHttp.post(port, path + "/ack", ack, INT).text()).endsWith(",\"duplicate\":true}\n");
    }

    @Test
    void emptyDeviceList() throws IOException {
        RawHttp.Response r = RawHttp.get(app.port(), "/v1/devices", VIEW);
        assertThat(r.status()).isEqualTo(200);
        assertThat(r.text()).isEqualTo(emptyDevicesBody());
    }

    @Test
    void payloadTextMatchesGoGoldens() throws IOException {
        int port = app.port();
        register(port, "d1");
        String leaseId = RawHttp.json("lease_id", lease(port, "d1"));
        for (String name : new String[] {"payload-numbers", "payload-escape"}) {
            String request = golden(name + "-request.txt");
            RawHttp.Response created = RawHttp.post(port, "/v1/commands",
                    commandBody("d1", leaseId, "key-" + name, request, "2030-01-01T12:00:00.5+02:00"), OP);
            assertThat(created.status()).as(created.text()).isEqualTo(201);
            assertThat(payloadMember(created.text())).isEqualTo(golden(name + "-memory.txt"));
            String id = RawHttp.json("command_id", created);
            RawHttp.Response got = RawHttp.get(port, "/v1/commands/" + id, VIEW);
            assertThat(payloadMember(got.text())).isEqualTo(golden(name + "-" + getGolden() + ".txt"));
            checkStoredPayload(id, name);
        }
    }

    @Test
    void storeErrorsOutsideControlExceptionAre500() throws IOException {
        Store failing = intercept(store, "createCommand", args -> {
            throw new DuplicateKeyException("duplicate key value violates unique constraint (23505)");
        });
        try (ControlApiApplication.Running other = RawHttp.start(failing, null)) {
            int port = other.port();
            register(port, "d1");
            String leaseId = RawHttp.json("lease_id", lease(port, "d1"));
            RawHttp.Response r = RawHttp.post(port, "/v1/commands",
                    commandBody("d1", leaseId, "k", "{}", "2030-01-01T00:00:00Z"), OP);
            assertThat(r.statusLine()).isEqualTo("HTTP/1.1 500 ");
            assertThat(r.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            assertThat(r.count("Connection")).isEqualTo(1);
            assertThat(r.close()).isTrue();
        }
    }

    @Test
    void expiresAtEqualToNowIsExpiredAndReacquireKeepsExpiry() throws IOException {
        Instant now = Instant.now().truncatedTo(ChronoUnit.SECONDS).plusMillis(500);
        try (ControlApiApplication.Running other = RawHttp.start(store, null, RawHttp.DEV_TOKENS,
                () -> {}, Clock.fixed(now, ZoneOffset.UTC))) {
            int port = other.port();
            register(port, "d1");
            RawHttp.Response first = lease(port, "d1");
            RawHttp.Response again = lease(port, "d1");
            assertThat(RawHttp.json("lease_id", again)).isEqualTo(RawHttp.json("lease_id", first));
            assertThat(RawHttp.json("expires_at", again)).isEqualTo(RawHttp.json("expires_at", first));
            RawHttp.Response r = RawHttp.post(port, "/v1/commands",
                    commandBody("d1", RawHttp.json("lease_id", first), "k", "{}", now.toString()), OP);
            assertThat(r.status()).isEqualTo(400);
            assertThat(r.text()).isEqualTo("{\"error\":\"command has expired\"}\n");
        }
    }

    @Test
    void emptyInternalTokenNeverMatches() throws IOException {
        try (ControlApiApplication.Running other = RawHttp.start(store, null,
                new Wiring.Tokens("", "dev-operator-token", "dev-viewer-token"), () -> {}, Clock.systemUTC())) {
            RawHttp.Response r = RawHttp.post(other.port(), "/v1/sessions", "{}", "X-FleetRelay-Internal-Token: ");
            assertThat(r.status()).isEqualTo(403);
            assertThat(r.text()).isEqualTo("{\"error\":\"forbidden\"}\n");
        }
    }

    @Test
    void nullBodyIsTheZeroRequest() throws IOException {
        int port = app.port();
        assertThat(RawHttp.post(port, "/v1/sessions", "null", INT).text())
                .isEqualTo("{\"error\":\"invalid request: device_id and gateway_id are required\"}\n");
        assertThat(RawHttp.post(port, "/v1/leases/acquire", "null", OP).text())
                .isEqualTo("{\"error\":\"invalid request\"}\n");
        assertThat(RawHttp.post(port, "/v1/commands", "null", OP).text())
                .isEqualTo("{\"error\":\"invalid request\"}\n");
        String zero = "/v1/commands/00000000-0000-0000-0000-000000000000";
        assertThat(RawHttp.post(port, zero + "/dispatched", "null", INT).text())
                .isEqualTo("{\"error\":\"invalid request\"}\n");
        assertThat(RawHttp.post(port, zero + "/ack", "null", INT).text())
                .isEqualTo("{\"error\":\"invalid request\"}\n");
    }

    @Test
    void negativeAndFractionalCountersFailDecode() throws IOException {
        int port = app.port();
        String zero = "/v1/commands/00000000-0000-0000-0000-000000000000";
        for (String gen : new String[] {"-1", "1.0", "1e1", "\"1\"", "18446744073709551615"}) {
            RawHttp.Response r = RawHttp.post(port, zero + "/dispatched",
                    "{\"device_id\":\"d\",\"gateway_id\":\"g\",\"session_generation\":" + gen + "}", INT);
            assertThat(r.status()).as(gen).isEqualTo(400);
            assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
        }
    }

    /** AM5 on the Java side: empty reason phrase everywhere; Connection: close only where Tomcat forces it. */
    @Test
    void statusLineAndConnectionPins() throws IOException {
        int port = app.port();
        RawHttp.Response bad = RawHttp.post(port, "/v1/sessions", "{", INT);
        assertThat(bad.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(bad.count("Connection")).isEqualTo(1);
        assertThat(bad.close()).isTrue();
        RawHttp.Response forbidden = RawHttp.post(port, "/v1/sessions", "{}");
        assertThat(forbidden.statusLine()).isEqualTo("HTTP/1.1 403 ");
        assertThat(forbidden.header("Connection")).isNull();
        RawHttp.Response missing = RawHttp.get(port, "/v1/commands/00000000-0000-0000-0000-000000000000", VIEW);
        assertThat(missing.statusLine()).isEqualTo("HTTP/1.1 404 ");
        assertThat(missing.header("Connection")).isNull();
        register(port, "d1");
        RawHttp.Response created = lease(port, "d1");
        assertThat(created.statusLine()).isEqualTo("HTTP/1.1 201 ");
        assertThat(created.header("Connection")).isNull();
        RawHttp.Response conflict = RawHttp.post(port, "/v1/leases/acquire", "{\"device_id\":\"d1\"}", INT,
                "X-FleetRelay-Actor-ID: bob", "X-FleetRelay-Actor-Role: operator");
        assertThat(conflict.statusLine()).isEqualTo("HTTP/1.1 409 ");
        assertThat(conflict.header("Connection")).isNull();
        RawHttp.Response ok = RawHttp.get(port, "/healthz");
        assertThat(ok.statusLine()).isEqualTo("HTTP/1.1 200 ");
        assertThat(ok.header("Connection")).isNull();
    }

    /** V16: the GET rendering of request-supplied timestamps (offset kept in memory, UTC and µs in PostgreSQL). */
    @Test
    void getRendersRequestTimestamps() throws IOException {
        int port = app.port();
        register(port, "d1");
        String leaseId = RawHttp.json("lease_id", lease(port, "d1"));
        for (String expires : new String[] {"2030-01-01T12:00:00.5+02:00", "2030-06-01T00:00:00.123456789Z"}) {
            RawHttp.Response created = RawHttp.post(port, "/v1/commands",
                    commandBody("d1", leaseId, "k-" + expires, "{}", expires), OP);
            assertThat(created.text()).contains("\"expires_at\":\"" + expires + "\"");
            RawHttp.Response got = RawHttp.get(port, "/v1/commands/" + RawHttp.json("command_id", created), VIEW);
            assertThat(got.text()).contains("\"expires_at\":\"" + getExpiresAt(expires) + "\"");
        }
    }

    /** V9/R0-1: Go's field-name fold. U+017F and U+212A fold to ASCII; U+0130 and U+0131 do not. */
    @Test
    void fieldNamesFoldLikeGo() throws IOException {
        int port = app.port();
        RawHttp.Response longS = RawHttp.post(port, "/v1/sessions",
                "{\"device\":{\"device_id\":\"dls\",\"\u017fTATE\":\"X\"},\"gateway_id\":\"g\"}", INT);
        assertThat(longS.status()).isEqualTo(201);
        for (String key : new String[] {"dev\u0130ce_id", "dev\u0131ce_id"}) {
            RawHttp.Response r = RawHttp.post(port, "/v1/sessions",
                    "{\"device\":{\"" + key + "\":\"dx\",\"device_id\":\"dx\"},\"gateway_id\":\"g\"}", INT);
            assertThat(r.status()).as(key).isEqualTo(400);
            assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
            RawHttp.Response l = RawHttp.post(port, "/v1/leases/acquire", "{\"" + key + "\":\"dls\"}", OP);
            assertThat(l.status()).as(key).isEqualTo(400);
        }
        String leaseId = RawHttp.json("lease_id", lease(port, "dls"));
        assertThat(leaseId).isNotNull();
        register(port, "dk");
        String kLease = RawHttp.json("lease_id", lease(port, "dk"));
        RawHttp.Response kelvin = RawHttp.post(port, "/v1/commands", "{\"device_id\":\"dk\",\"lease_id\":\""
                + kLease + "\",\"idempotency_\u212aey\":\"k5\",\"command_type\":\"PAUSE_TASK\","
                + "\"expires_at\":\"2030-01-01T00:00:00Z\"}", OP);
        assertThat(kelvin.status()).isEqualTo(201);
        assertThat(kelvin.text()).contains("\"idempotency_key\":\"k5\"");
    }

    /** V9/R0-13: a repeated "device" key decodes into the same struct; a null slice element keeps the old one. */
    @Test
    void repeatedDeviceKeyOverlays() throws IOException {
        int port = app.port();
        RawHttp.Response r = RawHttp.post(port, "/v1/sessions", "{\"device\":{\"device_id\":\"dov\","
                + "\"capabilities\":[\"a\",\"b\"]},\"device\":{\"display_name\":\"merged\",\"capabilities\":"
                + "[null,\"c\"]},\"gateway_id\":\"g\"}", INT);
        assertThat(r.status()).isEqualTo(201);
        String devices = RawHttp.get(port, "/v1/devices", VIEW).text();
        assertThat(devices).contains("\"device_id\":\"dov\",\"display_name\":\"merged\",\"adapter_type\":\"\","
                + "\"capabilities\":[\"a\",\"c\"]");
        RawHttp.Response fresh = RawHttp.post(port, "/v1/sessions",
                "{\"device\":{\"device_id\":\"dnl\",\"capabilities\":[\"a\",null]},\"gateway_id\":\"g\"}", INT);
        assertThat(fresh.status()).isEqualTo(201);
        assertThat(RawHttp.get(port, "/v1/devices", VIEW).text()).contains("\"capabilities\":[\"a\",\"\"]");
    }

    /** V9: DisallowUnknownFields, trailing data, wrong types, a non-object device. */
    @Test
    void decodeErrorsAndTrailingData() throws IOException {
        int port = app.port();
        String invalid = "{\"error\":\"invalid request\"}\n";
        for (String body : new String[] {"{\"gateway_id\":\"g\",\"extra\":1}",
            "{\"device\":{\"device_id\":5},\"gateway_id\":\"g\"}", "{\"device\":\"d\",\"gateway_id\":\"g\"}",
            "{\"device\":[],\"gateway_id\":\"g\"}", "{\"gateway_id\":", "[]", "", "  \n"}) {
            RawHttp.Response r = RawHttp.post(port, "/v1/sessions", body, INT);
            assertThat(r.text()).as(body).isEqualTo(invalid);
        }
        assertThat(RawHttp.post(port, "/v1/sessions",
                "{\"device\":{\"device_id\":\"dtr\"},\"gateway_id\":\"g\"} trailing garbage", INT).status())
                .isEqualTo(201);
        assertThat(RawHttp.post(port, "/v1/sessions", "nullx", INT).text())
                .isEqualTo("{\"error\":\"invalid request: device_id and gateway_id are required\"}\n");
    }

    /** V9: the auth wrappers (server.go:47-122). */
    @Test
    void authWrappers() throws IOException {
        int port = app.port();
        String zero = "/v1/commands/00000000-0000-0000-0000-000000000000";
        assertThat(RawHttp.get(port, "/v1/devices", INT).status()).as("internal token on query").isEqualTo(403);
        assertThat(RawHttp.get(port, zero, INT).status()).isEqualTo(403);
        assertThat(RawHttp.post(port, "/v1/leases/acquire", "{", VIEW).status()).as("viewer mutation").isEqualTo(403);
        assertThat(RawHttp.post(port, "/v1/commands", "{", VIEW).status()).isEqualTo(403);
        String actor = "X-FleetRelay-Actor-ID: bob";
        assertThat(RawHttp.post(port, "/v1/leases/acquire", "{", INT, actor, "X-FleetRelay-Actor-Role: Operator")
                .status()).as("role case").isEqualTo(403);
        assertThat(RawHttp.post(port, "/v1/leases/acquire", "{", INT, "X-FleetRelay-Actor-ID: ",
                "X-FleetRelay-Actor-Role: operator").status()).as("empty actor").isEqualTo(403);
        assertThat(RawHttp.post(port, "/v1/leases/acquire", "{", INT, actor, "X-FleetRelay-Actor-Role: admin")
                .status()).isEqualTo(400);
        assertThat(RawHttp.post(port, "/v1/sessions", "{", OP).status()).as("bearer on internal").isEqualTo(403);
        assertThat(RawHttp.post(port, zero + "/ack", "{", INT, actor, "X-FleetRelay-Actor-Role: viewer").status())
                .as("internal ignores the actor").isEqualTo(400);
        assertThat(RawHttp.get(port, "/v1/devices", "Authorization: bearer dev-viewer-token").status()).isEqualTo(403);
        assertThat(RawHttp.get(port, "/v1/devices", "Authorization: Bearer  dev-viewer-token").status()).isEqualTo(403);
    }

    /** R0-3: header values are raw bytes; a UTF-8 actor id is stored as the same text Go stores. */
    @Test
    void headerValuesAreRawBytes() throws IOException {
        int port = app.port();
        register(port, "dutf");
        byte[] request = RawHttp.request("POST", "/v1/leases/acquire",
                "{\"device_id\":\"dutf\"}".getBytes(StandardCharsets.UTF_8), INT,
                "X-FleetRelay-Actor-ID: jos\u00c3\u00a9", "X-FleetRelay-Actor-Role: operator");
        RawHttp.Response r = RawHttp.exchange(port, request);
        assertThat(r.status()).isEqualTo(201);
        assertThat(r.text()).contains("\"operator_id\":\"jos\u00e9\"");
        try (ControlApiApplication.Running other = RawHttp.start(store, null,
                new Wiring.Tokens("t\u00f6k", "", ""), () -> {}, Clock.systemUTC())) {
            RawHttp.Response ok = RawHttp.exchange(other.port(), RawHttp.request("POST", "/v1/sessions", "{",
                    "X-FleetRelay-Internal-Token: t\u00c3\u00b6k"));
            assertThat(ok.status()).as("UTF-8 token bytes match").isEqualTo(400);
            RawHttp.Response latin = RawHttp.exchange(other.port(), RawHttp.request("POST", "/v1/sessions", "{",
                    "X-FleetRelay-Internal-Token: t\u00f6k"));
            assertThat(latin.status()).as("Latin-1 bytes do not").isEqualTo(403);
        }
    }

    /** V12: Go commits the status before Encode; a timestamp MarshalJSON rejects leaves an empty body. */
    @Test
    void unencodableBodyIsEmptyWithTheStatus() throws IOException {
        dev.fleetrelay.core.model.Command bad = new dev.fleetrelay.core.model.Command("c-24", "k", "op", "d", 1, "l", 1,
                "PAUSE_TASK", "{}", dev.fleetrelay.core.model.DeliveryPolicy.QUEUE_UNTIL,
                new dev.fleetrelay.core.json.GoTime.Value(Instant.parse("2030-01-01T00:00:00Z"), 24 * 3600),
                dev.fleetrelay.core.model.CommandStatus.PENDING_TRANSPORT, "",
                dev.fleetrelay.core.json.GoTime.utc(Instant.now()), dev.fleetrelay.core.json.GoTime.utc(Instant.now()));
        Store odd = intercept(store, "getCommand", args -> bad);
        try (ControlApiApplication.Running other = RawHttp.start(odd, null)) {
            RawHttp.Response r = RawHttp.get(other.port(), "/v1/commands/c-24", VIEW);
            assertThat(r.statusLine()).isEqualTo("HTTP/1.1 200 ");
            assertThat(r.header("Content-Length")).isEqualTo("0");
            assertThat(r.header("Content-Type")).isEqualTo("application/json");
            assertThat(r.body()).isEmpty();
        }
    }

    /** AM13 a (G2): capabilities decode into Go's backing array (measured on Go 1.26.8). */
    @Test
    void capabilitiesReuseGosBackingArray() throws IOException {
        int port = app.port();
        String[][] cases = {
            {"dg1", "\"device\":{\"device_id\":\"dg1\",\"capabilities\":[\"a\",\"b\"],\"capabilities\":[null]}",
                "[\"a\"]"},
            {"dg2", "\"device\":{\"device_id\":\"dg2\",\"capabilities\":[\"a\",\"b\",\"c\"]},\"device\":"
                + "{\"capabilities\":[\"x\"]},\"device\":{\"capabilities\":[null,null,null]}", "[\"x\",\"b\",\"c\"]"},
            {"dg3", "\"device\":{\"device_id\":\"dg3\",\"capabilities\":[\"a\",\"b\",\"c\"],\"capabilities\":"
                + "[\"x\"],\"capabilities\":[null,null,null]}", "[\"x\",\"b\",\"c\"]"},
            {"dg4", "\"device\":{\"device_id\":\"dg4\",\"capabilities\":[\"a\",\"b\"],\"capabilities\":[],"
                + "\"capabilities\":[null,null]}", "[\"\",\"\"]"},
            {"dg5", "\"device\":{\"device_id\":\"dg5\",\"capabilities\":[\"a\",\"b\"],\"capabilities\":null,"
                + "\"capabilities\":[null,null]}", "[\"\",\"\"]"},
            {"dg6", "\"device\":{\"device_id\":\"dg6\",\"capabilities\":[\"a\"],\"capabilities\":"
                + "[null,null,null,null,null]}", "[\"a\",\"\",\"\",\"\",\"\"]"},
            {"dg7", "\"device\":{\"device_id\":\"dg7\",\"capabilities\":[null]}", "[\"\"]"},
        };
        for (String[] c : cases) {
            RawHttp.Response r = RawHttp.post(port, "/v1/sessions", "{" + c[1] + ",\"gateway_id\":\"g\"}", INT);
            assertThat(r.status()).as(c[0]).isEqualTo(201);
        }
        String devices = RawHttp.get(port, "/v1/devices", VIEW).text();
        for (String[] c : cases) {
            assertThat(devices).as(c[0]).contains("\"device_id\":\"" + c[0] + "\",\"display_name\":\"\","
                    + "\"adapter_type\":\"\",\"capabilities\":" + c[2] + ",");
        }
    }

    /** AM13 b (G3): every unpaired surrogate in a decoded string is U+FFFD; valid pairs stay. */
    @Test
    void unpairedSurrogatesBecomeReplacementCharacters() throws IOException {
        int port = app.port();
        String[][] cases = {
            {"s\\ud800x", "s\ufffdx"}, {"t\\ud800\ud800\udc00", "t\ufffd\ud800\udc00"}, {"l\\udc00", "l\ufffd"},
            {"e\\ud800", "e\ufffd"}, {"p\\ud83d\\ude00", "p\ud83d\ude00"},
        };
        for (String[] c : cases) {
            RawHttp.Response r = RawHttp.post(port, "/v1/sessions",
                    "{\"device\":{\"device_id\":\"" + c[0] + "\",\"capabilities\":[\"" + c[0] + "\"]},"
                    + "\"gateway_id\":\"" + c[0] + "\"}", INT);
            assertThat(r.status()).as(c[0]).isEqualTo(201);
            assertThat(r.text()).as(c[0]).contains("\"device_id\":\"" + c[1] + "\"")
                    .contains("\"gateway_id\":\"" + c[1] + "\"");
        }
        String devices = RawHttp.get(port, "/v1/devices", VIEW).text();
        assertThat(devices).contains("\"device_id\":\"s\ufffdx\"").contains("\"capabilities\":[\"s\ufffdx\"]");
    }

    /**
     * R2-2 / V2-N-b1-1 (AM13 b): every decoded request string gets U+FFFD for an unpaired surrogate escape before any
     * store call, in every request type: session display_name and adapter_type, lease device_id, command
     * idempotency_key (a replay with the literal U+FFFD key is the same command), dispatched and ack gateway_id and
     * device_id, ack detail.
     */
    @Test
    void surrogatesInEveryRequestType() throws IOException {
        int port = app.port();
        RawHttp.Response session = RawHttp.post(port, "/v1/sessions", "{\"device\":{\"device_id\":\"sv\\ud800\","
                + "\"display_name\":\"n\\udc00\",\"adapter_type\":\"a\\ud800\",\"capabilities\":[\"PAUSE_TASK\"]},"
                + "\"gateway_id\":\"g\\udfff\"}", INT);
        assertThat(session.status()).as(session.text()).isEqualTo(201);
        String gen = RawHttp.json("session_generation", session);
        assertThat(RawHttp.get(port, "/v1/devices", VIEW).text())
                .contains("\"device_id\":\"sv\ufffd\",\"display_name\":\"n\ufffd\",\"adapter_type\":\"a\ufffd\"");

        RawHttp.Response lease = RawHttp.post(port, "/v1/leases/acquire", "{\"device_id\":\"sv\\udbff\"}", OP);
        assertThat(lease.status()).as(lease.text()).isEqualTo(201);
        assertThat(lease.text()).contains("\"device_id\":\"sv\ufffd\"");
        String leaseId = RawHttp.json("lease_id", lease);
        String epoch = RawHttp.json("lease_epoch", lease);

        String body = "{\"device_id\":\"sv\\ud800\",\"lease_id\":\"" + leaseId + "\",\"idempotency_key\":\"k\\ud800\","
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{\"s\":1},\"expires_at\":\"2030-01-01T00:00:00Z\"}";
        RawHttp.Response created = RawHttp.post(port, "/v1/commands", body, OP);
        assertThat(created.status()).as(created.text()).isEqualTo(201);
        // The payload stays verbatim (RawJson); a lone surrogate in it is the probe's "command surrogate payload"
        // step (PostgreSQL's jsonb refuses it: 500 on both).
        assertThat(created.text()).contains("\"idempotency_key\":\"k\ufffd\"").contains("\"device_id\":\"sv\ufffd\"");
        String id = RawHttp.json("command_id", created);
        RawHttp.Response replay = RawHttp.post(port, "/v1/commands", body.replace("k\\ud800", "k\ufffd"), OP);
        assertThat(replay.status()).as("the stored key is k U+FFFD").isEqualTo(200);
        assertThat(RawHttp.json("command_id", replay)).isEqualTo(id);

        Instant now = Instant.now();
        store.createAttempt(id, "g\ufffd", Long.parseLong(gen), now, now.plusSeconds(3600));
        String path = "/v1/commands/" + id;
        RawHttp.Response dispatched = RawHttp.post(port, path + "/dispatched", "{\"device_id\":\"sv\\udc00\","
                + "\"gateway_id\":\"g\\ud800\",\"session_generation\":" + gen + "}", INT);
        assertThat(dispatched.status()).as(dispatched.text()).isEqualTo(200);
        RawHttp.Response acked = RawHttp.post(port, path + "/ack", "{\"device_id\":\"sv\\ud800\",\"gateway_id\":"
                + "\"g\\udc00\",\"session_generation\":" + gen + ",\"lease_epoch\":" + epoch + ",\"device_sequence\":1,"
                + "\"result\":\"SUCCEEDED\",\"detail\":\"d\\ud800x\"}", INT);
        assertThat(acked.status()).as(acked.text()).isEqualTo(200);
        assertThat(acked.text()).contains("\"result_detail\":\"d\ufffdx\"").endsWith(",\"duplicate\":false}\n");
    }

    /**
     * R2-DEC-1: a UTF-16LE body that Go rejects for its raw 0x00 bytes (built so that a lenient byte scanner finds a
     * value end) is 400 and stores nothing; Jackson's encoding detection never sees it. Go answered 400 to both the
     * session and the lease body.
     */
    @Test
    void utf16BodyIsRejectedAndNothingIsStored() throws IOException {
        int port = app.port();
        byte[] session = "{\"device\":{\"device_id\":\"x16b\"},\"gateway_id\":\"\u4e22\"}\u2200\u7d00"
                .getBytes(StandardCharsets.UTF_16LE);
        assertThat(session).hasSize(100);
        RawHttp.Response r = RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions", session, INT));
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
        assertThat(RawHttp.get(port, "/v1/devices", VIEW).text()).isEqualTo(emptyDevicesBody());

        register(port, "x16g\u4e22");
        byte[] lease = "{\"ttl_seconds\":300,\"device_id\":\"x16g\u4e22\"}\u2200\u7d00".getBytes(StandardCharsets.UTF_16LE);
        RawHttp.Response l = RawHttp.exchange(port, RawHttp.request("POST", "/v1/leases/acquire", lease, OP));
        assertThat(l.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(l.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
        RawHttp.Response other = RawHttp.post(port, "/v1/leases/acquire", "{\"device_id\":\"x16g\u4e22\"}", INT,
                "X-FleetRelay-Actor-ID: other", "X-FleetRelay-Actor-Role: operator");
        assertThat(other.status()).as("no lease is held: " + other.text()).isEqualTo(201);
        for (byte[] body : new byte[][] {"{\"device_id\":\"x\"}".getBytes(StandardCharsets.UTF_16BE),
            "{\"device_id\":\"x\"}".getBytes(Charset.forName("UTF-32LE")), {'{', 0, '}'}, {'"', 'a', 0, '"'}}) {
            assertThat(RawHttp.exchange(port, RawHttp.request("POST", "/v1/leases/acquire", body, OP)).text())
                    .isEqualTo("{\"error\":\"invalid request\"}\n");
        }
    }

    /**
     * R0-3 / V2-R0-3: the operator id is the raw header bytes. Distinct invalid-UTF-8 ids stay distinct operators
     * (Go 409 for the second), and each invalid byte is written as Go's encoder writes it, \ufffd per byte. Memory
     * mode: Go's measured replies keep the IDs distinct. Durable mode: PostgreSQL refuses the bytes and Go's measured
     * reply is 500.
     */
    @Test
    void invalidUtf8ActorIdsStayDistinct() throws IOException {
        int port = app.port();
        register(port, "dact");
        RawHttp.Response a = actorLease(port, "dact", "z\u00ff");
        RawHttp.Response b = actorLease(port, "dact", "z\u00fe");
        RawHttp.Response replacement = actorLease(port, "dact", "z\u00ef\u00bf\u00bd");
        if (actorBytesRefused()) {
            assertThat(a.status()).isEqualTo(500);
            assertThat(a.text()).isEqualTo("{\"error\":\"internal error\"}\n");
            assertThat(b.status()).isEqualTo(500);
            assertThat(replacement.status()).as("valid U+FFFD is an ordinary operator").isEqualTo(201);
            return;
        }
        assertThat(a.status()).isEqualTo(201);
        assertThat(a.text()).contains("\"operator_id\":\"z\\ufffd\"");
        assertThat(b.status()).as("z\\xfe is another operator").isEqualTo(409);
        assertThat(replacement.status()).as("a raw U+FFFD is another operator").isEqualTo(409);
        register(port, "dact2");
        RawHttp.Response multi = actorLease(port, "dact2", "a\u00e2\u0082b\u00ed\u00a0\u0080");
        assertThat(multi.status()).isEqualTo(201);
        assertThat(multi.text()).contains("\"operator_id\":\"a\\ufffd\\ufffdb\\ufffd\\ufffd\\ufffd\"");
    }

    /** Durable mode: PostgreSQL refuses an operator id that is not UTF-8, as it refuses pgx's raw bytes. */
    boolean actorBytesRefused() {
        return false;
    }

    static RawHttp.Response actorLease(int port, String device, String actorLatin1) throws IOException {
        return RawHttp.exchange(port, RawHttp.request("POST", "/v1/leases/acquire",
                ("{\"device_id\":\"" + device + "\"}").getBytes(StandardCharsets.UTF_8), INT,
                "X-FleetRelay-Actor-ID: " + actorLatin1, "X-FleetRelay-Actor-Role: operator"));
    }

    /** V10: tokens are the raw environment bytes; a Latin-1 token matches its Latin-1 header bytes only. */
    @Test
    void tokensAreRawEnvironmentBytes() throws IOException {
        try (ControlApiApplication.Running other = RawHttp.start(store, null,
                new Wiring.Tokens(new byte[] {'t', (byte) 0xf6, 'k'}, null, null), () -> {}, Clock.systemUTC())) {
            assertThat(RawHttp.exchange(other.port(), RawHttp.request("POST", "/v1/sessions", "{",
                    "X-FleetRelay-Internal-Token: t\u00f6k")).status()).as("Latin-1 bytes match").isEqualTo(400);
            assertThat(RawHttp.exchange(other.port(), RawHttp.request("POST", "/v1/sessions", "{",
                    "X-FleetRelay-Internal-Token: t\u00c3\u00b6k")).status()).as("UTF-8 bytes do not").isEqualTo(403);
            assertThat(RawHttp.exchange(other.port(), RawHttp.request("POST", "/v1/sessions", "{",
                    "X-FleetRelay-Internal-Token: t\u00ef\u00bf\u00bdk")).status()).as("nor U+FFFD").isEqualTo(403);
        }
    }

    /**
     * D-20 closed (P3-4): ill-formed UTF-8 inside a request string decodes as Go decodes it, one U+FFFD per byte that
     * does not start a valid sequence, and the request succeeds (until P3-4 these four inputs were 400). The same
     * inputs are rows of {@code restDecodeRowsMatchGo}. Inside {@code payload} (a {@code json.RawMessage}, which Go
     * keeps byte for byte) Java still refuses: the recorded, fail-closed {@code rest-raw-invalid-utf8} row.
     */
    @Test
    void invalidUtf8BecomesReplacementCharacters() throws IOException {
        int port = app.port();
        byte[][] bad = {{'u', (byte) 0xff, '1'}, {'o', (byte) 0xc0, (byte) 0xaf, '1'},
            {(byte) 0xed, (byte) 0xa0, (byte) 0x80}, {(byte) 0xf4, (byte) 0x90, (byte) 0x80, (byte) 0x80}};
        String[] want = {"u\ufffd1", "o\ufffd\ufffd1", "\ufffd\ufffd\ufffd", "\ufffd\ufffd\ufffd\ufffd"};
        for (int i = 0; i < bad.length; i++) {
            RawHttp.Response r = RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions", session(bad[i]), INT));
            assertThat(r.statusLine()).as(want[i]).isEqualTo("HTTP/1.1 201 ");
            assertThat(r.text()).as(want[i]).contains("\"device_id\":\"" + want[i] + "\",\"gateway_id\":\"g\"");
        }
        RawHttp.Response ok = RawHttp.exchange(port, RawHttp.request("POST", "/v1/sessions",
                session("\u00e9".getBytes(StandardCharsets.UTF_8)), INT));
        assertThat(ok.status()).isEqualTo(201);
        assertThat(ok.text()).contains("\"device_id\":\"\u00e9\"");
        String devices = RawHttp.get(port, "/v1/devices", VIEW).text();
        for (String w : want) {
            assertThat(devices).contains("\"device_id\":\"" + w + "\",\"display_name\":\"\"");
        }

        register(port, "dutf");
        String leaseId = RawHttp.json("lease_id", lease(port, "dutf"));
        byte[] head = ("{\"device_id\":\"dutf\",\"lease_id\":\"" + leaseId + "\",\"idempotency_key\":\"k-utf\","
                + "\"command_type\":\"PAUSE_TASK\",\"payload\":{\"s\":\"a").getBytes(StandardCharsets.UTF_8);
        byte[] body = concat(head, new byte[] {(byte) 0xff},
                "b\"},\"expires_at\":\"2030-01-01T00:00:00Z\"}".getBytes(StandardCharsets.UTF_8));
        RawHttp.Response raw = RawHttp.exchange(port, RawHttp.request("POST", "/v1/commands", body, OP));
        assertThat(raw.statusLine()).as("payload keeps the fail-closed row").isEqualTo("HTTP/1.1 400 ");
        assertThat(raw.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
    }

    private static byte[] concat(byte[]... parts) {
        int n = 0;
        for (byte[] p : parts) {
            n += p.length;
        }
        byte[] out = new byte[n];
        int at = 0;
        for (byte[] p : parts) {
            System.arraycopy(p, 0, out, at, p.length);
            at += p.length;
        }
        return out;
    }

    private static byte[] session(byte[] deviceId) {
        byte[] head = "{\"device\":{\"device_id\":\"".getBytes(StandardCharsets.US_ASCII);
        byte[] tail = "\"},\"gateway_id\":\"g\"}".getBytes(StandardCharsets.US_ASCII);
        byte[] out = new byte[head.length + deviceId.length + tail.length];
        System.arraycopy(head, 0, out, 0, head.length);
        System.arraycopy(deviceId, 0, out, head.length, deviceId.length);
        System.arraycopy(tail, 0, out, head.length + deviceId.length, tail.length);
        return out;
    }

    /**
     * Go accepts every case here within the 1 MiB body. Names match Go: since P2-11, GoJson's REST and Unmarshal
     * mappers allow names up to 32 MiB, so names of 50 001 ASCII, 50 001 two-byte and 25 001 four-byte characters are
     * accepted as Go accepts them. Numbers: D-21 is closed by P3-4 (the REST reader and the shared mapper accept
     * numbers up to the 1 MiB body cap), so 10 001 digits now get Go's 201 where they used to get 400; the row stays
     * so the inventory's D-21 citation still points at a test. Longer numbers are rows of {@code restDecodeRowsMatchGo}.
     */
    @Test
    void jsonNameAndNumberLimits() throws IOException {
        int port = app.port();
        register(port, "dlim");
        String leaseId = RawHttp.json("lease_id", lease(port, "dlim"));
        String[][] payloads = {
            {"{\"" + "k".repeat(50_000) + "\":1}", "201"}, {"{\"" + "k".repeat(50_001) + "\":1}", "201"},
            {"{\"n\":" + "1".repeat(10_000) + "}", "201"}, {"{\"n\":" + "1".repeat(10_001) + "}", "201"},
            {"{\"" + "\u00e9".repeat(50_000) + "\":1}", "201"}, {"{\"" + "\u00e9".repeat(50_001) + "\":1}", "201"},
            {"{\"" + "\ud83d\ude00".repeat(25_000) + "\":1}", "201"},
            {"{\"" + "\ud83d\ude00".repeat(25_001) + "\":1}", "201"},
        };
        int i = 0;
        for (String[] p : payloads) {
            RawHttp.Response r = RawHttp.post(port, "/v1/commands",
                    commandBody("dlim", leaseId, "k-lim-" + i++, p[0], "2030-01-01T00:00:00Z"), OP);
            assertThat(r.status()).as(p[1] + " " + p[0].length()).isEqualTo(Integer.parseInt(p[1]));
            if (r.status() == 400) {
                assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
            }
        }
    }

    /**
     * P3-4: request decoding as Go's {@code encoding/json} does it, end to end. The script of
     * {@code decodehttpgen.go.txt} (field-name fold, repeated keys, ill-formed UTF-8, number lengths up to and past
     * the body cap, a reply over 1 MiB; every {@code rest-*} row of the core table as it is and after a complete
     * request; then a GET of every created command and the device list) runs against Go's real handler and against
     * this app with the same store kind and the same fixed clock; every status and every reply body must be equal as
     * bytes after the UUID replacement. Only {@link DecodeReplay#FAIL_CLOSED} differs: Java refuses a raw payload with
     * ill-formed UTF-8 (recorded).
     */
    @Test
    void restDecodeRowsMatchGo() throws Exception {
        tools.jackson.databind.JsonNode go = goDecodeHttp();
        assertThat(go.get("clock").asString()).isEqualTo(DecodeReplay.CLOCK.toString());
        assertThat(DecodeReplay.rowCoverageProblems(go)).as("core rows without their HTTP steps").isEmpty();
        try (ControlApiApplication.Running fixed = RawHttp.start(store, null, RawHttp.DEV_TOKENS, () -> store.ping(),
                Clock.fixed(DecodeReplay.CLOCK, ZoneOffset.UTC))) {
            DecodeReplay replay = new DecodeReplay(fixed.port(), store);
            replay.run(go);
            assertThat(replay.problems).as("replies that differ from Go").isEmpty();
            assertThat(replay.failClosed).containsExactlyInAnyOrderElementsOf(DecodeReplay.FAIL_CLOSED);
            assertThat(replay.compared).isGreaterThan(300);
        }
    }

    /** Presence false for every device. */
    static Presence offline() {
        return deviceId -> false;
    }
}
