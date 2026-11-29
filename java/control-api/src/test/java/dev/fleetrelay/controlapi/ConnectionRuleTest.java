package dev.fleetrelay.controlapi;

import static org.assertj.core.api.Assertions.assertThat;

import dev.fleetrelay.core.memory.MemoryStore;
import java.nio.charset.StandardCharsets;
import java.util.List;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

/**
 * Go's {@code chunkWriter.writeHeader} rules as ControlFilter reproduces them, with the outcomes measured on the Go
 * binary (build/diagnostics/scratch-v4/out/go_tail.json, review-filter/out/go_mutation_expect.out), and the
 * out-of-probe Tomcat differences D-10, D-11 and D-12 pinned with the bytes measured on the jar.
 */
class ConnectionRuleTest {

    static final String INT = "X-FleetRelay-Internal-Token: dev-internal-only";
    static final String OP = "Authorization: Bearer dev-operator-token";
    static final int BIG = 300 * 1024;
    static final int SMALL = 100 * 1024;

    /** Tomcat 11.0.27's ErrorReportValve page for a bare 400 (ErrorMvcAutoConfiguration excluded, AM7). */
    static final String TOMCAT_400 = "<!doctype html><html lang=\"en\"><head><title>HTTP Status 400 – Bad Request"
            + "</title><style type=\"text/css\">body {font-family:Tahoma,Arial,sans-serif;} h1, h2, h3, b "
            + "{color:white;background-color:#525D76;} h1 {font-size:22px;} h2 {font-size:16px;} h3 {font-size:14px;} "
            + "p {font-size:12px;} a {color:black;} .line {height:1px;background-color:#525D76;border:none;}</style>"
            + "</head><body><h1>HTTP Status 400 – Bad Request</h1></body></html>";

    /** The same valve page for another status (417 is 449 bytes, 501 is 443 bytes, measured on the jar). */
    static String tomcatPage(int code, String reason) {
        return TOMCAT_400.replace("400 \u2013 Bad Request", code + " \u2013 " + reason);
    }

    private static ControlApiApplication.Running app;

    @BeforeAll
    static void start() {
        app = RawHttp.start(new MemoryStore(), null);
    }

    @AfterAll
    static void stop() {
        app.close();
    }

    record Case(String name, byte[] request, int status, boolean close, List<String> interim, boolean expect) {}

    static String session(String device) {
        return "{\"device\":{\"device_id\":\"" + device + "\"},\"gateway_id\":\"g\"}";
    }

    static byte[] withTrailing(String value, int n) {
        byte[] v = value.getBytes(StandardCharsets.UTF_8);
        byte[] out = new byte[v.length + n];
        System.arraycopy(v, 0, out, 0, v.length);
        java.util.Arrays.fill(out, v.length, out.length, (byte) ' ');
        return out;
    }

    static byte[] xs(int n) {
        byte[] out = new byte[n];
        java.util.Arrays.fill(out, (byte) 'x');
        return out;
    }

    static byte[] chunkedRequest(String method, String path, byte[] body, String... headers) {
        String[] all = new String[headers.length + 1];
        System.arraycopy(headers, 0, all, 0, headers.length);
        all[headers.length] = "Transfer-Encoding: chunked";
        return RawHttp.request(method, path, RawHttp.chunked(body), all);
    }

    /** Sends a request, checks status, Connection field and that the connection state agrees with it. */
    private static RawHttp.Response check(Case c) throws Exception {
        String method = new String(c.request(), 0, 4, StandardCharsets.US_ASCII).trim();
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            RawHttp.Response r;
            if (c.expect()) {
                int split = indexOf(c.request(), "\r\n\r\n".getBytes(StandardCharsets.US_ASCII)) + 4;
                byte[] body = java.util.Arrays.copyOfRange(c.request(), split, c.request().length);
                conn.send(java.util.Arrays.copyOfRange(c.request(), 0, split));
                if (conn.readable(1000)) {
                    r = conn.read(method, () -> conn.send(body));
                    if (r.interim().isEmpty()) {
                        conn.sendAsync(body); // AM9: the client keeps sending the announced body
                    }
                } else {
                    conn.send(body);
                    r = conn.read(method);
                }
            } else {
                conn.sendAsync(c.request());
                r = conn.read(method);
            }
            assertThat(r.status()).as(c.name()).isEqualTo(c.status());
            assertThat(r.close()).as(c.name() + " Connection: close").isEqualTo(c.close());
            assertThat(r.count("Connection")).as(c.name()).isLessThanOrEqualTo(1);
            assertThat(r.interim()).as(c.name()).isEqualTo(c.interim());
            assertThat(conn.closedWithinOneSecond()).as(c.name() + " closed").isEqualTo(c.close());
            return r;
        }
    }

    private static int indexOf(byte[] data, byte[] needle) {
        outer:
        for (int i = 0; i + needle.length <= data.length; i++) {
            for (int j = 0; j < needle.length; j++) {
                if (data[i + j] != needle[j]) {
                    continue outer;
                }
            }
            return i;
        }
        return -1;
    }

    @Test
    void bodyAndConnectionOutcomesMatchGo() throws Exception {
        String cap = "\"" + "a".repeat((1 << 20) - 1) + "\"";
        check(new Case("cap-over", RawHttp.request("POST", "/v1/sessions", cap, INT), 400, true, List.of(), false));
        check(new Case("trail-big", RawHttp.request("POST", "/v1/sessions", withTrailing(session("c1"), (1 << 20) + 1), INT),
                201, true, List.of(), false));
        check(new Case("trail-small", RawHttp.request("POST", "/v1/sessions", withTrailing(session("c2"), SMALL), INT),
                201, false, List.of(), false));
        check(new Case("reject-big", RawHttp.request("POST", "/v1/sessions", xs(BIG)), 403, true, List.of(), false));
        check(new Case("reject-small", RawHttp.request("POST", "/v1/sessions", xs(SMALL)), 403, false, List.of(), false));
        check(new Case("chunk-big", chunkedRequest("POST", "/v1/sessions", withTrailing(session("c3"), BIG), INT),
                201, true, List.of(), false));
        check(new Case("chunk-small", chunkedRequest("POST", "/v1/sessions", withTrailing(session("c4"), SMALL), INT),
                201, false, List.of(), false));
        check(new Case("chunk-reject-big", chunkedRequest("POST", "/v1/sessions", xs(BIG)), 403, true, List.of(), false));
        check(new Case("nope-big", RawHttp.request("POST", "/nope", xs(BIG)), 404, true, List.of(), false));
        check(new Case("nope-small", RawHttp.request("POST", "/nope", xs(SMALL)), 404, false, List.of(), false));
        check(new Case("put-big", RawHttp.request("PUT", "/v1/devices", xs(BIG)), 405, true, List.of(), false));
        check(new Case("put-small", RawHttp.request("PUT", "/v1/devices", xs(SMALL)), 405, false, List.of(), false));
        RawHttp.Response dbl = check(new Case("dbl-big", RawHttp.request("POST", "//healthz", xs(BIG)), 307, true,
                List.of(), false));
        assertThat(dbl.header("Content-Length")).isEqualTo("0");
        check(new Case("dbl-small", RawHttp.request("POST", "//healthz", xs(SMALL)), 307, false, List.of(), false));
    }

    @Test
    void expectContinueOutcomesMatchGo() throws Exception {
        assertThat(RawHttp.post(app.port(), "/v1/sessions", session("dexp"), INT).status()).isEqualTo(201);
        check(new Case("expect-healthz", RawHttp.request("GET", "/healthz", xs(10), "Expect: 100-continue"),
                200, true, List.of(), true));
        check(new Case("expect-nope", RawHttp.request("POST", "/nope", xs(10240), "Expect: 100-continue"),
                404, true, List.of(), true));
        check(new Case("expect-lease-exact", RawHttp.request("POST", "/v1/leases/acquire",
                "{\"device_id\":\"dexp\"}", OP, "Expect: 100-continue"), 201, false, List.of("HTTP/1.1 100 "), true));
        check(new Case("expect-lease-trail", RawHttp.request("POST", "/v1/leases/acquire",
                withTrailing("{\"device_id\":\"dexp\"}", SMALL), OP, "Expect: 100-continue"), 201, true,
                List.of("HTTP/1.1 100 "), true));
        check(new Case("expect-session-trail", RawHttp.request("POST", "/v1/sessions",
                withTrailing(session("dexs"), SMALL), INT, "Expect: 100-continue"), 201, false,
                List.of("HTTP/1.1 100 "), true));
    }

    /** Go's MaxBytesReader: a 1 MiB value is fine; one more byte after it hits the cap (201 plus close). */
    @Test
    void capEdge() throws Exception {
        String prefix = "{\"device\":{\"device_id\":\"edge1\",\"display_name\":\"";
        String suffix = "\"},\"gateway_id\":\"g\"}";
        String exact = prefix + "n".repeat((1 << 20) - prefix.length() - suffix.length()) + suffix;
        assertThat(exact.length()).isEqualTo(1 << 20);
        check(new Case("cap exactly 1 MiB", RawHttp.request("POST", "/v1/sessions", exact, INT), 201, false,
                List.of(), false));
        String edge2 = exact.replace("edge1", "edge2");
        check(new Case("cap plus one", RawHttp.request("POST", "/v1/sessions", withTrailing(edge2, 1), INT), 201, true,
                List.of(), false));
    }

    /** D-10: a malformed chunk is answered by Tomcat's own 400 (Go: the handler's response plus close). */
    @Test
    void malformedChunkIsTomcats400() throws Exception {
        byte[] bad = "POST /nope HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\nzz\r\nabc\r\n0\r\n\r\n"
                .getBytes(StandardCharsets.US_ASCII);
        RawHttp.Response r = RawHttp.exchange(app.port(), bad);
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(r.header("Content-Type")).isEqualTo("text/html;charset=utf-8");
        assertThat(r.header("Content-Language")).isEqualTo("en");
        assertThat(r.close()).isTrue();
        assertThat(r.text()).isEqualTo(TOMCAT_400);
        byte[] badSession = ("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nTransfer-Encoding: chunked\r\n\r\n"
                + "zz\r\nabc\r\n0\r\n\r\n").getBytes(StandardCharsets.US_ASCII);
        RawHttp.Response s = RawHttp.exchange(app.port(), badSession);
        assertThat(s.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(s.text()).isEqualTo(TOMCAT_400);
    }

    /**
     * D-11: HTTP/1.0 gets an HTTP/1.1 status line; without keep-alive Tomcat also writes Connection: close (Go:
     * HTTP/1.0, no field, then closes). With Connection: keep-alive both answer keep-alive and stay open.
     */
    @Test
    void http10() throws Exception {
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            conn.send("GET /healthz HTTP/1.0\r\nHost: x\r\nConnection: keep-alive\r\n\r\n"
                    .getBytes(StandardCharsets.US_ASCII));
            RawHttp.Response r = conn.read("GET");
            assertThat(r.statusLine()).isEqualTo("HTTP/1.1 200 ");
            assertThat(r.header("Connection")).isEqualTo("keep-alive");
            assertThat(conn.closedWithinOneSecond()).isFalse();
        }
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            conn.send("GET /healthz HTTP/1.0\r\nHost: x\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
            RawHttp.Response r = conn.read("GET");
            assertThat(r.statusLine()).isEqualTo("HTTP/1.1 200 ");
            assertThat(r.header("Connection")).isEqualTo("close");
            assertThat(r.text()).isEqualTo("{\"status\":\"ok\"}\n");
            assertThat(conn.closedWithinOneSecond()).isTrue();
        }
    }

    /** D-12 (AM11): request line plus headers up to 64 KiB are served; over 64 KiB Tomcat answers 400 and closes. */
    @Test
    void headerLimitIs64KiB() throws Exception {
        RawHttp.Response under = RawHttp.get(app.port(), "/healthz", "X-Pad: " + "a".repeat(63 * 1024));
        assertThat(under.statusLine()).isEqualTo("HTTP/1.1 200 ");
        assertThat(under.header("Connection")).isNull();
        RawHttp.Response over = RawHttp.get(app.port(), "/healthz", "X-Pad: " + "a".repeat(65 * 1024));
        assertThat(over.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(over.close()).isTrue();
        assertThat(over.text()).isEqualTo(TOMCAT_400);
    }

    /** R0-2: Expect with a chunked body on a mutation route; Go sees the end of the body and keeps the connection. */
    @Test
    void expectWithChunkedBodyKeepsTheConnection() throws Exception {
        assertThat(RawHttp.post(app.port(), "/v1/sessions", session("dexc"), INT).status()).isEqualTo(201);
        byte[] chunkedExpect = chunkedRequest("POST", "/v1/leases/acquire",
                "{\"device_id\":\"dexc\"}".getBytes(StandardCharsets.UTF_8), OP, "Expect: 100-continue");
        check(new Case("expect-lease-chunked", chunkedExpect, 201, false, List.of("HTTP/1.1 100 "), true));
    }

    /** V11: Content-Length 0 with Expect: Go's body is NoBody, so no 100 Continue is sent. */
    @Test
    void expectWithEmptyBodySendsNoInterim() throws Exception {
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            conn.send(("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nExpect: 100-continue\r\n"
                    + "Content-Length: 0\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
            RawHttp.Response r = conn.read("POST");
            assertThat(r.interim()).isEmpty();
            assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
        }
        // Neither Content-Length nor Transfer-Encoding: Go's body is NoBody too (build/diagnostics/r3v/filter/evidence.txt)
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            conn.send(("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nExpect: 100-continue\r\n\r\n")
                    .getBytes(StandardCharsets.US_ASCII));
            RawHttp.Response r = conn.read("POST");
            assertThat(r.interim()).isEmpty();
            assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
        }
    }

    /**
     * Go's writeHeader on an internal route (the same *Request, Body replaced by decode) discards up to 256K+1 bytes:
     * exactly 262144 unread keeps the connection, 262145 closes; a mutation route (r.WithContext copy) closes at
     * 262144 (build/diagnostics/r3v/scanner/repro.json R1, controls 262143 and 262145).
     */
    @Test
    void internalRouteUnreadThresholdIsGos() throws Exception {
        String s = session("dthr");
        byte[] value = withTrailing(s, 512 - s.length());
        for (int[] c : new int[][] {{262144, 0}, {262145, 1}}) {
            byte[] body = withTrailing(new String(value, StandardCharsets.UTF_8), c[0]);
            check(new Case("internal unread " + c[0], RawHttp.request("POST", "/v1/sessions", body, INT), 201,
                    c[1] == 1, List.of(), false));
        }
        String lease = "{\"device_id\":\"dthr\"}";
        byte[] lv = withTrailing(lease, 512 - lease.length());
        check(new Case("mutation unread 262144", RawHttp.request("POST", "/v1/leases/acquire",
                withTrailing(new String(lv, StandardCharsets.UTF_8), 262144), OP), 201, true, List.of(), false));
    }

    /** V1: a reply over 2048 bytes that Go closes keeps Go's chunked framing (HEAD has neither field). */
    @Test
    void closedLargeReplyStaysChunked() throws Exception {
        String big = "{\"device\":{\"device_id\":\"dbig\",\"display_name\":\"" + "x".repeat(2100)
                + "\"},\"gateway_id\":\"g\"}";
        assertThat(RawHttp.post(app.port(), "/v1/sessions", big, INT).status()).isEqualTo(201);
        String view = "Authorization: Bearer dev-viewer-token";
        RawHttp.Response get = check(new Case("big-unread", RawHttp.request("GET", "/v1/devices", xs(BIG), view),
                200, true, List.of(), false));
        assertThat(get.header("Transfer-Encoding")).isEqualTo("chunked");
        assertThat(get.header("Content-Length")).isNull();
        assertThat(get.header("Trailer")).isNull();
        RawHttp.Response head = check(new Case("big-unread HEAD", RawHttp.request("HEAD", "/v1/devices", xs(BIG),
                view), 200, true, List.of(), false));
        assertThat(head.header("Transfer-Encoding")).isNull();
        assertThat(head.header("Content-Length")).isNull();
        RawHttp.Response expect = check(new Case("expect-big", RawHttp.request("GET", "/v1/devices", xs(10), view,
                "Expect: 100-continue"), 200, true, List.of(), true));
        assertThat(expect.header("Transfer-Encoding")).isEqualTo("chunked");
    }

    /**
     * D-13: on HTTP/1.1 an Expect value that is not exactly 100-continue, or an empty one, is answered by Tomcat's
     * 417 page (449 bytes, no Connection field, then close). Go: "something" gets 417 with an empty body and
     * Connection: close; an empty value is served; "100-continue, foo" (a token list holding 100-continue) gets the
     * interim 100 and then 201 (build/diagnostics/round-3/d19b.json).
     */
    @Test
    void otherExpectationsAreTomcats417() throws Exception {
        for (String expect : new String[] {"Expect: something", "Expect: ", "Expect: 100-continue, foo"}) {
            RawHttp.Response r = RawHttp.exchange(app.port(),
                    RawHttp.request("POST", "/v1/sessions", session("dx417"), INT, expect));
            assertThat(r.statusLine()).as(expect).isEqualTo("HTTP/1.1 417 ");
            assertThat(r.header("Content-Type")).isEqualTo("text/html;charset=utf-8");
            assertThat(r.text()).isEqualTo(tomcatPage(417, "Expectation Failed"));
            assertThat(r.header("Connection")).as(expect).isNull();
        }
    }

    /**
     * R2-W2: Go's conn.serve answers any non-empty Expect without the 100-continue token with 417, Connection: close,
     * Content-Length: 0 and a close before the handler, whatever the version; ControlFilter does the same for
     * HTTP/1.0 (Tomcat checks Expect only on HTTP/1.1). Go: "HTTP/1.0 417 Expectation Failed", Connection: close,
     * Content-Length: 0, empty body; the status-line version is D-11 (build/diagnostics/round-3/d19b.json).
     */
    @Test
    void http10ExpectationsAreGos417() throws Exception {
        for (String[] c : new String[][] {{"POST", "/v1/sessions", "Expect: something"},
            {"POST", "/v1/sessions", "Expect: foo"}, {"GET", "/nope", "Expect: foo"}}) {
            String body = c[0].equals("POST") ? session("d10x") : "";
            byte[] req = (c[0] + " " + c[1] + " HTTP/1.0\r\nHost: x\r\n" + INT + "\r\n" + c[2] + "\r\nContent-Length: "
                    + body.length() + "\r\n\r\n" + body).getBytes(StandardCharsets.US_ASCII);
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed(req, closed);
            assertThat(r.statusLine()).as(c[2]).isEqualTo("HTTP/1.1 417 ");
            assertThat(r.header("Connection")).isEqualTo("close");
            assertThat(r.header("Content-Length")).isEqualTo("0");
            assertThat(r.header("Content-Type")).isNull();
            assertThat(r.body()).isEmpty();
            assertThat(closed[0]).isTrue();
        }
        assertThat(RawHttp.get(app.port(), "/v1/devices", "Authorization: Bearer dev-viewer-token").text())
                .as("the handler never ran").doesNotContain("d10x");
        // HEAD: Go's 417 has no Content-Length (build/diagnostics/r3v/critic/t1.jsonl 'HEAD Expect foo')
        boolean[] headClosed = new boolean[1];
        RawHttp.Response head = rawClosed(("HEAD /healthz HTTP/1.0\r\nHost: x\r\nExpect: foo\r\n\r\n")
                .getBytes(StandardCharsets.US_ASCII), headClosed);
        assertThat(head.statusLine()).isEqualTo("HTTP/1.1 417 ");
        assertThat(head.header("Content-Length")).isNull();
        assertThat(head.header("Connection")).isEqualTo("close");
        assertThat(headClosed[0]).isTrue();
        for (String expect : new String[] {"Expect: 100-continue", "Expect: foo 100-continue", "Expect: "}) {
            String body = session("d10ok");
            byte[] req = ("POST /v1/sessions HTTP/1.0\r\nHost: x\r\n" + INT + "\r\n" + expect + "\r\nContent-Length: "
                    + body.length() + "\r\n\r\n" + body).getBytes(StandardCharsets.US_ASCII);
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed(req, closed);
            assertThat(r.status()).as("Go serves HTTP/1.0 " + expect).isEqualTo(201);
            assertThat(r.interim()).isEmpty();
        }
    }

    /** Go's hasToken: ASCII case-insensitive, bounded by space, comma or tab. */
    @Test
    void expectTokenMatchingIsGos() {
        assertThat(ControlFilter.hasToken("100-continue", "100-continue")).isTrue();
        assertThat(ControlFilter.hasToken("100-Continue", "100-continue")).isTrue();
        assertThat(ControlFilter.hasToken("foo 100-continue", "100-continue")).isTrue();
        assertThat(ControlFilter.hasToken("foo,100-continue", "100-continue")).isTrue();
        assertThat(ControlFilter.hasToken("100-continue\tfoo", "100-continue")).isTrue();
        assertThat(ControlFilter.hasToken("x100-continue", "100-continue")).isFalse();
        assertThat(ControlFilter.hasToken("100-continuex", "100-continue")).isFalse();
        assertThat(ControlFilter.hasToken("100-continue;q=1", "100-continue")).isFalse();
        assertThat(ControlFilter.hasToken("100-\u212Aontinue", "100-continue")).isFalse();
        assertThat(ControlFilter.hasToken("", "100-continue")).isFalse();
    }

    /**
     * V11/R2-V11 (f): HTTP/0.9. Tomcat serves it and writes only the body; Go's readRequest rejects the request line.
     * ControlFilter writes Go's exact bytes, so the reply is Go's (build/diagnostics/round-3/d19b.json). Its own app: a
     * Tomcat processor that served HTTP/0.9 keeps that flag when it is reused for a request whose request line fails
     * to parse, and then writes the valve page with no status line (D-19).
     */
    @Test
    void http09GetsGosMalformedRequestReply() throws Exception {
        try (ControlApiApplication.Running own = RawHttp.start(new MemoryStore(), null)) {
            for (String target : new String[] {"/healthz", "/nope", "/v1/devices"}) {
                byte[][] reply = rawAll(own.port(), ("GET " + target + "\r\n").getBytes(StandardCharsets.US_ASCII));
                assertThat(new String(reply[0], StandardCharsets.ISO_8859_1)).as(target).isEqualTo(
                        "HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\n"
                                + "\r\n400 Bad Request");
                assertThat(reply[1][0]).as(target + " closed").isEqualTo((byte) 1);
            }
            byte[][] after = rawAll(own.port(), "GET /healthz http/1.1\r\nHost: x\r\n\r\n"
                    .getBytes(StandardCharsets.US_ASCII));
            assertThat(new String(after[0], StandardCharsets.UTF_8)).as("reused HTTP/0.9 processor")
                    .isEqualTo(TOMCAT_400);
        }
    }

    /**
     * Every byte the server sends until it closes or is quiet for 1.5 s; {@code [1][0]} is 1 when it closed.
     */
    static byte[][] rawAll(byte[] request) throws Exception {
        return rawAll(app.port(), request);
    }

    static byte[][] rawAll(int port, byte[] request) throws Exception {
        try (java.net.Socket socket = new java.net.Socket(java.net.InetAddress.getLoopbackAddress(), port)) {
            socket.getOutputStream().write(request);
            socket.getOutputStream().flush();
            socket.setSoTimeout(1500);
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[8192];
            boolean closed = false;
            try {
                for (int n; (n = socket.getInputStream().read(buf)) != -1; ) {
                    out.write(buf, 0, n);
                }
                closed = true;
            } catch (java.net.SocketTimeoutException e) {
                closed = false;
            } catch (java.io.IOException e) {
                closed = true;
            }
            return new byte[][] {out.toByteArray(), {(byte) (closed ? 1 : 0)}};
        }
    }

    /** A reply's raw bytes as UTF-8 text (fields are ASCII) with the Date field value blanked. */
    static String undated(byte[] raw) {
        return new String(raw, StandardCharsets.UTF_8).replaceAll("Date: [^\r]*\r\n", "Date: X\r\n");
    }

    /**
     * D-14: CONNECT is answered by Tomcat's 501 page before any filter. Go: the mux's 405 "Method Not Allowed" for a
     * known path, and 404 "404 page not found" (connection kept) for an unknown path and for the authority-form
     * target {@code x:443} (build/diagnostics/round-3/d19b.json).
     */
    @Test
    void connectIsTomcats501() throws Exception {
        for (String request : new String[] {"CONNECT /healthz HTTP/1.1\r\nHost: x\r\n\r\n",
            "CONNECT /nope HTTP/1.1\r\nHost: x\r\n\r\n", "CONNECT x:443 HTTP/1.1\r\nHost: x:443\r\n\r\n"}) {
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed(request.getBytes(StandardCharsets.US_ASCII), closed);
            assertThat(r.statusLine()).as(request).isEqualTo("HTTP/1.1 501 ");
            assertThat(r.close()).isTrue();
            assertThat(r.text()).isEqualTo(tomcatPage(501, "Not Implemented"));
            assertThat(closed[0]).isTrue();
        }
    }

    /** D-15: request targets Tomcat cannot accept: raw non-ASCII bytes, '#', %00, '..' above the root. */
    @Test
    void unacceptableTargetsAreTomcats400() throws Exception {
        for (String target : new String[] {"/healthz?a=\u00c3\u00a9", "/n\u00c3\u00a9", "/healthz#x", "/nope%00",
            "/../healthz"}) {
            byte[] req = ("GET " + target + " HTTP/1.1\r\nHost: x\r\n\r\n").getBytes(StandardCharsets.ISO_8859_1);
            RawHttp.Response r = RawHttp.exchange(app.port(), req);
            assertThat(r.statusLine()).as(target).isEqualTo("HTTP/1.1 400 ");
            assertThat(r.text()).as(target).isEqualTo(TOMCAT_400);
            assertThat(r.close()).isTrue();
        }
    }

    /** D-16: two equal Content-Length fields are a Tomcat 400 (Go merges them and answers 201). */
    @Test
    void duplicateContentLengthIsTomcats400() throws Exception {
        String body = session("ddup");
        byte[] req = ("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nContent-Length: " + body.length()
                + "\r\nContent-Length: " + body.length() + "\r\n\r\n" + body).getBytes(StandardCharsets.US_ASCII);
        RawHttp.Response r = RawHttp.exchange(app.port(), req);
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(r.text()).isEqualTo(TOMCAT_400);
    }

    /**
     * D-17: Transfer-Encoding plus Content-Length is served chunked, then Tomcat closes, as RFC 9112 section 6.1
     * requires (MUST close) and section 6.3 item 3 describes; Go stays open.
     */
    @Test
    void transferEncodingWithContentLengthCloses() throws Exception {
        byte[] body = RawHttp.chunked(session("dtecl").getBytes(StandardCharsets.UTF_8));
        byte[] head = ("POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nContent-Length: 5\r\n"
                + "Transfer-Encoding: chunked\r\n\r\n").getBytes(StandardCharsets.US_ASCII);
        byte[] req = new byte[head.length + body.length];
        System.arraycopy(head, 0, req, 0, head.length);
        System.arraycopy(body, 0, req, head.length, body.length);
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            conn.send(req);
            RawHttp.Response r = conn.read("POST");
            assertThat(r.status()).isEqualTo(201);
            assertThat(r.close()).isTrue();
            assertThat(conn.closedWithinOneSecond()).isTrue();
        }
    }

    /** One raw request on a new connection; the reply and whether the server closed within 1 s. */
    private static RawHttp.Response rawClosed(byte[] request, boolean[] closed) throws Exception {
        try (RawHttp.Conn conn = new RawHttp.Conn(app.port())) {
            conn.sendAsync(request);
            RawHttp.Response r = conn.read(new String(request, 0, 4, StandardCharsets.ISO_8859_1).trim());
            closed[0] = conn.closedWithinOneSecond();
            return r;
        }
    }

    /**
     * D-18 and D-19 (AM13 c): request heads that Go's net/http server or Tomcat reject before the handler. Java
     * answers each with Tomcat's valve page and closes; Go's measured reply is in each case's comment
     * (build/diagnostics/round-2/d19.json).
     */
    @Test
    void requestHeadRejectionsAreTomcatPages() throws Exception {
        String session = "{\"device\":{\"device_id\":\"dh\"},\"gateway_id\":\"g\"}";
        String chunkedBody = Integer.toHexString(session.length()) + "\r\n" + session + "\r\n0\r\n\r\n";
        String post = "POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\n";
        Object[][] cases = {
            // Go: 400 "Bad Request: missing required Host header", text/plain
            {"GET /healthz HTTP/1.1\r\n\r\n", 400, "Bad Request"},
            // Go: 400 Bad Request (too many Host headers)
            {"GET /healthz HTTP/1.1\r\nHost: x\r\nHost: y\r\n\r\n", 400, "Bad Request"},
            // Go: 400 Bad Request (invalid Content-Length), for each of the three
            {post + "Content-Length: abc\r\n\r\n" + session, 400, "Bad Request"},
            {post + "Content-Length: -1\r\n\r\n" + session, 400, "Bad Request"},
            {post + "Content-Length: 46\r\nContent-Length: 47\r\n\r\n" + session, 400, "Bad Request"},
            // Go: 501 "Unsupported transfer encoding" for gzip, identity and "gzip, chunked"
            {post + "Transfer-Encoding: gzip\r\n\r\n" + chunkedBody, 501, "Not Implemented"},
            {post + "Transfer-Encoding: identity\r\n\r\n" + session, 501, "Not Implemented"},
            {post + "Transfer-Encoding: gzip, chunked\r\n\r\n" + chunkedBody, 501, "Not Implemented"},
            // Go: 501 "Unsupported transfer encoding"; Tomcat: 400
            {post + "Transfer-Encoding: chunked, chunked\r\n\r\n" + chunkedBody, 400, "Bad Request"},
            // Go: HTTP/1.0 400 with the handler's {"error":"invalid request"} (TE ignored, body unread)
            {"POST /v1/sessions HTTP/1.0\r\nHost: x\r\n" + INT + "\r\nTransfer-Encoding: chunked\r\n\r\n"
                + chunkedBody, 400, "Bad Request"},
            // Go: 505 "HTTP Version Not Supported: unsupported protocol version" for 2.0 and 3.0; 200 for 1.2
            {"GET /healthz HTTP/2.0\r\nHost: x\r\n\r\n", 505, "HTTP Version Not Supported"},
            {"GET /healthz HTTP/3.0\r\nHost: x\r\n\r\n", 505, "HTTP Version Not Supported"},
            {"GET /healthz HTTP/1.2\r\nHost: x\r\n\r\n", 505, "HTTP Version Not Supported"},
            // Go: 400 Bad Request
            {"GET /healthz FOO/1.1\r\nHost: x\r\n\r\n", 400, "Bad Request"},
            // D-18. Go: 200, served for the target's host
            {"GET http://y/healthz HTTP/1.1\r\nHost: x\r\n\r\n", 400, "Bad Request"},
            // Go: 200 (any scheme is accepted)
            {"GET ftp://x/healthz HTTP/1.1\r\nHost: x\r\n\r\n", 400, "Bad Request"},
            // Go: 400 Bad Request; 400 "Bad Request: invalid header name"; 400 Bad Request
            {"GET /healthz HTTP/1.1\r\nHost: x\r\nBroken\r\n\r\n", 400, "Bad Request"},
            {"GET /healthz HTTP/1.1\r\nHost: x\r\nX-A : 1\r\n\r\n", 400, "Bad Request"},
            {"G(T /healthz HTTP/1.1\r\nHost: x\r\n\r\n", 400, "Bad Request"},
        };
        for (Object[] c : cases) {
            String request = (String) c[0];
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed(request.getBytes(StandardCharsets.ISO_8859_1), closed);
            String label = request.substring(0, Math.min(60, request.length())).replace("\r\n", " | ");
            assertThat(r.statusLine()).as(label).isEqualTo("HTTP/1.1 " + c[1] + " ");
            assertThat(r.header("Content-Type")).as(label).isEqualTo("text/html;charset=utf-8");
            assertThat(r.text()).as(label).isEqualTo(tomcatPage((Integer) c[1], (String) c[2]));
            assertThat(closed[0]).as(label + " closed").isTrue();
        }
    }

    /** The same sweep's cases where Tomcat and Go agree (200, connection kept). */
    @Test
    void requestHeadsGoAndTomcatBothServe() throws Exception {
        for (String request : new String[] {"GET /healthz HTTP/1.1\r\nHost: \r\n\r\n",
            "GET http://x/healthz HTTP/1.1\r\nHost: x\r\n\r\n", "GET http://u@x/healthz HTTP/1.1\r\nHost: x\r\n\r\n",
            "GET /healthz HTTP/1.1\r\nHost: x\r\nX-A: 1\r\n  2\r\n\r\n"}) {
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed(request.getBytes(StandardCharsets.ISO_8859_1), closed);
            assertThat(r.statusLine()).as(request).isEqualTo("HTTP/1.1 200 ");
            assertThat(r.text()).isEqualTo("{\"status\":\"ok\"}\n");
            assertThat(closed[0]).as(request).isFalse();
        }
    }

    /**
     * D-24 (pending decision): request heads Go serves and Tomcat rejects before any filter, with no setting that
     * relaxes them in Tomcat 11.0.27. Java answers Tomcat's 400 page and closes. Go's measured reply is in each
     * comment (build/diagnostics/round-3/d19b.json).
     */
    @Test
    void requestHeadsGoServesAndTomcatRejects() throws Exception {
        String session = "{\"device\":{\"device_id\":\"dh\"},\"gateway_id\":\"g\"}";
        String post = "POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\n";
        String[] cases = {
            // Go: 200 {"status":"ok"}, kept (ValidHostHeader accepts '_'; Tomcat's Host parser does not)
            "GET /healthz HTTP/1.1\r\nHost: control_api:8080\r\n\r\n",
            // Go: 200, kept (the port is not checked)
            "GET /healthz HTTP/1.1\r\nHost: x:abc\r\n\r\n",
            // Go: 404 "404 page not found", kept (%2e%2e is a literal segment for the mux; Tomcat normalizes it
            // to '..' above the root)
            "GET /%2e%2e/healthz HTTP/1.1\r\nHost: x\r\n\r\n",
            // Go: 200, kept (url.ParseRequestURI accepts a scheme without an authority, and any scheme)
            "GET http:/healthz HTTP/1.1\r\nHost: x\r\n\r\n",
            "GET httpx://x/healthz HTTP/1.1\r\nHost: x\r\n\r\n",
            // Go: 201, kept (chunkedReader trims whitespace after the chunk size); D-10 no longer describes this
            post + "Transfer-Encoding: chunked\r\n\r\n2e \r\n" + session + "\r\n0\r\n\r\n",
        };
        for (String request : cases) {
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed(request.getBytes(StandardCharsets.ISO_8859_1), closed);
            String label = request.substring(0, Math.min(50, request.length())).replace("\r\n", " | ");
            assertThat(r.statusLine()).as(label).isEqualTo("HTTP/1.1 400 ");
            assertThat(r.header("Content-Type")).as(label).isEqualTo("text/html;charset=utf-8");
            assertThat(r.text()).as(label).isEqualTo(TOMCAT_400);
            assertThat(closed[0]).as(label + " closed").isTrue();
        }
    }

    /**
     * D-19 additions: heads Go rejects with its own reply, where Tomcat's answer differs in more than the page.
     * Exact Java bytes are pinned (Date blanked).
     */
    @Test
    void moreRequestHeadRejections() throws Exception {
        String page = TOMCAT_400;
        String valve = "HTTP/1.1 400 \r\nContent-Type: text/html;charset=utf-8\r\nContent-Language: en\r\n"
                + "Content-Length: 435\r\nDate: X\r\nConnection: close\r\n\r\n" + page;
        String session = "{\"device\":{\"device_id\":\"dh\"},\"gateway_id\":\"g\"}";
        String post = "POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\n";
        String chunked = "2e\r\n" + session + "\r\n0\r\n\r\n";
        Object[][] cases = {
            // Go: "HTTP/1.1 400 Bad Request", Connection: close, Content-Length: 0, empty body (the mux's reply
            // for a non-OPTIONS '*'); Tomcat's CoyoteAdapter rejects it first
            {"GET * HTTP/1.1\r\nHost: x\r\n\r\n", valve},
            // Go: 501 text/plain "Unsupported transfer encoding" and close, for both
            {post + "Transfer-Encoding: \r\n\r\n" + session, valve},
            {post + "Transfer-Encoding: chunked\r\nTransfer-Encoding: chunked\r\n\r\n" + chunked, valve},
            // Go: 400 text/plain "400 Bad Request" and close (also measured: a processor reused after HTTP/0.9
            // writes only the page, see http09GetsGosMalformedRequestReply)
            {"GET /healthz http/1.1\r\nHost: x\r\n\r\n", valve},
            // Go: "HTTP/1.1 400 Bad Request", Connection: close, Content-Length: 0; Tomcat closes without a byte
            {"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n", ""},
        };
        for (Object[] c : cases) {
            String request = (String) c[0];
            byte[][] reply = rawAll(request.getBytes(StandardCharsets.ISO_8859_1));
            String label = request.substring(0, Math.min(50, request.length())).replace("\r\n", " | ");
            assertThat(undated(reply[0])).as(label).isEqualTo(c[1]);
            assertThat(reply[1][0]).as(label + " closed").isEqualTo((byte) 1);
        }
    }

    /**
     * D-25 (pending decision): heads Go rejects (400 text/plain "400 Bad Request" and close) that Tomcat serves.
     * A CRLF before the request line (RFC 9112 section 2.2 lets a server ignore it; Go does not), the same between
     * two pipelined requests (Go answers the first and rejects the second), and an invalid escape in absolute-form
     * userinfo (Tomcat drops the userinfo unchecked).
     */
    @Test
    void requestHeadsTomcatServesAndGoRejects() throws Exception {
        String ok = "HTTP/1.1 200 \r\nContent-Type: application/json\r\nContent-Length: 16\r\nDate: X\r\n\r\n"
                + "{\"status\":\"ok\"}\n";
        String[][] cases = {
            {"\r\nGET /healthz HTTP/1.1\r\nHost: x\r\n\r\n", ok},
            {"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n\r\nGET /healthz HTTP/1.1\r\nHost: x\r\n\r\n", ok + ok},
            {"GET http://u%zz@x/healthz HTTP/1.1\r\nHost: x\r\n\r\n", ok},
        };
        for (String[] c : cases) {
            byte[][] reply = rawAll(c[0].getBytes(StandardCharsets.ISO_8859_1));
            String label = c[0].replace("\r\n", " | ");
            assertThat(undated(reply[0])).as(label).isEqualTo(c[1]);
            assertThat(reply[1][0]).as(label + " kept open").isEqualTo((byte) 0);
        }
    }

    /**
     * D-26 (pending decision): an absolute-form target with an empty path. Tomcat hands the filter the path "/";
     * Go's mux sees an empty path and redirects: 307, Location: /, text/html body
     * {@code <a href="/">Temporary Redirect</a>.} plus two newlines.
     */
    @Test
    void absoluteFormWithoutPathIsTheRootPath() throws Exception {
        byte[][] reply = rawAll("GET http://x HTTP/1.1\r\nHost: x\r\n\r\n".getBytes(StandardCharsets.US_ASCII));
        assertThat(undated(reply[0])).isEqualTo("HTTP/1.1 404 \r\nX-Content-Type-Options: nosniff\r\n"
                + "Content-Type: text/plain; charset=utf-8\r\nContent-Length: 19\r\nDate: X\r\n\r\n404 page not found\n");
        assertThat(reply[1][0]).isEqualTo((byte) 0);
    }

    /**
     * Matched to Go: a percent-escape that is not UTF-8 reaches the mux (ISO-8859-1 URI decoding), so
     * /v1/commands/%FF is a lookup of "\xff": 404 {"error":"not found"} as in Go.
     */
    @Test
    void nonUtf8EscapeIsRouted() throws Exception {
        RawHttp.Response r = RawHttp.get(app.port(), "/v1/commands/%FF", "Authorization: Bearer dev-viewer-token");
        assertThat(r.statusLine()).isEqualTo("HTTP/1.1 404 ");
        assertThat(r.text()).isEqualTo("{\"error\":\"not found\"}\n");
        assertThat(r.close()).isFalse();
    }

    /**
     * D-27 (AM14 b): trailer sections under Tomcat's default maxTrailerSize of 8192, which counts the whole section
     * ("X-T: " + value + CRLF + the final CRLF). Measured on the jar and Go (build/diagnostics/round-4/trailer_edge.json):
     * Java serves and keeps the connection up to a value of 8183 bytes (an 8192-byte section); from 8184 it answers
     * its 400 page, closes and runs no handler. Go runs the handler at every size; up to 4096 bytes it keeps the
     * connection, above that it sends its reply, then a 400 for the trailer bytes, and closes.
     */
    @Test
    void trailerSections() throws Exception {
        String post = "POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nTransfer-Encoding: chunked\r\n\r\n";
        for (int n : new int[] {1, 4080, 8183}) {
            String session = session("dtr" + n);
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed((post + Integer.toHexString(session.length()) + "\r\n" + session + "\r\n0\r\n"
                    + "X-T: " + "a".repeat(n) + "\r\n\r\n").getBytes(StandardCharsets.US_ASCII), closed);
            assertThat(r.status()).as("trailer " + n).isEqualTo(201);
            assertThat(closed[0]).as("trailer " + n + " kept").isFalse();
        }
        String valve = "HTTP/1.1 400 \r\nContent-Type: text/html;charset=utf-8\r\nContent-Language: en\r\n"
                + "Content-Length: 435\r\nDate: X\r\nConnection: close\r\n\r\n" + TOMCAT_400;
        for (int n : new int[] {8184, 9216, 61440, 102400, 1 << 20}) {
            String session = session("dtr" + n);
            byte[][] reply = rawAll((post + Integer.toHexString(session.length()) + "\r\n" + session + "\r\n0\r\n"
                    + "X-T: " + "a".repeat(n) + "\r\n\r\n").getBytes(StandardCharsets.US_ASCII));
            assertThat(undated(reply[0])).as("trailer " + n).isEqualTo(valve);
            assertThat(reply[1][0]).as("trailer " + n + " closed").isEqualTo((byte) 1);
            assertThat(RawHttp.get(app.port(), "/v1/devices", "Authorization: Bearer dev-viewer-token").text())
                    .as("no session stored for trailer " + n).doesNotContain("\"dtr" + n + "\"");
        }
    }

    /**
     * Chunk extensions: Go rejects a chunk-size line of 4095 bytes or more (without the CRLF), answering the
     * handler's 400 {"error":"invalid request"} plus close; Tomcat's extension limit ends a 2-digit size line at the
     * same length, with its 400 page (D-10). A 1-digit size line is one byte shorter in Java
     * (build/diagnostics/round-3/d19c.json).
     */
    @Test
    void chunkExtensionLimitIsGos() throws Exception {
        String session = "{\"device\":{\"device_id\":\"dext\"},\"gateway_id\":\"g\"}";
        String size = Integer.toHexString(session.length());
        assertThat(size).hasSize(2);
        String head = "POST /v1/sessions HTTP/1.1\r\nHost: x\r\n" + INT + "\r\nTransfer-Encoding: chunked\r\n\r\n";
        boolean[] closed = new boolean[1];
        RawHttp.Response ok = rawClosed((head + size + ";" + "e".repeat(4091) + "\r\n" + session + "\r\n0\r\n\r\n")
                .getBytes(StandardCharsets.US_ASCII), closed);
        assertThat(ok.status()).isEqualTo(201);
        RawHttp.Response over = rawClosed((head + size + ";" + "e".repeat(4092) + "\r\n" + session + "\r\n0\r\n\r\n")
                .getBytes(StandardCharsets.US_ASCII), closed);
        assertThat(over.statusLine()).isEqualTo("HTTP/1.1 400 ");
        assertThat(over.text()).isEqualTo(TOMCAT_400);
        assertThat(closed[0]).isTrue();
    }

    /**
     * R2-DEC-1: the scanner fails at the byte Go's fails at, so a large body with an early error is read no further
     * than Go reads it (400 plus close on both).
     */
    @Test
    void earlySyntaxErrorInALargeBody() throws Exception {
        for (String start : new String[] {"{\u0000", "{\"device\" 1", "[1,]", "{\"a\":\"\u0001\"}"}) {
            byte[] body = withTrailing(start, 400 << 10);
            boolean[] closed = new boolean[1];
            RawHttp.Response r = rawClosed(RawHttp.request("POST", "/v1/sessions", body, INT), closed);
            assertThat(r.status()).as(start).isEqualTo(400);
            assertThat(r.text()).isEqualTo("{\"error\":\"invalid request\"}\n");
            assertThat(closed[0]).isTrue();
        }
    }

    /** One raw request with the given header lines (CRLF-terminated, obs-fold allowed) on a new connection. */
    private static RawHttp.Response folded(String method, String path, String headerLines, String body) throws Exception {
        String head = method + " " + path + " HTTP/1.1\r\nHost: x\r\n" + headerLines;
        if (body != null) {
            head += "Content-Type: application/json\r\nContent-Length: " + body.length() + "\r\n";
        }
        boolean[] closed = new boolean[1];
        return rawClosed((head + "\r\n" + (body == null ? "" : body)).getBytes(StandardCharsets.ISO_8859_1), closed);
    }

    /**
     * D-28 (AM14 a): obs-fold values. Tomcat unfolds a continuation line before any filter runs, differently from
     * Go's textproto (which joins with one space and trims): a leading tab is kept, a whitespace-only continuation is
     * dropped, a leading space after an empty first line is kept. Every case of
     * build/diagnostics/r3v/actorfuzz/fold.out and fold-evidence.txt, with Java's measured status and exact operator_id
     * bytes (the JSON text) copied from those files; Go's are in the comments. For each actor case the two plain
     * follow-up acquires (Go's unfolded value, then Tomcat's) show which operator holds the lease.
     */
    @Test
    void obsFoldValuesAreTomcats() throws Exception {
        String it = "X-FleetRelay-Internal-Token: dev-internal-only\r\n";
        String role = "X-FleetRelay-Actor-Role: operator\r\n";
        // name, folded actor lines, Java operator_id JSON text, Go value (plain), Java status for it,
        // Tomcat value (plain), Java status for it
        String[][] actor = {
            // Go: 201 "a b"; plain "a b" 201, plain "a<TAB>b" 409
            {"htab-led", "X-FleetRelay-Actor-ID: a\r\n\tb\r\n", "a\\tb", "a b", "409", "a\tb", "201"},
            // Go: 201 "a "; plain "a " 409, plain "a" 409
            {"ws-only continuation", "X-FleetRelay-Actor-ID: a\r\n \r\n", "a", "a ", "201", "a", "201"},
            // Go: 201 "a  b"; plain "a  b" 201, plain "a b" 409
            {"ws-only then text", "X-FleetRelay-Actor-ID: a\r\n \r\n b\r\n", "a b", "a  b", "409", "a b", "201"},
            // Go: 201 "a b"; both plain 201 (same as Java)
            {"trailing sp first line", "X-FleetRelay-Actor-ID: a \r\n b\r\n", "a b", "a b", "201", "a b", "201"},
            // Go: 201 "a b"; both plain 201 (same as Java)
            {"sp tab sp led", "X-FleetRelay-Actor-ID: a\r\n \t b\r\n", "a b", "a b", "201", "a b", "201"},
            // Go: 201 "a b"; plain "a b" 201, plain "a<TAB>b" 409
            {"tab sp led", "X-FleetRelay-Actor-ID: a\r\n\t b\r\n", "a\\tb", "a b", "409", "a\tb", "201"},
            // Go: 201 "b"; plain "b" 201, plain " b" 201
            {"empty first line", "X-FleetRelay-Actor-ID:\r\n b\r\n", " b", "b", "409", " b", "409"},
            // Go: 201 "a "; plain "a " 409, plain "a" 409
            {"tab-only continuation", "X-FleetRelay-Actor-ID: a\r\n\t\r\n", "a", "a ", "201", "a", "201"},
            // Go: 201 "\ufffd \ufffd"; plain FF 20 FE 201, plain FF 09 FE 409
            {"invalid bytes htab-led", "X-FleetRelay-Actor-ID: \u00ff\r\n\t\u00fe\r\n", "\\ufffd\\t\\ufffd",
                "\u00ff \u00fe", "409", "\u00ff\t\u00fe", "201"},
        };
        for (int k = 0; k < actor.length; k++) {
            String[] c = actor[k];
            String device = "of" + k;
            assertThat(RawHttp.post(app.port(), "/v1/sessions", session(device), INT).status()).isEqualTo(201);
            String body = "{\"device_id\":\"" + device + "\"}";
            RawHttp.Response r = folded("POST", "/v1/leases/acquire", it + role + c[1], body);
            assertThat(r.status()).as(c[0]).isEqualTo(201);
            assertThat(r.text()).as(c[0]).contains("\"operator_id\":\"" + c[2] + "\"");
            RawHttp.Response goValue = folded("POST", "/v1/leases/acquire", it + role
                    + "X-FleetRelay-Actor-ID: " + c[3] + "\r\n", body);
            assertThat(goValue.status()).as(c[0] + " plain Go value").isEqualTo(Integer.parseInt(c[4]));
            RawHttp.Response tomcatValue = folded("POST", "/v1/leases/acquire", it + role
                    + "X-FleetRelay-Actor-ID: " + c[5] + "\r\n", body);
            assertThat(tomcatValue.status()).as(c[0] + " plain Tomcat value").isEqualTo(Integer.parseInt(c[6]));
        }
        assertThat(RawHttp.post(app.port(), "/v1/sessions", session("oft"), INT).status()).isEqualTo(201);
        String body = "{\"device_id\":\"oft\"}";
        String actorTk = "X-FleetRelay-Actor-ID: tk\r\n";
        // name, header lines, method, Java status, Java operator_id (or null); Go's status in the comment
        Object[][] tokens = {
            // Go: 403 (the value keeps a trailing SP)
            {"internal ws-only continuation", "X-FleetRelay-Internal-Token: dev-internal-only\r\n \r\n" + role + actorTk,
                "POST", 201, "tk"},
            // Go: 201 "tk"
            {"internal empty first line", "X-FleetRelay-Internal-Token:\r\n dev-internal-only\r\n" + role + actorTk,
                "POST", 403, null},
            // Go: 403 (same)
            {"internal folded mid-token sp", "X-FleetRelay-Internal-Token: dev-internal\r\n -only\r\n" + role + actorTk,
                "POST", 403, null},
            // Go: 403
            {"role ws-only continuation", it + "X-FleetRelay-Actor-Role: operator\r\n \r\n" + actorTk, "POST", 201, "tk"},
            // Go: 403
            {"role tab-only continuation", it + "X-FleetRelay-Actor-Role: operator\r\n\t\r\n" + actorTk, "POST", 201, "tk"},
            // Go: 200
            {"bearer htab-led", "Authorization: Bearer\r\n\tdev-operator-token\r\n", "GET", 403, null},
            // Go: 200 (same)
            {"bearer sp-led", "Authorization: Bearer\r\n dev-operator-token\r\n", "GET", 200, null},
            // Go: 403
            {"bearer ws-only continuation", "Authorization: Bearer dev-operator-token\r\n \r\n", "GET", 200, null},
        };
        for (Object[] c : tokens) {
            boolean get = c[2].equals("GET");
            RawHttp.Response r = folded((String) c[2], get ? "/v1/devices" : "/v1/leases/acquire", (String) c[1],
                    get ? null : body);
            assertThat(r.status()).as((String) c[0]).isEqualTo((Integer) c[3]);
            if (c[4] != null) {
                assertThat(r.text()).as((String) c[0]).contains("\"operator_id\":\"" + c[4] + "\"");
            } else if ((Integer) c[3] == 403) {
                assertThat(r.text()).isEqualTo("{\"error\":\"forbidden\"}\n");
            }
        }
    }
}
